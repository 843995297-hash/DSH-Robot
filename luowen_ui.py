#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""luowen_ui.py —— 螺纹检测程序的浏览器操作界面（服务端，单文件，纯标准库）

设计目标（对应用户三条诉求）
--------------------------------
1. **双模式取数**：页面上单选「本地复测文件」/「联网通讯下载」，两套取数逻辑
   都委托给 ``luowen_inputs.InputHub``（含 HTTP→本地 CSV 的降级说明）。
2. **参数可改可留痕**：``luowen_settings.SettingsStore`` 提供 schema/校验/审计，
   本文件只做 HTTP 封装；保存成功后**必须** ``hub.refresh(store.effective_config())``，
   否则界面改的 IP/端口对取数层不生效（effective_config() 每次返回新 Config）。
3. **多图同页**：测量后用 ``luowen_plots.render_all(engine.last_lw, values)`` 在
   请求线程里渲染 4 张 PNG，字节留在内存，页面用 ``/api/plot?run=&key=`` 直取。

约束
----
* 只用标准库：http.server / socketserver / json / threading / webbrowser /
  urllib.parse。**不引入 flask 等任何第三方依赖**。
* 现场 Python 3.6.5 没有 ``http.server.ThreadingHTTPServer``（3.7+ 才有），
  因此自己用 ``socketserver.ThreadingMixIn + HTTPServer`` 拼一个。
* 服务端任何异常都只影响当次请求（返回 {"ok": false, "err": "中文原因"}），
  绝不让进程退出。
* 前端不引 CDN（现场常断外网），原生 HTML/JS/CSS 放在同目录 ``ui/`` 下。

启动
----
    python luowen_ui.py                     # 127.0.0.1:8765 并自动开浏览器
    python luowen_ui.py --port 8791 --no-browser
    python luowen_ui.py --settings D:/x/ui_settings.json --data-root D:/lW_JianCe
"""

from __future__ import print_function

import argparse
import calendar
import collections
import contextlib
import ctypes
import json
import math
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser

import http.server
import socketserver
import urllib.parse

# matplotlib 必须在任何导入之前钉死成 Agg：现场这台机器没有 GUI 会话，
# 默认 TkAgg 会让 main.py 里的 myPlot 弹窗/报错。
os.environ.setdefault("MPLBACKEND", "Agg")

_SINGLE_INSTANCE_HANDLE = None


def _acquire_single_instance():
    """Hold one named Windows mutex for all service launch paths."""
    global _SINGLE_INSTANCE_HANDLE
    if os.name != "nt":
        return True

    try:
        from ctypes import wintypes

        class _SecurityAttributes(ctypes.Structure):
            _fields_ = [
                ("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL),
            ]

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        security_descriptor = wintypes.LPVOID()
        convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
        convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                            ctypes.POINTER(wintypes.LPVOID),
                            ctypes.POINTER(wintypes.DWORD)]
        convert.restype = wintypes.BOOL
        security = None
        if convert("D:(A;;GA;;;SY)(A;;GA;;;AU)", 1,
                   ctypes.byref(security_descriptor), None):
            security = _SecurityAttributes(
                ctypes.sizeof(_SecurityAttributes), security_descriptor, False)

        create_mutex = kernel32.CreateMutexW
        create_mutex.argtypes = [ctypes.POINTER(_SecurityAttributes),
                                 wintypes.BOOL, wintypes.LPCWSTR]
        create_mutex.restype = wintypes.HANDLE
        mutex_name = os.environ.get("LW_APP_MUTEX_NAME") or "Global\\LuoWenMeasurementApp"
        handle = create_mutex(ctypes.byref(security) if security else None,
                              False, mutex_name)
        error_code = ctypes.get_last_error()
        if security_descriptor:
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]
            kernel32.LocalFree.restype = ctypes.c_void_p
            kernel32.LocalFree(security_descriptor)
        if not handle:
            raise ctypes.WinError(error_code)
        if error_code == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        _SINGLE_INSTANCE_HANDLE = handle
        return True
    except Exception as exc:
        print("无法建立单实例锁，停止启动：%s" % exc, file=sys.stderr)
        return False


def _release_single_instance():
    global _SINGLE_INSTANCE_HANDLE
    if _SINGLE_INSTANCE_HANDLE is None or os.name != "nt":
        return
    try:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(
            _SINGLE_INSTANCE_HANDLE)
    except Exception:
        pass
    _SINGLE_INSTANCE_HANDLE = None


_HERE = os.path.dirname(os.path.abspath(__file__))


def _resource_dir():
    """打包成 EXE 后的资源根目录。

    PyInstaller 单文件模式会把 datas/ 解到临时目录 ``sys._MEIPASS``，而
    ``__file__`` 也指向那里；源码模式下两者就是同一处。**只用于读**，
    任何要落盘的路径不能基于它（临时目录退出即删）。
    """
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", _HERE)
    return _HERE


UI_DIR = os.path.join(_resource_dir(), "ui")

import luowen_settings          # noqa: E402  (要在 MPLBACKEND 之后导入)
import luowen_inputs            # noqa: E402
import luowen_measure           # noqa: E402
import luowen_param             # noqa: E402

# UDP 参数监听（页面接管 main.py 的监听职责）。缺模块时整体降级为「仅页面参数」。
try:
    import luowen_param_udp     # noqa: E402
except Exception:               # pragma: no cover
    luowen_param_udp = None

# 通讯调试（收发原始帧）。缺模块时通讯调试页整体不可用，其余功能不受影响。
try:
    import luowen_comm          # noqa: E402
except Exception:               # pragma: no cover
    luowen_comm = None

# 上位机 DZDC 的 C10/C11（TCP 短连接）。缺模块时上位机链路整体降级为
# 「只按页面/PLC 下发的参数测量，不回结果」，测量本身不受影响。
try:
    import luowen_dzdc          # noqa: E402
except Exception:               # pragma: no cover
    luowen_dzdc = None

# 按原 main.py 的契约归档（CSV 副本 + JPG 结果图 + Excel 追加行）。
# 缺模块时只是不归档，测量与回结果照常。
try:
    import luowen_archive       # noqa: E402
except Exception:               # pragma: no cover
    luowen_archive = None

# 帧解析只给自检用（验"发出去的帧能被本仓库解析回原文"）；
# 页面功能不依赖它，所以同样做可选导入，缺了也不影响启动。
try:
    import luowen_proto         # noqa: E402
except Exception:               # pragma: no cover
    luowen_proto = None

try:                            # 历史库（④ 测量历史）；缺模块时历史功能整体降级
    import luowen_store         # noqa: E402
except Exception:               # pragma: no cover
    luowen_store = None

try:                            # luowen_datasource 只用于构造 FetchResult
    import luowen_datasource    # noqa: E402
except Exception:               # pragma: no cover - 缺模块时退化为让引擎自己取数
    luowen_datasource = None

_PLOTS_MOD = None
_PLOTS_TRIED = False

#: 取不到可信数据（取数/解析失败）时回给 PLC/上位机的 NG 报文。
#: **必须与 ``luowen_measure.__call__`` 异常分支那段字面量逐字符一致**
#: （luowen_measure.py:233）：上位机与 PLC 都按 ``E,0;`` 判全 NG，两处一旦
#: 不同会出现「算法崩是 NG、取数失败是别的东西」的口径分裂。
NG_PAYLOAD = "E,0;0,0,0,0,0,0,0,0;0,0,0,0,0,0,0,0"

# 首次导入必须串行化：matplotlib 导入要 0.5s+，若在 import 完成之前就置 _PLOTS_TRIED，
# 这段窗口里并发到达的线程会直接拿到 _PLOTS_MOD(None)，误判「图像模块不可用」
# （现场表现就是两人同时点「开始测算」，除第一路外其余 images 全 ok=false）。
_PLOTS_LOCK = threading.Lock()


def _plots():
    """惰性导入 luowen_plots：matplotlib 导入要 0.5s+，且缺依赖时服务仍要能起。

    双重检查加锁（double-checked locking）：
      * 尝试结束后 _PLOTS_TRIED 为真，之后的调用走无锁快路径，直接返回既有结论；
      * 只有首次进入时才拿锁，并发线程在锁上等待，等到的必然是终态：
        要么是模块对象，要么是确定的 None（且只打一条中文告警）。
    _PLOTS_TRIED 必须在 _PLOTS_MOD 赋值「之后」、且仍在锁内才置 True；
    顺序颠倒就会重现上述竞态。
    """
    global _PLOTS_MOD, _PLOTS_TRIED
    if _PLOTS_TRIED:                    # 快路径：已尝试过，不加锁
        return _PLOTS_MOD
    with _PLOTS_LOCK:
        if not _PLOTS_TRIED:            # 二次检查：可能已被别的线程导入完
            try:
                import luowen_plots
                _PLOTS_MOD = luowen_plots
            except Exception as e:
                _PLOTS_MOD = None
                _LOG_EARLY("luowen_plots 不可用（将不显示图像）：%s: %s"
                           % (e.__class__.__name__, e))
            _PLOTS_TRIED = True         # 最后一步：结论已确定才置位
    return _PLOTS_MOD


def _LOG_EARLY(msg):
    sys.stderr.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    try:
        sys.stderr.flush()
    except Exception:
        pass


# --------------------------------------------------------------------------- 工具

def _now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


# 高清放大图的 dpi 口径：与 luowen_plots 内 _DPI_MIN/_DPI_MAX 对齐。
# 这里再挡一道，是为了「交互式取图宁可回落也不要 400」——
# 用户在地址栏手改 ?dpi=abc 时应该看到图，而不是报错页。
PLOT_DPI_DEFAULT = 110
PLOT_DPI_MIN = 60
PLOT_DPI_MAX = 400


# 测量历史的保留天数：每次「开始测算」写一条，服务每天清一次 90 天前的行。
HISTORY_RETENTION_DAYS = 90


def _date_bound(raw, is_end):
    """把 ``YYYY-MM-DD``（也容忍 ``YYYY/MM/DD`` 与带时间）转成 UTC ISO8601 边界。

    返回 ``(utc_iso 或 None)``，**绝不抛异常**：解析不了就当没给（界面上的
    date 输入框清空/被手改坏时不该让整页查询报 500）。

    ``since`` 取当天 00:00:00.000Z 之前不行——用户填的是**本地日期**，
    所以按本地时区解释再换算成 UTC，与库里的 ts_utc（UTC）可直接比字符串。
    库里 ts_utc 是定长的 ``YYYY-MM-DDTHH:MM:SS.mmmZ``，因此字典序即时间序。
    """
    s = str(raw or "").strip()
    if not s:
        return None
    s = s.replace("/", "-")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            t = time.strptime(s, fmt)
        except Exception:
            continue
        return time.strftime("%Y-%m-%dT%H:%M:%S.000Z",
                             time.gmtime(calendar.timegm(t) + time.timezone))
    try:
        t = time.strptime(s[:10], "%Y-%m-%d")
    except Exception:
        return None
    hh, mm, ss = (23, 59, 59) if is_end else (0, 0, 0)
    t = time.struct_time((t.tm_year, t.tm_mon, t.tm_mday, hh, mm, ss, 0, 0, -1))
    epoch = calendar.timegm(t) + time.timezone
    # 本地时间 -> UTC：time.timezone 是「本地相对 UTC 的秒差，西正东负」，
    # 现场工控机是固定 +08:00、无夏令时，故直接算，不用 mktime（tm_isdst=-1
    # 在不同机器上会飘）。2026-11-05 实测：since=2026-11-05 -> 2026-11-04T16:00:00.000Z。
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(epoch))


#: myPlot 原样画的那张整图（现场叫 DzicsPlot.jpg）在图像网格里的 key。
#: 它与 luowen_plots 的 4 张 Agg 图不同源：不是重画的，而是把归档用的
#: 同一份 JPEG 字节直接喂给页面，所以单独一个 key、不走 dpi 重渲染。
LEGACY_IMAGE_KEY = "legacy"

#: ``<path.pic_dir>/legacy`` 下最多留多少张整图副本（供历史回看）。
#: 只跟内存里保留的测算次数挂钩会太小，独立批次数百张后按 500 留一个折中值。
LEGACY_KEEP = 500


def _jpeg_size(data):
    """从 JPEG 的 SOF 段解出 ``(w, h)``，不依赖 PIL；解不出返回 ``(0, 0)``。"""
    try:
        if not data or data[:2] != b"\xff\xd8":
            return (0, 0)
        i, n = 2, len(data)
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg_len = (data[i + 2] << 8) | data[i + 3]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h = (data[i + 5] << 8) | data[i + 6]
                w = (data[i + 7] << 8) | data[i + 8]
                return (w, h)
            i += 2 + max(0, seg_len)
    except Exception:
        pass
    return (0, 0)


def _plot_dpi(raw):
    """把 /api/plot 的 dpi 参数归一化。

    返回 None 表示「按标准清晰度走缓存」（缺省/非数字/越界/等于 110）；
    返回一个 60..400 的整数表示「按该 dpi 重渲染」。
    绝不抛异常 —— 非法输入一律当成没给。
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if raw == "":
            return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    if value < PLOT_DPI_MIN or value > PLOT_DPI_MAX:
        return None
    if value == PLOT_DPI_DEFAULT:
        return None            # 与缓存那份等价，没必要重渲染
    return value


class _argv_guard(object):
    """测量期间把 sys.argv 收窄成「只有脚本名」。

    为什么需要：``luowen_measure.load_main_module()`` 是 exec main.py 的源码，
    而 main.py 末尾有::

        if len(sys.argv) > 1:
            _rc_replay = cli_replay(sys.argv)
            if _rc_replay is not None:
                sys.exit(_rc_replay)
        main()

    服务进程启动时 argv 里是 ``--port 8792 --no-browser``，exec 到这里会被
    cli_replay 当成参数并 **sys.exit()**。SystemExit 不是 Exception，
    ``MeasureEngine.__call__`` 的 except 抓不到，结果就是请求线程静默消失、
    浏览器收到 RemoteDisconnected（本次实测就是这样炸的）。所以：
      1. exec 前后把 argv 换成 ``[argv0]``；
      2. 同时兜住 SystemExit，绝不让它跳出请求线程。
    """

    def __init__(self, log=None):
        self._log = log
        self._saved = None

    def __enter__(self):
        self._saved = list(sys.argv)
        if len(self._saved) > 1:
            sys.argv = self._saved[:1]
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._saved is not None:
            sys.argv = self._saved
        if exc_type is not None and issubclass(exc_type, SystemExit):
            if self._log:
                self._log("测量期间拦下 SystemExit(%r)：main.py 模块级 cli_replay 被触发，"
                          "已忽略（接口仍会返回 NG 报文）" % (getattr(exc, "code", None),))
            return True          # 吞掉，不让请求线程死
        return False


def _jsonable(obj, _depth=0):
    """把任意结构洗成 json.dumps 能吃的形态（NaN/Inf → None，未知对象 → str）。"""
    if _depth > 12:
        return str(obj)
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, str):
        return obj
    if isinstance(obj, bytes):
        return obj.decode("utf-8", "replace")
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        return obj if (not math.isnan(obj) and not math.isinf(obj)) else None
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out[str(k)] = _jsonable(v, _depth + 1)
        return out
    if isinstance(obj, (list, tuple, set)):
        return [_jsonable(v, _depth + 1) for v in obj]
    try:
        return str(obj)
    except Exception:
        return "<unserializable>"


def _apply_data_root(cfg, data_root):
    """--data-root 覆盖 path.data_root / path.csv_dir（优先级：env > 命令行 > ini > 默认）。

    Config 没有公开的 setter，这里直接写 ``_values``/``sources``；失败就静默放过，
    不让一个可选参数把服务弄挂。环境变量仍然最高优先（现场应急通道）。
    """
    if not data_root:
        return cfg
    try:
        root = os.path.abspath(str(data_root))
    except Exception:
        return cfg
    csv_dir = os.path.join(root, "DZICS_CSVDATA")
    if not os.path.isdir(csv_dir):
        csv_dir = root
    for key, value in (("path.data_root", root), ("path.csv_dir", csv_dir)):
        try:
            if cfg.sources.get(key) == "env":
                continue
            cfg._values[key] = value
            cfg.sources[key] = "cli"
        except Exception:
            pass
    return cfg


class HttpError(Exception):
    """带 HTTP 状态码的中文错误（handler 里统一转成 JSON）。"""

    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = int(code)
        self.message = message


# --------------------------------------------------------------------------- 状态

class _ResolvedSource(object):
    """把已经取好的 (x, y) 喂给 MeasureEngine，避免二次取数。

    ``InputHub.resolve()`` 已经做过模式判定/降级/新鲜度标记，直接复用它的结果，
    否则引擎会再走一遍 DataSource，可能取到另一份文件、且降级原因对不上。
    """

    def __init__(self, x, y, info):
        self.x = list(x or [])
        self.y = list(y or [])
        self.info = dict(info or {})

    def fetch(self, csv_path=None):
        if luowen_datasource is None:
            return _FallbackFetch(self.x, self.y, self.info)
        return luowen_datasource.FetchResult(True, list(self.x), list(self.y),
                                             dict(self.info))


class _FallbackFetch(object):
    """luowen_datasource 缺失时的最小替身（仅属性，不参与计算）。"""

    def __init__(self, x, y, info):
        self.ok = True
        self.x = x
        self.y = y
        self.info = info
        self.error = None


