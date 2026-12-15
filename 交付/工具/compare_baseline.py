# -*- coding: utf-8 -*-
"""改动后逐字段比对：拿当前 main.py 的输出对比 _baseline 冻结的基线。

用法（推荐：两个位置参数，旧基线目录在前、新结果目录在后）：
    python _baseline/compare_baseline.py _baseline\json _baseline_after\json
    python _baseline/compare_baseline.py                       # 自检：拿基线跟自己比，应当全 PASS
    python _baseline/compare_baseline.py --dir _baseline_after\json   # 只给新目录，旧目录取本目录 json/
    python _baseline/compare_baseline.py --mode ratio0         # 比对其它模式
    python _baseline/compare_baseline.py --tol 1e-6            # 改浮点容差

判定口径（README §9）：
  * plc_payload / sendLuo* / OKNG_* 有任何变化 → FAIL（PLC 契约与判定结论不可变）
  * peak_idx / trough_idx / result[*] / cross 变化 → 允许，但要列出并需人工解释
  * 其余字段变化 → 告警

有 FAIL 时非零退出。
"""
from __future__ import print_function

import io
import os
import sys
import json
import glob
import argparse

HERE = os.path.dirname(os.path.abspath(__file__))

# PLC 硬契约字段：一个字符都不能变
HARD_FIELDS = [
    "plc_payload", "sanwei_payload",
    "sendLuoDiGao", "sendLuoZhongGao", "sendLuoDingGao", "sendLuoGaoCha",
    "sendLuoJianju", "sendLuoJiaJiao1", "sendLuoJiaJiao2", "sendLuoJiaJiao3",
    "OKNG_All", "OKNG_Each",
]
# 允许变化、但必须逐条列出供人工解释
SOFT_FIELDS = [
    "peak_idx", "trough_idx", "peak_count", "trough_count",
    "new_peak_idx", "new_trough_idx", "new_n_points", "new_x_min", "new_x_max",
    "cross", "transition",
    "result_0_LuoDingGao", "result_1_LuoDiGao", "result_2_LuoGaoCha",
    "result_3_JiaJiao1", "result_4_JiaJiao2", "result_5_Jianju",
    "result_6_LuoZhongGao",
]
# 数据解析自检：变了说明连 CSV 都没解析对
PARSE_FIELDS = ["n_points", "x_span", "dx_mean", "x_min", "x_max", "y_min", "y_max"]


def num_eq(a, b, tol):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= tol
    return a == b


def deep_eq(a, b, tol):
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return False
        return all(deep_eq(x, y, tol) for x, y in zip(a, b))
    return num_eq(a, b, tol)


def short(v, limit=110):
    s = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
    if s is None:
        return "null"
    return s if len(s) <= limit else s[:limit] + "…"


def load(path):
    try:
        return json.load(io.open(path, encoding="utf-8"))
    except (IOError, OSError, ValueError):
        return None


def resolve_dir(p):
    """目录解析：绝对路径直接用；相对路径依次试 cwd、仓库根、_baseline 自身。"""
    if not p:
        return p
    cands = [p]
    if not os.path.isabs(p):
        cands.append(os.path.join(os.path.dirname(HERE), p))
        cands.append(os.path.join(HERE, p))
    for c in cands:
        if os.path.isdir(c):
            return os.path.abspath(c)
    return os.path.abspath(p)


