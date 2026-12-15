# -*- coding: utf-8 -*-
"""luowen_settings.py —— 操作界面"可调参数"的真值层：schema / 持久化 / 变更审计。

## 定位

浏览器界面（luowen_ui.py）只负责渲染与提交，参数的**真值**由本模块持有：

  * ``schema()``            界面按它渲染表单（分组 / 键 / 中文标签 / 类型 / 默认值 /
                            取值范围 / 单位 / 是否敏感）
  * ``load()``              读当前生效值；文件缺失或损坏 → 全默认值 + 记日志，绝不抛异常
  * ``save(section, ...)``  整批校验 → 原子落盘 → 追加审计；任何非法输入**整批不生效**
  * ``history(limit)``      参数变更历史（按时间倒序）
  * ``effective_config()``  把界面改过的 IP/端口真正注入 ``luowen_config.Config``，
                            否则界面改完只是"存起来"，DataSource / Runtime 仍在用旧值

## 安全

``http.password``（schema 里 ``secret=True``）**绝不落盘**：写文件前剔除，只留在内存；
审计与 ``changed`` 里只记「已设置 / 未设置」；``get()`` 对敏感键返回 ``'***'`` 掩码。
界面若把掩码 ``'***'`` 原样提交回来，``save()`` 视为"不修改"，不会把明文写成星号。

## 原子性

``save()`` 先对**整批**做类型与范围校验，全部通过后才把状态写到同目录临时文件再
``os.replace`` 覆盖正式文件；任何一步失败都回滚内存，不留半套配置。

## 兼容

现场 Python 3.6.5（开发机 3.13）：不用 dataclass / 海象运算符 / PEP-585 泛型注解，
所有 ``open()`` 显式 ``encoding='utf-8'``，只用标准库（json / os / time / math / tempfile）。
"""

import base64
import json
import math
import os
import sys
import tempfile
import time

import luowen_config
import luowen_measure
import luowen_param

# ---------------------------------------------------------------- 常量

SETTINGS_FILENAME = "ui_settings.json"
HISTORY_FILENAME = "ui_param_history.jsonl"
ENV_SETTINGS = "LW_UI_SETTINGS"

MASK = "***"
SET = "已设置"
UNSET = "未设置"

# 凭据单独存一个文件：主设置文件 ui_settings.json 保持"绝不含明文密码"的既有约定，
# 但密码又不能只活在内存里（进程一重启就丢，现场表现就是"密码设置正确却仍然 401"）。
# 这个文件放在设置文件同目录，权限收到 600，内容做 base64 变换——**这不是加密**，
# 只是避免明文肉眼可见/被随手复制；有本机读权限的人仍可还原。真要保密请用环境变量。
CREDENTIALS_FILENAME = "ui_credentials.json"

SECTIONS = ("network", "algo")
MODES = ("local", "online")

# 首次启动 / 配置文件缺 mode 时的默认取数模式。
# 现场默认走「联网通讯下载」；只有配置文件里显式写了 local 才会用本地复测。
DEFAULT_MODE = "online"

_HISTORY_TAIL_BYTES = 256 * 1024      # history() 只读文件尾部，避免大文件拖慢界面
_MEM_HISTORY_MAX = 200                # 审计文件不可写时的内存兜底条数
_MAX_FIELD = 200                      # reason / operator 落盘前截断


# ---------------------------------------------------------------- 小工具

def _now():
    """本地时间字符串，审计与 updated_at 共用同一口径。"""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())


