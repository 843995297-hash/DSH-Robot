# 方案B 修复规格与回归口径（t1 交付物）

> 范围：只定义 `main.py::data_cut`（①）与牙高门限（②）的**可验收行为**，不改代码。
> 依据：`main.py:758-796`、`main.py:937-954`、`main.py:884-934`、`main.py:1302-1306`、
> `Algrm_Luowen.py:445-462`（`LuoGao`）、`Algrm_Luowen.py:209-268`（`LuoJiajiao` 消费 `new_PT`）。
> 所有数字均为本机实测（Python 3.13.14 / numpy 2.5.4 / scipy 1.18.1）。

---

## 0. 现状（改造前实测，作为「必须消失」的对照）

`data_cut` 当前实现（`main.py:758-796`）有三个独立缺陷，已逐字复现：

| 情形 | 触发条件 | 改造前实测异常 |
|---|---|---|
| A 零命中 | `luoGao=jianju*0.8` 的 `[0.4, 1.6]` 带内没有任何峰满足 | `UnboundLocalError: cannot access local variable 'stIndex_p' where it is not associated with a value`（`main.py:776`） |
| B 峰谷错配 | 峰落在最后一个谷之后，`iBetween` 静默 `return 0` | `IndexError: list index out of range`（`main.py:778`，`stIndex_t` 被错算） |
| C 下标越界 | `stIndex_p = i + upD - 1` 超出峰/谷表 | `IndexError: index 14 is out of bounds for axis 0 with size 9`（`main.py:777`） |

复现命令（真实数据，非造假）：

```bash
# A：jianju=0.7 -> luoGao=0.56 -> 带 0.224~0.896，全部真牙高 ~1.2 超上限
# A2：jianju=4.0 -> 带 1.28~5.12，下限过高
# C：jianju=1.6, cutD=9 -> stIndex_p=14 > len(peaks)-1=8
python <probe>   # 见 §5 探针清单
```

**额外实测（重要，影响验收预期）**：`main.py:785-796` 是 `return` 之后的**不可达死代码**（`peakList`/`troughList`/`x_now`/`y_now` 一段）。改造时一并删除，零行为风险。

---

## 1. ① `data_cut` 的边界保护与零命中兜底

### 1.1 输入/输出契约（不得变）

- 签名保持 `data_cut(x_data, y_data, upD, lw)`，返回二元组 `(x_cut, y_cut)`。
- `cutData`（`main.py:1302-1306`）只消费这两个返回值；`new_PT` 由下游 `data_luowen` 重新求峰谷，**不由 `data_cut` 产出**。因此**不要**为了"顺手"改成返回四元组。
- 不得修改 `iBetween`（`main.py:957-962`）：它同时被 `getLuoShuiping`（`main.py:1361-1373`）使用，且那段代码依赖 `j+1 >= len(...)` 判据；把 `iBetween` 的兜底返回值从 `0` 改成 `-1` 会让 `getLuoShuiping` 静默索引 `troughs[-1]`，属于新缺陷。

### 1.2 三条必须实现的行为

**行为 A —— 零命中：抛业务异常，绝不落到未赋值变量**

- 判定：遍历完全部峰后无任何命中。
- 必须 `raise ValueError(...)`，异常消息**必须**包含：门限下界、上界、峰数、H、样本数。建议文案（可微调，字段必须齐）：

  ```
  data_cut: 牙高门限 0.2240~0.8960 在 20 个峰上无命中（H=0.5600，样本 20，jianju=0.7000）
  ```
- 禁止：`stIndex_p = None` 后继续往下走、`try/except` 吞掉、返回空切片、返回 `(x_data, y_data)` 全量。
- 验收：`jianju=0.7` 跑 `Example.csv` 得到 `ValueError` 且消息含 `牙高门限` 与具体数值；**不再**出现 `UnboundLocalError`。

**行为 B —— 峰谷错配：跳过该峰，不静默配对**

