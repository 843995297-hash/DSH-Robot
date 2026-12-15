# -*- coding: utf-8 -*-
"""luowen_config.py —— 配置外置。

解决的问题：main.py 原来把**路径、IP、端口、HTTP 凭据**全部硬编码在函数体里
（`HTTPBasicAuth('admin','123456')`、`192.168.10.232`、`192.168.20.18`、
`D:\\lW_JianCe\\...`）。换一条产线就要改源码重新打包，且有凭据入库风险。

设计：
  1. 所有键都有**内置默认值**，配置文件缺失/损坏时程序行为与改造前一致 → 可回退。
  2. 支持三级覆盖：内置默认 < `config.ini` < 环境变量 `LW_<KEY>`。
  3. 凭据优先读环境变量，`config.ini` 里只允许放占位符。
  4. Python 3.6.5 兼容（仅用 configparser + os.environ）。
"""

from __future__ import division

import os

try:
    import configparser
except ImportError:                      # pragma: no cover
    import ConfigParser as configparser

DEFAULT_INI = "D:\\lW_JianCe\\config.ini"

# 内置默认 = 现场现有行为（改造前后一致，便于回退）
DEFAULTS = {
    # --- 网络：UDP 服务（本机监听）---
    "udp.bind_ip": "192.168.10.232",
    "udp.bind_port": "19967",
    "udp.timeout_s": "5.0",

    # --- 网络：下游设备 ---
    # 上位机已改走 DZDC 的 C10/C11 TCP（见下面 dzdc.*）。peer.sensor_* 只保留
    # 给老配置文件读，程序不再使用，别按这两个值去连。
    "peer.sensor_ip": "192.168.10.232",
    "peer.sensor_port": "7125",
    # PLC（收合格/不合格结果）
    "peer.plc_ip": "192.168.20.18",
    "peer.plc_port": "19966",

    # --- 网络：上位机 DZDC（C10 取参数 / C11 回结果，TCP 短连接）---
    # 口径来自现场 TCP 版 main.py：connect → sendall → 读到 @#$ 为止 → close。
    # 默认开着是因为用户要求「直接替换」原来的 UDP K,1/K,2 链路，不是可选共存。
    "dzdc.enabled": "1",
    "dzdc.host": "127.0.0.1",
    "dzdc.port": "7122",
    "dzdc.timeout_s": "5.0",
    # 产品编号：C10 请求与 C11 上传都要带，现场不同工件/工位可能不同
    "comm.prod_no": "1001",

    # --- HTTP 取数（相机数据日志）---
    "http.url": "http://192.168.10.76/FileBrowser/Download?Path=%2FDataLogs%2FExample.csv",
    "http.user": "admin",
    "http.password": "",              # ← 空表示必须从环境变量 LW_HTTP_PASSWORD 取
    "http.timeout_s": "10.0",
    "http.connect_timeout_s": "5.0",  # 只等「连上」，读正文由 http.timeout_s 兜底

    # --- 路径 ---
    "path.data_root": "D:\\lW_JianCe",
    "path.csv_dir": "D:\\lW_JianCe\\DZICS_CSVDATA",
    "path.plot_dir": "D:\\lW_JianCe\\DZICS_PLOT",
    "path.first_plot": "D:\\lW_JianCe\\FIRSTPLOT",
    "path.pic_dir": "D:\\lW_JianCe\\DzicsPic",
    "path.excel": "D:\\lW_JianCe\\data_luowen\\检测数据.xlsx",
    "path.db": "D:\\lW_JianCe\\data_luowen\\measurement.db",
    "path.log_dir": "D:\\lW_JianCe\\logs",
    "path.csv_cache": "D:\\lW_JianCe\\data_luowen\\Example.csv",

    # --- 单位换算（与 main.py:197-198 一致，改动会影响数值口径）---
    "unit.servo_to_mm": "100.0",
    "unit.read_to_mm": "10000.0",

    # --- 行为开关 ---
    # 注意：write_excel 目前只是占位开关，**v2 入口尚未接线**。
    # 需要继续写 Excel 时，请跑旧 main.py（算法与入口都未改动），或按
    # 交付说明里的「Excel 按需导出」步骤用 store.export_csv 转出后手工转表。
    "flags.write_excel": "0",
    "flags.use_frame_v2": "0",        # 1 = 我方发 v2 帧；0 = 发旧 v1 帧
    "flags.prefer_local_csv": "0",    # 1 = 不请求 HTTP，直接读本地最新 CSV
    "flags.plot_enabled": "1",
    "flags.heartbeat_s": "1.0",
    "flags.ack_timeout_ms": "200",
    "flags.retry_attempts": "3",
}

# 敏感键：只从环境变量读，不从 ini 读
SECRET_KEYS = {
    "http.password": "LW_HTTP_PASSWORD",
}


