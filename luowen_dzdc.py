# -*- coding: utf-8 -*-
"""上位机 DZDC 的 C10 / C11 通讯（TCP 短连接）。

为什么单独一个模块
------------------
现场上位机从「UDP 7125 收 K,1 / K,2」换成了「TCP 收 C10 / C11」。协议本身很短
（纯文本、无长度字段、以 ``@#$`` 收尾），但它有三个坑，散在 luowen_ui 里迟早写错：

1. **短连接**：每条报文一次 connect → sendall → 读到 ``@#$`` 为止 → close。
   不是长连接，也不许复用 socket（上位机那边就是按短连接实现的）。
2. **C11 字段顺序是「大径、中径、小径」**，而程序内部按 Di/Zhong/Ding 存。
   照抄现场 main.py 会把这个顺序写反，还会把 sendLuoDiGao 重复填 8 次
   （那是复制粘贴 bug），所以这里统一在 ``c11_values`` 里做一次重排。
3. **绝不能抛异常给调用方**：上位机没启动、网线没插、回帧半截，都必须变成
   「失败 + 一句中文原因」返回，让测量流程能带着告警继续跑，而不是整轮崩掉。

协议（已与附件 TCP 版 main.py 及 xlsx 核对）
-------------------------------------------
请求 C10::

    ##C10;<产品编号>;@#$

响应 C10::

    ##C10;<产品编号>;<防干扰间距>;<截取起始点>;<判断个数>;<截图比例>;
          <类型>;<标签>;<8 组 上限,下限,补偿>;@#$

上传 C11::

    ##C11;<产品编号>;大径;中径;小径;高差;间距;夹角1;夹角2;夹角3;<图片绝对路径>;@#$

响应 C11::

    ##C11;OK;@#$          成功
    ##C11;001;@#$         报文格式错误
    ##C11;002;@#$         报文处理异常

约定
----
* 只用标准库，Python 3.6 兼容（不用 dataclass / 海象运算符 / PEP-585）。
* ``open()`` 一律显式 ``encoding``（本模块只读图片是否存在，不读文本内容）。
* 收发原始帧原样带出去（``raw_request`` / ``raw_response``），由调用方
  ``CommTester.record`` 落日志，界面才看得到真实字节。
"""

from __future__ import print_function

import socket
import time

__all__ = [
    "C10_PREFIX",
    "C11_PREFIX",
    "TERMINATOR",
    "MAX_FRAME",
    "C11_FIELDS",
    "DzdcClient",
    "c11_values",
    "parse_c11_reply",
]

C10_PREFIX = "##C10"
C11_PREFIX = "##C11"
#: 我们**发出去**的帧一律用完整的 ``@#$`` 收尾（与 xlsx 协议样例一致）。
TERMINATOR = "@#$"
#: 但我们**收进来**的帧不能只认 ``@#$``。
#: 现场有上位机回 ``##C11;OK;@#``（少最后一个 ``$``），也有反过来的写法；
#: 只认 ``@#$`` 会让「回帧明明已经到齐」的报文明明在缓冲区里，却一直等不到
#: 结束符，直到 socket 超时，报出「在 5.0s 内没有回完整报文」——看起来像
#: 上位机没回，实际上回得很及时。``@#`` 是两者的公共前缀，校验/截断都按它做。
TERMINATOR_TAIL = "@#"

#: 单帧读取上限。C10 回帧含 8 组窗口，正常 200 字节以内；
#: 8KB 是给「上位机多吐了点东西」留的余量，超了就按失败处理，避免无限读。
MAX_FRAME = 8192

#: C11 上传的 8 个测量值，**顺序即协议顺序**（大径在前、小径在后）。
#: 程序内部叫 Di/Zhong/Ding，含义分别是小径/中径/大径，所以顺序必须是
#: 大径(Ding) → 中径(Zhong) → 小径(Di)，照抄内部字段顺序会反。
C11_FIELDS = (
    ("大径", "sendLuoDingGao"),
    ("中径", "sendLuoZhongGao"),
    ("小径", "sendLuoDiGao"),
    ("高差", "sendLuoGaoCha"),
    ("间距", "sendLuoJianju"),
    ("夹角1", "sendLuoJiaJiao1"),
    ("夹角2", "sendLuoJiaJiao2"),
    ("夹角3", "sendLuoJiaJiao3"),
)