- 判定（每个峰 `p = peaks[i]`，逐个独立判断，命中即 `break`，不命中则 `continue` 到下一个峰）：
  - `p < troughs[0]`（峰在所有谷之前）→ `continue`
  - `p > troughs[-1]`（峰在最后一个谷之后）→ `continue`
  - `j = iBetween(troughs, p)` 后 `j + 1 >= len(troughs)` → `continue`
- 理由：`iBetween` 越界时返回 `0`，等于把该峰错配到**第 0 个谷**，算出的牙高是假值（实测：末峰错配后 `a1=-0.7529`、`a2=-0.7071`，两个都负，必然不命中，但若符号偶然为正就会产出错误牙高）。
- 验收：构造 `troughs` 缺末谷的数据跑 `data_cut`，得到 `ValueError`（零命中）而非 `IndexError`。

**行为 C —— 下标越界：先钳位，再校验可消费性**

- 钳位（必须）：
  ```
  st_p = min(max(hit_i + upD - 1, 0), len(peaks) - 1)
  st_t = min(max(hit_j + upD - 1, 0), len(troughs) - 1)
  ```
  说明：`hit_i` 是命中峰在**峰表**中的序号，`st_p` 是切片起点在**峰表**中的序号——两者语义不同，原代码 `nums1 = stIndex_p` 这行无消费者，可直接删除。
- 钳位后校验（必须，防止"钳到表尾"产出过短切片）：
  - `len(peaks) - st_p < 2` 或 `len(troughs) - st_t < 2` → `raise ValueError`（消息含 `st_p`、`st_t`、`len(peaks)`、`len(troughs)`）
  - `peakNum = peaks[st_p]`；`len(x_data) - peakNum < PEAKS_MIN_COUNT`（现有常量 `6`，`main.py:53`）→ `raise ValueError`（消息含 `peakNum`、剩余点数、`PEAKS_MIN_COUNT`）
- 返回：`return x_data[peakNum:], y_data[peakNum:]`（与原实现一致，**只切 x/y，不切峰谷表**）。
- 验收：`jianju=1.6, cutD=9` 不再抛 `IndexError`；要么正常返回，要么抛带上下文的 `ValueError`。

### 1.3 允许的附带清理（零行为风险）

- 删除 `main.py:785-796` 死代码。
- 删除逐峰 `print(ptk_1, tk_1, tk_2)` / `print(luoGao)` / `print("hellloo")`（现场日志噪声），改为命中时打 1 行摘要（含 `H`、门限、`hit_i`、`peakNum`）。**不影响任何回归字段**（`compare_baseline.py` 不解析 stdout）。

---

## 2. ② 牙高合格门限改用实测牙高

### 2.1 替换点

`main.py:759` 的 `luoGao = lw.para[0] * 0.8` —— **这是唯一的替换点**。`jianju` 仍是螺距参数，参与 `data_luowen` 的 `distance` 与 `result[5]`，不参与门限。

### 2.2 H 的计算公式（必须逐条实现）

```
输入：lw.original_PT[0]（峰下标表）、lw.original_PT[1]（谷下标表）、lw.original_data[1]（y）

1) 取样本：对每个峰 p（按峰表顺序）：
     j = iBetween(troughs, p)
     若 p < troughs[0] 或 p > troughs[-1] 或 j+1 >= len(troughs) → 跳过
     a1 = y[p] - y[troughs[j]]
     a2 = y[p] - y[troughs[j+1]]
     若 a1 > 0 且 a2 > 0 → amps.append(min(a1, a2))
2) 分档：对 amps 升序做二类 Otsu（类间方差最大处的阈值 t）
3) H = 上类（amp > t）的中位数；若上类为空 → H = amps[len//2:]
4) 门限：lo = 0.4 * H，hi = 1.6 * H
```

- 用 `min(a1, a2)` 而非只看 `a1`：实测两种口径在 6 份数据上**首命中点完全一致**（见 §2.5），但 `min` 更保守，且与命中判据（`a1`、`a2` 都要在带内）同构。
- Otsu 用纯 numpy 实现（不要新增依赖；scipy 已可用但没必要）。

### 2.3 降级与报错（必须区分三种）

