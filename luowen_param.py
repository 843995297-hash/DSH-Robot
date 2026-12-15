# -*- coding: utf-8 -*-
"""参数帧解析与公差窗口模型（两条链路共用）。

背景
----
现场有两条链路解析同一套「上位机参数」：

1. 旧链路 ``main.py``：收到 PLC 的 ``F`` 触发帧后，先向上位机发 ``K,1;<id>``
   取回参数文本，再由 ``paraClass.updatePara()`` 把 5 个算法参数 + 8 组公差
   窗口落进 ``para1``。窗口每项是 ``[上限, 下限, 补偿]``，**上限在前**。
2. 页面链路 ``luowen_ui.py`` → ``luowen_measure.py``：只认 ``F`` 帧里的
   tanZhen，8 组窗口从来没被解析过，测量时用 ``[999, -999, 0.0]`` 兜底，
   等价于「任何工件都判合格」。

这个模块把「参数文本 → 参数字典」这件事只实现一次，两条链路都调它，
避免口径再次分叉。

参数文本形态（与 ``main.dataSplit1`` 一致）::

    K,1;<jianju>;<cutD>;<numL>;<ratio>;<LeiXin>
        ;<小径 上,下,补偿>
        ;<中径 上,下,补偿>
        ;<大径 上,下,补偿>
        ;<牙高差 上,下,补偿>
        ;<螺距 上,下,补偿>
        ;<牙型角1 上,下,补偿>
        ;<牙型角2 上,下,补偿>
        ;<牙型角3 上,下,补偿>

即：按 ``;`` 切开后**丢掉第一段**（首段是帧头 ``K,1``），后面依次是
1 段算法参数、8 段公差窗口。

约定
----
* 只依赖标准库，Python 3.6 兼容（不用 dataclass / 海象运算符 / PEP-585）。
* 任何解析失败都不抛异常，返回 ``ParamParse`` 里带 ``error`` 的结果，
  由调用方决定是「沿用旧快照」还是「判 NG」。
* 窗口缺失 = 该项无判定依据，测量必须判 NG（见 ``apply_windows``）。
"""

from __future__ import print_function

import threading
import time

__all__ = [
    "ALGO_FIELDS",
    "WINDOW_FIELDS",
    "WINDOW_META",
    "ParamParse",
    "parse_param_text",
    "parse_c10_text",
    "parse_trigger_text",
    "merge_algo",
    "apply_windows",
    "window_key",
    "window_keys_of",
    "WINDOW_KEY_PREFIX",
    "ParamSnapshot",
    "ParamHub",
]


# ---------------------------------------------------------------- 字段定义

#: 算法参数（顺序与 main.dataSplit1 的第 0 段一致）
ALGO_FIELDS = ("jianju", "cutD", "numL", "ratio", "LeiXin")

#: 8 组公差窗口，属性名与 main.paraClass 保持一致（小写 j，跟现场代码对齐）
WINDOW_FIELDS = (
    "luoDiGao", "luoZhongGao", "luoDingGao", "luoGaoCha",
    "luoJianju", "luoJiajiao1", "luoJiajiao2", "luoJiajiao3",
)

#: ``##C10`` 帧里 8 组窗口的**协议顺序**（xlsx 解释按「大径、中径、小径」排列，
#: 与 ``WINDOW_FIELDS`` 的小径/中径/大径不同，按位置硬套会把大径和小径对调）。
#: ``K,1`` 帧仍用 ``WINDOW_FIELDS`` 顺序（main.py 的 [1]=luoDiGao）。
C10_WINDOW_ORDER = (
    "luoDingGao", "luoZhongGao", "luoDiGao", "luoGaoCha",
    "luoJianju", "luoJiajiao1", "luoJiajiao2", "luoJiajiao3",
)

#: 界面/设置里的键名前缀，例如 luoDiGao -> win_luoDiGao_upper
WINDOW_KEY_PREFIX = "win_"

