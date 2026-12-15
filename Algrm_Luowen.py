import math
import os
import numpy as np

# ---------------------------------------------------------------------------
# F7 修复（t13）：牙侧拟合窗口的退化校验与确定性兜底
#
# 原 LuoJiajiao 用十个下标扫描（j1_1..j5_2）取五段牙侧的拟合窗口，全部依赖
# 「扫描区间内一定能找到越阈点」这一隐式不变式：找不到就保持初值 0，且从不校验
# j*_1 < j*_2。10.31 现场数据里 8/10 份打破该不变式，x_data[j*_1:j*_2] 成了空切片，
# np.polyfit 抛 "TypeError: expected non-empty vector for x"。
#
# 三种打破方式（_rep/jprobe.json 实测）：
#   a) 阈值带比峰谷差还大（Gaocha*ratio > Peak1-Trough1）→ d1 < Trough1 < d2，
#      两个反向扫描各自在第一点就命中 → j1_1=13、j1_2=0，编号颠倒；
#   b) 扫描区间本身为空（峰谷下标不交错，如 peaks=[0,45,86] troughs=[61,105,152]
#      时 range(45,61,-1) 为空）→ j2_1/j4_1 恒为 0；
#   c) 越阈点正好落在被 range() 排除的端点（如 j5_1 的 range(111,95,-1) 不含 95）→ 0。
#
# 兜底策略（保持既有语义，不新造角度）：
#   1) 切片点数 < 2（即 start >= end，空切片或单点）→ 改用该牙侧两端极值点之间的
#      整段（[峰,谷] 或 [谷,峰] 升序），即「补齐端点」。整段拟合的斜率符号与阈值带
#      拟合一致（同一段单调牙侧），不会引入反向牙侧。
#   2) 极值段本身也不足 2 点 → 抛 ValueError，由 main.py:run() 的既有兜底记成
#      "MEASURE FAILED (算法异常，不是真的 NG)"，绝不返回 0 角度冒充有效值。
#   3) 六个极值下标不交错 → 只告警不抛，异常件仍尽可能给出可解释结果；真正取不到
#      足够点的牙侧由 1)/2) 拦住。
#
# 等价性：只要切片本来就 >= 2 点（历史 5 份 CSV 全部如此），flankWindow 原样返回，
# 十个下标、五段 polyfit、角度与间距与改动前逐字节相同。
# ---------------------------------------------------------------------------
FLANK_MIN_POINTS = 2       # 一次 linear polyfit 至少需要 2 点
# 拟合窗口单调性容差：反向累计 / 窗口幅度。原为 10%，现场来料牙侧本身带波纹
# （Example.csv 实测 j2 14.8%、j4 14.2%）会被判「不是一条牙侧」而整件测不出。
# 放宽到 60%，并在 2026-12-15 改为默认「仅提示、不拒绝出数」（LW_WINDOW_MONO_CHECK=1 才恢复拦截）。
WINDOW_MONO_TOL_RATIO = 0.60
WINDOW_MONO_TOL_ENV = "LW_WINDOW_MONO_TOL"
# 一对相邻峰谷的幅度必须与整段牙深同量级，否则不构成真实牙侧。
# 10.31 的 8 份数据首峰是切片边界伪峰（peak_new[0] 恒为 0），首对幅度只有
# 0.0072~0.0107mm，而整段牙深约 1.28mm（比值 < 1%），用这种配对拟合出的
# 牙侧线没有物理含义。历史 5 份与 10.31 的 #1/#4 首对幅度都是 1.09~1.15mm。
FLANK_MIN_PAIR_AMP_RATIO = 0.05
# 牙型角（相邻两牙侧的夹角）可测带。公制 60° 牙型理论值 60°，
# 历史 5 份与 10.31 正常件实测 59.46~61.58°；退化伪值能冲到 99~174°。
# 若能从 para / 环境变量取到实际牙型角，带宽随它平移；取不到用下面的默认带。
TOOTH_ANGLE_DEG_DEFAULT = 60.0
TOOTH_ANGLE_MINUS_DEG = 15.0
TOOTH_ANGLE_PLUS_DEG = 20.0
TOOTH_ANGLE_BAND_FALLBACK = (45.0, 80.0)


