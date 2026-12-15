# 第二轮独立复核报告（t10）

复核人：reviewer　|　日期：2026-10-31　|　工作目录 `D:\AI\DSH\螺纹检测\pythonProjectLluoWen_SEM`
复核对象：t8（修 F1）与 t9（修 F2/F3/F4）落地后的工作区代码
复核方式：**只读**。未修改任何生产文件字节（`main.py` / `luowen_core.py` / `Algrm_Luowen.py` 全程 md5 不变）；所有实测在隔离目录 `_rv2_*` 中进行。

---

## 0. 总判定

### verdict = needs_revision（1 条 blocker，其余 4 条原 finding 均已修复）

| 原 finding | 第一轮 | 第二轮实测 | 状态 |
|---|---|---|---|
| F1 prominence 无上限 → 崩溃 | high | prom_mm 1.00/1.10/1.20/1.30/99.00 **五档全 5/5 ok** + 明确告警降级；0.05/0.10 安全区不变；`peaksStructureOk` 在 prom_frac 0.40/0.45 档实测拦下崩溃前态 | ✅ **已修复** |
| F2 `len(y_data or [])` 对 ndarray 抛错 | low | ndarray 四种入参全部正常返回；`luowen_core.py` 非注释行残留 `or []` = **0 处** | ✅ **已修复** |
| F3 干净门控自指 | high | 门控改为 OLS ∩ 外学生化 ∩ Theil-Sen 尺度并集；干净件 Ex(3) PEAK 的误开被消除；**且我原判「该点是噪声」被独立三口径复算推翻——它是 30σ 真飞点，Huber 比 OLS 准 9.01 倍** | ✅ **已修复 + 原叙述作废** |
| F4 收敛不可见 | medium | `converged_reason` / `stalled` 四值齐全；日志 10 行全带 `conv/iters/stalled/u_ols/u_final`；tol=1e-6 **未放宽**（如实记录） | ✅ **已修复**（余 2 点限制） |
| F5 夹角 2.0° 无依据 | low | 仍不存在实现（不应实现） | 不变 |
| F6 t4「判 OK」表述错误 | low | 已更正归档 | 不变 |
| **F3b `LW_PEAKS_PITCH_MM` 无上限** | — | **1.9 → 3/5 崩；2.0（M2 标准螺距）→ 3/5 崩；2.5 → 5/5 全崩**；异常被 `run()` 兜底吞成 `E,0;0,...` 全 NG 帧 | 🔴 **blocker（新发现）** |

```
关态（三开关全关）：可安全交付 —— 5/5 实比 PARSE/HARD/SOFT 全 0，5 json + 5 plc cmp IDENTICAL
jj 开关：可交付 —— 10/10 帧与关态逐字符相同，零数值影响
prom 开关：可交付（0.05~0.10）—— 超限已安全降级
huber 开关：代码缺陷已清零，剩计量标定（现场）
pitch 开关：🔴 不可交付 —— 缺上限，M2 标称螺距直接崩
```

---

## 1. 复核基准（硬断言，全部本次实测）

| 文件 | md5 | 行/字节 | 说明 |
|---|---|---|---|
| `main.py` | `e3c1ade14aaf48320be3861196377829` | 1446 行 | t8 产物（含 `peaksStructureOk`、`PEAKS_PROM_MAX`） |
| `main.py.bak_promguard` | `bf9767f41da59e5d45bd6486d926bdb7` | 52532 B | t8 改动前（t7 完成态） |
| `main.py.bak_huber` | `a4e2f2873a9d1798098934bda6b3fbb0` | 1255 行 | t4/t5 快照（**不是** t7 之前版本，名字有误导性） |
| `main.py.bak_p11` | `ae37aed847bb9ce89cdebcf220906c55` | 39805 B | 本轮全部改动之前 |
| `luowen_core.py` | `5cb7bdfd925acea78fa41d77a93148b9` | 861 行 | t9 产物 |
| `luowen_core.py.bak_gatefix` | `7059d55f8d38b7700cf5ab81f88b09b5` | 24856 B | t9 改动前 |
| `Algrm_Luowen.py` | `3ee2c0c832f527d286b76122f846ac5e` | 311 行 / 8617 B | **未改动**，mtime `2025-07-31 13:55:22.551422600 +0800` |

环境：Python **3.13.14**（本机无 3.6）、numpy 2.5.4、scipy 1.18.1、matplotlib 3.11.2。
既有噪声（非本轮引入）：`main.py:210: SyntaxWarning: invalid escape sequence '\l'`。

---

## 2. A 组：F1（prominence 上限）是否修好 —— **PASS**

### 2.1 崩溃矩阵：原崩溃档位全部安全降级

`LW_PEAKS_ENABLE=1` + `LW_PEAKS_PROM_MM=<值>`，每档跑全部 5 份现场 CSV：

| prom_mm | 第一轮 | 第二轮实测 | 峰/谷 |
|---|---|---|---|
| 1.00 | 2/5 失败（`cutData IndexError`） | **5/5 ok** | 20/19×3、13/14×2 |
| 1.10 | 3/5 失败（`UnboundLocalError` + polyfit 空切片） | **5/5 ok** | 20/19×3、13/14×2 |
| 1.20 | 3/5 失败（`cutData IndexError`） | **5/5 ok** | 20/19×3、13/14×2 |
| 1.30 | 0 失败（回退 legacy） | **5/5 ok** | 20/19×3、13/14×2 |
| 99.00 | 未测 | **5/5 ok** | 20/19×3、13/14×2 |