def main(argv):
    # 位置参数：第一个=旧基线目录，第二个=新结果目录（都可不填）
    positional = [a for a in argv if not a.startswith("-")]
    flags = []
    skip = False
    for i, a in enumerate(argv):
        if skip:
            skip = False
            continue
        if a in ("--dir", "--mode", "--tol"):
            flags.append(a)
            flags.append(argv[i + 1])
            skip = True
        elif a.startswith("-"):
            flags.append(a)

    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--dir", default=None)
    ap.add_argument("--mode", default="main")
    ap.add_argument("--tol", type=float, default=1e-9)
    ap.add_argument("--quiet", action="store_true")
    ns = ap.parse_args(flags)

    # 位置参数覆盖 --dir
    old_dir = positional[0] if len(positional) >= 1 else None
    new_dir = positional[1] if len(positional) >= 2 else None
    if new_dir is None:
        new_dir = ns.dir

    baseline_dir = resolve_dir(old_dir) if old_dir else os.path.join(HERE, "json")
    if not os.path.isdir(baseline_dir):
        print("[ERR] 找不到基线目录 %s，先跑 run_baseline.py" % baseline_dir)
        return 1

    pat = os.path.join(baseline_dir, "*__%s_*.json" % ns.mode)
    base_files = sorted(glob.glob(pat))
    if not base_files:
        print("[ERR] %s 下没有 mode=%s 的基线记录" % (baseline_dir, ns.mode))
        return 1

    target_dir = resolve_dir(new_dir) if new_dir else baseline_dir   # 默认与自身比（自检应当全 PASS）
    if not os.path.isdir(target_dir):
        print("[ERR] 找不到新结果目录 %s" % target_dir)
        return 1

    hard_diffs, soft_diffs, parse_diffs, notes = [], [], [], []
    checked = 0

    for bf in base_files:
        name = os.path.basename(bf)
        base = load(bf)
        if base is None:
            notes.append(("SKIP", name, "基线 JSON 无法解析"))
            continue
        tf = os.path.join(target_dir, name)
        if not os.path.exists(tf):
            notes.append(("MISSING", name, "目标目录缺少同名记录：%s" % target_dir))
            continue
        tgt = load(tf)
        if tgt is None:
            notes.append(("SKIP", name, "目标 JSON 无法解析"))
            continue
        checked += 1

        for field in HARD_FIELDS:
            if field not in base:
                continue
            bv, tv = base.get(field), tgt.get(field)
            if not deep_eq(bv, tv, ns.tol):
                hard_diffs.append((name, field, bv, tv))
        for field in SOFT_FIELDS:
            if field not in base:
                continue
            bv, tv = base.get(field), tgt.get(field)
            if not deep_eq(bv, tv, ns.tol):
                soft_diffs.append((name, field, bv, tv))
        for field in PARSE_FIELDS:
            if field not in base:
                continue
            bv, tv = base.get(field), tgt.get(field)
            if not deep_eq(bv, tv, ns.tol):
                parse_diffs.append((name, field, bv, tv))

        # 顺带核对：基线自检时两组 dup 是否仍一致
        if base.get("ok") is False and tgt.get("ok") is True:
            notes.append(("FIXED", name, "基线是崩溃记录，现在跑通了 —— 属有意修复，需人工确认"))
        elif base.get("ok") is True and tgt.get("ok") is False:
            hard_diffs.append((name, "ok", True,
                               "现在崩了: %s at %s" % (tgt.get("error"), tgt.get("failed_stage"))))

    print("=" * 78)
    print("基线比对  mode=%s  tol=%g" % (ns.mode, ns.tol))
    print("  基线目录: %s" % baseline_dir)
    print("  对比目录: %s" % target_dir)
    print("  记录数: %d 条基线, %d 条实际比对" % (len(base_files), checked))
    print("=" * 78)

    def dump(title, rows, tag):
        if not rows:
            print("\n[%s] 无差异 (%d)" % (tag, 0))
            return
        print("\n[%s] %d 处差异" % (tag, len(rows)))
        for name, field, bv, tv in rows:
            print("  %-46s %-24s" % (name[:46], field))
            print("      基线: %s" % short(bv))
            print("      现在: %s" % short(tv))

    dump("解析层", parse_diffs, "PARSE")
    dump("PLC 硬契约", hard_diffs, "HARD")
    dump("算法结果", soft_diffs, "SOFT")

    if notes and not ns.quiet:
        print("\n[NOTE] %d 条" % len(notes))
        for tag, name, msg in notes:
            print("  %-8s %-46s %s" % (tag, name[:46], msg))

    fail = len(hard_diffs) + len(parse_diffs)
    print("\n" + "-" * 78)
    if fail:
        print("结论: FAIL —— %d 处硬契约/解析差异，%d 处算法结果差异，%d 条备注"
              % (len(hard_diffs), len(soft_diffs), len(parse_diffs)))
        print("      硬契约差异不允许；解析差异说明 CSV 都没读对。请先修这些。")
        return 1
    if soft_diffs:
        print("结论: SOFT-DIFF —— 硬契约全部一致，但 %d 处算法结果变化，"
              "需在提交说明里逐条给出物理解释。" % len(soft_diffs))
        return 0
    print("结论: PASS —— 全部字段与基线一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