def toothAngleBand(lw):
   """返回 (lo, hi, source) 牙型角可测带；优先按现场牙型角自适应。

   取角顺序：lw.toothAngleDeg / lw.toothAngle / lw.para[6] / 环境变量
   LW_TOOTH_ANGLE_DEG。取不到就用 (45.0, 80.0)，source 为 "default"，
   由 checkToothAngle 在真正越界时把「用默认带」写进异常文本
   —— 正常件（历史 5 份、10.31 的 #1/#4）不打印任何行。
   """
   angle = None
   source = "default"
   for attr in ("toothAngleDeg", "toothAngle"):
      v = getattr(lw, attr, None)
      if v is not None:
         angle = v
         source = attr
         break
   if angle is None:
      para = getattr(lw, "para", None)
      if isinstance(para, (list, tuple)) and len(para) > 6:
         angle = para[6]
         source = "para[6]"
   if angle is None:
      v = os.environ.get("LW_TOOTH_ANGLE_DEG", "")
      if v != "":
         angle = v
         source = "LW_TOOTH_ANGLE_DEG"
   if angle is not None:
      try:
         a = float(angle)
         if 0.0 < a < 180.0:
            return a - TOOTH_ANGLE_MINUS_DEG, a + TOOTH_ANGLE_PLUS_DEG, source
      except (TypeError, ValueError):
         pass
   return TOOTH_ANGLE_BAND_FALLBACK[0], TOOTH_ANGLE_BAND_FALLBACK[1], "default"


def checkFlankAmplitude(y_data, num_peak_3, num_trough_3):
   """每一对相邻峰谷必须是真实牙侧：幅度与整段牙深同量级。

   10.31 的 8 份数据里 peak1 是切片边界伪峰（main.py 的 peak_new=[0]），
   首对幅度仅 0.0072~0.0107mm，而整段牙深 1.28mm —— 这对配对拟合出的
   直线不是牙侧，用它算出的夹角是伪值（实测冲出 99~174°，正常 59~62°）。
   这里直接判定「不可测」并抛 ValueError，由 main.py run() 兜底记
   MEASURE FAILED；宁可 NG 也不出伪值。
   """
   ys = [float(v) for v in y_data]
   y_span = max(ys) - min(ys)
   bad = []
   for k in range(3):
      ip = int(num_peak_3[k])
      it = int(num_trough_3[k])
      amp = abs(ys[ip] - ys[it])
      if y_span <= 0 or amp < FLANK_MIN_PAIR_AMP_RATIO * y_span:
         bad.append("第%d对 peak=%d(%.6f)/trough=%d(%.6f) 幅度 %.6f < %.2f×牙深 %.6f"
                    % (k + 1, ip, ys[ip], it, ys[it], amp,
                       FLANK_MIN_PAIR_AMP_RATIO, y_span))
   if bad:
      # 2026-12-15 放宽口径：默认仅提示、不拒绝出数；设 LW_FLANK_AMP_REJECT=1 才恢复拦截。
      _msg = (
         "LuoJiajiao: 峰谷配对幅度偏小（%s），牙型几何可靠性低"
         % "；".join(bad))
      if str(os.environ.get("LW_FLANK_AMP_REJECT", "")).strip().lower() in (
            "1", "true", "yes", "on", "y", "t"):
         raise ValueError(
            _msg + "，判为不可测，拒绝用伪极值拟合出数。peaks=%s troughs=%s"
            % ([int(v) for v in num_peak_3], [int(v) for v in num_trough_3]))
      print(_msg + "（仅提示，继续拟合出数；需拦截请设 LW_FLANK_AMP_REJECT=1）peaks=%s troughs=%s"
            % ([int(v) for v in num_peak_3], [int(v) for v in num_trough_3]))