#: 未配置窗口时的哨兵：上限 < 下限 → 现场比较必然不通过 → 该项判 NG
MISSING_UPPER = float("-inf")
MISSING_LOWER = float("inf")

#: DZDC 的 C10 参数帧帧头与结束符（TCP 版 main.py 口径）
C10_PREFIX = "##C10"
C10_TERMINATOR = "@#$"

#: (字段, 中文名, 单位, 给操作员的一句话说明)
WINDOW_META = (
    ("luoDiGao", "小径", "mm",
     "螺纹小径（落底）实测值的合格区间；超上限/低于下限都判 NG"),
    ("luoZhongGao", "中径", "mm",
     "中径位置实测值的合格区间；本项的补偿量会直接叠加上报值"),
    ("luoDingGao", "大径", "mm",
     "螺纹大径（落顶）实测值的合格区间；本项的补偿量会直接叠加上报值"),
    ("luoGaoCha", "牙高差", "mm",
     "大径与小径的高度差合格区间，用于卡牙型深浅"),
    ("luoJianju", "螺距", "mm",
     "相邻牙间距合格区间，用于卡螺距偏差"),
    ("luoJiajiao1", "牙型角1", "°",
     "第一组牙型角合格区间；LeiXin=2 时该位不参与判定"),
    ("luoJiajiao2", "牙型角2", "°",
     "第二组牙型角合格区间；LeiXin=2 时该位不参与判定"),
    ("luoJiajiao3", "牙型角3", "°",
     "第三组牙型角合格区间；LeiXin=2 时该位不参与判定"),
)

#: 界面分组用：(字段) -> (上限键, 下限键, 补偿键)
def window_keys_of(field):
    """``luoDiGao`` -> ``('win_luoDiGao_upper', 'win_luoDiGao_lower', 'win_luoDiGao_comp')``"""
    base = WINDOW_KEY_PREFIX + field
    return (base + "_upper", base + "_lower", base + "_comp")


def window_key(field, slot):
    """slot 取 ``upper`` / ``lower`` / ``comp``。"""
    return WINDOW_KEY_PREFIX + field + "_" + slot


# ---------------------------------------------------------------- 解析结果

class ParamParse(object):
    """一次参数文本解析的结果。

    属性
    ----
    algo : dict
        解析成功的算法参数（缺的键不出现）。
    windows : dict
        解析成功的窗口，值为 ``[上限, 下限, 补偿]``（补偿缺省为 0.0）。
    missing : list
        本帧里没给出 / 给错的窗口字段名（按 WINDOW_FIELDS 顺序）。
    error : str or None
        整体失败原因；局部失败只记 missing，不影响其它字段。
    raw : str
        原始文本，便于审计回溯。
    """

    __slots__ = ("algo", "windows", "missing", "error", "raw", "clamped",
                 "prod_no")

    def __init__(self):
        self.algo = {}
        self.windows = {}
        self.missing = []
        self.error = None
        self.raw = ""
        self.clamped = []
        # 只有 C10 帧带产品编号；K,1 帧留空字符串，调用方无需判 None
        self.prod_no = ""

    @property
    def ok(self):
        return self.error is None

    def has_all_windows(self):
        return not self.missing

    def as_dict(self):
        return {
            "ok": self.ok,
            "algo": dict(self.algo),
            "windows": dict((k, list(v)) for k, v in self.windows.items()),
            "missing": list(self.missing),
            "error": self.error,
            "clamped": list(self.clamped),
        }

    def __repr__(self):
        return ("<ParamParse ok=%r algo=%r windows=%d missing=%d error=%r>"
                % (self.ok, self.algo, len(self.windows), len(self.missing),
                   self.error))


def _to_float(text):
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return None


def _to_int(text):
    fv = _to_float(text)
    if fv is None:
        return None
    return int(round(fv))