class App(object):
    """进程级共享状态：设置、取数、测量、图像缓存。"""

    MAX_RUNS = 8
    IMAGE_KEYS = ("raw", "segment", "flank", "result", LEGACY_IMAGE_KEY)

    def __init__(self, settings_path=None, data_root=None, log=None,
                 history_db=None):
        self.log = log or _LOG_EARLY
        self.data_root = data_root
        self.history_db = history_db
        self.lock = threading.RLock()          # 设置/模式变更
        self.measure_lock = threading.Lock()   # 测算串行（引擎不是线程安全的）
        self.started_at = time.time()
        self.runs = collections.OrderedDict()
        self.last_run = None
        self._run_seq = 0
        self._hist = None                      # 惰性构造的 MeasurementStore
        self._hist_path = None
        self._hist_err = None
        self._last_purge_day = None
        self._hist_lock = threading.Lock()

        self.store = luowen_settings.SettingsStore(settings_path, log=self.log)
        state = self.store.load()
        self.hub = luowen_inputs.InputHub(self._cfg(), log=self.log)
        mode = str(state.get("mode") or luowen_settings.DEFAULT_MODE)
        ok, _err = self.hub.set_mode(mode)
        if not ok:
            self.hub.set_mode(luowen_settings.DEFAULT_MODE)
        # plot_enabled=False：main.py 的 plotAll 会走 matplotlib 交互后端，
        # 服务进程里既慢又可能弹窗；出图统一由 luowen_plots(Agg) 负责。
        self.engine = luowen_measure.MeasureEngine(self._cfg(), logger=self.log,
                                                   plot_enabled=False)

        # ---------------------------------------------------- UDP 参数通道
        # 页面接管 main.py 的监听职责：同一套 luowen_param 解析，收到 PLC/上位机
        # 下发的参数帧后先更新快照（页面立刻能看到），再参与测量计算。
        self.param_hub = luowen_param.ParamHub(log=self.log)
        self.param_listener = None
        # 通讯调试：把真实收发的原始帧记下来给页面看。地址每次现取，
        # 改 IP 立即生效；监听器在下面构造时把 on_frame 接到 self.comm。
        self.comm = None
        if luowen_comm is not None:
            self.comm = luowen_comm.CommTester(
                endpoints_fn=self._param_endpoints_dict, logger=self.log)
            # 现场协议里对端把回帧打回本机监听端口（19967），那一帧被参数监听
            # 收走、只留在通讯日志里；把它接给 CommTester，手工发送才能等到它。
            self.comm.set_listener_probe(self._comm_listener_probe)
        else:
            self.log("通讯调试不可用（luowen_comm 导入失败），"
                     "参数监听与测量不受影响")
        # ---------------------------------------------------- 上位机 DZDC
        # 参数与结果的往来对象从「UDP 7125 的 K,1 / K,2」换成 DZDC 的
        # C10（取参数）/ C11（回结果）TCP 短连接。客户端惰性构造：地址没变就
        # 复用同一个实例（只为留住 last_error 与计数），改了地址再重建。
        self.dzdc = None
        self._dzdc_stat = {"last_query": None, "last_upload": None}
        # HTTP 取数连通性测试的上一次结果（只留内存，不落盘）
        self._http_csv_last = None
        if luowen_dzdc is None:
            self.log("上位机 DZDC 不可用（luowen_dzdc 导入失败），"
                     "本次只按页面/PLC 下发的参数测量，不回结果给上位机")
        else:
            self._ensure_dzdc()
        self._trigger_busy = False
        self._trigger_seq = 0
        self._trigger_last = None
        # 最近一次 PLC 触发帧带来的产品编号（内存，不落盘）。
        # {"no": 编号, "at": 收到时刻, "at_text": 同上可读串, "addr": 来源地址}
        # 空串 = 还没收到过带编号的触发帧，此时回退参数设置页的手动值。
        self._plc_prod = {"no": "", "at": 0.0, "at_text": "", "addr": ""}
        self._start_param_listener()

        self.log("设置文件：%s" % getattr(self.store, "path", "?"))
        self.log("审计文件：%s" % getattr(self.store, "history_path", "?"))
        if self.data_root:
            self.log("命令行覆盖数据根目录：%s" % self.data_root)

    # ------------------------------------------------------------ 配置同步
    def _cfg(self):
        return _apply_data_root(self.store.effective_config(), self.data_root)

    def refresh_runtime(self):
        """把界面刚保存的配置灌进取数层/测量层（改 IP 真正生效的唯一路径）。"""
        cfg = self._cfg()
        try:
            self.hub.refresh(cfg)
        except Exception as e:
            self.log("hub.refresh 失败：%s: %s" % (e.__class__.__name__, e))
        try:
            self.engine.cfg = cfg
            ds = getattr(self.engine, "datasource", None)
            if ds is not None:
                ds.cfg = cfg
        except Exception as e:
            self.log("engine 配置同步失败：%s: %s" % (e.__class__.__name__, e))
        # 监听地址改了要按新地址重开（旧 socket 仍绑在旧 IP 上，不重开就收不到）
        try:
            want = self._param_endpoints()
            cur = None
            if self.param_listener is not None:
                cur = (str(self.param_listener.bind_ip),
                       int(self.param_listener.bind_port))
            if cur != want:
                self.stop_param_listener()
                self._start_param_listener()
        except Exception as e:
            self.log("参数监听重开失败：%s: %s" % (e.__class__.__name__, e))
        # 上位机地址/超时改了要换客户端：短连接每次现连，但地址是构造时定的
        try:
            self._ensure_dzdc(cfg)
        except Exception as e:
            self.log("DZDC 客户端刷新失败：%s: %s" % (e.__class__.__name__, e))
        return cfg

    # ------------------------------------------------------ 上位机 DZDC（C10/C11）
    def _ensure_dzdc(self, cfg=None):
        """按当前配置拿到可用的 :class:`DzdcClient`（地址/超时没变就复用）。

        复用而不是每次新建，是为了留住 ``last_error`` 与收发计数——界面上
        「上次查询失败原因」要能一直显示，不能每点一次测量就清零。
        ``dzdc.enabled=0`` 时返回 None，调用方据此跳过整条上位机链路。
        """
        if luowen_dzdc is None:
            return None
        cfg = cfg if cfg is not None else self._cfg()
        enabled = True
        try:
            enabled = cfg.get_bool("dzdc.enabled", True)
        except Exception:
            enabled = True
        if not enabled:
            self.dzdc = None
            return None
        host = str(cfg.get("dzdc.host", "127.0.0.1") or "127.0.0.1").strip()
        port = cfg.get_int("dzdc.port", 7122)
        timeout = cfg.get_float("dzdc.timeout_s", 5.0)
        cur = self.dzdc
        if cur is not None and cur.same_as(host, port, timeout):
            return cur
        self.dzdc = luowen_dzdc.DzdcClient(host=host, port=port,
                                           timeout=timeout, logger=self.log)
        self.log("上位机 DZDC 客户端就绪：%s（C10 取参数 / C11 回结果）"
                 % self.dzdc.addr_text())
        return self.dzdc

    def comm_prod_no(self):
        """本次 C10/C11 用的产品编号（现场按工件/工位不同，可在设置里改）。"""
        try:
            return str(self._cfg().get("comm.prod_no", "1001") or "").strip()
        except Exception as e:
            self.log("读取 comm.prod_no 失败，用 1001：%s" % e)
            return "1001"

    def note_plc_prod_no(self, no, addr=""):
        """记下最近一次 PLC 触发帧带来的产品编号（F 帧第三段）。

        ``no`` 为空串表示这一帧没带编号：保留上一次的值不动（现场有的 PLC
        只在换工件那一帧带编号，后续触发帧是空段）。纯内存写，不抛异常。
        """
        no = str(no or "").strip()
        if not no:
            return
        try:
            self._plc_prod = {"no": no, "at": time.time(),
                              "at_text": _now_str(),
                              "addr": str(addr or "")}
        except Exception as e:
            self.log("记录 PLC 产品编号失败（不影响测量）：%s" % e)

    def effective_prod_no(self, plc_no=None):
        """本次 C10/C11 该用哪个产品编号 —— 返回 ``(no, source)``。

        优先级：本次触发帧自带的 ``plc_no`` → 最近一次 PLC 触发帧带来的编号
        → 参数设置页手动填写的 ``comm.prod_no``。``source`` 取 ``"plc"`` 或
        ``"manual"``。只读内存 + 读配置，永不抛异常（通讯链路不该因它断）。
        """
        try:
            no = str(plc_no or "").strip()
            if no:
                return no, "plc"
            last = str((self._plc_prod or {}).get("no") or "").strip()
            if last:
                return last, "plc"
        except Exception:
            pass
        try:
            return self.comm_prod_no(), "manual"
        except Exception:
            return "1001", "manual"

    def comm_prod_view(self):
        """界面/接口用：当前产品编号 + 它从哪来（PLC 触发帧 / 手动填写）。"""
        try:
            no, source = self.effective_prod_no()
        except Exception:
            no, source = "", "manual"
        plc = self._plc_prod or {}
        if source == "plc":
            text = "PLC 触发帧下发（编号 %s）" % (no or "")
        else:
            text = "参数设置页手动填写"
        return {"value": no,
                "source": source,
                "source_text": text,
                "plc_raw": str(plc.get("no") or ""),
                "at_text": str(plc.get("at_text") or "")}

    def _record_tx(self, direction, text, addr, note, ok=True):
        """把一帧原始报文记进通讯调试日志（界面「通讯调试」页看真实字节）。"""
        if self.comm is None:
            return
        try:
            self.comm.record(direction, str(text or "").encode("utf-8"), addr,
                             note=note, ok=ok)
        except Exception as e:
            self.log("记录通讯帧失败（不影响业务）：%s" % e)

    def _dzdc_addr(self, client):
        if client is None:
            return ("", 0)
        return (client.host, client.port)

    def dzdc_query(self, prod_no=None, client=None):
        """向上位机要参数（C10）。**失败只告警，绝不抛异常、绝不判 NG**。

        返回 ``{"enabled","ok","err","prod_no","raw","raw_request",
        "raw_response","parsed","addr"}``；``parsed`` 是
        ``luowen_param.ParamParse``（同一条解析口径），调用方直接喂给 ParamHub。
        ``raw`` 与 ``raw_response`` 同值：前者是 t4 就有的老字段（自检与触发链路
        在用），后者是给前端面板的契约名，两个都留，避免动老调用方。
        """
        out = {"enabled": True, "ok": False, "err": None,
               "prod_no": "", "raw": "", "raw_request": "", "raw_response": "",
               "parsed": None, "addr": ""}
        client = client if client is not None else self._ensure_dzdc()
        if client is None:
            out["enabled"] = False
            out["err"] = ("上位机 DZDC 已关闭（dzdc.enabled=0）或模块不可用，"
                          "本次按页面/PLC 参数测量")
            return out
        no = prod_no if prod_no is not None else self.comm_prod_no()
        out["prod_no"] = no
        out["addr"] = client.addr_text()
        ok, res, raw_req, raw_resp = client.query_params(no)
        self._record_tx("out", raw_req, self._dzdc_addr(client), "C10 取参数", ok)
        if raw_resp:
            self._record_tx("in", raw_resp, self._dzdc_addr(client), "C10 回帧", ok)
        # at_text / detail 是面板的契约名，at / err 保留给自检与内部使用；
        # raw_request / raw_response 让界面能原样显示「发了什么、回了什么」。
        record = {"at": _now_str(), "at_text": "", "ok": bool(ok),
                  "detail": "", "prod_no": no, "addr": out["addr"],
                  "err": None if ok else str(res),
                  "raw_request": raw_req, "raw_response": raw_resp,
                  "missing": [], "prod_no_mismatch": False}
        record["at_text"] = record["at"]
        record["detail"] = "上位机已按 C10 下发参数"
        out["raw_request"] = raw_req
        out["raw"] = raw_resp
        out["raw_response"] = raw_resp
        if not ok:
            out["err"] = "上位机取参数失败（%s）：%s" % (out["addr"], res)
            record["err"] = out["err"]
            record["detail"] = out["err"]
            self._dzdc_stat["last_query"] = record
            self.log(out["err"])
            return out
        # 回帧文本走与 K,1 完全相同的解析器，结果等价于「PLC 下发参数帧」
        try:
            parsed = luowen_param.parse_param_text(raw_resp)
        except Exception as e:
            out["err"] = "C10 回帧解析异常：%s: %s" % (e.__class__.__name__, e)
            record["err"] = out["err"]
            record["detail"] = out["err"]
            self._dzdc_stat["last_query"] = record
            self.log(out["err"])
            return out
        out["ok"] = bool(parsed.error is None and parsed.windows)
        out["parsed"] = parsed
        record["missing"] = list(parsed.missing)
        record["prod_no_mismatch"] = bool(res.get("prod_no_mismatch"))
        if parsed.prod_no and no and parsed.prod_no != no:
            record["prod_no_mismatch"] = True
        if not out["ok"]:
            out["err"] = "C10 回帧不可用：%s" % (parsed.error or "没有可用窗口")
            record["err"] = out["err"]
            record["detail"] = out["err"]
        else:
            record["detail"] = ("C10 参数已生效（编号 %s，窗口 %d 组）"
                                % (parsed.prod_no or no, len(parsed.windows)))
        self._dzdc_stat["last_query"] = record
        return out

    def dzdc_upload(self, values, image_path="", client=None, prod_no=None):
        """把本次测量结果传给上位机（C11）。**失败只告警，绝不判 NG**。

        ``client`` 只为自检留的口子（现场永远是 None，按配置现取），
        这样自检能打本机假上位机而不必去改配置文件。
        ``prod_no`` 同样是给 ``/api/dzdc/upload`` 调试用的：不传就按配置的
        ``comm.prod_no``，传了就以请求体为准。现场链路由调用方显式传
        ``effective_prod_no()`` 的结果，保证 C11 与同一件工件的 C10 同号。
        """
        out = {"enabled": True, "ok": False, "err": None, "code": None,
               "addr": "", "prod_no": "", "image": image_path or "",
               "raw_request": "", "raw_response": ""}
        client = client if client is not None else self._ensure_dzdc()
        if client is None:
            out["enabled"] = False
            out["err"] = "上位机 DZDC 已关闭（dzdc.enabled=0）或模块不可用，本次未回传结果"
            return out
        no = prod_no if prod_no is not None else self.comm_prod_no()
        out["prod_no"] = no
        out["addr"] = client.addr_text()
        ok, res, raw_req, raw_resp = client.upload_result(no, values, image_path)
        self._record_tx("out", raw_req, self._dzdc_addr(client), "C11 回结果", ok)
        if raw_resp:
            self._record_tx("in", raw_resp, self._dzdc_addr(client), "C11 回帧", ok)
        record = {"at": _now_str(), "at_text": "", "ok": bool(ok),
                  "detail": "", "prod_no": no, "addr": out["addr"],
                  "image": image_path or "",
                  "code": res.get("code") if ok else None,
                  "raw_request": raw_req, "raw_response": raw_resp,
                  "err": None if ok else str(res)}
        record["at_text"] = record["at"]
        out["raw_request"] = raw_req
        out["raw_response"] = raw_resp
        out["ok"] = bool(ok)
        if ok:
            out["code"] = res.get("code")
            record["detail"] = str(res.get("msg") or "上位机已接收测量结果")
        else:
            out["err"] = "上位机回结果失败（%s）：%s" % (out["addr"], res)
            record["detail"] = out["err"]
            self.log(out["err"])
        self._dzdc_stat["last_upload"] = record
        return out

    def dzdc_query_api(self, body):
        """``POST /api/dzdc/query``：手动要一次 C10 参数，并**立刻生效**。

        用户口径（m16297 第 4 项）：C10 查到的参数要更新到界面参与计算；
        查不到就退回界面上保存的参数。

        与自动链路（:meth:`_on_udp_trigger`）同一套语义：
          - 拿到可用回帧 -> ``accept_parse`` 落快照，界面「参数来源」变成
            「上位机 C10 下发的参数」，后续测量按这套参数算；
          - 没拿到 / 回帧不可用 -> 清掉**上一次的 C10 快照**（只清
            ``source=="dzdc"`` 那份，PLC 经 UDP 下发的 ``source=="udp"`` 不动），
            让界面保存值重新接管，避免「上位机断了却还按上一件的老参数算」。
        """
        body = body or {}
        prod_no = str(body.get("prod_no") or "").strip() or None
        res = self.dzdc_query(prod_no=prod_no)
        parsed = res.get("parsed")
        out = {"ok": bool(res.get("ok")),
               "err": res.get("err"),
               "prod_no": res.get("prod_no") or "",
               "raw_request": res.get("raw_request") or "",
               "raw_response": res.get("raw_response") or "",
               "parsed": parsed.as_dict() if parsed is not None else None,
               "enabled": bool(res.get("enabled")),
               "addr": res.get("addr") or "",
               "applied": False,
               "params_source": "page",
               "applied_warn": None}
        if not out["enabled"]:
            out["applied_warn"] = "上位机 DZDC 已关闭，本次未取参数"
            return out
        try:
            self._trigger_seq += 1
            seq = self._trigger_seq
        except Exception:
            seq = 0
        if out["ok"] and parsed is not None:
            try:
                okp, _snap, _miss = self.param_hub.accept_parse(
                    parsed, source="dzdc", seq=seq)
            except Exception as e:
                okp = False
                out["applied_warn"] = "参数入快照失败：%s" % e
                self.log("C10 参数入快照失败（手动查询）：%s" % e)
            if okp:
                out["applied"] = True
                out["params_source"] = "C10"
            elif not out["applied_warn"]:
                out["applied_warn"] = "C10 回帧没有可用窗口，已按界面保存值计算"
        else:
            out["applied_warn"] = ("C10 查询失败，已改用界面保存的算法参数：%s"
                                   % (out["err"] or "未知原因",))
        if not out["applied"]:
            # 与自动链路同口径：只在「失败」时清旧 C10 快照，让页面值接管。
            try:
                snap_now = self.param_hub.snapshot()
                if snap_now is not None and snap_now.source == "dzdc":
                    self.param_hub.clear()
                    self.log("C10 未取到可用参数，已清空上一次的 C10 快照，"
                             "改按界面保存值计算")
            except Exception as e:
                self.log("清空 C10 参数快照失败（手动查询）：%s" % e)
        eff = self.effective_params()
        out["effective"] = {
            "algo": dict(eff.get("algo") or {}),
            "source": eff.get("source"),
            "source_kind": eff.get("source_kind"),
            "source_text": eff.get("source_text"),
            "missing": len(eff.get("missing") or []),
        }
        return out

    def dzdc_upload_api(self, body):
        """``POST /api/dzdc/upload``：把某次测量的结果重发一次 C11（调试页用）。

        ``run_id`` 不传就取最近一次测量；取不到值就明确失败，不拿空值去糊
        上位机（空值会让上位机存一条全 0 的假记录，比不回更糟）。
        """
        body = body or {}
        prod_no = str(body.get("prod_no") or "").strip() or None
        run_id = str(body.get("run_id") or "").strip()
        if not run_id:
            run_id = str((self.last_run or {}).get("run_id") or "")
        entry = self.runs.get(run_id)
        if entry is None:
            return {"ok": False,
                    "err": "找不到测量记录 %r，先测一次再回传" % (run_id or ""),
                    "prod_no": prod_no or self.comm_prod_no(),
                    "raw_request": "", "raw_response": "", "parsed": None}
        values = entry.get("values") or {}
        if not values:
            return {"ok": False, "err": "该次测量没有可回传的数值",
                    "prod_no": prod_no or self.comm_prod_no(),
                    "raw_request": "", "raw_response": "", "parsed": None}
        res = self.dzdc_upload(values, self._pick_result_image(run_id),
                               prod_no=prod_no)
        parsed = None
        if res.get("ok"):
            parsed = {"code": res.get("code"), "run_id": run_id}
        return {"ok": bool(res.get("ok")),
                "err": res.get("err"),
                "prod_no": res.get("prod_no") or "",
                "raw_request": res.get("raw_request") or "",
                "raw_response": res.get("raw_response") or "",
                "parsed": parsed,
                "enabled": bool(res.get("enabled")),
                "addr": res.get("addr") or "",
                "image": res.get("image") or ""}

    # ------------------------------------------------------------ /api/http/csv-test
    def http_csv_test(self, body):
        """``POST /api/http/csv-test``：真发一次 HTTP 取数，验证「相机/服务器通不通」。

        与 ``/api/measure`` 的区别：这里**不测量、不写缓存、不降级本地 CSV**。
        现场最常见的误判是「测量失败，但本地旧 CSV 还能读，看着像取数正常」，
        所以这个入口只报这次 HTTP 的真实结果。

        body 可只带 ``url``，其余取设置里的值。密码在设置接口里只以「已设置/
        未设置」的掩码出现，所以前端把掩码回传时按「沿用已保存的密码」处理。
        """
        body = body or {}
        # 用 _cfg() 而不是 hub.cfg：后者可能是 None（配置加载失败时），
        # 而这里只是要读一个超时默认值，不该因此整条测试失败。
        try:
            cfg = self._cfg()
        except Exception as e:
            self.log("读取配置失败（HTTP 测试用默认超时）：%s: %s"
                     % (e.__class__.__name__, e))
            cfg = None
        try:
            saved = (self.store.load() or {}).get("network") or {}
        except Exception as e:
            self.log("读取设置失败（HTTP 测试用默认值）：%s: %s"
                     % (e.__class__.__name__, e))
            saved = {}

        url = str(body.get("url") or saved.get("http.url") or "").strip()
        user = str(body.get("user") or saved.get("http.user") or "").strip()
        pwd_note = None
        raw_pwd = body.get("password")
        if raw_pwd is None or str(raw_pwd) in (luowen_settings.SET,
                                               luowen_settings.UNSET):
            # 掩码/缺省 = 沿用已保存的密码（掩码拿去登录必然 401，不能直接用）
            pwd = saved.get("http.password") or ""
        else:
            pwd = str(raw_pwd)
        legacy_creds = False
        if not pwd:
            # 设置里没填密码时用旧程序那组硬编码口令试（main.py:231 一直是
            # admin/123456）。带空密码去请求只会拿到 200 + 登录页 HTML，
            # 现场看到的是「联网下载解析异常、本地能过」，根因就在这里。
            pwd = luowen_datasource.LEGACY_HTTP_PWD
            user = user or luowen_datasource.LEGACY_HTTP_USER
            legacy_creds = True
            pwd_note = ("未配置密码：本次按旧程序默认口令（%s）发送，"
                        "请到「参数设置 → 联网下载」填写正式口令" % user)

        raw_timeout = body.get("timeout_s")
        try:
            if raw_timeout is not None:
                timeout_s = float(raw_timeout)
            else:
                timeout_s = (cfg.get_float("http.timeout_s", 10.0)
                             if cfg is not None else 10.0)
        except (TypeError, ValueError):
            timeout_s = 10.0
        try:
            preview = int(body.get("preview")) if body.get("preview") is not None else 5
        except (TypeError, ValueError):
            preview = 5

        raw_conn = body.get("connect_timeout_s")
        try:
            if raw_conn is not None:
                connect_timeout_s = float(raw_conn)
            else:
                connect_timeout_s = (cfg.get_float("http.connect_timeout_s", 5.0)
                                     if cfg is not None else 5.0)
        except (TypeError, ValueError):
            connect_timeout_s = 5.0

        if luowen_datasource is None:
            res = {"ok": False,
                   "err": "luowen_datasource 导入失败，无法测试 HTTP 取数",
                   "url": url, "status": None, "bytes": 0, "ms": 0.0,
                   "rows": 0, "preview": [], "parsed_ok": False,
                   "first_line": ""}
        else:
            res = luowen_datasource.probe_http_csv(
                url, user=user, password=pwd, timeout_s=timeout_s,
                preview=preview, connect_timeout_s=connect_timeout_s,
                cfg=cfg)
        res["at"] = _now_str()
        res["at_ts"] = time.time()
        res["password_note"] = pwd_note
        res["timeout_s"] = timeout_s
        res["connect_timeout_s"] = connect_timeout_s
        res["password_source"] = ("旧程序默认口令（请改成正式口令）"
                                  if legacy_creds
                                  else ("已保存的密码" if pwd else "未配置"))
        res["has_password"] = bool(pwd) and not legacy_creds
        res["legacy_credentials"] = legacy_creds
        self._http_csv_last = res
        if res.get("ok"):
            self.log("HTTP 取数测试成功：%s（%d 点，%.0f ms）"
                     % (url, res.get("rows") or 0, res.get("ms") or 0.0))
        else:
            self.log("HTTP 取数测试失败：%s -> %s" % (url, res.get("err")))
        return res

    def _pick_result_image(self, run_id):
        """给 C11「检测图像地址」一个**绝对路径**。

        现场要的是「Original data」那张整图（带尺寸箭头、交点十字、螺距标注），
        也就是页面上「测量图像」里的第 5 张、归档写出的同一份字节。优先级：
          1. DZICS_PLOT 里每件一个名字的 PLOT_Data_*.jpg（连续测量不互相覆盖）；
          2. path.pic_dir 下原程序固定名的 DzicsPlot.jpg；
          3. 内存里那份归档字节另存一份，再往下兜底 PNG。
        """
        entry = self.runs.get(run_id) or {}
        # 归档那两张是同一份字节（PLOT_Data_*.jpg 每件一个名字、DzicsPlot.jpg 是
        # 原程序固定名）。优先给每件独立命名的 plot，多件连续测量时不会被覆盖。
        for key in ("archive_plot", "archive_pic"):
            path = entry.get(key) or ""
            if path and os.path.isfile(path):
                return path
        try:
            base = str(self._cfg().get("path.pic_dir", "") or "").strip()
        except Exception:
            base = ""
        # 磁盘上那两张都不在了（被清理/挪走），但本次测量的归档字节还在内存里：
        # 另存一份 .jpg 给上位机，仍是「Original data」整图，不是重画的 PNG。
        jpg = entry.get("archive_jpg")
        if isinstance(jpg, bytes) and jpg and base:
            path = os.path.join(base, "%s_%s.jpg" % (
                str(run_id or "run"), time.strftime("%Y%m%d%H%M%S")))
            try:
                if not os.path.isdir(base):
                    os.makedirs(base)
                with open(path, "wb") as f:
                    f.write(jpg)
                return path
            except Exception as e:
                self.log("整图另存失败，继续兜底 PNG：%s: %s"
                         % (e.__class__.__name__, e))
        mod = _plots()
        entry = self.runs.get(run_id)
        if entry is None or mod is None:
            return ""
        png = (entry.get("png") or {}).get("result")
        if not png:
            for key in ("result", "flank", "segment", "raw"):
                png = (entry.get("png") or {}).get(key)
                if png:
                    break
        if not png:
            return ""
        if not base:
            self.log("未配置 path.pic_dir，C11 回结果不带图片路径")
            return ""
        name = "%s_%s.png" % (str(run_id or "run"),
                              time.strftime("%Y%m%d%H%M%S"))
        path = os.path.join(base, name)
        try:
            if not os.path.isdir(base):
                os.makedirs(base)
            with open(path, "wb") as f:
                f.write(png)
            return path
        except Exception as e:
            self.log("结果图落盘失败（C11 照发，只是不带图）：%s: %s"
                     % (e.__class__.__name__, e))
            return ""

    def comm_protocol(self):
        """``/api/state`` 里的上位机链路摘要（协议、地址、编号、上次收发）。"""
        client = self._ensure_dzdc()
        prod_no, prod_src = self.effective_prod_no()
        out = {"enabled": client is not None,
               "protocol": "C10/C11 over TCP (DZDC)",
               "transport": "tcp",
               "prod_no": prod_no,
               "prod_no_source": prod_src,
               "prod_no_source_text": ("PLC 触发帧下发"
                                       if prod_src == "plc"
                                       else "参数设置页手动填写"),
               "host": "", "port": 0, "addr": "",
               "timeout_s": None,
               "last_query": self._dzdc_stat.get("last_query"),
               "last_upload": self._dzdc_stat.get("last_upload"),
               "last_error": None}
        if client is not None:
            out["host"] = client.host
            out["port"] = client.port
            out["addr"] = client.addr_text()
            out["timeout_s"] = client.timeout
            out["last_error"] = client.last_error
        elif luowen_dzdc is None:
            out["last_error"] = "luowen_dzdc 导入失败"
        else:
            out["last_error"] = "上位机链路已关闭（dzdc.enabled=0）"
        return out

    # ------------------------------------------------------ 原程序归档
    def archive_measure(self, lw, values=None, csv_path=None, prod_no="",
                        result=""):
        """按原 main.py 契约归档：CSV 副本 + JPG 结果图 + Excel 追加行。

        只在**测量成功产出 lw** 之后调用；任何失败只返回 errors 中文，不影响
        判定与 C11。返回值里的 ``pic`` 就是原程序那张
        ``D:\\lW_JianCe\\DzicsPic\\DzicsPlot.jpg``，C11 的「检测图像地址」用它。

        ``prod_no``/``result`` 只用于给 CSV 副本命名（产品编号 + 时间 + OK/NG），
        传空则文件名里用 ``NA``，判定由 ``lw.OKNG_All`` 现推。
        """
        if luowen_archive is None:
            return {"ok": False, "errors": ["luowen_archive 导入失败，跳过归档"],
                    "csv": "", "plot": "", "pic": "", "excel_row": 0}
        try:
            cfg = self._cfg()
        except Exception as e:
            self.log("归档跳过：读配置失败 %s: %s" % (e.__class__.__name__, e))
            return {"ok": False, "errors": ["读配置失败，跳过归档"],
                    "csv": "", "plot": "", "pic": "", "excel_row": 0}
        try:
            pic_dir = str(cfg.get("path.pic_dir", "") or "").strip()
        except Exception:
            pic_dir = ""
        out = luowen_archive.archive_run(
            cfg, lw, values=values, csv_path=csv_path, logger=self.log,
            pic_dir=pic_dir, prod_no=prod_no, result=result)
        for msg in (out.get("errors") or []):
            self.log("归档告警：" + msg)
        return out

    # ------------------------------------------------------ UDP 参数通道
    def _param_endpoints(self):
        """监听地址取配置里的 udp.bind_ip/bind_port（与 main.py 同一份口径）。"""
        try:
            ep = self._cfg().udp_endpoints()
            b = ep.get("bind") or ()
            if len(b) >= 2:
                return str(b[0]), int(b[1])
        except Exception as e:
            self.log("读取监听地址失败，退回 0.0.0.0:19967：%s" % e)
        return "0.0.0.0", 19967

    def _param_endpoints_dict(self):
        """UDP 端点表（bind/sensor/plc + dzdc），交给 CommTester 现取现用。

        与 ``_param_endpoints`` 的区别：那个只给监听用的 bind 一项，这里要
        **发送目标**（上位机=参数/点云，PLC=触发与结果），所以返回整张表，
        口径与 ``luowen_config.udp_endpoints()`` 完全一致，不另立一套。

        上位机已改走 DZDC 的 C10/C11 TCP（``dzdc.host/dzdc.port``），而
        ``udp_endpoints()`` 里只有老的 ``sensor``/``plc``。这里补一个 ``dzdc``
        键，让「通讯调试」选 sensor 时能打到真正的上位机地址；不改
        ``luowen_config``/``luowen_settings`` 的口径，避免和 C10/C11 的
        设置项（t4）抢同一处改动。
        """
        try:
            ep = self._cfg().udp_endpoints()
        except Exception as e:
            self.log("读取 UDP 端点表失败：%s: %s" % (e.__class__.__name__, e))
            return {}
        ep = dict(ep or {})
        # 实际绑定地址：配置的 bind_ip 不在本机网卡时监听会退回 0.0.0.0，
        # 提示语必须说「本机真实在哪个口收」，否则现场会照着一个不存在的
        # 地址去查，永远查不到。
        try:
            lst = self.param_listener
            if lst is not None:
                ep["bind_actual"] = (str(getattr(lst, "bind_actual", "") or
                                         lst.bind_ip), int(lst.bind_port))
        except Exception:
            pass
        try:
            cfg = self._cfg()
            ep["dzdc"] = (str(cfg.get("dzdc.host", "127.0.0.1")),
                          cfg.get_int("dzdc.port", 7122))
        except Exception as e:
            self.log("读取 DZDC 端点失败，退回默认 127.0.0.1:7122：%s" % e)
            ep["dzdc"] = ("127.0.0.1", 7122)
        return ep

    def _bind_status_for_probe(self):
        """给 ``InputHub`` 探活用的「本进程监听状态」（UDP 绑定那一项）。

        返回 ``(ok, detail, addr)``：

        * 监听器已启动且 ``bound=True`` → ok=True，报「已在监听 <addr>」；
        * 监听器启动失败（端口被 main.py 占着等）→ ok=False，带上 ``last_error``；
        * 从未建监听器（模块缺失/被禁用）→ ok=False，说清为什么不监听。

        判据是「本进程有没有真正绑上」，不是「这个端口此刻能不能被再绑一次」——
        后者在监听正常时必然失败，正是 t3 报的 F2 那条红绿颠倒。
        """
        ip, port = self._param_endpoints()
        want = "%s:%d" % (ip, port)
        lst = self.param_listener
        if lst is None:
            if luowen_param_udp is None:
                return (False, "未在监听：参数监听模块不可用（luowen_param_udp 导入失败）",
                        want)
            return (False, "未在监听：本进程没有启动参数监听（%s）" % want, want)
        try:
            st = lst.status() or {}
        except Exception as e:
            return (False, "读取监听状态失败：%s: %s" % (e.__class__.__name__, e), want)
        addr = str(st.get("bind") or want)
        if st.get("bound"):
            return (True, "本进程已在监听 %s（收发参数帧与 F 触发）" % addr, addr)
        err = str(st.get("last_error") or "").strip()
        return (False, "未在监听 %s：%s" % (addr, err or "监听线程未成功绑定"), addr)

    def _start_param_listener(self):
        # 探活要读「本进程监听是否真绑上」，这里把查询回调交给 InputHub；
        # 每次重开监听都重新注入（回调读 self.param_listener，永远是最新的）。
        try:
            self.hub.set_bind_check(self._bind_status_for_probe)
        except Exception as e:
            self.log("注入监听状态回调失败（探活会显示未知）：%s" % e)
        if luowen_param_udp is None:
            self.log("参数监听不可用（luowen_param_udp 导入失败），"
                     "本次只按页面保存的参数测量")
            return False
        bind_ip, bind_port = self._param_endpoints()
        listener = luowen_param_udp.ParamListener(
            self.param_hub, on_trigger=self._on_udp_trigger,
            bind_ip=bind_ip, bind_port=bind_port, logger=self.log,
            on_frame=self._on_udp_frame)
        ok = listener.start()
        self.param_listener = listener
        if ok:
            self.log("参数监听已启动：%s:%d（收发 PLC/上位机下发的参数帧）"
                     % (bind_ip, bind_port))
        else:
            self.log("参数监听绑定 %s:%d 失败（端口可能被 main.py 占用）：%s"
                     % (bind_ip, bind_port, listener.last_error or ""))
        return ok

    def stop_param_listener(self):
        if self.param_listener is not None:
            try:
                self.param_listener.stop()
            except Exception as e:
                self.log("参数监听停止失败：%s" % e)
            self.param_listener = None

    def param_status(self):
        """给界面显示：监听状态 + 最近一次参数快照。"""
        snap = None
        try:
            snap = self.param_hub.snapshot()
        except Exception as e:
            self.log("读取参数快照失败：%s" % e)
        st = {}
        if self.param_listener is not None:
            try:
                st = self.param_listener.status()
            except Exception:
                st = {}
        return {"listener": st,
                "snapshot": snap.as_dict() if snap is not None else None,
                "trigger": self._trigger_last}

    def _on_udp_frame(self, direction, data, addr, note=""):
        """参数监听器每收/发一帧的回调 → 记进通讯调试日志。

        ``self.comm`` 为 None（luowen_comm 缺模块）时直接返回；CommTester 内部
        已把异常吞掉，所以这里不用再包一层 try。
        """
        if self.comm is None:
            return
        self.comm.on_frame(direction, data, addr, note=note)

    def _on_udp_trigger(self, tan_zhen, req_id, addr):
        """UDP 收到触发帧（F,…）→ 要参数(C10) → 测量 → 回结果(C11)。

        与旧 main.py 的差别只在这一条链路上：原来先向上位机发 ``K,1;<id>``
        再 ``K,2;...`` 回点云，现在改成 C10 取参数、C11 回结果（上位机已改
        TCP）。PLC 那一侧不受影响：触发帧照收，测量结果照旧由返回值回给
        发送方（``F`` 帧的应答）。

        返回要回给发送方的报文文本（None 表示不回）。
        """
        self._trigger_seq += 1
        seq = self._trigger_seq
        body = {"tan_zhen": tan_zhen, "req_id": req_id,
                "addr": "%s:%s" % addr if addr else "", "seq": seq}
        # 触发现在由 ParamListener 的 lw-param-work 单线程串行调用（收包线程
        # 只投递，见 luowen_param_udp 模块头），所以这个标志正常情况下永远不会
        # 命中；留着是为了自检与将来若有人从别处直接调本方法时不会并发叠加。
        if self._trigger_busy:
            body.update({"ok": False, "skipped": True,
                         "reason": "上一次触发测量还没结束"})
            self._trigger_last = body
            self.log("触发被跳过（忙）：来自 %s" % body["addr"])
            return None
        self._trigger_busy = True
        try:
            # ① 先向上位机要参数。失败了不中断：继续用「页面保存值 ∪ 已有快照」
            #    测量，只在结果里带一条 warning（现场断网也得能测）。
            #    产品编号同源：这一帧带来的编号（F 帧第三段）优先，没有才回退
            #    手动值；C10 与下面的 C11 必须用同一个 no，否则上位机按编号
            #    配对时会认成两件不同的工件。
            plc_no = str(req_id or "").strip()
            if plc_no:
                self.note_plc_prod_no(plc_no, body["addr"])
            prod_no, prod_src = self.effective_prod_no(plc_no or None)
            body["prod_no"] = prod_no
            body["prod_no_source"] = prod_src
            q = self.dzdc_query(prod_no=prod_no)
            if q.get("enabled") and q.get("ok") and q.get("parsed") is not None:
                try:
                    self.param_hub.accept_parse(q["parsed"], source="dzdc",
                                                seq=seq)
                except Exception as e:
                    self.log("C10 参数入快照失败（继续测量）：%s" % e)
                body["params_source"] = "C10"
            else:
                body["params_source"] = "page"
                if q.get("enabled"):
                    body["param_warn"] = q.get("err")
                    # C10 取参数失败不是「没测成」：按现场口径继续算，结果照常
                    # 回 PLC/上位机。这里必须留一条日志，否则现场只看到「判定
                    # 突然变了」却查不到是因为参数换了一套。
                    self.log("C10 取参数失败，本次改用界面保存值：%s"
                             % (q.get("err") or "未知原因"))
                # 「查不到 C10 就用界面值」：必须把上一次的 C10 快照丢掉。否则
                # 上一件工件那套参数会一直压住页面——现场改完页面不生效、C10
                # 又连不上，看到的就是「怎么调都还是老参数」，而且界面显示与
                # 实际计算都停在旧值上，比判 NG 更难查。
                # 只清 source=="dzdc" 的那份：PLC 经 UDP 下发的参数帧（source
                # 为 "udp"）也存这里，清掉会让「C10 停用时走 PLC 参数」的现场
                # 突然退回页面值。
                try:
                    snap_now = self.param_hub.snapshot()
                    if snap_now is not None and snap_now.source == "dzdc":
                        self.param_hub.clear()
                        self.log("C10 没取到参数，已清空上一次的 C10 快照，"
                                 "本次按界面保存值测量")
                except Exception as e:
                    self.log("清空 C10 参数快照失败（继续测量）：%s" % e)
            # no_upload=True：回 C11 由本函数负责（要拿 run_id 之后才挑图），
            # 不能让 measure() 再回一遍——否则上位机每触发一次就收两帧 C11。
            res = self.measure({"payload": "", "trigger_tan_zhen": tan_zhen,
                                "trigger_id": req_id, "no_upload": True,
                                "params_prepared": True,
                                "params_source": body.get("params_source") or "page",
                                "prod_no": prod_no,
                                "prod_no_source": prod_src})
            # ② 回结果给上位机（C11）。失败只告警，不改判定。
            up = self.dzdc_upload(res.get("values") or {},
                                  self._pick_result_image(res.get("run_id")),
                                  prod_no=prod_no)
            body.update({"ok": bool(res.get("ok")),
                         "err": res.get("err"),
                         "run_id": res.get("run_id"),
                         "payload": res.get("payload") or "",
                         "elapsed_ms": res.get("elapsed_ms"),
                         "fetch_failed": bool(res.get("fetch_failed")),
                         "upload_prod_no": up.get("prod_no"),
                         "upload_ok": up.get("ok"),
                         "upload_err": up.get("err")})
            if up.get("enabled") and not up.get("ok"):
                try:
                    res.setdefault("warnings", []).append(up.get("err"))
                except Exception:
                    pass
            self._trigger_last = body
            # 取数失败时这里是「回了一条 NG 报文」而不是判出 NG，日志必须能
            # 看出区别，否则现场会把「文件没到」当成「工件不合格」去查。
            if body["fetch_failed"]:
                self.log("UDP 触发测量完成：seq=%d 来自 %s 取数失败，已回 NG 报文"
                         "（%s）上位机回传=%s"
                         % (seq, body["addr"], res.get("err") or "未知原因",
                            "OK" if up.get("ok") else "NG"))
            else:
                self.log("UDP 触发测量完成：seq=%d 来自 %s 结果=%s 上位机回传=%s"
                         % (seq, body["addr"], "OK" if body["ok"] else "NG",
                            "OK" if up.get("ok") else "NG"))
            return res.get("payload") or None
        except Exception as e:
            body.update({"ok": False, "err": "%s: %s" % (e.__class__.__name__, e)})
            self._trigger_last = body
            self.log("UDP 触发测量异常：%s" % e)
            return None
        finally:
            self._trigger_busy = False

    def probe_targets_hint(self):
        """给界面显示「当前生效的对端」（用 cfg 而不是设置表单，避免错觉）。

        上位机现在走 DZDC 的 C10/C11 TCP，所以额外带一个 ``dzdc`` 项；
        ``sensor``/``plc`` 保留原样（PLC 的 UDP 端点仍由它们表达）。
        """
        try:
            cfg = self.engine.cfg
            ep = cfg.udp_endpoints()
            return {"bind": list(ep.get("bind") or ()),
                    "sensor": list(ep.get("sensor") or ()),
                    "plc": list(ep.get("plc") or ()),
                    "dzdc": [str(cfg.get("dzdc.host", "127.0.0.1")),
                             cfg.get_int("dzdc.port", 7122)],
                    "http_url": cfg.get("http.url", "")}
        except Exception:
            return {}

    # ------------------------------------------------------------ 测量历史库
    def _history_candidates(self):
        """候选历史库路径，按优先级排列（去重、保留顺序）。

        1. 命令行 ``--history-db``（验收/演示用，指到指定库）；
        2. 配置里的 ``path.db``（现场真库，与 main_v2 共用同一张表）；
        3. 设置文件同目录的 ``ui_measurement.db``（前两者不可用时的兜底，
           例如开发机上没有 D:\\lW_JianCe）。

        **显式给了 --history-db 就只认它**，不再往下回退：否则操作者以为
        数据进了 A 库、实际写进了 B 库（甚至写进现场 measurement.db），
        这种「静默换库」比直接报「历史库不可用」危险得多。
        """
        if self.history_db:
            return [str(self.history_db)]
        cands = []
        try:
            cands.append(str(self._cfg().get("path.db") or ""))
        except Exception:
            pass
        try:
            base = os.path.dirname(os.path.abspath(
                getattr(self.store, "path", "") or _HERE))
        except Exception:
            base = _HERE
        cands.append(os.path.join(base, "ui_measurement.db"))
        out = []
        for c in cands:
            c = (c or "").strip()
            if c and c not in out:
                out.append(c)
        return out

    def history_store(self):
        """惰性构造可用历史库；全部不可用时返回 None（**绝不抛异常**）。

        逐个候选 ``init()``，第一个成功的就是本次进程的库。失败原因记在
        ``self._hist_err``，由 ``/api/runs`` 的 ``db.err`` 带回界面显示。
        """
        if self._hist is not None:
            return self._hist
        if luowen_store is None:
            self._hist_err = "缺少 luowen_store 模块，历史功能不可用"
            return None
        with self._hist_lock:
            if self._hist is not None:
                return self._hist
            errors = []
            for path in self._history_candidates():
                try:
                    st = luowen_store.MeasurementStore(path)
                    if st.init():
                        self._hist = st
                        self._hist_path = path
                        self._hist_err = None
                        self.log("测量历史库：%s" % path)
                        return st
                    errors.append("%s（%s）" % (path, st.last_error or "不可用"))
                except Exception as e:
                    errors.append("%s（%s: %s）" % (path, e.__class__.__name__, e))
            self._hist_err = "历史库不可用：" + "；".join(errors)
            self.log(self._hist_err)
            return None

    def history_db_info(self):
        st = self.history_store()
        if st is None:
            return {"usable": False, "path": self._hist_path or "",
                    "err": self._hist_err or "历史库不可用"}
        info = st.db_info()
        info["usable"] = bool(info.get("usable"))
        return info

    @staticmethod
    def _ts_local(ts_utc):
        """UTC ISO8601 -> 本机时区 'YYYY-MM-DD HH:MM:SS'；解析不了原样返回。"""
        try:
            s = str(ts_utc or "").strip()
            if not s:
                return ""
            core = s[:-1] if s.endswith("Z") else s
            if "." in core:
                core = core.split(".", 1)[0]
            t = time.strptime(core, "%Y-%m-%dT%H:%M:%S")
            return time.strftime("%Y-%m-%d %H:%M:%S",
                                 time.localtime(calendar.timegm(t)))
        except Exception:
            return str(ts_utc or "")

    def _hist_item(self, row):
        """库行 -> 界面契约里的单条结构（顶层摊平 source/path/elapsed_ms）。"""
        values = row.get("values") if isinstance(row.get("values"), dict) else {}
        if not isinstance(values, dict):
            values = {}
        result = str(row.get("result") or "")
        elapsed = values.get("elapsed_ms")
        if elapsed is None:
            elapsed = row.get("elapsed_ms")
        return {
            "id": row.get("id"),
            "ts_utc": row.get("ts_utc"),
            "ts_local": self._ts_local(row.get("ts_utc")),
            "result": result,
            "ok": result.upper() == "OK",
            "seq": row.get("seq"),
            "station": row.get("station") or "",
            "part_no": row.get("part_no"),
            "elapsed_ms": elapsed,
            "source": values.get("source"),
            "path": values.get("path"),
            "run_id": row.get("run_id") or values.get("run_id") or None,
            "payload": values.get("payload") or "",
            "params": values.get("params"),
            "values": values,
        }

    def _maybe_purge(self, st):
        """每天最多清一次超期记录（保留最近 HISTORY_RETENTION_DAYS 天）。"""
        try:
            today = time.strftime("%Y-%m-%d")
            if self._last_purge_day == today:
                return
            self._last_purge_day = today
            cutoff = time.strftime("%Y-%m-%dT%H:%M:%S.000Z",
                                   time.gmtime(time.time()
                                               - HISTORY_RETENTION_DAYS * 86400))
            n = st.purge_before(cutoff)
            if n:
                self.log("测量历史清理：删除 %d 条早于 %s 的记录（保留 %d 天）"
                         % (n, cutoff, HISTORY_RETENTION_DAYS))
        except Exception as e:
            self.log("历史清理失败（不影响测量）：%s: %s"
                     % (e.__class__.__name__, e))

    def _save_history(self, run_id, result, mode, info, elapsed_ms, payload, product_model=None):
        """把一次测算写进历史库。**失败只记日志，绝不影响测量结果**。"""
        try:
            st = self.history_store()
            if st is None:
                return None
            self._maybe_purge(st)
            values = dict(getattr(result, "values", None) or {})
            values["product_model"] = str(
                product_model if product_model is not None else "").strip()
            values["elapsed_ms"] = elapsed_ms
            values["run_id"] = run_id
            values["mode"] = mode
            values["source"] = info.get("source")
            values["path"] = info.get("path")
            values["payload"] = payload or ""
            try:
                values["params"] = self.store.algo_para()
            except Exception:
                values["params"] = None
            ok = bool(getattr(result, "ok", False))
            return st.record("OK" if ok else "NG", values, station="ui",
                             run_id=run_id)
        except Exception as e:
            self.log("写测量历史失败（不影响本次测量）：%s: %s"
                     % (e.__class__.__name__, e))
            return None

    def runs_query(self, query=None):
        """GET /api/runs：筛选 + 分页。**任何输入都不返回 500**。

        方法名不能叫 ``runs``：``self.runs`` 是内存里最近 8 次测算的
        OrderedDict，同名方法会被实例属性遮蔽。
        """
        q = query or {}

        def _pick(name):
            v = (q.get(name) or [""])[0]
            return str(v or "").strip()

        raw_page = _pick("page")
        raw_limit = _pick("limit")
        try:
            page = max(1, int(raw_page)) if raw_page else 1
        except (TypeError, ValueError):
            page = 1
        try:
            limit = max(1, min(500, int(raw_limit))) if raw_limit else 50
        except (TypeError, ValueError):
            limit = 50
        result = _pick("result").lower()
        if result not in ("ok", "ng"):
            result = None
        since = _date_bound(_pick("since"), False)
        until = _date_bound(_pick("until"), True)
        kw = _pick("q") or None

        st = self.history_store()
        out = {"ok": False, "err": self._hist_err, "items": [], "total": 0,
               "page": page, "limit": limit, "pages": 1,
               "stats": {"ok": 0, "ng": 0},
               "retention_days": HISTORY_RETENTION_DAYS,
               "db": self.history_db_info()}
        if st is None:
            return out
        res = st.history(page=page, limit=limit, result=result,
                         since=since, until=until, q=kw)
        out["items"] = [self._hist_item(r) for r in (res.get("items") or [])]
        out["total"] = int(res.get("total") or 0)
        out["pages"] = int(res.get("pages") or 1)
        out["stats"] = res.get("stats") or {"ok": 0, "ng": 0}
        out["ok"] = bool(res.get("ok"))
        out["err"] = res.get("err")
        return out

    def run_detail(self, row_id):
        """GET /api/runs/<id>：不存在时抛 404（handler 统一转 JSON）。"""
        st = self.history_store()
        if st is None:
            raise HttpError(503, self._hist_err or "历史库不可用")
        row = st.get(row_id)
        if not row:
            raise HttpError(404, "历史记录 %r 不存在" % (row_id,))
        return {"ok": True, "item": self._hist_item(row)}

    # ------------------------------------------------------------ /api/state
    def state(self):
        try:
            settings = self.store.load()
        except Exception as e:
            self.log("load() 失败：%s: %s" % (e.__class__.__name__, e))
            settings = {}
        try:
            history = self.store.history(20)
        except Exception:
            history = []
        try:
            files = self.hub.list_local_files(50)
        except Exception as e:
            self.log("list_local_files 失败：%s: %s" % (e.__class__.__name__, e))
            files = []
        plots = _plots()
        return {
            "ok": True,
            "mode": self.hub.get_mode(),
            "mode_label": self.hub.mode_label(),
            "settings": settings,
            "schema": self.store.schema(),
            "history": history,
            "files": files,
            "files_total": len(files),
            "engine_stats": dict(getattr(self.engine, "stats", {}) or {}),
            "last_run_summary": self.last_run,
            "describe": self.hub.describe(),
            "targets": self.probe_targets_hint(),
            "plots_available": bool(plots is not None and plots.available()),
            "settings_path": getattr(self.store, "path", ""),
            "history_path": getattr(self.store, "history_path", ""),
            "python": sys.version.split()[0],
            "started_at": _now_str(),
            "uptime_s": round(time.time() - self.started_at, 1),
            # 参数同源：页面显示的就是本次计算会用的那一份（m00248 第四条）
            "effective_params": self.effective_params_view(),
            "param_channel": self.param_status(),
            "comm": self.comm_summary(),
            # 上位机链路（C10/C11 over TCP）：地址、产品编号、上一次收发成败
            "comm_protocol": self.comm_protocol(),
            # 产品编号同源视图：当前用的是 PLC 触发帧带来的编号还是手动值
            "comm_prod": self.comm_prod_view(),
            # HTTP 取数连通性测试的上一次结果（页面刷新后仍能看到）
            "http_csv_last": self._http_csv_last,
        }

    # ------------------------------------------------------ /api/status（轻量）
    # 为什么另开 /api/status 而不是给 /api/state 加 lite=1：
    #   1) 首页 10 秒轮询要的是「稳定不变的小契约」，state() 是长契约（files/
    #      history/schema 都在里面）。同一个 URL 靠参数分叉，日后谁往 state()
    #      里再塞一个字段，轮询体就会跟着涨，2KB 预算没有守门人；
    #   2) 两个调用方的成本完全不同：state() 每次重建目录列表、读历史、算
    #      describe()，而轮询只需要几个内存里的标量。路由分开，读代码的人一眼
    #      看得出「哪个接口是给轮询用的」，不会顺手在 state() 里加东西。
    # 本方法只取内存/已缓存的值，不 list 目录、不查历史库、不碰 matplotlib。
    def status_lite(self):
        """GET /api/status：首页轮询用的小快照（<2KB，见 --selftest 的断言）。"""
        out = {"ok": True,
               "mode": "",
               "mode_label": "",
               "uptime_s": 0.0,
               "started_at": "",
               "python": sys.version.split()[0],
               "plots_available": False,
               "engine_stats": {"calls": 0, "ok": 0, "fail": 0},
               "effective_params": {"algo": {}, "tanZhen": None,
                                    "source": "page", "source_text": "",
                                    "missing": 0},
               # 监听未绑定（模块缺失/端口被占/没开）时也要有完整结构，
               # 前端不必为 None 写一套分支。
               "param_channel": {"bound": False, "bind": "",
                                 "trigger_count": 0, "param_count": 0,
                                 "reject_count": 0, "last_frame_at": 0.0},
               "last_run_summary": None,
               "dzdc": {"enabled": False, "host": "", "port": 0,
                        "prod_no": ""},
               "comm_prod": {"value": "", "source": "manual",
                             "source_text": "参数设置页手动填写",
                             "plc_raw": "", "at_text": ""}}
        try:
            out["mode"] = self.hub.get_mode()
            out["mode_label"] = self.hub.mode_label()
        except Exception as e:
            self.log("status 取模式失败：%s" % e)
        out["uptime_s"] = round(time.time() - self.started_at, 1)
        # 进程真实启动时刻（state 里的 started_at 是「当前时刻」，这里是
        # 「服务起来的那一刻」，首页要显示的就是后者）。
        out["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S",
                                          time.localtime(self.started_at))
        # 沿用 state() 的口径：_plots() 内部有 _PLOTS_TRIED 快路径，只有本进程
        # 第一次调用才付 matplotlib 的导入成本，之后是纯读标志位。
        try:
            mod = _plots()
            out["plots_available"] = bool(mod is not None and mod.available())
        except Exception as e:
            self.log("status 取图像可用状态失败：%s" % e)
        try:
            st = dict(getattr(self.engine, "stats", {}) or {})
            out["engine_stats"] = {k: st.get(k, 0)
                                   for k in ("calls", "ok", "fail")}
        except Exception as e:
            self.log("status 取引擎统计失败：%s" % e)
        # 参数摘要：复用 effective_params_view()，只抽首页要显示的那几项，
        # 窗口表（24 个键）与 snapshot 明细都不进轮询体。
        try:
            view = self.effective_params_view() or {}
            algo = dict(view.get("algo") or {})
            summary = {}
            for key in ("jianju", "cutD", "numL", "ratio", "LeiXin", "tanZhen"):
                if key in algo:
                    summary[key] = algo[key]
            out["effective_params"] = {
                "algo": summary,
                "tanZhen": summary.get("tanZhen"),
                "source": view.get("source"),
                "source_text": view.get("source_text"),
                "missing": len(view.get("missing") or []),
            }
        except Exception as e:
            self.log("status 取有效参数摘要失败：%s" % e)
        try:
            # param_status() 的 listener 段就是监听器 status()，字段名一致；
            # listener 为 None（未绑定）时该段为空 dict，保留上面的默认值。
            lst = (self.param_status() or {}).get("listener") or {}
            for key in ("bound", "bind", "trigger_count", "param_count",
                        "reject_count", "last_frame_at"):
                if key in lst:
                    out["param_channel"][key] = lst[key]
        except Exception as e:
            self.log("status 取参数通道摘要失败：%s" % e)
        # 上一次测量的摘要：last_run 里的 payload 是整帧原文（可能几百字节），
        # 首页不用它，剔掉以守住 2KB。
        try:
            lr = self.last_run
            if isinstance(lr, dict):
                out["last_run_summary"] = {
                    k: lr.get(k) for k in (
                        "run_id", "at", "mode", "ok", "elapsed_ms",
                        "images_ok", "images_total", "source", "path")
                    if k in lr}
        except Exception as e:
            self.log("status 取上次测量摘要失败：%s" % e)
        # 上位机链路：comm_protocol() 已含 host/port/prod_no/enabled 与失败原因，
        # 只挑四项；last_query/last_upload 的原始帧不进轮询体。
        try:
            cp = self.comm_protocol() or {}
            view = self.comm_prod_view() or {}
            out["dzdc"] = {"enabled": bool(cp.get("enabled")),
                           "host": cp.get("host") or "",
                           "port": cp.get("port") or 0,
                           # 首页显示当前产品编号：与 C10/C11 实际用的是同一个值
                           # （PLC 触发帧带来的编号优先，否则手动值）。
                           "prod_no": view.get("value") or ""}
            out["comm_prod"] = view
        except Exception as e:
            self.log("status 取上位机摘要失败：%s" % e)
        return out

    # ------------------------------------------------------------ /api/mode
    def set_mode(self, body):
        mode = body.get("mode")
        reason = body.get("reason") or "界面切换取数模式"
        operator = body.get("operator") or ""
        with self.lock:
            ok, err = self.store.set_mode(mode, reason, operator)
            hok, herr = self.hub.set_mode(mode)
            if not (ok and hok):
                cur = luowen_settings.DEFAULT_MODE
                try:
                    cur = str(self.store.load().get("mode")
                              or luowen_settings.DEFAULT_MODE)
                except Exception:
                    pass
                self.hub.set_mode(cur)
                return {"ok": False,
                        "err": err or herr or "切换取数模式失败",
                        "mode": self.hub.get_mode(),
                        "detail": self.hub.describe()}
        return {"ok": True,
                "mode": self.hub.get_mode(),
                "mode_label": self.hub.mode_label(),
                "err": err or None,
                "detail": self.hub.describe()}

    # ------------------------------------------------------------ /api/settings
    def save_settings(self, body):
        section = body.get("section")
        values = body.get("values")
        reason = body.get("reason") or ""
        operator = body.get("operator") or ""
        with self.lock:
            ok, err, changed = self.store.save(section, values, reason, operator)
            if not ok:
                return {"ok": False, "err": err, "changed": [],
                        "history_head": self._history_head()}
            # ★ 关键：effective_config() 每次是新对象，必须推给取数层
            self.refresh_runtime()
            # 页面手工下发过参数帧（source="page"）时，那份快照会一直压住
            # 设置页新保存的值——现场表现就是「改了参数、保存成功，测算还在用旧值」。
            # 既然用户此刻就是在设置页里改，页面来源的快照已经过期，清掉它。
            # 只清 page：C10（dzdc）与 PLC（udp）的快照是外部下发的，不能因为
            # 有人在页面上点了保存就作废。
            dropped = 0.0
            try:
                snap = self.param_hub.snapshot()
                if snap is not None and snap.source == "page":
                    self.param_hub.clear()
                    dropped = round(snap.age_s(), 1)
            except Exception as e:
                self.log("清空页面参数快照失败（保存照常生效）：%s: %s"
                         % (e.__class__.__name__, e))
            return {"ok": True, "err": err, "changed": changed,
                    "history_head": self._history_head(),
                    "settings": self.store.load(),
                    "targets": self.probe_targets_hint(),
                    "detail": self.hub.describe(),
                    "dropped_page_snapshot_s": dropped}

    def _history_head(self):
        try:
            items = self.store.history(1)
            return items[0] if items else None
        except Exception:
            return None

    # ------------------------------------------------------------ /api/probe
    def probe(self, body):
        timeout = body.get("timeout")
        try:
            timeout = float(timeout) if timeout is not None else 3.0
        except (TypeError, ValueError):
            timeout = 3.0
        res = self.hub.probe(timeout)
        out = dict(res or {})
        out["ok"] = bool(res.get("ok")) if isinstance(res, dict) else False
        out["requested_timeout_s"] = timeout
        out["targets_hint"] = self.probe_targets_hint()
        return out

    # ------------------------------------------------------------ 通讯调试
    def _comm_listener_probe(self, limit=50):
        """给 CommTester 的回帧探针：当前日志里的 in 方向条目（最新在前）。

        ``self.comm`` 为 None（缺模块）时返回 []，让发送逻辑照常走临时端口；
        探针只在内存里读，绝不会发帧，也不会影响收帧线程。
        """
        if self.comm is None:
            return []
        try:
            rows = self.comm.recent(limit)
        except Exception as e:
            self.log("读取通讯日志失败：%s: %s" % (e.__class__.__name__, e))
            return []
        return [r for r in rows if r.get("direction") == "in"]

    def comm_summary(self):
        """``/api/state`` 里的通讯摘要。缺模块时给 enabled=False 而不是报错。"""
        if self.comm is None:
            return {"enabled": False,
                    "reason": "luowen_comm 导入失败，通讯调试不可用",
                    "entries": 0, "sent": 0, "recv": 0, "replies": 0,
                    "last_error": None, "last": None}
        out = {"enabled": True}
        try:
            out.update(self.comm.summary())
        except Exception as e:
            out["last_error"] = "%s: %s" % (e.__class__.__name__, e)
        return out

    def comm_log(self, limit=50):
        """最近的收发原始帧（最新在前）。"""
        if self.comm is None:
            return {"ok": False, "rows": [], "summary": self.comm_summary(),
                    "err": "luowen_comm 导入失败，通讯调试不可用"}
        try:
            rows = self.comm.recent(limit)
        except Exception as e:
            return {"ok": False, "rows": [], "summary": self.comm_summary(),
                    "err": "%s: %s" % (e.__class__.__name__, e)}
        return {"ok": True, "rows": rows, "summary": self.comm_summary()}

    def comm_clear(self):
        if self.comm is None:
            return {"ok": False, "cleared": False,
                    "err": "luowen_comm 导入失败，通讯调试不可用"}
        return self.comm.clear()

    def comm_send(self, body):
        """手工发一帧并可选等回帧（``/api/comm/send``）。

        默认 target=plc、transport 随目标走（plc→udp，sensor/dzdc→tcp）、wrap=True：
        选 plc 时与 ``main.py`` 发给 PLC 的结果帧完全同一条路径（v1 帧封装 +
        UDP 19966），所以在页面上按一次就等于现场发了一次，看到的就是真实收发字节；
        选 sensor 时走上位机的 DZDC C10/C11 TCP 链路（t4 会替换成真正的
        DzdcClient，此处先保证「同一地址、同一传输方式」）。
        """
        if self.comm is None:
            return {"ok": False, "err": "luowen_comm 导入失败，通讯调试不可用",
                    "target": None, "addr": "", "transport": None,
                    "wrap": None, "bytes": 0, "hex": "", "text": "",
                    "sent": None, "reply": None,
                    "waited_ms": 0, "elapsed_ms": 0.0}
        payload = body.get("payload")
        if payload is None:
            payload = body.get("text")
        if payload is None:
            payload = ""
        target = str(body.get("target") or "plc").strip().lower()
        # 传输方式默认跟着目标走：PLC 是 UDP（现场 19966），上位机是 DZDC 的
        # C10/C11 TCP。前端不传 transport 时也必须是各自正确的协议，
        # 否则「选上位机、默认 UDP」发出去必然是空等，等于又造一次误报。
        default_transport = "tcp" if target in ("sensor", "dzdc") else "udp"
        transport = str(body.get("transport") or default_transport).strip().lower()
        wrap = body.get("wrap")
        wrap = True if wrap is None else bool(wrap)
        receive = body.get("receive")
        receive = True if receive is None else bool(receive)
        raw_wait = body.get("wait_ms")
        try:
            wait_ms = int(raw_wait) if raw_wait is not None else 800
        except (TypeError, ValueError):
            wait_ms = 800
        # 回帧从哪儿等：socket（临时端口）/ listener（本机监听端口）/ auto。
        # 非法值按 auto——宁可两种都等，也别让人得出「发了但没回帧」的假结论。
        reply_via = str(body.get("reply_via") or "auto").strip().lower()
        if reply_via not in ("socket", "listener", "auto"):
            reply_via = "auto"
        host = body.get("host")
        port = body.get("port")
        try:
            return self.comm.send(payload, target=target, transport=transport,
                                  wrap=wrap, wait_ms=wait_ms,
                                  host=(str(host) if host else None),
                                  port=port, receive=receive,
                                  reply_via=reply_via)
        except Exception as e:
            return {"ok": False, "err": "%s: %s" % (e.__class__.__name__, e),
                    "target": target, "addr": "", "transport": transport,
                    "wrap": wrap, "bytes": 0, "hex": "", "text": str(payload),
                    "sent": None, "reply": None,
                    "waited_ms": 0, "elapsed_ms": 0.0,
                    "reply_via": reply_via, "reply_hint": None}

    # ------------------------------------------------------------ /api/measure
    def _next_run_id(self):
        self._run_seq += 1
        return "%s-%04d" % (time.strftime("%Y%m%d%H%M%S"), self._run_seq)

    # ------------------------------------------------------------ 参数同源
    def effective_params(self):
        """本次测量真正会用到的参数（页面保存值 ∪ UDP 快照，UDP 优先）。

        页面显示、测量计算、历史留档**都读这一份**，避免「页面显示 A、
        计算用 B」的错位（m00248 第四条）。
        """
        try:
            page = self.store.algo_para() or {}
        except Exception as e:
            self.log("读取页面参数失败：%s" % e)
            page = {}
        snap = None
        try:
            snap = self.param_hub.snapshot()
        except Exception as e:
            self.log("读取 UDP 参数快照失败：%s" % e)

        merged = luowen_param.merge_algo(page, snap.algo if snap is not None else None)
        # 窗口：UDP 快照里解出来的整组窗口优先，缺的用页面保存值
        wins = {}
        page_wins = luowen_param.windows_from_settings(page)
        wins.update(page_wins)
        if snap is not None and snap.windows:
            wins.update(snap.windows)
        missing = [f for f in luowen_param.WINDOW_FIELDS if f not in wins]
        # source 保持老口径（"udp"/"page"），前端已有文案按它判断；
        # 具体是 UDP 帧还是 DZDC 的 C10 回帧另给 source_kind，别破坏老契约。
        eff = {"algo": merged, "windows": wins, "missing": missing,
               "snapshot": snap,
               "source": "udp" if (snap is not None and snap.ok) else "page",
               "source_kind": (snap.source if (snap is not None and snap.ok)
                               else "page")}
        # 中文文案在这里一次算好（_src_text 依赖上面两个字段），
        # 页面/state 直接显示，避免各处各拼一套导致口径漂移。
        eff["source_text"] = self._src_text(eff)
        return eff

    def effective_params_view(self):
        """``effective_params()`` 的 JSON 友好视图（供 /api/state 与前端渲染）。"""
        try:
            eff = self.effective_params()
        except Exception as e:
            self.log("effective_params 失败：%s" % e)
            return {"algo": {}, "windows": {}, "missing": [],
                    "source": "error", "source_text": "参数来源未知（读取失败）",
                    "error": str(e)}
        algo = dict(eff.get("algo") or {})
        flat_windows = {}
        for field, win in (eff.get("windows") or {}).items():
            up, lo, cp = luowen_param.window_keys_of(field)
            flat_windows[up] = win[0]
            flat_windows[lo] = win[1]
            flat_windows[cp] = win[2] if len(win) > 2 else 0.0
        snap = eff.get("snapshot")
        return {"algo": algo,
                "windows": flat_windows,
                "missing": list(eff.get("missing") or []),
                "missing_text": luowen_param.missing_windows_text(eff.get("missing")),
                "source": eff.get("source"),
                "source_kind": eff.get("source_kind"),
                # 中文文案也算好放进来：前端不该自己再拼一套三目（拼错就出现
                # 「页面下发」显示成「UDP 最近下发」这种）。source/source_kind 保留。
                "source_text": self._src_text(eff),
                "snapshot": snap.as_dict() if snap is not None else None}

    def _src_text(self, eff):
        """参数来源的中文说明。C10（上位机）与 UDP（PLC）要能一眼分清。"""
        if (eff or {}).get("source") != "udp":
            return "界面保存的算法参数"
        kind = (eff or {}).get("source_kind")
        if kind == "dzdc":
            return "上位机 C10 下发的参数"
        if kind == "page":
            return "页面手动下发的参数"
        return "PLC 经 UDP 下发的参数"

    def _auto_payload(self, warnings, eff=None, tan_zhen=None):
        """没给「参数帧」时，用「页面保存参数 ∪ UDP 快照」拼一份 JSON 参数帧。

        与旧实现不同：这里把 8 组公差窗口一起拼进去（原来只拼 5 个算法参数，
        窗口永远缺失，导致任何工件都判 OK）。返回 (payload, para, need_tanzhen)。
        """
        eff = eff or self.effective_params()
        para = dict(eff.get("algo") or {})
        obj = {}
        for key in ("jianju", "cutD", "numL", "ratio", "LeiXin"):
            if key in para:
                obj[key] = para[key]
        # 窗口按 win_<field>_upper/lower/comp 写进帧，parse_payload 原样认回
        for field, win in (eff.get("windows") or {}).items():
            up, lo, cp = luowen_param.window_keys_of(field)
            obj[up] = win[0]
            obj[lo] = win[1]
            obj[cp] = win[2] if len(win) > 2 else 0.0
        obj["id"] = "ui"

        try:
            tz = float(tan_zhen if tan_zhen is not None else (para.get("tanZhen") or 0.0))
        except (TypeError, ValueError):
            tz = 0.0

        src = self._src_text(eff)
        if eff.get("missing"):
            warnings.append("%s + %s（缺少 %d 组公差窗口，对应项将判 NG）"
                            % (src, "界面保存值", len(eff["missing"]))
                            if eff.get("source") == "udp" else
                            "%s（缺少 %d 组公差窗口，对应项将判 NG）"
                            % (src, len(eff["missing"])))
        if abs(tz) > 1e-9:
            warnings.append(
                "本次未填参数帧：按%s测量，tanZhen=%g；若要复核 PLC 实发帧，"
                "请把「参数帧」填成 F,%d,id"
                % (src, tz, int(round(tz * 1000))))
        else:
            warnings.append("本次未填参数帧：按%s测量（tanZhen=0）" % src)
        return json.dumps(obj, ensure_ascii=False), para, (tz if abs(tz) > 1e-9 else None)

    @contextlib.contextmanager
    def _inject_para(self, overrides):
        """临时给 parse_payload 补键（只补算法层没解析到的键，绝不覆盖）。

        用法见 _auto_payload 的说明；退出时无条件还原。
        """
        overrides = {k: v for k, v in (overrides or {}).items()
                     if v is not None and k}
        if not overrides:
            yield
            return
        orig = self.engine.parse_payload

        def wrapped(payload):
            para, req_id = orig(payload)
            if isinstance(para, dict):
                for key, value in overrides.items():
                    if key not in para:
                        para[key] = value
            return para, req_id

        self.engine.parse_payload = wrapped
        try:
            yield
        finally:
            try:
                self.engine.parse_payload = orig
            except Exception:
                pass

    def measure(self, body):
        # 整体计时（含取数）。现场最常问的是「点一下要等多久」，
        # 而 elapsed_ms 原来只算引擎内部算法耗时，取数那 20 秒藏在外面，
        # 界面显示 1.4ms 会让人以为测量很快、其实卡在下载。
        t_all0 = time.time()
        mode = body.get("mode")
        local_path = body.get("local_path") or None
        payload = body.get("payload")
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False)
        payload = (payload or "").strip()

        # ① 取数（本地显式文件 / 联网下载，降级原因由 InputHub 说明）
        if mode not in (None, "", "local", "online"):
            return {"ok": False, "err": "非法取数模式 %r：只支持 local 或 online" % (mode,)}
        hub_mode = mode or self.hub.get_mode()
        self.hub.set_mode(hub_mode)
        res = self.hub.resolve(hub_mode, local_path)
        if not res or not res.get("ok"):
            detail = (res or {}).get("detail") or (res or {}).get("error") or "取数失败"
            # 取数/解析失败也要回 NG（E,0;...），否则 PLC 那头只能等超时，
            # 一件工件卡住整条线。err 必须保持非空：界面据此显示红色
            # 「测量失败」并给出真实原因，不能变成 err=None 被染成「判定 NG」。
            # 失败不归档：没有可信数据，别污染 DZICS_CSVDATA / Excel / 历史图。
            try:
                self.log("取数失败，已回 NG 报文给 PLC/上位机：%s" % detail)
            except Exception:
                pass
            return {"ok": False, "err": detail, "mode": hub_mode,
                    "detail": detail, "source_info": (res or {}).get("info") or {},
                    "run_id": None, "images": [], "values": {},
                    "payload": NG_PAYLOAD, "fetch_failed": True}

        info = dict(res.get("info") or {})
        warnings = []

        # ①b 网页/手动测算：按当前产品编号先向上位机查 C10 参数并应用到本次。
        #     PLC 触发链路已在 _on_udp_trigger 里查过 C10（params_prepared=True），
        #     这里不重复查，沿用触发链路的编号与来源标记。
        params_source = "page"
        prod_no = ""
        prod_src = ""
        if body.get("params_prepared"):
            params_source = str(body.get("params_source") or "page")
            prod_no = str(body.get("prod_no") or "")
            prod_src = str(body.get("prod_no_source") or "")
        else:
            try:
                prod_no, prod_src = self.effective_prod_no(
                    str(body.get("trigger_id") or "").strip() or None)
            except Exception:
                prod_no, prod_src = self.comm_prod_no(), "manual"
            c10_ok = False
            q = self.dzdc_query(prod_no=prod_no)
            if q.get("enabled") and q.get("ok") and q.get("parsed") is not None:
                try:
                    self._trigger_seq += 1
                    seq = self._trigger_seq
                except Exception:
                    seq = 0
                try:
                    okp, _snap, _miss = self.param_hub.accept_parse(
                        q["parsed"], source="dzdc", seq=seq)
                except Exception as e:
                    okp = False
                    self.log("C10 参数入快照失败（继续测量）：%s" % e)
                if okp:
                    c10_ok = True
                    params_source = "C10"
                elif not q.get("err"):
                    q["err"] = "C10 参数入快照失败"
            if not c10_ok:
                params_source = "page"
                if q.get("enabled"):
                    warnings.append("C10 取参数失败，本次改用界面保存值：%s"
                                    % (q.get("err") or "未知原因"))
                    self.log("C10 取参数失败，本次改用界面保存值：%s"
                             % (q.get("err") or "未知原因"))
                # 与触发链路同口径：清掉上一次的 C10 快照，保留 PLC 的 UDP 快照
                try:
                    snap_now = self.param_hub.snapshot()
                    if snap_now is not None and snap_now.source == "dzdc":
                        self.param_hub.clear()
                        self.log("C10 没取到参数，已清空上一次的 C10 快照，"
                                 "本次按界面保存值测量")
                except Exception as e:
                    self.log("清空 C10 参数快照失败（继续测量）：%s" % e)

        # ② 参数帧
        #    显式给了帧（PLC 的 F 帧 / JSON 帧）就完全按帧走，页面参数不插手；
        #    没给帧才用「页面保存参数 ∪ UDP 快照」拼一份（同源，含 8 组窗口）。
        eff = self.effective_params()
        trig_tz = body.get("trigger_tan_zhen")
        inject = None
        if not payload:
            payload, auto_para, inject = self._auto_payload(
                warnings, eff=eff, tan_zhen=trig_tz)
            warnings_hint = auto_para
        else:
            warnings_hint = None
        # 显式帧（现场的 F 触发帧 / 只带算法参数的 JSON）里通常没有公差窗口：
        # F 帧只带 tanZhen，PLC 的窗口是靠前面那条参数帧下发、存在 ParamHub 里的。
        # 不补的话，带帧测量会因为「缺窗口」判 NG，而页面上明明显示着窗口——
        # 那就违反了「页面显示值与实际计算值同源」（m00248 第四条）。
        # ``_inject_para`` 只补缺键不覆盖，所以帧里自带窗口时仍以帧为准。
        overrides = {}
        if inject is not None:
            overrides["tanZhen"] = inject
        if eff.get("windows"):
            overrides["windows"] = eff["windows"]
        if len(payload) > 4096:
            return {"ok": False, "err": "参数帧过长（>4096 字节）", "run_id": None,
                    "images": [], "values": {}, "payload": ""}
        if eff.get("missing"):
            warnings.append(luowen_param.missing_windows_text(eff["missing"])
                            + "；对应分项将判 NG")

        # ③ 测量（串行：引擎持有 last_lw 与 stats）
        source = _ResolvedSource(res.get("x"), res.get("y"), info)
        t0 = time.time()
        with self.measure_lock:
            prev_ds = getattr(self.engine, "datasource", None)
            swapped = False
            try:
                if luowen_datasource is not None:
                    self.engine.datasource = source
                    swapped = True
                meta = {"csv": info.get("path") or local_path, "mode": hub_mode,
                        "source": info.get("source")}
                # sys.argv 收窄 + 拦 SystemExit：见 _argv_guard 的说明
                with _argv_guard(self.log):
                    with self._inject_para(overrides or None):
                        result = self.engine(payload, meta)
            except SystemExit as e:
                return {"ok": False, "err": "测量进程尝试退出（SystemExit %r），已拦下"
                        % (getattr(e, "code", None),), "run_id": None,
                        "images": [], "values": {}, "payload": ""}
            finally:
                if swapped:
                    self.engine.datasource = prev_ds
        elapsed_ms = round((time.time() - t0) * 1000.0, 1)

        # ④ 出图（Agg，内存 PNG；单图失败不影响其它图）
        images, png_map = self._render_images(result)
        run_id = self._next_run_id()
        self._keep_run(run_id, png_map, images, result, hub_mode, info)
        # ④b 按原 main.py 契约归档（CSV 副本 / JPG 结果图 / Excel 追加行）。
        #     放在回 C11 之前：C11 的「检测图像地址」要指向刚归档的那张
        #     DzicsPlot.jpg，上位机看到的就是 DZICS_PLOT 里存档的同一张图。
        #     全程不抛异常，失败只在 warnings 里留一句中文，绝不改判定。
        #     编号同源：与下面回 C11 走同一个 effective_prod_no 口径，CSV 文件名
        #     里的编号就是这一件工件在现场的编号（PLC 触发帧优先，否则手动值）。
        try:
            arch_no = self.effective_prod_no(
                str(body.get("trigger_id") or "").strip() or None)[0]
        except Exception:
            arch_no = ""
        arch_result = ""
        if luowen_archive is not None:
            arch_result = luowen_archive.result_text(
                getattr(self.engine, "last_lw", None))
        if not arch_result and isinstance(result.values, dict):
            ok_all = result.values.get("ok_all")
            if ok_all == 1:
                arch_result = "OK"
            elif ok_all == 0:
                arch_result = "NG"
        archive = None
        try:
            archive = self.archive_measure(
                getattr(self.engine, "last_lw", None),
                values=result.values or {},
                csv_path=info.get("path") or local_path,
                prod_no=arch_no, result=arch_result)
        except Exception as e:
            archive = {"ok": False, "errors": ["归档异常：%s: %s"
                                               % (e.__class__.__name__, e)],
                       "csv": "", "plot": "", "pic": "", "excel_row": 0}
            self.log(archive["errors"][0])
        # 归档那份 JPEG 字节只留在内存里给界面用（见 _attach_legacy_image），
        # 绝不能跟着 archive 走进 JSON：bytes 会被 _jsonable 洗成乱码字符串。
        archive_jpg = archive.pop("jpg", None) if isinstance(archive, dict) else None
        if archive and archive.get("errors"):
            for msg in archive["errors"]:
                warnings.append("归档告警：" + msg)
        # 把归档图记到本次 run 上，C11 取「检测图像地址」时用同一条记录，
        # 避免连续测量时后一件把前一件的图路径覆盖掉。
        if archive and archive.get("pic"):
            try:
                self.runs[run_id]["archive_pic"] = archive["pic"]
            except Exception:
                pass
        # PLOT_Data_<编号>_<OK|NG>_<时间>_*：每件一个文件名，C11 优先给这个，
        # 连续测量时后一件不会覆盖前一件的图路径。
        if archive and archive.get("plot"):
            try:
                self.runs[run_id]["archive_plot"] = archive["plot"]
            except Exception:
                pass
        if isinstance(archive_jpg, bytes) and archive_jpg:
            try:
                self.runs[run_id]["archive_jpg"] = archive_jpg
            except Exception:
                pass
        # ④c 「Original data」整图（myPlot 原样画的那张 DzicsPlot）也要进图像
        #     网格：现场核对结果时看的就是这张带箭头/十字/螺距标注的整图，
        #     而不是 luowen_plots 重画的那 4 张。字节直接复用归档写出去的那份，
        #     所以「页面第 5 张图」与「C11 交给上位机的图」逐字节同源。
        self._attach_legacy_image(run_id)
        # 返回体里的 images 换成挂了整图之后的那份（含 key=legacy 的第 5 项）
        _imgs = (self.runs.get(run_id) or {}).get("images")
        if isinstance(_imgs, list) and _imgs:
            images = _imgs
            # 页头「图像 N/M」读的是 last_run，_keep_run 记账时还没有整图这一项，
            # 这里补齐，免得明明 5 张都出来了却显示 5/4 或 4/4。
            if isinstance(self.last_run, dict):
                self.last_run["images_ok"] = sum(1 for i in images
                                                 if i.get("ok"))
                self.last_run["images_total"] = len(images)
        # ⑤ 回结果给上位机（C11）。**只在测量成功产出了图之后**才发，
        #    失败只往 warnings 里塞一条中文，绝不改判定（任务口径：
        #    通讯失败不判 NG，界面看得到原因即可）。body["no_upload"] 是
        #    联调开关：自检/联调不想打扰现场上位机时置 True。
        upload = None
        if not body.get("no_upload"):
            try:
                # 编号同源：与同一次触发里的 C10 用同一套口径（PLC 触发帧优先，
                # 没收到才回退手动值）。网页手动测量没有触发帧，自然走手动值。
                up_no, up_src = self.effective_prod_no(
                    str(body.get("trigger_id") or "").strip() or None)
                upload = self.dzdc_upload(result.values or {},
                                          self._pick_result_image(run_id),
                                          prod_no=up_no)
                if isinstance(upload, dict):
                    upload["prod_no_source"] = up_src
            except Exception as e:
                upload = {"enabled": True, "ok": False,
                          "err": "上位机回结果异常：%s: %s"
                                 % (e.__class__.__name__, e)}
                self.log(upload["err"])
            if upload.get("enabled") and not upload.get("ok"):
                warnings.append(upload.get("err") or "上位机回结果失败")
        # ⑥ 留档：写一条测量历史（失败只记日志，绝不影响本次结果）
        hist_id = self._save_history(run_id, result, hub_mode, info,
                                     elapsed_ms, result.payload,
                                     product_model=arch_no)

        detail = res.get("detail") or ""
        err = None
        if not result.ok:
            # err 只认引擎真抛异常时写进 values 的那条（luowen_measure.py:234）。
            # 正常判 NG（公差超差）不带 error 键，必须让 err 保持 None：
            # 前端据此区分「测量失败（红）」与「判定 NG（黄）」，
            # 这里一旦兜一句「测量判定为 NG」，正常 NG 就会被染成红色失败。
            err = (result.values or {}).get("error")
        return {
            "ok": bool(result.ok),
            "err": err,
            "run_id": run_id,
            "history_id": hist_id,
            "mode": hub_mode,
            "payload": result.payload,
            "values": result.values,
            "elapsed_ms": elapsed_ms,
            "total_ms": round((time.time() - t_all0) * 1000.0, 1),
            "images": images,
            "detail": detail,
            "source_info": info,
            "warnings": warnings,
            # 归档产物（原 main.py 契约）：csv/plot/pic 三条路径 + excel 行号。
            # 界面与上位机排查都靠它确认「这一件的 CSV、JPG、Excel 行写哪了」。
            "archive": archive,
            # 上位机回传（C11）的结果：ok/err/enabled/code，界面据此显示提示
            "upload": upload,
            "params_source": params_source,
            "prod_no": prod_no,
            "prod_no_source": prod_src,
            "params_used": warnings_hint,
            "probe_hint": self.probe_targets_hint(),
        }

    def inject_param(self, body):
        """把一个参数帧喂给 ParamHub（手动录入/联调/验收用）。

        与 UDP 通道走**同一个** ``luowen_param.ParamHub.update_from_text``，
        保证「页面手动下发」与「PLC 实发」解析结果完全一致。
        """
        text = body.get("payload") or body.get("frame") or ""
        if isinstance(text, (dict, list)):
            text = json.dumps(text, ensure_ascii=False)
        text = str(text or "").strip()
        if not text:
            return {"ok": False, "err": "参数帧为空"}
        if len(text) > 4096:
            return {"ok": False, "err": "参数帧过长（>4096 字节）"}
        # 页面手动下发的帧也要进「通讯调试」日志：现场排查的第一句话往往是
        # 「刚才下发的到底是什么」。走得和 UDP/PLC 同一条 record 通道，
        # bytes/hex 由 CommTester 按 utf-8 字节算，口径与真实收帧完全一致。
        # 只在解析出结论后记一条（ok 取实际结果），失败也记 —— 最需要看原文的
        # 恰恰是解析失败那一次。
        bind = self._param_endpoints()
        try:
            ok, snap, missing = self.param_hub.update_from_text(
                text, source="page", seq=self._trigger_seq)
        except Exception as e:
            self._record_tx("out", text, bind, "页面下发参数帧（解析异常）", False)
            self.log("参数帧入库失败：%s" % e)
            return {"ok": False, "err": "参数帧解析失败：%s" % e}
        if not ok:
            self._record_tx("out", text, bind, "页面下发参数帧（解析失败）", False)
            return {"ok": False,
                    "err": (snap.error if snap is not None else "") or "参数帧解析失败",
                    "snapshot": snap.as_dict() if snap is not None else None}
        self._record_tx("out", text, bind, "页面下发参数帧", True)
        res = {"ok": True, "snapshot": snap.as_dict() if snap is not None else None,
               "missing": list(missing or []),
               "missing_text": luowen_param.missing_windows_text(missing),
               "effective_params": self.effective_params_view()}
        if missing:
            res["warn"] = luowen_param.missing_windows_text(missing) + "；对应分项将判 NG"
        return res

    def _attach_legacy_image(self, run_id):
        """把这次归档出来的「Original data」整图挂进本次 run 的图像列表。

        与 ``_render_images`` 的 4 张 Agg 图并列成第 5 项，标题沿用原程序那张
        的名字。取不到字节（归档没出图）就留一项 ``ok=False``，让页面显示
        「未生成」而不是凭空空一行。**绝不抛异常**：界面缺一张图不能影响测量。
        """
        try:
            entry = self.runs.get(run_id)
        except Exception:
            entry = None
        if entry is None:
            return
        data = entry.get("archive_jpg")
        if not isinstance(data, bytes) or not data:
            # 归档没出图：顺手把磁盘上那张当兜底（只在确实没有内存字节时）
            data = self._read_pic_bytes(entry.get("archive_pic"))
        title = "原始数据整图（DzicsPlot）"
        item = {"key": LEGACY_IMAGE_KEY, "title": title,
                "ok": isinstance(data, bytes) and len(data) > 0,
                "w": 0, "h": 0, "bytes": 0,
                "url": "/api/plot?run=%s&key=%s" % ("__RUN__", LEGACY_IMAGE_KEY)}
        if item["ok"]:
            w, h = _jpeg_size(data)
            item["w"], item["h"] = w, h
            item["bytes"] = len(data)
            try:
                entry.setdefault("png", {})[LEGACY_IMAGE_KEY] = data
            except Exception:
                pass
            # 另存一份 <run_id>.jpg：历史里回看某次测量时，内存里的 runs 早被
            # 淘汰了，只能靠这个固定名字把「Original data」整图找回来。
            path = self._legacy_disk_path(run_id)
            if path:
                try:
                    base = os.path.dirname(path)
                    if not os.path.isdir(base):
                        os.makedirs(base)
                    with open(path, "wb") as f:
                        f.write(data)
                    entry["legacy_path"] = path
                    self._prune_legacy(base)
                except Exception as e:
                    self.log("整图另存失败（页面仍显示，历史回看可能没有）：%s: %s"
                             % (e.__class__.__name__, e))
        else:
            item["error"] = "本次归档没有生成 Original data 整图"
        try:
            images = list(entry.get("images") or [])
            images = [i for i in images if i.get("key") != LEGACY_IMAGE_KEY]
            images.append(item)
            entry["images"] = images
            # 只把元数据塞进 /api/state，字节留在 png 里给 /api/plot 取
            entry.setdefault("jpg_meta", {})[LEGACY_IMAGE_KEY] = item
        except Exception:
            pass

    def _prune_legacy(self, base):
        """给 ``<pic_dir>/legacy`` 限个数：只留最近 LEGACY_KEEP 张整图副本。

        这些副本只服务于「历史回看」，内存里那套 MAX_RUNS 淘汰管不到磁盘，
        不清理会随产量无限涨。按 mtime 从新到旧留前 N 个，其余删掉。
        """
        try:
            if not os.path.isdir(base):
                return
            items = []
            for name in os.listdir(base):
                full = os.path.join(base, name)
                if not name.lower().endswith(".jpg") or not os.path.isfile(full):
                    continue
                try:
                    items.append((os.path.getmtime(full), full))
                except OSError:
                    continue
            if len(items) <= LEGACY_KEEP:
                return
            items.sort(reverse=True)
            for _mt, full in items[LEGACY_KEEP:]:
                try:
                    os.remove(full)
                except OSError:
                    pass
        except Exception as e:
            self.log("旧整图副本清理失败（不影响测量）：%s: %s"
                     % (e.__class__.__name__, e))

    def _legacy_disk_path(self, run_id):
        """「Original data」整图在磁盘上的固定副本路径（按 run_id 命名）。

        只是为了**历史回看**：内存里只留最近 MAX_RUNS 次，翻到更早的记录时
        原图和 lw 都已经释放，`/api/plot` 只能从这个副本回一份字节。
        目录用 ``path.pic_dir``（容量清理只扫 csv_dir / plot_dir，不会删这里）。
        """
        try:
            base = str(self._cfg().get("path.pic_dir", "") or "").strip()
        except Exception:
            base = ""
        if not base or not run_id:
            return ""
        safe = "".join(ch for ch in str(run_id) if ch.isalnum() or ch in "-_")
        if not safe:
            return ""
        return os.path.join(base, "legacy", safe + ".jpg")

    def _read_pic_bytes(self, path):
        """读归档落盘的那张 ``DzicsPlot.jpg``；读不到返回 None。"""
        try:
            if not path or not os.path.isfile(path):
                return None
            with open(path, "rb") as f:
                return f.read()
        except Exception:
            return None

    def _render_images(self, result):
        mod = _plots()
        values = getattr(result, "values", None) or {}
        if mod is None:
            err = "图像模块不可用（luowen_plots 导入失败），本次没有图像"
            images = [{"key": k, "title": k, "ok": False, "error": err,
                       "w": 0, "h": 0, "url": ""} for k in self.IMAGE_KEYS]
            return images, {}
        try:
            lw = getattr(self.engine, "last_lw", None)
            items = mod.render_all(lw, values, logger=self.log)
        except Exception as e:
            self.log("render_all 异常：%s: %s" % (e.__class__.__name__, e))
            err = "图像渲染异常：%s: %s" % (e.__class__.__name__, e)
            images = [{"key": k, "title": k, "ok": False, "error": err,
                       "w": 0, "h": 0, "url": ""} for k in self.IMAGE_KEYS]
            return images, {}
        images, png_map = [], {}
        for item in (items or []):
            key = str(item.get("key") or "")
            png = item.get("png")
            ok = bool(item.get("ok")) and isinstance(png, bytes) and len(png) > 0
            if ok:
                png_map[key] = png
            images.append({
                "key": key,
                "title": item.get("title") or key,
                "ok": ok,
                "error": None if ok else (item.get("error") or "该图未生成"),
                "w": int(item.get("w") or 0),
                "h": int(item.get("h") or 0),
                "bytes": len(png) if isinstance(png, bytes) else 0,
                "url": "/api/plot?run=%s&key=%s" % ("__RUN__", key),
            })
        if not images:
            images = [{"key": k, "title": k, "ok": False,
                       "error": "render_all 未返回任何图像", "w": 0, "h": 0,
                       "url": ""} for k in self.IMAGE_KEYS]
        return images, png_map

    def _keep_run(self, run_id, png_map, images, result, mode, info):
        values = getattr(result, "values", None) or {}
        entry = {
            "run_id": run_id,
            "at": _now_str(),
            "mode": mode,
            "ok": bool(getattr(result, "ok", False)),
            "payload": getattr(result, "payload", "") or "",
            "values": values,
            "elapsed_ms": values.get("elapsed_ms"),
            "source": info.get("source"),
            "path": info.get("path"),
            "png": png_map,
            "images": images,
            # 高清放大图要按需重渲染，必须留住本次测量构造的 lw 与 values。
            # 存的是对象引用：engine 是复用实例，下次测量会重新赋值 last_lw，
            # 但这里的引用指向本次那个对象，不受影响。不深拷贝（里面是 numpy
            # 数组，拷贝代价大且完全没必要）；条目淘汰靠 self.runs 的既有上限。
            "lw": getattr(self.engine, "last_lw", None),
        }
        self.runs[run_id] = entry
        while len(self.runs) > self.MAX_RUNS:
            try:
                self.runs.popitem(last=False)
            except Exception:
                break
        self.last_run = {
            "run_id": run_id,
            "at": entry["at"],
            "mode": mode,
            "ok": entry["ok"],
            "payload": entry["payload"],
            "elapsed_ms": entry["elapsed_ms"],
            "images_ok": sum(1 for i in images if i.get("ok")),
            "images_total": len(images),
            "source": info.get("source"),
            "path": info.get("path"),
        }

    def plot(self, run_id, key, dpi=None):
        """取一次测算的单张图。

        返回 ``(png_bytes, item_or_None)``：
          * dpi 为 None（或不合法/越界）→ 走缓存，直接返回测量时生成的
            标准清晰度 PNG，``item`` 为 None，**不重渲染**（列表页要快）；
          * dpi 合法 → 用 luowen_plots.render_one 按该 dpi 重渲染，返回
            ``(item["png"], item)``，交给路由层补 X-Plot-Dpi / 宽高头。

        重渲染结果**绝不写回** ``entry["png"]``，标准图永远是最初那一份；
        也绝不缓存高清图（每次按需出，天然不会串版本）。
        """
        if not run_id or not key:
            raise HttpError(404, "缺少 run 或 key 参数")
        if key not in self.IMAGE_KEYS:
            raise HttpError(404, "未知图像 key=%r，只支持 %s"
                            % (key, " / ".join(self.IMAGE_KEYS)))
        entry = self.runs.get(run_id)
        want_dpi = _plot_dpi(dpi)

        if key == LEGACY_IMAGE_KEY:
            # 「Original data」整图是 myPlot 原样画出来的 JPEG。原来（100dpi、
            # 640×480）没有重画路径，放大只能把 640px 拉糊；现在保留 lw 后可以
            # 用同一套 myPlot 画法按更高 dpi 重画一张，标注位置与现场那张一致。
            jpg = ((entry or {}).get("png") or {}).get(LEGACY_IMAGE_KEY)
            if want_dpi is not None and entry and entry.get("lw") is not None:
                try:
                    import luowen_archive
                    hd = luowen_archive.render_legacy_jpg(
                        entry.get("lw"), logger=self.log, dpi=want_dpi)
                except Exception as e:
                    hd = None
                    self.log("整图高清重渲染失败：%s: %s"
                             % (e.__class__.__name__, e))
                if hd:
                    w, h = _jpeg_size(hd)
                    return hd, {"key": LEGACY_IMAGE_KEY, "w": w, "h": h}
            if not jpg:
                # 内存里已被淘汰（历史回看）或本次没存住 → 读磁盘副本
                jpg = self._read_pic_bytes(
                    ((entry or {}).get("legacy_path")
                     or self._legacy_disk_path(run_id)))
            if not jpg:
                for item in (entry or {}).get("images") or []:
                    if item.get("key") == LEGACY_IMAGE_KEY and not item.get("ok"):
                        raise HttpError(404, "该图未生成：%s"
                                        % (item.get("error") or "原因未知"))
                raise HttpError(404, "该次测算没有 %r 图像" % (LEGACY_IMAGE_KEY,))
            return jpg, None

        if not entry:
            raise HttpError(404, "测算编号 %r 不存在或已过期（服务端只保留最近 %d 次）"
                            % (run_id, self.MAX_RUNS))


        if want_dpi is None:
            # ---- 标准清晰度：完全走缓存，行为与本次改动前一致
            png = (entry.get("png") or {}).get(key)
            if not png:
                for item in entry.get("images") or []:
                    if item.get("key") == key and not item.get("ok"):
                        raise HttpError(404, "该图未生成：%s"
                                        % (item.get("error") or "原因未知"))
                raise HttpError(404, "该次测算没有 key=%r 的图像" % (key,))
            return png, None

        # ---- 高清：按需重渲染
        mod = _plots()
        if mod is None:
            raise HttpError(404, "图像模块不可用（luowen_plots 导入失败），无法生成高清图")
        lw = entry.get("lw")
        if lw is None:
            raise HttpError(404, "该次测算的图形数据已释放（服务端只保留最近 %d 次），"
                                 "无法生成高清图" % self.MAX_RUNS)
        item = mod.render_one(lw, key, entry.get("values") or {},
                              dpi=want_dpi, logger=self.log)
        if not item.get("ok") or not item.get("png"):
            # 高清失败不影响标准图：entry["png"] 从未被触碰
            raise HttpError(404, "高清图生成失败：%s"
                            % (item.get("error") or "原因未知"))
        return item["png"], item

    # ------------------------------------------------------------ 列表接口
    def history(self, limit):
        try:
            items = self.store.history(limit)
        except Exception as e:
            return {"ok": False, "err": "读取历史失败：%s: %s"
                    % (e.__class__.__name__, e), "items": [], "count": 0}
        return {"ok": True, "items": items, "count": len(items)}

    def files(self, limit):
        try:
            items = self.hub.list_local_files(limit)
        except Exception as e:
            return {"ok": False, "err": "读取文件列表失败：%s: %s"
                    % (e.__class__.__name__, e), "items": []}
        return {"ok": True, "items": items, "count": len(items)}

    # ------------------------------------------------------------ /api/fs
    def _fs_meta(self):
        """-> (csv_dir, data_root)，取当前生效配置（含 --data-root 覆盖）。"""
        try:
            csv_dir = str(self.hub._csv_dir() or "")
        except Exception:
            csv_dir = ""
        try:
            data_root = str(self.hub.data_root() or "")
        except Exception:
            data_root = ""
        return csv_dir, data_root

    def fs(self, path=None, mode="list", limit=300):
        """任意目录浏览：「文件夹 + CSV 文件」两级选择的数据源（不依赖 path.csv_dir）。

        -> {ok, path, parent, dirs:[{name,path}], files:[...], total, truncated,
            csv_dir, data_root, err}

        口径：**任何**输入错误都返回 ok=False + 中文 err，HTTP 状态仍为 200；
        只有程序异常才交给上层，所以这里整段再兜一层。
        旧的 /api/files（只认 path.csv_dir）保持原样，现场旧习惯不受影响。
        """
        csv_dir, data_root = self._fs_meta()
        base = {"ok": False, "path": "", "parent": None, "dirs": [], "files": [],
                "total": 0, "truncated": False, "csv_dir": csv_dir,
                "data_root": data_root, "err": ""}
        try:
            m = str(mode or "list").strip().lower()
            if m in ("", "list", "dir", "files"):
                m = "list"
            elif m in ("roots", "root", "drives"):
                m = "roots"
            else:
                base["err"] = ("未知浏览模式 %r：只支持 list（列目录）"
                               "或 roots（列盘符）" % (mode,))
                return base

            if m == "roots":
                roots = self.hub.list_roots()
                base.update({"ok": True, "path": "", "parent": None,
                             "dirs": roots, "files": [], "total": 0,
                             "truncated": False})
                if not roots:
                    base["err"] = "没有找到可浏览的盘符或根目录"
                return base

            # mode=list：缺省目录 = path.data_root，其次 path.csv_dir 的父目录
            target = path
            if target is None or not str(target).strip():
                target = data_root or ""
                if not target and csv_dir:
                    try:
                        target = os.path.dirname(os.path.normpath(csv_dir))
                    except Exception:
                        target = ""
            full, err = self.hub.check_dir(target)
            if not full:
                base["err"] = err or "目录不可用"
                base["path"] = str(target or "")
                return base

            try:
                n = int(limit)
            except (TypeError, ValueError):
                n = 300
            if n <= 0:
                n = 300

            dirs = self.hub.list_subdirs(full)
            files = self.hub.list_local_files_in(full, n)

            # total 只数文件，不解析 CSV —— 否则大目录会把界面拖死
            total = len(files)
            try:
                total = sum(1 for name in os.listdir(full)
                            if name.lower().endswith(".csv")
                            and os.path.isfile(os.path.join(full, name)))
            except Exception:
                pass

            parent = None
            try:
                up = os.path.dirname(full)
                if up and os.path.abspath(up) != os.path.abspath(full):
                    parent = up
            except Exception:
                parent = None

            base.update({"ok": True, "path": full, "parent": parent,
                         "dirs": dirs, "files": files, "total": int(total),
                         "truncated": bool(int(total) > len(files)), "err": ""})
            return base
        except Exception as e:                     # 兜底：本接口绝不返回 500
            self.log("/api/fs 异常：%s: %s" % (e.__class__.__name__, e))
            base["err"] = "浏览目录失败：%s: %s" % (e.__class__.__name__, e)
            return base