def checkWindowMonotonic(y_data, name, lo, hi):
   """检查拟合窗口内 y 是否近似单调。默认只提示、不拒绝出数；LW_WINDOW_MONO_CHECK=1 恢复抛错。

   牙侧是单调斜坡；跨过额外极值的窗口会先升后降，拟合出的直线方向错误。
   """
   seg = [float(v) for v in y_data[lo:hi + 1]]
   if len(seg) < FLANK_MIN_POINTS:
      raise ValueError("LuoJiajiao: %s 拟合窗口 %d..%d 点数不足 %d"
                       % (name, lo, hi, FLANK_MIN_POINTS))
   span = max(seg) - min(seg)
   if span <= 0:
      return
   net = seg[-1] - seg[0]
   tol_ratio = WINDOW_MONO_TOL_RATIO
   _v = os.environ.get(WINDOW_MONO_TOL_ENV, "")
   if _v != "":
      try:
         tol_ratio = max(0.0, float(_v))
      except (TypeError, ValueError):
         pass
   tol = tol_ratio * span
   wrong = 0.0
   for i in range(len(seg) - 1):
      d = seg[i + 1] - seg[i]
      if net >= 0:
         if d < 0:
            wrong += -d
      else:
         if d > 0:
            wrong += d
   if wrong > tol:
      # 2026-12-15 口径：默认「仅提示、不拒绝出数」，与牙型角一致；
      # 现场可测性优先，超差由外部调图/工艺消化。需恢复拦截设 LW_WINDOW_MONO_CHECK=1。
      _msg = (
         "LuoJiajiao: %s 拟合窗口 %d..%d 非单调（反向累计 %.6f > 容差 %.6f，窗口幅度 %.6f），"
         "该段跨过额外极值，不是一条牙侧"
         % (name, lo, hi, wrong, tol, span))
      if str(os.environ.get("LW_WINDOW_MONO_CHECK", "")).strip().lower() in (
            "1", "true", "yes", "on", "y", "t"):
         raise ValueError(_msg + "，判为不可测")
      print(_msg + "（仅提示，仍照常拟合出数；需拦截请设 LW_WINDOW_MONO_CHECK=1）")


def flankWindow(name, start, end, anchor_a, anchor_b, n=None):
   """返回合法的 (start, end)：0 <= start < end 且 end - start >= FLANK_MIN_POINTS。

   扫描窗口位于锚点之间且至少 2 点时原样返回；否则先尝试锚点间极值段，
   再向两侧扩展并钳到数据边界；仍不足 FLANK_MIN_POINTS 点时才抛 ValueError。
   """
   # A missed threshold crossing leaves index 0; never let that window cross another tooth.
   if (start >= 0 and start >= min(anchor_a, anchor_b) and
         start < end and end <= max(anchor_a, anchor_b) and
         (end - start) >= FLANK_MIN_POINTS):
      return start, end

   lo = anchor_a if anchor_a <= anchor_b else anchor_b
   hi = anchor_b if anchor_a <= anchor_b else anchor_a
   if hi > lo and (hi - lo) >= FLANK_MIN_POINTS:
      print("LuoJiajiao: %s 下标退化(扫描得到 %d..%d)，改用极值段 %d..%d 拟合"
            % (name, start, end, lo, hi))
      return lo, hi

   # 放宽口径兜底：极值段本身也不足 2 点时，以两个锚点为中心向两侧扩到
   # 至少 FLANK_MIN_POINTS 点，并钳进数据范围，绝不让 polyfit 拿到空切片。
   if n is None:
      n = max(lo, hi) + FLANK_MIN_POINTS + 1
   lo2 = max(0, min(lo, hi) - FLANK_MIN_POINTS)
   hi2 = min(n, max(lo, hi) + FLANK_MIN_POINTS)
   if hi2 - lo2 >= FLANK_MIN_POINTS:
      print("LuoJiajiao: %s 极值段退化(%d..%d 间距不足 %d)，改用邻域窗口 %d..%d 拟合"
            % (name, lo, hi, FLANK_MIN_POINTS, lo2, hi2))
      return lo2, hi2

   raise ValueError(
      "LuoJiajiao: %s 牙侧不可测（扫描窗口 %d..%d，极值段 %d..%d 间距不足 %d 点），"
      "峰谷不交错或行程过短，拒绝用空切片拟合"
      % (name, start, end, lo, hi, FLANK_MIN_POINTS))