- 每档日志各 **10 行**：`peaksConfig: prom_mm=1.0000 超过安全上限 0.5mm，本次忽略 prominence（退回 legacy 语义）`。
- E 帧与 t1 主基线**逐字符相同** —— 即超限后确实等价于关态，不是"少删几个峰"的近似。

### 2.2 安全区间未被误伤

| prom_mm | peak/trough（5 份） | E 帧 |
|---|---|---|
| 0.05 | 12/15、14/16、12/15、11/12、11/12 | Ex(4)(1) `E,0;1,1,1,1,1,0,0,0;102192,101097,100003,1094,1966,26206,35509,24797` |
| 0.10 | 12/15、**13/16**、12/15、11/12、11/12 | 与第一轮完全一致 |

日志：`data_findPeakTrough: robust dist=35~46 prom_frac=0.018~0.085 peaks=8~14`，**无 `structure invalid`、无降级**。

### 2.3 `peaksStructureOk` 确实在真实链路上拦住崩溃前态

用 `LW_PEAKS_PROM_FRAC` 扫 0.20~0.50（绕开 prom_mm 的 0.5 上限直接测结构闸门）：

| prom_frac | 实测 | 日志 |
|---|---|---|
| 0.40 | Ex(4)(1) `peaks=3 troughs=3` | `robust structure invalid (count peaks=3 troughs=3 need=6), fallback to legacy` → 回到 20/19，**不崩** |
| 0.45 | `peaks=3/4/1` | 全被 count 断言拦下（`count peaks=1 troughs=2 need=6`） |
| 0.50 | 稳健分支全空 | `robust detect empty ... fallback to legacy` |

**这条是 F1 修复有效性的正面证据**：闸门不是纸面逻辑，是在真实数据流上把即将崩的形态挡回去了。

### 2.4 校验器可否被绕过 —— 实测结论：`prom_mm`/`prom_frac` 两个入口都堵住了，但第三个入口没堵

`peaksConfig()` 里 `prom_mm` 与 `prom_frac` 各自独立判 `> PEAKS_PROM_MAX` 并 `enable = False`，两者都实测有效。
**但 `pitch_mm` 走的是同一条「物理量→distance」的换算路径，却没有纳入这个上限出口** —— 见 §5 F3b。

### 2.5 关态零影响（当前代码重跑）

- 隔离目录 `_rv2_off/`：5/5 ok，峰谷 20/19、20/19、20/19、13/14、13/14，E 帧与 t1 主基线逐字符相同。
- `compare_baseline.py _recheck_before/json _rv2_off/json` → **「记录数: 5 条基线, 5 条实际比对」**、PARSE 0 / HARD 0 / SOFT 0、无 `[NOTE]`、无 `MISSING`、`结论: PASS`。
- 5 个 json **cmp IDENTICAL** + 5 个 plc **cmp IDENTICAL**。

---

## 3. B 组：F2 / F3 / F4 —— **PASS**

### 3.1 F2 已修（ndarray 不再抛）

| 调用 | 结果 |
|---|---|
| `find_peaks_safe(np.array([1,2,3,2,1,2,3,2,1,2]), 1, 0.0)` | `([2, 6], [4, 8])` ✅ |
| `pitch_to_distance(np.linspace(0,40,40), 1.6)` | `37` ✅ |
| `angle_stats(np.array([10,12,14]))["mean"]` | `12.0` ✅ |
| `prominence_of(np.array([1.0, 5.0]), 0.2)` | `0.8` ✅ |

`luowen_core.py` 非注释行残留 `or []` = **0 处**。

### 3.2 F4 已修（收敛状态可见）

- `inspect.signature(huber_fit_line)` = `(x, y, delta=1.345, max_iter=50, tol=1e-06, studentize=True)` → **tol 未放宽、max_iter 未变**（这一点如实记录：t9 没改默认值，只是把状态暴露出来）。
- 四个键齐全：`converged` / `n_iter` / `converged_reason`（`param_tol`/`stalled`/`max_iter`/`degenerate_weight`/`failed`）/ `stalled`。
- `sorted(_huber_fail("x").keys()) == sorted(成功体.keys())` → `True`（失败路径与成功路径键集合一致，下游 `.get()` 不会 KeyError）。
- 生产日志实测（`_rv2_hub/logs/`，10 行全带）：
  ```
  tag=PEAK   n=11 used=0 conv=1 iters=8  stalled=0 u_ols=4.291 u_final=6.433
  tag=TROUGH n=11 used=0 conv=1 iters=11 stalled=0 u_ols=2.967 u_final=5.828
  tag=PEAK   n=10 used=0 conv=0 iters=50 stalled=0 u_ols=2.528 u_final=4.372
  tag=TROUGH n=10 used=1 conv=1 iters=11 stalled=0 u_ols=5.150 u_final=22.825
  XY PEAK    used=0 u_ols=1.045     XY TROUGH used=0 u_ols=1.321
  ```

