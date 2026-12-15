# -*- coding: utf-8 -*-
"""luowen_proto.py —— UDP 帧协议 v2（向后兼容 v1）。

设计目标（对应调研建议 P1）：
  1. **序号 seq**：每条我方发出的报文带单调递增 seq，对端原样回带 ack_seq。
  2. **确认 ack**：RESULT 发出后等 RESULT_ACK，超时重发；重发耗尽落 outbox。
  3. **CRC16**：替代 `(sum+52)%127` 这种 1 字节弱校验。
  4. **msg_type**：把"触发请求/触发应答/结果/结果应答/心跳"从 payload 字符串里分离出来。
  5. **心跳**：1Hz HEARTBEAT，连续 N 次无 ACK 判离线。

**向后兼容是硬约束**：现场 PLC 程序不能改。因此本模块只做"新格式我方主动使用、
旧格式永远能解析"。解析入口是 `parse()`，它先按 v2 试，失败再按 v1 试。

v2 帧格式（大端，定长头 16 字节）：
    off size  field
    0   2     magic      b"##"
    2   1     version    0x02
    3   1     msg_type   见 MT_*
    4   4     seq        uint32 单调递增
    8   4     ack_seq    uint32 回带"我最近成功处理的对端 seq"，0 表示无
    12  4     payload_len
    16  n     payload    UTF-8
    16+n 2    crc16      CRC-16/CCITT-FALSE，覆盖 byte[2:16+n]
    18+n 2    tail       b"!!"

v1 帧格式（现场旧格式，保持不变）：
    b"##" + struct.pack('i', len(payload)+5) + payload + sumByte(...) + b"!!"
"""

from __future__ import division

import struct
import time

# ---------------------------------------------------------------- 常量
MAGIC = b"##"
TAIL = b"!!"
VERSION_V2 = 0x02

# msg_type
MT_TRIGGER_REQ = 0x01     # 上位机 -> 本机：开始测量
MT_TRIGGER_ACK = 0x02     # 本机 -> 上位机：已受理
MT_RESULT = 0x03          # 本机 -> 上位机：测量结果
MT_RESULT_ACK = 0x04      # 上位机 -> 本机：结果已收到
MT_HEARTBEAT = 0x05       # 双向：存活探测
MT_HEARTBEAT_ACK = 0x06   # 双向：存活应答
MT_ERROR = 0x7F           # 本机 -> 上位机：测量失败/忙

MSG_NAMES = {
    MT_TRIGGER_REQ: "TRIGGER_REQ",
    MT_TRIGGER_ACK: "TRIGGER_ACK",
    MT_RESULT: "RESULT",
    MT_RESULT_ACK: "RESULT_ACK",
    MT_HEARTBEAT: "HEARTBEAT",
    MT_HEARTBEAT_ACK: "HEARTBEAT_ACK",
    MT_ERROR: "ERROR",
}

HEADER_LEN = 16
HEADER_FMT = ">2sBBIII"
V2_MIN_LEN = HEADER_LEN + 2 + 2      # 头 + crc + tail，无 payload 的最小帧


# ---------------------------------------------------------------- CRC16
def _crc16_table():
    table = []
    for i in range(256):
        crc = i << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
        table.append(crc)
    return table


_CRC_TABLE = _crc16_table()


def crc16(data):
    """CRC-16/CCITT-FALSE（poly=0x1021, init=0xFFFF, 不反射, xorout=0）。"""
    crc = 0xFFFF
    for b in data:
        crc = ((crc << 8) & 0xFFFF) ^ _CRC_TABLE[((crc >> 8) ^ b) & 0xFF]
    return crc


# ---------------------------------------------------------------- 构造
def build_v2(msg_type, payload="", seq=0, ack_seq=0, version=VERSION_V2):
    """构造 v2 帧。payload 可以是 str（按 UTF-8 编码）或 bytes。"""
    if isinstance(payload, bytes):
        body = payload
    else:
        body = (payload or "").encode("utf-8")

    head = struct.pack(HEADER_FMT, MAGIC, version, msg_type & 0xFF,
                       seq & 0xFFFFFFFF, ack_seq & 0xFFFFFFFF, len(body))
    covered = head[2:]          # CRC 覆盖 version 起的全部内容，不含 magic
    c = crc16(covered + body)
    return head + body + struct.pack(">H", c) + TAIL


