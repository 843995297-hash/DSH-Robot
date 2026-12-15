# -*- coding: utf-8 -*-
"""luowen_core.py —— 螺纹几何/信号处理的纯函数核心库。

设计原则：
1. **纯函数**：不读文件、不碰网络、不依赖全局状态，输入输出都是数值 → 可单测。
2. **Python 3.6.5 兼容**：不用 dataclass、不用 f-string 之外的新语法、不用 walrus。
3. **不改变调用方容器结构**：返回 tuple/dict/list，由 main.py / Algrm_Luowen.py 决定怎么装。

术语与坐标约定（与 main.py 一致）：
    x  —— 沿螺纹轴向的扫描位置（mm）
    y  —— 激光测得的径向读数（mm），**向外为正**（即 y 越大离探头越近）

    “牙侧倾角” incline  —— 牙侧直线相对 **x 轴** 的夹角绝对值，单位度，范围 (0, 90)。
                          公制 60° 牙型理论值应为 60°（牙侧与径向夹 30°）。
    “牙型角” v_angle     —— 一个牙（或槽）两侧牙侧线张开的角度，单位度。
                          公制 60° 牙型理论值应为 60°。
                          几何关系： v_angle = 180 - (incline_left + incline_right)
"""

from __future__ import division

import math

SQRT3 = math.sqrt(3.0)
H_FACTOR = SQRT3 / 2.0          # 基本三角形高 H = H_FACTOR * P = 0.8660254 * P


# --------------------------------------------------------------------------
# 1. 中径
# --------------------------------------------------------------------------

def basic_triangle_height(pitch):
    """基本三角形高 H = sqrt(3)/2 * P。"""
    return H_FACTOR * pitch


def pitch_diameter_from_limits(major, minor, pitch):
    """由大径/小径推**中径** d2（按 ISO 68-1 基本牙型）。

    推导：d2 = d - 0.75H，d1 = d - 1.25H
      =>  d2 = d - 0.75H
    而 (d + d1)/2 = d - 0.625H，比 d2 大 0.25H = H/8。
    所以**绝不能用平均直径冒充中径**。

    返回 (d2, 说明)。pitch <= 0 时无法计算，返回 (None, 原因)。
    """
    if pitch is None or pitch <= 0.0:
        return None, "pitch must be > 0, got %r" % (pitch,)
    if major is None or minor is None:
        return None, "major/minor is None"
    d2 = major - 0.75 * basic_triangle_height(pitch)
    avg = (major + minor) / 2.0
    return d2, {
        "method": "iso68_basic",
        "d2": d2,
        "average_diameter": avg,
        # 两者之差恒为 +H/8，可用于回归断言
        "bias_vs_average": avg - d2,
        "expected_bias": basic_triangle_height(pitch) / 8.0,
    }


def pitch_diameter_from_flanks(k_left, b_left, k_right, b_right, pitch, major):
    """由真实牙侧直线解**中径**（几何法，优先使用）。

    中径的定义是「牙厚 = 牙槽宽 = P/2 处的直径」。
    在深度 y 处（y 自大径面向内为正），左牙侧横坐标 x_L 与右牙侧 x_R：

        x_L = (y - b_left) / k_left
        x_R = (y - b_right) / k_right
        牙宽 width(y) = x_R - x_L

    令 width(y) = P/2 解出 y，则 d2 = major - 2y。

    参数：
        k_left, b_left   —— 左牙侧直线 y = k*x + b 的斜率与截距
        k_right, b_right —— 右牙侧直线同上
        pitch            —— 螺距 P（mm）
        major            —— 大径（mm）

    返回 (d2, info) 或 (None, 原因)。**平行线 / 退化斜率返回 None**，绝不抛异常。
    """
    if pitch is None or pitch <= 0.0:
        return None, "pitch must be > 0, got %r" % (pitch,)
    if major is None:
        return None, "major is None"
    for k in (k_left, k_right):
        if k is None or abs(k) < 1e-12:
            return None, "degenerate slope k=%r" % (k,)

    half = pitch / 2.0
    den = (1.0 / k_right) - (1.0 / k_left)
    if abs(den) < 1e-12:
        return None, "flanks are parallel (den=%r)" % (den,)

    y = (half + (b_right / k_right) - (b_left / k_left)) / den
    d2 = major - 2.0 * y
    return d2, {"method": "flank_width", "depth": y, "pitch": pitch, "major": major}


def mid_diameter(major, minor, pitch, flanks=None, mode="geometric"):
    """中径统一入口 —— 全仓只允许调这一个函数。

    mode:
        "geometric" —— 优先用牙侧线几何解；缺失时退回 iso68_basic；都不可用返回 None
        "limits"    —— 只用大径/小径按 ISO 68-1 推（不依赖牙侧拟合质量）
        "average"   —— **兼容旧行为**：(大径+小径)/2，带 H/8 系统偏差，仅为回退用
    返回 (value, info)。
    """
    if mode == "average":
        if major is None or minor is None:
            return None, {"method": "average", "error": "major/minor is None"}
        return (major + minor) / 2.0, {
            "method": "average",
            "warning": "平均直径不是中径，恒偏 H/8",
        }

    if mode == "geometric" and flanks is not None:
        kL, bL, kR, bR = flanks
        v, info = pitch_diameter_from_flanks(kL, bL, kR, bR, pitch, major)
        if v is not None:
            return v, info
        # 几何解失败 → 记录原因后回退
        fallback, finfo = pitch_diameter_from_limits(major, minor, pitch)
        finfo["fallback_from"] = info
        return fallback, finfo

    return pitch_diameter_from_limits(major, minor, pitch)