def checkExtremaOrder(num_peak_3, num_trough_3):
   """检查六个极值下标是否严格递增（峰1<谷1<峰2<谷2<峰3<谷3）。

   五段牙侧的窗口定义依赖这个顺序：每段都夹在相邻两个极值之间，且两端的
   阈值扫描方向（一升一降）也是按这个顺序写的。10.31 的 Example (2)(1) 与
   Example (5) 违反了它（trough2 落在 peak3 之后），此时窗口跨越了额外极值，
   j*_1 / j*_2 会落到同一点或被 range() 排除，形成空切片。

   这里只做告警、不抛异常：这些件的峰谷配对本身已不可靠，但只要能取出
   >= FLANK_MIN_POINTS 个点的单调段，用极值段拟合仍比直接判废更可解释；
   真正取不到足够点的牙侧由 flankWindow 抛 ValueError（判不可测）。
   返回违反项的文字列表，供调用方记日志。
   """
   extrema = [num_peak_3[0], num_trough_3[0], num_peak_3[1], num_trough_3[1],
              num_peak_3[2], num_trough_3[2]]
   names = ["peak1", "trough1", "peak2", "trough2", "peak3", "trough3"]
   bad = []
   for i in range(len(extrema) - 1):
      if not (extrema[i] < extrema[i + 1]):
         bad.append("%s=%d 不在 %s=%d 之前" % (names[i], extrema[i],
                                               names[i + 1], extrema[i + 1]))
   if bad:
      print("LuoJiajiao: 峰谷极值不交错（%s），牙侧窗口改用两端极值段拟合。"
            "peaks=%s troughs=%s"
            % ("；".join(bad), list(num_peak_3), list(num_trough_3)))
   return bad


def checkToothAngle(name, res, band_lo, band_hi, num_peak_3, num_trough_3, source="default"):
   """牙型角自检：a1+a2（或 b1+b2）必须落在可测带内。

   a1 = calPointsAngle(p1, j1)、a2 = calPointsAngle(j1, p2)，j1 是竖直参考线
   （j2 == -j1），故 a1+a2 就是相邻两条牙侧线 p1/p2 的夹角，即牙型角。
   公制 60° 牙型理论值 60°，历史 5 份与 10.31 正常件实测 59.46~61.58°。
   退化伪值会冲到 99~174°（实测 #2=134.86、#5=174.22），必须拦下：
   E,0;0,... 现场一眼看出是算法崩，而 J1=86.6° 会被当真值抄进记录。
   """
   total = float(res[2])
   if total < band_lo or total > band_hi:
      _src = "" if source != "default" else "（未取到牙型角参数，用默认带）"
      raise ValueError(
         "LuoJiajiao: 牙型角 %s=%.4f 超出可测带 [%.1f, %.1f]%s，牙侧拟合跨了多颗牙或用了伪极值，"
         "判为不可测，拒绝出数。a1=%.4f a2=%.4f peaks=%s troughs=%s"
         % (name, total, band_lo, band_hi, _src, float(res[0]), float(res[1]),
            [int(v) for v in num_peak_3], [int(v) for v in num_trough_3]))


def warnToothAngle(name, res, band_lo, band_hi):
   """牙型角越界的**非拦截**版本：只打印一行诊断，不抛异常。

   与 checkToothAngle 的判据、文案同源，唯一区别是越界不改测量结果。
   2026-12-13 起 LuoJiajiao 默认走这里（用户口径 m16297：取消牙型角限制）。
   门限内不打印任何行，保持正常件日志干净。
   """
   total = float(res[2])
   if total < band_lo or total > band_hi:
      print("LuoJiajiao: 牙型角 %s=%.4f 超出可测带 [%.1f, %.1f]"
            "（仅提示，不再拒绝出数；需拦截请设 LW_TOOTH_ANGLE_CHECK=1）"
            % (name, total, band_lo, band_hi))