### 3.3 F3 已修（门控不再自指）

**门控口径**（`luowen_core.py`）：`gate_u = max(u_ols, u_ext, u_scale)`，`robust_used = bool(np.any(gate_u > HUBER_OUTLIER_CUT))`。
- `u_ols`：**OLS** 残差 / MAD 尺度 → 未被 IRLS 降权污染（这是修 F3 的核心）。
- `u_ext`：外学生化残差 `t_(i)`，`RSS_(i) = RSS − e_i²/(1−h_ii)`、`s_(i) = sqrt(RSS_(i)/(n−3))`。
- `u_scale`：仅当 `s_ols > HUBER_SCALE_K(3.0) × s_theilsen` 时用 Theil-Sen 尺度重算。

**独立复算（我自写 `_rv2_probe2/p_looo.py`，完全不经过 t9 的脚本）**，真实入参 `Example (4)(1) TROUGH` n=10：

| 口径 | i=1 度量 | 其余 9 点 | 判定 |
|---|---|---|---|
| 留一法删除残差 / 9 点 MAD | **30.63 σ** | 0.20 ~ 2.14 σ（全 < 6） | 孤立飞点 |
| 外学生化 `t_(i)` | **12.8449** | 0.122 ~ 1.099（全 < 1.1） | 孤立飞点 |
| 影响函数（删点后斜率变化） | **10.63 × 中位** | ≤ 2.97 × 中位 | 高杠杆异常点 |

- 参考真值（留一法去掉 i=1 后的 OLS）：`slope = −0.003060298`。
- OLS 误差 **2.810e-03**；Huber 误差 **3.119e-04** → **Huber 准 9.01 倍**。

**门控误开率大幅下降**（干净高斯 2000 次，`_rv2_probe/p_gate_comp.py`）：

| n | 第一轮旧门控 | 第二轮新门控 |
|---|---|---|
| 7 | 0.1480 | **0.0945** |
| 9 | 0.0905 | 0.0380 |
| 10 | 0.0510 | **0.0200** |
| 11 | 0.0530 | 0.0235 |
| 13 | 0.0340 | 0.0185 |
| 15 | 0.0245 | 0.0080 |
| 20 | — | 0.0055 |
| 30 | — | 0.0015 |

**门控灵敏度平台**（临时改 `lc.HUBER_OUTLIER_CUT`，测后恢复 6.0）：cut = 3.0/4.0/5.0/6.0/7.0/8.0/10.0 **七档全部 `used=True`、slope 全部 −0.002748406、u_gate 全部 19.7525** → 稳定平台，不是踩线抖动。

**自测文件未被削弱**：`_t7_unit.py` = `08020b72ece59280bff3390874d6dc62`、`_selftest_huber_t3.py` = `fb9a5eac3bab4f0762cf64dceafe1436`，与 `_t8_precore/` 内原文件**逐字节相同**。

**仍需如实保留的限制**：
- 弱飞点检出率偏低：n=10 时 5σ → **0.358**、10σ → 0.932、20σ → 1.000、50σ → 1.000；n=20 时 10σ → 0.998。**5σ 级别的异常点约 2/3 检不出**，这不是缺陷而是稳健统计的固有折衷，但现场需知道。
- `Example (4)(1) PEAK n=10` 仍 `conv=0 iters=50`（打满上限，非判定停滞）；因该件 `used=0` 输出 OLS，不影响结果。
- 蒙特卡洛仍有 `used & not converged` 组合（n=7→8 例、n=9→1、n=11→1），现在**日志可见**。

---

## 4. C 组：`_review_report.md` F3 章节更正 —— **已落地**

### 4.1 更正了什么

第一轮我在 `_review_report.md` §3-F3 写：「Huber 把 `sendLuoDiGao` 乱改 0.1452mm，是自指门控导致的误改」。**这个判断是错的。**

**错因**：我拿「OLS 残差」当真相基准去评判稳健解。而 OLS 恰恰是被这个 30σ 飞点污染的估计量 —— 用它做尺子，必然把正确的修正读成污染。这正好是我指控 t9 的那个「自指」错误的镜像版本：我犯了自己批评的错。

### 4.2 已做的修改（`_review_report.md` 内）

1. §3-F3 标题改为 `### F3 —— ~~干净数据门控自指~~ → **【更正说明（第二轮复核）：原判断错误，本项叙述作废】**`，severity 由 **high** 降为 **low**。
2. 标题下插入完整「更正结论」段：明确写出原判断错误、错因分析、以及三种独立口径的复算表。
3. 原叙述保留在 `**原叙述（作废，保留以供追溯）**` 标记之下，不删除。
4. 「必须怎么改」改为「**已由 t9 修复**」，并附第二轮实测证据（误开率下降表 + 三口径表 + 灵敏度平台）。
5. §0 结论表与 §2.4 数值段、「Huber 乱改数」措辞同步改写。
6. §4 遗留项第 2 条改为「方向与幅度已被证明是正确修正，但绝对量值仍须标准件实测确认」。
7. §8 交付建议表整体更新（见 §6 下文）。

---

## 5. 🔴 F3b（新发现，blocker）：`LW_PEAKS_PITCH_MM` 无上限

### 5.1 问题定位

