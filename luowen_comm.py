# -*- coding: utf-8 -*-
"""通讯调试：收发原始帧，并把「发出去的字节」和「收回来的字节」原样留在内存里。

为什么需要它
------------
现场排查通讯问题时，最常问的一句是「到底发出去的是什么、对方回的是什么」。
以前只能靠抓包或者往程序里加 print。这个模块把两件事合到一起：

1. **手工发一帧**：正文可以用程序内同一套打包（``luowen_proto.build_v1``，
   与 ``main.sendSanwei`` 字节完全一致），也可以发裸文本；
2. **原样记录**：手工发的、UDP 监听收进来的、以及触发测量后自动回出去的，
   都记成一条日志（方向 / 目标 / 十六进制 / 文本 / 耗时 / 是否有回帧）。

通讯方式（与改造后的代码一致）
--------------------------------
* **PLC**：仍走 UDP ``192.168.20.18:19966``，收触发帧 ``F,…`` 与结果帧
  ``E,…``；也仍从 UDP 收参数帧（``K,1;…`` 或裸分段文本）。
* **上位机（DZDC）**：改成 TCP 短连接，取参数 ``##C10;<编号>;@#$``、
  回结果 ``##C11;<编号>;大径;中径;小径;高差;间距;夹角1..3;<图片绝对路径>;@#$``。

所以本模块的默认传输方式**跟着目标走**：``plc`` 默认 UDP、``sensor``（上位机）
默认 TCP。``transport`` 可以手工指定，用来排查「对方换了协议」这类问题。
自动路径（触发→C10 取参数→测量→C11 回结果）走的是 :mod:`luowen_dzdc`，
不经过这里的 ``send``；这里只负责手工发帧与把两边收发都记进日志。

线程
----
每次发送在自己的一次调用里完成（同步、带超时），不建常驻线程；日志用
``threading.Lock`` 保护，UDP 接收线程可以安全地往里追加。

兼容
----
现场 Python 3.6.5：只用 socket / threading / time / collections，不用 dataclass。
"""

import socket
import threading
import time

import luowen_proto

__all__ = ["CommTester"]

#: 日志条数上限；界面上只显示最近 N 条，早期的自然淘汰
MAX_LOG = 200
#: 单帧最大字节数（与 UDP 监听、/api/param 的口径一致）
MAX_FRAME = 4096

DIR_IN = "in"
DIR_OUT = "out"


def hex_text(data, limit=0):
    """字节 → 空格分隔的大写十六进制。``limit`` >0 时只显示前 limit 字节。"""
    if not data:
        return ""
    buf = data if limit <= 0 else data[:limit]
    s = " ".join("%02X" % b for b in buf)
    if limit > 0 and len(data) > limit:
        s += " …（共 %d 字节）" % len(data)
    return s


def frame_text(data):
    """字节 → 可读正文：优先按 v1 帧解，失败按 UTF-8 解。与监听器同一套口径。"""
    if not data:
        return ""
    frame = None
    try:
        frame = luowen_proto.parse(data)
    except Exception:
        frame = None
    if frame is not None and getattr(frame, "ok", False) and frame.payload:
        return str(frame.payload).strip()
    try:
        return data.decode("utf-8", "replace").strip()
    except Exception:
        return ""


def _is_v1(data):
    try:
        frame = luowen_proto.parse(data)
    except Exception:
        return False
    return bool(frame is not None and getattr(frame, "ok", False)
                and getattr(frame, "version", 0) == 1)


def _fmt_addr(addr):
    if not addr:
        return ""
    try:
        return "%s:%s" % (addr[0], addr[1])
    except Exception:
        return str(addr)


def _local_ipv4():
    """本机 IPv4 地址列表（尽力而为，取不到返回 []）。只用于提示语，不改行为。"""
    ips = []
    try:
        host = socket.gethostname()
        for item in socket.getaddrinfo(host, None, socket.AF_INET):
            ip = item[4][0]
            if ip and ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except Exception:
        pass
    return ips