| 样本数 | 行为 |
|---|---|
| `len(amps) == 0` | `raise ValueError("data_cut: 实测牙高样本为空（峰 %d 谷 %d），牙型几何不成立")` |
| `len(amps) == 1` | `H = amps[0]`，**打印告警**一行（`data_cut: 实测牙高只有 1 个样本，H=%.4f 置信度低`），继续 |
| `len(amps) >= 2` | 走 §2.2 的 Otsu |

- `H <= 0`（数值上不该出现，但必须挡）→ `raise ValueError`。
- **无合格牙形**的报错与 §1.2 行为 A 共用同一条消息模板，字段里带上 `H` 与样本数，便于现场区分「门限太窄」还是「根本没牙」。

### 2.4 0.4 / 1.6 系数：保留

**结论：保留 `lo=0.4H`、`hi=1.6H`，不改成其它系数。** 依据：

1. 带宽容差 4 倍，正是为了吸收「同一件上牙高不一致」。实测 Example.csv 真牙高 1.1246~1.3097（跨度 16%），5 份现场件 0.9756~1.0788 量级；4 倍带绰绰有余。
2. 换成更窄的带（如 0.8~1.2）会在 5 份基线上改变命中点 → 破坏回归基线。实测 0.4/1.6 + 实测 H 在 6 份数据上首命中点与旧门限**逐一相同**（§2.5）。
3. 系数不随 `jianju` 变，语义变成「相对本件实测牙高的容差」，这才是方案 B 要的物理含义。

### 2.5 零回归影响证据（关键验收依据）

`H` 用 §2.2 口径算，与旧门限 `jianju*0.8 = 1.28`（`lo=0.5120 hi=2.0480`）对比首命中峰序号：

| 数据 | 峰/谷 | H（v1: 只看 a1） | H（v2: min(a1,a2)） | 旧门限命中 i | 新门限命中 i |
|---|---|---|---|---|---|
| Example.csv | 9/9 | 1.2726 (n=9) | 1.2127 (n=4) | 6 | **6** |
| Example (3).csv | 18/17 | 1.0926 (n=18) | 1.0750 (n=18) | 3 | **3** |
| Example (4)(1).csv | 18/16 | 1.0307 (n=18) | 1.0247 (n=17) | 3 | **3** |
| Example (4).csv | 18/16 | 1.0307 (n=18) | 1.0247 (n=17) | 3 | **3** |
| XY_Data_2026_10_29_11_28_13.csv | 13/14 | 0.9720 (n=13) | 0.9652 (n=12) | 2 | **2** |
| XY_Data_2026_10_30_00_53_27.csv | 13/14 | 0.9720 (n=13) | 0.9652 (n=12) | 2 | **2** |

> **`n` 列的口径说明（implementer 实测后补，避免 verifier 逐格比对误判）**：上表 `n` 是按「只跳过 `j+1>=len(troughs)`」统计的；`main.py:measuredLuoGao` 按 §2.2 字面还额外跳过 `p<troughs[0]` 与 `p>troughs[-1]` 两侧越界峰，故实际 `n` 为 **16 / 15 / 11**（对应 `Example (3)` / `Example (4)` / `XY_*`），`H` 相差 ≤6e-4（如 `Example (3)`：1.0746 vs 表内 1.0750）。**两种口径在 5 份基线上首命中峰序号完全相同**（3/3/3/3/2/2），对切片起点与回归数值零影响；`H` 仅作门限基准，其末位差异不会改变命中判定。verifier 请按"首命中序号 + 最终 12 个 HARD 字段"判定，不要用 `n` 或 `H` 的字面值做硬断言。

`want = i + cutD - 1` 在 6 份数据上**全部落在 `[0, len(peaks)-1]` 内**（Example.csv want=8/len=9；其余 want=5 或 4）→ **§1.2 行为 C 的钳位分支在正常件上零触发**，这也是它不会改变既有数值的证明。

### 2.6 端到端实测（**完整规格版** `data_cut` 注入内存后，真实 `main.py` 链路）

下面这组数字是**按本文档 §1.2 + §2.2 全部条款实现**（含 `p<T[0]`/`p>T[-1]` 跳过、钳位、钳位后剩余点数守卫）后实测的：