# ---------------------------------------------------------------- 解析
class Frame(object):
    """解析结果。v1 帧的 seq/ack_seq 恒为 0（旧协议没有这两个字段）。"""

    __slots__ = ("ok", "version", "msg_type", "seq", "ack_seq",
                 "payload", "reason", "raw_len")

    def __init__(self, ok, version=0, msg_type=0, seq=0, ack_seq=0,
                 payload="", reason="", raw_len=0):
        self.ok = ok
        self.version = version
        self.msg_type = msg_type
        self.seq = seq
        self.ack_seq = ack_seq
        self.payload = payload
        self.reason = reason
        self.raw_len = raw_len

    @property
    def is_v2(self):
        return self.version == VERSION_V2

    @property
    def type_name(self):
        return MSG_NAMES.get(self.msg_type, "0x%02X" % (self.msg_type or 0))

    def __repr__(self):
        return ("Frame(ok=%r, v=%r, type=%s, seq=%r, ack=%r, payload=%r%s)"
                % (self.ok, self.version, self.type_name, self.seq, self.ack_seq,
                   self.payload, "" if self.ok else ", reason=%r" % (self.reason,)))


def parse_v2(data):
    """只按 v2 解析。任何不符返回 ok=False 的 Frame。**绝不抛异常。**"""
    try:
        n = len(data)
        if n < V2_MIN_LEN:
            return Frame(False, reason="too short: %d < %d" % (n, V2_MIN_LEN), raw_len=n)
        if data[0:2] != MAGIC:
            return Frame(False, reason="bad magic %r" % (data[0:2],), raw_len=n)
        if data[-2:] != TAIL:
            return Frame(False, reason="bad tail %r" % (data[-2:],), raw_len=n)

        magic, ver, mtype, seq, ack, plen = struct.unpack(HEADER_FMT, data[:HEADER_LEN])
        if ver != VERSION_V2:
            return Frame(False, version=ver, reason="not v2 (ver=%d)" % ver, raw_len=n)

        want = HEADER_LEN + plen + 4      # 头 + payload + crc2 + tail2
        if n != want:
            return Frame(False, version=ver, msg_type=mtype, seq=seq,
                         reason="length mismatch: declared=%d actual=%d" % (want, n),
                         raw_len=n)

        body = data[HEADER_LEN:HEADER_LEN + plen]
        crc_got = struct.unpack(">H", data[HEADER_LEN + plen:HEADER_LEN + plen + 2])[0]
        crc_calc = crc16(data[2:HEADER_LEN + plen])
        if crc_got != crc_calc:
            return Frame(False, version=ver, msg_type=mtype, seq=seq,
                         reason="crc mismatch: expect=0x%04X got=0x%04X"
                                % (crc_calc, crc_got), raw_len=n)

        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as e:
            return Frame(False, version=ver, msg_type=mtype, seq=seq,
                         reason="payload not utf-8: %s" % e, raw_len=n)

        return Frame(True, version=ver, msg_type=mtype, seq=seq,
                     ack_seq=ack, payload=text, raw_len=n)
    except Exception as e:
        return Frame(False, reason="parse_v2 exception: %s: %s"
                                 % (e.__class__.__name__, e), raw_len=len(data or b""))


# ---- v1 兼容 -------------------------------------------------------
def legacy_sum_byte(buf):
    """复刻现场 v1 校验：((sum(buf) + 52) % 127) 单字节。"""
    s = 0
    for i in range(len(buf)):
        s += buf[i]
    return ((s + 52) % 127) & 0xFF


def build_v1(payload):
    """构造 v1 帧（与现场 main.sendSanwei 完全一致，供回退/测试用）。

    注意现场原实现用 struct.pack('b', ...)，当余数 >127 时会抛
    struct.error —— 这里用 &0xFF 规避，但**字节值保持等价**（0..126 区间内）。
    """
    b3 = payload.encode("ascii")
    b2 = struct.pack("i", len(b3) + 5)
    b4 = struct.pack("b", legacy_sum_byte(b2 + b3))
    return MAGIC + b2 + b3 + b4 + TAIL


