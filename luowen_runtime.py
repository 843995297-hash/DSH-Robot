# -*- coding: utf-8 -*-
"""luowen_runtime.py —— 收帧/处理解耦的运行时骨架（对应调研建议 P0）。

## 为什么需要这一层

改造前 `main()` 是单线程 `while True: recvfrom → 跑算法 → 写 Excel → 画图 → 发结果`。
这条链路里任何一步慢（`load_workbook`+`save` 3 万行实测 5.9s、matplotlib 渲染）
都会让 `recvfrom` 停摆。Windows 上 UDP 接收缓冲默认约 64KB，几帧就把缓冲堆满，
**内核直接丢包，且不通知应用** —— 表现为"偶尔漏检"，现场极难定位。

本模块把链路切成：

    [ReceiverThread]  recvfrom → parse → dedupe → queue.put   (只做毫秒级工作)
            ↓ (有界队列，满了回 BUSY 而不是阻塞)
    [WorkerThread]    measure_fn() → store.record() → send result → 等 ack → mark_acked
    [HeartbeatThread] 1Hz HEARTBEAT
    [OutboxThread]    补发 acked=0
    [ShutdownThread]  SIGINT/SIGBREAK + STOP.flag 文件

## 可测试性

`measure_fn(payload, meta) -> (ok, result_payload, values)` 由调用方注入，
所以可以用假 measure_fn + 本地 UDP 回环把整条链路跑通，不需要真 PLC。
"""

from __future__ import division

import os
import signal
import socket
import threading
import time
import traceback

try:
    import queue
except ImportError:                      # pragma: no cover
    import Queue as queue

import luowen_proto as proto


# ---------------------------------------------------------------- 结果封装
class MeasureResult(object):
    """measure_fn 的返回。ok=False 时 payload 应描述失败原因，仍会发给对端。"""

    __slots__ = ("ok", "payload", "values", "error")

    def __init__(self, ok, payload="", values=None, error=None):
        self.ok = bool(ok)
        self.payload = payload or ""
        self.values = values
        self.error = error

    def __repr__(self):
        return "MeasureResult(ok=%r, payload=%r, error=%r)" % (
            self.ok, self.payload[:40], self.error)