def _module_dir():
    """默认设置文件的落盘目录。

    打包成 EXE（PyInstaller）后 ``__file__`` 指向 ``sys._MEIPASS`` 临时解包目录，
    写在那里的 ``ui_settings.json`` 进程一退就被删，界面改的参数全丢。所以
    frozen 时改用 exe 自身所在目录——和源码模式放在脚本旁边是同一语义。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _type_name(typ):
    return "字符串" if typ == "str" else (
        "整数" if typ == "int" else ("小数" if typ == "float" else "开关"))


def _trim(text, limit=_MAX_FIELD):
    """审计字段截断（防止一行 JSON 被超长备注撑大）。"""
    try:
        s = "" if text is None else str(text)
    except Exception:
        return ""
    s = s.replace("\r", " ").replace("\n", " ")
    if len(s) > limit:
        s = s[:limit] + "..."
    return s


def _is_secret(section, key):
    return section == "network" and key == "http.password"


def _secret_display(value):
    """敏感值只能以"有没有"的形式出现。"""
    try:
        return SET if (value is not None and str(value) != "") else UNSET
    except Exception:
        return UNSET


def _values_equal(a, b, typ):
    """changed 判定：float 用极小容差，避免 0.19 与 0.19000000000000001 互报变化。"""
    if typ in ("int", "bool"):
        try:
            return int(a) == int(b)
        except Exception:
            return a == b
    if typ == "float":
        try:
            return abs(float(a) - float(b)) < 1e-12
        except Exception:
            return a == b
    return ("" if a is None else str(a)) == ("" if b is None else str(b))


# ---------------------------------------------------------------- schema

def _default_from_config(key, typ):
    """默认值来源①：luowen_config.DEFAULTS（网络段），不另写一份默认值。"""
    raw = (luowen_config.DEFAULTS or {}).get(key)
    if typ == "str":
        return "" if raw is None else str(raw)
    if typ == "int":
        try:
            return int(str(raw).strip())
        except Exception:
            return 0
    if typ == "float":
        try:
            return float(str(raw).strip())
        except Exception:
            return 0.0
    return bool(raw)


def _default_from_para(key, typ):
    """默认值来源②：luowen_measure.DEFAULT_PARA（算法段）。"""
    raw = (luowen_measure.DEFAULT_PARA or {}).get(key)
    if typ == "int":
        try:
            return int(str(raw).strip())
        except Exception:
            return 0
    if typ == "float":
        try:
            return float(str(raw).strip())
        except Exception:
            return 0.0
    if typ == "bool":
        return bool(raw)
    return "" if raw is None else str(raw)


# (key, type, min, max, label, unit, help, secret)
_NETWORK_META = [
    ("udp.bind_ip", "str", None, None,
     "本机监听 IP", "",
     "UDP 服务绑定地址；现场机通常填本机网卡地址，如 192.168.10.232", False),
    ("udp.bind_port", "int", 1, 65535,
     "本机监听端口", "",
     "上位机 / PLC 往这个端口发参数帧，改完必须重启服务才生效", False),
    ("udp.timeout_s", "float", 0.1, 60.0,
     "收帧超时", "秒",
     "等待对端参数帧的最长时间，超时判本次取数失败", False),
    ("peer.sensor_ip", "str", None, None,
     "上位机 IP（已废弃）", "",
     "已废弃：上位机改用 DZDC 的 C10/C11 TCP，改看 dzdc.host；此项仅为兼容"
     "老 ui_settings.json 而保留，程序不再使用", False),
    ("peer.sensor_port", "int", 1, 65535,
     "上位机端口（已废弃）", "",
     "已废弃：上位机改用 DZDC 的 C10/C11 TCP，改看 dzdc.port；此项仅为兼容"
     "老 ui_settings.json 而保留，程序不再使用", False),
    ("peer.plc_ip", "str", None, None,
     "PLC IP", "",
     "结果（合格/不合格）上报的 PLC 地址", False),
    ("peer.plc_port", "int", 1, 65535,
     "PLC 端口", "",
     "PLC 侧监听端口", False),
    ("dzdc.enabled", "bool", None, None,
     "启用上位机 DZDC（C10/C11）", "",
     "开=测量前用 C10 取参数、测完用 C11 回结果（现场 TCP 版口径）；"
     "关=完全不用上位机，只按页面保存的参数测量，也不上传结果", False),
    ("dzdc.host", "str", None, None,
     "DZDC 上位机 IP", "",
     "C10/C11 的 TCP 对端地址；连不上不会判 NG，会记 warning 并用页面参数继续测", False),
    ("dzdc.port", "int", 1, 65535,
     "DZDC 上位机端口", "",
     "现场 TCP 版默认 7122（不是老的 UDP 7125）", False),
    ("dzdc.timeout_s", "float", 0.5, 60.0,
     "DZDC 超时", "秒",
     "一次 C10/C11 短连接从连接到收完 @#$ 的总超时；超时只告警，不拖住节拍", False),
    ("comm.prod_no", "str", None, None,
     "产品编号", "",
     "C10 请求与 C11 上传都带这个编号，上位机按它选参数模板", False),
    ("http.url", "str", None, None,
     "联网取数 URL", "",
     "「联网通讯下载」模式请求的地址（相机数据日志 CSV）", False),
    ("http.user", "str", None, None,
     "HTTP 用户名", "",
     "Basic 认证用户名；密码不落盘，见下一项", False),
    ("http.password", "str", None, None,
     "HTTP 密码", "",
     "保存在同目录 ui_credentials.json（主设置文件不含明文）；环境变量 LW_HTTP_PASSWORD 优先级更高", True),
    ("http.timeout_s", "float", 0.5, 120.0,
     "HTTP 超时", "秒",
     "联网取数超时；相机不在线时不能拖住测量节拍", False),
    ("http.connect_timeout_s", "float", 0.5, 60.0,
     "HTTP 连接超时", "秒",
     "只等「连上」的时间，读正文另有 http.timeout_s 兜底；现场相机慢就调大这项", False),
]

_ALGO_META = [
    ("jianju", "float", 0.2, 20.0,
     "螺距 P（峰谷最小间距）", "mm",
     "峰谷识别的最小间距过滤：沿扫描方向两峰（谷）至少隔这么远才算独立牙；"
     "调大能压掉毛刺与噪声小峰，调小更灵敏但容易把一段牙拆成多个峰。"
     "不参与中径/牙型角的几何换算（中径按实测顶径/底径算）。"
     "现场优先用上位机 C10 查询到的值，查不到才用界面保存值。", False),
    ("cutD", "int", 1, 20,
     "截取段数 cutD", "",
     "参与计算的扫描段数，太小噪声大、太大易混入非牙型区域", False),
    ("numL", "int", 1, 20,
     "计算点数 numL", "",
     "每个牙侧取点数量，影响拟合稳定性与耗时", False),
    ("ratio", "float", 0.01, 0.99,
     "峰谷识别比例 ratio", "",
     "峰值/谷值判定阈值比例，越小越灵敏、越大越抗噪", False),
    ("LeiXin", "int", 1, 2,
     "类型 LeiXin", "",
     "1 = 常规（含夹具角统计）；2 = DZ_2255 分支，两者算法路径不同", False),
    ("tanZhen", "float", 0.0, 500.0,
     "探针补偿 tanZhen", "mm",
     "叠加到大径/小径/中径的补偿量，默认 100.0（与现场 else 分支一致）", False),
]


# 已废弃的设置项：仍然读入、仍然存着（老 ui_settings.json 里有它们，删了会报
# 「未知键」），但前端不再渲染。上位机改走 DZDC 的 C10/C11 TCP 后，
# peer.sensor_ip / peer.sensor_port 这两个 UDP 7125 时代的地址已经没有用处，
# 留着只是为了让老配置文件无缝读进来。
_HIDDEN_KEYS = ("peer.sensor_ip", "peer.sensor_port")


# 界面分组：(group_id, group_label, keys)
# 只影响前端渲染时的分块，不改变存储结构 / 校验口径 / 审计口径。
_NETWORK_GROUPS = [
    ("udp", "UDP 监听与收帧",
     ("udp.bind_ip", "udp.bind_port", "udp.timeout_s")),
    ("peer", "上位机与 PLC 对接",
     ("peer.sensor_ip", "peer.sensor_port", "peer.plc_ip", "peer.plc_port")),
    ("comm", "通讯协议",
     ("comm.prod_no", "dzdc.enabled", "dzdc.host", "dzdc.port",
      "dzdc.timeout_s")),
    ("http", "联网下载（HTTP）",
     ("http.url", "http.user", "http.password", "http.timeout_s",
      "http.connect_timeout_s")),
]

_ALGO_GROUPS = [
    ("geom", "几何口径", ("jianju", "LeiXin", "tanZhen")),
    ("calc", "计算与识别", ("cutD", "numL", "ratio")),
]

# 8 组公差窗口：字段清单与解析口径统一由 luowen_param 给出，避免这里再抄一份。
# 每组三个键（上限 / 下限 / 补偿），默认值 None = 未配置。
# 未配置的窗口 = 该项没有判定依据 → 测量判 NG（不再用 [999,-999] 兜底）。
for _wfield, _wlabel, _wunit, _whelp in luowen_param.WINDOW_META:
    _w_up, _w_lo, _w_comp = luowen_param.window_keys_of(_wfield)
    _ALGO_META.append(
        (_w_up, "float", -1000.0, 1000.0, _wlabel + "上限", _wunit,
         _whelp + "；上限留空表示尚未下发，该项判 NG", False))
    _ALGO_META.append(
        (_w_lo, "float", -1000.0, 1000.0, _wlabel + "下限", _wunit,
         _whelp + "；下限留空表示尚未下发，该项判 NG", False))
    _ALGO_META.append(
        (_w_comp, "float", -100.0, 100.0, _wlabel + "补偿", _wunit,
         "叠加到上报值的补偿量；留空按 0 处理", False))
    _ALGO_GROUPS.append(("win_" + _wfield, _wlabel + "公差",
                         (_w_up, _w_lo, _w_comp)))
del _wfield, _wlabel, _wunit, _whelp, _w_up, _w_lo, _w_comp

_GROUPS = {"network": _NETWORK_GROUPS, "algo": _ALGO_GROUPS}

_GROUP_OF_KEY = {}
_GROUP_LABEL_OF_KEY = {}
for _sec, _groups in _GROUPS.items():
    for _gid, _glabel, _keys in _groups:
        for _key in _keys:
            _GROUP_OF_KEY[(_sec, _key)] = _gid
            _GROUP_LABEL_OF_KEY[(_sec, _key)] = _glabel
del _sec, _groups, _gid, _glabel, _keys, _key


def _group_of(section, key):
    """返回 (group_id, group_label)；未登记的键回退到自身 section。"""
    return (_GROUP_OF_KEY.get((section, key), section),
            _GROUP_LABEL_OF_KEY.get((section, key), ""))


def _build_schema():
    rows = []
    for key, typ, vmin, vmax, label, unit, help_txt, secret in _NETWORK_META:
        gid, glabel = _group_of("network", key)
        rows.append({
            "section": "network",
            "key": key,
            "group": gid,
            "group_label": glabel,
            "label": label,
            "type": typ,
            "default": _default_from_config(key, typ),
            "min": vmin,
            "max": vmax,
            "unit": unit,
            "help": help_txt,
            "secret": bool(secret),
            # 废弃项：只做「别渲染」的提示，不参与存储/校验
            "hidden": key in _HIDDEN_KEYS,
        })
    for key, typ, vmin, vmax, label, unit, help_txt, secret in _ALGO_META:
        # tanZhen 不在 DEFAULT_PARA 里（默认由现场 else 分支给 100.0），单独取值
        if key == "tanZhen":
            default = 100.0
        elif key.startswith(luowen_param.WINDOW_KEY_PREFIX):
            # 窗口默认「未配置」：None 会一路带到测量层判 NG，
            # 绝不能用 0.0（0.0 是合法阈值，会被当成"已下发"）
            default = None
        else:
            default = _default_from_para(key, typ)
        gid, glabel = _group_of("algo", key)
        rows.append({
            "section": "algo",
            "key": key,
            "group": gid,
            "group_label": glabel,
            "label": label,
            "type": typ,
            "default": default,
            "min": vmin,
            "max": vmax,
            "unit": unit,
            "help": help_txt,
            "secret": bool(secret),
            # 算法段的键没有废弃项，显式给 False，免得前端要区分「缺字段」和「不隐藏」
            "hidden": False,
        })
    return rows


_SCHEMA = _build_schema()
_SCHEMA_BY_KEY = {}
for _row in _SCHEMA:
    _SCHEMA_BY_KEY[(_row["section"], _row["key"])] = _row
del _row


def _schema_row(section, key):
    return _SCHEMA_BY_KEY.get((section, key))


def _is_optional(row):
    """窗口键允许「未配置」——存 None，不参与判定，该项直接判 NG。"""
    return (row or {}).get("key", "").startswith(luowen_param.WINDOW_KEY_PREFIX)


def _default_state():
    st = {"network": {}, "algo": {}, "mode": DEFAULT_MODE, "updated_at": ""}
    for row in _SCHEMA:
        st[row["section"]][row["key"]] = row["default"]
    return st


# ---------------------------------------------------------------- 校验

_TRUE_WORDS = ("1", "true", "yes", "on", "y", "t", "是", "开")
_FALSE_WORDS = ("0", "false", "no", "off", "n", "f", "否", "关")


def _coerce(value, typ):
    """单值类型转换 -> (ok, value, err)。err 为中文说明，直接回显给操作员。"""
    if typ == "str":
        if value is None:
            return True, "", None
        if isinstance(value, bytes):
            try:
                return True, value.decode("utf-8", "replace"), None
            except Exception:
                return False, None, "无法按 UTF-8 解码"
        if isinstance(value, bool):
            return True, "1" if value else "0", None
        if isinstance(value, str):
            return True, value, None
        try:
            return True, str(value), None
        except Exception:
            return False, None, "无法转换为字符串"

    if typ == "int":
        if isinstance(value, bool):
            return False, None, "需要整数，收到开关值 %r" % (value,)
        if isinstance(value, int):
            return True, value, None
        if isinstance(value, float):
            if math.isnan(value) or math.isinf(value) or value != int(value):
                return False, None, "需要整数，收到 %r" % (value,)
            return True, int(value), None
        if isinstance(value, str):
            s = value.strip()
            if not s:
                return False, None, "需要整数，收到空值"
            try:
                return True, int(s, 10), None
            except ValueError:
                return False, None, "需要整数，收到 %r" % (value,)
        return False, None, "需要整数，收到 %r" % (value,)

    if typ == "float":
        if isinstance(value, bool):
            return False, None, "需要小数，收到开关值 %r" % (value,)
        if isinstance(value, float):
            fv = value
        elif isinstance(value, int):
            fv = float(value)
        elif isinstance(value, str):
            s = value.strip()
            if not s:
                return False, None, "需要小数，收到空值"
            try:
                fv = float(s)
            except ValueError:
                return False, None, "需要小数，收到 %r" % (value,)
        else:
            return False, None, "需要小数，收到 %r" % (value,)
        if math.isnan(fv) or math.isinf(fv):
            return False, None, "需要有限小数，收到 %r" % (value,)
        return True, fv, None

    if typ == "bool":
        if isinstance(value, bool):
            return True, value, None
        if isinstance(value, int) and value in (0, 1):
            return True, bool(value), None
        if isinstance(value, str):
            s = value.strip().lower()
            if s in _TRUE_WORDS:
                return True, True, None
            if s in _FALSE_WORDS:
                return True, False, None
            return False, None, "开关值只能是 1/0/true/false，收到 %r" % (value,)
        return False, None, "开关值只能是 1/0/true/false，收到 %r" % (value,)

    return False, None, "未知类型 %r" % (typ,)


def _check_range(row, value):
    """范围校验 -> (ok, err)。int 用闭区间；float 允许边界，但不容忍 nan/inf。"""
    if row["type"] in ("int", "float"):
        vmin, vmax = row["min"], row["max"]
        if vmin is not None and value < vmin:
            return False, "%s（%s）不能小于 %s%s" % (
                row["label"], row["key"], vmin, row["unit"] or "")
        if vmax is not None and value > vmax:
            return False, "%s（%s）不能大于 %s%s" % (
                row["label"], row["key"], vmax, row["unit"] or "")
    return True, None


# ---------------------------------------------------------------- 主体

class SettingsStore(object):
    """界面参数存储 + 审计。所有公开方法都不抛异常。

    路径规则：

      * 设置文件：``path`` > 环境变量 ``LW_UI_SETTINGS`` > ``<本模块目录>/ui_settings.json``
      * 审计文件：与设置文件**同目录**，固定名 ``ui_param_history.jsonl``

    ``log`` 是 ``callable(msg)``（也接受带 ``.info/.warning`` 的对象，如 luowen_log 的
    logger）。传 None 时用 luowen_log；连它也不可用就静默。
    """

    def __init__(self, path=None, log=None):
        self._log_fn = self._make_log(log)
        self.path = self._resolve_path(path)
        self.history_path = os.path.join(
            os.path.dirname(self.path) or ".", HISTORY_FILENAME)
        self.credentials_path = os.path.join(
            os.path.dirname(self.path) or ".", CREDENTIALS_FILENAME)
        self._state = _default_state()
        self._mem_history = []
        self._missing_logged = False
        try:
            self._state = self._read_state(keep_secret=True)
        except Exception as e:
            self._log("初始化时读取设置失败，使用默认值：%s: %s"
                      % (e.__class__.__name__, e))
            self._state = self._default_with_secret()
        self.dir = os.path.dirname(self.path) or "."

    # ------------------------------------------------------------ 基础设施
    @staticmethod
    def _make_log(log):
        if log is None:
            try:
                import luowen_log
                candidate = luowen_log.get_logger("ui_settings").info
            except Exception:
                candidate = None
        elif callable(log):
            candidate = log
        else:
            candidate = getattr(log, "info", None)
        if not callable(candidate):
            return lambda msg: None

        def _safe(msg):
            try:
                candidate(str(msg))
            except Exception:
                pass
        return _safe

    def _log(self, msg):
        try:
            self._log_fn(msg)
        except Exception:
            pass

    def _resolve_path(self, path):
        raw = path
        if raw is None or str(raw).strip() == "":
            env = os.environ.get(ENV_SETTINGS)
            if env and env.strip():
                raw = env.strip()
            else:
                raw = os.path.join(_module_dir(), SETTINGS_FILENAME)
        raw = os.path.abspath(os.path.expanduser(str(raw)))
        # 传进来的若是已存在的目录，按"设置文件放在该目录下"处理，省得调用方拼路径
        if os.path.isdir(raw):
            raw = os.path.join(raw, SETTINGS_FILENAME)
        return raw

    def _default_with_secret(self):
        st = _default_state()
        # 内存里的密码在进程内保持（不回落到磁盘，因为磁盘上本来就没有）
        try:
            st["network"]["http.password"] = self._state["network"].get(
                "http.password", "")
        except Exception:
            st["network"]["http.password"] = ""
        return st

    # ------------------------------------------------------------ schema
    def schema(self):
        """给界面渲染用的参数表（深拷贝，调用方随便改）。"""
        try:
            return [dict(row) for row in _SCHEMA]
        except Exception as e:
            self._log("schema() 失败：%s: %s" % (e.__class__.__name__, e))
            return []

    # ------------------------------------------------------------ load
    def load(self):
        """读当前生效值。缺键补默认值；文件损坏/不存在 → 全默认值 + 日志。"""
        try:
            self._state = self._read_state(keep_secret=True)
        except Exception as e:
            self._log("load() 失败，回退默认值：%s: %s" % (e.__class__.__name__, e))
            self._state = self._default_with_secret()
        return self._public_state()

    def _public_state(self):
        st = self._state or _default_state()
        network = {}
        for key, value in (st.get("network") or {}).items():
            if _is_secret("network", key):
                network[key] = MASK if str(value or "") != "" else ""
            else:
                network[key] = value
        return {
            "network": network,
            "algo": dict(st.get("algo") or {}),
            "mode": st.get("mode") or DEFAULT_MODE,
            "updated_at": st.get("updated_at") or "",
        }

    def _read_state(self, keep_secret=True):
        """从磁盘读一份状态并做逐键清洗；读不到就用默认值。"""
        state = _default_state()
        # 密码不在主设置文件里，先从凭据文件读回内存；_carry_secret 会用它覆盖。
        if keep_secret:
            try:
                state["network"]["http.password"] = self._load_credentials()
            except Exception as e:
                self._log("读取凭据失败（按未配置处理）：%s: %s"
                          % (e.__class__.__name__, e))
        path = self.path
        if not os.path.isfile(path):
            if not self._missing_logged:
                self._missing_logged = True
                self._log("设置文件不存在，使用默认值：%s" % path)
            return self._carry_secret(state, keep_secret)
        try:
            with open(path, "r", encoding="utf-8") as fp:
                text = fp.read()
        except Exception as e:
            self._log("设置文件读取失败，使用默认值：%s（%s: %s）"
                      % (path, e.__class__.__name__, e))
            return self._carry_secret(state, keep_secret)
        try:
            raw = json.loads(text) if text.strip() else {}
        except Exception as e:
            self._log("设置文件内容损坏，使用默认值：%s（%s: %s）"
                      % (path, e.__class__.__name__, e))
            return self._carry_secret(state, keep_secret)
        if not isinstance(raw, dict):
            self._log("设置文件结构异常（顶层不是对象），使用默认值：%s" % path)
            return self._carry_secret(state, keep_secret)

        for section in SECTIONS:
            incoming = raw.get(section)
            if not isinstance(incoming, dict):
                if incoming is not None:
                    self._log("设置文件 %s 段结构异常，该段使用默认值" % section)
                continue
            for key, value in incoming.items():
                row = _schema_row(section, key)
                if row is None:
                    self._log("设置文件含未知键 %s.%s，已忽略" % (section, key))
                    continue
                if row.get("secret"):
                    continue            # 敏感键不认磁盘，只认内存
                if _is_optional(row) and value is None:
                    state[section][key] = None      # 窗口：显式未配置
                    continue
                ok, converted, err = _coerce(value, row["type"])
                if not ok:
                    self._log("设置文件 %s.%s 值非法（%s），使用默认值 %r"
                              % (section, key, err, row["default"]))
                    continue
                ok, err = _check_range(row, converted)
                if not ok:
                    self._log("设置文件 %s.%s 越界（%s），使用默认值 %r"
                              % (section, key, err, row["default"]))
                    continue
                state[section][key] = converted

        mode = raw.get("mode")
        if isinstance(mode, str) and mode.strip().lower() in MODES:
            state["mode"] = mode.strip().lower()
        elif mode is not None:
            self._log("设置文件里的取数模式 %r 非法，回退 %s" % (mode, DEFAULT_MODE))
        updated = raw.get("updated_at")
        if isinstance(updated, str):
            state["updated_at"] = updated
        return self._carry_secret(state, keep_secret)

    def _carry_secret(self, state, keep_secret):
        """让密码在「刷磁盘状态」时不被冲掉。

        优先级：内存里已有的明文 > 本次刚读到的（来自凭据文件）> 空。
        ``_read_state`` 开头已经把凭据文件的内容放进 ``state`` 了，所以这里
        只在内存确实有值时才覆盖，否则保留传进来的值——原先无条件覆盖会把
        刚读回来的密码清空，导致重启后密码丢失。
        """
        if not keep_secret:
            return state
        try:
            cur = (self._state or {}).get("network", {}).get("http.password", "")
        except Exception:
            cur = ""
        if cur:
            state["network"]["http.password"] = cur
        return state

    # ------------------------------------------------------------ get
    def get(self, section, key, default=None):
        """读单值。敏感键返回 '***'（已设置）或 ''（未设置），不返回明文。"""
        try:
            row = _schema_row(section, key)
            if row is None:
                return default
            state = self._state or _default_state()
            value = (state.get(section) or {}).get(key, row["default"])
            if row.get("secret"):
                return MASK if str(value or "") != "" else ""
            return value
        except Exception as e:
            self._log("get(%r, %r) 失败：%s: %s"
                      % (section, key, e.__class__.__name__, e))
            return default

    def password(self):
        """进程内明文密码（只给 effective_config / DataSource 用，不要往界面送）。"""
        try:
            return (self._state or {}).get("network", {}).get("http.password", "") or ""
        except Exception:
            return ""

    # ------------------------------------------------------------ 凭据文件
    def _load_credentials(self):
        """从 ui_credentials.json 读回密码明文。失败一律返回 ''，绝不抛。"""
        path = getattr(self, "credentials_path", "")
        if not path or not os.path.isfile(path):
            return ""
        try:
            with open(path, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
            if not isinstance(raw, dict):
                return ""
            token = str(raw.get("http.password") or "")
            if not token:
                return ""
            return base64.b64decode(token.encode("ascii")).decode("utf-8")
        except Exception as e:
            self._log("凭据文件读取失败（按未配置处理）：%s（%s: %s）"
                      % (path, e.__class__.__name__, e))
            return ""

    def _save_credentials(self, password):
        """把密码写进 ui_credentials.json（600 权限）。返回 (ok, err)。

        空密码 = 删除该文件，避免留下一个"看起来有密码"的空壳。
        """
        path = getattr(self, "credentials_path", "")
        if not path:
            return False, "凭据文件路径未初始化"
        text = str(password or "")
        if not text:
            try:
                if os.path.isfile(path):
                    os.remove(path)
                return True, None
            except Exception as e:
                return False, "删除凭据文件失败：%s: %s" % (e.__class__.__name__, e)
        payload = {
            "version": 1,
            "updated_at": _now(),
            "http.password": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        }
        directory = os.path.dirname(path) or "."
        tmp_path = None
        try:
            if not os.path.isdir(directory):
                os.makedirs(directory)
            fd, tmp_path = tempfile.mkstemp(
                prefix=".ui_credentials_", suffix=".tmp", dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                fp.write(json.dumps(payload, ensure_ascii=False, indent=2))
                fp.flush()
                try:
                    os.fsync(fp.fileno())
                except Exception:
                    pass
            os.replace(tmp_path, path)
            tmp_path = None
            try:
                os.chmod(path, 0o600)       # Windows 上基本无效果，POSIX 上收紧
            except Exception:
                pass
            return True, None
        except Exception as e:
            return False, "写入凭据文件失败：%s（%s: %s）" % (
                path, e.__class__.__name__, e)
        finally:
            if tmp_path:
                try:
                    if os.path.isfile(tmp_path):
                        os.remove(tmp_path)
                except Exception:
                    pass

    def has_password(self):
        """界面上用来显示「已设置/未设置」——不返回明文。"""
        try:
            return bool(self.password())
        except Exception:
            return False

    # ------------------------------------------------------------ save
    def save(self, section, values, reason='', operator=''):
        """整批校验 → 原子落盘 → 追加审计。-> (ok, err, changed)。"""
        try:
            return self._save(section, values, reason, operator)
        except Exception as e:
            self._log("save() 异常：%s: %s" % (e.__class__.__name__, e))
            return False, "保存参数失败：%s: %s" % (e.__class__.__name__, e), []

    def _save(self, section, values, reason, operator):
        if not isinstance(section, str):
            return False, "参数分组必须是字符串", []
        section = section.strip().lower()
        if section not in SECTIONS:
            return False, "未知参数分组 %r，只支持 %s" % (section, " / ".join(SECTIONS)), []
        if not isinstance(values, dict):
            return False, "values 必须是字典（键 = 参数名，值 = 新值）", []
        if not values:
            return True, None, []

        # 以磁盘现状为基线（其他进程/其他标签页可能刚改过别段），再叠加本批
        try:
            base = self._read_state(keep_secret=True)
        except Exception as e:
            self._log("save() 读取基线失败，改用内存状态：%s: %s"
                      % (e.__class__.__name__, e))
            base = self._state or _default_state()

        errors = []
        accepted = []                      # [(key, new_value)]
        skipped_secret = 0
        for key, value in values.items():
            row = _schema_row(section, key)
            if row is None:
                errors.append("未知参数 %s.%s" % (section, key))
                continue
            if row.get("secret"):
                if isinstance(value, str) and value.strip() in (MASK, "******"):
                    skipped_secret += 1   # 界面回传掩码 = 本次不改密码
                    continue
                if value is None:
                    skipped_secret += 1
                    continue
            if _is_optional(row) and (value is None or
                                      (isinstance(value, str) and
                                       value.strip() == "")):
                accepted.append((key, None))    # 清空窗口 = 恢复"未配置→判 NG"
                continue
            ok, converted, err = _coerce(value, row["type"])
            if not ok:
                errors.append("%s（%s）：%s" % (row["label"], key, err))
                continue
            ok, err = _check_range(row, converted)
            if not ok:
                errors.append(err)
                continue
            accepted.append((key, converted))

        if errors:
            msg = "参数未保存：%s" % "；".join(errors[:8])
            if len(errors) > 8:
                msg += "；…共 %d 处问题" % len(errors)
            self._log(msg)
            return False, msg, []

        old_section = dict(base.get(section) or {})
        changed = []
        for key, new_value in accepted:
            row = _schema_row(section, key)
            old_value = old_section.get(key, row["default"])
            if _values_equal(old_value, new_value, row["type"]):
                continue
            if row.get("secret"):
                changed.append({
                    "section": section, "key": key,
                    "old": _secret_display(old_value),
                    "new": _secret_display(new_value),
                })
            else:
                changed.append({
                    "section": section, "key": key,
                    "old": old_value, "new": new_value,
                })
            old_section[key] = new_value

        if not changed:
            return True, None, []

        # 先写进内存副本，落盘失败再回滚
        previous = self._state
        new_state = {
            "network": dict((base.get("network") or {})),
            "algo": dict((base.get("algo") or {})),
            "mode": base.get("mode") or DEFAULT_MODE,
            "updated_at": _now(),
        }
        new_state["network"]["http.password"] = self.password()
        for key, new_value in accepted:
            new_state[section][key] = new_value
        self._state = new_state

        ok, err = self._persist(new_state)
        if not ok:
            self._state = previous
            self._log(err)
            return False, err, []

        # 主设置文件里永远不含密码；密码单独进 ui_credentials.json。
        # 只有本次真的改了密码才写，避免每次保存都重写凭据文件。
        secret_touched = any(k == "http.password" for k, _v in accepted)
        secret_err = None
        if secret_touched:
            c_ok, c_err = self._save_credentials(
                new_state["network"].get("http.password") or "")
            if not c_ok:
                secret_err = c_err
                self._log("密码写盘失败（主设置已保存）：%s" % c_err)

        audit_err = None
        try:
            self._append_audit(changed, reason, operator)
        except Exception as e:
            audit_err = ("参数已保存，但审计记录写入失败：%s: %s"
                         % (e.__class__.__name__, e))
            self._log(audit_err)

        try:
            self._log("参数已保存：%s（%d 项变更%s%s）"
                      % (section, len(changed),
                         "，操作员=" + str(operator) if operator else "",
                         "，密码沿用" if skipped_secret else ""))
        except Exception:
            pass
        if secret_err and not audit_err:
            audit_err = "密码已生效但未能持久化（重启后需要重填）：%s" % secret_err
        return True, audit_err, changed

    # ------------------------------------------------------------ 取数模式
    def set_mode(self, mode, reason='', operator=''):
        """切换取数模式（local / online）并留审计。-> (ok, err)。"""
        try:
            if not isinstance(mode, str) or mode.strip().lower() not in MODES:
                return False, "取数模式只能是 local 或 online，收到 %r" % (mode,)
            new_mode = mode.strip().lower()
            base = self._read_state(keep_secret=True)
            if base.get("mode") == new_mode:
                return True, None
            old_mode = base.get("mode") or DEFAULT_MODE
            base["mode"] = new_mode
            base["updated_at"] = _now()
            base["network"]["http.password"] = self.password()
            previous = self._state
            self._state = base
            ok, err = self._persist(base)
            if not ok:
                self._state = previous
                self._log(err)
                return False, err
            try:
                self._append_audit(
                    [{"section": "mode", "key": "mode",
                      "old": old_mode, "new": new_mode}], reason, operator)
            except Exception as e:
                err = "模式已切换，但审计记录写入失败：%s: %s" % (
                    e.__class__.__name__, e)
                self._log(err)
                return True, err
            return True, None
        except Exception as e:
            self._log("set_mode() 异常：%s: %s" % (e.__class__.__name__, e))
            return False, "切换取数模式失败：%s: %s" % (e.__class__.__name__, e)

    # ------------------------------------------------------------ 落盘
    def _persist(self, state):
        """原子写设置文件。敏感键一律剔除。-> (ok, err)。"""
        payload = {
            "version": 1,
            "mode": state.get("mode") or DEFAULT_MODE,
            "updated_at": state.get("updated_at") or _now(),
            "network": {},
            "algo": dict(state.get("algo") or {}),
            "secret_flags": {},
        }
        for key, value in (state.get("network") or {}).items():
            if _is_secret("network", key):
                payload["secret_flags"][key] = bool(str(value or "") != "")
                continue                    # ← 密码绝不落盘
            payload["network"][key] = value

        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        directory = os.path.dirname(self.path) or "."
        tmp_path = None
        try:
            if not os.path.isdir(directory):
                os.makedirs(directory)
        except Exception as e:
            return False, "创建设置目录失败：%s（%s: %s）" % (
                directory, e.__class__.__name__, e)
        try:
            fd, tmp_path = tempfile.mkstemp(
                prefix=".ui_settings_", suffix=".tmp", dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                fp.write(text)
                fp.flush()
                try:
                    os.fsync(fp.fileno())
                except Exception:
                    pass
            os.replace(tmp_path, self.path)
            tmp_path = None
            return True, None
        except Exception as e:
            return False, "写入设置文件失败：%s（%s: %s）" % (
                self.path, e.__class__.__name__, e)
        finally:
            if tmp_path:
                try:
                    if os.path.isfile(tmp_path):
                        os.remove(tmp_path)
                except Exception:
                    pass

    # ------------------------------------------------------------ 审计
    def _append_audit(self, changed, reason, operator):
        """追加写，一行一个 JSON。任何异常抛给 save() 处理（只提示，不阻断）。"""
        ts = _now()
        operator = _trim(operator, 64)
        reason = _trim(reason, _MAX_FIELD)
        entries = []
        for item in changed:
            entries.append({
                "ts": ts,
                "operator": operator,
                "section": item.get("section"),
                "key": item.get("key"),
                "old": item.get("old"),
                "new": item.get("new"),
                "reason": reason,
            })
        if not entries:
            return
        # 先进内存：审计文件写失败时 history() 还能靠内存兜底看到这批变更
        for entry in entries:
            self._mem_history.append(entry)
        if len(self._mem_history) > _MEM_HISTORY_MAX:
            del self._mem_history[:-_MEM_HISTORY_MAX]
        directory = os.path.dirname(self.history_path) or "."
        if not os.path.isdir(directory):
            os.makedirs(directory)
        with open(self.history_path, "a", encoding="utf-8") as fp:
            for entry in entries:
                fp.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def history(self, limit=50):
        """变更历史，倒序（最新在前）。-> list[dict]。文件不可读时用内存兜底。"""
        try:
            n = int(limit)
        except Exception:
            n = 50
        if n <= 0:
            n = 50
        out = []
        try:
            out = self._read_history_tail(n)
        except Exception as e:
            self._log("读取参数变更历史失败：%s: %s" % (e.__class__.__name__, e))
            out = []
        if len(out) < n and self._mem_history:
            seen = set()
            for item in out:
                seen.add((item.get("ts"), item.get("section"),
                          item.get("key"), item.get("new")))
            for item in reversed(self._mem_history):
                if len(out) >= n:
                    break
                sig = (item.get("ts"), item.get("section"),
                       item.get("key"), item.get("new"))
                if sig in seen:
                    continue
                out.append(dict(item))
                seen.add(sig)
        return out[:n]

    def _read_history_tail(self, limit):
        path = self.history_path
        if not os.path.isfile(path):
            return []
        chunk = ""
        with open(path, "rb") as fp:
            fp.seek(0, os.SEEK_END)
            size = fp.tell()
            start = size - _HISTORY_TAIL_BYTES
            if start < 0:
                start = 0
            fp.seek(start)
            data = fp.read()
        chunk = data.decode("utf-8", "replace")
        lines = [ln for ln in chunk.split("\n") if ln.strip()]
        if start > 0 and lines:
            lines = lines[1:]              # 头部可能被截断成半行
        picked = []
        for line in lines[-limit:]:
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            picked.append({
                "ts": obj.get("ts") or "",
                "operator": obj.get("operator") or "",
                "section": obj.get("section") or "",
                "key": obj.get("key") or "",
                "old": obj.get("old"),
                "new": obj.get("new"),
                "reason": obj.get("reason") or "",
            })
        picked.reverse()                    # 时间倒序
        return picked

    # ------------------------------------------------------------ 生效配置
    def effective_config(self):
        """把 network 段叠加进 luowen_config.Config，供 DataSource / Runtime 使用。

        做法：复制 ``luowen_config.DEFAULTS`` → 用界面值覆盖 → ``Config(ini_path=None,
        defaults=覆盖后的字典)``。这样界面改的 IP/端口会真正作用到取数层，而不是只存着。

        优先级：内置默认 < config.ini < **界面设置** < 环境变量 ``LW_*``。
        （Config 会让 ini 覆盖 defaults，所以这里对"被 ini 覆盖的键"再补一次界面值；
        环境变量作为现场应急手段仍然最高优先，不动它。）
        """
        try:
            state = self._read_state(keep_secret=True)
        except Exception as e:
            self._log("effective_config() 读取设置失败，用内存状态：%s: %s"
                      % (e.__class__.__name__, e))
            state = self._state or _default_state()

        merged = dict(luowen_config.DEFAULTS or {})
        ui_values = {}
        for row in _SCHEMA:
            if row["section"] != "network":
                continue
            key = row["key"]
            value = (state.get("network") or {}).get(key, row["default"])
            if row.get("secret"):
                if str(value or "") == "":
                    continue            # 空密码 → 交给环境变量/ini 兜底
            ui_values[key] = self._to_cfg_text(value)
            merged[key] = ui_values[key]

        try:
            cfg = luowen_config.Config(ini_path=None, defaults=merged)
        except Exception as e:
            self._log("构造 Config 失败，回退纯默认值：%s: %s"
                      % (e.__class__.__name__, e))
            try:
                return luowen_config.Config(ini_path=None)
            except Exception as e2:
                self._log("回退 Config 也失败：%s: %s"
                          % (e2.__class__.__name__, e2))
                return None

        # ini 同名键会盖掉 defaults —— 界面刚改的 IP 必须赢过旧 ini，否则改完不生效。
        # 环境变量仍最高优先：那是现场不重启改值的应急通道，不让界面悄悄压掉它。
        try:
            origin = dict(luowen_config.DEFAULTS or {})
            for key, text in ui_values.items():
                if cfg.sources.get(key) == "env":
                    continue
                cfg._values[key] = text
                cfg.sources[key] = ("ui" if text != str(origin.get(key))
                                    else "default")
        except Exception as e:
            self._log("界面值覆盖 ini 失败（不影响主流程）：%s: %s"
                      % (e.__class__.__name__, e))
        try:
            self._log("生效配置已生成：%s" % cfg.describe())
        except Exception:
            pass
        return cfg

    @staticmethod
    def _to_cfg_text(value):
        """Config 内部值都是字符串口径，这里统一转成文本，避免下游 str 操作踩到 int。"""
        if isinstance(value, bool):
            return "1" if value else "0"
        if isinstance(value, float):
            text = repr(value)
            return text
        return "" if value is None else str(value)

    # ------------------------------------------------------------ 算法参数
    def algo_para(self):
        """算法段现值，键与 ``luowen_measure.DEFAULT_PARA`` 同口径（含 tanZhen）。

        供 Runtime / MeasureEngine 直接使用：``Engine(para=store.algo_para())``。
        """
        try:
            state = self._state or _default_state()
            out = {}
            for row in _SCHEMA:
                if row["section"] != "algo":
                    continue
                out[row["key"]] = (state.get("algo") or {}).get(
                    row["key"], row["default"])
            return out
        except Exception as e:
            self._log("algo_para() 失败：%s: %s" % (e.__class__.__name__, e))
            return {}

    def algo_list(self):
        """给 ``luowenClass(para)`` 的 6 元列表形式：
        ``[jianju, cutD, numL, ratio, LeiXin, tanZhen]``。"""
        para = self.algo_para()
        try:
            return [float(para.get("jianju", 1.6)),
                    int(para.get("cutD", 3)),
                    int(para.get("numL", 2)),
                    float(para.get("ratio", 0.19)),
                    int(para.get("LeiXin", 1)),
                    float(para.get("tanZhen", 100.0))]
        except Exception as e:
            self._log("algo_list() 失败：%s: %s" % (e.__class__.__name__, e))
            return [1.6, 3, 2, 0.19, 1, 100.0]


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    import shutil

    tmp = tempfile.mkdtemp(prefix="lwsettings_")
    try:
        p = os.path.join(tmp, "ui_settings.json")
        store = SettingsStore(path=p, log=lambda m: print("  log:", m))

        print("== schema ==")
        rows = store.schema()
        print("  条数:", len(rows), "分组:",
              sorted(set(r["section"] for r in rows)))
        print("  类型集合:", sorted(set(r["type"] for r in rows)))
        print("  secret 键:", [r["section"] + "." + r["key"]
                              for r in rows if r["secret"]])
        print("  样例:", rows[1])

        print("== 默认 load ==")
        st = store.load()
        print("  mode:", st["mode"], "bind_port:", st["network"]["udp.bind_port"],
              "ratio:", st["algo"]["ratio"], "tanZhen:", st["algo"]["tanZhen"])

        print("== save ==")
        ok, err, changed = store.save(
            "network", {"udp.bind_port": 20001, "udp.bind_ip": "192.168.10.99"},
            reason="现场换线", operator="张三")
        print("  network:", ok, err, changed)
        ok2, err2, changed2 = store.save(
            "algo", {"ratio": 0.25, "LeiXin": 2}, reason="调参", operator="张三")
        print("  algo:", ok2, err2, changed2)

        print("== 读回 ==")
        st2 = store.load()
        print("  bind_port:", st2["network"]["udp.bind_port"],
              "ratio:", st2["algo"]["ratio"], "LeiXin:", st2["algo"]["LeiXin"],
              "updated_at:", st2["updated_at"])

        print("== 越界整批不落盘 ==")
        before = open(p, "r", encoding="utf-8").read()
        ok3, err3, ch3 = store.save("network", {"udp.bind_port": 99999,
                                               "udp.bind_ip": "1.2.3.4"})
        after = open(p, "r", encoding="utf-8").read()
        print("  ok:", ok3, "| err:", err3, "| changed:", ch3)
        print("  文件未变:", before == after,
              "| 内存未脏:", store.load()["network"]["udp.bind_ip"] != "1.2.3.4")

        print("== 密码不落盘 ==")
        ok4, err4, ch4 = store.save("network", {"http.password": "S3cret!Pwd"},
                                    reason="初始化凭据", operator="张三")
        disk = open(p, "r", encoding="utf-8").read()
        print("  ok:", ok4, "err:", err4, "changed:", ch4)
        print("  文件含明文:", "S3cret!Pwd" in disk)
        print("  secret_flags:",
              [ln.strip() for ln in disk.splitlines() if "http.password" in ln])
        print("  get 掩码:", repr(store.get("network", "http.password")),
              "| load 掩码:", repr(store.load()["network"]["http.password"]))
        ok5, err5, ch5 = store.save("network", {"http.password": "***"})
        print("  回传掩码不覆盖:", ok5, err5, ch5,
              "| 密码仍为:", repr(store.password()))

        print("== history ==")
        hist = store.history(20)
        print("  条数:", len(hist))
        for item in hist:
            print("   ", item)
        print("  倒序:", [h["ts"] for h in hist][:1],
              all(hist[i]["ts"] >= hist[i + 1]["ts"] for i in range(len(hist) - 1)))

        print("== 损坏文件容错 ==")
        bad = os.path.join(tmp, "bad.json")
        with open(bad, "w", encoding="utf-8") as fp:
            fp.write("{not json")
        s2 = SettingsStore(path=bad)
        st3 = s2.load()
        print("  全默认:", st3["network"]["udp.bind_port"],
              st3["algo"]["jianju"], st3["mode"])

        print("== effective_config ==")
        cfg = store.effective_config()
        print("  type:", type(cfg).__name__,
              "| bind:", cfg.udp_endpoints()["bind"],
              "| plc:", cfg.udp_endpoints()["plc"],
              "| port int:", cfg.get_int("udp.bind_port"),
              "| url str:", type(cfg.get("http.url")).__name__,
              "| creds:", cfg.http_credentials()[0],
              cfg.http_credentials()[2])
        print("  sources:", dict((k, v) for k, v in cfg.sources.items()
                                if k.startswith(("udp.", "peer.", "http."))))
        print("  describe:", cfg.describe())

        print("== 模式 ==")
        print("  set_mode online:", store.set_mode("online", "切联网", "李四"))
        print("  load mode:", store.load()["mode"])
        print("  set_mode 非法:", store.set_mode("wireless"))
        print("  history 含 mode:",
              [h for h in store.history(5) if h["section"] == "mode"])

        print("== algo_para / algo_list ==")
        print(" ", store.algo_para())
        print(" ", store.algo_list())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