| 位置 | 现状 |
|---|---|
| `main.py:316` | `"pitch_mm": envFloat(PEAKS_ENV_PITCH_MM, 0.0)` —— **直接透传，无任何上限校验** |
| `main.py:49` | `PEAKS_PROM_MAX = 0.5` —— 只判 `prom_mm` 和 `prom_frac` |
| `main.py:304-311` | 只有两个 `if ... > PEAKS_PROM_MAX` 分支，第三行就 `return` 了 |
| `main.py:536-538` | `if pitch_mm > 0.0: dist_pts = luowen_core.pitch_to_distance(x_data, pitch_mm)` |
| `luowen_core.pitch_to_distance` | `d = int(round(pitch_mm / dx))` |

`pitch_mm` 直接决定 `find_peaks(distance=)` 的点数：`1.6mm→37 点`、`2.0mm→46 点`、`2.5mm→57 点`、`20mm→460 点`、`100mm→2300 点`。distance 过大使峰谷数掉到低位，随后在**下游配对/切片**处崩。

### 5.2 崩溃矩阵（每档跑全部 5 份现场 CSV）

| `LW_PEAKS_PITCH_MM` | 结果 | 失败阶段 / 错误 |
|---|---|---|
| 1.5 | 5/5 ok | peak/trough = 20/19×3、21/19×2 |
| 1.7 | 5/5 ok | 18/18、20/19、18/18、18/18、18/18 |
| 1.8 | 5/5 ok | 18/18、18/19、18/18、18/17、18/17 |
| **1.9** | **3/5 失败** | `getLuoJiajiao` → `Algrm_Luowen.py:9 IndexError: list index out of range` |
| **2.0** | **3/5 失败** | Ex(4)(1)/Ex(4) `getLuoJiajiao: TypeError: expected non-empty vector for x`；Ex(3) `IndexError` |
| **2.5** | **5/5 全失败** | 全 `getLuoJiajiao: TypeError: expected non-empty vector for x` |
| 3.0 | 2/5 失败 | `getLuoShuiping` → `main.py:1068 IndexError: list index out of range` |
| 3.5 / 4.0 / 4.5 / 5.0 | 2/5、3/5、3/5、3/5 失败 | 同上 / `cutData IndexError: index 2 is out of bounds for axis 0 with size 1` |
| 20 / 100 | 5/5 ok | 峰谷数 < need → 闸门拦下回退 legacy |

**崩溃断崖在 1.8 → 1.9 之间。2.0mm 是 M2 螺纹标准螺距，现场按图纸填进去的概率很高。**

### 5.3 崩溃机理（实证，`_rv2_probe2/p_algrm_args.py`，pitch=1.9、Example (4)(1)）

抓到 `Algrm_Luowen.LuoJiajiao` 的真实入参：

```
len(x_data) = 121    len(y_data) = 121
num_peak_3   = [0, 89, 136]        ← 最大下标 136
num_trough_3 = [27, 71, 120]
```

`Algrm_Luowen.py:9` `Peak3 = y_data[num_peak_3[2]]` → `y_data[136]`，数组只有 121 个元素 → **越界 15 个点**。

根因在 `main.py:645`（`data_luowen`）：
```python
peak_new.append(num_peak_3[midPeak + i] - num_peak_3[midPeak])   # 按全局峰下标累加
```
而截断用的是 `x_new = x_data[num_peak_3[midPeak] : num_trough_3[midTrough+cutLen] + 1]`。
当 distance 大到**峰谷不再严格交错**（pitch=1.9 时 peaks=8 / troughs=11，谷比峰多），`num_peak_3[midPeak+2]` 可能超出 `num_trough_3[midTrough+cutLen]` 的截断位置 → 返回的下标大于返回数组长度。

**对照基线（pitch=0，legacy）**：`num_peak_3 = [0, 47, 90]`、`num_trough_3 = [29, 74, 118]`、`len(x_data)=119`，最大下标 118 = 末元素，**恰好不越界**。
→ 这是既有的「靠峰谷严格交错兜住」的隐式不变式，稳健分支一旦打破交错就暴露。

### 5.4 为什么 `peaksStructureOk` 拦不住

pitch=1.9 时 `peaks=8 troughs=11`，均 ≥ `need=6`；升序 ✅；无 >3 同侧连击 ✅；前 3 峰都 < 末谷 ✅ —— **四条不变式全部通过**。
闸门校验的是「峰谷列表自身的形态」，而崩溃来自「峰谷列表与 `data_luowen` 切片长度之间的关系」，**属闸门覆盖不到的语义**。

### 5.5 必须怎么改（两条）

1. **`main.py:316` 给 `pitch_mm` 加上限**，与 `prom_mm` 同款「超限即整条退回 legacy + 一行明确告警」：
   ```python
   PEAKS_PITCH_MAX = 1.5   # 实测 1.5 安全、1.7/1.8 形态已漂、1.9 起崩
   ...
   pitch_mm = envFloat(PEAKS_ENV_PITCH_MM, 0.0)
   if pitch_mm > PEAKS_PITCH_MAX:
       print("peaksConfig: pitch_mm=%.4f 超过安全上限 %.1fmm，本次忽略（退回 legacy 语义）"
             % (pitch_mm, PEAKS_PITCH_MAX))
       enable = False
   ```