def parse_v1(data):
    """按现场旧格式解析：[##][int32 len=payload+5][payload][1B sum][!!]"""
    try:
        n = len(data)
        if n < 9:
            return Frame(False, reason="v1 too short: %d" % n, raw_len=n)
        if data[0:2] != MAGIC:
            return Frame(False, reason="v1 bad magic", raw_len=n)
        if data[-2:] != TAIL:
            return Frame(False, reason="v1 bad tail", raw_len=n)
        cut = data[2:-2]
        if len(cut) < 6:
            return Frame(False, reason="v1 body too short", raw_len=n)
        declared = struct.unpack("i", cut[0:4])[0]
        if declared != len(cut):
            return Frame(False, reason="v1 len mismatch: declared=%d actual=%d"
                                      % (declared, len(cut)), raw_len=n)
        if legacy_sum_byte(cut[:-1]) != cut[-1]:
            return Frame(False, reason="v1 checksum mismatch", raw_len=n)
        text = cut[4:-1].decode("ascii")
        return Frame(True, version=1, msg_type=0, payload=text, raw_len=n)
    except Exception as e:
        return Frame(False, reason="parse_v1 exception: %s: %s"
                                 % (e.__class__.__name__, e), raw_len=len(data or b""))


def parse(data):
    """统一入口：先试 v2，失败再试 v1。返回 Frame（永不抛异常）。"""
    if data is None:
        return Frame(False, reason="data is None")
    v2 = parse_v2(data)
    if v2.ok:
        return v2
    # 可能是旧格式；若旧格式也不成，返回 v2 的原因（更具体）
    v1 = parse_v1(data)
    if v1.ok:
        return v1
    return v2 if v2.reason else v1


# ---------------------------------------------------------------- seq 分配
class SeqCounter(object):
    """单调递增 seq。可从持久化值恢复，保证重启不回退（幂等前提）。"""

    def __init__(self, start=0):
        self._v = int(start) & 0xFFFFFFFF

    def next(self):
        self._v = (self._v + 1) & 0xFFFFFFFF
        if self._v == 0:            # 永不使用 0，0 表示"无 ack"
            self._v = 1
        return self._v

    @property
    def value(self):
        return self._v


# ---------------------------------------------------------------- 去重窗口
class DedupeWindow(object):
    """接收侧幂等去重：seq <= last_seq 视为重复，直接回 ACK 不重新测量。

    用滑动窗口而非只记 last_seq，是为了允许 UDP 乱序（少量）。
    v1 帧没有 seq，`is_duplicate` 对 seq=0 恒返回 False。
    """

    def __init__(self, size=64):
        self.size = size
        self._seen = {}          # seq -> time
        self.last_seq = 0

    def is_duplicate(self, seq):
        if not seq:
            return False
        if seq <= self.last_seq and seq not in self._seen:
            # 比水位线更旧且不在窗口里 → 已完成过，重复
            return True
        if seq in self._seen:
            return True
        return False

    def remember(self, seq):
        if not seq:
            return
        self._seen[seq] = time.time()
        if seq > self.last_seq:
            self.last_seq = seq
        # 修剪
        if len(self._seen) > self.size * 2:
            cutoff = self.last_seq - self.size
            for k in list(self._seen.keys()):
                if k <= cutoff:
                    del self._seen[k]


# ---------------------------------------------------------------- 重发策略
def backoff_delays(base_ms=200, attempts=3, factor=2.0, max_ms=30000):
    """指数退避序列（毫秒）：200, 400, 800...

    语义对齐 pymodbus 的 reconnect_delay→reconnect_delay_max
    与 python-snap7 的 retry_delay/backoff_factor/max_delay。
    """
    out = []
    d = base_ms
    for _ in range(max(0, attempts)):
        out.append(min(d, max_ms))
        d = d * factor
    return out