| 参数（Example.csv） | 峰/谷 | H（n） | 带 | 命中 i/j | st_p/st_t | `data_cut` 结果 |
|---|---|---|---|---|---|---|
| jianju=0.70, cutD=3, numL=2 | 20/19 | 1.1182 (11) | 0.4473~1.7891 | 14 / 13 | 16 / 15 | **OK**，`peakNum=599`，剩余 151 点 |
| jianju=0.70, cutD=9, numL=2 | 20/19 | — | — | — | 钳到 19 / 18 | `ValueError: 钳位后切片不足（st_p=19 st_t=18 peaks=20 troughs=19）` |
| jianju=1.60, cutD=3, numL=2 | 9/9 | 1.2127 (4) | 0.4851~1.9403 | 6 / 6 | 8 / 8 | `ValueError: 钳位后切片不足（st_p=8 st_t=8 peaks=9 troughs=9）` |
| jianju=1.60, cutD=9 / 18 | 9/9 | — | — | — | 钳到 8 / 8 | 同上 |

继续往下走（jianju=0.70, cutD=3 那组）：

```
cutData        OK
getLuoGao      OK
getLuoJiajiao  ValueError: LuoJiajiao: j5 拟合窗口 0..62 非单调（反向累计 2.386100 > 容差 0.124410，超范围 1.244100）
```

jianju=0.99, cutD=3, numL=2（H=1.1326，带 0.4531~1.8122）：`cutData` OK、`getLuoGao` OK、`getLuoJiajiao` → **ValueError: `j3` 拟合窗口 0..34 非单调（反向累计 1.230000 > 容差 0.122670）**。

→ **① 的目标达成了**：零命中/越界全部变成带上下文的 `ValueError`，`UnboundLocalError` 与裸 `IndexError` 消失；`jianju=0.7` 时 `data_cut` 本身也能正常切出 151 点。**但 Example.csv 的完整测量链仍然跑不通**，卡点转移到 `getLuoJiajiao` 的单调性校验。详见 §4。

> **注意 §1.2 行为 C 里那条「钳位后剩余点数 ≥ 2」守卫的副作用**：它会把 `jianju=1.6`（峰表只有 9 个、命中 i=6、`st_p` 钳到 8）从「下游 `RuntimeError: legacy 峰谷仍得不到合法下标`」提前变成 `data_cut` 的 `ValueError`。这是**更早、更可诊断**的失败，且**对 5 份基线零影响**（基线上 `len(peaks)-st_p = 13`）。如果 captain 希望「行为 C 只钳位、不加这道守卫」，也说得通——那样 `jianju=1.6` 会退回下游 `RuntimeError`。两种都满足「不抛 `IndexError`」，但**推荐加守卫**（fail fast + 消息里带 `st_p/st_t/peaks/troughs`）。

### 2.7 H 随 `jianju` 变化（必须在文档与测试里写明）

峰谷表本身由 `data_findPeakTrough(..., jianju, ...)` 的 `distance` 决定，所以 **`H` 是「当前 `jianju` 下的实测牙高」，`jianju` 一变 `H` 就变**：

| Example.csv | 峰/谷 | H |
|---|---|---|
| jianju=0.70 | 20/19 | 1.1182 |
| jianju=0.99 | 15/14 | 1.1326 |
| jianju=1.60 | 9/9 | 1.2127 |

三者都远高于旧门限（`0.7*0.8=0.56`、`0.99*0.8=0.792`、`1.6*0.8=1.28`），所以旧实现在 `jianju<=1.0` 时必然零命中。**写测试时不要用固定 H 值断言**，应按 §2.2 公式复算。

---

## 3. 回归口径（③）

### 3.1 基线目录（**必须注意：旧基线已过期**）