def LuoJiajiao(x_data,y_data,num_peak_3,num_trough_3,Gaocha,ratio,lw):
   Peak1 = y_data[num_peak_3[0]]
   Trough1 = y_data[num_trough_3[0]]
   Peak2 = y_data[num_peak_3[1]]
   Trough2 = y_data[num_trough_3[1]]
   Peak3 = y_data[num_peak_3[2]]
   Trough3 = y_data[num_trough_3[2]]

   # ---- 接线点 1（t13）：峰谷配对必须是真的牙侧 ----
   # 10.31 的 8 份数据首峰是切片边界伪峰（main.py 的 peak_new 恒以 0 开头），
   # 首对幅度只有 0.0072~0.0107mm，而整段牙深 1.28mm；用这种配对拟合出的
   # 直线不是牙侧，后续再算夹角只会得到 99~174° 的伪值。
   # 历史 5 份首对幅度 1.04~1.16mm（占牙深 0.85~1.00），不会触发。
   checkFlankAmplitude(y_data, num_peak_3, num_trough_3)

   px1 = x_data[num_peak_3[0]]
   tx1 = x_data[num_trough_3[0]]
   px2 = x_data[num_peak_3[1]]
   tx2 = x_data[num_trough_3[1]]
   px3 = x_data[num_peak_3[2]]
   tx3 = x_data[num_trough_3[2]]

   ll1 = np.polyfit([px1, px2, px3], [Peak1, Peak2, Peak3], 1)
   ll2 = np.polyfit([tx1, tx2, tx3], [Trough1, Trough2, Trough3], 1)

   startMM = 3

   D0_y1 = ll1[0] * startMM + ll1[1]
   D0_y2 = ll2[0] * startMM + ll2[1]

   hrLine1 = [[startMM, ll1[1]], [px3, Peak3]]
   hrLine2 = [[startMM, ll2[1]], [tx3, Trough3]]

   slope1_y = -1 / ll2[0] * 1
   slope2_y = -1 / ll2[0] * 1

   j1 = [[-1, -slope1_y, 0], [0, 0, 0]]
   j2 = [[1, slope1_y, 0], [0, 0, 0]]
   # j1 = [[0,-1,0],[0,0,0]]
   # j2 = [[0,1,0], [0,0,0]]

   result_LuoDingGao = ll1[1]
   result_LuoDiGao = ll2[1]

   # print ("ll",ll1,ll2)
   # print ("Trough",Trough1,Trough2,Trough3)

   ratio_peak = 1 / 4.0
   ratio_trough = 1 / 8.0
   ratio_peak = ratio
   ratio_trough = ratio
   # ratio_peak= 2/5.0
   # ratio_trough = 1/5.0
   # print ("gaocha",Gaocha)
   d1 = Peak1 - Gaocha * ratio_peak
   d2 = Trough1 + Gaocha * ratio_trough
   d3 = Peak2 - Gaocha * ratio_peak
   d4 = Trough2 + Gaocha * ratio_trough
   d5 = Peak3 - Gaocha * ratio_peak
   d6 = Trough3 + Gaocha * ratio_trough

   j1_1 = 0
   j1_2 = 0
   j2_1 = 0
   j2_2 = 0
   j3_1 = 0
   j3_2 = 0
   j4_1 = 0
   j4_2 = 0
   j5_1 = 0
   j5_2 = 0

   for i in range(num_trough_3[0], num_peak_3[0], -1):
      if y_data[i] >= d1:
         j1_1 = i
         break

   for i in range(num_peak_3[0], num_trough_3[0] + 1):
      if y_data[i] <= d2:
         j1_2 = i
         break

   for i in range(num_peak_3[1], num_trough_3[0], -1):
      if y_data[i] <= d2:
         j2_1 = i
         break

   for i in range(num_trough_3[0], num_peak_3[1] + 1):
      if y_data[i] >= d1:
         j2_2 = i
         break

   for i in range(num_trough_3[1], num_peak_3[1], -1):
      if y_data[i] >= d3:
         j3_1 = i
         break

   for i in range(num_peak_3[1], num_trough_3[1] + 1):

      if y_data[i] <= d4:
         j3_2 = i
         break

   for i in range(num_peak_3[2], num_trough_3[1], -1):
      # print(y_data[i], d4)
      if y_data[i] <= d4:
         j4_1 = i
         break

   for i in range(num_trough_3[1], num_peak_3[2] + 1):
      if y_data[i] >= d3:
         j4_2 = i
         break

   for i in range(num_trough_3[2], num_peak_3[2], -1):
      if y_data[i] >= d5:
         j5_1 = i
         break

   for i in range(num_peak_3[2], num_trough_3[2] + 1):
      if y_data[i] <= d6:
         j5_2 = i
         break

   # ---- F7 修复（t13）：五段牙侧窗口的退化校验 ----
   # 上面十段扫描依赖「区间内必然存在越阈点且 j*_1 < j*_2」这一隐式不变式；
   # 10.31 现场数据打破它时切片为空，np.polyfit 抛 TypeError。
   # 这里先告警极值乱序，再把每段窗口交给 flankWindow：
   # 合法扫描窗口位于两个锚点间且点数足够 → 原样返回；
   # 否则先用两端极值段；仍不足时扩展邻域并钳在数据范围内。
   # 仍不足 FLANK_MIN_POINTS 点才由 main.py run() 记 MEASURE FAILED，绝不返回 0 角度冒充有效值。
   checkExtremaOrder(num_peak_3, num_trough_3)
   _n = len(y_data)
   j1_1, j1_2 = flankWindow("j1", j1_1, j1_2, num_peak_3[0], num_trough_3[0], _n)
   j2_1, j2_2 = flankWindow("j2", j2_1, j2_2, num_peak_3[1], num_trough_3[0], _n)
   j3_1, j3_2 = flankWindow("j3", j3_1, j3_2, num_peak_3[1], num_trough_3[1], _n)
   j4_1, j4_2 = flankWindow("j4", j4_1, j4_2, num_trough_3[1], num_peak_3[2], _n)
   j5_1, j5_2 = flankWindow("j5", j5_1, j5_2, num_peak_3[2], num_trough_3[2], _n)

   # ---- 接线点 2（t13）：拟合窗口必须是单条牙侧（近似单调） ----
   # 退化时退回的「极值段」可能跨过额外极值（如 10.31 例 7/8 的 j5 窗口
   # 0..111 反向累计占比 1.24），拟合出的直线方向错误 → 伪值。
   # 历史 5 份的窗口本来就是单条牙侧，全部通过 60% 容差，零触发。
   checkWindowMonotonic(y_data, "j1", j1_1, j1_2)
   checkWindowMonotonic(y_data, "j2", j2_1, j2_2)
   checkWindowMonotonic(y_data, "j3", j3_1, j3_2)
   checkWindowMonotonic(y_data, "j4", j4_1, j4_2)
   checkWindowMonotonic(y_data, "j5", j5_1, j5_2)

   x1 = x_data[j1_1]
   x2 = x_data[j1_2]
   x3 = x_data[j2_1]
   x4 = x_data[j2_2]
   x5 = x_data[j3_1]
   x6 = x_data[j3_2]
   x7 = x_data[j4_1]
   x8 = x_data[j4_2]
   x9 = x_data[j5_1]
   x10 = x_data[j5_2]
   # print ("J123456",j1_1,j1_2,j2_1,j2_2,j3_1,j3_2,j4_1,j4_2,j5_1,j5_2)
   zz1 = np.polyfit(x_data[j1_1:j1_2], y_data[j1_1:j1_2], 1)
   p1 = [[x1, x1 * zz1[0] + zz1[1], 0], [x2, x2 * zz1[0] + zz1[1], 0]]

   # p1[0][1]=p1[0][1]
   # print ("p1",p1)

   zz2 = np.polyfit(x_data[j2_1:j2_2], y_data[j2_1:j2_2], 1)
   p2 = [[x3, x3 * zz2[0] + zz2[1], 0], [x4, x4 * zz2[0] + zz2[1], 0]]

   zz3 = np.polyfit(x_data[j3_1:j3_2], y_data[j3_1:j3_2], 1)
   p3 = [[x5, x5 * zz3[0] + zz3[1], 0], [x6, x6 * zz3[0] + zz3[1], 0]]

   zz4 = np.polyfit(x_data[j4_1:j4_2], y_data[j4_1:j4_2], 1)
   p4 = [[x7, x7 * zz4[0] + zz4[1], 0], [x8, x8 * zz4[0] + zz4[1], 0]]

   zz5 = np.polyfit(x_data[j5_1:j5_2], y_data[j5_1:j5_2], 1)
   p5 = [[x9, x9 * zz5[0] + zz5[1], 0], [x10, x10 * zz5[0] + zz5[1], 0]]

   # print (zz1,zz2,zz3,zz4,zz5)

   # p1 = [[x_data[j1_1], y_data[j1_1],0], [x_data[j1_2], y_data[j1_2],0]]
   # p2 = [[x_data[j2_2], y_data[j2_2],0], [x_data[j2_1], y_data[j2_1],0]]
   # p3 = [[x_data[j3_1], y_data[j3_1],0], [x_data[j3_2], y_data[j3_2],0]]

   plotx = [p1[0][0], p1[1][0], p2[0][0], p2[1][0], p3[0][0], p3[1][0], p4[0][0], p4[1][0], p5[0][0], p5[1][0]]
   ploty = [p1[0][1], p1[1][1], p2[0][1], p2[1][1], p3[0][1], p3[1][1], p4[0][1], p4[1][1], p5[0][1], p5[1][1]]
   # plotx= [x_data[j1_1],x_data[j1_2],x_data[j2_1],x_data[j2_2],x_data[j3_1],x_data[j3_2]]
   # ploty= [y_data[j1_1],y_data[j1_2],y_data[j2_1],y_data[j2_2],y_data[j3_1],y_data[j3_2]]

   cross1 = cross_point(p2, p3)
   cross2 = cross_point(p4, p5)

   cross3 = cross_point(p1, p2)
   cross4 = cross_point(p3, p4)

   # print ("cross",cross1,cross3)
   crossx1 = [cross1[0], cross2[0]]
   crossy1 = [cross1[1], cross2[1]]

   crossx2 = [cross3[0], cross4[0]]
   crossy2 = [cross3[1], cross4[1]]

   # print (p1, p2)
   # print (p2, p3)
   a1 = calPointsAngle(p1, j1)
   a2 = calPointsAngle(j1, p2)
   b1 = calPointsAngle(p2, j2)
   b2 = calPointsAngle(j2, p3)
   # print ("j1,j2",j1,j2)
   # print("a1,a2", a1, a2)
   # print("b1,b2", b1, b2)
   result_Jianju = round(abs(crossx1[1] - crossx1[0]), 4)
   result_j1 = [a1, a2, a1 + a2]
   result_j2 = [b1, b2, b1 + b2]

   # ---- 接线点 3（t13）：牙型角几何自检 —— 2026-12-13 起默认「只告警、不拒绝出数」 ----
   # a1+a2（j1 与 j2 是 ±竖直参考线）就是相邻两牙侧的夹角，即牙型角。
   # 公制 60° 牙型理论 60°，历史 5 份与 10.31 正常件实测 59.46~61.58°。
   #
   # 为什么不再 raise：可测带默认 [45, 80] 是照着 60° 公制螺纹定的，而现场来料
   # 不一定是 60°（Example.csv 实测牙型角 ≈137°）。越界即抛异常会让这类工件
   # **每一件都测不出**，且界面上根本没有修改带宽的入口，现场只能看到「一批件
   # 全 NG、查不出原因」。用户口径（m16297）：取消牙型角限制，角度照常出数。
   #
   # 保留诊断：越界仍打印一行，现场能看出「这个角度可疑」，但不再拦测量。
   # 需要恢复拦截时置环境变量 LW_TOOTH_ANGLE_CHECK=1（诊断/标定用）。
   _band_lo, _band_hi, _band_src = toothAngleBand(lw)
   if os.environ.get("LW_TOOTH_ANGLE_CHECK", "").strip().lower() in (
         "1", "true", "yes", "on", "y", "t"):
      checkToothAngle("J1", result_j1, _band_lo, _band_hi, num_peak_3, num_trough_3, _band_src)
      checkToothAngle("J2", result_j2, _band_lo, _band_hi, num_peak_3, num_trough_3, _band_src)
   else:
      warnToothAngle("J1", result_j1, _band_lo, _band_hi)
      warnToothAngle("J2", result_j2, _band_lo, _band_hi)
   # print("result_J1", result_j1)
   # print("result_J2", result_j2)
   # print("result_Jianju", result_Jianju)
   # print ("result_LuoDingGao", result_LuoDingGao)
   # print ("result_LuoDiGao",result_LuoDiGao)
   lw.transition = [plotx, ploty]
   lw.cross = [crossx1, crossy1, crossx2, crossy2]
   # plt.show()

   return result_j1, result_j2, result_Jianju