# --------------------------------------------------------------------------
# 2. 牙侧倾角与牙型角
# --------------------------------------------------------------------------

def incline_from_slope(slope):
    """由直线斜率求与 x 轴的夹角（度，0~90）。斜率无穷大返回 90。"""
    if slope is None:
        return None
    return math.degrees(math.atan(abs(slope)))


def v_angle_from_inclines(incline_left, incline_right):
    """由两侧牙侧倾角求牙型角：v = 180 - (左倾 + 右倾)。"""
    if incline_left is None or incline_right is None:
        return None
    return 180.0 - (incline_left + incline_right)


def v_angle_from_slopes(slope_left, slope_right):
    """由两条牙侧线斜率直接求牙型角（等价于 v_angle_from_inclines，但少一次输入）。"""
    return v_angle_from_inclines(
        incline_from_slope(slope_left), incline_from_slope(slope_right)
    )


def angle_stats(values):
    """一组角度值的统计量（用于「均值 ± 极差 / 标准差」报告）。

    空列表返回全 None；单值标准差按 0 处理（样本标准差在 n<2 时无定义）。
    """
    if values is None:
        values = []
    clean = [v for v in values if v is not None]
    n = len(clean)
    if n == 0:
        return {"n": 0, "mean": None, "min": None, "max": None,
                "range": None, "std": None}
    mean = sum(clean) / float(n)
    if n < 2:
        std = 0.0
    else:
        var = sum((v - mean) ** 2 for v in clean) / float(n - 1)
        std = math.sqrt(var)
    return {
        "n": n,
        "mean": mean,
        "min": min(clean),
        "max": max(clean),
        "range": max(clean) - min(clean),
        "std": std,
    }


def included_angle_deg(v1, v2):
    """两个向量的夹角（度）。零向量返回 None，不抛异常。"""
    n1 = math.sqrt(v1[0] ** 2 + v1[1] ** 2 + (v1[2] ** 2 if len(v1) > 2 else 0.0))
    n2 = math.sqrt(v2[0] ** 2 + v2[1] ** 2 + (v2[2] ** 2 if len(v2) > 2 else 0.0))
    if n1 < 1e-15 or n2 < 1e-15:
        return None
    dot = v1[0] * v2[0] + v1[1] * v2[1]
    if len(v1) > 2 and len(v2) > 2:
        dot += v1[2] * v2[2]
    c = dot / (n1 * n2)
    if c > 1.0:
        c = 1.0
    elif c < -1.0:
        c = -1.0
    return math.degrees(math.acos(c))


# --------------------------------------------------------------------------
# 3. 直线求交（带守护）
# --------------------------------------------------------------------------

def cross_point_safe(line1, line2, eps=1e-12):
    """两直线交点。**平行 / 退化时返回 None**，不抛 ZeroDivisionError。

    line 格式与 Algrm_Luowen.cross_point 一致：
        [[x1, y1, ...], [x2, y2, ...]]
    返回 [x, y, 0] 或 None。
    """
    try:
        x1, y1 = line1[0][0], line1[0][1]
        x2, y2 = line1[1][0], line1[1][1]
        x3, y3 = line2[0][0], line2[0][1]
        x4, y4 = line2[1][0], line2[1][1]
    except (TypeError, IndexError):
        return None

    dx1 = x2 - x1
    dx2 = x4 - x3
    # 两条都是竖直线
    if abs(dx1) < eps and abs(dx2) < eps:
        return None
    # L1 竖直：x 恒定
    if abs(dx1) < eps:
        x = x1
        if abs(dx2) < eps:
            return None
        k2 = (y4 - y3) / dx2
        b2 = y3 - x3 * k2
        return [x, k2 * x + b2, 0]
    k1 = (y2 - y1) / dx1
    b1 = y1 - x1 * k1
    # L2 竖直
    if abs(dx2) < eps:
        return [x3, k1 * x3 + b1, 0]
    k2 = (y4 - y3) / dx2
    # 平行
    if abs(k1 - k2) < eps:
        return None
    b2 = y3 - x3 * k2
    x = (b2 - b1) / (k1 - k2)
    return [x, k1 * x + b1, 0]


# --------------------------------------------------------------------------
# 4. 峰值检测相关
# --------------------------------------------------------------------------

def pitch_to_distance(x_data, pitch_mm):
    """把**物理螺距(mm)** 换算成 scipy.signal.find_peaks 需要的 **distance（点数）**。

    旧代码直接把 mm 值（如 1.6）当点数传给 find_peaks，单位错配 → 漏检/误检。
    正确做法：distance_pts = round(pitch_mm / 平均采样步距)。
    """
    n = len(x_data) if x_data is not None else 0
    if n < 2:
        return 1
    span = 0.0
    for i in range(1, n):
        span += abs(x_data[i] - x_data[i - 1])
    dx = span / float(n - 1)
    if dx <= 0.0 or pitch_mm is None or pitch_mm <= 0.0:
        return 1
    d = int(round(pitch_mm / dx))
    return d if d >= 1 else 1


