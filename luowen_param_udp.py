# -*- coding: utf-8 -*-
"""页面进程的 UDP 参数监听：把上位机下发的参数帧收进来。

为什么需要它
------------
旧链路 ``main.py`` 在收到 PLC 的 ``F`` 触发后，会向上位机发 ``K,1;<id>``
取回一帧参数文本（含 8 组公差窗口）再测量。页面链路以前完全不监听 UDP，
所以页面上看到的参数永远是「界面保存值」，与现场实际下发的窗口脱节。

这个模块只做一件事：**监听 → 解析 → 回调**。解析交给
``luowen_param.parse_param_text``（与 main.py 同一套函数），本模块不重复
实现任何参数语义。

线程模型
--------
**接收与测量分离**，这是现场节拍的关键：

* ``lw-param-udp`` 只负责 ``recvfrom`` 与解析。收到 ``F`` 触发帧就投进队列
  立即返回，绝不在这里测量。
* ``lw-param-work`` 逐个取出触发任务做测量，拿到结果再回发。

为什么必须分开：一次测量要串 ``C10 取参数(TCP, ≤dzdc.timeout_s)`` +
``取数(HTTP, ≤http.timeout_s)`` + ``C11 回结果(TCP)``，最坏二三十秒。若在
收包线程里同步做，这段时间 ``recvfrom`` 完全不转，19967 上新来的参数帧
会被内核缓冲吞掉——现场表现是「连着测几件之后参数就不更新了」。

``stop()`` 置标志并 join 两个线程，进程退出不会挂住。

兼容
----
现场 Python 3.6.5：只用 socket / threading / time，不用 dataclass。
"""

import queue
import socket
import threading
import time

import luowen_param
import luowen_proto

__all__ = ["ParamListener"]

#: 单帧最大长度；参数帧只有几百字节，4096 足够且能挡住误发的大包
MAX_FRAME = 4096


