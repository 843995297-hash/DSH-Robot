# -*- coding: utf-8 -*-
"""按原 main.py 的落盘契约归档：CSV 副本 + JPG 结果图 + Excel 追加行。

原程序每测一件会做四件事（main.py:1607-1762、myPlot.py、fileHandle.py:41-78）：

  1. 把本次用的 CSV 复制成
     ``<path.csv_dir>/XY_Data_<产品编号>_<OK|NG>_<YYYY_mm_dd_HH_MM_SS>.csv``
  2. 用 myPlot 那套画法出图，存成
     ``<path.plot_dir>/PLOT_Data_<产品编号>_<OK|NG>_<同一时间戳>.jpg``
  3. 往 ``<path.excel>`` 追加一行（18 列：时间、探针读数、8 个测量值、8 个交点坐标）
  4. 目录超过 100MB 就删最旧的文件

为什么图像要复用 myPlot 而不是新的 luowen_plots：
    luowen_plots 是重写的一套 4 图（raw/segment/flank/result，PNG、无坐标轴标注），
    而现场存档要的是原来那张「Original data」——带 OK/NG 大字、尺寸箭头、交点十字、
    螺距标注的 JPG。两者画法不同，只换文件名不会一样，所以这里直接调用
    ``myPlot.data_plotAll(lw, True)``，并把它的 ``plt.savefig`` 重定向到内存，
    拿到与原程序逐像素同源的那张图。

本模块**绝不抛异常**：归档失败只写日志，测量结论不受影响。
"""

import os
import io
import time
import shutil
import datetime

import luowen_log

# 原程序 fileHandle.fileManage 的阈值：目录超过 100MB 才清理
_PRUNE_LIMIT_MB = 100.0

# myPlot 的绘图函数里硬编码了两个落盘动作，这里在调用期间临时替换掉
_LOCK = None


def _lock():
    """与 luowen_plots 共用同一把渲染锁（pyplot 状态是进程级全局）。"""
    global _LOCK
    if _LOCK is None:
        try:
            import luowen_plots
            _LOCK = luowen_plots._RENDER_LOCK
        except Exception:
            import threading
            _LOCK = threading.Lock()
    return _LOCK


def _log(logger):
    if logger is None:
        return lambda s: None
    if callable(logger):
        return logger
    for name in ("info", "log", "debug"):
        fn = getattr(logger, name, None)
        if callable(fn):
            return fn
    return lambda s: None


def _stamp(at=None):
    """原程序的两种时间格式：文件名用下划线、Excel 用短横线。"""
    t = at or datetime.datetime.now()
    return (t.strftime("%Y_%m_%d_%H_%M_%S"),
            t.strftime("%Y-%m-%d %H:%M:%S"))


def _ensure_dir(path):
    if path and not os.path.isdir(path):
        os.makedirs(path)
    return path


