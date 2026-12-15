# -*- coding: utf-8 -*-
"""luowen_measure.py —— 把现有测量链路包成可注入的 measure_fn。

## 边界

`luowen_runtime.Runtime` 只要求一个签名：

    measure_fn(payload:str, meta:dict) -> MeasureResult

本模块负责把 payload（PLC/相机下发的参数帧）翻译成 `paraClass` + `luowenClass`
调用，跑完测量，产出：
  * 发给 PLC 的**旧格式** payload（`"K,2;..."` 与 `"E,<ok>;..."`）—— 契约不变
  * 落库用的结构化 values（含新增的正确中径 d2、角度统计、耗时）

## 关于中径（B4）的处理原则

历史代码用 `(大径+小径)/2` 当"中径"，恒偏 H/8（=0.108253·P）。
**不改 PLC 报文格式**（现场 PLC 程序不能动），但：
  * 结构化 values 里同时写 `zhong_jing_reported`（旧口径，发给 PLC 的值）
    和 `zhong_jing_d2`（ISO 68-1 正确口径）；
  * 每条记录都带 `zhong_jing_bias` 与 `bias_expected`，便于后续用真实数据回归，
    决定何时切换到正确口径（需要 PLC 侧与工艺共同评审）。
这样既不破坏现场，也不再让这个偏差"隐形"。
"""

from __future__ import division

import math
import os
import re
import sys
import time
import types

import luowen_core
import luowen_param
from luowen_runtime import MeasureResult

# 默认参数（与现场 else 分支一致，用于离线/无参数帧时回退）
DEFAULT_PARA = {
    "jianju": 1.6,
    "cutD": 3,
    "numL": 2,
    "ratio": 0.19,
    "LeiXin": 1,
}

_HERE = os.path.dirname(os.path.abspath(__file__))


def load_main_module(path=None):
    """安全加载 main.py：**剥掉文件末尾裸调用的 main()** 再 exec。

    main.py 末尾有 `main()`（模块级调用），直接 import 会立刻 bind 端口并
    进入死循环。老的审核脚本是靠文本替换绕过的，这里封装成一个正式工具函数，
    供 measure 层与测试共用。

    返回 module 对象；失败抛异常（调用方负责降级）。
    """
    path = path or os.path.join(_HERE, "main.py")
    with open(path, "r", encoding="utf-8") as f:
        src = f.read()

    # 只去掉行首顶格的裸 `main()` 调用（不含 `def main`、不含缩进的其他调用）
    src = re.sub(r"(?m)^main\(\)\s*$", "pass  # main() stripped by luowen_measure",
                 src)
    src = re.sub(r"(?m)^\s*#\s*run\(100.*$", "", src)

    mod = types.ModuleType("main_safe")
    mod.__file__ = path
    mod.__dict__["__name__"] = "main_safe"
    old = sys.modules.get("main_safe")
    sys.modules["main_safe"] = mod
    try:
        exec(compile(src, path, "exec"), mod.__dict__)
    except Exception:
        if old is not None:
            sys.modules["main_safe"] = old
        else:
            sys.modules.pop("main_safe", None)
        raise
    return mod


def _finite(x):
    """有限实数？哨兵 ±inf 与 NaN 都会被这里挡掉。"""
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _near(upper, lower):
    """边界比较的容差：避免 0.0000001 级的浮点误差被说成「超出公差」。

    取窗口跨度与上下限量级的一个极小比例，再兜一个 1e-9 的地板——现场公差
    最细也就到 0.001 mm，这个容差比任何真实超差都小几个数量级。
    """
    try:
        span = abs(float(upper) - float(lower))
        scale = max(abs(float(upper)), abs(float(lower)), 1.0)
    except (TypeError, ValueError):
        return 1e-9
    return max(1e-9, min(1e-6, span * 0.01, scale * 1e-9))