class RetrySender(object):
    """带 ack 等待与重发的发送器（同步、非阻塞调用方除外）。

    send_fn(bytes) -> None  实际发包回调
    wait_ack_fn(timeout_s) -> bool  等待对端 ack 的回调（由调用方实现，可为 None）
    """

    def __init__(self, send_fn, wait_ack_fn=None, attempts=3, base_ms=200):
        self.send_fn = send_fn
        self.wait_ack_fn = wait_ack_fn
        self.attempts = attempts
        self.delays = backoff_delays(base_ms, attempts)

    def send_with_retry(self, frame_bytes):
        """返回 (ok, attempts_used, reason)。全部失败返回 ok=False。"""
        if self.send_fn is None:
            return False, 0, "no send_fn"
        last = ""
        for i in range(self.attempts):
            try:
                self.send_fn(frame_bytes)
            except Exception as e:
                last = "send failed: %s: %s" % (e.__class__.__name__, e)
                continue
            if self.wait_ack_fn is None:
                return True, i + 1, "sent (no ack required)"
            try:
                if self.wait_ack_fn(self.delays[i] / 1000.0):
                    return True, i + 1, "acked"
                last = "ack timeout after %dms" % self.delays[i]
            except Exception as e:
                last = "wait_ack failed: %s: %s" % (e.__class__.__name__, e)
        return False, self.attempts, last or "retry exhausted"


# ---------------------------------------------------------------- 状态机
ST_INIT = "INIT"
ST_IDLE = "IDLE"
ST_BUSY = "BUSY"
ST_SEND_RESULT = "SEND_RESULT"
ST_WAIT_ACK = "WAIT_ACK"
ST_FAULT = "FAULT"
ST_SHUTDOWN = "SHUTDOWN"

ALL_STATES = (ST_INIT, ST_IDLE, ST_BUSY, ST_SEND_RESULT,
              ST_WAIT_ACK, ST_FAULT, ST_SHUTDOWN)


class LinkStateMachine(object):
    """链路状态机：只管"链路健康 + 在途请求"，不碰业务逻辑。

    迁移表：
        INIT         --bind_ok-->      IDLE
        IDLE         --on_trigger-->   BUSY
        BUSY         --measure_done->  SEND_RESULT
        SEND_RESULT  --sent-->         WAIT_ACK
        WAIT_ACK     --on_ack-->       IDLE
        WAIT_ACK     --retry_exhaust-> IDLE(落 outbox)
        任意         --hb_timeout-->   FAULT
        FAULT        --hb_ok-->        IDLE
        任意         --shutdown-->     SHUTDOWN
    """

    def __init__(self, hb_miss_limit=3):
        self.state = ST_INIT
        self.hb_miss_limit = hb_miss_limit
        self.hb_miss = 0
        self.history = []            # [(ts, from, to, event)]

    def _go(self, to, event=""):
        frm = self.state
        if frm == to:
            return
        self.state = to
        self.history.append((time.time(), frm, to, event))
        if len(self.history) > 200:
            del self.history[:100]

    # ---- 对外事件
    def bind_ok(self):
        if self.state == ST_INIT:
            self._go(ST_IDLE, "bind_ok")

    def on_trigger(self):
        """返回 True 表示可以受理本次触发。"""
        if self.state in (ST_IDLE,):
            self._go(ST_BUSY, "trigger")
            return True
        return False

    def measure_done(self):
        if self.state == ST_BUSY:
            self._go(ST_SEND_RESULT, "measure_done")

    def sent(self):
        if self.state == ST_SEND_RESULT:
            self._go(ST_WAIT_ACK, "sent")

    def on_ack(self):
        self.hb_miss = 0
        if self.state == ST_WAIT_ACK:
            self._go(ST_IDLE, "ack")

    def retry_exhausted(self):
        if self.state == ST_WAIT_ACK:
            self._go(ST_IDLE, "retry_exhausted_outbox")

    def on_heartbeat_ok(self):
        self.hb_miss = 0
        if self.state == ST_FAULT:
            self._go(ST_IDLE, "hb_recovered")

    def on_heartbeat_miss(self):
        self.hb_miss += 1
        if self.hb_miss >= self.hb_miss_limit and self.state != ST_SHUTDOWN:
            self._go(ST_FAULT, "hb_miss=%d" % self.hb_miss)

    def shutdown(self):
        self._go(ST_SHUTDOWN, "shutdown")

    @property
    def can_accept_trigger(self):
        return self.state == ST_IDLE

    def snapshot(self):
        return {"state": self.state, "hb_miss": self.hb_miss,
                "last_transitions": self.history[-8:]}