def prominence_of(y_data, frac=0.2):
    """按峰谷差的 frac 估一个 prominence 下限，给 find_peaks 抑制噪声小峰。"""
    if y_data is None or len(y_data) == 0:
        return None
    lo = min(y_data)
    hi = max(y_data)
    span = hi - lo
    if span <= 0.0:
        return None
    return span * frac


def find_peaks_safe(y_data, distance=1, prom_frac=0.2):
    """带 prominence 的 find_peaks 包装。scipy 缺失或数据为空时返回 ([], [])。

    Return: (peak_indices, trough_indices) 两个 list（不是 ndarray）。
    """
    try:
        from scipy import signal
    except ImportError:
        return [], []
    n = len(y_data) if y_data is not None else 0
    if n < 3:
        return [], []
    prom = prominence_of(y_data, prom_frac)
    kwargs = {"distance": max(1, int(distance))}
    if prom is not None:
        kwargs["prominence"] = prom

    try:
        peaks = signal.find_peaks(y_data, **kwargs)[0].tolist()
        troughs = signal.find_peaks([-v for v in y_data], **kwargs)[0].tolist()
        return peaks, troughs
    except Exception:
        return [], []


# --------------------------------------------------------------------------
# 5. 回归断言用的解析参考值
# --------------------------------------------------------------------------

def expected_bias_average_vs_d2(pitch):
    """(d+d1)/2 相对 d2 的系统偏差，恒为 H/8。用于单测断言。"""
    return basic_triangle_height(pitch) / 8.0


# --------------------------------------------------------------------------
# 6. 稳健直线拟合（Huber IRLS）
# --------------------------------------------------------------------------
#
# 为什么要有这一节：
#   现场 Algrm_Luowen.py:133-148 用 np.polyfit(x, y, 1) 拟合 5 段牙侧线。
#   一是最小二乘对离群点（反光尖刺、飞点、边沿误判）零抵抗，
#   二是 polyfit 走 Vandermonde + lstsq，x 是绝对扫描坐标（几十 mm），
#   条件数很大 → 每次运行都报 RankWarning: Polyfit may be poorly conditioned。
#
#   本节的 IRLS 用**中心化**的加权最小二乘（只对 x - x_mean 求 Sxx），
#   既消掉了 Vandermonde 病态，又把离群点用 Huber 权自动降权。

HUBER_DELTA = 1.345            # 95% 渐近效率的经典取值（Huber 1981, Proposal 2）
MAD_TO_SIGMA = 1.4826          # 正态一致化系数：sigma ≈ 1.4826 * MAD
HUBER_OUTLIER_CUT = 6.0        # 「硬离群」判据（学生化残差，单位=稳健 sigma）
# 尺度纠偏（G7）的开关系数：只有当 OLS 残差尺度 s_ols 超过 K 倍的 Theil-Sen 尺度
# s_ts 时，才认为「OLS 尺度被飞点污染」并改用 s_ts 做分母。取 3.0 而不是 1.0，
# 是因为干净数据上小 n 的 s_ols/s_ts 也会抖到 2.65（n=7 的 p95），K=1.0 会把误开率
# 从 0.0395 抬到 0.1120；K=3.0 时误开率回到 0.091 而同场景检出率仍是 1.000。
# 标定见 _t9_verify.md 的 (K, cut) 二维表。
HUBER_SCALE_K = 3.0


def _huber_fail(reason, n=0, extra=None):
    """Huber 拟合的失败返回体（结构固定，调用方不必 try/except）。"""
    out = {
        "ok": False,
        "reason": reason,
        "slope": None,
        "intercept": None,
        "weights": None,
        "residual_scale": None,
        "outliers_mask": None,
        "n": n,
        "n_iter": 0,
        "converged": False,
        "delta": None,
        "studentize": None,
        "robust_used": False,
        "slope_ols": None,
        "intercept_ols": None,
        "hard_outliers_mask": None,
        "hard_outliers_mask_gate": None,
        "hard_outliers_mask_scale": None,
        "hard_outliers_mask_ext": None,
        "hard_outliers_mask_ols": None,
        "hard_outliers_mask_final": None,
        "u_max_gate": None,
        "u_max_scale": None,
        "u_max_ext": None,
        "u_max_ols": None,
        "u_max_final": None,
        "scale_used": None,
        "gate_basis": "ols_mad_union_external_studentized_union_theilsen_scale",
        "gate_cut": float(HUBER_OUTLIER_CUT),
        "converged_reason": "failed",
        "stalled": False,
        "n_dropped": 0,
        "residual_rms": None,
        "method": "huber_irls",
    }
    if extra:
        out.update(extra)
    return out


