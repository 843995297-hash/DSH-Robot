# 本目录已过期，请勿用于回归比对

本目录的 5 个基线 JSON 是 **2026-11 之前** 导出的，之后 `main.py` 的 `trimLeadIn`
改为按 `n_points` 裁剪（`Example (3).csv` 有效点数 919 → 771），导致：

- `peak_count` / `trough_count` / `new_n_points` 等硬契约字段全部对不上；
- 拿它比对会得到 `FAIL 25 处硬契约差异，27 处算法结果差异` 的**假失败**。

**当前有效基线**：`../回归基线_golden_20261213/`（5 份，与现 `main.py` 同版本自洽）。

用法：

```bash
# 1) 生成实测结果到 交付/工具/json/
python 交付/工具/run_baseline.py

# 2) 与 golden 比对（不要把第一个参数换成本目录）
python 交付/工具/compare_baseline.py 交付/回归基线_golden_20261213 交付/工具/json
```

两份脚本的 `ROOT` 由 `_find_root()` 向上搜索 `main.py` 得到，放在任意层级都能跑。