def split_param_segments(text):
    """按现场口径切段：按 ``;`` 切开，丢掉第一段（帧头），每段再按 ``,`` 切。

    与 ``main.dataSplit1`` 完全一致，额外去掉空段与空白。
    """
    parts = str(text or "").split(";")
    segs = []
    for seg in parts[1:]:
        seg = seg.strip()
        if not seg:
            continue
        segs.append([f.strip() for f in seg.split(",")])
    return segs


def _apply_algo(res, seg):
    """把一段算法参数（jianju,cutD,numL,ratio,LeiXin）落进 ``res.algo``。

    ``K,1`` 帧与 ``##C10`` 帧的这一段口径完全相同，抽出来只写一次，
    免得两条链路各判各的（例如一边允许 ratio=0.19、另一边卡 0.2）。
    """
    if len(seg) < 2:
        res.error = "算法参数段字段不足（需要 jianju,cutD,numL,ratio,LeiXin）"
        return
    jianju = _to_float(seg[0])
    cutD = _to_int(seg[1])
    numL = _to_int(seg[2])
    ratio = _to_float(seg[3])
    leixin = _to_int(seg[4]) if len(seg) > 4 else None
    if jianju is not None and jianju > 0:
        res.algo["jianju"] = jianju
    if cutD is not None and cutD > 0:
        res.algo["cutD"] = cutD
    if numL is not None and numL > 0:
        res.algo["numL"] = numL
    if ratio is not None and 0.0 < ratio < 1.0:
        res.algo["ratio"] = ratio
    if leixin in (1, 2):
        res.algo["LeiXin"] = leixin


def _apply_window(res, field, seg):
    """把 ``[上限, 下限, 补偿]`` 一段落进 ``res.windows``，不成则记 missing。"""
    if len(seg) < 2:
        res.missing.append(field)
        return
    upper = _to_float(seg[0])
    lower = _to_float(seg[1])
    comp = _to_float(seg[2]) if len(seg) > 2 else 0.0
    if upper is None or lower is None:
        res.missing.append(field)
        return
    if comp is None:
        comp = 0.0
    # 上限/下限颠倒时按大小归位，并记一笔，避免默默判全 NG
    if upper < lower:
        upper, lower = lower, upper
        res.clamped.append(field)
    res.windows[field] = [float(upper), float(lower), float(comp)]


def parse_param_text(text):
    """解析参数文本 -> :class:`ParamParse`。

    能解析出多少就给多少；一个窗口都没解析出来时 ``error`` 会说明原因，
    但算法参数那一段仍然会出现在 ``algo`` 里（便于只下发参数不调公差）。

    两种现场格式都认，按帧头分派：
      * ``K,1;...``（旧 UDP 链路，main.py）；
      * ``##C10;...;@#$``（新 TCP 链路，DZDC）。
    """
    raw = str(text or "").strip()
    if raw.upper().startswith(C10_PREFIX):
        return parse_c10_text(raw)

    res = ParamParse()
    res.raw = str(text or "")

    segs = split_param_segments(res.raw)
    if not segs:
        res.error = "参数帧格式不对：按 ';' 切分后没有有效段"
        res.missing = list(WINDOW_FIELDS)
        return res

    _apply_algo(res, segs[0])

    for idx, field in enumerate(WINDOW_FIELDS):
        seg_idx = idx + 1
        if seg_idx >= len(segs):
            res.missing.append(field)
            continue
        _apply_window(res, field, segs[seg_idx])

    if not res.windows and res.error is None:
        res.error = "参数帧里没有可用的公差窗口段"

    return res