def _weighted_line_fit(x, y, w):
    """加权最小二乘 y = k*x + b —— **中心化**写法，规避 Vandermonde 病态。

    返回 (slope, intercept, ok)。ok=False 表示设计矩阵退化（x 全等 / 权重全 0）。
    """
    import numpy as np

    sw = float(np.sum(w))
    if not np.isfinite(sw) or sw <= 0.0:
        return None, None, False
    xb = float(np.sum(w * x)) / sw
    yb = float(np.sum(w * y)) / sw
    dx = x - xb
    sxx = float(np.sum(w * dx * dx))
    if not np.isfinite(sxx) or sxx <= 0.0:
        return None, None, False
    sxy = float(np.sum(w * dx * (y - yb)))
    slope = sxy / sxx
    intercept = yb - slope * xb
    if not (np.isfinite(slope) and np.isfinite(intercept)):
        return None, None, False
    return slope, intercept, True


def _robust_scale(residuals):
    """MAD → 正态一致的稳健标准差估计。完美拟合（MAD=0）返回 0.0。"""
    import numpy as np

    med = float(np.median(residuals))
    mad = float(np.median(np.abs(residuals - med)))
    s = MAD_TO_SIGMA * mad
    if not np.isfinite(s) or s <= 0.0:
        return 0.0
    return s


def _leverage_scale(x):
    """OLS 杠杆 h_ii 的开方修正因子 sqrt(1 - h_ii)，下限 0.05 防除零。

    短牙侧段（7~15 点）最外侧的点杠杆最大（h≈0.5），Huber 的普通残差对它
    “看不见”，却恰好是飞点最容易落在的位置。用残差 / sqrt(1-h)（学生化残差）
    作为判据后，端点飞点能被更早压住 —— 实测 n=7、端点 30× 飞点时
    斜率中位误差从 5.5e-3 降到 3.9e-3（再降 30%）。
    """
    import numpy as np

    n = int(x.size)
    dx = x - np.mean(x)
    sxx = float(np.sum(dx * dx))
    if n < 2 or sxx <= 0.0:
        return None
    h = 1.0 / n + (dx * dx) / sxx
    return np.sqrt(np.maximum(1.0 - h, 0.05))


def _externally_studentized(x, resid, lev_adj):
    """外学生化残差 |e_i| / (s_(i) * sqrt(1-h_ii))，s_(i) 由**剔除第 i 点后**的点集估计。

    这是 Belsley / Kuh / Renshaw 的标准口径：判第 i 点时，尺度和直线里都不含 i，
    所以既不自指（不依赖稳健解），又不会因为「飞点把 OLS 线整体拉歪、连带抬高
    MAD 尺度」而失明 —— 后者正是 OLS-MAD 口径在短段上检出率为 0 的原因。

    实现要点（线性模型，p=2 个参数，自由度 n-3）：
        RSS_(i) = RSS - e_i^2 / (1 - h_ii)     ← 一次性删掉第 i 点后的残差平方和
        s_(i)   = sqrt(RSS_(i) / (n - 3))
    n < 4 时删点后自由度不足，退化为「删除残差 / MAD」（仍是不含该点尺度的近似）。
    """
    import numpy as np

    n = int(resid.size)
    e = np.asarray(resid, dtype=float)
    lev = np.asarray(lev_adj, dtype=float)
    if n == 0:
        return np.zeros(0, dtype=float)

    # lev_adj = sqrt(max(1-h_ii, 0.05))（见 _leverage_scale），平方即得 1-h_ii 并保留同样下限
    one_minus_h = np.maximum(lev * lev, 1e-12)
    rss = float(np.sum(e * e))

    if n < 4:
        # 自由度不足：用删除残差的中位数绝对偏差估尺度（仍然不含被判点自身的主导权）
        d = e / one_minus_h
        s = _robust_scale(d)
        if s <= 0.0:
            return np.where(np.abs(e) > 1e-15, np.inf, 0.0)
        return np.abs(d) / s

    dof = float(n - 3)
    out = np.empty(n, dtype=float)
    for i in range(n):
        rss_i = rss - e[i] * e[i] / one_minus_h[i]
        if rss_i < 0.0:
            rss_i = 0.0
        s_i = math.sqrt(rss_i / dof)
        if s_i <= 0.0:
            # 其余点完美共线：该点只要有一点残差就无限可疑
            out[i] = np.inf if abs(e[i]) > 1e-15 else 0.0
        else:
            out[i] = abs(e[i]) / (s_i * max(lev[i], 1e-12))
    return out


