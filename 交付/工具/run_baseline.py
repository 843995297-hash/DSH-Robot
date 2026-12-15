# -*- coding: utf-8 -*-
"""改动前回归基线：用现场真实 CSV 冻结 main.py 的数值输出与 PLC 报文。

设计要点（为什么不能直接 import main / 直接调 run()）：
  * main.py 末尾有一条裸 main()（main.py:1058），会 bind("192.168.10.232", 19967)
    并进死循环 —— 必须剥掉。
  * main.py 的 run() 有 4 个与测量无关的副作用：
      1) connect1=True 时先发 K,1 帧、再 recv，必须联网；
      2) getData() -> data_get() 会 HTTP 下载 Example.csv；
      3) 结果写 D:\\lW_JianCe\\data_luowen\\检测数据.xlsx；
      4) plotAll() 会 plt.show() 阻塞并 savefig 到 D://lW_JianCe//...
    本脚本把 main.py exec 进一个独立 globals 字典后：
      * 用 g['data_get'] = 本地 CSV 解析器（逐行复刻 main.py:196-221）
      * 用 g['myPlot'] = 空实现
    再按 main.py:979-993 的真实调用顺序驱动 luowenClass，
    因此被测代码仍然是 main.py / Algrm_Luowen.py 的原文，一行未改。

用法：
    python _baseline/run_baseline.py                # 全部矩阵
    python _baseline/run_baseline.py --only main    # 只跑主基线（ratio=0.19, LeiXin=1）
    python _baseline/run_baseline.py --ratio 0.19   # 指定 ratio
"""
from __future__ import print_function

import io
import os
import sys
import json
import csv
import traceback

import matplotlib
matplotlib.use("Agg")           # 必须在 import pyplot 之前

HERE = os.path.dirname(os.path.abspath(__file__))