def parse_c10_text(text):
    """解析 DZDC 的 C10 回帧 -> :class:`ParamParse`（带 ``prod_no``）。

    现场格式（TCP 版 main.py）::

        ##C10;<产品编号>;<防干扰间距>;<截取起始点>;<判断个数>;<截图比例>
              ;<类型>;<标签>;<8 组 上限,下限,补偿>;@#$

    按 ``;`` 切后第一段是帧头 ``##C10``、最后一段是结束符 ``@#$``，都丢掉。
    剩下各段的排法现场有三种，都认（见下方注释）：
    产品编号在第 0 段，算法五项可能各占一段、也可能挤在一段或跟在编号后面，
    八组窗口永远是紧接着的那 8 段。
    """
    res = ParamParse()
    res.raw = str(text or "")
    body = str(text or "").strip()
    # 结束符可能带尾随空白/缺少，统一先剁掉再切
    if body.endswith(C10_TERMINATOR):
        body = body[:-len(C10_TERMINATOR)]
    parts = body.split(";")
    if not parts or not parts[0].strip().upper().startswith(C10_PREFIX):
        res.error = "不是 C10 参数帧：应以 '##C10;' 开头"
        res.missing = list(WINDOW_FIELDS)
        return res

    segs = []
    for seg in parts[1:]:
        seg = seg.strip()
        if not seg or seg == C10_TERMINATOR:
            continue
        segs.append([f.strip() for f in seg.split(",")])
    if not segs:
        res.error = "C10 帧里没有有效段（应是 产品编号 + 算法参数 + 标签 + 8 组窗口）"
        res.missing = list(WINDOW_FIELDS)
        return res

    # 协议原样：索引 0=产品编号、1..5=算法五项、6=标签（不用）、7..14=八组窗口。
    # 但现场也有把五项挤成一段、或和产品编号塞同一段的写法，三种都认：
    #   A 一段一段列（协议原样，8 段窗口从 7 起）
    #   B 五项挤在 segs[1] 里（标签占 segs[2]，窗口从 3 起）
    #   C 五项跟产品编号同段（标签占 segs[1]，窗口从 2 起）
    #
    # ⚠️ 窗口下标**必须从末尾倒着数**，不能从开头数：
    # xlsx 自己的「正常响应示例」就漏了「标签」那一段（14 段而非 15 段），
    # 从开头数会让八组窗口整体错位一格——大径拿到的是上位机的中径窗口，
    # 全部判 NG 或全部放行，而且没有任何报错。八组窗口恒为最末 8 段是协议
    # 结构决定的，倒着数对「有标签/没标签/标签为空段」三种写法都成立。
    res.prod_no = str(segs[0][0]).strip() if segs[0] else ""
    win_start = len(segs) - len(C10_WINDOW_ORDER)
    if win_start < 1:
        res.error = ("C10 帧段数不足：至少要 产品编号 + 算法参数 + 8 组窗口，"
                     "实际只有 %d 段" % len(segs))
        res.missing = list(WINDOW_FIELDS)
        return res
    head = segs[:win_start]
    if len(head[0]) >= 6:
        algo_seg = head[0][1:]
    elif len(head) > 1 and len(head[1]) >= 5:
        algo_seg = head[1]
    else:
        # 一段一段列：把标签这类取不出数的一段跳过，只收数值
        algo_seg = []
        for seg in head[1:]:
            if seg and _to_float(seg[0]) is not None:
                algo_seg.append(seg[0])
    if algo_seg:
        _apply_algo(res, algo_seg)

    for idx, field in enumerate(C10_WINDOW_ORDER):
        seg_idx = win_start + idx
        if seg_idx >= len(segs):
            res.missing.append(field)
            continue
        _apply_window(res, field, segs[seg_idx])

    if not res.windows and res.error is None:
        res.error = "C10 帧里没有可用的公差窗口段"
    return res


def parse_trigger_text(text):
    """解析触发帧 ``F,<tan_zhen*1000>,<id>`` -> ``(tan_zhen, request_id)``。

    ``tan_zhen`` 为 mm（帧里是微米整数）；解析不出返回 ``(None, "")``
    或 ``(值, "")``，调用方按「用页面配置」处理。
    """
    parts = str(text or "").strip().split(",")
    tz = None
    req_id = ""
    if parts and parts[0].strip() in ("F", "f"):
        if len(parts) >= 2:
            raw = _to_float(parts[1])
            if raw is not None:
                tz = raw / 1000.0
        if len(parts) >= 3:
            req_id = parts[2].strip()
    return tz, req_id