def _theilsen_scale(x, y):
    """Theil-Sen 参考线的残差尺度（1.4826 * MAD），用作「抗污染尺度」的对照。

    为什么需要它：u_ols 与 u_ext 的分母都是**拟合残差**的函数，而拟合本身可能被
    飞点带走。t7 单元测试里那个用例就是典型：n=12、一个 +125σ 的高杠杆首点 +
    一个 −90σ 的中段点，OLS 斜率被拉偏 0.049 → 剩下 10 个干净点普遍偏离 0.8 →
    MAD 尺度从 0.02 涨到 0.75 → u_ols 只有 3.698、u_ext 3.492，**两个口径同时失明**
    （这是尺度被污染，不是自指问题）。现场同理：飞点越极端，越容易把尺度一起抬高。

    Theil-Sen 斜率 = 所有点对斜率的中位数，不看残差、n 小也稳，因此它的尺度在
    飞点存在时比 OLS 尺度干净得多（实测 s_ols/s_ts：t7 用例形状 p50=18.27，
    双端 30x、n=12 时 p50=7.44）。

    注意与原「死路」的区别：这里只用 Theil-Sen 的**尺度**做 u_ols 的分母对照，
    不用它的残差本身当统计量（后者干净数据上 p95 达 10.45、误开 12.6%，已否决）。

    返回 float；点数不足或全部同 x 时返回 0.0（调用方据此退回 u_ols）。
    """
    import numpy as np

    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    n = int(x.size)
    if n < 3:
        return 0.0
    pair_slopes = []
    for i in range(n - 1):
        dx = x[i + 1:] - x[i]
        ok = np.abs(dx) > 1e-15
        if np.any(ok):
            pair_slopes.append((y[i + 1:][ok] - y[i]) / dx[ok])
    if not pair_slopes:
        return 0.0
    slopes = np.concatenate(pair_slopes)
    k_ts = float(np.median(slopes))
    b_ts = float(np.median(y - k_ts * x))
    return _robust_scale(y - (k_ts * x + b_ts))


