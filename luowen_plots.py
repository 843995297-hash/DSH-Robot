# -*- coding: utf-8 -*-
"""luowen_plots.py —— 测量过程图的**纯内存**渲染（matplotlib Agg）。

## 为什么不直接用 myPlot.py

  * `myPlot` 用 `plt.savefig('D://lW_JianCe//...')` 硬编码现场盘符，服务端
    不一定可写；
  * `myPlot.data_plotPart` 里有 `plt.show()`，在 HTTP 处理线程里会阻塞；
  * `myPlot` 全靠 pyplot 全局状态（`plt.cla()` 复用），http.server 是多线程的，
    两个请求同时画图必然串图。

因此这里另写一套：**Figure 对象显式创建 + FigureCanvasAgg + BytesIO**，
对外只吐 PNG 字节，不碰磁盘、不碰 pyplot 全局状态、不弹窗。

## 对外契约（web 层照此调用）

    render_all(lw, values=None, logger=None, max_points=4000) -> list[dict]
    render_one(lw, key, values=None, dpi=None, max_points=4000, logger=None) -> dict
    available() -> bool

`render_one` 是"单张图放大重渲染"：返回 dict，形状与 `render_all` 的单项
完全一致；dpi=None 时与 `render_all` 同 key 项**逐字节相同**，dpi 由调用方
给定则按该 dpi 出高清图（非法/越界自动回落 110）。两者共用同一把渲染锁，
可以安全地在 HTTP 处理线程里并发调用。

`render_all` 返回**固定 4 项**、顺序固定为 raw / segment / flank / result，
每项：

    {'key': str, 'title': str, 'ok': bool, 'png': bytes|None,
     'mime': 'image/png', 'error': str, 'w': int, 'h': int}

  * key   固定四选一，web 层按 key 挂图位；
  * title 是**实际画上去的标题**（找不到中文字体时自动降级为英文，
          此时这里就是英文标题，不要自己再拼中文）；
  * ok=False → png 必为 None，error 是中文失败原因；
  * ok=True 且 error 非空 → 「图出来了但有降级/警告」（例如牙侧线端点为
    奇数只能画部分），界面可作为黄色提示展示，不要当失败处理；
  * 单张图失败**绝不影响**其它三张，`render_all` 本身**绝不抛异常**。

## 兼容性

现场 Python 3.6.5：不用 dataclasses / 海象运算符 / `dict | dict` 注解；
所有 open() 显式 encoding（本模块其实不读文件）。
"""

from __future__ import division

import io
import math
import threading

__all__ = ["render_all", "render_one", "available", "KEYS"]

# 固定 key，web 层依赖这个顺序与命名
KEYS = ("raw", "segment", "flank", "result")

# ------------------------------------------------------------------ 依赖导入
_MPL_OK = False
_MPL_ERR = ""
matplotlib = None
plt = None
Figure = None
FigureCanvasAgg = None
_fm = None

try:
    import matplotlib                      # noqa: F401  (下面要用 rcParams)
    # ⚠️ 必须在 import pyplot **之前** 选后端：现场是没有显示器的无头服务，
    #    默认后端可能去连 X11/Win32 直接抛 TclError。
    matplotlib.use("Agg")
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    import matplotlib.font_manager as _fm     # noqa: F401
    import matplotlib.pyplot as plt           # 只用来数 fignums，不画图
    _MPL_OK = True
except Exception as _e:                    # 没装 matplotlib 也要能 import 本模块
    _MPL_ERR = "%s: %s" % (_e.__class__.__name__, _e)


# ------------------------------------------------------------------ 字体处理
_CJK_CANDIDATES = ("Microsoft YaHei", "SimHei", "SimSun", "DengXian")
_CJK_FONT = None
_FONT_LOCK = threading.Lock()
_FONT_READY = False

# 渲染锁：rcParams / fontManager 是进程级全局状态，http.server 多线程下
# 同时改会互相踩；出图本身很快（几十到几百毫秒），串行足够。
_RENDER_LOCK = threading.Lock()