2. **`main.py:645 data_luowen` 输出前加硬断言**（在危险产生地拦截，不依赖具体入口）：
   ```python
   if peak_new[-1] >= len(x_new) or trough_new[-1] >= len(y_new):
       # 下标超出返回数组，下游 Algrm_Luowen 必然越界 → 退回 legacy
       return data_luowen_legacy(...) or None
   ```
   这条对 `prom_frac` 等其他入口同样是兜底。

`pitch_mm` 与 `prom_mm` 是**独立两个旋钮**，任一超限都应整条退回 legacy；当前 `enable=False` 的统一出口设计是对的，把 `pitch_mm` 纳入同一出口即可。

---

## 6. D 组：PLC 契约 + 回退性 —— **PASS**

### 6.1 四态 PLC 契约（`_rv2_probe2/p_contract4.py`）

严格正则：
- E 帧 `^E,[01];[01](,[01]){7};-?\d+(,-?\d+){7}$`
- K 帧 `^K,2;-?\d+\.\d{4}(,-?\d+\.\d{4}){7}$`

| 态 | 帧数 | 格式违规 | 与关态逐字符比 |
|---|---|---|---|
| off | 10 | 0 | — |
| jj (`LW_JIAJIAO_MULTI=1`) | 10 | 0 | **same=10 diff=0**（零数值影响） |
| prom005 (`LW_PEAKS_PROM_MM=0.05`) | 10 | 0 | same=0 diff=10（预期：确实改变数值） |
| huber (`LW_HUBER_ENABLE=1`) | 10 | 0 | same=6 diff=4（Ex(4)(1)/Ex(4) 两件各 E+K 变） |

**合计 40 帧，E_ok=20 / K_ok=20 / violations=0。** 字段数、分隔符、小数位（K 帧 4 位）、`int(x*1000)` 取整规则**一字未动**。

huber 态实测帧：
```
off  = E,0;1,1,1,1,1,0,0,0;102738,101662,100586,1076,2049,24370,31115,27725
huber= E,0;1,1,1,1,1,0,0,0;102593,101590,100586,1003,2049,24370,31115,27725
off  = K,2;102.7389,101.6627,100.5864,1.0762,2.0496,24.3700,31.1150,27.7250
huber= K,2;102.5937,101.5901,100.5864,1.0036,2.0496,24.3700,31.1150,27.7250
```
（差值即 §3.3 那个 30σ 飞点的正确修正；JiaJiao1/2/3 与 Jianju 完全不变 —— 印证 Huber 只接在基准线、没进 `Algrm_Luowen` 的夹角链路。）

### 6.2 回退性（隔离副本，工作区未被覆盖）

`_rv2_rb/` 内放入：
- `main.py.bak_promguard` → `main.py`（`bf9767f4…`）
- `luowen_core.py.bak_gatefix` → `luowen_core.py`（`7059d55f…`）
- `_baseline/run_baseline.py` + 全部依赖模块（`Algrm_Luowen.py`、`luowen_measure.py`、`luowen_proto.py`、`luowen_store.py`、`luowen_config.py`、`luowen_log.py`、`luowen_datasource.py`、`luowen_runtime.py`、`main_v2.py`、`myPlot.py`、`fileHandle.py`、`linshiFile.py`、`XSMdaojaoCal.py`、`MainModule.py`、`myBuild.py` —— 缺任一即 `ModuleNotFoundError`）

结果：5/5 ok（20/19、20/19、20/19、13/14、13/14）；`compare_baseline.py _recheck_before/json _rv2_rb/_baseline/json` → **5 条实际比对、PARSE/HARD/SOFT 全 0、PASS**；5 个 json **cmp 全 IDENTICAL**。

→ **两文件同时回退（main.py + luowen_core.py）后与改动前逐字节一致，回退链成立。**

---

## 7. 剩余风险清单（如实，未解决）