- `交付/回归基线/`（2026-10-30 生成，5 个 JSON）是**改造前**的历史快照。用当前 `main.py` 跑同一批 CSV 与之比对：**25 条 HARD/PARSE 差异 + 27 条 SOFT 差异 + 15 条告警 = FAIL**。根因是 `trimLeadIn()`（`main.py:1283-1299`，t8 引入）改变了 `n_points`（如 `Example (3).csv` 919 → 771），进而改了峰谷表与 `plc_payload`。
- **本任务新建的 golden：`交付/回归基线_golden_20261213/`**（5 个 JSON，2026-12-13 15:54 由**当前未修改的** `main.py` 生成，5 份全部 `ok`）。后续 ①② 的回归一律比这个目录。

| golden 文件 | 源 CSV |
|---|---|
| `Example_3__main_r0.19_L1.json` | `D:\WeChat\xwechat_files\wxid_jec8293sq6t721_e018\msg\file\2026-10\Example (3).csv` |
| `Example_4_1__main_r0.19_L1.json` | `...\Example (4)(1).csv` |
| `Example_4__main_r0.19_L1.json` | `...\Example (4).csv` |
| `XY_Data_2026_10_29_11_28_13__main_r0.19_L1.json` | `D:\lW_JianCe\DZICS_CSVDATA\XY_Data_2026_10_29_11_28_13.csv` |
| `XY_Data_2026_10_30_00_53_27__main_r0.19_L1.json` | `D:\lW_JianCe\DZICS_CSVDATA\XY_Data_2026_10_30_00_53_27.csv` |

（5 份源 CSV 均在位、mtime 2026-10-29/30 未被改动；`Example (4)` 与 `Example (4)(1)` 字节相同，`XY_*00_53_27` 与 `XY_*11_28_13` 字节相同。）

### 3.2 比哪些字段（口径以 `交付/工具/compare_baseline.py` 为准）

- **HARD（任何变化 = FAIL）**：`plc_payload`、`sanwei_payload`、`sendLuoDiGao`、`sendLuoZhongGao`、`sendLuoDingGao`、`sendLuoGaoCha`、`sendLuoJianju`、`sendLuoJiaJiao1`、`sendLuoJiaJiao2`、`sendLuoJiaJiao3`、`OKNG_All`、`OKNG_Each`
- **SOFT（变化须逐条列出并解释，不许悄悄变）**：`peak_idx`、`trough_idx`、`peak_count`、`trough_count`、`new_peak_idx`、`new_trough_idx`、`new_n_points`、`new_x_min`、`new_x_max`、`cross`、`transition`、`result_0_LuoDingGao` … `result_6_LuoZhongGao`
- **PARSE（变化 = 连 CSV 都没解析对）**：`n_points`、`x_span`、`dx_mean`、`x_min`、`x_max`、`y_min`、`y_max`
- **允许误差**：`--tol 1e-9`（严格）。理由是 ①② 都不引入浮点运算顺序变化；若实现里把 `min/max` 钳位写成等价表达式，结果应逐位相同。**不允许**放宽到 1e-6 来"凑过"。

### 3.3 跑法（注意 `run_baseline.py` 的 `MAIN_PY` 默认值有坑）

`交付/工具/run_baseline.py` 里 `ROOT = dirname(dirname(abspath(__file__)))` = `交付/`，所以默认 `MAIN_PY` 指向不存在的 `交付/main.py`，直接跑会 `FileNotFoundError`。**必须在调用前 monkeypatch 三个路径**：

```bash
cd <repo>
python - <<'PY'
import os, sys
sys.path.insert(0, os.path.join(os.getcwd(), "交付", "工具"))
import matplotlib; matplotlib.use("Agg")
import run_baseline as R
R.MAIN_PY = os.path.join(os.getcwd(), "main.py")
R.OUT_JSON = r"D:\tmp\after\json"; R.OUT_MSG = r"D:\tmp\after\plc"; R.OUT_LOG = r"D:\tmp\after\logs"
os.makedirs(R.OUT_JSON, exist_ok=True)
R.main(["--only", "main"])          # 只跑 main 模式（ratio=0.19, LeiXin=1）
PY

python 交付/工具/compare_baseline.py 交付/回归基线_golden_20261213 D:\tmp\after\json
```