def _init_fonts():
    """探测可用的中文字体；找不到就返回 None（调用方自动降级英文标题）。

    绝不因为字体问题抛异常或缺图。
    """
    global _CJK_FONT, _FONT_READY
    if not _MPL_OK:
        return None
    with _FONT_LOCK:
        if _FONT_READY:
            return _CJK_FONT
        _FONT_READY = True
        try:
            avail = set()
            for f in _fm.fontManager.ttflist:
                try:
                    avail.add(f.name)
                except Exception:
                    pass
            for cand in _CJK_CANDIDATES:
                if cand in avail:
                    _CJK_FONT = cand
                    break
        except Exception:
            _CJK_FONT = None
        try:
            matplotlib.rcParams["axes.unicode_minus"] = False
            if _CJK_FONT:
                old = list(matplotlib.rcParams.get("font.sans-serif") or [])
                matplotlib.rcParams["font.sans-serif"] = \
                    [_CJK_FONT] + [x for x in old if x != _CJK_FONT]
                matplotlib.rcParams["font.family"] = "sans-serif"
        except Exception:
            pass
        return _CJK_FONT


def _L(zh, en):
    """有中文字体用中文，否则自动降级英文（标题/图例统一走这里）。"""
    return zh if _CJK_FONT else en


# 标题（key 固定）
_TITLES = {
    "raw": ("原始轮廓与峰谷", "Raw profile with peaks / troughs"),
    "segment": ("分析段与牙侧交点", "Analysis segment with flank intersections"),
    "flank": ("牙侧拟合线与倾角", "Flank fit lines and inclination"),
    "result": ("测量结果", "Measurement result"),
}


def _titles():
    return dict((k, _L(v[0], v[1])) for k, v in _TITLES.items())


def available():
    """matplotlib(Agg) 是否可用。web 层可用它决定显不显示「图像」页签。"""
    return bool(_MPL_OK)


def _log_func(logger):
    if logger is None:
        return lambda m: None
    if callable(logger):
        def _f(msg):
            try:
                logger(msg)
            except Exception:
                pass
        return _f
    for name in ("info", "write", "debug"):
        fn = getattr(logger, name, None)
        if callable(fn):
            def _f2(msg, _fn=fn):
                try:
                    _fn(msg)
                except Exception:
                    pass
            return _f2
    return lambda m: None


# ------------------------------------------------------------------ 小工具
class _PlotFail(Exception):
    """单张图的"不可恢复"失败：被 render_all 捕获成 ok=False + 中文 error。"""


def _attr(obj, name, default=None):
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _seq(v, name):
    """安全地把 list / tuple / numpy.ndarray 变成 python list。

    ⚠️ 不能用 `v or []`：numpy 数组的真值是"元素是否全非零"且长度>1 时直接
    抛 ValueError（truth value of an array is ambiguous），现场 lw 的
    original_PT 就是 ndarray 索引数组，一踩就整张图判失败。
    """
    if v is None:
        return []
    try:
        if hasattr(v, "tolist"):        # numpy.ndarray / matrix
            v = v.tolist()
    except Exception:
        pass
    try:
        return list(v)
    except Exception:
        raise _PlotFail("%s 不是可迭代数组" % name)


def _as_xy(pair, name):
    """把 [xs, ys] 解成两个 float 列表；坏数据抛 _PlotFail（中文原因）。"""
    if pair is None:
        raise _PlotFail("%s 缺失（None）" % name)
    try:
        n = len(pair)
    except Exception:
        raise _PlotFail("%s 不是 [x, y] 数组" % name)
    if n < 2:
        raise _PlotFail("%s 长度不足（%d）" % (name, n))
    try:
        xs = [float(v) for v in _seq(pair[0], name + "[0]")]
        ys = [float(v) for v in _seq(pair[1], name + "[1]")]
    except _PlotFail:
        raise
    except Exception as e:
        raise _PlotFail("%s 含非数值元素：%s" % (name, e))
    if not xs or not ys:
        raise _PlotFail("%s 为空" % name)
    if len(xs) != len(ys):
        raise _PlotFail("%s 的 x/y 长度不等（%d vs %d）"
                        % (name, len(xs), len(ys)))
    return xs, ys