| # | 项 | 级别 | 说明 |
|---|---|---|---|
| 1 | **`LW_PEAKS_PITCH_MM` 无上限（F3b）** | 🔴 blocker | 2.0mm 崩 3/5；修法见 §5.5 |
| 2 | 标准件标定仍需现场实物 | 🟡 交付前置 | Huber 的绝对量值、prominence 阈值的真实幅度，离线无法确认 |
| 3 | Python 3.6.5 未实跑 | 🟡 交付前置 | 本机只有 3.13.14；本报告未重跑 py3.6 扫描（沿用第一轮静态三路结论），上现场前须补 `py_compile` |
| 4 | 弱飞点（≈5σ）检出率仅 0.358 | 🟡 使用需知 | 稳健统计固有折衷，非缺陷；现场需知道对小飞点不敏感 |
| 5 | `Example (4)(1) PEAK` 仍打满 50 轮 | 🟢 可观测 | `used=0` 输出 OLS，不影响结果；日志可见 |
| 6 | Huber 未覆盖 `Algrm_Luowen.py` 五段 polyfit | 🟢 范围外 | `Algrm_Luowen.py:133/139/142/145/148` 仍裸 `polyfit`，夹角/间距链路没走 Huber |
| 7 | 夹角 2.0° 极差阈值无依据 | 🟢 未实现 | 实测 1.0365°/1.0369°/**6.2273°**，2.0° 会在 1/3 合格件上误报；不要照抄 |
| 8 | `getLuoShuiping` 的 `stIndex_p` 未绑定 | 🟢 既有缺陷 | `main.py:1040` 附近找不到匹配区间时不赋值 → `UnboundLocalError`；F1 曾借此暴露，建议加显式兜底 |
| 9 | LeiXin=2 路径（另一种螺纹） | ⚪ 范围外 | 用户明确「先不考虑类型=2」；改动前就 5/5 全崩，非本轮回归，不阻塞 |

---

## 8. 本轮实测清单（可复现）

| 目录 / 脚本 | 内容 |
|---|---|
| `_rv2_off/` | 关态基线（当前代码），5/5 + cmp IDENTICAL |
| `_rv2_p100/ _rv2_p110/ _rv2_p120/ _rv2_p130/ _rv2_p9900/` | prom_mm 超限五档，全 5/5 ok |
| `_rv2_p005/ _rv2_p010/` | prom_mm 安全区 0.05 / 0.10 |
| `_rv2_p060/ _rv2_p090/` | prom_mm 中间档 0.60 / 0.90，安全降级 |
| `_rv2_f020/ …/_rv2_f050/` | prom_frac 0.20~0.50，验证 `peaksStructureOk` 拦停 |
| `_rv2_hub/` | Huber 开态，5/5，E 帧 4 处差异 |
| `_rv2_jjre/` | `LW_JIAJIAO_MULTI=1`，5/5，帧与关态 10/10 相同 |
| `_rv2_pq15/ _rv2_pq17/ _rv2_pq18/ _rv2_pq19/ _rv2_pq20/ _rv2_pq25/` | **pitch_mm 崩溃断崖定位（1.8 过 → 1.9 崩）** |
| `_rv2_pt30/ _rv2_pt35/ _rv2_pt40/ _rv2_pt45/` | pitch 3.0~4.5 崩溃矩阵 |
| `_rv2_pitch5/ _rv2_pitch20/ _rv2_pitch100/` | pitch 5 / 20 / 100 |
| `_rv2_rb/` | 隔离回退验证（main.py + luowen_core.py 双文件回退） |
| `_rv2_probe/p_gate_comp.py` | 门控误开率 + 检出率蒙特卡洛 |
| `_rv2_probe2/p_looo.py` | **C 组三口径独立复算（留一法/外学生化/影响函数）** |
| `_rv2_probe2/p_contract4.py` | 四态 40 帧 PLC 契约校验 |
| `_rv2_probe2/p_pitch_crash.py` | pitch 崩溃时抓峰谷表与 transaction |
| `_rv2_probe2/p_algrm_args.py` | **抓 `Algrm_Luowen.LuoJiajiao` 真实入参，定位越界根因** |

复现命令示例：
```bash
# 关态等价
mkdir -p _rv2_off && cp _baseline/run_baseline.py _rv2_off/
cd _rv2_off && python run_baseline.py --only main --ratio 0.19

# 崩溃断崖
mkdir -p _rv2_pq20 && cp _baseline/run_baseline.py _rv2_pq20/
cd _rv2_pq20 && LW_PEAKS_ENABLE=1 LW_PEAKS_PITCH_MM=2.0 python run_baseline.py --only main --ratio 0.19
# → 3/5 失败：getLuoJiajiao TypeError / IndexError
```

---

## 9. 给 captain 的结论

1. **关态可交付**：三开关全关，与改动前逐字段、逐字节恒等，契约零违规，回退链成立。
2. **`LW_JIAJIAO_MULTI` 可交付**：零数值影响。
3. **`LW_PEAKS_ENABLE` + `PROM_MM`(0.05~0.10) 可交付**：F1 已修，超限安全降级。
4. **`LW_HUBER_ENABLE` 代码可交付**：F3/F4 已修并经独立复算确认；剩计量标定，属现场工作。
5. **`LW_PEAKS_PITCH_MM` 不可交付**：F3b blocker，修法已给出（加 `PEAKS_PITCH_MAX` + `data_luowen` 硬断言）。
6. 我第一轮关于 F3 的判定是错的，`_review_report.md` 已按 §4 完整更正并保留原叙述追溯。

---

## 10. 追加复核（第三轮）：t12 对 F3b 的修复 —— 独立验证结论 **已修复**

> 本节为 t10 提交后（verdict=needs_revision）针对 algo-engineer 的 t12 修复所做的**追加独立验证**，由 reviewer 本人实跑，不采信 t12 的自述。append-only，不改 t10 原 verdict。

### 10.1 复核基准（本轮实测）

| 文件 | md5 | 行/字节 | 说明 |
|---|---|---|---|
| `main.py` | **`f0026b8582edaaf48b3400f014376167`** | 1516 行 | t12 产物（t10 时为 `e3c1ade1…` / 1446 行） |
| `main.py.bak_pitch` | — | 61417 B（10-31 10:23） | t12 改前备份（=t10 的 `e3c1ade1…` 版） |
| `luowen_core.py` | `5cb7bdfd925acea78fa41d77a93148b9` | 861 行 | 未变（t9 版） |
| `Algrm_Luowen.py` | `3ee2c0c832f527d286b76122f846ac5e` | 311 行，mtime `2025-07-31 13:55:22` | **未触碰** |

### 10.2 修复点一：`PEAKS_PITCH_MAX = 1.5`（代码已读原文确认）

- `main.py:59` 新常量 `PEAKS_PITCH_MAX = 1.5`。
- `main.py:314` `pitch_mm = envFloat(PEAKS_ENV_PITCH_MM, 0.0)`；
  `main.py:323-326` `if pitch_mm > PEAKS_PITCH_MAX:` → 打印
  `peaksConfig: pitch_mm=%.4f 超过安全上限 %.1fmm，本次忽略 pitch 换算（退回 legacy 语义）` 并 `enable = False`。
- `main.py:331` 返回字典带 `"pitch_mm": pitch_mm`；`main.py:307` docstring 已注明该上限及其来源（t12 / 复核 finding F3b）。

**语义判定**：超限 = 整条退回 legacy（不是抛错、不是裁剪到上限），与 `prom_mm` 超限的处理口径一致 —— 这是正确的保守选择。

### 10.3 修复点二：`data_luowen` 越界硬断言（代码已读原文确认）

在 `data_luowen` 计算完 `x_new/y_new/peak_new/trough_new` 之后、`return` 之前新增两道闸门：

1. 空数组闸：`if len(x_new) < 1 or len(y_new) < 1:` → `print("data_luowen: 截断后数组为空（start=%d end=%d），下标不自洽")` → `return None`。
2. 越界闸：`if peak_new[-1] >= len(x_new) or trough_new[-1] >= len(y_new):` → `print("data_luowen: 下标越界 peak_new[-1]=%d trough_new[-1]=%d len(x_new)=%d len(y_new)=%d，拒绝返回给 Algrm_Luowen")` → `return None`。

**语义判定**：断在**危险产生地**（`data_luowen` 是 `Algrm_Luowen` 唯一入参来源），而不是在下游 `Algrm_Luowen.py` 里加防御 —— 这样 `Algrm_Luowen.py` 依旧一字未改，符合「不改被复核基线文件」的约束。

### 10.4 崩溃档位复测：五个原崩溃档全部转为安全（每档跑全部 5 份 CSV）

| `LW_PEAKS_PITCH_MM` | t10 时结果 | t12 后结果 | 峰/谷 | 告警行数 | E/K 帧 vs 基线 |
|---|---|---|---|---|---|
| 1.9 | （介于 1.8 ok 与 2.0 崩） | **5/5 ok** | 20/19、20/19、20/19、13/14、13/14 | 10 | cmp **IDENTICAL** |
| **2.0**（M2 标准螺距） | **3/5 失败** `getLuoJiajiao TypeError/IndexError` | **5/5 ok** | 同上（基线形态） | 10 | cmp **IDENTICAL** |
| **2.5** | **5/5 全失败** | **5/5 ok** | 同上 | 10 | cmp **IDENTICAL** |
| 5.0 | 3/5 失败 | **5/5 ok** | 同上 | 10 | cmp **IDENTICAL** |
| 99.0 | 5/5 ok（距离过大自然回退） | 5/5 ok | 同上 | 10 | cmp **IDENTICAL** |

- 告警原文实测：`peaksConfig: pitch_mm=2.0000 超过安全上限 1.5mm，本次忽略 pitch 换算（退回 legacy 语义）`。
- 每档告警行数实测：`grep -h "超过安全上限 1.5mm" logs/*.log | wc -l` = **10 / 10 / 10 / 10 / 10**（5 个 CSV × 2 次调用）。
- **E/K 帧**：实测 `cmp -s _recheck_before/plc/Example_4_1__main_r0.19_L1.txt _rv3_p<档>/plc/…` 与 `Example_3` 两条 **全部 OK**（逐字节相同）。即超限后不只是「不崩」，而是**回落到与改动前完全一致的数值**。

### 10.5 边界内行为未被误伤（1.4 / 1.5 / 1.6 三档）

| `PITCH_MM` | 结果 | 峰/谷 | 告警 | 是否走稳健分支 |
|---|---|---|---|---|
| 1.4 | 5/5 ok | 22/21、20/19、22/21、21/22、21/22 | **0 行** | 是（`robust dist=32 prom_frac=0.000000 peaks=20 troughs=19`） |
| **1.5（正好边界）** | 5/5 ok | 20/19、20/19、20/19、21/19、21/19 | **0 行** | 是（`robust dist=34 peaks=20 troughs=19`） |
| 1.6 | 5/5 ok | 20/19×3、13/14×2 | **10 行** | 否（退回 legacy） |

**结论**：比较用的是 `>` 而非 `>=`，**边界值 1.5 被正确放行**，1.6 起才退回 legacy。安全上限 1.5mm 与 t10 实测的崩溃断崖（1.8 ok / 1.9 起崩）之间有 **0.3mm 余量**，不是贴着断崖切的。

### 10.6 关态等价性在 t12 版 `main.py` 上重验（回归门禁）

- `_rv3_off/run_baseline.py --only main --ratio 0.19` → **5/5 ok**，峰/谷 = 20/19、20/19、20/19、13/14、13/14。
- E 帧与 t1 主基线**逐字符相同**：
  - Ex(4)(1) `E,0;1,1,1,1,1,0,0,0;102738,101662,100586,1076,2049,24370,31115,27725`
  - Ex(3) `E,0;1,1,1,1,1,0,0,0;102614,101536,100459,1077,1996,27796,32073,28833`
  - XY `E,0;1,1,1,1,1,0,0,0;100366,100967,98431,967,2020,31830,33287,31206`
- `compare_baseline.py _recheck_before/json _rv3_off/json` → **「记录数: 5 条基线, 5 条实际比对」**、`[PARSE] 无差异 (0)` / `[HARD] 无差异 (0)` / `[SOFT] 无差异 (0)`、`结论: PASS`。
- 5 个 json **全部 `cmp` IDENTICAL**。

→ **t12 没有破坏关态恒等**，回退性结论不受影响。

### 10.7 对 F3b finding 的最终判定

**F3b —— 已修复（reviewer 独立验证通过）**

| 验收要素 | 结果 |
|---|---|
| 原崩溃输入（1.9/2.0/2.5/5.0）不再崩 | **通过**（4/4 档 × 5 CSV = 20 条记录 0 失败） |
| 超限时有明确告警（不静默） | **通过**（每档 10 行固定文案） |
| 超限后数值回落与改动前一致 | **通过**（E/K 帧逐字节 IDENTICAL） |
| 边界内功能未被误伤 | **通过**（1.4/1.5 走稳健分支、告警 0 行） |
| 边界取值有工程余量 | **通过**（1.5 vs 断崖 1.8，余量 0.3mm） |
| 下游 `Algrm_Luowen.py` 未被改动 | **通过**（md5 `3ee2c0c8…`、mtime `2025-07-31 13:55:22`） |
| 防御加在危险产生地 | **通过**（`data_luowen` 返回前 return None，非下游打补丁） |
| 关态等价性未被破坏 | **通过**（5/5、三栏全 0、5 json cmp IDENTICAL） |

### 10.8 更新后的交付意见（取代 §9 第 5 条）

原 §9 第 5 条「`LW_PEAKS_PITCH_MM` 不可交付」**现已失效**，改为：

- **`LW_PEAKS_PITCH_MM`（≤1.5mm）可交付**；>1.5mm 自动退回 legacy 并告警，不再有崩溃面。
- t10 提出的 blocker 级 finding **全部清零**，`_review_report.md` 所列 6 条 finding 的状态为：
  - F1（prominence 上限）**已修**（t8，第二轮已验）
  - F2（ndarray）**已修**（t9，第二轮已验）
  - F3（门控自指）**原判错误 + 已修**（t9，第二轮三口径复算推翻原判）
  - F4（收敛可观测）**已修**（t9，第二轮已验）
  - F3b（pitch_mm 无上限）**已修**（t12，本节验证）
  - F5 / R1 / R2 / R3：**仍为 low**，不阻塞（详见 §7 剩余风险清单）
- **仍未解决、必须现场做的两件事**（不是代码问题，本轮无法替现场完成）：
  1. **标准件实物标定**：Huber 打开后 `sendLuoDiGao` 变化约 0.145mm、`GaoCha` 变化约 0.073mm（Ex(4)(1)）；方向与幅度已被三口径证明是**正确修正**（30.63σ 飞点），但绝对量值的可接受范围只有标准件能定。
  2. **Python 3.6.5 实跑**：本机唯一解释器 3.13.14，venv/.venv 全坏；静态三路（ast feature_version=(3,6) 11/11 + 28 条正则 0 命中 + PEP585 3 处全假阳性）全过，但 `ast` 单路不可信（实测会 ACCEPT `f"{y=}"`、`a={} | {}`、`removeprefix`）。**上现场前必须在装 3.6.5 的机器补一次 `py_compile`。**
- 另有一条**范围外**事项（用户 m00538 明确指示）：类型=2（`LeiXin=2` / `DZ_2255`）路径改动前就 5/5 全崩（`X_data_Max` 坐标值被当列表下标），属另一种螺纹，本轮不优化、不作为 finding、不阻塞交付。

### 10.9 本节可复现命令

```bash
# 崩溃档位复测（每档一个隔离目录，脚本自身目录写盘）
cd /d/AI/DSH/螺纹检测/pythonProjectLluoWen_SEM
for p in 1.9 2.0 2.5 5.0 99.0; do d=_rv3_p${p/./}; mkdir -p $d; cp _baseline/run_baseline.py $d/; \
  (cd $d && LW_PEAKS_ENABLE=1 LW_PEAKS_PITCH_MM=$p python run_baseline.py --only main --ratio 0.19); done

# 边界三档
for p in 1.4 1.5 1.6; do d=_rv3_p${p/./}; mkdir -p $d; cp _baseline/run_baseline.py $d/; \
  (cd $d && LW_PEAKS_ENABLE=1 LW_PEAKS_PITCH_MM=$p python run_baseline.py --only main --ratio 0.19); done

# 关态回归
mkdir -p _rv3_off && cp _baseline/run_baseline.py _rv3_off/
(cd _rv3_off && python run_baseline.py --only main --ratio 0.19)
python _baseline/compare_baseline.py _recheck_before/json _rv3_off/json
```