def _find_root(start):
    """从 start 向上找含 main.py 的目录。

    本脚本原来放在项目根的 _baseline/ 下，`ROOT = dirname(HERE)` 恰好是根；
    后来移到 交付/工具/ 就成了 交付/，于是 MAIN_PY 指向不存在的 交付/main.py。
    改成向上搜索，放哪儿都能跑。
    """
    d = start
    for _ in range(5):
        if os.path.exists(os.path.join(d, "main.py")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    raise RuntimeError("向上 5 层没找到 main.py，起始目录 %s" % start)


ROOT = _find_root(HERE)
MAIN_PY = os.path.join(ROOT, "main.py")
# main.py 依赖同目录的 Algrm_Luowen / myPlot / fileHandle，exec 时要能 import 到
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

OUT_JSON = os.path.join(HERE, "json")
OUT_MSG = os.path.join(HERE, "plc")
OUT_LOG = os.path.join(HERE, "logs")

# ---- 与 main.py:197-198 一致 ----
ServoToMM = 100.0
ReadToMM = 10000.0

# ---- 基线参数 ----
# cutD：契约写 3.0，但 main.py:382 是 `self.cutD = int(s_filer2[0][1])`，现场从 PLC
#       收到的一定是 int。传 3.0(float) 会让 main.py:275 的 `i + upD - 1` 变成 float
#       下标，data_cut / DZ_2255 直接 IndexError/TypeError。故按现场真实类型传 3。
# ratio：契约写 0.0，但 ratio=0.0 会让 Algrm_Luowen.py:51-56 的阈值退化成
#       d1=Peak1、d2=Trough1，j2_1/j2_2 找不到穿越点双双停在 0，导致
#       Algrm_Luowen.py:139 `np.polyfit(x[j2_1:j2_2], ...)` 拿到空切片 →
#       TypeError: expected non-empty vector for x。也就是 ratio=0.0 不是可运行工况。
#       main.py:974 自己的 connect1=False 默认是 0.19，luowen_measure.py:42 也是 0.19。
#       故主基线取 0.19，另把 ratio=0.0 的崩溃如实留档。
BASE = {
    "jianju": 1.6,
    "cutD": 3,
    "numL": 2,
    "tanZhen": 100.0,   # main.py:95 tanzhenRead = int(str[1]) / 1000.0，对应帧值 100000
}
RATIO_MAIN = 0.19       # main.py:974 / luowen_measure.py:42 的现场默认
RATIO_CONTRACT = 0.0    # t1 契约字面值；已证退化，仅留档

PARAMS_NOTE = {
    "cutD": "契约写 3.0；按 main.py:382 的 int() 强转与现场 PLC 帧实为 int，实际传入 3",
    "ratio": "契约写 0.0，但 ratio=0.0 使 Algrm_Luowen.py:139 polyfit 空切片崩溃；主基线用 main.py:974 的 0.19",
    "tanZhen": "main.py:95 tanzhenRead = int(str[1]) / 1000.0；取 100.0（对应帧值 100000）",
    "numL": "契约 numL=2，对应 main.py:314 `num_trough_3[midTrough + cutLen]` 要取到第 3 个谷",
}

# ---- 待测数据 ----
# Example (4).csv 与 Example (4)(1).csv 字节完全相同（md5 9d05612a…）；
# DZICS_CSVDATA 下 10 个 XY_Data_*.csv 全部同一 md5（d3ee77f6…）。
# 仍全部保留执行，用来顺带验证「同输入必同输出」。
CSVS = [
    (r"D:\WeChat\xwechat_files\wxid_jec8293sq6t721_e018\msg\file\2026-10\Example (4)(1).csv", None),
    (r"D:\WeChat\xwechat_files\wxid_jec8293sq6t721_e018\msg\file\2026-10\Example (3).csv", None),
    (r"D:\WeChat\xwechat_files\wxid_jec8293sq6t721_e018\msg\file\2026-10\Example (4).csv",
     "dup of Example (4)(1).csv (md5 9d05612ad4c777b7b8cbf2ec670eacf7)"),
    (r"D:\lW_JianCe\DZICS_CSVDATA\XY_Data_2026_10_29_11_28_13.csv", None),
    (r"D:\lW_JianCe\DZICS_CSVDATA\XY_Data_2026_10_30_00_53_27.csv",
     "dup of XY_Data_2026_10_29_11_28_13.csv (md5 d3ee77f62c431d84f334010e80556a55)"),
]


def slug(path):
    name = os.path.splitext(os.path.basename(path))[0]
    out = []
    for ch in name:
        if ch.isalnum() or ch in "-_":
            out.append(ch)
        else:
            out.append("_")
    s = "".join(out)
    while "__" in s:
        s = s.replace("__", "_")
    return s.strip("_")


class _NoPlot(object):
    """替掉 myPlot：plotAll/firstPlot 全部不做（避免 plt.show 阻塞与 savefig 落盘）。"""

    def data_plotAll(self, *a, **k):
        return None

    def firstPlot(self, *a, **k):
        return None


def load_main_module():
    """exec main.py（剥掉末尾裸 main()），返回模块 globals 字典。"""
    src = io.open(MAIN_PY, encoding="utf-8").read()
    # 只删「整行就是 main()」的调用；main.py 里仅有末尾一处（main.py:1058）
    lines = [ln for ln in src.split("\n") if ln.strip() != "main()"]
    removed = len(src.split("\n")) - len(lines)
    assert removed >= 1, "未找到末尾裸 main()，main.py 结构已变，请复核再跑"
    g = {"__name__": "main_baseline", "__file__": MAIN_PY}
    exec(compile("\n".join(lines), MAIN_PY, "exec"), g)
    g["myPlot"] = _NoPlot()
    return g


def make_loader(g, path):
    """返回一个 data_get 的替代实现：逐行复刻 main.py:196-221。

    与原文的唯一差异：main.py:207 的 `if list[1] != '':` 没有长度保护，
    畸形短行会 IndexError；这里加 len(row) > 1，仅在畸形行上行为不同
    （本批 5 个 CSV 实测无畸形行，两者结果一致）。
    """

    def data_get():
        with open(path, "rb") as f:
            raw = f.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gbk", "ignore")

        List_Data = []
        for row in csv.reader(text.splitlines()):
            if len(row) > 1 and row[1] != "":
                List_Data.append(row[1].split(","))

        x_data = []
        y_data = []
        fisrt = True
        x_f = 0
        convertToNum = g["convertToNum"]
        for lst in List_Data:
            sl = lst[0].split(";")
            if len(sl) < 2:
                continue
            ok1, num = convertToNum(sl[1])
            if ok1 and num > -999998:
                if fisrt:
                    fisrt = False
                    x_f = float(sl[0])
                x_data.append(abs(float(sl[0]) - x_f) / ServoToMM)
                y_data.append(num / ReadToMM)
        return x_data, y_data

    return data_get


def build_para(g, LeiXin, ratio):
    """照 main.py:962-975 的 connect1=False 分支构造参数对象（只把 ratio 参数化）。"""
    para1 = g["paraClass"]()
    para1.luoDiGao = [300, -300, 0]
    para1.luoZhongGao = [300, -300, 0]
    para1.luoDingGao = [300, -300, 0]
    para1.luoGaoCha = [10, 0, 0]
    para1.luoJianju = [10, 0, 0]
    para1.luoJiajiao1 = [0, 0, 0]
    para1.luoJiajiao2 = [0, 0, 0]
    para1.luoJiajiao3 = [0, 0, 0]

    para1.jianju = BASE["jianju"]
    para1.cutD = BASE["cutD"]
    para1.numL = BASE["numL"]
    para1.ratio = ratio
    para1.LeiXin = LeiXin
    para1.tanZhen = BASE["tanZhen"]
    return para1


def plc_payload(lw1):
    """逐字复刻 main.py:1035-1043（PLC 契约，改动时这一串必须逐字段不变）。"""
    send_str_plc = "E," + str(int(lw1.OKNG_All)) + ";" + str(int(lw1.OKNG_Each[0])) + "," + str(
        int(lw1.OKNG_Each[1])) + "," + str(
        int(lw1.OKNG_Each[2])) + "," + str(int(lw1.OKNG_Each[3])) + "," + str(int(lw1.OKNG_Each[4])) + "," + str(
        int(lw1.OKNG_Each[5])) + "," + str(int(lw1.OKNG_Each[6])) + "," + str(int(lw1.OKNG_Each[7])) + ";" \
                   + str(int(lw1.sendLuoDiGao * 1000)) + "," + str(int(lw1.sendLuoZhongGao * 1000)) + "," + str(
        int(lw1.sendLuoDingGao * 1000)) + "," + str(int(lw1.sendLuoGaoCha * 1000)) + "," + str(
        int(lw1.sendLuoJianju * 1000)) + "," + str(
        int(lw1.sendLuoJiaJiao1 * 1000)) + "," + str(int(lw1.sendLuoJiaJiao2 * 1000)) + "," + str(
        int(lw1.sendLuoJiaJiao3 * 1000))
    return send_str_plc


def sanwei_payload(lw1):
    """逐字复刻 main.py:996-1000（回上位机 3D 的那一帧，非 PLC）。

    只作留档：它不是 PLC 契约，但同属下游接口，改动时一起比对。
    """
    return "K,2;" + str("%.4f" % lw1.sendLuoDiGao) + "," + str("%.4f" % lw1.sendLuoZhongGao) + "," + str(
        "%.4f" % lw1.sendLuoDingGao) + "," + str("%.4f" % lw1.sendLuoGaoCha) + "," + str(
        "%.4f" % lw1.sendLuoJianju) + "," + str(
        "%.4f" % lw1.sendLuoJiaJiao1) + "," + str("%.4f" % lw1.sendLuoJiaJiao2) + "," + str(
        "%.4f" % lw1.sendLuoJiaJiao3)


def r6(v):
    try:
        return round(float(v), 6)
    except (TypeError, ValueError):
        return None


def tri(x):
    """result[3]/result[4] 这类三元素列表，安全转 JSON。"""
    try:
        return [r6(v) for v in x]
    except TypeError:
        return None


def snap(lw1, rec):
    """把 lw1 当前的中间状态全部抄进 rec（每步之后都调，失败也留证）。"""
    if lw1.original_data is not None:
        x_data, y_data = lw1.original_data
        rec["n_points"] = len(x_data)
        if len(x_data) > 1:
            rec["x_span"] = r6(x_data[-1] - x_data[0])
            rec["dx_mean"] = r6((x_data[-1] - x_data[0]) / (len(x_data) - 1))
        else:
            rec["x_span"] = 0.0
            rec["dx_mean"] = 0.0
        rec["x_min"] = r6(min(x_data)) if x_data else None
        rec["x_max"] = r6(max(x_data)) if x_data else None
        rec["y_min"] = r6(min(y_data)) if y_data else None
        rec["y_max"] = r6(max(y_data)) if y_data else None

    if lw1.original_PT is not None:
        rec["peak_idx"] = [int(v) for v in lw1.original_PT[0]]
        rec["trough_idx"] = [int(v) for v in lw1.original_PT[1]]
        rec["peak_count"] = len(rec["peak_idx"])
        rec["trough_count"] = len(rec["trough_idx"])
    if lw1.new_PT is not None:
        rec["new_peak_idx"] = [int(v) for v in lw1.new_PT[0]]
        rec["new_trough_idx"] = [int(v) for v in lw1.new_PT[1]]
    if lw1.new_data is not None:
        rec["new_n_points"] = len(lw1.new_data[0])
        if lw1.new_data[0]:
            rec["new_x_min"] = r6(min(lw1.new_data[0]))
            rec["new_x_max"] = r6(max(lw1.new_data[0]))
    if lw1.transition is not None:
        rec["transition"] = [[r6(v) for v in lw1.transition[0]],
                             [r6(v) for v in lw1.transition[1]]]
    if lw1.cross is not None:
        rec["cross"] = [[r6(v) for v in seg] for seg in lw1.cross]

    rec["result_0_LuoDingGao"] = r6(lw1.result[0])
    rec["result_1_LuoDiGao"] = r6(lw1.result[1])
    rec["result_2_LuoGaoCha"] = r6(lw1.result[2])
    rec["result_3_JiaJiao1"] = tri(lw1.result[3])
    rec["result_4_JiaJiao2"] = tri(lw1.result[4])
    rec["result_5_Jianju"] = r6(lw1.result[5])
    rec["result_6_LuoZhongGao"] = r6(lw1.result[6])

    for name in ("sendLuoDiGao", "sendLuoZhongGao", "sendLuoDingGao",
                 "sendLuoGaoCha", "sendLuoJianju", "sendLuoJiaJiao1",
                 "sendLuoJiaJiao2", "sendLuoJiaJiao3"):
        v = getattr(lw1, name, None)
        rec["send" + name[4:]] = r6(v)

    rec["OKNG_All"] = int(lw1.OKNG_All)
    rec["OKNG_Each"] = [int(v) for v in lw1.OKNG_Each]


def run_one(g, path, dup_note, LeiXin, ratio):
    """按 main.py:979-993 的顺序驱动一遍；任一步抛异常都保留已算出的中间量。"""
    rec = {
        "source_file": path,
        "dup_note": dup_note,
        "leiXin": LeiXin,
        "ratio": ratio,
        "params": dict(BASE, LeiXin=LeiXin, ratio=ratio),
        "params_note": PARAMS_NOTE,
        "ok": False,
        "failed_stage": None,
        "error": None,
        "traceback": None,
    }

    g["data_get"] = make_loader(g, path)
    stage = "getData"
    try:
        para1 = build_para(g, LeiXin, ratio)
        lw1 = g["luowenClass"]([para1.jianju, para1.cutD, para1.numL, para1.ratio,
                                para1.LeiXin, para1.tanZhen])
        lw1.getData()
        snap(lw1, rec)

        if LeiXin == 1:
            for stage, fn in (("findPeakTrough", lw1.findPeakTrough),
                              ("cutData", lw1.cutData),
                              ("getLuoGao", lw1.getLuoGao),
                              ("getLuoJiajiao", lw1.getLuoJiajiao),
                              ("getLuoShuiping", lw1.getLuoShuiping),
                              ("getBuchang", lambda: lw1.getBuchang(para1))):
                stage_name = stage
                fn()
                snap(lw1, rec)
        else:
            for stage, fn in (("DZ_2255", lw1.DZ_2255),
                              ("getBuchang_2055", lambda: lw1.getBuchang_2055(para1))):
                stage_name = stage
                fn()
                snap(lw1, rec)

        stage = "updataFinalResult"
        lw1.updataFinalResult(para1)
        snap(lw1, rec)

        rec["plc_payload"] = plc_payload(lw1)
        rec["sanwei_payload"] = sanwei_payload(lw1)
        rec["ok"] = True
    except Exception as e:
        rec["failed_stage"] = stage
        rec["error"] = "%s: %s" % (e.__class__.__name__, e)
        rec["traceback"] = traceback.format_exc()
    return rec


def main(argv):
    only_ratio = None
    if "--ratio" in argv:
        only_ratio = float(argv[argv.index("--ratio") + 1])
    only_mode = None
    if "--only" in argv:
        only_mode = argv[argv.index("--only") + 1]

    for d in (OUT_JSON, OUT_MSG, OUT_LOG):
        if not os.path.isdir(d):
            os.makedirs(d)

    g = load_main_module()
    import scipy
    import openpyxl
    env = {
        "python": sys.version.split()[0],
        "numpy": g["np"].__version__,
        "scipy": scipy.__version__,
        "matplotlib": matplotlib.__version__,
        "openpyxl": openpyxl.__version__,
        "platform": sys.platform,
    }
    print("[env]", json.dumps(env, ensure_ascii=False))

    # 矩阵：主基线(0.19/LeiXin1)、契约字面值(0.0/LeiXin1)、LeiXin=2(0.19)
    modes = [
        ("main", RATIO_MAIN, 1),
        ("ratio0", RATIO_CONTRACT, 1),
        ("leinix2", RATIO_MAIN, 2),
    ]
    if only_ratio is not None:
        modes = [m for m in modes if m[1] == only_ratio]
    if only_mode is not None:
        modes = [m for m in modes if m[0] == only_mode]

    summary = []
    for mode, ratio, LeiXin in modes:
        for path, dup in CSVS:
            if not os.path.exists(path):
                print("[skip] 不存在:", path)
                summary.append({"mode": mode, "source_file": path,
                                "ok": False, "error": "file not found"})
                continue
            tag = "%s__%s_r%s_L%d" % (slug(path), mode, ratio, LeiXin)
            log_path = os.path.join(OUT_LOG, tag + ".log")
            old = sys.stdout
            buf = io.StringIO()
            sys.stdout = buf
            try:
                rec = run_one(g, path, dup, LeiXin, ratio)
            except Exception as e:              # load_main_module 之外的兜底
                rec = {"source_file": path, "mode": mode, "ok": False,
                       "error": "%s: %s" % (e.__class__.__name__, e),
                       "traceback": traceback.format_exc()}
            finally:
                sys.stdout = old
                io.open(log_path, "w", encoding="utf-8").write(buf.getvalue())

            rec["mode"] = mode
            rec["env"] = env
            io.open(os.path.join(OUT_JSON, tag + ".json"), "w", encoding="utf-8").write(
                json.dumps(rec, ensure_ascii=False, indent=2))

            if rec.get("ok"):
                io.open(os.path.join(OUT_MSG, tag + ".txt"), "w", encoding="utf-8").write(
                    rec["plc_payload"] + "\n" + rec["sanwei_payload"] + "\n")
                print("[ok]   %-30s n=%-5s peak=%-3s trough=%-3s  %s"
                      % (tag, rec.get("n_points"), rec.get("peak_count"),
                         rec.get("trough_count"), rec["plc_payload"]))
            else:
                print("[FAIL] %-30s at %-18s %s"
                      % (tag, rec.get("failed_stage"), rec.get("error")))
            summary.append(rec)

    io.open(os.path.join(HERE, "run_summary.json"), "w", encoding="utf-8").write(
        json.dumps({
            "env": env,
            "records": [{"mode": r.get("mode"), "source_file": r.get("source_file"),
                         "leiXin": r.get("leiXin"), "ratio": r.get("ratio"),
                         "ok": r.get("ok"), "failed_stage": r.get("failed_stage"),
                         "error": r.get("error"), "n_points": r.get("n_points"),
                         "peak_count": r.get("peak_count"),
                         "trough_count": r.get("trough_count"),
                         "plc_payload": r.get("plc_payload")} for r in summary],
        }, ensure_ascii=False, indent=2))

    bad = [r for r in summary if not r.get("ok")]
    print("\n[done] %d 条记录，%d 条失败（失败原因已写进各自 JSON 的 traceback）"
          % (len(summary), len(bad)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