**通过判据（逐字）**：`记录数: 5 组数据, 5 组实际比对` + `[PARSE] 无差异 (0)` + `[HARD] 无差异 (0)` + `[SOFT] 无差异 (0)` + `结论: PASS`。

（文件名由 `run_baseline.slug()` 生成：`Example (4)(1).csv` → `Example_4_1`，`Example (4).csv` → `Example_4`。自己拼目录时别拼成 `Example_41`，否则会报 MISSING 但结论仍显示 PASS——**必须核对「5 组实际比对」这个数字**。）

### 3.4 已实测：方案 B 参考实现 → 5/5 PASS

把 §1/§2 的 `data_cut` 注入内存后跑 5 份现场数据：

```
run Example (3).csv                    ok=True
run Example (4)(1).csv                 ok=True
run Example (4).csv                    ok=True
run XY_Data_2026_10_29_11_28_13.csv    ok=True
run XY_Data_2026_10_30_00_53_27.csv    ok=True

记录数: 5 组数据, 5 组实际比对
[PARSE] 无差异 (0)   [HARD] 无差异 (0)   [SOFT] 无差异 (0)
结论: PASS 所有字段完全一致。
```

→ 这是 ② 的「零回归影响」**直接证据**，也是 implementer 的通过标准。

### 3.5 Example.csv 的验收口径（新增，不进 golden）

`D:\lW_JianCe\data_luowen\Example.csv`（750 点、9 牙、螺距中位数 0.9950mm、牙高 1.1246~1.3097mm）**不能**用"跑通全链"当验收标准（见 §4）。它只用于验 ①：

| 参数 | 期望 |
|---|---|
| `jianju=0.7, cutD=3, numL=2` | `data_cut` 正常返回（H=1.2127，带 0.4851~1.9403，命中 i=6）；下游允许失败，但**必须是带上下文的业务异常**（`ValueError`/`RuntimeError`），不得是 `UnboundLocalError`/裸 `IndexError` |
| `jianju=1.6, cutD=9` | 不得抛 `IndexError`；要么正常返回，要么 `ValueError` 含 `peakNum` 与剩余点数 |
| `jianju=0.7` 且人为把 H 置为 0（或构造空峰表） | `ValueError` 含 `实测牙高样本为空` |

---

## 4. 阻断性发现（**必须让 captain 知道：①② 不足以让 Example.csv 跑通全链**）

### 4.1 Example.csv 全参数空间 352 组，零通过

在 `jianju ∈ {0.45, 0.99} × ratio ∈ {0.05,0.10,0.19,0.30} × numL ∈ {2,3} × 全部峰作起点` 上扫 **352 组，OK=0**；失败分布 `{'getLuoJiajiao': 272, 'cutData': 80}`。→ 不存在任何 `(jianju, ratio, numL, 起点)` 组合能跑通整条链。

### 4.2 Example.csv 实测牙型角 ≈137°，远超默认可测带

真峰→其后第一真谷的牙侧角：72.74 / 65.10 / 71.60 / 74.39 / 71.44 / 71.68 / 71.90 / 71.81 deg（median 71.74），**牙型角(included) ≈ 137.1°**。而 `Algrm_Luowen.py:44` 的默认可测带是 `(45.0, 80.0)`，`toothAngleBand()` 的现场带是 `(a-15, a+20)`（`a` 默认 60 → 45~80）。→ **无论 ①② 怎么修，`checkToothAngle("J1"/"J2")` 必判越界**，除非现场显式给 `lw.toothAngleDeg` / `para[6]` / `LW_TOOTH_ANGLE_DEG ≈ 137`，或者该数据本就不是 60° 公制螺纹（更像梯形/管螺纹，或扫描比例失真）。

### 4.3 `data_luowenPack` 的 `peak_new[0] = 0` 与真牙侧起点不自洽

`data_luowenPack`（`main.py:884-934`）恒以 `peak_new = [0]`、`trough_new = [troughs[midTrough]-peaks[midPeak]]` 开头，配合 `pickPackStart` 挑起点。实测该起点不保证是真牙侧：