def huber_fit_line(x, y, delta=1.345, max_iter=50, tol=1e-6, studentize=True):
    """Huber 稳健直线拟合 y = slope * x + intercept（IRLS 迭代重加权最小二乘）。

    模型：残差 r_i = y_i - (k*x_i + b)，尺度 s = 1.4826 * MAD(r)（稳健，不被离群点抬高）。
          u_i = |r_i| / (s * sqrt(1 - h_ii))          ← studentize=True 时
          w_i = 1                    (u_i <= delta)
          w_i = delta / u_i          (u_i >  delta)   ← Huber 权，离群点被降权但不丢弃
    每轮用 w 解一次**加权**最小二乘，直到 k/b 的相对变化 < tol。

    参数：
        x, y   —— 等长的数值序列（list / ndarray 均可）；NaN/inf 对会被剔除并计数
        delta  —— Huber 阈值（以稳健 sigma 为单位）。默认 1.345 = 95% 渐近效率
        max_iter —— 最大 IRLS 轮数（默认 50）
        tol    —— 相对收敛阈值（默认 1e-6）
        studentize —— 是否用 sqrt(1-h_ii) 修正杠杆点（默认 True）。
                      现场牙侧段只有 7~15 点，最外侧点的杠杆 h≈0.5，
                      普通 Huber 残差对它“看不见”，而飞点恰好易落在两端；
                      学生化后端点飞点更早被压住（详见 _leverage_scale 注释）。
                      传 False 可退回教科书版的标准 Huber。

    **干净数据门控（重要）**：IRLS 跑完后检查有没有学生化残差 > HUBER_OUTLIER_CUT(=6)
    的「硬离群点」。一个都没有时，说明这组点里没有值得抵抗的东西，直接返回 OLS 解，
    与 np.polyfit 数值上完全一致（实测干净数据上 |Δslope| ≈ 0，而纯 Huber 会有
    1e-4~3e-4 的漂移，因为它对高斯噪声尾部也会降权 ~27% 的点）。
    只有确实存在硬离群点时，slope/intercept 才是 IRLS 的稳健解。
    这个决策记录在 robust_used 里，两种解都给出（slope_ols/intercept_ols），
    方便现场做 A/B 对比而不必跑两遍。

    **门控判据口径（F3 修正）**：判「有没有硬离群点」用的是**OLS 残差**算出的
    学生化残差（`hard_outliers_mask_ols` / `u_max_ols`），不是 IRLS 稳健解自己的
    残差（`hard_outliers_mask` / `u_max_final`）。后者是结果，用它决定「要不要用
    稳健解」会形成循环论证：稳健解被某个点拉偏后该点残差被放大，于是「有离群点」
    被自己的偏移证明出来。实测 Example (4)(1) TROUGH 的 OLS u_max 只有 5.15（<6），
    旧门控却因稳健解 u_max=22.83 而打开，斜率翻 11 倍、外推偏 0.145mm。

    返回 dict（**永不抛异常**）：
        ok             bool   拟合是否成功
        reason         str    失败原因；成功为 None
        slope          float  斜率 k
        intercept      float  截距 b
        weights        ndarray 最终 Huber 权（∈(0, 1]，1 表示完全信任）
        residual_scale float  最终稳健尺度 s（MAD 口径的 sigma 估计；完美拟合为 0.0）
        outliers_mask  ndarray bool，|r_i| > delta * s 的点（仅标记，未从拟合中剔除）
        hard_outliers_mask ndarray bool，**OLS 残差口径** u>6（门控用的就是它，F3 后语义变更）
        hard_outliers_mask_ols ndarray bool，同上（别名，便于审计时一眼看出口径）
        hard_outliers_mask_final ndarray bool，IRLS 稳健解口径 u>6（**仅诊断，不参与决策**）
        u_max_ols      float  最大学生化残差（OLS 口径）→ 门控判据
        u_max_final    float  最大学生化残差（稳健解口径）→ 仅供诊断
        gate_basis     str    "ols"（门控判据的来源器，便于现场审计）
        gate_cut       float  HUBER_OUTLIER_CUT 的当前值
        converged_reason str  "param_tol" / "stalled" / "max_iter" / "degenerate_weight" / "failed"
        stalled        bool   是否因停滞提前退出（F4：要打电话告警的那种）
        n              int    参与拟合的点数
        n_iter         int    实际迭代轮数
        converged      bool   是否在 tol 内收敛
        n_dropped      int    被剔除的 NaN/inf 点数
        residual_rms   float  最终残差 RMS（普通口径，便于和 polyfit 对比）
        method         str    "huber_irls"

    纯 numpy + 标准库；numpy 缺失时返回 ok=False 而不是 ImportError。
    """
    try:
        import numpy as np
    except ImportError:
        return _huber_fail("numpy not available")

    if delta is None or delta <= 0.0:
        return _huber_fail("delta must be > 0, got %r" % (delta,))
    if max_iter is None or int(max_iter) < 1:
        return _huber_fail("max_iter must be >= 1, got %r" % (max_iter,))
    if tol is None or tol <= 0.0:
        return _huber_fail("tol must be > 0, got %r" % (tol,))

    try:
        xa = np.asarray(x, dtype=float).ravel()
        ya = np.asarray(y, dtype=float).ravel()
    except (TypeError, ValueError):
        return _huber_fail("x/y is not numeric")

    if xa.size != ya.size:
        return _huber_fail(
            "length mismatch: len(x)=%d len(y)=%d" % (xa.size, ya.size),
            min(xa.size, ya.size),
        )

    finite = np.isfinite(xa) & np.isfinite(ya)
    n_dropped = int(xa.size - int(np.count_nonzero(finite)))
    xa = xa[finite]
    ya = ya[finite]
    n = int(xa.size)
    if n < 2:
        return _huber_fail("need at least 2 finite points, got %d" % n, n)

    span = float(np.max(xa) - np.min(xa))
    if span <= 0.0:
        return _huber_fail(
            "degenerate_x: all x equal (%r), slope is undefined" % (float(xa[0]),),
            n,
        )

    w = np.ones(n, dtype=float)
    slope, intercept, ok = _weighted_line_fit(xa, ya, w)
    if not ok:
        return _huber_fail("degenerate_x: singular design matrix (x span %r)" % (span,), n)
    slope_ols, intercept_ols = slope, intercept

    # 学生化残差的分母 sqrt(1-h_ii)。studentize=False 时退化为普通 Huber。
    lev_adj = _leverage_scale(xa) if studentize else None
    if lev_adj is None:
        lev_adj = np.ones(n, dtype=float)

    # ----------------------------------------------------------------
    # F3 修正：门控判据不得与「是否该用稳健解」自指
    # ----------------------------------------------------------------
    # 旧实现用 IRLS 解自己的残差算 hard_mask，而稳健解一旦被某个点拉偏，
    # 该点残差被放大、s 又因降权而缩小 → 「u>6 ⇒ 该用稳健解」自我实现（循环论证）。
    # 实测：Example (4)(1) TROUGH 的 OLS u_max 只有 5.15（<6），
    #      稳健解 u_max 却是 22.83 → 门控凭自己的结论证明自己该出手。
    #
    # 这里同时算三个**非自指**统计量（都不使用稳健解），再取并集：
    #   u_ols   —— 评审报告建议的口径：OLS 残差 / (s_ols * sqrt(1-h))
    #   u_ext   —— 外学生化残差（Belsley/Kuh/Renshaw）：删掉第 i 点后重估尺度，
    #              所以判第 i 点时用的线里**不含 i**
    #   u_scale —— 尺度纠偏：把分母换成不被残差污染的抗污染尺度（见下）
    # 三者补的是不同失明机理：
    #   * u_ols 在短段端点飞点上失明（n=7~9 检出率 0.000，飞点把整条线拉向自己）；
    #     u_ext 补上（1.000）。
    #   * u_ext 在长段多个中等飞点被 masking（n=60、3×10σ 实测 t=5.06~5.23 < 6）；
    #     u_ols 补上（9.15~11.58）。
    #   * 两者同时失明于「尺度被污染」：t7 用例形状 n=12、+125σ 高杠杆首点 + −90σ
    #     中段点，u_ols=3.698 / u_ext=3.492 都 < 6；u_scale 补上（115.569）。
    # 标定数字见 _t9_verify.md 的并集表。
    resid_ols = ya - (slope_ols * xa + intercept_ols)
    s_ols = _robust_scale(resid_ols)
    if s_ols > 0.0:
        u_ols = np.abs(resid_ols / lev_adj) / s_ols
    else:
        u_ols = np.zeros(n, dtype=float)      # 完美直线：没有任何点可疑
    u_ext = _externally_studentized(xa, resid_ols, lev_adj)
    u_max_ols = float(np.max(u_ols)) if n > 0 else 0.0
    u_max_ext = float(np.max(u_ext)) if n > 0 else 0.0
    gate_u = np.maximum(u_ols, u_ext)
    # 第三项：尺度纠偏。前两项的分母都来自**拟合残差**，拟合被飞点带走时分母一起被
    # 抬高，于是两者可以同时失明。用 Theil-Sen 的尺度做对照：只有当
    # s_ols > HUBER_SCALE_K * s_ts（OLS 尺度确实被污染）时才换用 s_ts，否则保持原分母
    # —— 干净数据上两者本来就接近（s_ols/s_ts p50 1.00~1.05），不触发就不改行为。
    s_ts = _theilsen_scale(xa, ya)
    scale_used = "ols"
    if s_ts > 0.0 and s_ols > HUBER_SCALE_K * s_ts:
        u_scale = np.abs(resid_ols / lev_adj) / s_ts
        scale_used = "theilsen"
    else:
        u_scale = u_ols
    u_max_scale = float(np.max(u_scale)) if n > 0 else 0.0
    gate_u = np.maximum(gate_u, u_scale)
    u_max_gate = float(np.max(gate_u)) if n > 0 else 0.0
    hard_mask_ols = u_ols > HUBER_OUTLIER_CUT     # 诊断用（评审报告建议的口径）
    hard_mask_ext = u_ext > HUBER_OUTLIER_CUT     # 诊断用（外学生化口径）
    hard_mask_scale = u_scale > HUBER_OUTLIER_CUT  # 诊断用（尺度纠偏口径）
    hard_mask_gate = gate_u > HUBER_OUTLIER_CUT   # **门控实际使用的口径**

    converged = False
    converged_reason = "max_iter"
    n_iter = 0
    prev_d = None
    stagnant = 0
    STALL_ROUNDS = 5          # 连续这么多轮 ds/db 不再下降 → 认定停滞
    # 用上一轮参数与权重，IRLS 主循环
    for _ in range(int(max_iter)):
        n_iter += 1
        resid = ya - (slope * xa + intercept)
        s_cur = _robust_scale(resid)
        if s_cur > 0.0:
            u = np.abs(resid / lev_adj) / s_cur
            w_new = np.where(u <= delta, 1.0, delta / np.maximum(u, 1e-300))
        else:
            # 完美直线 / 残差全 0：不降权，避免除零
            w_new = np.ones(n, dtype=float)
        slope_new, intercept_new, ok_new = _weighted_line_fit(xa, ya, w_new)
        if not ok_new:
            converged_reason = "degenerate_weight"
            break       # 权重把有效点压没了：保留上一轮结果
        ds = abs(slope_new - slope)
        db = abs(intercept_new - intercept)
        slope, intercept = slope_new, intercept_new
        w = w_new
        if ds <= tol * max(1.0, abs(slope)) and db <= tol * max(1.0, abs(intercept)):
            converged = True
            converged_reason = "param_tol"
            break
        # F4：真实数据上见过「s 单调下降、db 停在 1e-4」的慢收敛极限环，
        # 打满 50 轮也没有意义，而且现场从 n_iter=50 看不出是停滞还是没给够轮数。
        # 这里显式识别停滞：相对步长连续 STALL_ROUNDS 轮不再变小就提前退出，
        # 并把原因写进 converged_reason（"stalled"），由调用方决定是否告警/回退。
        d = max(ds / max(1.0, abs(slope)), db / max(1.0, abs(intercept)))
        if prev_d is not None and d >= prev_d * 0.999:
            stagnant += 1
            if stagnant >= STALL_ROUNDS:
                converged_reason = "stalled"
                break
        else:
            stagnant = 0
        prev_d = d

    # 用最终参数重算权重 / 尺度 / 离群标记，保证三者与 slope/intercept 自洽
    resid = ya - (slope * xa + intercept)
    s_final = _robust_scale(resid)
    if s_final > 0.0:
        u = np.abs(resid / lev_adj) / s_final
        weights = np.where(u <= delta, 1.0, delta / np.maximum(u, 1e-300))
        outliers_mask = u > delta
        hard_mask = u > HUBER_OUTLIER_CUT
        rms = float(np.sqrt(np.mean(resid * resid)))
    else:
        u = np.zeros(n, dtype=float)
        weights = np.ones(n, dtype=float)
        outliers_mask = np.zeros(n, dtype=bool)
        hard_mask = np.zeros(n, dtype=bool)
        rms = float(np.sqrt(np.mean(resid * resid)))
    u_max_final = float(np.max(u)) if n > 0 else 0.0

    # 「干净数据」门控：没有任何硬离群点时，Huber 权重对纯高斯噪声也无谓地降权
    # 十几个百分点（实测 n=60 时 ~27% 的点 w<1），会带来 1e-4 量级的斜率漂移。
    # 既然没有需要抵抗的东西，就退回 OLS —— 与 np.polyfit 数值上完全一致，
    # 这样「开关关闭 / 无可疑点」的路径与旧行为逐位等价，现场的对比才可信。
    #
    # F3：判据用 hard_mask_gate（OLS/MAD 与外学生化的并集，见上文），**不是** hard_mask。
    #     稳健解自己的残差是「结果」，不能拿来决定「要不要用稳健解」。
    robust_used = bool(np.any(hard_mask_gate))
    if not robust_used:
        slope, intercept = slope_ols, intercept_ols
        resid = ya - (slope * xa + intercept)
        s_final = _robust_scale(resid)
        # 既然输出的是 OLS 解，权重就如实报成全 1、不标任何离群点 ——
        # 否则调用方会拿着一张“有降权”的权重表去质疑一条根本没降权的线。
        weights = np.ones(n, dtype=float)
        outliers_mask = np.zeros(n, dtype=bool)
        rms = float(np.sqrt(np.mean(resid * resid)))

    return {
        "ok": True,
        "reason": None,
        "slope": float(slope),
        "intercept": float(intercept),
        "weights": weights,
        "residual_scale": float(s_final),
        "outliers_mask": outliers_mask,
        # 【语义变更，F3】hard_outliers_mask 现在表示**门控实际使用的**硬离群点集合，
        # 即 OLS/MAD 与外学生化两个非自指口径的并集（max(u_ols, u_ext) > HUBER_OUTLIER_CUT）。
        # 其余口径仅作诊断、不参与任何决策：
        #   hard_outliers_mask_ols   —— 评审报告建议的 OLS 残差 / MAD 口径
        #   hard_outliers_mask_ext   —— 外学生化残差口径
        #   hard_outliers_mask_final —— 旧实现的 IRLS 稳健解自身残差口径（自指，已废弃）
        "hard_outliers_mask": hard_mask_gate,
        "hard_outliers_mask_gate": hard_mask_gate,
        "hard_outliers_mask_scale": hard_mask_scale,
        "hard_outliers_mask_ext": hard_mask_ext,
        "hard_outliers_mask_ols": hard_mask_ols,
        "hard_outliers_mask_final": hard_mask,
        "u_max_gate": u_max_gate,
        "u_max_scale": u_max_scale,
        "u_max_ext": u_max_ext,
        "u_max_ols": u_max_ols,
        "u_max_final": u_max_final,
        "scale_used": scale_used,
        "gate_basis": "ols_mad_union_external_studentized_union_theilsen_scale",
        "gate_cut": float(HUBER_OUTLIER_CUT),
        # F4：收敛可观测。「param_tol」= 参数相对变化达标；
        #      「stalled」= 连续若干轮步长不再下降，提前退出（精度与收敛样本无显著差异，
        #      但**必须让现场看得见**）；「max_iter」= 打满轮数；「degenerate_weight」= 权重退化。
        "converged_reason": converged_reason,
        "stalled": bool(converged_reason == "stalled"),
        "n": n,
        "n_iter": n_iter,
        "converged": converged,
        "delta": float(delta),
        "studentize": bool(studentize),
        "robust_used": robust_used,
        "slope_ols": float(slope_ols),
        "intercept_ols": float(intercept_ols),
        "n_dropped": n_dropped,
        "residual_rms": rms,
        "method": "huber_irls",
    }