def _decimate(xs, ys, max_points):
    """等间隔抽稀（x/y 用**同一批下标**）；返回 (dx, dy, note)。"""
    n = len(xs)
    if not max_points or max_points <= 0 or n <= max_points:
        return xs, ys, ""
    step = int(math.ceil(n / float(max_points)))
    if step < 2:
        return xs, ys, ""
    idx = list(range(0, n, step))
    dx = [xs[i] for i in idx]
    dy = [ys[i] for i in idx]
    return dx, dy, "%s %d->%d" % (_L("已降采样", "downsampled"), n, len(dx))


def _mark_points(src_x, src_y, pt, idx, name):
    """把峰/谷的**下标数组**换成坐标点；越界下标跳过并给出警告。"""
    if pt is None:
        return ([], []), ""
    try:
        seq = _seq(pt[idx], "%s[%d]" % (name, idx))
    except _PlotFail:
        return ([], []), "%s 无法解析" % name
    except Exception:
        return ([], []), "%s 无法解析" % name
    px, py = [], []
    bad = 0
    for k in seq:
        try:
            i = int(k)
        except Exception:
            bad += 1
            continue
        if 0 <= i < len(src_x) and 0 <= i < len(src_y):
            px.append(src_x[i])
            py.append(src_y[i])
        else:
            bad += 1
    warn = ""
    if bad:
        warn = "%s 有 %d 个索引越界/非法，已跳过" % (name, bad)
    return (px, py), warn