# --------------------------------------------------------------------------- HTTP

STATIC_EXT = frozenset([
    ".html", ".htm", ".js", ".css", ".map", ".json", ".png", ".jpg", ".jpeg",
    ".gif", ".svg", ".ico", ".webp", ".woff", ".woff2", ".ttf", ".txt",
])


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """现场 Python 3.6.5 没有 http.server.ThreadingHTTPServer，这里自己拼一个。"""

    daemon_threads = True
    # Windows 上 SO_REUSEADDR 的语义是「允许抢占已被占用的端口」，两个进程会
    # 同时以为自己监听成功（实测 8791 已被占用时第二个实例照样打印"已启动"，
    # 请求被随机吞掉）。所以 Windows 必须关掉它，让 bind 真的报 EADDRINUSE。
    allow_reuse_address = (os.name != "nt")
    app = None


def _port_in_use(host, port):
    """绑定前先探一下：能连上说明已经有服务在监听。"""
    probe_host = host if host not in ("", "0.0.0.0", "::", "*") else "127.0.0.1"
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.25)
        return sock.connect_ex((probe_host, port)) == 0
    except Exception:
        return False
    finally:
        try:
            sock.close()
        except Exception:
            pass


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "LuoWenUI/1.0"
    sys_version = ""

    # ------------------------------------------------------------ 基础
    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        # 默认实现会把每条请求打到 stderr；这里只保留错误，避免刷屏
        try:
            text = fmt % args
        except Exception:
            text = str(fmt)
        if text.find(" 200 ") >= 0 or text.find(" 204 ") >= 0:
            return
        self.app.log("[http] %s %s" % (self.address_string(), text))

    def _send(self, data, ctype, code=200, extra_headers=None):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for name, value in (extra_headers or ()):
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD" and data:
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        body = json.dumps(_jsonable(obj), ensure_ascii=False).encode("utf-8")
        self._send(body, "application/json; charset=utf-8", code)

    def _empty(self, code=204):
        try:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _file(self, path, ctype):
        try:
            with open(path, "rb") as fp:
                data = fp.read()
        except Exception as e:
            raise HttpError(404, "静态文件读取失败：%s" % (e.__class__.__name__,))
        self._send(data, ctype)

    def _boom(self, exc):
        if isinstance(exc, HttpError):
            self._json({"ok": False, "err": exc.message}, exc.code)
            return
        self.app.log("请求处理异常 %s %s：%s: %s"
                     % (self.command, self.path, exc.__class__.__name__, exc))
        self.app.log(traceback.format_exc())
        try:
            self._json({"ok": False, "err": "服务端异常：%s: %s"
                        % (exc.__class__.__name__, exc)}, 500)
        except Exception:
            pass

    # ------------------------------------------------------------ 路由
    def do_GET(self):
        try:
            self._route_get()
        except Exception as e:
            self._boom(e)

    def do_HEAD(self):
        try:
            self._route_get()
        except Exception as e:
            self._boom(e)

    def do_POST(self):
        try:
            self._route_post()
        except Exception as e:
            self._boom(e)

    def _route_get(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query or "", keep_blank_values=True)

        if path in ("/", "/index.html"):
            return self._file(os.path.join(UI_DIR, "index.html"),
                              "text/html; charset=utf-8")
        if path == "/config":
            # 参数页独立成一个入口：现场习惯直接从 /config 打开改参数，
            # 以前只有 / 能出页面，收藏了 /config 的人会撞 404。
            cfg_page = os.path.join(UI_DIR, "config.html")
            if not os.path.isfile(cfg_page):
                # 明确告诉人「页面文件没装」，别让它看起来像接口不存在
                raise HttpError(404, "参数页文件 ui/config.html 不存在，"
                                     "请确认前端文件已完整部署")
            return self._file(cfg_page, "text/html; charset=utf-8")
        if path == "/runs":
            # 测量历史独立成一页：首页只留通讯收发记录，历史明细从 /runs 进。
            runs_page = os.path.join(UI_DIR, "runs.html")
            if not os.path.isfile(runs_page):
                # 与 /config 一致：页面文件没装就说清楚，别让它看起来像接口不存在
                raise HttpError(404, "测量历史页文件 ui/runs.html 不存在，"
                                     "请确认前端文件已完整部署")
            return self._file(runs_page, "text/html; charset=utf-8")
        if path == "/favicon.ico":
            return self._empty(204)
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path == "/api/state":
            return self._json(self.app.state())
        if path == "/api/status":
            # 首页 10 秒轮询专用：不建目录列表、不读历史、不算 describe。
            # 另开路由而不是 /api/state?lite=1 的理由见 App.status_lite 上方注释。
            return self._json(self.app.status_lite())
        if path == "/api/runs":
            return self._json(self.app.runs_query(query))
        if path.startswith("/api/runs/"):
            raw_id = path[len("/api/runs/"):]
            try:
                row_id = int(raw_id)
            except (TypeError, ValueError):
                raise HttpError(400, "历史记录编号必须是整数：%r" % (raw_id,))
            return self._json(self.app.run_detail(row_id))
        if path == "/api/history":
            return self._json(self.app.history(self._qint(query, "limit", 50, 1, 500)))
        if path == "/api/files":
            return self._json(self.app.files(self._qint(query, "limit", 100, 1, 500)))
        if path == "/api/fs":
            # 任意目录浏览：path 可缺省（用 data_root），mode=list|roots。
            # 不给 _qint 的 400 分支机会：limit 只做宽松解析，坏值退回默认。
            raw_limit = (query.get("limit") or [""])[0]
            try:
                fs_limit = int(raw_limit) if raw_limit != "" else 300
            except (TypeError, ValueError):
                fs_limit = 300
            fs_limit = max(1, min(2000, fs_limit))
            return self._json(self.app.fs(
                path=(query.get("path") or [""])[0],
                mode=(query.get("mode") or ["list"])[0],
                limit=fs_limit))
        if path == "/api/plot":
            run_id = (query.get("run") or [""])[0]
            key = (query.get("key") or [""])[0]
            raw_dpi = (query.get("dpi") or [""])[0]
            png, item = self.app.plot(run_id, key, raw_dpi)
            # key=legacy 是 myPlot 原样画出来的 JPEG（Original data 整图），
            # 其余四张是 matplotlib 渲染的 PNG；类型必须按实际字节给，
            # 否则浏览器按 image/png 解 JPEG 会直接显示破图。
            ctype = "image/jpeg" if key == LEGACY_IMAGE_KEY else "image/png"
            extra = [("X-Plot-Key", key)]
            if item is not None:
                # 高清图是当场重渲染出来的，带上实际生效的参数，便于前端/验收
                # 直接核对尺寸，也便于排查「浏览器缓存了旧版本」这类问题。
                extra.append(("X-Plot-Dpi", str(_plot_dpi(raw_dpi) or PLOT_DPI_DEFAULT)))
                extra.append(("X-Plot-Width", str(item.get("w") or 0)))
                extra.append(("X-Plot-Height", str(item.get("h") or 0)))
            return self._send(png, ctype, 200, extra)
        if path == "/api/health":
            return self._json({"ok": True, "at": _now_str()})
        if path == "/api/comm/log":
            return self._json(self.app.comm_log(
                self._qint(query, "limit", 50, 1, 200)))
        raise HttpError(404, "未知接口 %s" % path)

    def _route_post(self):
        path = urllib.parse.urlsplit(self.path).path
        body = self._read_json()
        if path == "/api/mode":
            return self._json(self.app.set_mode(body))
        if path == "/api/settings":
            return self._json(self.app.save_settings(body))
        if path == "/api/probe":
            return self._json(self.app.probe(body))
        if path == "/api/measure":
            return self._json(self.app.measure(body))
        if path == "/api/param":
            return self._json(self.app.inject_param(body))
        if path == "/api/comm/send":
            return self._json(self.app.comm_send(body))
        if path == "/api/comm/clear":
            return self._json(self.app.comm_clear())
        if path == "/api/dzdc/query":
            return self._json(self.app.dzdc_query_api(body))
        if path == "/api/dzdc/upload":
            return self._json(self.app.dzdc_upload_api(body))
        if path == "/api/http/csv-test":
            return self._json(self.app.http_csv_test(body))
        raise HttpError(404, "未知接口 %s" % path)

    # ------------------------------------------------------------ 入参
    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length <= 0:
            return {}
        if length > 4 * 1024 * 1024:
            raise HttpError(413, "请求体过大（>4MB）")
        raw = self.rfile.read(length)
        try:
            text = raw.decode("utf-8")
        except Exception:
            raise HttpError(400, "请求体不是 UTF-8 文本")
        if not text.strip():
            return {}
        try:
            obj = json.loads(text)
        except Exception as e:
            raise HttpError(400, "请求体不是合法 JSON：%s" % (e,))
        if not isinstance(obj, dict):
            raise HttpError(400, "请求体必须是 JSON 对象")
        return obj

    def _qint(self, query, name, default, lo, hi):
        raw = (query.get(name) or [""])[0]
        if raw == "":
            return default
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise HttpError(400, "参数 %s 必须是整数，收到 %r" % (name, raw))
        return max(lo, min(hi, value))

    # ------------------------------------------------------------ 静态文件
    def _static(self, raw_tail):
        """只允许白名单扩展名，且必须落在 ui/ 目录内（防 ../ 与 %2e%2e 穿越）。"""
        tail = raw_tail or ""
        if not tail:
            raise HttpError(404, "缺少文件名")
        if "\x00" in tail:
            raise HttpError(400, "文件名含非法字符")
        decoded = urllib.parse.unquote(tail)
        norm = decoded.replace("\\", "/")
        if ".." in norm:
            raise HttpError(403, "拒绝访问：路径中不允许出现 ..")
        if norm.startswith("/") or norm.startswith("~"):
            raise HttpError(403, "拒绝访问：不允许绝对路径")
        if ":" in norm.split("/")[0]:
            raise HttpError(403, "拒绝访问：不允许盘符")
        ext = os.path.splitext(norm)[1].lower()
        if ext not in STATIC_EXT:
            raise HttpError(403, "拒绝访问：只允许静态资源类型（%s）"
                            % " ".join(sorted(STATIC_EXT)))
        base = os.path.abspath(UI_DIR)
        full = os.path.abspath(os.path.join(base, norm.replace("/", os.sep)))
        if full != base and not full.startswith(base + os.sep):
            raise HttpError(403, "拒绝访问：文件不在 ui/ 目录内")
        real = os.path.realpath(full)
        real_base = os.path.realpath(base)
        if not real.startswith(real_base + os.sep):
            raise HttpError(403, "拒绝访问：符号链接指向 ui/ 之外")
        if not os.path.isfile(full):
            raise HttpError(404, "静态文件不存在：%s" % norm)
        return self._file(full, _ctype_of(norm))