#: values(dict) 的键名 -> C11 的 8 个位置，顺序即协议顺序。
#: luowen_measure 产出的键名是 luo_di_gao(小径)/luo_ding_gao(大径)/
#: luo_zhong_gao_reported(中径)…，与协议顺序（大→中→小）不同，必须显式映射；
#: 直接 list(dict) 拿到的是键名，正是 F4「八值恒为 0.0000」的根因。
C11_VALUE_KEYS = (
    "luo_ding_gao",
    "luo_zhong_gao_reported",
    "luo_di_gao",
    "luo_gao_cha",
    "luo_jianju",
    "jiajiao1",
    "jiajiao2",
    "jiajiao3",
)


def _fmt_num(value):
    """协议里数值统一 4 位小数（与现场 main.py 的 %.4f 一致）。

    转不成就返回 ``None``，**不再**无声地变成 ``"0.0000"``——那种「真值 99.9、
    发出去 0.0000、还没人知道」的静默降级正是 F4 藏了这么久的原因。调用方
    （build_c11）负责记日志并决定补 0。
    """
    try:
        return "%.4f" % float(value)
    except (TypeError, ValueError):
        return None


def c11_values_from(values):
    """把 list/tuple/dict 统一成 C11 的 8 个位置（协议顺序）。

    dict 按 :data:`C11_VALUE_KEYS` 取，取不到给 ``None``（由调用方决定补 0 并
    记日志）；list/tuple 按位置取。返回长度恒为 8。
    """
    if isinstance(values, dict):
        return [values.get(key) for key in C11_VALUE_KEYS]
    seq = list(values or [])
    return [seq[i] if i < len(seq) else None for i in range(len(C11_FIELDS))]


def c11_values(lw):
    """从测量结果对象取 C11 的 8 个值 -> ``[大径, 中径, 小径, 高差, 间距, 夹角1..3]``。

    ``lw`` 是 ``Algrm_Luowen`` 的实例（现场字段名 sendLuoXxx）。取不到就填 0，
    绝不抛异常——上传失败比测量失败轻，但不能因为缺一个字段就整轮崩掉。
    """
    out = []
    for _label, attr in C11_FIELDS:
        out.append(getattr(lw, attr, 0.0))
    return out


def _strip_terminator(text):
    """去掉正文末尾的结束符（``@#$``、``@#`` 都认，带不带 ``$`` 现场都有）。

    统一从这里做，避免 ``parse_c11_reply`` 与 ``_c10_label`` 各写一份
    ``endswith`` 判断——改一处漏一处时，C10 能解析而 C11 报错这类怪毛病
    最难查。
    """
    body = str(text or "").strip()
    for tail in (TERMINATOR, TERMINATOR_TAIL):
        if body.endswith(tail):
            return body[:-len(tail)].strip()
    return body


def parse_c11_reply(text):
    """解析 C11 回帧 -> ``(ok, code, msg)``。

    ``code`` 是上位机给的原始状态串（``OK`` / ``001`` / ``002``），``msg`` 是
    给操作员看的中文说明。格式完全不对时 ``code`` 为空、``ok=False``。
    """
    raw = str(text or "").strip()
    if not raw:
        return False, "", "上位机没有回帧（连接成功但没收到 @#$ 结束符）"
    body = _strip_terminator(raw)
    parts = [p.strip() for p in body.split(";")]
    if not parts or not parts[0].upper().startswith(C11_PREFIX):
        return False, "", "回帧不是 C11 格式：%s" % _brief(raw)
    code = ""
    for seg in parts[1:]:
        if seg:
            code = seg
            break
    if code.upper() == "OK":
        return True, "OK", "上位机已接收测量结果"
    if code == "001":
        return False, "001", "上位机报「报文格式错误」（001）：检查字段个数与分隔符"
    if code == "002":
        return False, "002", "上位机报「报文处理异常」（002）：把原始帧发给上位机排查"
    if not code:
        return False, "", "C11 回帧里没有状态段：%s" % _brief(raw)
    return False, code, "上位机回了未知状态 %r：%s" % (code, _brief(raw))