# ---------------------------------------------------------------- 运行时
class Runtime(object):
    """UDP 服务运行时。构造即完成全部接线，调 start() 才开始跑。"""

    def __init__(self, config, measure_fn, store=None, logger=None,
                 bind_addr=None, sensor_addr=None, plc_addr=None,
                 reply_to_sender=False):
        self.cfg = config
        self.measure_fn = measure_fn
        self.store = store
        self.log = logger or (lambda msg: print(msg))

        ep = config.udp_endpoints() if config is not None else {}
        self.bind_addr = bind_addr or ep.get("bind", ("0.0.0.0", 19967))
        self.sensor_addr = sensor_addr or ep.get("sensor", ("127.0.0.1", 7125))
        self.plc_addr = plc_addr or ep.get("plc", ("127.0.0.1", 19966))

        # 现场拓扑：相机(触发源) 与 PLC(结果接收方) 是**两台不同主机**
        #   (192.168.10.232 触发 → 结果发往 192.168.20.18:19966)。
        # 所以默认把结果发到 plc_addr，而不是"谁触发就回给谁"。
        # 单机调试/回环测试时置 True 即可让结果回到触发源。
        self.reply_to_sender = reply_to_sender

        self.use_v2 = config.get_bool("flags.use_frame_v2", False) if config else False
        self.ack_timeout_s = (config.get_float("flags.ack_timeout_ms", 200) / 1000.0
                              if config else 0.2)
        self.retry_attempts = config.get_int("flags.retry_attempts", 3) if config else 3
        self.hb_interval = config.get_float("flags.heartbeat_s", 1.0) if config else 1.0
        self.udp_timeout = config.get_float("udp.timeout_s", 5.0) if config else 5.0
        self.queue_max = 32

        self.sock = None
        self.inbox = queue.Queue(maxsize=self.queue_max)
        self.sm = proto.LinkStateMachine(hb_miss_limit=3)
        self.seq = proto.SeqCounter(
            store.get_meta_int("seq", 0) if store is not None else 0)
        self.dedupe = proto.DedupeWindow(size=64)

        self._stop = threading.Event()
        self._threads = []
        self._pending_ack = {}          # seq -> threading.Event（等 RESULT_ACK）
        self._pending_lock = threading.Lock()
        self.stats = {
            "rx_frames": 0, "rx_bad": 0, "rx_dup": 0, "rx_dropped": 0,
            "measure_ok": 0, "measure_fail": 0, "sent": 0, "acked": 0,
            "retry_exhausted": 0, "hb_sent": 0, "hb_lost": 0,
        }
        self.last_ack_seq = 0
        self.started_at = None
        self.stop_flag_path = os.path.join(
            config.get("path.data_root", "D:\\lW_JianCe") if config else ".",
            "STOP.flag")

    # ------------------------------------------------------------ 启动
    def bind(self):
        """建 socket 并 bind。失败返回 False（不抛）。"""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            # 接收缓冲尽量放大（Windows 默认 64KB 太小）
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
            except Exception:
                pass
            s.bind(self.bind_addr)
            s.settimeout(0.5)            # 短超时，让 _stop 能被及时看到
            self.sock = s
            self.sm.bind_ok()
            self.log("bind ok on %s:%d (rcvbuf=%d)"
                     % (self.bind_addr[0], self.bind_addr[1],
                        s.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)))
            return True
        except Exception as e:
            self.log("bind FAILED on %r: %s: %s"
                     % (self.bind_addr, e.__class__.__name__, e))
            return False

    def start(self):
        if self.sock is None and not self.bind():
            return False
        self.started_at = time.time()
        for fn, name in ((self._recv_loop, "lw-recv"),
                         (self._worker_loop, "lw-worker"),
                         (self._heartbeat_loop, "lw-heartbeat"),
                         (self._outbox_loop, "lw-outbox")):
            t = threading.Thread(target=fn, name=name)
            t.daemon = True
            t.start()
            self._threads.append(t)
        self.log("runtime started: %s" % self.sm.snapshot()["state"])
        return True

    # ------------------------------------------------------------ 停止
    def stop(self, reason="manual", join_timeout=3.0):
        if self._stop.is_set():
            return
        self.log("stopping: %s" % reason)
        self.sm.shutdown()
        self._stop.set()
        try:
            if self.sock is not None:
                self.sock.close()
        except Exception:
            pass
        deadline = time.time() + join_timeout
        for t in self._threads:
            left = deadline - time.time()
            if left <= 0:
                break
            t.join(max(0.05, left))
        self.log("stopped. stats=%r" % (self.stats,))

    def _should_stop(self):
        if self._stop.is_set():
            return True
        if self.stop_flag_path and os.path.isfile(self.stop_flag_path):
            self.log("STOP.flag detected at %s" % self.stop_flag_path)
            return True
        return False

    # ------------------------------------------------------------ 收帧线程
    def _recv_loop(self):
        while not self._should_stop():
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                self.stats["rx_bad"] += 1
                time.sleep(0.05)
                continue
            except Exception as e:
                self.stats["rx_bad"] += 1
                self.log("recv error: %s: %s" % (e.__class__.__name__, e))
                time.sleep(0.05)
                continue

            self.stats["rx_frames"] += 1
            frame = proto.parse(data)

            if not frame.ok:
                self.stats["rx_bad"] += 1
                self.log("bad frame from %r: %s" % (addr, frame.reason))
                continue

            # 任何带 ack_seq 的帧都可能是在确认我方在途报文
            # （RESULT_ACK 确认结果、HEARTBEAT_ACK 确认心跳）
            if frame.ack_seq:
                with self._pending_lock:
                    ev = self._pending_ack.get(frame.ack_seq)
                if ev is not None:
                    ev.set()

            # RESULT_ACK
            if frame.msg_type == proto.MT_RESULT_ACK:
                self.sm.on_ack()
                continue

            # 心跳应答
            if frame.msg_type in (proto.MT_HEARTBEAT_ACK, proto.MT_HEARTBEAT):
                self.sm.on_heartbeat_ok()
                if frame.msg_type == proto.MT_HEARTBEAT and frame.is_v2:
                    self._send(proto.MT_HEARTBEAT_ACK, "", ack_seq=frame.seq,
                               dest=addr)
                continue

            # 触发请求（v2 用 msg_type 区分，v1 用 payload 首字符 F）
            is_trigger = (frame.msg_type == proto.MT_TRIGGER_REQ) or \
                         (not frame.is_v2 and frame.payload[:1] == "F")
            if not is_trigger:
                continue

            # 幂等去重
            if self.dedupe.is_duplicate(frame.seq):
                self.stats["rx_dup"] += 1
                self.log("duplicate seq=%r ignored" % (frame.seq,))
                if frame.is_v2:
                    self._send(proto.MT_TRIGGER_ACK, "", ack_seq=frame.seq, dest=addr)
                continue

            # 入队（绝不阻塞收帧线程）
            item = {"frame": frame, "addr": addr, "t_recv": time.time()}
            try:
                self.inbox.put_nowait(item)
            except queue.Full:
                self.stats["rx_dropped"] += 1
                self.log("inbox full, dropped seq=%r" % (frame.seq,))
                self._send(proto.MT_ERROR, "BUSY", ack_seq=frame.seq, dest=addr)
                continue

            if frame.is_v2:
                self._send(proto.MT_TRIGGER_ACK, "", ack_seq=frame.seq, dest=addr)

    # ------------------------------------------------------------ 工作线程
    def _worker_loop(self):
        while not self._should_stop():
            try:
                item = self.inbox.get(timeout=0.5)
            except queue.Empty:
                continue
            except Exception:
                break

            frame = item["frame"]
            addr = item["addr"]
            seq = frame.seq

            if not self.sm.on_trigger():
                self.log("busy, rejecting seq=%r (state=%s)" % (seq, self.sm.state))
                self._send(proto.MT_ERROR, "BUSY", ack_seq=seq, dest=addr)
                self.dedupe.remember(seq)
                continue

            rowid = None
            try:
                meta = {"seq": seq, "addr": addr, "received_at": item["t_recv"],
                        "frame": frame}
                res = self.measure_fn(frame.payload, meta)
                if not isinstance(res, MeasureResult):
                    res = MeasureResult(True, str(res))

                if res.ok:
                    self.stats["measure_ok"] += 1
                else:
                    self.stats["measure_fail"] += 1

                self.sm.measure_done()

                # ① 先落库（outbox 起点）
                if self.store is not None:
                    rowid = self.store.record(
                        result="OK" if res.ok else "NG",
                        values=res.values, seq=seq,
                        station=addr[0] if addr else "")

                # ② 再发 UDP（结果发给 PLC；单机调试可 reply_to_sender）
                result_dest = addr if self.reply_to_sender else self.plc_addr
                sent_seq = self._send(proto.MT_RESULT, res.payload,
                                      ack_seq=frame.seq, dest=result_dest,
                                      wait_for_ack=True)
                self.sm.sent()
                if sent_seq is not None:
                    self.stats["sent"] += 1
                    # ③ 收到 ACK 后标记
                    if self.store is not None:
                        self.store.mark_acked(rowid)
                    self.sm.on_ack()
                    self.stats["acked"] += 1
                else:
                    self.sm.retry_exhausted()
                    self.stats["retry_exhausted"] += 1
                    if self.store is not None:
                        self.store.bump_retry(rowid, "ack timeout")

                self.dedupe.remember(seq)
            except Exception as e:
                self.stats["measure_fail"] += 1
                self.log("worker error seq=%r: %s: %s" % (seq, e.__class__.__name__, e))
                self.log(traceback.format_exc())
                self._send(proto.MT_ERROR, "MEASURE_FAIL", ack_seq=seq, dest=addr)
                self.sm.retry_exhausted()

    # ------------------------------------------------------------ 发送
    def _send(self, msg_type, payload, ack_seq=0, dest=None, wait_for_ack=False):
        """发一帧。v2 走 build_v2，v1 走 build_v1（payload 原样）。

        wait_for_ack=True 时按指数退避重发，收到 RESULT_ACK 返回 seq，否则 None。
        """
        # 关闭中不再发帧：socket 可能已 close，会打出 WinError 10038 噪声日志，
        # 也会让心跳线程把一个正常的停机误记成 hb_lost。
        if self._stop.is_set():
            return None
        if self.sock is None:
            return None
        dest = dest or self.plc_addr
        if self.use_v2:
            s = self.seq.next()
            raw = proto.build_v2(msg_type, payload, seq=s, ack_seq=ack_seq)
        else:
            s = 0
            raw = proto.build_v1(payload) if payload else b""

        if not raw:
            return None

        # v1 旧协议**没有 ACK 语义**（PLC 侧程序不改）。若在这里等 ACK，
        # 每次测量都会阻塞 ack_timeout*(1+2+4)=1.4s，并且把同一个结果帧
        # **重发 3 次**给 PLC —— 现场会看到 3 条重复测量结果。所以 v1 下
        # 一律 fire-and-forget：发一次即算成功。
        if wait_for_ack and not self.use_v2:
            try:
                self.sock.sendto(raw, dest)
                return 0                 # 0 表示"已发出、无 ACK 可等"
            except Exception as e:
                self.log("send error: %s: %s" % (e.__class__.__name__, e))
                return None

        attempts = self.retry_attempts if wait_for_ack else 1

        def send_once():
            self.sock.sendto(raw, dest)

        if not wait_for_ack:
            try:
                send_once()
                return s
            except Exception as e:
                self.log("send error: %s: %s" % (e.__class__.__name__, e))
                return None

        ev = threading.Event()
        key = s if s else 1
        with self._pending_lock:
            self._pending_ack[key] = ev
        try:
            delay = self.ack_timeout_s
            for i in range(attempts):
                try:
                    send_once()
                except Exception as e:
                    self.log("send error: %s: %s" % (e.__class__.__name__, e))
                    return None
                if ev.wait(delay):
                    return s
                delay *= 2.0
            return None
        finally:
            with self._pending_lock:
                self._pending_ack.pop(key, None)

    # ------------------------------------------------------------ 心跳
    def _heartbeat_loop(self):
        """1Hz 心跳。**只有整轮重发都收不到 ACK 才算一次丢**。

        早期实现每发一帧就 on_heartbeat_miss()，导致对端正常应答也被判离线
        （回环自测里 hb_lost=31 而 hb 全部收到），这里改为按结果记账。
        """
        while not self._should_stop():
            if self.hb_interval <= 0:
                time.sleep(0.2)
                continue
            # 可中断的 sleep
            end = time.time() + self.hb_interval
            while time.time() < end and not self._should_stop():
                time.sleep(min(0.1, max(0.01, end - time.time())))
            if self._should_stop():
                break
            if not self.use_v2:
                continue                    # v1 无心跳语义
            try:
                ok = self._send(proto.MT_HEARTBEAT, "", wait_for_ack=True) is not None
                if self._should_stop():
                    break                   # 停机过程中的 None 不算丢包
                if ok:
                    self.stats["hb_sent"] += 1
                    self.sm.on_heartbeat_ok()
                else:
                    self.stats["hb_lost"] += 1
                    self.sm.on_heartbeat_miss()
                    self.log("heartbeat miss (%d/3), state=%s"
                             % (self.sm.hb_miss, self.sm.state))
            except Exception as e:
                self.log("heartbeat error: %s: %s" % (e.__class__.__name__, e))

    # ------------------------------------------------------------ outbox 补发
    def _outbox_loop(self):
        while not self._should_stop():
            time.sleep(5.0)
            if self._should_stop():
                break
            if self.store is None:
                continue
            try:
                rows = self.store.pending(limit=20)
                for r in rows:
                    if self._should_stop():
                        break
                    s = self._send(proto.MT_RESULT, r.get("result") or "",
                                   ack_seq=0, wait_for_ack=True)
                    if s is not None:
                        self.store.mark_acked(r["id"])
                        self.stats["acked"] += 1
                    else:
                        self.store.bump_retry(r["id"], "outbox resend failed")
            except Exception as e:
                self.log("outbox error: %s: %s" % (e.__class__.__name__, e))

    # ------------------------------------------------------------ 诊断
    def snapshot(self):
        return {
            "state": self.sm.snapshot(),
            "stats": dict(self.stats),
            "inbox_qsize": self.inbox.qsize(),
            "use_v2": self.use_v2,
            "uptime_s": (time.time() - self.started_at) if self.started_at else 0,
        }