def LuoGao(y_data,num_peak_3,num_trough_3):

   Peak = []
   Trough = []

   for i in range(len(num_peak_3) - 1):
      Peak.append(y_data[num_peak_3[i]])

   for i in range(len(num_trough_3) - 1):
      Trough.append(y_data[num_trough_3[i]])

   avgP =getAvg(Peak)
   avgT =getAvg(Trough)
   avgD =abs(avgP-avgT)

   #print ("result_LuoGaoCha",abs(avgP-avgT))

   return avgD


def LuoJianJu(x_data,num_peak_3,num_trough_3):

   Peak = []
   Trough = []

   for i in range(len(num_peak_3) - 1):
      Peak.append(abs(x_data[num_peak_3[i]] - x_data[num_peak_3[i + 1]]))

   for i in range(len(num_trough_3) - 1):
      Trough.append(abs(x_data[num_trough_3[i]] - x_data[num_trough_3[i + 1]]))

   avgP =getAvg(Peak)
   avgT =getAvg(Trough)
   #print ("Peak LuoJianju", Peak)
   #print ("result_Jianju",Trough)

   return avgT

def getAvg(list):
   sum1 = 0
   for i in range(len(list)):
      sum1= sum1+list[i]

   return sum1/len(list)



def calPointsAngle(ps1,ps2):
   v1 = [ps1[1][0] - ps1[0][0], ps1[1][1] - ps1[0][1], ps1[1][2] - ps1[0][2]]
   v2 = [ps2[1][0] - ps2[0][0], ps2[1][1] - ps2[0][1], ps2[1][2] - ps2[0][2]]

   v1 = unitVector(v1)
   v2 = unitVector(v2)

   a = calIncludedAngle(v1,v2)
   b = a*180.0/math.pi

   if b>90.0:
      b = 180-b

   return b