def _brief(text, limit=160):
    """日志里别贴整帧（可能含路径），截断即可。"""
    s = str(text or "").replace("\r", " ").replace("\n", " ")
    return s if len(s) <= limit else s[:limit] + "..."


class DzdcClient(object):
    """DZDC 上位机客户端（C10 取参数 / C11 回结果，均为 TCP 短连接）。

    ``host``/``port``/``timeout`` 由调用方从设置里现取，改完地址重新构造一个
    实例即可；本类不读配置文件，也不缓存连接。
    """

    def __init__(self, host="127.0.0.1", port=7122, timeout=5.0, logger=None):
        self.host = str(host or "127.0.0.1").strip() or "127.0.0.1"
        try:
            self.port = int(port)
        except (TypeError, ValueError):
            self.port = 7122
        if not (0 < self.port < 65536):
            self.port = 7122
        try:
            self.timeout = float(timeout)
        except (TypeError, ValueError):
            self.timeout = 5.0
        if self.timeout <= 0:
            self.timeout = 5.0
        self.log = logger or (lambda _m: None)
        # 最近一次收发的原始帧，供调用方落日志/排查（失败时也保留）
        self.last_request = ""
        self.last_response = ""
        self.last_error = None
        self.query_count = 0
        self.upload_count = 0

    # ------------------------------------------------------------ 地址
    def addr_text(self):
        return "%s:%d" % (self.host, self.port)

    def same_as(self, host, port, timeout=None):
        """地址是否与给定值一致（refresh_runtime 用它判断要不要重建实例）。"""
        try:
            if str(host or "").strip() != self.host:
                return False
            if int(port) != self.port:
                return False
            if timeout is not None and abs(float(timeout) - self.timeout) > 1e-9:
                return False
        except (TypeError, ValueError):
            return False
        return True

    # ------------------------------------------------------------ 组帧（纯函数）
    def build_c10(self, prod_no):
        """C10 请求正文：``##C10;<产品编号>;@#$``。"""
        no = str(prod_no or "").strip()
        return "%s;%s;%s" % (C10_PREFIX, no, TERMINATOR)

    def build_c11(self, prod_no, values, image_path):
        """C11 上传正文：``##C11;<编号>;大径;中径;小径;高差;间距;夹角1..3;<图片路径>;@#$``。

        ``values`` 两种入参：
        - list/tuple：按 ``C11_FIELDS`` 的位置取，少给的位补 0（保持旧行为）；
        - dict：按 :data:`C11_VALUE_KEYS` 取（键名是 luowen_measure 的字段名）。
          缺键/非数值一律补 0，但**必须留痕**（日志 + ``last_error``）——静默
          填 0 会让「真值 99.9、发出去 0.0000」这种事故无声无息。
        """
        no = str(prod_no or "").strip()
        is_map = isinstance(values, dict)
        raw_vals = c11_values_from(values)
        parts = [C11_PREFIX, no]
        bad = []
        for idx in range(len(C11_FIELDS)):
            label = C11_FIELDS[idx][0]
            one = _fmt_num(raw_vals[idx] if idx < len(raw_vals) else 0.0)
            if one is None:
                # list 入参少给的位沿用旧行为（补 0 不吭声）；dict 入参缺键必须报。
                if is_map:
                    if raw_vals[idx] is None:
                        bad.append("%s（键 %s 缺失）" % (label, C11_VALUE_KEYS[idx]))
                    else:
                        bad.append("%s（值 %r 不是数值）" % (label, raw_vals[idx]))
                one = "0.0000"
            parts.append(one)
        if bad:
            msg = "C11 有 %d 个位置按 0 上报：%s" % (len(bad), "、".join(bad))
            self.last_error = msg
            self.log(msg)
        parts.append(str(image_path or ""))
        parts.append(TERMINATOR)
        return ";".join(parts)

    # ------------------------------------------------------------ 收发
    def _transact(self, request, what):
        """发一帧、读到 ``@#$`` 为止 -> ``(ok, response_or_err, req, resp)``。

        短连接：每次新建 socket，无论成功失败都在 finally 里 close。
        任何异常都转成 ``(False, 中文原因, req, 已收到的部分)``，绝不外抛。
        """
        self.last_request = request
        self.last_response = ""
        self.last_error = None
        data = request.encode("utf-8")
        # buf 必须在 try 之前定义：连接阶段就失败时走 except，那里还要用 buf
        # 把「已收到的部分」带回给诊断信息（原先这里是个只声明不追加的 chunks，
        # 导致失败时 last_response 永远是空串，现场看不到对端到底回了什么）。
        buf = b""
        sock = None
        t0 = time.time()
        try:
            sock = socket.create_connection((self.host, self.port),
                                            timeout=self.timeout)
            sock.settimeout(self.timeout)
            sock.sendall(data)
            while True:
                if time.time() - t0 > self.timeout:
                    raise socket.timeout("总耗时超过 %.1fs" % self.timeout)
                chunk = sock.recv(1024)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_FRAME:
                    raise ValueError("回帧超过 %d 字节仍未出现结束符 %s"
                                     % (MAX_FRAME, TERMINATOR))
                if TERMINATOR_TAIL.encode("utf-8") in buf:
                    break
            text = buf.decode("utf-8", "replace")
            self.last_response = text
            if TERMINATOR_TAIL not in text:
                raise ValueError("回帧没有结束符 %s（可能上位机没按 %s 协议回）"
                                 % (TERMINATOR, what))
            return True, text, request, text
        except socket.timeout:
            self.last_error = ("%s 超时：%s 在 %.1fs 内没有回完整报文"
                               % (what, self.addr_text(), self.timeout))
        except (socket.error, OSError) as e:
            self.last_error = ("%s 连不上 %s：%s（上位机没启动 / IP 端口不对 / "
                               "防火墙挡了）" % (what, self.addr_text(), e))
        except Exception as e:
            self.last_error = "%s 失败：%s: %s" % (what, e.__class__.__name__, e)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
        # 超时/断开时 buf 里可能已经落了一部分正文，如实带回去
        if not self.last_response and buf:
            self.last_response = buf.decode("utf-8", "replace")
        self.log(self.last_error or "")
        return False, self.last_error, request, self.last_response

    # ------------------------------------------------------------ C10
    def query_params(self, prod_no):
        """向 DZDC 要参数（C10）-> ``(ok, dict_or_err_msg, raw_request, raw_response)``。

        成功时第二个返回值是 :func:`parse_c10` 的结果字典，形如::

            {"prod_no": "1001", "algo": {...}, "windows": {...},
             "labels": "...", "missing": [...], "error": None, "raw": "..."}

        失败时第二个返回值是**中文原因字符串**（调用方直接当告警显示）。
        """
        self.query_count += 1
        request = self.build_c10(prod_no)
        ok, resp_or_err, raw_req, raw_resp = self._transact(request, "C10 取参数")
        if not ok:
            return False, resp_or_err, raw_req, raw_resp
        parsed = self.parse_c10(raw_resp)
        if parsed.get("error"):
            self.last_error = parsed["error"]
            return False, parsed["error"], raw_req, raw_resp
        if str(prod_no or "").strip() and parsed.get("prod_no") \
                and str(parsed["prod_no"]).strip() != str(prod_no).strip():
            # 编号不一致：报出来但不判失败——现场偶有上位机回默认模板，
            # 直接把参数作废会让整批工件没法测，这里降级成告警更实用。
            self.log("C10 回帧的产品编号 %r 与请求的 %r 不一致（已按回帧参数使用）"
                     % (parsed["prod_no"], prod_no))
            parsed["prod_no_mismatch"] = True
        return True, parsed, raw_req, raw_resp

    def parse_c10(self, text):
        """解析 C10 回帧 -> dict（字段名与 luowen_param 完全一致，不另造一套）。

        实现上直接复用 ``luowen_param.parse_c10_text``：那里已经处理了
        「按 ; 切后丢首段、尾部 @#$ 丢弃、索引 0=编号 7..14=八组窗口」，
        再抄一遍必然走样。这里只加上协议层才关心的标签与错误口径。
        """
        out = {"prod_no": "", "algo": {}, "windows": {}, "labels": "",
               "missing": [], "error": None, "raw": str(text or "")}
        try:
            import luowen_param
        except Exception as e:
            out["error"] = "参数解析模块不可用：%s" % (e,)
            return out
        try:
            parsed = luowen_param.parse_c10_text(text)
        except Exception as e:
            out["error"] = "C10 回帧解析异常：%s: %s" % (e.__class__.__name__, e)
            return out
        out["prod_no"] = parsed.prod_no
        out["algo"] = dict(parsed.algo)
        out["windows"] = dict((k, list(v)) for k, v in parsed.windows.items())
        out["missing"] = list(parsed.missing)
        out["error"] = parsed.error
        out["labels"] = _c10_label(text)
        if parsed.error:
            out["error"] = "C10 回帧解析失败：%s" % (parsed.error,)
        return out

    # ------------------------------------------------------------ C11
    def upload_result(self, prod_no, values, image_path):
        """把测量结果传给上位机（C11）-> ``(ok, dict_or_err, raw_request, raw_response)``。

        成功时第二个返回值为 ``{"code": "OK", "msg": "...", "prod_no": ...,
        "image": "...", "values": [...]}``；失败时是中文原因字符串。
        """
        self.upload_count += 1
        request = self.build_c11(prod_no, values, image_path)
        ok, resp_or_err, raw_req, raw_resp = self._transact(request, "C11 回结果")
        if not ok:
            return False, resp_or_err, raw_req, raw_resp
        ok2, code, msg = parse_c11_reply(raw_resp)
        if not ok2:
            self.last_error = msg
            return False, msg, raw_req, raw_resp
        # 回给调用方的 values 也要按协议顺序（dict 入参时 list(dict) 只会是键名）
        sent = []
        for one in c11_values_from(values):
            try:
                sent.append(float(one))
            except (TypeError, ValueError):
                sent.append(0.0)
        return True, {"code": code, "msg": msg,
                      "prod_no": str(prod_no or ""),
                      "image": str(image_path or ""),
                      "values": sent}, raw_req, raw_resp

    # ------------------------------------------------------------ 诊断
    def describe(self):
        return {"host": self.host, "port": self.port,
                "timeout_s": self.timeout,
                "addr": self.addr_text(),
                "queries": self.query_count,
                "uploads": self.upload_count,
                "last_error": self.last_error}