# ---------------------------------------------------------------- 信号处理
def install_signal_handlers(runtime, log=None):
    """Windows 上 SIGTERM 无实际语义，用 SIGINT + SIGBREAK。"""
    log = log or (lambda m: print(m))

    def _handler(signum, frame):
        log("signal %r received, shutting down" % (signum,))
        runtime.stop(reason="signal %d" % signum)

    for name in ("SIGINT", "SIGBREAK", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handler)
            except (ValueError, OSError):
                pass


# ---------------------------------------------------------------- 自测（回环）
if __name__ == "__main__":
    import json
    import random
    import socket as _socket

    # 用临时端口做真实回环测试，不碰现场 IP
    PORT_SRV = random.randint(30000, 35000)
    PORT_PEER = PORT_SRV + 1

    state = {"n": 0}

    def fake_measure(payload, meta):
        state["n"] += 1
        return MeasureResult(True, "E,1;1,1,1,1,1,1,1,1;1000,2000,3000",
                             {"payload": payload, "n": state["n"]})

    class _Cfg(object):
        def udp_endpoints(self):
            return {"bind": ("127.0.0.1", PORT_SRV),
                    "sensor": ("127.0.0.1", PORT_PEER),
                    "plc": ("127.0.0.1", PORT_PEER)}

        def get_bool(self, k, d=False):
            return True if k == "flags.use_frame_v2" else d

        def get_float(self, k, d=0.0):
            return {"flags.ack_timeout_ms": 100.0,
                    "flags.heartbeat_s": 0.2,
                    "udp.timeout_s": 1.0}.get(k, d)

        def get_int(self, k, d=0):
            return {"flags.retry_attempts": 2}.get(k, d)

        def get(self, k, d=None):
            return d

    rt = Runtime(_Cfg(), fake_measure, store=None, bind_addr=("127.0.0.1", PORT_SRV),
                 sensor_addr=("127.0.0.1", PORT_PEER),
                 plc_addr=("127.0.0.1", PORT_PEER))
    assert rt.start(), "runtime failed to start"

    # 对端扮演 PLC：回 ACK + 心跳应答
    peer = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    peer.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    peer.bind(("127.0.0.1", PORT_PEER))
    peer.settimeout(3.0)

    got = {"result": [], "hb": 0}

    def peer_loop(n_expected=3):
        deadline = time.time() + 6.0
        while time.time() < deadline and len(got["result"]) < n_expected:
            try:
                data, addr = peer.recvfrom(4096)
            except _socket.timeout:
                break
            f = proto.parse(data)
            if not f.ok:
                continue
            if f.msg_type == proto.MT_RESULT:
                got["result"].append(f.payload)
                peer.sendto(proto.build_v2(proto.MT_RESULT_ACK, "", seq=1,
                                           ack_seq=f.seq), addr)
            elif f.msg_type == proto.MT_HEARTBEAT:
                got["hb"] += 1
                peer.sendto(proto.build_v2(proto.MT_HEARTBEAT_ACK, "", seq=1,
                                           ack_seq=f.seq), addr)

    t = threading.Thread(target=peer_loop)
    t.start()

    # 发 3 个触发
    cli = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    for i in range(3):
        cli.sendto(proto.build_v2(proto.MT_TRIGGER_REQ, "F,+70434,1030,", seq=i + 1),
                   ("127.0.0.1", PORT_SRV))
        time.sleep(0.15)

    # 重复发同一个 seq 验证幂等
    cli.sendto(proto.build_v2(proto.MT_TRIGGER_REQ, "F,+70434,1030,", seq=1),
               ("127.0.0.1", PORT_SRV))
    time.sleep(0.3)

    t.join(timeout=7.0)
    time.sleep(0.3)
    rt.stop(reason="selftest")
    peer.close()
    cli.close()

    snap = rt.snapshot()
    print(json.dumps(snap, indent=2, default=str))
    print("RESULT payloads:", got["result"])
    print("heartbeats received:", got["hb"])
    ok = (len(got["result"]) == 3 and snap["stats"]["rx_dup"] >= 1
          and snap["stats"]["acked"] == 3)
    print("SELFTEST:", "OK" if ok else "FAIL")