def huber_polyfit1(x, y, delta=1.345, max_iter=50, tol=1e-6, out_info=None,
                   studentize=True):
    """`np.polyfit(x, y, 1)` 的**可直接替换**薄封装。返回 np.array([slope, intercept])。

    调用方原样保留 zz[0] / zz[1] 的用法即可：
        zz = huber_polyfit1(x_data[j1_1:j1_2], y_data[j1_1:j1_2])

    与 polyfit 的差异：
      * 稳健：Huber 权自动降低离群点影响（默认 delta=1.345，约 95% 高斯效率）
      * 中心化求解：不再触发 "RankWarning: Polyfit may be poorly conditioned"
      * 失败不抛异常：退化/全等 x 时回退到普通最小二乘；仍不可解时返回 [0.0, mean(y)]

    要看诊断信息就传一个 dict 给 out_info，会填进 huber_fit_line 的整份结果
    （含 ok / weights / outliers_mask / residual_scale），调用方可用 out_info["ok"]
    判断是否真正用了稳健解。
    """
    try:
        import numpy as np
    except ImportError:
        return None

    res = huber_fit_line(x, y, delta=delta, max_iter=max_iter, tol=tol,
                         studentize=studentize)
    if out_info is not None:
        try:
            out_info.update(res)
        except AttributeError:
            pass
    if res["ok"]:
        return np.array([res["slope"], res["intercept"]], dtype=float)

    # 回退 1：普通最小二乘（同样中心化，绝不报警告）
    try:
        xa = np.asarray(x, dtype=float).ravel()
        ya = np.asarray(y, dtype=float).ravel()
    except (TypeError, ValueError):
        return np.array([0.0, 0.0], dtype=float)
    n = int(min(xa.size, ya.size))
    if n >= 2:
        w = np.ones(n, dtype=float)
        k, b, ok = _weighted_line_fit(xa[:n], ya[:n], w)
        if ok:
            if out_info is not None:
                try:
                    out_info["fallback"] = "ols"
                except (TypeError, AttributeError):
                    pass
            return np.array([k, b], dtype=float)
    # 回退 2：x 全等 / 点数不足 —— 给一条“常数线”，保证调用方不崩
    if n >= 1:
        return np.array([0.0, float(np.mean(ya[:n]))], dtype=float)
    return np.array([0.0, 0.0], dtype=float)