- `jianju=1.60, 起点 sp=6`：切片 `x=[15.75, 21.16]`，首段 0..39 `net=-1.2326`、`反向累计=1.1403 > 容差 0.1240` → **非单调，会被 `LuoJiajiao` 拒**（这就是 §2.6 第三行的直接原因）
- `jianju=0.45, sp=21`：`peak[1]=11` 的 y 为负（实为谷）、`trough[1]=24` 的 y 为正（实为峰）→ **峰谷配对完全颠倒，amp=-1.1095**
- `jianju=0.99, sp=10`：首段单调（`反向累计 0.0248 < 容差 0.1111`）→ 这一组能过 `cutData`，但死在 `j3` 非单调

→ 这是独立缺陷，需另立任务（属于「切片起点选择」而非「门限」）。

### 4.4 `numL=1` 时 `Algrm_Luowen.py:214` 无保护

`LuoJiajiao` 前段无条件取 `num_peak_3[0..2]` / `num_trough_3[0..2]`，`numL=1` 时 `new_PT` 只有 2 对峰谷 → `IndexError`。属独立缺陷。

### 4.5 `交付/回归基线/` 已过期

见 §3.1。已用当前代码重新冻结 `交付/回归基线_golden_20261213/`。**旧的 `交付/回归基线/` 不要删**（是历史证据），但**不要**拿它当 ①② 的通过标准。

---

## 5. 探针清单（本次取证用的临时脚本，均在 `%TEMP%\arch\`，不入库）

| 脚本 | 用途 |
|---|---|
| `spec_ev.py` | 逐峰记录 `iBetween`/`a1`/`a2`，比较新旧门限首命中点（§2.5 表） |
| `spec_h2.py` | 比较 H 的两种样本口径（v1/v2）在 6 份数据上的命中一致性 |
| `spec_cut.py` | 复现改造前 A/A2/C 三种异常（§0 表） |
| `spec_ibet.py` | 复现 B1（末峰错配）与 B2（谷表只有 1 个） |
| `spec_proto.py` | 方案 B 参考实现原型 + 端到端逐步结果（§2.6 表） |
| `spec_reg.py` | 注入方案 B 后跑 5 份基线并落 JSON（§3.4 结果） |

---

## 6. 验收清单（implementer / verifier 逐条打勾）

**① data_cut**
- [ ] `jianju=0.7` + `Example.csv` → `ValueError`，消息含 `牙高门限` + `lo` + `hi` + 峰数 + `H` + 样本数；无 `UnboundLocalError`
- [ ] 谷表缺末谷 → `ValueError`（零命中），无 `IndexError`
- [ ] `jianju=1.6, cutD=9` → 无 `IndexError`；正常返回或带上下文的 `ValueError`
- [ ] `main.py:785-796` 死代码已删
- [ ] `iBetween` 未被修改（`git`-less 仓库，用 `md5` 或逐行 diff 自证）
- [ ] 返回仍是二元组；`cutData` 未改

**② 门限**
- [ ] `main.py:759` 的 `luoGao = lw.para[0] * 0.8` 已替换为实测 H
- [ ] 样本口径 = `min(a1, a2)`，只取 `a1>0 and a2>0`
- [ ] `len(amps)==0` → `ValueError`；`==1` → 用该值 + 告警；`>=2` → Otsu 上类中位数
- [ ] 系数仍是 `0.4 / 1.6`
- [ ] 6 份数据的首命中峰序号与 §2.5 表一致

**③ 回归**
- [ ] `run_baseline.py` 跑 5 份现场 CSV，全部 `ok=True`
- [ ] `compare_baseline.py 交付/回归基线_golden_20261213 <新目录>` → `5 组实际比对`、`PARSE/HARD/SOFT 各 0`、`结论: PASS`
- [ ] `--tol` 保持 `1e-9`，未放宽
- [ ] 未新增第三方依赖

**已知不作为通过条件（属 §4 独立缺陷）**
- [ ] ~~Example.csv 跑通全链~~ → **不作为 ①② 的验收项**；改验「`data_cut` 这一关过、失败点转移到下游且异常可诊断」