class ParamListener(object):
    """UDP 参数帧监听器。

    参数
    ----
    hub : luowen_param.ParamHub
        解析成功后写进这里，页面通过 ``hub.snapshot()`` 读。
    on_trigger : callable(tan_zhen, request_id, addr) -> str or None
        收到 ``F`` 触发帧时调用；返回非空字符串则按原样回给发送方
        （通常是 ``"E,<总判>;..."`` 报文）。回调抛异常会被吞掉并记日志。
    bind_ip / bind_port : str / int
        监听地址，取自设置里的 ``udp.bind_ip`` / ``udp.bind_port``。
    logger : callable(str)
    reply_trigger : bool
        是否把 on_trigger 的返回值回发（关掉就只测量不上报）。
    on_frame : callable(direction, data, addr, note) or None
        每收到/每发出一帧就回调（``direction`` 是 ``"in"``/``"out"``，
        ``data`` 是**原样字节**）。页面用它把真实收发的帧显示到
        「通讯调试」里；回调抛异常必须被吞掉，不能影响收帧线程。
    """

    def __init__(self, hub, on_trigger=None, bind_ip="0.0.0.0", bind_port=19967,
                 logger=None, reply_trigger=True, on_frame=None):
        self.hub = hub
        self.on_trigger = on_trigger
        self.on_frame = on_frame        # callable(direction, data, addr, note)
        self.bind_ip = bind_ip or "0.0.0.0"
        self.bind_port = int(bind_port or 0)
        # 实际绑上的地址：配置地址不在本机网卡时会退回 0.0.0.0，见 start()
        self.bind_actual = self.bind_ip
        self.reply_trigger = bool(reply_trigger)
        self.log = logger or (lambda _m: None)

        self._sock = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        # 触发任务队列 + 工作线程：收包线程只投递，测量在 lw-param-work 里做。
        # 深度 8 够用：PLC 是「测完一件再发下一次」，攒满说明测量已经严重滞后，
        # 这时丢新触发比排一长队更安全（排队的结果是越测越落后，最后全是旧件的数）。
        self._trig_q = queue.Queue(maxsize=8)
        self._work = None
        self.last_error = None
        self.last_frame_at = 0.0
        self.last_frame_from = ""
        self.trigger_count = 0
        self.trigger_dropped = 0
        self.param_count = 0
        self.reject_count = 0
        self.bound = False

    # ------------------------------------------------------------ 生命周期
    def start(self):
        """绑端口并起接收线程 -> bool。绑不上只记日志，不阻断界面启动。

        配置的 ``bind_ip`` 若不在本机网卡上（现场换机、临时用笔记本调试时最
        常见），Windows 会报 ``WinError 10049 地址无效``，整个监听起不来 ——
        此时对端把回帧打回 ``bind_ip:bind_port`` 本机收不到，表现就是「发得
        出去、收不到回帧」。所以这里退回 ``0.0.0.0`` 同端口再绑一次：能收到
        任何网卡上的帧，比完全不监听强；真实的绑定地址记在 ``bind_actual``。
        """
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
            except Exception:
                pass
            sock.bind((self.bind_ip, self.bind_port))
            self.bind_actual = self.bind_ip
            sock.settimeout(0.5)
        except Exception as e:
            first_err = "%s: %s" % (e.__class__.__name__, e)
            try:
                if sock is not None:
                    sock.close()
            except Exception:
                pass
            sock = None
            if self.bind_ip not in ("0.0.0.0", ""):
                try:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    try:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF,
                                        1 << 20)
                    except Exception:
                        pass
                    sock.bind(("0.0.0.0", self.bind_port))
                    sock.settimeout(0.5)
                    self.bind_actual = "0.0.0.0"
                    self.last_error = None
                    self.log("UDP 参数监听：%s:%s 不是本机地址（%s），已退回 "
                             "0.0.0.0:%s 监听。上位机/PLC 请把回帧发到本机实际"
                             "网卡地址的这个端口。"
                             % (self.bind_ip, self.bind_port, first_err,
                                self.bind_port))
                except Exception as e2:
                    try:
                        if sock is not None:
                            sock.close()
                    except Exception:
                        pass
                    sock = None
                    self.last_error = "%s: %s" % (e2.__class__.__name__, e2)
            if sock is None:
                if not self.last_error:
                    self.last_error = first_err
                self.log("UDP 参数监听绑定失败（%s:%s）：%s"
                         % (self.bind_ip, self.bind_port, self.last_error))
                return False

        self._sock = sock
        self.bound = True
        self._stop.clear()
        self._work = threading.Thread(target=self._work_loop, name="lw-param-work")
        self._work.daemon = True
        self._work.start()
        self._thread = threading.Thread(target=self._loop, name="lw-param-udp")
        self._thread.daemon = True
        self._thread.start()
        self.log("UDP 参数监听已启动：%s:%s" % (self.bind_ip, self.bind_port))
        return True

    def stop(self, timeout=2.0):
        self._stop.set()
        # 投一个哨兵把工作线程从 get() 上叫醒（队列满时也照样往下走）
        try:
            self._trig_q.put_nowait(None)
        except Exception:
            pass
        for t in (self._thread, self._work):
            if t is not None:
                try:
                    t.join(timeout)
                except Exception:
                    pass
        self._thread = None
        self._work = None
        sock = self._sock
        self._sock = None
        self.bound = False
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    # ------------------------------------------------------------ 接收循环
    def _loop(self):
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                data, addr = sock.recvfrom(MAX_FRAME)
            except socket.timeout:
                continue
            except OSError:
                # stop() 关掉 socket 会让 recvfrom 抛 OSError，正常退出
                return
            except Exception as e:
                self.last_error = "%s: %s" % (e.__class__.__name__, e)
                self.log("UDP 收帧异常：%s" % self.last_error)
                continue
            try:
                self._handle(data, addr)
            except Exception as e:
                self.last_error = "%s: %s" % (e.__class__.__name__, e)
                self.log("UDP 帧处理异常：%s" % self.last_error)

    def _work_loop(self):
        """逐个执行触发任务。慢没关系，只要不挡住 recvfrom。"""
        while not self._stop.is_set():
            try:
                item = self._trig_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:            # stop() 投的哨兵
                return
            if self._stop.is_set():
                return
            tan_zhen, req_id, addr = item
            payload = None
            if self.on_trigger is not None:
                try:
                    payload = self.on_trigger(tan_zhen, req_id, addr)
                except Exception as e:
                    self.last_error = "%s: %s" % (e.__class__.__name__, e)
                    self.log("触发测量异常：%s" % self.last_error)
            if payload and self.reply_trigger:
                self._reply(addr, payload)
            # 回发完才取下一件：PLC 是「测完再触发」，这里串行正好对应现场节拍

    def _handle(self, data, addr):
        text = _frame_text(data)
        # 先记原始帧再解析：被拒的帧也要能在「通讯调试」里看到，
        # 否则现场只看到"没有参数更新"，却查不出到底收到了什么。
        self._emit("in", data, addr, "收到" if text else "未识别帧")
        if not text:
            self.reject_count += 1
            return
        self.last_frame_at = time.time()
        self.last_frame_from = "%s:%s" % (addr[0], addr[1])

        parts = text.split(",")
        head = parts[0].strip()

        # 触发帧：F,<tan_zhen*1000>,<id>
        if head in ("F", "f"):
            tan_zhen, req_id = luowen_param.parse_trigger_text(text)
            self.trigger_count += 1
            # 只投递，不在这里测量：见模块头的线程模型说明。
            try:
                self._trig_q.put_nowait((tan_zhen, req_id, addr))
            except queue.Full:
                self.trigger_dropped += 1
                self.log("触发队列已满（测量跟不上），丢弃本次触发：来自 %s:%s"
                         % (addr[0], addr[1]))
            return

        # 参数帧：K,2;... 或裸的 "<jianju>,<cutD>,..."
        ok, snap, missing = self.hub.update_from_text(text, source="udp")
        if ok:
            self.param_count += 1
            if missing:
                self.log("参数帧已更新，缺窗口：%s" % "、".join(missing))
        else:
            self.reject_count += 1
        return

    def _reply(self, addr, payload):
        sock = self._sock
        if sock is None:
            return
        try:
            buf = luowen_proto.build_v1(str(payload))
        except Exception:
            buf = str(payload).encode("utf-8", "replace")
        ok = True
        try:
            sock.sendto(buf, addr)
        except Exception as e:
            ok = False
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            self.log("回发结果失败：%s" % self.last_error)
        self._emit("out", buf, addr, "回发结果" if ok else "回发结果（发送失败）")

    def _emit(self, direction, data, addr, note):
        """回调页面记日志。**任何异常都吞掉**：收帧线程绝不能因为界面出问题而停。"""
        cb = self.on_frame
        if cb is None:
            return
        try:
            cb(direction, data, addr, note)
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            self.log("通讯日志回调异常：%s" % self.last_error)

    # ------------------------------------------------------------ 状态
    def status(self):
        snap = None
        try:
            snap = self.hub.snapshot()
        except Exception:
            snap = None
        return {
            "bound": bool(self.bound),
            "bind": "%s:%s" % (self.bind_ip, self.bind_port),
            "bind_actual": "%s:%s" % (self.bind_actual, self.bind_port),
            "reply_trigger": bool(self.reply_trigger),
            "last_error": self.last_error,
            "last_frame_at": self.last_frame_at,
            "last_frame_from": self.last_frame_from,
            "trigger_count": self.trigger_count,
            "trigger_dropped": self.trigger_dropped,
            "trigger_pending": self._trig_q.qsize(),
            "param_count": self.param_count,
            "reject_count": self.reject_count,
            "snapshot": snap.as_dict() if snap is not None else None,
        }


def _frame_text(data):
    """把收到的字节变成参数文本。

    优先按 v1 帧（``##`` … ``!!``）解，失败就把原始字节按 UTF-8 解——
    现场上位机有时直接发裸文本，两种都要认。
    """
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