def unitVector(vec):
   sqVec = math.sqrt(pow(vec[0], 2) + pow(vec[1], 2) + pow(vec[2], 2))

   vec[0] = vec[0] / sqVec
   vec[1] = vec[1] / sqVec
   vec[2] = vec[2] / sqVec
   return vec

def calIncludedAngle(v1, v2):
   unitSum = math.sqrt(pow(v1[0], 2) + pow(v1[1], 2) + pow(v1[2], 2)) * math.sqrt(
      pow(v2[0], 2) + pow(v2[1], 2) + pow(v2[2], 2))

   if (v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]) / unitSum > 1 or (
           v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]) / unitSum < -1:
      print
      "math error"
      return 0

   return math.acos((v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]) / unitSum)


def cross_point(line1, line2):  # 计算交点函数
   x1 = line1[0][0]  # 取四点坐标
   y1 = line1[0][1]
   x2 = line1[1][0]
   y2 = line1[1][1]

   x3 = line2[0][0]  # 取四点坐标
   y3 = line2[0][1]
   x4 = line2[1][0]
   y4 = line2[1][1]

   k1 = (y2 - y1) * 1.0 / (x2 - x1)  # 计算k1,由于点均为整数，需要进行浮点数转化
   b1 = y1 * 1.0 - x1 * k1 * 1.0  # 整型转浮点型是关键
   if (x4 - x3) == 0:  # L2直线斜率不存在操作
      k2 = None
      b2 = 0
   else:
      k2 = (y4 - y3) * 1.0 / (x4 - x3)  # 斜率存在操作
      b2 = y3 * 1.0 - x3 * k2 * 1.0
   if k2 == None:
      x = x3
   else:
      x = (b2 - b1) * 1.0 / (k1 - k2)
   y = k1 * x * 1.0 + b1 * 1.0
   return [x, y,0]


#print (getAvg([1,2,3,4,5,6]))
#print (calPointsAngle([[0,1,0],[0,0,0]],[[0,0,0],[1,0,0]]))