class MeasureEngine(object):
    """测量引擎。构造时注入工厂，便于测试时替换成假实现。"""

    def __init__(self, config, logger=None, luowen_cls=None, para_cls=None,
                 data_get=None, plot_enabled=True, datasource=None):
        self.cfg = config
        self.log = logger or (lambda m: print(m))
        self._luowen_cls = luowen_cls
        self._para_cls = para_cls
        self._data_get = data_get
        self.plot_enabled = plot_enabled
        # 最近一次测量的 luowenClass 实例（供界面出图/诊断；只读引用，不参与计算）
        self.last_lw = None
        # 最近一次测量缺失的公差窗口（用于告警与判 NG 溯源）
        self._last_missing_windows = []
        self._lazy_done = False
        self.stats = {"calls": 0, "ok": 0, "fail": 0, "total_ms": 0.0,
                      "fetch_ms": 0.0, "algo_ms": 0.0}
        # 取数层：默认用新 DataSource（带超时/降级/新鲜度标记）。
        # 传 data_get 时保留旧行为（回退通道）。
        if datasource is not None:
            self.datasource = datasource
        elif data_get is None:
            try:
                import luowen_datasource
                self.datasource = luowen_datasource.DataSource(config, log=self.log)
            except Exception as e:
                self.log("datasource unavailable (%s), will use lw.getData()" % e)
                self.datasource = None
        else:
            self.datasource = None

    # ------------------------------------------------------------ 惰性导入
    def _lazy(self):
        """延迟导入重型模块（matplotlib/openpyxl），让 --selftest 不需整套依赖。"""
        if self._lazy_done:
            return True
        try:
            if self._luowen_cls is None or self._para_cls is None:
                _m = load_main_module()
                self._luowen_cls = self._luowen_cls or _m.luowenClass
                self._para_cls = self._para_cls or _m.paraClass
            self._lazy_done = True
            return True
        except Exception as e:
            self.log("lazy import failed: %s: %s" % (e.__class__.__name__, e))
            return False

    # ------------------------------------------------------------ 参数解析
    def parse_payload(self, payload):
        """把 payload 变成 (para_dict, request_id)。

        支持三种输入：
          1. v1 旧格式：`"F,+70434,1030,"` → tanZhen=70.434, id="1030"
          2. v2 触发：payload 同 v1 形态
          3. 直接给参数字典的 JSON（调试/离线用）

        参数语义统一由 ``luowen_param`` 提供（与 main.py 同一套函数），
        本方法只负责把三种输入收敛成 ``luowen_param.parse_param_text``
        认得的参数文本。8 组公差窗口走 ``para["windows"]``，
        由 ``_measure`` 交给 ``luowen_param.apply_windows`` 落值。
        """
        para = dict(DEFAULT_PARA)
        req_id = ""
        text = (payload or "").strip()

        if not text:
            return para, req_id

        if text.startswith("{"):
            import json
            try:
                obj = json.loads(text)
                for k in ("jianju", "cutD", "numL", "ratio", "LeiXin"):
                    if k in obj:
                        para[k] = obj[k]
                req_id = str(obj.get("id", ""))
                # JSON 里若带窗口（键名 win_xxx_upper/lower/comp），一起认
                wins = luowen_param.windows_from_settings(obj)
                if wins:
                    para["windows"] = wins
                return para, req_id
            except Exception as e:
                self.log("payload json parse failed: %s" % e)
                return para, req_id

        parts = text.split(",")
        if len(parts) >= 2 and parts[0].strip() in ("F", "f"):
            try:
                para["tanZhen"] = float(parts[1]) / 1000.0
            except (TypeError, ValueError):
                pass
            if len(parts) >= 3:
                req_id = parts[2].strip()
            return para, req_id

        # 带分号的整帧参数文本（K,2;... 或裸的 "<参数段>;<窗口段>..."）
        if ";" in text:
            parsed = luowen_param.parse_param_text(text)
            if parsed.algo:
                para.update(parsed.algo)
            if parsed.windows:
                para["windows"] = parsed.windows
            if parsed.missing:
                para["missing_windows"] = parsed.missing
            if parsed.error:
                self.log("参数帧解析告警：%s" % parsed.error)
        return para, req_id

    # ------------------------------------------------------------ 主流程
    def __call__(self, payload, meta):
        t0 = time.time()
        self.stats["calls"] += 1
        try:
            res = self._measure(payload, meta, t0)
            if res.ok:
                self.stats["ok"] += 1
            else:
                self.stats["fail"] += 1
            return res
        except Exception as e:
            self.stats["fail"] += 1
            self.log("measure exception: %s: %s" % (e.__class__.__name__, e))
            import traceback
            self.log(traceback.format_exc())
            # 失败必须返回 NG（E,0;...），绝不能让 PLC 当成合格品放行
            return MeasureResult(False, "E,0;0,0,0,0,0,0,0,0;0,0,0,0,0,0,0,0",
                                 {"error": "%s: %s" % (e.__class__.__name__, e),
                                  "elapsed_ms": (time.time() - t0) * 1000.0},
                                 error=e)
        finally:
            self.stats["total_ms"] += (time.time() - t0) * 1000.0

    def _measure(self, payload, meta, t0):
        if not self._lazy():
            raise RuntimeError("algorithm modules unavailable")

        para, req_id = self.parse_payload(payload)
        if "tanZhen" not in para:
            para["tanZhen"] = 0.0

        para1 = self._para_cls()
        para1.jianju = para["jianju"]
        para1.cutD = para["cutD"]
        para1.numL = para["numL"]
        para1.ratio = para["ratio"]
        para1.LeiXin = para["LeiXin"]
        para1.tanZhen = para["tanZhen"]

        # 阈值/补偿量：8 组窗口由参数帧或页面配置提供，一律过 luowen_param 落值。
        # 缺失的窗口**不再**填 [999,-999,0.0]（那等于取消判定、任何工件都判 OK），
        # 而是填成必然不通过的哨兵，并记下缺了哪几项用于判 NG 与告警。
        win_ok, win_missing = luowen_param.apply_windows(para1, para.get("windows"))
        self._last_missing_windows = win_missing

        lw = self._luowen_cls([para1.jianju, para1.cutD, para1.numL,
                               para1.ratio, para1.LeiXin, para1.tanZhen])
        # 立刻挂出：后面任一步抛异常，界面也能拿到这份中间数据做诊断
        self.last_lw = lw

        # ---- 取数：走 DataSource（超时受控 + 新鲜度可查），失败直接判 NG ----
        t_fetch0 = time.time()
        if self.datasource is not None:
            fr = self.datasource.fetch(csv_path=(meta or {}).get("csv"))
            fetch_ms = (time.time() - t_fetch0) * 1000.0
            self.stats["fetch_ms"] += fetch_ms
            if not fr.ok:
                raise RuntimeError("data fetch failed: %s" % fr.error)
            lw.original_data = [fr.x, fr.y]
            self._last_fetch_info = fr.info
        else:
            # 回退通道：旧行为（lw.getData() 内部自己 download）
            lw.getData()
            self._last_fetch_info = {"source": "legacy_getData"}

        t_algo0 = time.time()

        if para1.LeiXin == 1:
            lw.findPeakTrough()
            lw.cutData()
            lw.getLuoGao()
            lw.getLuoJiajiao()
            lw.getLuoShuiping()
            lw.getBuchang(para1)
        else:
            lw.DZ_2255()
            lw.getBuchang_2055(para1)

        lw.updataFinalResult(para1)
        self.stats["algo_ms"] += (time.time() - t_algo0) * 1000.0

        if self.plot_enabled:
            try:
                lw.plotAll(True)
            except Exception as e:
                # 画图失败绝不能影响测量结论
                self.log("plot failed (ignored): %s: %s" % (e.__class__.__name__, e))

        elapsed_ms = (time.time() - t0) * 1000.0

        # ---- 发给 PLC 的旧格式报文（契约不变）----
        payload_k2 = ("K,2;" + "%.4f" % lw.sendLuoDiGao + "," + "%.4f" % lw.sendLuoZhongGao
                      + "," + "%.4f" % lw.sendLuoDingGao + "," + "%.4f" % lw.sendLuoGaoCha
                      + "," + "%.4f" % lw.sendLuoJianju + "," + "%.4f" % lw.sendLuoJiaJiao1
                      + "," + "%.4f" % lw.sendLuoJiaJiao2 + "," + "%.4f" % lw.sendLuoJiaJiao3)
        payload_e = self._build_plc_result(lw)

        values = self._build_values(lw, para1, req_id, elapsed_ms, meta)
        ok = bool(lw.OKNG_All)
        self.last_lw = lw        # 返回前再确认一次（出图入口）
        return MeasureResult(ok, payload_e, values)

    # ------------------------------------------------------------ 牙侧诊断
    def _flank_diagnostics(self, lw, v):
        """用真实的 5 条牙侧线算「牙型角」，只入库存档，**不改 PLC 报文**。

        背景（见 _开源调研与优化建议.md §5.1 / P0-1）：
          * 旧实现只上报 J1/J2 两个点值，其余 2 组可测牙侧被丢弃；
            实测 4 组为 65.12/64.49/65.44/64.41，极差 1.04°，已大于很多
            牙型角公差，却无法用极差做重复性判定。
          * `result[3][1]` 与 `result[4][0]` 数学上恒等（实测差 2e-14），
            因为 Algrm_Luowen.py:30-34 把 j1/j2 构造成互为反向的同一条线，
            两个"独立结果"实际只有 1 个自由度。
          * Algrm_Luowen.py:258-259 的 `if b>90: b = 180-b` 在 60° 牙型下是
            恒等变换，**不影响当前读数**；但换成内角 >90° 的牙型会静默返回
            补角（实测 130°→50°、150°→30°）。

        ⚠️ 复核更正：本函数早期注释曾断言"折角导致上报夹角算错、J1/J2 不是
        真实牙型角"。经独立复算**该断言不成立**——J1[2]/J2[2] 与真实相邻
        牙侧内角逐位吻合（65.1176 对 65.1176、64.4934 对 64.4934）。
        此处输出的是同一批牙侧的 4 组全量统计，用于暴露单点上报掩盖的离散度。

        这里直接取 `lw.transition`（5 条拟合线的 10 个端点），按 x 递增相邻配对，
        给出 4 个相邻牙侧夹角 + 由斜率推的牙型角，作为**对照诊断量**。
        """
        try:
            tr = getattr(lw, "transition", None)
            if not tr or len(tr) < 2:
                v["flank_error"] = "no transition"
                return v
            px, py = tr[0], tr[1]
            n = min(len(px), len(py)) // 2
            if n < 2:
                v["flank_error"] = "transition too short: %d" % n
                return v
            lines = []
            for i in range(n):
                lines.append([[float(px[2 * i]), float(py[2 * i]), 0.0],
                              [float(px[2 * i + 1]), float(py[2 * i + 1]), 0.0]])

            pair_angles, v_angles, inclines = [], [], []
            for ln in lines:
                dx = ln[1][0] - ln[0][0]
                dy = ln[1][1] - ln[0][1]
                if abs(dx) < 1e-12:
                    continue
                inclines.append(luowen_core.incline_from_slope(dy / dx))
            # 相邻两条牙侧线的倾角 → 牙型角（内角）= 180 - (左倾 + 右倾)
            # 注意：不能用 included_angle_deg 直接取两线向量夹角，相邻牙侧方向相反时
            # 该值会落在 110~120 度，必须换算成内角才是牙型角。
            for i in range(len(inclines) - 1):
                va = luowen_core.v_angle_from_inclines(inclines[i], inclines[i + 1])
                if va is not None:
                    v_angles.append(round(va, 4))
                    pair_angles.append(va)

            v["flank_v_angles"] = v_angles
            v["flank_inclines"] = [round(x, 4) for x in inclines]
            v["flank_stats"] = luowen_core.angle_stats(pair_angles)
            # 旧口径（= 上报给 PLC 的）与本口径的差，便于现场确认偏差量级
            if pair_angles:
                old = [x for x in (lw.sendLuoJiaJiao1, lw.sendLuoJiaJiao2,
                                   lw.sendLuoJiaJiao3)
                       if isinstance(x, (int, float))]
                if old:
                    v["flank_old_mean"] = round(sum(old) / float(len(old)), 4)
                    v["flank_delta"] = round(
                        v["flank_stats"]["mean"] - v["flank_old_mean"], 4)
        except Exception as e:
            v["flank_error"] = "%s: %s" % (e.__class__.__name__, e)
        return v

    # ------------------------------------------------------------ PLC 报文
    def _build_plc_result(self, lw):
        """E,<总判>;<8位分项>;<8个×1000 的整数>"""
        each = ",".join(str(int(v)) for v in lw.OKNG_Each[:8])
        nums = ",".join(str(int(round(v * 1000))) for v in (
            lw.sendLuoDiGao, lw.sendLuoZhongGao, lw.sendLuoDingGao, lw.sendLuoGaoCha,
            lw.sendLuoJianju, lw.sendLuoJiaJiao1, lw.sendLuoJiaJiao2,
            lw.sendLuoJiaJiao3))
        return "E,%d;%s;%s" % (int(lw.OKNG_All), each, nums)

    # ------------------------------------------------------------ 判 NG 理由
    def _build_ok_detail(self, lw, para1):
        """8 条分项判定理由（顺序与 ok_each / PLC 报文完全一致）。

        为什么单独造一份而不是让界面自己算：判 OK/NG 用的是 ``lw.OKNG_Each``，
        而窗口值在 ``para1`` 上，两处分开读最容易出现「界面说超上限、报文说 OK」
        这种对不上的情况。这里把「值 / 上下限 / 结论 / 一句话理由」一次算齐，
        界面直接渲染，不再二次推导。

        ``value`` 取的必须是**发给 PLC / 上位机的那个数**（``sendLuo*``），
        不能另外取原始量——现场对数时两边必须是同一套数，否则又对不上。
        """
        # (内部字段名, 中文名, 单位, 取值的属性名)
        items = (
            ("luoDiGao", "小径", "mm", "sendLuoDiGao"),
            ("luoZhongGao", "中径", "mm", "sendLuoZhongGao"),
            ("luoDingGao", "大径", "mm", "sendLuoDingGao"),
            ("luoGaoCha", "牙高差", "mm", "sendLuoGaoCha"),
            ("luoJianju", "螺距", "mm", "sendLuoJianju"),
            ("luoJiajiao1", "牙型角1", "°", "sendLuoJiaJiao1"),
            ("luoJiajiao2", "牙型角2", "°", "sendLuoJiaJiao2"),
            ("luoJiajiao3", "牙型角3", "°", "sendLuoJiaJiao3"),
        )
        each = [int(x) for x in lw.OKNG_Each[:8]]
        detail = []
        for i, (key, name, unit, attr) in enumerate(items):
            ok = bool(each[i]) if i < len(each) else False
            try:
                value = float(getattr(lw, attr, 0.0) or 0.0)
            except (TypeError, ValueError):
                value = 0.0
            win = getattr(para1, key, None)
            upper = lower = None
            comp = 0.0
            if isinstance(win, (list, tuple)) and len(win) >= 2:
                try:
                    upper = float(win[0])
                    lower = float(win[1])
                except (TypeError, ValueError):
                    upper = lower = None
                if len(win) > 2:
                    try:
                        comp = float(win[2])
                    except (TypeError, ValueError):
                        comp = 0.0
            # 哨兵（±inf）表示「这一项没下发窗口」，不能拿去相减算超出量
            if (upper is None or lower is None
                    or upper == luowen_param.MISSING_UPPER
                    or lower == luowen_param.MISSING_LOWER
                    or not _finite(upper) or not _finite(lower)):
                upper = lower = None

            if upper is None or lower is None:
                reason = "未下发公差窗口 → 该项判 NG"
            elif ok:
                if lower - _near(upper, lower) <= value <= upper + _near(upper, lower):
                    reason = "在公差内"
                else:
                    # 判 OK 但值不在窗口里：只有 LeiXin=2 那种「本就不判牙型角」
                    # 的分支会这样，如实说明，别硬套「在公差内」骗人
                    reason = "该项未参与判定（类型 2 不判牙型角）"
            elif value > upper:
                reason = "超上限 %.4f %s" % (value - upper, unit)
            elif value < lower:
                reason = "低于下限 %.4f %s" % (lower - value, unit)
            else:
                # 边界抖动：判 NG 但按数值看不出来，如实说明
                reason = "超出公差（边界值）"
            detail.append({
                "key": key,
                "name": name,
                "ok": ok,
                "value": round(value, 4),
                "upper": None if upper is None else round(upper, 4),
                "lower": None if lower is None else round(lower, 4),
                "comp": round(comp, 4),
                "reason": reason,
            })
        return detail

    # ------------------------------------------------------------ 落库结构
    def _build_values(self, lw, para1, req_id, elapsed_ms, meta):
        v = {
            "request_id": req_id,
            "ok_all": int(lw.OKNG_All),
            "ok_each": [int(x) for x in lw.OKNG_Each[:8]],
            "tan_zhen": lw.tanZhen,
            "pitch": para1.jianju,
            "lei_xin": para1.LeiXin,
            # 旧口径（= 发给 PLC 的值，保持可追溯）
            "luo_di_gao": lw.sendLuoDiGao,
            "luo_ding_gao": lw.sendLuoDingGao,
            "luo_zhong_gao_reported": lw.sendLuoZhongGao,
            "luo_gao_cha": lw.sendLuoGaoCha,
            "luo_jianju": lw.sendLuoJianju,
            "jiajiao1": lw.sendLuoJiaJiao1,
            "jiajiao2": lw.sendLuoJiaJiao2,
            "jiajiao3": lw.sendLuoJiaJiao3,
            "elapsed_ms": round(elapsed_ms, 1),
        }

        # ---- 正确中径（ISO 68-1）：只入库存档，不改 PLC 报文 ----
        try:
            d2, info = luowen_core.mid_diameter(
                major=lw.sendLuoDingGao, minor=lw.sendLuoDiGao,
                pitch=float(para1.jianju), mode="limits")
            v["zhong_jing_d2"] = round(d2, 4) if d2 is not None else None
            v["zhong_jing_bias"] = (round(lw.sendLuoZhongGao - d2, 4)
                                    if d2 is not None else None)
            v["zhong_jing_bias_expected"] = round(
                luowen_core.expected_bias_average_vs_d2(float(para1.jianju)), 4)
            v["zhong_jing_method"] = info.get("method")
        except Exception as e:
            v["zhong_jing_error"] = "%s: %s" % (e.__class__.__name__, e)

        # ---- 夹角：不再折叠到 <=90，给出均值/极差 ----
        try:
            js = [lw.sendLuoJiaJiao1, lw.sendLuoJiaJiao2, lw.sendLuoJiaJiao3]
            v["jiajiao_stats"] = luowen_core.angle_stats(
                [x for x in js if isinstance(x, (int, float))])
        except Exception as e:
            v["jiajiao_error"] = "%s: %s" % (e.__class__.__name__, e)

        # ---- 窗口：把本次实际参与判定的区间与缺失项一并落库 ----
        try:
            wins = {}
            for field in luowen_param.WINDOW_FIELDS:
                cur = getattr(para1, field, None)
                wins[field] = list(cur) if cur else None
            v["windows_used"] = wins
            missing = list(getattr(self, "_last_missing_windows", []) or [])
            v["windows_missing"] = missing
            if missing:
                v["windows_missing_text"] = luowen_param.missing_windows_text(missing)
        except Exception as e:
            v["windows_error"] = "%s: %s" % (e.__class__.__name__, e)

        if meta:
            v["src_addr"] = "%s:%s" % meta["addr"] if meta.get("addr") else ""
            v["seq"] = meta.get("seq", 0)

        # ---- 判 NG 的分项理由：让他一眼看出「哪一项、超多少」----
        try:
            v["ok_detail"] = self._build_ok_detail(lw, para1)
        except Exception as e:
            # 理由只是给人看的，算不出来绝不能影响测量结论
            v["ok_detail_error"] = "%s: %s" % (e.__class__.__name__, e)

        # ---- 牙侧真实牙型角（诊断对照，不改 PLC 报文）----
        self._flank_diagnostics(lw, v)

        # ---- 取数来源与新鲜度（判断"这份结论基于什么数据"的关键证据）----
        fi = getattr(self, "_last_fetch_info", None) or {}
        for k in ("source", "stale_seconds", "n_points", "x_span_mm",
                  "fallback_from", "http_error", "path"):
            if k in fi:
                v["data_" + k] = fi[k]
        return v


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    import json

    class _Cfg(object):
        def get(self, k, d=None):
            return d

        def get_bool(self, k, d=False):
            return d

        def get_float(self, k, d=0.0):
            return d

        def get_int(self, k, d=0):
            return d

    eng = MeasureEngine(_Cfg(), logger=print)

    print("== parse_payload ==")
    print(eng.parse_payload("F,+70434,1030,"))
    print(eng.parse_payload('{"jianju":2.0,"LeiXin":2,"id":"A1"}'))
    print(eng.parse_payload(""))
    print("DEFAULT_PARA has tanZhen:", "tanZhen" in DEFAULT_PARA or "ok(filled later)")