class CommTester(object):
    """收发调试器。

    参数
    ----
    endpoints_fn : callable() -> dict
        返回 ``{"bind":(ip,port), "sensor":(ip,port), "plc":(ip,port)}``，
        与 ``luowen_config.udp_endpoints()`` 同构。每次发送都重新取一次，
        界面改了 IP 立刻生效，不用重启。
    logger : callable(str)
    """

    def __init__(self, endpoints_fn, logger=None):
        self.endpoints_fn = endpoints_fn
        self.log = logger or (lambda _m: None)
        self._lock = threading.Lock()
        self._entries = []
        self._seq = 0
        self.last_error = None
        self.sent_count = 0
        self.recv_count = 0
        self.reply_count = 0
        # 监听探针：callable() -> list（in 方向日志，最新在前）。
        # 现场协议里对端把回帧打回本机监听端口（19967），那一帧是被参数监听
        # 收走的，临时 socket 永远等不到——要靠它把回帧捞回来。
        self._listener_probe = None

    # ------------------------------------------------------------ 监听探针
    def set_listener_probe(self, fn):
        """注入「当前日志里的 in 方向条目」提供者（未注入视为空）。

        ``fn()`` 返回 list，最新在前；每个元素至少要有 ``seq`` 与 ``hex``。
        """
        self._listener_probe = fn if callable(fn) else None
        return self._listener_probe is not None

    def _probe_in_entries(self):
        """取监听侧的 in 条目；探针缺失/抛异常一律当空，不能让发送失败。"""
        fn = self._listener_probe
        if fn is None:
            return []
        try:
            rows = fn() or []
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return []
        return [r for r in rows if isinstance(r, dict) and r.get("direction") == DIR_IN]

    # ------------------------------------------------------------ 等回帧
    def _wait_socket_reply(self, sock, transport, addr, wait_s):
        """在本次发送的临时 socket 上等一帧 -> (reply, err)。超时返回 (None, None)。"""
        try:
            sock.settimeout(wait_s)
            if transport == "udp":
                buf, from_addr = sock.recvfrom(MAX_FRAME)
            else:
                buf = sock.recv(MAX_FRAME)
                from_addr = addr
        except socket.timeout:
            return None, None
        except Exception as e:
            return None, "%s: %s" % (e.__class__.__name__, e)
        if not buf:
            return None, None
        reply = self.record(DIR_IN, buf, from_addr,
                            note="回帧（发送源端口，等待 %.0f ms）" % (wait_s * 1000.0))
        reply["via"] = "socket"
        self.recv_count += 1
        self.reply_count += 1
        return reply, None

    def _wait_listener_reply(self, base_seq, deadline):
        """等参数监听侧出现比 ``base_seq`` 更新的 in 帧 -> reply 或 None。

        参数监听收帧时已经记过日志、也加过 recv_count，这里只把它原样挑出来，
        不再重复计数。
        """
        while True:
            best = None
            for row in self._probe_in_entries():
                try:
                    seq = int(row.get("seq") or 0)
                except (TypeError, ValueError):
                    continue
                if seq > base_seq and (best is None or seq > best[0]):
                    best = (seq, row)
            if best is not None:
                reply = dict(best[1])       # 原样返回，只补一个来源标记
                reply["via"] = "listener"
                self.reply_count += 1
                return reply
            if time.time() >= deadline:
                return None
            time.sleep(0.05)

    def _wait_either(self, sock, transport, addr, wait_s, base_seq):
        """socket 与 listener 同时等，谁先到用谁 -> (reply, err)。"""
        deadline = time.time() + wait_s
        sock_err = None
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                return None, sock_err
            if sock is None:
                time.sleep(min(0.05, remain))
            else:
                # 每 50ms 先试临时端口：对端按源端口回时这里最先到
                reply, err = self._wait_socket_reply(sock, transport, addr,
                                                     min(0.05, remain))
                if reply is not None:
                    return reply, None
                if err is not None:
                    # 临时端口炸了（比如 UDP 收到 ICMP 端口不可达）不该让整次
                    # 发送失败——监听端口那边可能正好有回帧，继续等它。
                    sock_err = err
                    sock = None
            reply = self._wait_listener_reply(base_seq, time.time())
            if reply is not None:
                return reply, None

    def _reply_hint(self, via, transport):
        """等不到回帧时给一句能照着排查的中文说明（不是错误，只是提示）。"""
        ep = self.endpoints()
        bind = _fmt_addr(ep.get("bind")) or "本机监听端口"
        actual = _fmt_addr(ep.get("bind_actual")) or bind
        ips = _local_ipv4()
        # 配置地址不是本机网卡时（换机/笔记本调试最常见），回帧打到那个地址
        # 根本进不了这台机器——必须点明，否则现场只会反复怀疑程序。
        stand = ""
        try:
            host = str((ep.get("bind") or ("", 0))[0])
        except Exception:
            host = ""
        if host and host not in ("0.0.0.0", "") and ips and host not in ips:
            stand = ("配置里的本机地址 %s 不在这台机器的网卡上（本机是 %s），"
                     "对端把回帧发到 %s 是收不到的；要么把 bind 改成 %s 这类"
                     "本机地址，要么确认网线/网段。"
                     % (host, "、".join(ips[:4]), host, ips[0]))
        if via == "socket":
            return ("只等了本次发送的临时端口，没等到回帧。现场协议里对端通常把回帧"
                    "打回本机监听端口 %s，那一帧会被参数监听收走，临时端口收不到；"
                    "把「回帧来源」改成自动（或监听端口）再试。" % actual + stand)
        if via == "listener":
            return ("只等了本机监听端口 %s 上的帧，没等到。若对端是按发送源端口回的，"
                    "这一帧会落在临时端口上；把「回帧来源」改成自动（或临时端口）再试。"
                    % actual + stand)
        return ("回帧可能打到本机监听端口 %s，已被参数监听收走（上面的日志里应能"
                "看到那条 in）；若对端本就不回帧（PLC 19966 只收不发），"
                "日志里那条 out 就是全部。" % actual + stand)

    # ------------------------------------------------------------ 端点
    def endpoints(self):
        try:
            ep = self.endpoints_fn() or {}
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return {}
        return ep

    def target_addr(self, target, host=None, port=None):
        """目标名 → (ip, port)。``host``/``port`` 给了就用它们（自定义地址）。

        上位机不再是 UDP 7125，而是 DZDC 的 C10/C11 TCP（``dzdc.host/dzdc.port``），
        所以 ``sensor`` 优先取端点表里的 ``dzdc``，取不到才回退老的 ``sensor``
        —— 老配置文件里只有 ``peer.sensor_*``，直接报"未配置"会让人以为界面坏了。
        """
        if host:
            try:
                return str(host), int(port or 0)
            except (TypeError, ValueError):
                raise ValueError("端口不是整数：%r" % (port,))
        ep = self.endpoints()
        key = str(target or "plc").strip().lower()
        # 同一目标的候选键，按优先级排列：上位机先看 dzdc，再看废弃的 sensor
        keys = ("dzdc", "sensor") if key == "sensor" else (key,)
        pair = ()
        for k in keys:
            cand = ep.get(k) or ()
            if len(cand) >= 2 and cand[0]:
                pair = cand
                break
        if len(pair) < 2:
            raise ValueError("未配置目标 %s 的地址（上位机看 dzdc.host/dzdc.port，"
                             "PLC 看 peer.plc_ip/peer.plc_port）" % key)
        return str(pair[0]), int(pair[1])

    # ------------------------------------------------------------ 日志
    def record(self, direction, data, addr, note="", ok=True, meta=None):
        """记一条原始帧。``data`` 必须是 bytes（收/发时的原样字节）。"""
        entry = {
            "seq": 0,
            "at": time.time(),
            "at_text": time.strftime("%H:%M:%S", time.localtime()),
            "direction": DIR_OUT if direction == DIR_OUT else DIR_IN,
            "addr": _fmt_addr(addr),
            "bytes": len(data or b""),
            "hex": hex_text(data),
            "text": frame_text(data),
            "v1": _is_v1(data) if data else False,
            "note": note or "",
            "ok": bool(ok),
        }
        if meta:
            entry.update(meta)
        with self._lock:
            self._seq += 1
            entry["seq"] = self._seq
            self._entries.append(entry)
            extra = len(self._entries) - MAX_LOG
            if extra > 0:
                del self._entries[:extra]
        return entry

    def recent(self, limit=50):
        """最近的日志，最新在前。方法名不能叫 log——``self.log`` 是 logger 本身。"""
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(MAX_LOG, limit))
        with self._lock:
            rows = list(self._entries[-limit:])
        rows.reverse()                      # 最新在前，界面直接顺序渲染
        return rows

    def clear(self):
        with self._lock:
            del self._entries[:]
        return {"ok": True, "cleared": True}

    def summary(self):
        with self._lock:
            n = len(self._entries)
            last = dict(self._entries[-1]) if self._entries else None
        return {"entries": n, "sent": self.sent_count,
                "recv": self.recv_count, "replies": self.reply_count,
                "last_error": self.last_error, "last": last}

    # ------------------------------------------------------------ 入帧（由监听器调）
    def on_frame(self, direction, data, addr, note=""):
        """监听器每收到/发出一帧就回调这里。异常必须吞掉，不能影响收帧线程。"""
        try:
            if direction == DIR_IN:
                self.recv_count += 1
            else:
                self.sent_count += 1
            self.record(direction, data, addr, note=note)
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)

    # ------------------------------------------------------------ 手工发送
    def send(self, payload, target="plc", transport="udp", wrap=True,
             wait_ms=800, host=None, port=None, receive=True,
             reply_via="auto"):
        """发一帧并（可选）等回帧。-> 结果 dict（永不含异常，失败写 err）。

        payload : str 正文；``wrap=True`` 时按 v1 帧打包（与 main.sendSanwei 一致）
        transport : "udp"（默认，与 main.py 一致）或 "tcp"
        receive : 是否等回帧；UDP 无连接，等不到就返回 reply=None
        reply_via : 回帧从哪儿等。
            ``"socket"``   只在本次发送的临时 socket 上等（老行为）；
            ``"listener"`` 完全不等临时 socket，只认参数监听收进来的帧；
            ``"auto"``（默认）两者同时等，谁先到用谁。

            ``"auto"`` 是现场需要的默认值：现场协议里对端把回帧打回本机监听
            端口（19967），那一帧是被参数监听收走的，临时 socket 永远等不到；
            反过来有些对端（比如按源端口回的调试工具）只回临时端口。两种都试
            才不会让人以为「发出去了但没回帧」。
        """
        text = "" if payload is None else str(payload)
        if not text.strip():
            return {"ok": False, "err": "发送内容为空"}
        try:
            addr = self.target_addr(target, host=host, port=port)
        except Exception as e:
            return {"ok": False, "err": "%s: %s" % (e.__class__.__name__, e)}

        try:
            if wrap:
                data = luowen_proto.build_v1(text)
            else:
                data = text.encode("utf-8")
        except Exception as e:
            return {"ok": False, "err": "打包失败（正文含非 ASCII 字符时会这样）：%s: %s"
                                         % (e.__class__.__name__, e)}
        if len(data) > MAX_FRAME:
            return {"ok": False, "err": "帧过长（%d 字节 > %d）" % (len(data), MAX_FRAME)}

        transport = str(transport or "udp").strip().lower()
        if transport not in ("udp", "tcp"):
            return {"ok": False, "err": "不支持的传输方式：%s" % transport}
        try:
            wait_s = max(0.05, min(10.0, float(wait_ms) / 1000.0))
        except (TypeError, ValueError):
            wait_s = 0.8

        t0 = time.time()
        sock = None
        reply = None
        err = None
        sock_err = None
        sent_but_reset = None
        # 发送前记下监听侧已有的最新 in 序号，之后只认比它更新的帧，
        # 否则会把上一次的旧帧当成本次的回帧（比没有回帧更误导人）。
        base_seq = 0
        if receive and reply_via in ("listener", "auto"):
            for row in self._probe_in_entries():
                try:
                    base_seq = max(base_seq, int(row.get("seq") or 0))
                except (TypeError, ValueError):
                    continue
        try:
            if transport == "udp":
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.settimeout(wait_s)
                sock.sendto(data, addr)
            else:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(wait_s)
                sock.connect(addr)
                sock.sendall(data)
        except Exception as e:
            # Windows 上 UDP 往一个没人监听的端口 sendto，会把「对方端口不可达」
            # 的 ICMP 直接以 ConnectionResetError/ConnectionRefusedError 的形式
            # 抛回来。这类异常证明报文**已经发出去了**（否则内核不会拿到 ICMP），
            # 报成「发送失败」会让现场以为没发。归到 sent_but_reset，只提示。
            name = e.__class__.__name__
            if transport == "udp" and name in ("ConnectionResetError",
                                               "ConnectionRefusedError",
                                               "ConnectionAbortedError"):
                sent_but_reset = "%s: %s" % (name, e)
            else:
                err = "%s: %s" % (name, e)
        elapsed_ms = (time.time() - t0) * 1000.0

        sent_entry = self.record(DIR_OUT, data, addr,
                                 note="手工发送（%s%s）" % (
                                     transport.upper(),
                                     "，v1 帧" if wrap else "，裸文本"),
                                 ok=err is None,
                                 meta={"transport": transport, "target": str(target)})
        self.sent_count += 1

        # 实际生效的回帧等待方式：非法值一律按 auto（宁可多等一种，也别让人
        # 得到「发了但没回帧」的假结论）。
        via = str(reply_via or "auto").strip().lower()
        if via not in ("socket", "listener", "auto"):
            via = "auto"

        # 等回帧阶段出的问题**不能**算成发送失败。UDP 尤其明显：报文已经
        # 成功发出，只是本地那个端口没人监听，内核回了 ICMP 端口不可达，
        # 下一次 recvfrom 就抛 ConnectionResetError。把它报成「发送失败」
        # 会让现场以为东西没发出去，而抓包明明有——所以单独用 reply_err 表达。
        reply_err = sent_but_reset
        if sock is not None and err is None and receive:
            if via == "listener":
                # 完全不等临时 socket：对端只回监听端口时这里本就没有东西可等
                deadline = time.time() + wait_s
                reply = self._wait_listener_reply(base_seq, deadline)
            elif via == "socket":
                reply, sock_err = self._wait_socket_reply(sock, transport, addr,
                                                          wait_s)
                if sock_err is not None:
                    reply_err = sock_err
            elif sent_but_reset:
                # 这个 socket 上已经拿到 ICMP 错误，继续 recv 只会再抛一次；
                # 改为只等监听侧，避免把 300ms 白等掉两次。
                reply = self._wait_listener_reply(base_seq,
                                                  time.time() + wait_s)
            else:
                reply, sock_err = self._wait_either(sock, transport, addr,
                                                    wait_s, base_seq)
                if sock_err is not None and reply is None:
                    reply_err = sock_err
            if reply is not None:
                elapsed_ms = (time.time() - t0) * 1000.0
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

        if err is not None:
            self.last_error = err
            self.log("通讯调试发送失败：%s" % err)
        elif reply_err is not None:
            self.log("通讯调试：报文已发出，等待回帧时报错（%s）" % reply_err)

        # 等不到回帧时给一句排查提示；对端本来就不回帧（PLC 19966 只收不发）
        # 是正常现象，所以这只是 hint，不能当成错误。
        hint = None
        if receive and err is None and reply is None:
            hint = self._reply_hint(via, transport)

        return {
            "ok": err is None,
            "err": err,
            "target": str(target),
            "addr": _fmt_addr(addr),
            "transport": transport,
            "wrap": bool(wrap),
            "bytes": len(data),
            "hex": hex_text(data),
            "text": text,
            "sent": sent_entry,
            "reply": reply,
            "waited_ms": round(wait_s * 1000.0),
            "elapsed_ms": round(elapsed_ms, 1),
            "reply_via": via,
            "reply_hint": hint,
            # 报文发出成功、但等回帧时报的错（UDP 端口不可达最常见）。
            # ok 仍为 True：东西确实发出去了。
            "reply_err": reply_err,
        }

    # ------------------------------------------------------------ 生成示例帧
    def sample(self, kind="param", target="plc"):
        """给界面「填入示例」用：按程序内格式拼一段可直接发的正文。"""
        kind = str(kind or "param").strip().lower()
        ep = self.endpoints()
        bind = ep.get("bind") or ("192.168.10.232", 19967)
        if kind == "trigger":
            return "F,+70434,1030,"
        if kind == "result":
            return "E,1;1,1,1,1,1,1,1,1;101849,100968,99914,968,2011,31445,32013,31118"
        if kind == "ask":
            return "K,1;%s" % time.strftime("%H%M%S")
        if kind == "ack":
            return "K,2;%s:%s" % (bind[0], bind[1])
        # 默认：参数帧（1 段算法 + 8 段窗口，与上位机下发格式一致）
        return ("K,1;1.6,6,2,0.19,1;"
                "300.5,-300.5,0.25;300.5,-300.5,0.25;300.5,-300.5,0.25;"
                "180.0,-180.0,0.05;1.7,-1.7,0.05;"
                "29.5,-29.5,0.03;29.5,-29.5,0.03;29.5,-29.5,0.03")