def _c10_label(text):
    """取 C10 回帧里「标签」那一段。

    标签只是给人看的批注（哪台设备/哪个工位），解析失败也不该影响参数可用性，
    所以取不到就返回空串。

    位置**不能写死索引 6**：xlsx 的正常响应示例自己就漏了标签段（14 段而非
    15 段），写死索引会取到相邻那组的数值。八组窗口恒为最末 8 段，所以标签
    必然是「窗口段的前一段」；若那一段首字段是个数（说明根本没有标签段），
    就返回空串而不是把数字当标签。
    """
    body = _strip_terminator(str(text or "").strip())
    parts = body.split(";")
    segs = [[f.strip() for f in p.split(",")] for p in parts[1:] if p.strip()]
    win_start = len(segs) - 8
    if win_start >= 2 and segs[win_start - 1]:
        cand = segs[win_start - 1][0]
        try:
            float(cand)
        except (TypeError, ValueError):
            return cand
    return ""


# ---------------------------------------------------------------- 自检
def _selftest():
    """离线自检：组帧/解析/短连接失败路径，不依赖现场上位机。"""
    import threading
    try:
        from http.server import BaseHTTPRequestHandler  # noqa: F401  (仅确认标准库可用)
    except ImportError:
        pass

    fails = []

    def check(name, cond, extra=""):
        if cond:
            print("  [OK]   %s" % name)
        else:
            print("  [FAIL] %s %s" % (name, extra))
            fails.append(name)

    print("== 1) 组帧 ==")
    c = DzdcClient("127.0.0.1", 7122, timeout=2.0)
    check("C10 请求", c.build_c10("1001") == "##C10;1001;@#$",
          c.build_c10("1001"))
    vals = [12.3, 11.1, 10.2, 1.1, 1.6, 65.1, 64.5, 65.0]
    body = c.build_c11("1001", vals, "D:\\lW_JianCe\\DzicsPic\\a.jpg")
    check("C11 正文以 ##C11;1001; 开头", body.startswith("##C11;1001;"), body)
    check("C11 正文以 @#$ 收尾", body.endswith(";@#$"), body)
    segs = body.split(";")
    check("C11 大径在中径前、小径在后（顺序不是 Di/Zhong/Ding）",
          segs[2] == "12.3000" and segs[3] == "11.1000" and segs[4] == "10.2000",
          segs[2:5])
    check("C11 带图片绝对路径", "DzicsPic\\a.jpg" in body, body)
    check("C11 少给值补 0", c.build_c11("1", [1.0], "").split(";")[3] == "0.0000")

    print("== 1b) dict 入参按协议顺序取值（F4：曾把键名当值发出去）==")
    # luowen_measure 的真实键名与插入顺序都跟协议不同，只有显式映射才对
    got = {"luo_di_gao": 99.914, "luo_ding_gao": 101.8491,
           "luo_zhong_gao_reported": 100.9675, "luo_gao_cha": 0.9675,
           "luo_jianju": 2.0208, "jiajiao1": 31.83,
           "jiajiao2": 33.287, "jiajiao3": 31.206}
    body_d = c.build_c11("2001", got, "D:/x.png")
    seg_d = [x for x in body_d.split(";") if x != ""]
    check("dict 入参 8 个值按 大→中→小→高差→间距→夹角1..3",
          seg_d[2:10] == ["101.8491", "100.9675", "99.9140", "0.9675",
                          "2.0208", "31.8300", "33.2870", "31.2060"],
          seg_d[2:10])
    ordered = [got["luo_ding_gao"], got["luo_zhong_gao_reported"],
               got["luo_di_gao"], got["luo_gao_cha"], got["luo_jianju"],
               got["jiajiao1"], got["jiajiao2"], got["jiajiao3"]]
    check("dict 入参与按协议排好的 list 等值",
          body_d == c.build_c11("2001", ordered, "D:/x.png"))
    # 缺键不许静默填 0：必须留痕（last_error + 日志）
    logs_b = []

    class _Lg(object):
        def __call__(self, msg):
            logs_b.append(str(msg))

        def log(self, msg):
            logs_b.append(str(msg))

    c2 = DzdcClient("127.0.0.1", 7122, timeout=0.5, logger=_Lg())
    only_one = c2.build_c11("2001", {"luo_ding_gao": 12.3}, "D:/x.png")
    seg_o = [x for x in only_one.split(";") if x != ""]
    check("dict 缺键时已给的值仍按协议位发出（大径在首位）",
          seg_o[2] == "12.3000", seg_o[2:5])
    check("dict 缺键会写 last_error", bool(c2.last_error), "%r" % (c2.last_error,))
    check("dict 缺键会打中文日志", any("C11" in m and "0" in m for m in logs_b),
          "%r" % (logs_b[:1],))
    check("list 入参少给位仍静默补 0（旧行为不回归）",
          c.build_c11("1", [1.0], "").split(";")[4] == "0.0000")

    print("== 2) c11_values 从 lw 取值并重排 ==")

    class _LW(object):
        sendLuoDiGao = 10.2
        sendLuoZhongGao = 11.1
        sendLuoDingGao = 12.3
        sendLuoGaoCha = 1.1
        sendLuoJianju = 1.6
        sendLuoJiaJiao1 = 65.1
        sendLuoJiaJiao2 = 64.5
        sendLuoJiaJiao3 = 65.0

    got = c11_values(_LW())
    check("首值是落顶(大径)而不是落底(小径)", got[0] == 12.3 and got[2] == 10.2, got)
    check("缺字段补 0 不抛异常", c11_values(object()) == [0.0] * 8)

    print("== 3) 回帧解析 ==")
    ok, code, msg = parse_c11_reply("##C11;OK;@#$")
    check("C11 OK", ok and code == "OK", msg)
    ok, code, msg = parse_c11_reply("##C11;001;@#$")
    check("C11 001 判失败且给中文原因", (not ok) and code == "001" and "格式" in msg, msg)
    ok, code, msg = parse_c11_reply("##C11;002;@#$")
    check("C11 002 判失败", (not ok) and code == "002", msg)
    ok, _code, msg = parse_c11_reply("")
    check("空回帧判失败且有原因", (not ok) and bool(msg), msg)
    ok, _code, msg = parse_c11_reply("garbage")
    check("非 C11 回帧判失败", not ok, msg)

    c10 = ("##C10;1001;1.6,6,2,0.19,1;批次A;"
           "300.5,-300.5,0.25;300.5,-300.5,0.25;300.5,-300.5,0.25;"
           "180.0,-180.0,0.05;1.7,-1.7,0.05;"
           "29.5,-29.5,0.03;29.5,-29.5,0.03;29.5,-29.5,0.03;@#$")
    parsed = c.parse_c10(c10)
    check("C10 编号", parsed["prod_no"] == "1001", parsed["prod_no"])
    check("C10 算法参数", parsed["algo"].get("jianju") == 1.6
          and parsed["algo"].get("cutD") == 6
          and parsed["algo"].get("numL") == 2
          and abs(parsed["algo"].get("ratio", 0) - 0.19) < 1e-9
          and parsed["algo"].get("LeiXin") == 1, parsed["algo"])
    check("C10 八组窗口齐全且无 missing",
          len(parsed["windows"]) == 8 and not parsed["missing"],
          (len(parsed["windows"]), parsed["missing"]))
    check("C10 窗口值 [上限,下限,补偿]",
          parsed["windows"]["luoDiGao"] == [300.5, -300.5, 0.25],
          parsed["windows"].get("luoDiGao"))
    check("C10 标签", parsed["labels"] == "批次A", parsed["labels"])
    check("C10 无 error", parsed["error"] is None, parsed["error"])
    bad = c.parse_c10("##C10;1001;@#$")
    check("C10 半截帧给中文 error", bool(bad["error"]), bad["error"])

    print("== 4) 连不上时返回失败+中文原因（不抛异常）==")
    dead = DzdcClient("127.0.0.1", 1, timeout=0.5)
    ok, err, req, _resp = dead.query_params("1001")
    check("C10 连不上 -> ok=False", not ok)
    check("C10 连不上 -> 中文原因", isinstance(err, str) and "C10" in err, err)
    check("C10 失败也带回请求原文", req == "##C10;1001;@#$", req)
    ok, err, req, _resp = dead.upload_result("1001", vals, "")
    check("C11 连不上 -> ok=False 且中文", (not ok) and isinstance(err, str), err)

    print("== 5) 真起一个假上位机，走完整短连接 ==")
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    seen = {}

    def serve():
        try:
            conn, _addr = srv.accept()
        except Exception:
            return
        try:
            conn.settimeout(3.0)
            data = conn.recv(4096).decode("utf-8", "replace")
            seen["req"] = data
            if data.startswith("##C10"):
                conn.sendall(c10.encode("utf-8"))
            else:
                conn.sendall(b"##C11;OK;@#$")
        finally:
            try:
                conn.close()
            except Exception:
                pass

    th = threading.Thread(target=serve)
    th.daemon = True
    th.start()
    live = DzdcClient("127.0.0.1", port, timeout=3.0)
    ok, res, req, resp = live.query_params("1001")
    th.join(5.0)
    check("短路连接 C10 成功", ok, res)
    check("假上位机收到的是 C10 请求", seen.get("req") == "##C10;1001;@#$",
          seen.get("req"))
    check("C10 参数可用", ok and res.get("windows", {}).get("luoDingGao") == [300.5, -300.5, 0.25], res)

    th2 = threading.Thread(target=serve)
    th2.daemon = True
    th2.start()
    ok2, res2, _req2, _resp2 = live.upload_result("1001", vals, "D:\\x.jpg")
    th2.join(5.0)
    check("短路连接 C11 成功", ok2 and res2.get("code") == "OK", res2)
    srv.close()

    print("== 6) same_as（refresh_runtime 靠它决定要不要重建）==")
    check("地址相同 -> True", live.same_as("127.0.0.1", port, 3.0))
    check("端口变了 -> False", not live.same_as("127.0.0.1", port + 1))
    check("超时变了 -> False", not live.same_as("127.0.0.1", port, 9.0))
    check("乱填端口回默认", DzdcClient("x", "abc").port == 7122)

    print()
    if fails:
        print("== 结果: 失败 %d 项 ==" % len(fails))
        for f in fails:
            print("  - %s" % f)
        return 1
    print("== 结果: 全部通过 ==")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_selftest())