# --------------------------------------------------------------- 图像
def render_legacy_jpg(lw, logger=None, dpi=None):
    """用 myPlot 原样画出「Original data」那张图，返回 JPEG 字节。

    做法：把 ``plt.savefig`` 换成往 BytesIO 里写，再把
    ``fileHandle.fileSave()`` 换成空操作——原函数会去复制
    ``D:\\lW_JianCe\\data_luowen\\Example.csv``，那一步由本模块自己按
    本次真实 CSV 路径做，不能让它按硬编码路径复制。

    ``dpi`` 给定时按该 dpi 重渲染（放大看细节用）。这张图原本是 100dpi 的
    640×480，页面放大只能拉到糊；figsize 不变、只抬 dpi，画出来的还是同一张
    图（线宽/字号按比例一起变粗），标注位置与现场那张逐点一致。
    """
    log = _log(logger)
    try:
        import myPlot
        import fileHandle
    except Exception as e:
        log("归档出图跳过：myPlot/fileHandle 不可用（%s: %s）"
            % (e.__class__.__name__, e))
        return None

    captured = []
    lock = _lock()
    with lock:
        plt = getattr(myPlot, "plt", None)
        if plt is None:
            log("归档出图跳过：myPlot 没有 plt")
            return None
        orig_savefig = plt.savefig
        orig_filesave = getattr(fileHandle, "fileSave", None)

        def _fake_savefig(*args, **kw):
            """把 plt.savefig 重定向到内存，格式跟随原调用里的扩展名。"""
            name = ""
            if args:
                name = args[0]
            elif "fname" in kw:
                name = kw.pop("fname")
            fmt = "jpg"
            if isinstance(name, str) and "." in name:
                fmt = name.rsplit(".", 1)[-1].lower()
                if fmt in ("jpg", "jpeg"):
                    fmt = "jpg"
            # 原调用不带 dpi，走 rcParams 的默认 100；放大重渲染时按传入值出图。
            save_kw = dict(kw)
            if dpi and "dpi" not in save_kw:
                save_kw["dpi"] = int(dpi)
            buf = io.BytesIO()
            try:
                orig_savefig(buf, format=fmt, **save_kw)
                captured.append((str(name or ""), fmt, buf.getvalue()))
            except Exception as e:
                log("归档出图：savefig 失败（%s: %s）"
                    % (e.__class__.__name__, e))

        def _noop_filesave(*_a, **_kw):
            # 真正的复制由 archive_run 统一做，这里必须什么都不干
            return None

        try:
            plt.savefig = _fake_savefig
            if orig_filesave is not None:
                fileHandle.fileSave = _noop_filesave
            myPlot.data_plotAll(lw, True)     # connect1=True -> 不弹窗
        except Exception as e:
            log("归档出图失败：%s: %s" % (e.__class__.__name__, e))
        finally:
            try:
                plt.savefig = orig_savefig
            except Exception:
                pass
            if orig_filesave is not None:
                try:
                    fileHandle.fileSave = orig_filesave
                except Exception:
                    pass
            try:
                plt.close("all")
            except Exception:
                pass

    if not captured:
        log("归档出图：myPlot 没有产生任何图像")
        return None
    # 原程序把「Original data」存成 DzicsPlot.jpg，其余（Analyze data）是中间图。
    # 按名字优先拿 DzicsPlot，没有就取最后一张（LeiXin=1 时最后画的正是整图）。
    for name, fmt, data in captured:
        if "DzicsPlot" in name and fmt == "jpg":
            return data
    return captured[-1][2]


# --------------------------------------------------------------- CSV
#: 文件名里不能出现的字符（Windows 最严，Linux 一并兼容）
_BAD_NAME_CHARS = "\\/:*?\"<>|"


def safe_name(text, default="NA"):
    """把产品编号/名称压成可做文件名的片段，空值退回 ``default``。"""
    s = str(text or "").strip()
    if not s:
        return default
    for ch in _BAD_NAME_CHARS:
        s = s.replace(ch, "_")
    s = s.replace(" ", "_").replace("\r", "_").replace("\n", "_")
    s = s.strip(" ._")
    return s or default


def result_text(lw):
    """本次判定的文件名口径：合格 ``OK`` / 不合格 ``NG``；取不到返回空串。

    口径与 PLC 报文一致：``lw.OKNG_All`` 为 1 即全部项合格（见
    ``luowen_measure._build_values`` 的 ``ok_all``）。
    """
    try:
        val = int(getattr(lw, "OKNG_All", -1))
    except (TypeError, ValueError):
        return ""
    if val == 1:
        return "OK"
    if val == 0:
        return "NG"
    return ""


def csv_name(stamp, prod_no="", result=""):
    """``XY_Data_<产品编号>_<OK|NG>_<时间戳>.csv``（缺的片段用 ``NA`` 占位）。

    顺序按现场口径：编号在前认工件、判定在中间一眼看出好坏、时间在最后排序。
    前缀 ``XY_Data_`` 保持不变：现场与复测页都按这个前缀找文件。
    """
    return "XY_Data_%s_%s_%s.csv" % (safe_name(prod_no), safe_name(result),
                                     stamp)