class Config(object):
    """点号键配置。`cfg.get('udp.bind_port')` / `cfg.get_int(...)` / `cfg.get_float(...)`。"""

    def __init__(self, ini_path=None, defaults=None, use_env=True):
        self.ini_path = ini_path if ini_path is not None else DEFAULT_INI
        self.defaults = dict(defaults or DEFAULTS)
        self.use_env = use_env
        self._values = {}
        self.sources = {}            # key -> 'default' | 'ini' | 'env'
        self.loaded_from_ini = False
        self.ini_error = None
        self.reload()

    # ------------------------------------------------------------ 载入
    def reload(self):
        self._values = {}
        self.sources = {}
        ini_vals = {}

        # ① ini
        try:
            if self.ini_path and os.path.isfile(self.ini_path):
                cp = configparser.RawConfigParser()
                cp.read(self.ini_path, encoding="utf-8")
                for sec in cp.sections():
                    for k, v in cp.items(sec):
                        ini_vals["%s.%s" % (sec, k)] = v.strip()
                self.loaded_from_ini = True
                self.ini_error = None
        except Exception as e:
            self.ini_error = "%s: %s" % (e.__class__.__name__, e)
            ini_vals = {}

        # ② 合并：default < ini（凭据除外）< env
        for k, dv in self.defaults.items():
            self._values[k] = dv
            self.sources[k] = "default"

        for k, v in ini_vals.items():
            if k in SECRET_KEYS:
                continue                      # 凭据不允许落 ini
            self._values[k] = v
            self.sources[k] = "ini"

        if self.use_env:
            for k in list(self._values.keys()) + list(SECRET_KEYS.keys()):
                env_key = "LW_" + k.upper().replace(".", "_")
                if os.environ.get(env_key) is not None:
                    self._values[k] = os.environ[env_key]
                    self.sources[k] = "env"
            # 凭据专用环境变量（更明确的名字）
            for k, env_key in SECRET_KEYS.items():
                if os.environ.get(env_key) is not None:
                    self._values[k] = os.environ[env_key]
                    self.sources[k] = "env"

    # ------------------------------------------------------------ 读
    def get(self, key, default=None):
        if key in self._values:
            return self._values[key]
        if key in self.defaults:
            return self.defaults[key]
        return default

    def get_int(self, key, default=0):
        try:
            return int(str(self.get(key, default)).strip())
        except (TypeError, ValueError):
            return default

    def get_float(self, key, default=0.0):
        try:
            return float(str(self.get(key, default)).strip())
        except (TypeError, ValueError):
            return default

    def get_bool(self, key, default=False):
        v = str(self.get(key, "1" if default else "0")).strip().lower()
        return v in ("1", "true", "yes", "on", "y", "t")

    # ------------------------------------------------------------ 派生
    def http_credentials(self):
        """返回 (user, password, is_placeholder)。

        password 为空时返回 (user, "", True)，调用方应跳过 HTTP 取数并告警，
        **而不是**带着空密码去反复撞 401。
        """
        u = self.get("http.user", "admin")
        p = self.get("http.password", "") or ""
        return u, p, (p == "")

    def udp_endpoints(self):
        """便捷视图：本机监听 + 三个对端。

        ``sensor`` 保留给老调用方（值仍是已废弃的 ``peer.sensor_*``）；
        上位机现在走 ``dzdc``（C10/C11 TCP），新代码请用 ``dzdc_endpoint()``。
        """
        return {
            "bind": (self.get("udp.bind_ip"), self.get_int("udp.bind_port", 19967)),
            "sensor": (self.get("peer.sensor_ip"), self.get_int("peer.sensor_port", 7125)),
            "plc": (self.get("peer.plc_ip"), self.get_int("peer.plc_port", 19966)),
            "dzdc": self.dzdc_endpoint(),
        }

    def dzdc_endpoint(self):
        """上位机 DZDC 地址 -> ``(host, port)``，配错也返回可用的默认值。"""
        host = str(self.get("dzdc.host", "127.0.0.1") or "").strip() or "127.0.0.1"
        port = self.get_int("dzdc.port", 7122)
        if not (0 < port < 65536):
            port = 7122
        return host, port

    def as_dict(self, hide_secrets=True):
        out = {}
        for k, v in self._values.items():
            if hide_secrets and (k in SECRET_KEYS or "password" in k):
                out[k] = "***" if v else ""
            else:
                out[k] = v
        return out

    def describe(self):
        """一行诊断摘要（启动日志用）。"""
        return ("config(ini=%s loaded=%r sources: env=%d ini=%d default=%d err=%r)"
                % (self.ini_path, self.loaded_from_ini,
                   sum(1 for s in self.sources.values() if s == "env"),
                   sum(1 for s in self.sources.values() if s == "ini"),
                   sum(1 for s in self.sources.values() if s == "default"),
                   self.ini_error))


_GLOBAL = None


def get_config(ini_path=None, reload=False):
    """进程级单例。"""
    global _GLOBAL
    if _GLOBAL is None or reload:
        _GLOBAL = Config(ini_path)
    return _GLOBAL


if __name__ == "__main__":
    c = Config(ini_path="__nonexistent__.ini")
    print(c.describe())
    print("bind:", c.udp_endpoints()["bind"])
    print("use_frame_v2:", c.get_bool("flags.use_frame_v2"))
    u, p, placeholder = c.http_credentials()
    print("http user=%r placeholder=%r" % (u, placeholder))
    print("dict:", c.as_dict())