def _ctype_of(name):
    ext = os.path.splitext(name)[1].lower()
    return {
        ".html": "text/html; charset=utf-8",
        ".htm": "text/html; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".map": "application/json; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".svg": "image/svg+xml",
        ".ico": "image/x-icon",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
        ".ttf": "font/ttf",
    }.get(ext, "application/octet-stream")


# --------------------------------------------------------------------------- 启动

def make_log(quiet=False):
    lock = threading.Lock()

    def log(msg):
        if quiet:
            return
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        with lock:
            sys.stderr.write(line + "\n")
            try:
                sys.stderr.flush()
            except Exception:
                pass

    return log


def serve(app, host, port, tries=10):
    """绑定端口；被占用时中文提示并 +1 重试（最多 tries 次）。"""
    last = None
    for i in range(max(1, int(tries))):
        candidate = port + i
        # 先探测：Windows 的 SO_REUSEADDR 会让"抢占"也 bind 成功，
        # 结果两个进程抢同一个端口，请求被随机吞；这里显式判一次。
        if _port_in_use(host, candidate):
            last = "端口已被其它进程监听"
            app.log("端口 %d 已被占用，尝试 %d …" % (candidate, candidate + 1))
            if i == 0:
                app.log("提示：可用 --port 指定其它端口，例如 --port 8800")
            continue
        try:
            httpd = ThreadingHTTPServer((host, candidate), Handler)
            httpd.app = app
            return httpd, candidate
        except OSError as e:
            last = e
            app.log("端口 %d 被占用或不可用（%s），尝试 %d …"
                    % (candidate, e, candidate + 1))
            if i == 0:
                app.log("提示：可用 --port 指定其它端口，例如 --port 8800")
        except Exception as e:                       # 其它 socket 错误也别崩
            last = e
            app.log("绑定 %s:%d 失败（%s: %s）"
                    % (host, candidate, e.__class__.__name__, e))
    raise SystemExit("无法绑定 %s:%d ~ %d，最后一次错误：%s"
                     % (host, port, port + max(1, int(tries)) - 1, last))