# ---------------------------------------------------------------- 合并 / 落值

def merge_algo(page_values, snapshot_algo=None):
    """页面保存值与 UDP 快照合并：UDP 快照优先（帧说了算），缺的用页面值。

    返回新 dict，不修改入参。
    """
    merged = dict(page_values or {})
    for key, val in (snapshot_algo or {}).items():
        if key in ALGO_FIELDS or key == "tanZhen":
            merged[key] = val
    return merged


def windows_from_settings(values, prefix=WINDOW_KEY_PREFIX):
    """从设置字典里取出 8 组窗口 -> ``{field: [upper, lower, comp]}``。

    三个键必须齐全且能转 float 才算「有窗口」；否则视同缺失。
    """
    out = {}
    for field in WINDOW_FIELDS:
        k_up = prefix + field + "_upper"
        k_lo = prefix + field + "_lower"
        k_cp = prefix + field + "_comp"
        up = _to_float(values.get(k_up))
        lo = _to_float(values.get(k_lo))
        cp = _to_float(values.get(k_cp))
        if up is None or lo is None:
            continue
        if cp is None:
            cp = 0.0
        out[field] = [up, lo, cp]
    return out


def apply_windows(para1, windows):
    """把窗口写到 ``para1`` 上 -> ``(ok, missing)``。

    缺失的字段**不会**再被填成 ``[999, -999, 0.0]``：那等于取消判定、
    让任何工件都判合格（这正是页面链路的老毛病）。

    缺失项写成 ``[-inf, +inf, 0.0]``：上限 < 下限，任何实测值都落在区间外，
    于是走现场 ``updataFinalResult`` 的原生比较就自然判 NG，
    同时补偿量仍是 0.0，``getBuchang`` 里的 ``[2]`` 取下标不会炸。
    """
    missing = []
    windows = windows or {}
    for field in WINDOW_FIELDS:
        win = windows.get(field)
        if not win or len(win) < 2:
            missing.append(field)
            setattr(para1, field, [MISSING_UPPER, MISSING_LOWER, 0.0])
            continue
        comp = win[2] if len(win) > 2 else 0.0
        setattr(para1, field, [float(win[0]), float(win[1]), float(comp)])
    return (not missing), missing


def missing_windows_text(missing):
    """把缺失字段列表翻译成给操作员看的中文。"""
    labels = dict((f, lbl) for f, lbl, _u, _h in WINDOW_META)
    names = [labels.get(f, f) for f in (missing or [])]
    if not names:
        return ""
    return "缺少公差窗口：" + "、".join(names)


# ---------------------------------------------------------------- 快照容器

class ParamSnapshot(object):
    """一份参数快照：来源、时间、原始帧、算法参数、窗口、告警。"""

    __slots__ = ("source", "updated_at", "raw", "algo", "windows",
                 "missing", "error", "seq", "prod_no")

    def __init__(self):
        self.source = ""
        self.updated_at = 0.0
        self.raw = ""
        self.algo = {}
        self.windows = {}
        self.missing = []
        self.error = None
        self.seq = 0
        self.prod_no = ""

    @classmethod
    def from_parse(cls, parsed, source="udp", seq=0):
        snap = cls()
        snap.source = source
        snap.updated_at = time.time()
        snap.raw = parsed.raw
        snap.algo = dict(parsed.algo)
        snap.windows = dict((k, list(v)) for k, v in parsed.windows.items())
        snap.missing = list(parsed.missing)
        snap.error = parsed.error
        snap.seq = seq
        snap.prod_no = getattr(parsed, "prod_no", "") or ""
        return snap

    @property
    def ok(self):
        return self.error is None and bool(self.windows)

    def age_s(self):
        if not self.updated_at:
            return None
        return max(0.0, time.time() - self.updated_at)

    def as_dict(self):
        return {
            "source": self.source,
            "updated_at": self.updated_at,
            "age_s": self.age_s(),
            "raw": self.raw,
            "algo": dict(self.algo),
            "windows": dict((k, list(v)) for k, v in self.windows.items()),
            "missing": list(self.missing),
            "error": self.error,
            "seq": self.seq,
            "prod_no": self.prod_no,
            "ok": self.ok,
        }