def plot_name(stamp, prod_no="", result=""):
    """``PLOT_Data_<产品编号>_<OK|NG>_<时间戳>.jpg``，与 ``csv_name`` 同一套顺序。

    单独成函数只为一件事：图像段的命名以前只写在 ``archive_run`` 里，
    改名时 CSV 改了、图漏了（真发生过一次顺序不一致）。抽出来才能像
    csv_name 一样被自检直接断言。
    """
    return "PLOT_Data_%s_%s_%s.jpg" % (safe_name(prod_no), safe_name(result),
                                       stamp)


def archive_csv(csv_path, csv_dir, at=None, prod_no="", result=""):
    """把本次用的 CSV 复制成 ``XY_Data_<编号>_<OK|NG>_<时间戳>.csv``，返回目标路径。"""
    if not csv_path or not os.path.isfile(csv_path):
        return ""
    _ensure_dir(csv_dir)
    stamp, _ = _stamp(at)
    dst = os.path.join(csv_dir, csv_name(stamp, prod_no, result))
    if os.path.exists(dst):
        # 同一秒内两次测量：带上毫秒，避免覆盖上一件
        stamp = stamp + "_%03d" % (datetime.datetime.now().microsecond // 1000)
        dst = os.path.join(csv_dir, csv_name(stamp, prod_no, result))
    shutil.copy(csv_path, dst)
    return dst


# --------------------------------------------------------------- Excel
def _cross_cols(lw):
    """与 main.py:80-96 buildCrossCols 等价：把 lw.cross 摊成 8 列。

    ``lw.cross`` 只在 LeiXin=1 的 getLuoJiajiao() 里赋值；LeiXin=2 走 DZ_2255，
    没有拟合峰谷线，cross 恒为 None。日志列只是留档，缺值必须留空。
    """
    cross = getattr(lw, "cross", None)
    if cross is None:
        return [None] * 8
    try:
        return [round(cross[0][0], 3), round(cross[1][0], 3),
                round(cross[0][1], 3), round(cross[1][1], 3),
                round(cross[2][0], 3), round(cross[3][0], 3),
                round(cross[2][1], 3), round(cross[3][1], 3)]
    except (IndexError, TypeError, ValueError):
        return [None] * 8


def _num(v, nd=4):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, nd)


def append_excel(excel_path, lw, at=None, logger=None):
    """往检测数据.xlsx 追加一行，返回行号（1 起）。

    列顺序与原程序 main.py:1732-1762 完全一致（18 列）：
        日期、探针读数、小径、中径、大径、高差、间距、夹角1、夹角2、夹角3、
        相交大径 X1/Y1/X2/Y2、相交小径 X1/Y1/X2/Y2

    注意：**原程序表头写的是「螺大径、螺中径、螺小径」，但写入的第 3/4/5 列
    依次是 Di（小径）/Zhong（中径）/Ding（大径）**——表头与数据错位是旧程序
    的既有行为。这里为了「和原来一样」保持原样，不擅自改表头或换列。
    """
    log = _log(logger)
    if not excel_path:
        return 0
    try:
        from openpyxl import load_workbook, Workbook
    except Exception as e:
        log("归档 Excel 跳过：openpyxl 不可用（%s: %s）"
            % (e.__class__.__name__, e))
        return 0

    if os.path.isfile(excel_path):
        wb = load_workbook(excel_path)
        ws = wb.active
    else:
        # 原程序假定文件已存在；找不到就新建并把表头补上，免得现场换个目录就没记录
        _ensure_dir(os.path.dirname(excel_path) or ".")
        wb = Workbook()
        ws = wb.active
        ws.append(["日期", "探针读数", "螺大径", "螺中径", "螺小径",
                   "螺高差", "螺间距", "螺夹角1", "螺夹角2 ", "螺夹角3",
                   "相交大径X1", "相交大径Y1", "相交大径X2", "相交大径Y2",
                   "相交小径X1", "相交小径Y1", "相交小径X2", "相交小径Y2"])

    _, wall = _stamp(at)
    row = [
        wall,
        _num(getattr(lw, "tanZhen", 0.0), 4),
        _num(getattr(lw, "sendLuoDiGao", None), 4),
        _num(getattr(lw, "sendLuoZhongGao", None), 4),
        _num(getattr(lw, "sendLuoDingGao", None), 4),
        _num(getattr(lw, "sendLuoGaoCha", None), 4),
        _num(getattr(lw, "sendLuoJianju", None), 4),
        _num(getattr(lw, "sendLuoJiaJiao1", None), 4),
        _num(getattr(lw, "sendLuoJiaJiao2", None), 4),
        _num(getattr(lw, "sendLuoJiaJiao3", None), 4),
    ] + _cross_cols(lw)

    next_row = ws.max_row + 1
    for idx, val in enumerate(row, start=1):
        ws.cell(row=next_row, column=idx, value=val)
    wb.save(excel_path)
    return next_row