def _browse(url, delay=0.7, log=None):
    """启动后尝试自动打开浏览器；失败时回退并在日志里留下地址。

    webbrowser.open() 在 Windows 上可能「返回 True 但窗口没弹出来」
    （没有前台会话、shell 关联被策略抑制），所以不能只信返回值：
    只要没能确认打开，就必须把 URL 打印出来，让人能手动访问。
    """
    def _say(msg):
        if log is not None:
            try:
                log(msg)
                return
            except Exception:
                pass
        try:
            sys.stderr.write(msg + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    try:
        time.sleep(delay)
    except Exception:
        pass

    opened = False
    try:
        opened = bool(webbrowser.open(url))
    except Exception as e:
        _say("自动打开浏览器失败（%s: %s）" % (e.__class__.__name__, e))

    if not opened and os.name == "nt" and hasattr(os, "startfile"):
        try:
            os.startfile(url)             # 交给 shell，通常比 webbrowser 可靠
            opened = True
        except Exception as e:
            _say("os.startfile 打开浏览器失败（%s: %s）"
                 % (e.__class__.__name__, e))

    if not opened:
        _say("浏览器未能自动打开，请手动在浏览器访问：%s" % url)


def _free_port(host="127.0.0.1"):
    """要一个当前空闲的端口，供 --selftest 起临时服务用。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])
    except Exception:
        return 8799
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _self_test():
    """--selftest：不依赖前端，逐条核对后端契约。

    覆盖：/api/fs 缺省目录、任意目录、roots、异常入参（不存在/是文件/含 ../
    非法 mode）必须 ok=False + 中文 err 且 HTTP 200，以及旧 /api/files 不变；
    最后一组覆盖测量历史 /api/runs：写 3 条 → 分页/筛选/详情/坏入参/HTTP 码。
    每一项都打印真实返回，便于现场直接复查；任何失败返回非 0。
    """
    import urllib.error
    import urllib.request

    def cn(text):
        return any(u"\u4e00" <= ch <= u"\u9fff" for ch in (text or ""))

    def hit(port, path):
        url = "http://127.0.0.1:%d%s" % (port, path)
        try:
            resp = urllib.request.urlopen(url, timeout=30)
            return resp.getcode(), resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def post(port, path, obj):
        url = "http://127.0.0.1:%d%s" % (port, path)
        data = json.dumps(obj).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            resp = urllib.request.urlopen(req, timeout=30)
            return resp.getcode(), resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    ok_all = True

    def check(name, cond, detail=""):
        print("  [%s] %s %s" % ("OK" if cond else "FAIL", name, detail))
        return bool(cond)

    print("== luowen_ui --selftest ==")
    app = App(log=make_log(quiet=True))
    csv_dir = app.hub._csv_dir()
    data_root = app.hub.data_root()
    print("  csv_dir=%r  data_root=%r" % (csv_dir, data_root))

    print("\n== 1) /api/fs 缺省目录（path.data_root） ==")
    r = app.fs()
    print("  path=%r parent=%r dirs=%d files=%d total=%d truncated=%r err=%r"
          % (r.get("path"), r.get("parent"), len(r.get("dirs") or []),
             len(r.get("files") or []), r.get("total"), r.get("truncated"),
             r.get("err")))
    ok_all = check("ok=True", r.get("ok") is True) and ok_all
    ok_all = check("缺省目录=data_root",
                   os.path.normcase(r.get("path") or "")
                   == os.path.normcase(data_root),
                   "%r" % (r.get("path"),)) and ok_all
    ok_all = check("回传全集字段",
                   set(["ok", "path", "parent", "dirs", "files", "total",
                        "truncated", "csv_dir", "data_root", "err"]).issubset(
                       set(r)), str(sorted(r))) and ok_all

    print("\n== 2) /api/fs 任意非 csv_dir 目录 ==")
    other = os.path.dirname(csv_dir) or data_root
    r2 = app.fs(path=other)
    print("  path=%r dirs=%d files=%d err=%r"
          % (r2.get("path"), len(r2.get("dirs") or []),
             len(r2.get("files") or []), r2.get("err")))
    ok_all = check("任意目录 ok=True", r2.get("ok") is True) and ok_all
    ok_all = check("路径已规范化",
                   os.path.normcase(r2.get("path") or "")
                   == os.path.normcase(other)) and ok_all

    print("\n== 3) /api/fs mode=roots ==")
    r3 = app.fs(mode="roots")
    print("  dirs=%r err=%r" % ([d.get("path") for d in (r3.get("dirs") or [])][:6],
                                r3.get("err")))
    ok_all = check("roots ok=True 且非空",
                   r3.get("ok") is True and len(r3.get("dirs") or []) > 0) and ok_all
    ok_all = check("每项含 name/path",
                   all("name" in d and "path" in d
                       for d in r3.get("dirs") or [])) and ok_all

    print("\n== 4) 异常入参：一律 ok=False + 中文 err ==")
    for label, kwargs in (("目录不存在", {"path": "Z:\\绝对不存在的目录"}),
                          ("是文件不是目录", {"path": (app.hub.newest_local()
                                                  or os.path.join(_HERE, "x.csv"))}),
                          ("含 ..", {"path": os.path.join(csv_dir, "..", "..")}),
                          ("非法 mode", {"mode": "zzz"})):
        bad = app.fs(**kwargs)
        print("  %-12s ok=%r err=%r" % (label, bad.get("ok"), bad.get("err")))
        ok_all = check("%s -> ok=False" % label, bad.get("ok") is False) and ok_all
        ok_all = check("%s -> err 中文" % label, cn(bad.get("err"))) and ok_all

    print("\n== 5) 旧 /api/files 行为不变（只认 path.csv_dir） ==")
    old = app.files(3)
    same = all(os.path.normcase(os.path.dirname(i["path"]))
               == os.path.normcase(csv_dir) for i in (old.get("items") or []))
    print("  ok=%r count=%d 均在 csv_dir=%r" % (old.get("ok"),
                                                len(old.get("items") or []), same))
    ok_all = check("ok=True 且命中 csv_dir", old.get("ok") is True and same) and ok_all

    print("\n== 6) 真 HTTP 冒烟（临时端口，GET /api/fs） ==")
    httpd = None
    try:
        port = _free_port()
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        httpd.app = app
        t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2})
        t.daemon = True
        t.start()
        code, body = hit(port, "/api/fs?mode=roots")
        print("  GET /api/fs?mode=roots -> HTTP %s %s" % (code, body[:120]))
        ok_all = check("HTTP 200", code == 200) and ok_all
        ok_all = check("JSON 含 ok=true", '"ok": true' in body) and ok_all
        code, body = hit(port, "/api/fs?path=%s" % urllib.parse.quote(
            "Z:\\绝对不存在的目录"))
        print("  GET /api/fs?path=不存在 -> HTTP %s %s" % (code, body[:120]))
        ok_all = check("异常仍 HTTP 200", code == 200) and ok_all
        ok_all = check("异常 ok=false", '"ok": false' in body) and ok_all
    except Exception as e:
        ok_all = check("HTTP 冒烟异常：%s: %s" % (e.__class__.__name__, e), False)
    finally:
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass

    print("\n== 7) 测量历史 /api/runs（独立临时库，不碰现场 measurement.db） ==")
    tmp_db = os.path.join(_HERE, "_selftest_hist.db")
    httpd = None
    try:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(tmp_db + suffix)
            except OSError:
                pass
        happ = App(log=make_log(quiet=True), history_db=tmp_db)
        st = happ.history_store()
        ok_all = check("历史库可用", st is not None,
                       "%r" % (happ.history_db_info(),)) and ok_all
        for i in range(3):
            history_result = type("_HistoryResult", (), {
                "values": {},
                "ok": i != 1,
            })()
            happ._save_history(
                "RID%d" % i, history_result, "local",
                {"source": "local",
                 "path": "C:\\demo\\Example%d.csv" % i},
                100 + i, "F;demo%d" % i,
                product_model="MODEL-%d" % i)
        q = happ.runs_query({})
        print("  total=%r pages=%r stats=%r id0=%r"
              % (q.get("total"), q.get("pages"), q.get("stats"),
                 (q.get("items") or [{}])[0].get("id")))
        ok_all = check("3 条", q.get("total") == 3) and ok_all
        ok_all = check("倒序（最新在前）",
                       (q.get("items") or [{}])[0].get("run_id") == "RID2") and ok_all
        it0 = (q.get("items") or [{}])[0]
        ok_all = check("保存产品型号到 values",
                       (it0.get("values") or {}).get("product_model")
                       == "MODEL-2") and ok_all
        ok_all = check("字段齐全",
                       all(k in it0 for k in ("id", "ts_local", "result", "ok",
                                              "run_id", "source", "path",
                                              "elapsed_ms", "values"))) and ok_all
        ok_all = check("stats ok/ng",
                       q.get("stats") == {"ok": 2, "ng": 1}) and ok_all
        ok_all = check("result=ng 命中 1 条",
                       happ.runs_query({"result": ["ng"]}).get("total") == 1) and ok_all
        ok_all = check("q 命中 1 条",
                       happ.runs_query({"q": ["Example1"]}).get("total") == 1) and ok_all
        ok_all = check("limit=1 分页 pages=3",
                       happ.runs_query({"limit": ["1"]}).get("pages") == 3) and ok_all
        for bad in ({"page": ["x"]}, {"limit": ["-9"]}, {"since": ["junk"]},
                    {"until": ["2026-13-99"]}, {"result": ["??"]}):
            r = happ.runs_query(bad)
            ok_all = check("坏入参 %r 不抛" % (sorted(bad),),
                           isinstance(r.get("total"), int)) and ok_all
        detail_item = happ.run_detail(int(it0["id"]))["item"]
        ok_all = check("detail 命中",
                       detail_item["run_id"] == "RID2") and ok_all
        ok_all = check("detail 产品型号",
                       (detail_item.get("values") or {}).get("product_model")
                       == "MODEL-2") and ok_all
        try:
            happ.run_detail(999999)
            bad404 = False
        except HttpError as e:
            bad404 = (e.code == 404)
        ok_all = check("detail 不存在 -> 404", bad404) and ok_all

        port = _free_port()
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        httpd.app = happ
        t = threading.Thread(target=httpd.serve_forever,
                             kwargs={"poll_interval": 0.2})
        t.daemon = True
        t.start()
        code, body = hit(port, "/api/runs?limit=2")
        print("  GET /api/runs?limit=2 -> HTTP %s %s" % (code, body[:100]))
        ok_all = check("HTTP 200 且 total=3",
                       code == 200 and '"total": 3' in body) and ok_all
        code, body = hit(port, "/api/runs?page=abc&limit=zz")
        ok_all = check("坏 page/limit 仍 200", code == 200) and ok_all
        code, body = hit(port, "/api/runs/%d" % int(it0["id"]))
        ok_all = check("GET /api/runs/<id> 200",
                       code == 200 and '"ok": true' in body) and ok_all
        code, body = hit(port, "/api/runs/abc")
        ok_all = check("GET /api/runs/abc -> 400", code == 400) and ok_all
        code, body = hit(port, "/api/runs/999999")
        ok_all = check("GET /api/runs/999999 -> 404", code == 404) and ok_all
    except Exception as e:
        ok_all = check("历史自检异常：%s: %s" % (e.__class__.__name__, e), False)
    finally:
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(tmp_db + suffix)
            except OSError:
                pass

    print("\n== 8) 通讯调试 /api/comm/*（本机 UDP 回环，不碰现场 PLC） ==")
    httpd = None
    echo_sock = None
    try:
        # 本机起一个"假上位机"：原样回帧。只监听 127.0.0.1，绝不出网卡。
        echo_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        echo_sock.bind(("127.0.0.1", 0))
        echo_sock.settimeout(0.3)
        echo_port = echo_sock.getsockname()[1]
        echo_got = {"n": 0, "data": b""}

        def _echo_loop():
            while True:
                try:
                    buf, peer = echo_sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except Exception:
                    return
                echo_got["n"] += 1
                echo_got["data"] = buf
                try:
                    echo_sock.sendto(buf, peer)
                except Exception:
                    return

        et = threading.Thread(target=_echo_loop)
        et.daemon = True
        et.start()

        cport = _free_port()
        httpd = ThreadingHTTPServer(("127.0.0.1", cport), Handler)
        httpd.app = app
        ct = threading.Thread(target=httpd.serve_forever,
                              kwargs={"poll_interval": 0.2})
        ct.daemon = True
        ct.start()
        ok_all = check("通讯调试可用（self.comm 非 None）",
                       app.comm is not None) and ok_all
        code, body = hit(cport, "/api/state")
        ok_all = check("/api/state 含 comm 摘要",
                       code == 200 and '"comm"' in body) and ok_all

        code, body = post(cport, "/api/comm/clear", {})
        ok_all = check("POST /api/comm/clear -> cleared=true",
                       code == 200 and '"cleared": true' in body) and ok_all

        # O1：页面手动下发的参数帧也必须进收发日志（现场排查第一句话就是
        # 「刚才下发的到底是什么」）。成功与失败各记一条，ok 如实反映解析结果。
        frame_ok = ("K,1;1.6,6,2,0.19,1;300.5,-300.5,0.25;300.5,-300.5,0.25;"
                    "300.5,-300.5,0.25;180.0,-180.0,0.05;1.7,-1.7,0.05;"
                    "29.5,-29.5,0.03;29.5,-29.5,0.03;29.5,-29.5,0.03")
        code, body = post(cport, "/api/param", {"payload": frame_ok})
        d = json.loads(body)
        ok_all = check("/api/param 正常帧返回 ok=true",
                       code == 200 and d.get("ok") is True,
                       "code=%s body=%r" % (code, body[:120])) and ok_all
        code, body = hit(cport, "/api/comm/log?limit=50")
        d = json.loads(body)
        rows_p = [r for r in (d.get("rows") or [])
                  if (r.get("note") or "").startswith("页面下发参数帧")]
        ok_all = check("页面下发帧进了收发日志",
                       len(rows_p) == 1, "n=%d" % (len(rows_p),)) and ok_all
        if rows_p:
            r0 = rows_p[0]
            ok_all = check("页面下发帧记成 out 且正文原样",
                           r0.get("direction") == "out"
                           and r0.get("text") == frame_ok,
                           "%r" % (r0.get("text"),)) and ok_all
            ok_all = check("页面下发帧 bytes/hex 按 utf-8 算",
                           r0.get("bytes") == len(frame_ok.encode("utf-8"))
                           and r0.get("hex") == " ".join(
                               "%02X" % b for b in frame_ok.encode("utf-8")),
                           "bytes=%r hex=%r" % (r0.get("bytes"),
                                                (r0.get("hex") or "")[:32])) and ok_all
        # 解析失败的帧同样留证（ok=False），否则最该看原文的那次恰好没记录
        code, body = post(cport, "/api/comm/clear", {})
        code, body = post(cport, "/api/param", {"payload": "K,1;abc"})
        d = json.loads(body)
        ok_all = check("/api/param 坏帧返回 ok=false",
                       code == 200 and d.get("ok") is False) and ok_all
        code, body = hit(cport, "/api/comm/log?limit=50")
        d = json.loads(body)
        rows_b = [r for r in (d.get("rows") or [])
                  if (r.get("note") or "").startswith("页面下发参数帧")]
        ok_all = check("解析失败的下发帧也留证（ok=false）",
                       len(rows_b) == 1 and rows_b[0].get("ok") is False,
                       "n=%d" % (len(rows_b),)) and ok_all

        # 空正文：必须 ok=false + 中文 err，且不打扰对端
        code, body = post(cport, "/api/comm/send", {"payload": ""})
        d = json.loads(body)
        ok_all = check("空正文 -> ok=false",
                       code == 200 and d.get("ok") is False) and ok_all
        ok_all = check("空正文 err 是中文",
                       cn(d.get("err") or "")) and ok_all

        # 正常帧：打到本机假上位机，应当拿到原样回帧。
        # 显式传 transport=udp：下面这个假对端是 UDP 回环，默认 transport 会跟着
        # target 走（sensor→tcp），所以这里必须写清楚协议，否则测的就不是这条路径。
        code, body = post(cport, "/api/comm/send", {
            "payload": "K,1;120102", "target": "sensor",
            "host": "127.0.0.1", "port": echo_port,
            "transport": "udp", "wrap": True, "wait_ms": 800})
        d = json.loads(body)
        print("  POST /api/comm/send -> ok=%r bytes=%r addr=%r reply=%r"
              % (d.get("ok"), d.get("bytes"), d.get("addr"),
                 bool(d.get("reply"))))
        ok_all = check("发送 ok=true", code == 200 and d.get("ok") is True) and ok_all
        ok_all = check("契约字段齐全",
                       set(["ok", "err", "target", "addr", "transport", "wrap",
                            "bytes", "hex", "text", "sent", "reply",
                            "waited_ms", "elapsed_ms"]).issubset(set(d))) and ok_all
        ok_all = check("对端真收到 1 帧", echo_got["n"] == 1,
                       "n=%r" % (echo_got["n"],)) and ok_all
        ok_all = check("回帧被记录（reply 非 None）",
                       isinstance(d.get("reply"), dict)) and ok_all
        ok_all = check("hex 与发出字节一致",
                       d.get("hex") == luowen_comm.hex_text(echo_got["data"])) and ok_all
        ok_all = check("v1 帧可被本仓库解析回原文",
                       luowen_proto is not None
                       and (luowen_proto.parse(echo_got["data"]).payload
                            == "K,1;120102")) and ok_all

        # 裸文本（wrap=False）：现场调试偶尔要发不带帧头的内容
        code, body = post(cport, "/api/comm/send", {
            "payload": "F,+70434,1030,", "target": "plc",
            "host": "127.0.0.1", "port": echo_port,
            "wrap": False, "wait_ms": 800, "receive": False})
        d = json.loads(body)
        ok_all = check("裸文本 ok=true 且 wrap=false",
                       d.get("ok") is True and d.get("wrap") is False) and ok_all
        ok_all = check("裸文本字节数=正文长度",
                       d.get("bytes") == len("F,+70434,1030,")) and ok_all
        ok_all = check("receive=false 不等回帧",
                       d.get("reply") is None) and ok_all

        # 默认传输方式必须跟着目标走：上位机是 C10/C11 TCP，PLC 是 UDP。
        # 前端不传 transport 时若一律按 UDP 发，选上位机必然空等 —— 这条钉住它。
        code, body = post(cport, "/api/comm/send", {
            "payload": "K,1;120102", "target": "sensor",
            "host": "127.0.0.1", "port": echo_port,
            "wrap": True, "receive": False})
        d = json.loads(body)
        ok_all = check("target=sensor 默认 transport=tcp",
                       d.get("transport") == "tcp") and ok_all
        code, body = post(cport, "/api/comm/send", {
            "payload": "F,+70434,1030,", "target": "plc",
            "host": "127.0.0.1", "port": echo_port,
            "wrap": False, "receive": False})
        d = json.loads(body)
        ok_all = check("target=plc 默认 transport=udp",
                       d.get("transport") == "udp") and ok_all

        code, body = hit(cport, "/api/comm/log?limit=50")
        d = json.loads(body)
        rows = d.get("rows") or []
        print("  GET /api/comm/log -> rows=%d summary=%r"
              % (len(rows), d.get("summary")))
        ok_all = check("日志 ok=true 且有行",
                       code == 200 and d.get("ok") is True
                       and len(rows) >= 3) and ok_all
        ok_all = check("行字段齐全",
                       all(k in rows[0] for k in ("seq", "at_text", "direction",
                                                  "addr", "bytes", "hex", "text",
                                                  "v1", "note", "ok"))) and ok_all
        ok_all = check("最新在前（seq 递减）",
                       rows[0].get("seq", 0) > rows[-1].get("seq", 0)) and ok_all
        ok_all = check("含 out/in 两个方向",
                       set(r.get("direction") for r in rows) >= set(["out", "in"])) and ok_all

        code, body = post(cport, "/api/comm/clear", {})
        code, body = hit(cport, "/api/comm/log")
        d = json.loads(body)
        ok_all = check("clear 后日志为空",
                       len(d.get("rows") or []) == 0) and ok_all

        # 前端 t5 面板写死了这两条路由，必须真能通到（404 就说明没接线）。
        # 这里不求连上真上位机：把客户端桩成 None（等价 dzdc.enabled=0），
        # 只验「路由通了、字段齐了、失败原因说人话」，别在自检里等 5s 超时。
        orig_ensure_http = app._ensure_dzdc
        app._ensure_dzdc = lambda cfg=None: None
        try:
            code, body = post(cport, "/api/dzdc/query", {"prod_no": "1001"})
            d = json.loads(body) if body else {}
            ok_all = check("POST /api/dzdc/query 已接线",
                           code == 200 and set(["ok", "err", "prod_no",
                                                "raw_request", "raw_response",
                                                "parsed"]).issubset(set(d)),
                           "code=%s body=%r" % (code, body[:120])) and ok_all
            ok_all = check("dzdc/query 关闭时给出中文原因",
                           d.get("ok") is False and "已关闭" in str(d.get("err") or ""),
                           "%r" % (d.get("err"),)) and ok_all
            code, body = post(cport, "/api/dzdc/upload", {"run_id": "no-such-run"})
            d = json.loads(body) if body else {}
            ok_all = check("POST /api/dzdc/upload 已接线",
                           code == 200 and d.get("ok") is False
                           and "找不到测量记录" in str(d.get("err") or ""),
                           "code=%s body=%r" % (code, body[:120])) and ok_all
        finally:
            app._ensure_dzdc = orig_ensure_http

        # 探活口径：上位机走 DZDC 的 C10/C11 TCP（文案要报 TCP + DZDC），
        # PLC 走 UDP 19966（文案要标明 UDP 且说明是近似判断）。
        targets = app.hub.probe(3.0).get("targets") or []
        names = [t.get("name") for t in targets]
        print("  probe targets=%r" % (names,))
        ok_all = check("探活仍有 4 个目标",
                       set(names) == set(["udp_bind", "sensor", "plc", "http"])) and ok_all
        sens = [t for t in targets if t.get("name") == "sensor"]
        ok_all = check("sensor 走 TCP(C10/C11) 文案",
                       bool(sens) and all(("TCP" in (t.get("detail") or "")
                                           or "C10" in (t.get("detail") or ""))
                                          for t in sens)) and ok_all
        plcs = [t for t in targets if t.get("name") == "plc"]
        ok_all = check("plc 走 UDP 文案且标明近似",
                       bool(plcs) and all(("UDP" in (t.get("detail") or ""))
                                          for t in plcs)) and ok_all
    except Exception as e:
        ok_all = check("通讯调试自检异常：%s: %s" % (e.__class__.__name__, e),
                       False) and ok_all
    finally:
        if echo_sock is not None:
            try:
                echo_sock.close()
            except Exception:
                pass
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass

    print("\n== 9) 上位机 C10/C11（本机假上位机，不碰现场 DZDC） ==")
    server = None
    if luowen_dzdc is None:
        print("  （跳过：luowen_dzdc 导入失败）")
    else:
        try:
            # 现场上位机只在真实现场跑；这里起一个只监听 127.0.0.1 的假对端，
            # 按请求前缀回 C10 参数帧或 ##C11;OK;@#$，把整条短连接走通。
            c10_fixture = ("##C10;1001;1.6,6,2,0.19,1;批次A;"
                           "300.5,-300.5,0.25;300.5,-300.5,0.25;"
                           "300.5,-300.5,0.25;180.0,-180.0,0.05;"
                           "1.7,-1.7,0.05;29.5,-29.5,0.03;"
                           "29.5,-29.5,0.03;29.5,-29.5,0.03;@#$")
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("127.0.0.1", 0))
            server.listen(4)
            server.settimeout(5.0)
            fake_port = int(server.getsockname()[1])
            seen = {"reqs": []}

            def _fake_dzdc():
                # 上位机是「一条命令一个短连接」，所以按连接数循环，而不是一个
                # 长连接反复读——这与 DzdcClient._transact 的行为一致。
                for _i in range(6):
                    try:
                        conn, _peer = server.accept()
                    except Exception:
                        return
                    try:
                        conn.settimeout(3.0)
                        data = conn.recv(4096).decode("utf-8", "replace")
                        seen["reqs"].append(data)
                        if data.startswith("##C10"):
                            conn.sendall(c10_fixture.encode("utf-8"))
                        else:
                            conn.sendall(b"##C11;OK;@#$")
                    except Exception:
                        pass
                    finally:
                        try:
                            conn.close()
                        except Exception:
                            pass

            ft = threading.Thread(target=_fake_dzdc)
            ft.daemon = True
            ft.start()

            fake = luowen_dzdc.DzdcClient("127.0.0.1", fake_port, timeout=3.0,
                                          logger=app.log)
            q = app.dzdc_query(prod_no="1001", client=fake)
            ok_all = check("C10 取参数 ok=true", q.get("ok") is True,
                           "%r" % (q.get("err"),)) and ok_all
            ok_all = check("取参数带回原始回帧",
                           "##C10" in (q.get("raw") or "")) and ok_all
            ok_all = check("C10 八组窗口解析齐全",
                           q.get("parsed") is not None
                           and len(q["parsed"].windows) == 8) and ok_all
            ok_all = check("假上位机收到的是 C10 请求",
                           any(r == "##C10;1001;@#$" for r in seen["reqs"]),
                           "%r" % (seen["reqs"][:1],)) and ok_all

            # 失败路径：端口不通必须 ok=false + 中文原因，且绝不抛异常
            dead = luowen_dzdc.DzdcClient("127.0.0.1", 1, timeout=0.5,
                                          logger=app.log)
            q2 = app.dzdc_query(prod_no="1001", client=dead)
            ok_all = check("C10 连不上 -> ok=false 不抛异常",
                           q2.get("ok") is False) and ok_all
            ok_all = check("C10 连不上 -> 中文原因",
                           cn(q2.get("err") or ""), "%r" % (q2.get("err"),)) and ok_all

            up = app.dzdc_upload([1.0] * 8, "", client=fake)
            ok_all = check("C11 回结果 ok=true", up.get("ok") is True,
                           "%r" % (up.get("err"),)) and ok_all
            ok_all = check("C11 回 OK", up.get("code") == "OK") and ok_all
            up2 = app.dzdc_upload([1.0] * 8, "", client=dead)
            ok_all = check("C11 连不上 -> ok=false 且中文",
                           up2.get("ok") is False
                           and cn(up2.get("err") or "")) and ok_all

            # C10 拿到的参数要能直接进快照，并且来源标记分得清
            okp, _snap, _miss = app.param_hub.accept_parse(q["parsed"],
                                                           source="dzdc", seq=1)
            ok_all = check("accept_parse 落快照", okp is True) and ok_all
            eff = app.effective_params()
            ok_all = check("source 老口径仍是 udp（前端契约不变）",
                           eff.get("source") == "udp",
                           "%r" % (eff.get("source"),)) and ok_all
            ok_all = check("source_kind 标出 dzdc",
                           eff.get("source_kind") == "dzdc",
                           "%r" % (eff.get("source_kind"),)) and ok_all
            ok_all = check("参数来源文案点明 C10",
                           "C10" in app._src_text(eff)) and ok_all
            # F3：中文文案要能直接从 /api/state 拿到，前端不该自己再拼三目
            ok_all = check("effective_params 带 source_text",
                           "C10" in str(eff.get("source_text") or ""),
                           "%r" % (eff.get("source_text"),)) and ok_all
            view = app.effective_params_view()
            ok_all = check("effective_params_view 带 source_text",
                           view.get("source_text") == eff.get("source_text"),
                           "%r" % (view.get("source_text"),)) and ok_all
            ok_all = check("source/source_kind 仍保留（向后兼容）",
                           view.get("source") == "udp"
                           and view.get("source_kind") == "dzdc") and ok_all

            # 手动「查询并应用」：C10 查到的参数必须直接进快照参与计算（m16297），
            # 查不到则退回界面保存值 —— 这里两条路径都钉住。
            orig_ensure_api = app._ensure_dzdc
            try:
                app.param_hub.clear()
                app._ensure_dzdc = lambda cfg=None: fake
                qap = app.dzdc_query_api({"prod_no": "1001"})
                ok_all = check("dzdc_query_api 成功时 applied=True",
                               qap.get("applied") is True,
                               "%r" % (qap.get("applied_warn"),)) and ok_all
                ok_all = check("dzdc_query_api 把 C10 参数写成计算口径",
                               qap.get("params_source") == "C10"
                               and app.effective_params().get("source_kind") == "dzdc",
                               "%r" % (app.effective_params().get("source_kind"),)) and ok_all
                ok_all = check("dzdc_query_api 回带生效摘要（含 C10 文案）",
                               "C10" in str((qap.get("effective") or {}).get("source_text") or ""),
                               "%r" % (qap.get("effective"),)) and ok_all
                app._ensure_dzdc = lambda cfg=None: dead
                qap2 = app.dzdc_query_api({"prod_no": "1001"})
                ok_all = check("dzdc_query_api 失败时 applied=False 且中文原因",
                               qap2.get("applied") is False
                               and cn(qap2.get("applied_warn") or ""),
                               "%r" % (qap2.get("applied_warn"),)) and ok_all
                eff2 = app.effective_params()
                ok_all = check("C10 失败退回界面保存值（快照已清）",
                               eff2.get("source") == "page"
                               and eff2.get("source_kind") == "page",
                               "%r/%r" % (eff2.get("source"), eff2.get("source_kind"))) and ok_all
            finally:
                app._ensure_dzdc = orig_ensure_api

            cp = app.comm_protocol()
            ok_all = check("comm_protocol 字段齐全",
                           set(["enabled", "protocol", "transport", "prod_no",
                                "host", "port", "addr", "timeout_s",
                                "last_query", "last_upload",
                                "last_error"]).issubset(set(cp))) and ok_all
            ok_all = check("协议名含 C10 与 C11",
                           "C10" in cp.get("protocol", "")
                           and "C11" in cp.get("protocol", "")) and ok_all
            ok_all = check("transport=tcp", cp.get("transport") == "tcp") and ok_all
            ok_all = check("最近一次取参数有记录",
                           isinstance(cp.get("last_query"), dict)) and ok_all
            ok_all = check("最近一次回结果有记录",
                           isinstance(cp.get("last_upload"), dict)) and ok_all

            # 产品编号同源：没收到 PLC 触发帧时回退手动值；收到之后 PLC 的值优先，
            # 且 comm_prod / comm_protocol / state 三处看到的是同一个编号。
            manual_no = app.comm_prod_no()
            saved_plc = dict(app._plc_prod or {})
            try:
                app._plc_prod = {"no": "", "at": 0.0, "at_text": "", "addr": ""}
                no0, src0 = app.effective_prod_no()
                ok_all = check("未收到 PLC 编号时回退手动值",
                               no0 == manual_no and src0 == "manual",
                               "%r/%r" % (no0, src0)) and ok_all
                view0 = app.comm_prod_view()
                ok_all = check("comm_prod 手动来源文案中文",
                               view0.get("source_text") == "参数设置页手动填写"
                               and view0.get("source") == "manual",
                               "%r" % (view0,)) and ok_all
                no1, src1 = app.effective_prod_no("1030")
                app.note_plc_prod_no("1030", "127.0.0.1:9")
                no2, src2 = app.effective_prod_no()
                ok_all = check("PLC 触发帧编号优先于手动值",
                               no1 == "1030" and src1 == "plc"
                               and no2 == "1030" and src2 == "plc",
                               "%r/%r %r/%r" % (no1, src1, no2, src2)) and ok_all
                view1 = app.comm_prod_view()
                ok_all = check("comm_prod 显示 PLC 下发的编号与时间",
                               view1.get("value") == "1030"
                               and "1030" in (view1.get("source_text") or "")
                               and view1.get("plc_raw") == "1030"
                               and str(view1.get("at_text") or "") != "",
                               "%r" % (view1,)) and ok_all
                cp2 = app.comm_protocol()
                ok_all = check("comm_protocol 的 prod_no 与 effective_prod_no 同源",
                               cp2.get("prod_no") == "1030"
                               and cp2.get("prod_no_source") == "plc") and ok_all
                ok_all = check("state 里带 comm_prod",
                               (app.state().get("comm_prod") or {}).get("value")
                               == "1030") and ok_all
            finally:
                app._plc_prod = saved_plc

            # 收发必须落进「通讯调试」日志，否则现场没法抓原始帧
            rows2 = app.comm.recent(80) if app.comm is not None else []
            notes = [r.get("note") or "" for r in rows2]
            ok_all = check("日志里有 C10 收发",
                           any("C10" in n for n in notes)) and ok_all
            ok_all = check("日志里有 C11 收发",
                           any("C11" in n for n in notes)) and ok_all
            ok_all = check("日志里 C10 请求原文可见",
                           any(r.get("text") == "##C10;1001;@#$" for r in rows2)) and ok_all

            # 触发链路：measure() 里不能再回一次 C11（否则上位机每触发一次收两帧）。
            # 这里把 measure 换成桩（真正的测量另有 1)~7) 组覆盖），只看它被怎么调用、
            # 以及 C11 到底发了几次；C10/C11 都打到本机假上位机。
            app.comm.clear()
            calls = {"n": 0, "body": None}
            orig_measure = app.measure
            orig_ensure = app._ensure_dzdc

            def _stub_measure(body):
                calls["n"] += 1
                calls["body"] = dict(body)
                # F4：真值必须是真实量级的 dict（键名同 luowen_measure），
                # 空 values 会掩盖「dict 被当成 list 取键名」这类契约错位。
                return {"ok": True, "err": None, "run_id": "selftest-trigger",
                        "payload": "E,1;1,1,1,1,1,1,1,1;1,2,3,4,5,6,7,8",
                        "values": {"luo_di_gao": 99.914, "luo_ding_gao": 101.8491,
                                   "luo_zhong_gao_reported": 100.9675,
                                   "luo_gao_cha": 0.9675, "luo_jianju": 2.0208,
                                   "jiajiao1": 31.83, "jiajiao2": 33.287,
                                   "jiajiao3": 31.206},
                        "elapsed_ms": 0.0, "warnings": []}

            # 触发链路的 C10/C11 都走 _ensure_dzdc() 现取客户端，这里把它固定到
            # 假上位机上（跑完恢复），免得自检去连现场 7122。
            app._ensure_dzdc = lambda cfg=None: fake
            app.measure = _stub_measure
            try:
                app._trigger_busy = False
                app._on_udp_trigger(1.6, "1001", ("127.0.0.1", 9))
            finally:
                app.measure = orig_measure
                app._ensure_dzdc = orig_ensure
            trig = app._trigger_last or {}
            ok_all = check("触发链路调用了测量",
                           calls["n"] == 1) and ok_all
            ok_all = check("触发链路让 measure 别再回 C11（no_upload）",
                           (calls["body"] or {}).get("no_upload") is True,
                           "%r" % (calls["body"],)) and ok_all
            ok_all = check("触发链路用 C10 参数（params_source=C10）",
                           trig.get("params_source") == "C10",
                           "%r" % (trig.get("params_source"),)) and ok_all
            ok_all = check("触发链路把已查好的参数交给 measure（不重复查 C10）",
                           (calls["body"] or {}).get("params_prepared") is True
                           and (calls["body"] or {}).get("prod_no") == "1001",
                           "%r" % (calls["body"],)) and ok_all
            rows3 = app.comm.recent(80) if app.comm is not None else []
            c11_out = [r for r in rows3 if "C11" in (r.get("note") or "")
                       and r.get("direction") == "out"]
            ok_all = check("触发链路只回一帧 C11（不重复上传）",
                           len(c11_out) == 1,
                           "n=%d" % (len(c11_out),)) and ok_all
            # F4 回归：触发路径的 8 个值必须按协议顺序（大→中→小…）发出去，
            # 不能再是 0.0000。空 values 的桩会掩盖这个错位，所以桩里给了真值。
            trig_frame = str((c11_out[0] if c11_out else {}).get("text") or "")
            trig_nums = [x for x in trig_frame.split(";") if x != ""][2:10]
            ok_all = check("触发链路 C11 的 8 个值是真实测量值（全 0 即 F4 复现）",
                           len(trig_nums) == 8
                           and [float(x) for x in trig_nums] == [
                               101.8491, 100.9675, 99.914, 0.9675,
                               2.0208, 31.83, 33.287, 31.206],
                           "%r" % (trig_nums,)) and ok_all
            ok_all = check("触发链路记下回传结果",
                           trig.get("upload_ok") is True,
                           "%r" % (trig.get("upload_err"),)) and ok_all
            ok_all = check("触发链路把测量结果回给发送方",
                           str(trig.get("payload") or "").startswith("E,"),
                           "%r" % (trig.get("payload"),)) and ok_all
            # 编号同源：同一件工件在 C10 请求帧与 C11 上传帧里的编号必须逐字符相同，
            # 否则上位机按编号配对时会认成两件不同的工件。
            c10_out = [r for r in rows3 if "C10" in (r.get("note") or "")
                       and r.get("direction") == "out"]
            c10_frame = str((c10_out[0] if c10_out else {}).get("text") or "")
            c10_no = (c10_frame.split(";")[1] if c10_frame.startswith("##C10;")
                      else "")
            c11_no = (trig_frame.split(";")[1]
                      if trig_frame.startswith("##C11;") else "")
            ok_all = check("C10 请求帧与 C11 上传帧的产品编号逐字符相同",
                           bool(c10_no) and c10_no == c11_no
                           and c10_no == str(trig.get("prod_no") or ""),
                           "C10=%r C11=%r" % (c10_no, c11_no)) and ok_all

            # CSV 副本命名：产品编号 + 时间 + 判定（t4）。用临时目录做真实复制，
            # 只碰 tmp，不碰 path.csv_dir。
            if luowen_archive is not None:
                import shutil as _shutil
                import tempfile as _tempfile
                ok_all = check("csv_name 用编号+判定+时间命名",
                               luowen_archive.csv_name(
                                   "2026_12_07_19_21_11", "1030", "NG")
                               == "XY_Data_1030_NG_2026_12_07_19_21_11.csv",
                               luowen_archive.csv_name(
                                   "2026_12_07_19_21_11", "1030", "NG")) and ok_all
                ok_all = check("csv_name 缺编号/判定时用 NA 占位",
                               luowen_archive.csv_name("S", "", "")
                               == "XY_Data_NA_NA_S.csv",
                               luowen_archive.csv_name("S", "", "")) and ok_all
                ok_all = check("plot_name 与 csv_name 同顺序（编号+判定+时间）",
                               luowen_archive.plot_name(
                                   "2026_12_07_19_21_11", "1030", "NG")
                               == "PLOT_Data_1030_NG_2026_12_07_19_21_11.jpg"
                               and luowen_archive.plot_name("S", "", "")
                               == "PLOT_Data_NA_NA_S.jpg",
                               luowen_archive.plot_name(
                                   "2026_12_07_19_21_11", "1030", "NG")) and ok_all
                ok_all = check("safe_name 压掉文件名非法字符",
                               luowen_archive.safe_name('A/B:C*D?E"F<G>H|I')
                               == "A_B_C_D_E_F_G_H_I"
                               and luowen_archive.safe_name("   ") == "NA",
                               luowen_archive.safe_name('A/B:C*D?E"F<G>H|I')) and ok_all

                class _LwStub(object):
                    def __init__(self, v):
                        self.OKNG_All = v
                ok_all = check("result_text 按 lw.OKNG_All 给出 OK/NG/空",
                               luowen_archive.result_text(_LwStub(1)) == "OK"
                               and luowen_archive.result_text(_LwStub(0)) == "NG"
                               and luowen_archive.result_text(None) == "") and ok_all
                tdir = _tempfile.mkdtemp(prefix="lw_csvname_")
                try:
                    src = os.path.join(tdir, "src.csv")
                    with open(src, "w") as f:
                        f.write("a,b\n1,2\n")
                    out_dir = os.path.join(tdir, "out")
                    dst = luowen_archive.archive_csv(
                        src, out_dir, prod_no="1030", result="OK")
                    ok_all = check("archive_csv 落盘文件名含编号与判定",
                                   os.path.basename(dst).startswith(
                                       "XY_Data_1030_OK_")
                                   and os.path.isfile(dst),
                                   os.path.basename(dst or "")) and ok_all
                finally:
                    try:
                        _shutil.rmtree(tdir, ignore_errors=True)
                    except Exception:
                        pass
            app._ensure_dzdc = lambda cfg=None: fake
            try:
                qa = app.dzdc_query_api({"prod_no": "1001"})
                ua = app.dzdc_upload_api({})
            finally:
                app._ensure_dzdc = orig_ensure
            need = set(["ok", "err", "prod_no", "raw_request", "raw_response",
                        "parsed"])
            ok_all = check("dzdc/query 返回体字段齐全",
                           need.issubset(set(qa))) and ok_all
            ok_all = check("dzdc/upload 返回体字段齐全",
                           need.issubset(set(ua)),
                           "%r" % (sorted(ua),)) and ok_all
            ok_all = check("dzdc/query 带原始请求原文",
                           qa.get("raw_request") == "##C10;1001;@#$",
                           "%r" % (qa.get("raw_request"),)) and ok_all
            ok_all = check("dzdc/query 带原始回帧",
                           "##C10" in str(qa.get("raw_response") or "")) and ok_all
            ok_all = check("dzdc/query parsed 已转成可序列化结构",
                           isinstance(qa.get("parsed"), dict)
                           and bool(qa["parsed"].get("windows"))) and ok_all
            lq = (app.comm_protocol().get("last_query") or {})
            ok_all = check("last_query 有 at_text/detail/raw_*",
                           set(["at_text", "detail", "raw_request",
                                "raw_response"]).issubset(set(lq)),
                           "%r" % (sorted(lq),)) and ok_all
            ok_all = check("dzdc/upload 找不到测量记录时明确失败",
                           app.dzdc_upload_api({"run_id": "no-such-run"}).get("ok") is False) and ok_all
        except Exception as e:
            ok_all = check("C10/C11 自检异常：%s: %s"
                           % (e.__class__.__name__, e), False) and ok_all
        finally:
            if server is not None:
                try:
                    server.close()
                except Exception:
                    pass

    print("\n== 10) 首页轮询 /api/status（轻量，<2KB） ==")
    lite_srv = None
    try:
        lport = _free_port()
        lite_srv = ThreadingHTTPServer(("127.0.0.1", lport), Handler)
        lite_srv.app = app
        lt = threading.Thread(target=lite_srv.serve_forever,
                              kwargs={"poll_interval": 0.2})
        lt.daemon = True
        lt.start()
        code, body = hit(lport, "/api/status")
        raw = body.encode("utf-8")       # 中文按 UTF-8 3 字节计，不按 len(str)
        print("  GET /api/status -> HTTP %s，%d 字节" % (code, len(raw)))
        ok_all = check("/api/status -> 200", code == 200, "%r" % (code,)) and ok_all
        ok_all = check("体积 <2KB（中文按 3 字节算）", len(raw) < 2048,
                       "%d 字节" % (len(raw),)) and ok_all
        try:
            lite = json.loads(body)
        except ValueError:
            lite = {}
        need = set(["ok", "mode", "mode_label", "uptime_s", "started_at",
                    "python", "plots_available", "engine_stats",
                    "effective_params", "param_channel", "last_run_summary",
                    "dzdc"])
        ok_all = check("顶层字段齐全", need.issubset(set(lite)),
                       "%r" % (sorted(lite),)) and ok_all
        ok_all = check("engine_stats 只有 calls/ok/fail",
                       set(lite.get("engine_stats") or {})
                       == set(["calls", "ok", "fail"]),
                       "%r" % (sorted(lite.get("engine_stats") or {}),)) and ok_all
        eff = lite.get("effective_params") or {}
        ok_all = check("effective_params 摘要字段齐全",
                       set(["algo", "tanZhen", "source", "source_text",
                            "missing"]).issubset(set(eff)),
                       "%r" % (sorted(eff),)) and ok_all
        ok_all = check("effective_params.missing 是数量（int）",
                       isinstance(eff.get("missing"), int),
                       "%r" % (eff.get("missing"),)) and ok_all
        ok_all = check("effective_params.algo 只含摘要键",
                       set(eff.get("algo") or {}).issubset(
                           set(["jianju", "cutD", "numL", "ratio", "LeiXin",
                                "tanZhen"])),
                       "%r" % (sorted(eff.get("algo") or {}),)) and ok_all
        pc = lite.get("param_channel") or {}
        ok_all = check("param_channel 摘要字段齐全",
                       set(["bound", "bind", "trigger_count", "param_count",
                            "reject_count", "last_frame_at"]).issubset(set(pc)),
                       "%r" % (sorted(pc),)) and ok_all
        dz = lite.get("dzdc") or {}
        ok_all = check("dzdc 含 host/port/prod_no/enabled",
                       set(["host", "port", "prod_no", "enabled"]).issubset(set(dz)),
                       "%r" % (sorted(dz),)) and ok_all
        ok_all = check("dzdc.prod_no 非空（首页要显示产品编号）",
                       str(dz.get("prod_no") or "") != "") and ok_all
        # 轮询体绝不能混进大字段：命中任意一个都说明又有人往轻量接口里塞东西了
        banned = set(["schema", "files", "history", "runs", "plots",
                      "describe", "settings", "targets"])
        ok_all = check("不含 schema/files/history/runs/plots 等大字段",
                       not (banned & set(lite)),
                       "%r" % (sorted(banned & set(lite)),)) and ok_all
    except Exception as e:
        ok_all = check("/api/status 自检异常：%s: %s"
                       % (e.__class__.__name__, e), False) and ok_all
    finally:
        if lite_srv is not None:
            try:
                lite_srv.shutdown()
                lite_srv.server_close()
            except Exception:
                pass

    # 降级路径：监听未绑定、上位机未启用、无历史、没测过。现场这三种情况
    # 同时出现很常见（刚开机），接口必须照常 200 且字段齐全，不能抛异常。
    print("\n== 11) /api/status 降级路径（未绑定 / 未启用 / 无历史） ==")
    try:
        bare = App(log=make_log(quiet=True))
        bare.param_listener = None
        bare.last_run = None
        bare._ensure_dzdc = lambda cfg=None: None
        try:
            bare.param_hub.clear()
        except Exception:
            pass
        bare.comm = None
        d = bare.status_lite()
        ok_all = check("降级时 status_lite 不抛异常且 ok=True",
                       d.get("ok") is True) and ok_all
        ok_all = check("降级时 param_channel.bound=False",
                       (d.get("param_channel") or {}).get("bound") is False,
                       "%r" % ((d.get("param_channel") or {}).get("bound"),)) and ok_all
        ok_all = check("降级时 dzdc.enabled=False",
                       (d.get("dzdc") or {}).get("enabled") is False) and ok_all
        ok_all = check("降级时 last_run_summary=None",
                       d.get("last_run_summary") is None) and ok_all
        ok_all = check("降级时 effective_params 结构完整",
                       set(["algo", "tanZhen", "source", "source_text",
                            "missing"]).issubset(
                           set(d.get("effective_params") or {}))) and ok_all
        dbytes = json.dumps(_jsonable(d), ensure_ascii=False).encode("utf-8")
        ok_all = check("降级时体积仍 <2KB", len(dbytes) < 2048,
                       "%d 字节" % (len(dbytes),)) and ok_all
    except Exception as e:
        ok_all = check("降级路径异常：%s: %s"
                       % (e.__class__.__name__, e), False) and ok_all

    # t5：取数失败也必须回 NG 报文（否则 PLC 只能等超时，一件工件卡住整条
    # 线），但 err 必须非空——界面要显示红色「测量失败」并给出真实原因，不能
    # 变成 yellow「判定 NG」，否则现场会把「文件没到」当成「工件不合格」。
    print("\n== 12) 取数失败也回 NG 报文（err 仍非空、不归档） ==")
    try:
        import tempfile as _tf
        bare2 = App(log=make_log(quiet=True))
        bare2.param_listener = None
        miss = os.path.join(_tf.gettempdir(), "lw_no_such_file_%d.csv"
                            % (os.getpid(),))
        r5 = bare2.measure({"mode": "local", "local_path": miss})
        print("  measure(文件不存在) -> ok=%r payload=%r err=%r fetch_failed=%r"
              % (r5.get("ok"), r5.get("payload"), r5.get("err"),
                 r5.get("fetch_failed")))
        ok_all = check("取数失败 payload 与引擎异常分支逐字符一致",
                       r5.get("payload") == NG_PAYLOAD
                       and r5.get("payload") ==
                       "E,0;0,0,0,0,0,0,0,0;0,0,0,0,0,0,0,0",
                       "%r" % (r5.get("payload"),)) and ok_all
        ok_all = check("取数失败 ok=False 且 err 非空（仍是失败不是判定 NG）",
                       r5.get("ok") is False
                       and bool(str(r5.get("err") or "").strip()),
                       "%r" % (r5.get("err"),)) and ok_all
        ok_all = check("取数失败带 fetch_failed 标记",
                       r5.get("fetch_failed") is True) and ok_all
        ok_all = check("取数失败不产生 run_id（不归档、不进历史）",
                       r5.get("run_id") is None) and ok_all

        # UDP 触发链路：measure 返回失败报文 → 触发回调必须把该报文回给发帧方，
        # 且 _trigger_last 能区分「失败回退」与「正常 NG」。
        orig_measure2 = bare2.measure
        try:
            bare2._ensure_dzdc = lambda cfg=None: None
            bare2.measure = lambda body: dict(r5, values={})
            bare2._trigger_busy = False
            replied = bare2._on_udp_trigger(1.6, "", ("127.0.0.1", 9))
        finally:
            bare2.measure = orig_measure2
        trig2 = bare2._trigger_last or {}
        print("  触发回帧=%r fetch_failed=%r" % (replied, trig2.get("fetch_failed")))
        ok_all = check("取数失败时触发链路仍回帧（不是 None、不是空串）",
                       replied == NG_PAYLOAD, "%r" % (replied,)) and ok_all
        ok_all = check("触发结果里 fetch_failed=True 可供日志/界面区分",
                       trig2.get("fetch_failed") is True,
                       "%r" % (trig2.get("fetch_failed"),)) and ok_all
        ok_all = check("触发结果 err 非空", bool(str(trig2.get("err") or "").strip()),
                       "%r" % (trig2.get("err"),)) and ok_all
    except Exception as e:
        ok_all = check("取数失败回 NG 自检异常：%s: %s"
                       % (e.__class__.__name__, e), False) and ok_all

    print("\n== 13) 手动点击开始测算：先按产品编号查 C10 并应用到本次 ==")
    m_app = None
    m_srv = None
    m_db = os.path.join(_HERE, "_selftest_measure_c10.db")
    try:
        import tempfile as _tf13
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(m_db + suffix)
            except OSError:
                pass
        c10_text = ("##C10;1001;1.6,6,2,0.19,1;批次A;"
                    "300.5,-300.5,0.25;300.5,-300.5,0.25;"
                    "300.5,-300.5,0.25;180.0,-180.0,0.05;"
                    "1.7,-1.7,0.05;29.5,-29.5,0.03;"
                    "29.5,-29.5,0.03;29.5,-29.5,0.03;@#$")
        seen_m = {"reqs": []}
        m_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        m_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        m_srv.bind(("127.0.0.1", 0))
        m_srv.listen(4)
        m_srv.settimeout(5.0)
        m_port = int(m_srv.getsockname()[1])
        def _fake_m():
            for _i in range(4):
                try:
                    conn, _peer = m_srv.accept()
                except Exception:
                    return
                try:
                    conn.settimeout(3.0)
                    data = conn.recv(4096).decode("utf-8", "replace")
                    seen_m["reqs"].append(data)
                    conn.sendall((c10_text if data.startswith("##C10")
                                  else "##C11;OK;@#$").encode("utf-8"))
                except Exception:
                    pass
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass
        mt = threading.Thread(target=_fake_m)
        mt.daemon = True
        mt.start()
        fake_m = luowen_dzdc.DzdcClient("127.0.0.1", m_port, timeout=2.0,
                                        logger=app.log)
        m_app = App(log=make_log(quiet=True), history_db=m_db)
        m_app.param_listener = None
        m_app._plc_prod = {"no": "1030", "at": 0.0, "at_text": "",
                           "addr": "test"}
        m_app._ensure_dzdc = lambda cfg=None: fake_m
        m_app.hub.resolve = lambda mode, local_path: {
            "ok": True, "x": [0.0, 1.0], "y": [0.0, 1.0],
            "info": {"source": "selftest", "path": "selftest.csv"}}
        m_app._render_images = lambda result: ([], {})
        m_app.archive_measure = lambda *a, **k: {
            "ok": True, "csv": "", "plot": "", "pic": "",
            "excel_row": 0, "errors": []}
        m_app._attach_legacy_image = lambda run_id: None
        m_app._save_history = lambda *a, **k: None
        cap = {}
        class _MR(object):
            def __init__(self):
                self.ok = True
                self.payload = "E,1;1,1,1,1,1,1,1,1;1,2,3,4,5,6,7,8"
                self.values = {"ok_all": 1}
        class _StubEngine(object):
            parse_payload = staticmethod(lambda payload: ({}, ""))
            datasource = None

            def __call__(self, payload, meta):
                cap["payload"] = payload
                return _MR()

        m_app.engine = _StubEngine()
        r_m = m_app.measure({"mode": "local", "no_upload": True})
        ok_all = check("手动测算先按当前编号发 C10",
                       any(x == "##C10;1030;@#$" for x in seen_m["reqs"]),
                       "%r" % (seen_m["reqs"],)) and ok_all
        ok_all = check("手动测算结果标 params_source=C10",
                       r_m.get("params_source") == "C10",
                       "%r" % (r_m.get("params_source"),)) and ok_all
        ok_all = check("手动测算记录产品编号 1030",
                       r_m.get("prod_no") == "1030"
                       and r_m.get("prod_no_source") == "plc",
                       "%r/%r" % (r_m.get("prod_no"),
                                  r_m.get("prod_no_source"))) and ok_all
        ok_all = check("C10 窗口已进入本次计算参数帧",
                       "win_luoJianju_upper" in (cap.get("payload") or "")
                       and "1.7" in (cap.get("payload") or ""),
                       "%s" % ((cap.get("payload") or "")[:200],)) and ok_all
        ok_all = check("成功取到 C10 时无 C10 失败告警",
                       not any("C10 取参数失败" in str(w)
                               for w in (r_m.get("warnings") or [])),
                       "%r" % (r_m.get("warnings"),)) and ok_all
        # 触发链路已查过 C10 时，measure 不再重复查（params_prepared=True）。
        def _no_query(*a, **k):
            raise AssertionError("measure 不应重复查询 C10")
        m_app.dzdc_query = _no_query
        r_prep = m_app.measure({"mode": "local", "no_upload": True,
                                "params_prepared": True,
                                "params_source": "C10",
                                "prod_no": "1030",
                                "prod_no_source": "plc"})
        ok_all = check("触发链路已查 C10 时 measure 不重复查询",
                       r_prep.get("params_source") == "C10"
                       and r_prep.get("prod_no") == "1030",
                       "%r" % (r_prep.get("params_source"),)) and ok_all
        # 失败路径：C10 查不到 -> 清旧 C10 快照、回退页面参数并告警。
        parsed_ok = luowen_param.parse_param_text(c10_text)
        m_app.param_hub.accept_parse(parsed_ok, source="dzdc", seq=7)
        m_app.dzdc_query = lambda prod_no=None, client=None: {
            "enabled": True, "ok": False, "err": "模拟断网",
            "parsed": None, "prod_no": prod_no or "1001"}
        r_fail = m_app.measure({"mode": "local", "no_upload": True})
        ok_all = check("C10 失败回退页面参数（params_source=page）",
                       r_fail.get("params_source") == "page",
                       "%r" % (r_fail.get("params_source"),)) and ok_all
        ok_all = check("C10 失败清掉旧 C10 快照",
                       m_app.param_hub.snapshot() is None) and ok_all
        ok_all = check("C10 失败给出中文告警",
                       any("C10 取参数失败" in str(w) and "模拟断网" in str(w)
                           for w in (r_fail.get("warnings") or [])),
                       "%r" % (r_fail.get("warnings"),)) and ok_all
    except Exception as e:
        ok_all = check("手动测算 C10 自检异常：%s: %s"
                       % (e.__class__.__name__, e), False) and ok_all
    finally:
        try:
            if m_app is not None:
                m_app.stop_param_listener()
        except Exception:
            pass
        try:
            if m_srv is not None:
                m_srv.close()
        except Exception:
            pass
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(m_db + suffix)
            except OSError:
                pass

    print("\n== 结果: %s ==" % ("全部通过" if ok_all else "有失败项"))
    return 0 if ok_all else 1


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="螺纹检测浏览器操作界面（纯标准库 http.server）")
    parser.add_argument("--host", default="127.0.0.1",
                        help="监听地址，默认 127.0.0.1（局域网访问用 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8765,
                        help="监听端口，默认 8765；被占用时自动 +1 重试")
    parser.add_argument("--no-browser", action="store_true",
                        help="启动后不自动打开浏览器")
    parser.add_argument("--settings", default=None,
                        help="参数/审计文件所在路径（默认 ui_settings.json）")
    parser.add_argument("--data-root", default=None,
                        help="覆盖数据根目录（CSV 目录 = <root>/DZICS_CSVDATA 或 <root>）")
    parser.add_argument("--history-db", default=None,
                        help="测量历史库路径（默认取配置 path.db，"
                             "与 main_v2 共用的 measurement.db）")
    parser.add_argument("--quiet", action="store_true", help="不打印访问日志")
    parser.add_argument("--selftest", action="store_true",
                        help="只跑后端接口自检（不起浏览器、不常驻），通过返回 0")
    args = parser.parse_args(argv)

    if args.selftest:
        return _self_test()


    if not _acquire_single_instance():
        print("螺纹检测服务已运行，忽略重复启动。")
        return 0

    httpd = None
    try:
        log = make_log(args.quiet)
        app = App(settings_path=args.settings, data_root=args.data_root, log=log,
                  history_db=args.history_db)
        httpd, port = serve(app, args.host, args.port)
        show_host = args.host if args.host not in ("0.0.0.0", "::", "") else "127.0.0.1"
        url = "http://%s:%d/" % (show_host, port)
        log("螺纹检测操作界面已启动：%s" % url)
        log("取数模式：%s | %s" % (app.hub.mode_label(), app.hub.describe()))
        log("按 Ctrl+C 停止服务")
        log("若浏览器没有自动弹出，请手动在浏览器打开：%s" % url)
        if not args.no_browser:
            t = threading.Thread(target=_browse, args=(url,), kwargs={"log": log})
            t.daemon = True
            t.start()
        try:
            httpd.serve_forever(poll_interval=0.3)
        except KeyboardInterrupt:
            log("收到 Ctrl+C，正在关闭服务 …")
    finally:
        if httpd is not None:
            try:
                httpd.server_close()
            except Exception:
                pass
        _release_single_instance()
    return 0


if __name__ == "__main__":
    sys.exit(main())