def _transition_lines(tr):
    """把 lw.transition（每 2 个端点一条拟合线）解成线段列表。

    返回 (lines, warn)；lines = [((x0, y0), (x1, y1)), ...]
    """
    warns = []
    if tr is None:
        return [], "transition 缺失（None），无法画牙侧拟合线"
    try:
        n = len(tr)
    except Exception:
        return [], "transition 不是 [x, y] 数组"
    if n < 2:
        return [], "transition 长度不足（%d）" % n
    try:
        xs = _seq(tr[0], "transition[0]")
        ys = _seq(tr[1], "transition[1]")
    except Exception:
        return [], "transition 无法解析"
    if len(xs) != len(ys):
        warns.append("transition 的 x(%d)/y(%d) 长度不等，按较短者处理"
                     % (len(xs), len(ys)))
    m = min(len(xs), len(ys))
    if m == 0:
        return [], "；".join(warns + ["transition 为空"])
    lines = []
    for i in range(0, m - 1, 2):
        try:
            lines.append(((float(xs[i]), float(ys[i])),
                          (float(xs[i + 1]), float(ys[i + 1]))))
        except Exception:
            warns.append("第 %d 组端点非数值，已跳过" % (i // 2 + 1))
    if m % 2 == 1:
        warns.append("端点数 %d 为奇数，末点未成线" % m)
    return lines, "；".join(warns)


def _cross_points(cross):
    """lw.cross = [crossx1, crossy1, crossx2, crossy2]（各 2 个点）→ 坐标列表。"""
    pts = []
    if cross is None:
        return pts
    try:
        n = len(cross)
    except Exception:
        return pts

    def _pair(xi, yi):
        xs = _seq(cross[xi], "cross[%d]" % xi)
        ys = _seq(cross[yi], "cross[%d]" % yi)
        for x, y in zip(xs, ys):
            try:
                pts.append((float(x), float(y)))
            except Exception:
                pass

    try:
        if n >= 4:
            _pair(0, 1)
            _pair(2, 3)
        elif n == 2:
            _pair(0, 1)
    except Exception:
        pass
    return pts


def _png_size(data):
    """从 PNG 头里解出 (w, h)，不依赖 PIL。"""
    try:
        if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
            return (int.from_bytes(data[16:20], "big"),
                    int.from_bytes(data[20:24], "big"))
    except Exception:
        pass
    return (0, 0)


def _save_png(fig, dpi=110):
    """Figure -> PNG bytes（不落盘、不 plt.show()）。

    dpi 默认 110 —— 与改动前的硬编码值一致，render_all 不传该参数，
    所以它的产物逐字节不变；只有 render_one 放大重渲染时才传更大值。
    """
    buf = io.BytesIO()
    try:
        fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight")
        return buf.getvalue()
    finally:
        try:
            buf.close()
        except Exception:
            pass
        try:
            fig.clf()          # 主动释放，避免长时间运行时图对象堆积
        except Exception:
            pass


def _new_fig(w, h):
    fig = Figure(figsize=(w, h))
    # 显式挂 canvas：纯 Agg 渲染，与 pyplot 的 figure manager 完全解耦
    FigureCanvasAgg(fig)
    return fig


def _style(ax, note):
    ax.grid(True, linestyle=":", linewidth=0.6, alpha=0.7)
    ax.set_xlabel(_L("采样点 x", "sample x"))
    ax.set_ylabel(_L("高度 y", "height y"))
    if note:
        ax.text(0.01, 0.02, note, transform=ax.transAxes, fontsize=7.5,
                color="#666666", va="bottom", ha="left")


def _join(notes):
    return "；".join([n for n in notes if n])


# ------------------------------------------------------------------ 单图构建
def _fig_raw(lw, max_points):
    raw = _attr(lw, "plot_original_data")
    if raw is None:
        raw = _attr(lw, "original_data")
    xs, ys = _as_xy(raw, "original_data（原始轮廓）")
    marker_xs, marker_ys = _as_xy(_attr(lw, "original_data"), "original_data（峰谷索引）")
    dx, dy, dnote = _decimate(xs, ys, max_points)
    fig = _new_fig(9.0, 4.6)
    ax = fig.add_subplot(111)
    ax.plot(dx, dy, color="#1f77b4", linewidth=0.9,
            label=_L("原始轮廓", "raw profile"))

    warns = []
    pt = _attr(lw, "original_PT")
    (px, py), w = _mark_points(marker_xs, marker_ys, pt, 0, "original_PT[0](峰)")
    if w:
        warns.append(w)
    (tx, ty), w = _mark_points(marker_xs, marker_ys, pt, 1, "original_PT[1](谷)")
    if w:
        warns.append(w)
    if px or tx:
        ax.plot(px, py, "x", color="#d62728", markersize=5, mew=1.0,
                label=_L("峰", "peak"))
        ax.plot(tx, ty, "x", color="#2ca02c", markersize=5, mew=1.0,
                label=_L("谷", "trough"))
    else:
        warns.append("original_PT 无有效峰谷点，仅画轮廓")

    ax.set_title(_titles()["raw"])
    _style(ax, dnote)
    ax.legend(loc="best", fontsize=8)
    return fig, _join(warns)


def _fig_segment(lw, max_points):
    xs, ys = _as_xy(_attr(lw, "new_data"), "new_data（分析段）")
    dx, dy, dnote = _decimate(xs, ys, max_points)
    fig = _new_fig(9.0, 4.8)
    ax = fig.add_subplot(111)
    ax.plot(dx, dy, color="#1f77b4", linewidth=1.0,
            label=_L("分析段轮廓", "segment profile"))

    warns = []
    pt = _attr(lw, "new_PT")
    (px, py), w = _mark_points(xs, ys, pt, 0, "new_PT[0](峰)")
    if w:
        warns.append(w)
    (tx, ty), w = _mark_points(xs, ys, pt, 1, "new_PT[1](谷)")
    if w:
        warns.append(w)
    if px or tx:
        ax.plot(px, py, "x", color="#d62728", markersize=5, mew=1.0,
                label=_L("峰", "peak"))
        ax.plot(tx, ty, "x", color="#2ca02c", markersize=5, mew=1.0,
                label=_L("谷", "trough"))
    else:
        warns.append("new_PT 无有效峰谷点")

    lines, w = _transition_lines(_attr(lw, "transition"))
    if w:
        warns.append(w)
    if lines:
        for i, ((x0, y0), (x1, y1)) in enumerate(lines):
            ax.plot([x0, x1], [y0, y1], color="#9467bd", linewidth=1.6,
                    label=_L("牙侧拟合线", "flank fit") if i == 0 else None)
    else:
        warns.append("transition 无可用拟合线，已跳过")

    cpts = _cross_points(_attr(lw, "cross"))
    if cpts:
        cx = [p[0] for p in cpts]
        cy = [p[1] for p in cpts]
        ax.plot(cx, cy, "+", color="orange", markersize=15, mew=2.0,
                label=_L("交点", "cross"))
    else:
        warns.append("cross 缺失（LeiXin=2 或拟合失败时正常），无交点标记")

    ax.set_title(_titles()["segment"])
    _style(ax, dnote)
    ax.legend(loc="best", fontsize=8)
    return fig, _join(warns)


def _fig_flank(lw, max_points):
    lines, warn = _transition_lines(_attr(lw, "transition"))
    if not lines:
        raise _PlotFail(warn or "transition 为空，无法画牙侧拟合线")

    fig = _new_fig(8.6, 5.0)
    ax = fig.add_subplot(111)

    # 底衬一条淡淡的轮廓，便于看出拟合线贴在哪个牙侧上（失败就跳过）
    try:
        xs, ys = _as_xy(_attr(lw, "new_data"), "new_data")
        dx, dy, _n = _decimate(xs, ys, max_points)
        ax.plot(dx, dy, color="#bbbbbb", linewidth=0.7, zorder=1,
                label=_L("分析段轮廓", "segment profile"))
    except Exception:
        pass

    colors = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
              "#8c564b", "#e377c2", "#7f7f7f"]
    angles = []
    for i, ((x0, y0), (x1, y1)) in enumerate(lines):
        c = colors[i % len(colors)]
        ax.plot([x0, x1], [y0, y1], color=c, linewidth=2.0, marker="o",
                markersize=3.5, zorder=2,
                label=_L("牙侧 %d", "flank %d") % (i + 1))
        ddx = x1 - x0
        ddy = y1 - y0
        ang = math.degrees(math.atan2(ddy, ddx)) if (ddx or ddy) else 0.0
        angles.append(ang)
        mx = (x0 + x1) / 2.0
        my = (y0 + y1) / 2.0
        ax.annotate("%.2f°" % ang, xy=(mx, my), xytext=(4, 4),
                    textcoords="offset points", fontsize=8.5, color=c,
                    zorder=3)

    if angles:
        ax.text(0.01, 0.98, _L("倾角范围 %.2f° ~ %.2f°",
                              "inclination %.2f° ~ %.2f°")
                % (min(angles), max(angles)),
                transform=ax.transAxes, fontsize=8.5, va="top", ha="left",
                color="#444444")

    ax.set_title(_titles()["flank"])
    _style(ax, _L("共 %d 条牙侧拟合线（每 2 个端点成线）", "%d flank lines (2 endpoints each)")
           % len(lines))
    ax.legend(loc="best", fontsize=7.5, ncol=2)
    return fig, warn


# 结果图字段：key, 中文标签, 英文标签, 分组, 单位
_RESULT_FIELDS = (
    ("luo_di_gao", "小径", "Minor dia", "dia", "mm"),
    ("luo_zhong_gao_reported", "中径(上报)", "Pitch dia (reported)", "dia", "mm"),
    ("luo_ding_gao", "大径", "Major dia", "dia", "mm"),
    ("luo_gao_cha", "牙高差", "Thread height diff", "geom", "mm"),
    ("luo_jianju", "螺距", "Pitch", "geom", "mm"),
    ("jiajiao1", "夹角 J1", "Flank angle J1", "angle", "°"),
    ("jiajiao2", "夹角 J2", "Flank angle J2", "angle", "°"),
    ("jiajiao3", "夹角 J3", "Flank angle J3", "angle", "°"),
)

# values 取不到时回退读 lw 上的同名 sendLuo* 属性
_LW_FALLBACK = {
    "luo_di_gao": "sendLuoDiGao",
    "luo_zhong_gao_reported": "sendLuoZhongGao",
    "luo_ding_gao": "sendLuoDingGao",
    "luo_gao_cha": "sendLuoGaoCha",
    "luo_jianju": "sendLuoJianju",
    "jiajiao1": "sendLuoJiaJiao1",
    "jiajiao2": "sendLuoJiaJiao2",
    "jiajiao3": "sendLuoJiaJiao3",
}

_GROUP_TITLES = {
    "dia": ("直径", "Diameter"),
    "geom": ("牙高差 / 螺距", "Height diff / pitch"),
    "angle": ("牙型角", "Flank angles"),
}


def _to_float(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        try:
            f = float(v)
        except Exception:
            return None
        if f != f or f in (float("inf"), float("-inf")):   # NaN / inf
            return None
        return f
    if isinstance(v, str):
        try:
            f = float(v.strip())
        except Exception:
            return None
        if f != f or f in (float("inf"), float("-inf")):
            return None
        return f
    return None


def _pick_value(vals, lw, key):
    v = _to_float(vals.get(key)) if isinstance(vals, dict) else None
    if v is None:
        v = _to_float(_attr(lw, _LW_FALLBACK.get(key, ""), None))
    return v


def _fmt(v, unit):
    if unit == "°":
        return "%.2f" % v
    return "%.3f" % v


def _fig_result(lw, values):
    vals = values if isinstance(values, dict) else {}
    rows = []
    for key, zh, en, group, unit in _RESULT_FIELDS:
        v = _pick_value(vals, lw, key)
        if v is None:
            continue
        rows.append((_L(zh, en), v, unit, group))
    if not rows:
        raise _PlotFail("values 与 lw.sendLuo* 都没有可用数值，无法画结果图")

    okv = None
    if isinstance(vals, dict) and "ok_all" in vals:
        try:
            okv = int(vals.get("ok_all"))
        except Exception:
            okv = None
    if okv is None:
        try:
            okv = int(_attr(lw, "OKNG_All", 0))
        except Exception:
            okv = None

    groups = []
    for r in rows:
        if r[3] not in groups:
            groups.append(r[3])

    fig = _new_fig(8.0, 1.5 + 1.05 * len(groups))
    for gi, g in enumerate(groups):
        ax = fig.add_subplot(len(groups), 1, gi + 1)
        gr = [r for r in rows if r[3] == g]
        labels = [r[0] for r in gr]
        datas = [r[1] for r in gr]
        ypos = list(range(len(gr)))
        ax.barh(ypos, datas, color="#4c78a8", height=0.55)
        ax.set_yticks(ypos)
        ax.set_yticklabels(labels, fontsize=9)
        ax.invert_yaxis()
        vmax = max(datas) if datas else 0.0
        if vmax <= 0:
            ax.set_xlim(0, 1)
        else:
            ax.set_xlim(0, vmax * 1.45)
        for yi, r in zip(ypos, gr):
            ax.text(r[1] + (vmax * 0.02 if vmax > 0 else 0.02), yi,
                    "%s %s" % (_fmt(r[1], r[2]), r[2]), va="center",
                    fontsize=9)
        ax.set_title(_L(*_GROUP_TITLES[g]), fontsize=9.5, loc="left")
        ax.grid(True, axis="x", linestyle=":", linewidth=0.6, alpha=0.7)
        ax.tick_params(axis="x", labelsize=8)

    title = _titles()["result"]
    if okv is None:
        verdict = ""
        color = "#333333"
    elif okv:
        verdict = "  " + _L("判定 OK", "verdict OK")
        color = "#2ca02c"
    else:
        verdict = "  " + _L("判定 NG", "verdict NG")
        color = "#d62728"
    try:
        fig.suptitle(title + verdict, color=color, fontsize=12)
    except Exception:
        pass
    if isinstance(vals, dict) and vals.get("elapsed_ms") is not None:
        try:
            fig.text(0.99, 0.01, _L("耗时 %.1f ms", "elapsed %.1f ms")
                     % float(vals.get("elapsed_ms")), ha="right",
                     fontsize=7.5, color="#666666")
        except Exception:
            pass
    fig.tight_layout(rect=(0, 0.02, 1, 0.94))
    return fig, ""


_BUILDERS = {
    "raw": _fig_raw,
    "segment": _fig_segment,
    "flank": _fig_flank,
}


# ------------------------------------------------------------------ 总入口
def render_all(lw, values=None, logger=None, max_points=4000):
    """渲染 4 张图，返回固定 4 项的 list[dict]。

    单张失败绝不影响其它图，本函数**绝不抛异常**。
    """
    log = _log_func(logger)
    titles = _titles() if _MPL_OK else dict(
        (k, v[0]) for k, v in _TITLES.items())
    out = []

    if not _MPL_OK:
        reason = "matplotlib 不可用（%s），无法出图" % (_MPL_ERR or "未安装")
        log("[plots] " + reason)
        for k in KEYS:
            out.append({"key": k, "title": titles.get(k, k), "ok": False,
                        "png": None, "mime": "image/png",
                        "error": reason, "w": 0, "h": 0})
        return out

    _init_fonts()
    titles = _titles()

    try:
        mp = int(max_points)
    except Exception:
        mp = 4000
    if mp <= 0:
        mp = 0          # 0/负数 = 不抽稀

    with _RENDER_LOCK:
        for key in KEYS:
            item = {"key": key, "title": titles[key], "ok": False,
                    "png": None, "mime": "image/png", "error": "",
                    "w": 0, "h": 0}
            fig = None
            try:
                if key == "result":
                    fig, warn = _fig_result(lw, values)
                else:
                    fig, warn = _BUILDERS[key](lw, mp)
                png = _save_png(fig)
                fig = None
                w, h = _png_size(png)
                if not png or not png.startswith(b"\x89PNG"):
                    raise _PlotFail("渲染结果不是合法的 PNG 字节")
                item["png"] = png
                item["w"] = w
                item["h"] = h
                item["ok"] = True
                item["error"] = warn or ""
                log("[plots] %s ok %dx%d %d bytes%s"
                    % (key, w, h, len(png), ("  [!] " + warn) if warn else ""))
            except _PlotFail as e:
                item["error"] = str(e)
                log("[plots] %s FAILED: %s" % (key, e))
            except Exception as e:
                item["error"] = "%s: %s" % (e.__class__.__name__, e)
                log("[plots] %s FAILED: %s" % (key, item["error"]))
            finally:
                if fig is not None:
                    try:
                        fig.clf()
                    except Exception:
                        pass
            out.append(item)

        # 断言/记录：pyplot 里不许残留 figure（有残留说明有人用了全局状态）
        try:
            nums = list(plt.get_fignums())
        except Exception:
            nums = []
        if nums:
            log("[plots] 警告：pyplot 仍打开 %d 个 figure %s，已强制关闭"
                % (len(nums), nums))
            try:
                plt.close("all")
            except Exception:
                pass
        else:
            log("[plots] pyplot figure 数量 = 0（无全局状态残留）")

    return out


# ------------------------------------------------------------------ 单图重渲染
# 放大看图用的 dpi 口径：默认 110（与 render_all 一致），允许 60~400。
# 提供 60 的下限是为了挡住 dpi=1 这类"图糊成一片还占内存"的调参；
# 越界/非数字一律回落默认值，绝不因此报错。
_DPI_DEFAULT = 110
_DPI_MIN = 60
_DPI_MAX = 400


def _norm_dpi(dpi):
    """把调用方给的 dpi 归一化：None / 非数字 / 非有限 / 越界 -> 110。绝不抛。"""
    if dpi is None:
        return _DPI_DEFAULT
    try:
        v = float(dpi)
    except Exception:
        return _DPI_DEFAULT
    try:
        if v != v:                      # NaN：自己和自己不等
            return _DPI_DEFAULT
    except Exception:
        return _DPI_DEFAULT
    if v < _DPI_MIN or v > _DPI_MAX:
        return _DPI_DEFAULT
    return v


def render_one(lw, key, values=None, dpi=None, max_points=4000, logger=None):
    """渲染单张图（供界面"点击放大看细节"按需出高清图）。

    返回 dict，形状与 render_all 的单项**完全一致**：
        {"key","title","ok","png"(bytes|None),"mime","error","w","h"}

    行为约定：
      * dpi=None（或非法/越界）按 110 渲染 —— 与 render_all 同 key 项逐字节相同；
      * key 只接受 KEYS 里的四个值，其它 -> ok=False + 中文原因；
      * max_points 语义与 render_all 一致（<=0 表示不抽稀）；
      * 与 render_all 共用 _RENDER_LOCK（rcParams/fontManager 是进程级全局状态，
        放大重渲染必须与批量出图串行，否则会串图/串字体）；
      * 渲染完主动 fig.clf()，不让 pyplot 残留 figure；
      * **绝不抛异常**：matplotlib 不可用、lw 缺属性、数据为空等一律 ok=False。
    """
    log = _log_func(logger)
    use_dpi = _norm_dpi(dpi)
    titles = _titles() if _MPL_OK else dict(
        (k, v[0]) for k, v in _TITLES.items())

    try:
        known = key in KEYS
    except Exception:
        known = False
    item = {"key": key, "title": titles.get(key, str(key)) if known else str(key),
            "ok": False, "png": None, "mime": "image/png",
            "error": "", "w": 0, "h": 0}

    if not known:
        item["error"] = "未知图像 key=%r，只支持 %s" % (
            key, " / ".join(KEYS))
        log("[plots] render_one " + item["error"])
        return item

    if not _MPL_OK:
        item["error"] = "matplotlib 不可用（%s），无法出图" % (
            _MPL_ERR or "未安装")
        log("[plots] render_one " + item["error"])
        return item

    _init_fonts()
    item["title"] = _titles().get(key, item["title"])

    try:
        mp = int(max_points)
    except Exception:
        mp = 4000
    if mp <= 0:
        mp = 0          # 0/负数 = 不抽稀（与 render_all 一致）

    with _RENDER_LOCK:
        fig = None
        try:
            if key == "result":
                fig, warn = _fig_result(lw, values)
            else:
                fig, warn = _BUILDERS[key](lw, mp)
            png = _save_png(fig, use_dpi)
            fig = None
            if not png or not png.startswith(b"\x89PNG"):
                raise _PlotFail("渲染结果不是合法的 PNG 字节")
            w, h = _png_size(png)
            item["png"] = png
            item["w"] = w
            item["h"] = h
            item["ok"] = True
            item["error"] = warn or ""
            log("[plots] render_one %s ok %dx%d %d bytes @%gdpi%s"
                % (key, w, h, len(png), use_dpi,
                   ("  [!] " + warn) if warn else ""))
        except _PlotFail as e:
            item["error"] = str(e)
            log("[plots] render_one %s FAILED: %s" % (key, e))
        except Exception as e:
            item["error"] = "%s: %s" % (e.__class__.__name__, e)
            log("[plots] render_one %s FAILED: %s" % (key, item["error"]))
        finally:
            if fig is not None:
                try:
                    fig.clf()
                except Exception:
                    pass
            # 单张渲染也不许在 pyplot 里留 figure（有人误用全局状态时兜底）
            try:
                nums = list(plt.get_fignums())
            except Exception:
                nums = []
            if nums:
                log("[plots] 警告：pyplot 仍打开 %d 个 figure %s，已强制关闭"
                    % (len(nums), nums))
                try:
                    plt.close("all")
                except Exception:
                    pass

    return item