class ParamHub(object):
    """线程安全的参数快照容器。

    页面进程的 UDP 监听线程往里写，HTTP 请求线程与测量线程往里读，
    所以读写都必须过锁；读出来的是深拷贝，调用方随便改。
    """

    def __init__(self, log=None):
        self._lock = threading.RLock()
        self._snap = None
        self._log = log or (lambda _m: None)
        self._count = 0

    def update_from_text(self, text, source="udp", seq=0):
        """解析并落快照 -> ``(ok, snapshot_or_None, missing)``。

        解析失败不覆盖旧快照（现场偶尔发半截帧，不该把好参数冲掉），
        但要记日志与计数，方便界面显示「上一次失败原因」。
        """
        parsed = parse_param_text(text)
        with self._lock:
            self._count += 1
            if parsed.error is not None and not parsed.windows:
                self._log("参数帧解析失败（沿用上一份快照）：%s" % (parsed.error,))
                return False, self._snap, list(parsed.missing)
            snap = ParamSnapshot.from_parse(parsed, source=source, seq=seq)
            self._snap = snap
        if parsed.clamped:
            self._log("参数帧上限/下限颠倒，已按大小归位：%s"
                      % "、".join(parsed.clamped))
        if parsed.missing:
            self._log("参数帧缺少窗口：%s" % "、".join(parsed.missing))
        return True, self._snap, list(parsed.missing)

    def accept_parse(self, parsed, source="dzdc", seq=0):
        """把**已经解析好**的结果落快照 -> ``(ok, snapshot_or_None, missing)``。

        给 C10 用：上位机回帧在 ``luowen_ui`` 里已经过一遍 ``parse_param_text``
        （要先判可用性再决定告警），这里再解析一次纯属浪费，而且两次解析
        万一走岔（比如一处拿 raw、一处拿剥了 @#$ 的文本）就会「界面说有参数、
        计算说没有」。语义与 :meth:`update_from_text` 完全一致：失败不覆盖旧快照。
        """
        with self._lock:
            self._count += 1
            if parsed is None or (parsed.error is not None and not parsed.windows):
                err = getattr(parsed, "error", None) or "解析结果为空"
                self._log("参数解析失败（沿用上一份快照）：%s" % (err,))
                return False, self._snap, list(getattr(parsed, "missing", []) or [])
            snap = ParamSnapshot.from_parse(parsed, source=source, seq=seq)
            self._snap = snap
        if getattr(parsed, "clamped", None):
            self._log("参数帧上限/下限颠倒，已按大小归位：%s"
                      % "、".join(parsed.clamped))
        if parsed.missing:
            self._log("参数帧缺少窗口：%s" % "、".join(parsed.missing))
        return True, self._snap, list(parsed.missing)

    def snapshot(self):
        with self._lock:
            snap = self._snap
            if snap is None:
                return None
            # 浅复制字段容器，避免调用方改到内部状态
            clone = ParamSnapshot()
            clone.source = snap.source
            clone.updated_at = snap.updated_at
            clone.raw = snap.raw
            clone.algo = dict(snap.algo)
            clone.windows = dict((k, list(v)) for k, v in snap.windows.items())
            clone.missing = list(snap.missing)
            clone.error = snap.error
            clone.seq = snap.seq
            clone.prod_no = snap.prod_no
            return clone

    def clear(self):
        with self._lock:
            self._snap = None

    @property
    def count(self):
        with self._lock:
            return self._count