# --------------------------------------------------------------- 容量管理
def _dir_mb(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total / 1024.0 / 1024.0


def prune_dir(path, limit_mb=_PRUNE_LIMIT_MB, logger=None):
    """目录超过 limit_mb 就按 mtime 从旧到新删，直到降到阈值以下。

    行为对齐 fileHandle.fileManage，但**不传错路径**（原程序写的是
    ``D:\\DZICS_CSVDATA``，少了 ``lW_JianCe`` 前缀，等于从未真正清理过）。
    """
    log = _log(logger)
    if not path or not os.path.isdir(path):
        return 0
    try:
        if _dir_mb(path) < limit_mb:
            return 0
        items = []
        for name in os.listdir(path):
            full = os.path.join(path, name)
            if os.path.isfile(full):
                try:
                    items.append((os.path.getmtime(full), full))
                except OSError:
                    pass
        items.sort()
        removed = 0
        for _mt, full in items:
            if _dir_mb(path) < limit_mb:
                break
            try:
                os.remove(full)
                removed += 1
            except OSError as e:
                log("归档清理跳过 %s：%s" % (full, e))
        if removed:
            log("归档清理：%s 超过 %g MB，删掉最旧 %d 个文件"
                % (path, limit_mb, removed))
        return removed
    except Exception as e:
        log("归档清理失败 %s：%s: %s" % (path, e.__class__.__name__, e))
        return 0


# --------------------------------------------------------------- 入口
def archive_run(cfg, lw, values=None, csv_path=None, at=None, logger=None,
                png_bytes=None, pic_dir=None, prod_no="", result=""):
    """按原程序契约归档一次测量，返回各产物路径与状态。

    :param cfg:      luowen_config.Config（读 path.csv_dir/plot_dir/excel）
    :param lw:       本次测量的 luowenClass 实例（出图与取值都靠它）
    :param values:   引擎返回的 values（只用来兜底取 data_path）
    :param csv_path: 本次实际用的 CSV；不给则从 values["data_path"] 取
    :param png_bytes: 预先渲染好的 JPEG/PNG 字节，给了就不再调用 myPlot
    :param pic_dir:   给了就再写一份 ``DzicsPlot.jpg`` 到这个目录——原程序
                      固定在这个路径留一张，C11 回给上位机的「检测图像地址」
                      就是它。落盘失败不影响 DZICS_PLOT 里的存档。
    :param logger:   日志回调
    :param prod_no:  本次的产品编号/名称，只用于给 CSV 副本命名；空则用 ``NA``
    :param result:   ``"OK"``/``"NG"``，只用于给 CSV 副本命名；空则由 ``lw`` 现推

    返回值：``{"ok": bool, "csv","plot","pic","excel_row","errors":[...],
    "pruned", "jpg"}``。任何一步失败都只在 errors 里留一条中文，不影响测量。

    ``"jpg"`` 是本次出图的那份 JPEG 字节（None 表示没出图）。调用方拿它可以
    把同一张图直接喂给页面，不必再从磁盘读一遍 ``DzicsPlot.jpg``——那个路径
    是固定名，连续测量时会被下一件覆盖。**它只给内存里的界面用，绝不能
    塞进 /api/* 的 JSON 响应**（bytes 会被洗成乱码字符串）。
    """
    log = _log(logger)
    out = {"ok": False, "csv": "", "plot": "", "pic": "", "excel_row": 0,
           "errors": [], "pruned": 0, "jpg": None}
    if lw is None:
        out["errors"].append("没有拿到本次测量的 lw，跳过归档")
        return out

    values = values or {}
    if not csv_path:
        csv_path = values.get("data_path") or ""

    get = getattr(cfg, "get", None)
    csv_dir = ""
    plot_dir = ""
    excel_path = ""
    if callable(get):
        csv_dir = str(get("path.csv_dir", "") or "").strip()
        plot_dir = str(get("path.plot_dir", "") or "").strip()
        excel_path = str(get("path.excel", "") or "").strip()

    stamp, _wall = _stamp(at)

    # ① 图像（先出图：出图要把 lw 的 pyplot 状态用掉，越早越干净）
    try:
        data = png_bytes or render_legacy_jpg(lw, logger=log)
        if data:
            out["jpg"] = data          # 供界面「测量图像」直接复用，落盘见下
        if data and plot_dir:
            _ensure_dir(plot_dir)
            res_tag = result or result_text(lw)
            dst = os.path.join(plot_dir, plot_name(stamp, prod_no, res_tag))
            if os.path.exists(dst):
                # 同一秒内两次测量：时间戳加毫秒，别把上一件的图覆盖掉
                dst = os.path.join(plot_dir, plot_name(
                    stamp + "_%03d" % (datetime.datetime.now().microsecond
                                       // 1000), prod_no, res_tag))
            with open(dst, "wb") as f:
                f.write(data)
            out["plot"] = dst
        elif not data:
            out["errors"].append("结果图没有生成，归档里缺 JPG")
        else:
            out["errors"].append("未配置 path.plot_dir，结果图没有落盘")

        # 原程序固定还留一张 DzicsPlot.jpg 在这个目录，C11 的「检测图像地址」
        # 指的就是它。同一份字节写两处，不重复渲染。
        if data and pic_dir:
            _ensure_dir(pic_dir)
            pic = os.path.join(pic_dir, "DzicsPlot.jpg")
            with open(pic, "wb") as f:
                f.write(data)
            out["pic"] = pic
    except Exception as e:
        out["errors"].append("结果图落盘失败：%s: %s"
                             % (e.__class__.__name__, e))
        log(out["errors"][-1])

    # ② CSV 副本（文件名 = 产品编号 + 时间 + 判定，便于现场按工件认文件）
    try:
        if csv_dir:
            dst = archive_csv(csv_path, csv_dir, at=at, prod_no=prod_no,
                              result=result or result_text(lw))
            if dst:
                out["csv"] = dst
            else:
                out["errors"].append(
                    "本次没有可归档的 CSV（来源路径 %r 不存在）" % (csv_path,))
        else:
            out["errors"].append("未配置 path.csv_dir，CSV 副本没有落盘")
    except Exception as e:
        out["errors"].append("CSV 副本失败：%s: %s" % (e.__class__.__name__, e))
        log(out["errors"][-1])

    # ③ Excel 追加
    try:
        if excel_path:
            out["excel_row"] = append_excel(excel_path, lw, at=at, logger=log)
        else:
            out["errors"].append("未配置 path.excel，Excel 没有追加")
    except Exception as e:
        out["errors"].append("Excel 追加失败：%s: %s"
                             % (e.__class__.__name__, e))
        log(out["errors"][-1])

    # ④ 容量管理
    try:
        n = prune_dir(csv_dir, logger=log) + prune_dir(plot_dir, logger=log)
        out["pruned"] = n
    except Exception as e:
        out["errors"].append("容量清理失败：%s: %s" % (e.__class__.__name__, e))

    out["ok"] = bool(out["plot"] or out["csv"] or out["excel_row"])
    if out["ok"] and out["errors"]:
        log("归档完成但有告警：%s" % "；".join(out["errors"]))
    return out


if __name__ == "__main__":
    print(luowen_log.now_str() if hasattr(luowen_log, "now_str") else "")
    print("luowen_archive 自检：仅检查常量与时间格式")
    print("  时间戳样本：", _stamp())
    print("  阈值：%g MB" % _PRUNE_LIMIT_MB)
