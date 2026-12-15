# -*- coding: utf-8 -*-
"""luowen_inputs.py —— 操作界面的「取数」适配层。

## 为什么要有这一层

界面要支持两种取数方式，而两者的**落点不同、失败形态也不同**：

  * 「本地复测文件」：人在现场挑一个 `XY_Data_*.csv` 复算，失败原因是
    "文件被占 / 路径不存在 / 格式不对"。
  * 「联网通讯下载」：从相机日志里 HTTP 拉最新 `Example.csv`，失败原因可能是
    "没配密码 / 相机不在线 / 401"，而且 `luowen_datasource` 会在失败时
    **降级到本地最新 CSV** 并把 `fallback_from` / `stale_seconds` 塞进 info。

界面不应该知道这些差异，更不应该自己去 glob CSV 或自己解析 —— 否则口径会和
现场测量结果对不上。所以这里只做三件事：

  1. 把两种模式收敛成一个 `resolve()` 入口，回传统一的
     `{'ok','mode','x','y','info','error','detail'}`；
  2. 把"降级"这件事**说人话**（`detail` 用中文讲清"未配置密码，已降级本地 CSV"），
     绝不静默 —— 静默降级会让操作员以为看到的是刚下载的新数据；
  3. 提供不阻塞界面的探活 `probe()`：**有总预算（deadline）**，不是每个目标
     各等一个 timeout，否则 4 个目标串行会把界面卡十几秒。

## 约束

* 仅标准库 + `requests`（项目原有依赖），现场 Python 3.6.5 可跑。
* 本模块**不**持久化模式；持久化归 `luowen_settings`，这里只持有进程内模式。
* 任何公开方法都不抛异常，失败一律 `ok=False` + 中文原因。
"""

from __future__ import division

import errno
import glob
import os
import socket
import time

import luowen_datasource

try:                                     # 单测/无配置环境下也允许 import
    import luowen_config
except Exception:                        # pragma: no cover
    luowen_config = None


MODES = ("local", "online")

MODE_LABELS = {
    "local": "本地复测文件",
    "online": "联网通讯下载",
}

# 扫描列表时单文件解析上限：超过就不解析（只给 points=None + 提示），
# 避免有人把几百 MB 的日志丢进 csv_dir 把界面拖死。
CSV_PARSE_MAX_BYTES = 8 * 1024 * 1024

# 探活总预算的硬上限（秒），防止界面传个 600 进来把自己锁死。
PROBE_MAX_TIMEOUT_S = 30.0

# 目录浏览上限：一个文件夹下几千个 CSV 也能列，但绝不无限枚举，
# 否则界面点进 C:\Windows\System32 这类目录会卡死。
DIR_LIST_MAX = 2000
SUB_DIR_MAX = 500


# ---------------------------------------------------------------- 小工具
def _make_logger(log):
    """把 callable / logger 对象统一成 `log(str)`。"""
    if log is None:
        return lambda msg: None
    if callable(log):
        return log
    for name in ("info", "warning", "warn", "debug"):
        fn = getattr(log, name, None)
        if callable(fn):
            return lambda msg, _f=fn: _f(msg)
    return lambda msg: None


def _fmt_time(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return ""


def _fmt_age(sec):
    """把"多少秒之前"写成人话。"""
    try:
        s = float(sec)
    except (TypeError, ValueError):
        return "时间未知"
    if s < 0:
        s = 0.0
    if s < 60:
        return "%.0f 秒前" % s
    if s < 3600:
        return "%.1f 分钟前" % (s / 60.0)
    if s < 86400:
        return "%.1f 小时前" % (s / 3600.0)
    return "%.1f 天前" % (s / 86400.0)


def _fmt_secs(s):
    """把预算秒数写成人话：0.05 秒别显示成 0.0 秒。"""
    try:
        v = float(s)
    except (TypeError, ValueError):
        return "未知"
    if v < 1.0:
        return "%.2f" % v
    return "%.1f" % v


def _fmt_size(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "大小未知"
    if n < 1024:
        return "%.0f B" % n
    if n < 1024 * 1024:
        return "%.1f KB" % (n / 1024.0)
    return "%.1f MB" % (n / (1024.0 * 1024.0))


class InputHub(object):
    """两种取数模式的统一入口。

    :param cfg: `luowen_config.Config`（通常是 `SettingsStore.effective_config()`，
                这样界面里改过的 IP/端口/URL 会立即生效）
    :param log: 日志回调 `log(str)`，或带 `.info()` 的 logger 对象
    """

    def __init__(self, cfg=None, log=None):
        if cfg is None:
            try:
                cfg = luowen_config.get_config() if luowen_config else None
            except Exception:
                cfg = None
        self.cfg = cfg
        self.log = _make_logger(log)
        self._mode = "local"          # 进程内模式；持久化由 luowen_settings 负责
        self.last = {}                # 最近一次 resolve 的结果（诊断/状态栏用）
        # 本进程 UDP 监听状态的查询回调（页面注入）；None = 不知道，别猜成
        # 「端口被占用」，见 _probe_udp_bind。
        self._bind_check = None

    # ------------------------------------------------------------ 配置读取
    def _get(self, key, default=None):
        if self.cfg is None:
            return default
        try:
            v = self.cfg.get(key, default)
        except Exception:
            return default
        return default if v is None else v

    def _get_int(self, key, default=0):
        try:
            return int(str(self._get(key, default)).strip())
        except (TypeError, ValueError):
            return default

    def _get_float(self, key, default=0.0):
        try:
            return float(str(self._get(key, default)).strip())
        except (TypeError, ValueError):
            return default

    def _get_bool(self, key, default=False):
        v = str(self._get(key, "1" if default else "0")).strip().lower()
        return v in ("1", "true", "yes", "on", "y", "t")

    def _credentials(self):
        """-> (user, password, is_placeholder)。cfg 不支持时按"未配置"处理。"""
        try:
            return self.cfg.http_credentials()
        except Exception:
            u = self._get("http.user", "admin")
            p = self._get("http.password", "") or ""
            return (u, p, p == "")

    def _csv_dir(self):
        return str(self._get("path.csv_dir", "") or "")

    def _datasource(self):
        """每次新建（DataSource 无状态），保证 cfg 被就地改动后立即生效。"""
        return luowen_datasource.DataSource(self.cfg, log=self.log)

    # ------------------------------------------------------------ 模式
    def set_mode(self, mode):
        """-> (ok, 中文原因)。非法值不改变当前模式。"""
        try:
            m = str(mode if mode is not None else "").strip().lower()
        except Exception:
            return (False, "模式参数无法识别（只支持 local / online）")
        if m in ("local", "本地", "本地复测", "file"):
            self._mode = "local"
            self.log("input mode -> local")
            return (True, "")
        if m in ("online", "联网", "联网通讯", "remote", "http"):
            self._mode = "online"
            self.log("input mode -> online")
            return (True, "")
        return (False, "非法模式 %r：只支持 local（本地复测文件）或 online（联网通讯下载）"
                % (mode,))

    def get_mode(self):
        return self._mode

    def mode_label(self, mode=None):
        m = self._mode if mode is None else mode
        return MODE_LABELS.get(m, str(m))

    def refresh(self, cfg=None):
        """换一份 cfg（界面改了 IP/端口后调用）。

        `SettingsStore.effective_config()` 每次都返回**新** Config 对象，所以
        长生命周期的 InputHub 如果不换 cfg，界面里改的值不会生效。
        这里保留当前模式不动，只换配置源。
        """
        if cfg is not None:
            self.cfg = cfg
        return self.cfg

    # ------------------------------------------------------------ 本地文件表
    def _scan_csv(self):
        """-> [(mtime, path, size)]，mtime 倒序。目录不存在时返回 []。"""
        out = []
        csv_dir = self._csv_dir()
        if not csv_dir or not os.path.isdir(csv_dir):
            return out
        try:
            paths = glob.glob(os.path.join(csv_dir, "*.csv"))
        except Exception as e:
            self.log("glob csv 失败: %s" % e)
            return out
        for p in paths:
            try:
                if not os.path.isfile(p):
                    continue
                st = os.stat(p)
            except Exception:
                continue
            out.append((st.st_mtime, p, st.st_size))
        out.sort(key=lambda t: t[0], reverse=True)
        return out

    def _points_of(self, path, size=None):
        """用 DataSource 解析一次拿 n_points。-> (points或None, 中文错误或None)"""
        if size is None:
            try:
                size = os.path.getsize(path)
            except Exception:
                size = 0
        if size and size > CSV_PARSE_MAX_BYTES:
            return (None, "文件过大（%s），已跳过解析" % _fmt_size(size))
        try:
            r = self._datasource().fetch(csv_path=path)
        except Exception as e:
            return (None, "解析异常：%s: %s" % (e.__class__.__name__, e))
        if not r.ok:
            return (None, "解析失败：%s" % (r.error or "未知原因"))
        try:
            return (int(r.info.get("n_points")), None)
        except (TypeError, ValueError):
            return (None, "解析结果没有点数")

    def list_local_files(self, limit=300):
        """-> [{path,name,size,mtime,mtime_str,age_s,points[,error]}]，mtime 倒序。"""
        try:
            n = int(limit)
        except (TypeError, ValueError):
            n = 300
        if n <= 0:
            n = 300

        rows = self._scan_csv()
        return self._items_of_rows(rows, n)   # 单文件失败不影响整表

    # ------------------------------------------------- 任意目录浏览（/api/fs）
    def data_root(self):
        """数据根目录 path.data_root；未配置时退回 csv_dir 的父目录，再退回 ''。"""
        root = str(self._get("path.data_root", "") or "").strip()
        if root:
            return root
        csv_dir = self._csv_dir()
        if csv_dir:
            try:
                return os.path.dirname(os.path.normpath(csv_dir))
            except Exception:
                return ""
        return ""

    def check_dir(self, dir_path):
        """校验并规范化一个待浏览目录。

        -> (绝对路径 或 None, 中文错误 或 None)；本方法绝不抛异常。
        明确的拒绝口径：空路径、含 ..、含非法字符、不存在、是文件而非目录、
        无权限读取。界面据 err 直接展示，不要再自己猜原因。
        """
        try:
            raw = str(dir_path if dir_path is not None else "").strip()
        except Exception:
            return (None, "目录路径无法识别（参数类型错误）")
        if not raw:
            return (None, "目录路径为空：请先选择一个文件夹")
        if "\x00" in raw:
            return (None, "目录路径含非法字符（\\x00）")
        # 允许分隔符两种写法，但禁止用 .. 做「上一级」——上级由返回的 parent 给，
        # 这样界面拿到的永远是服务端解析过的规范路径。
        parts = [p for p in raw.replace("\\", "/").split("/") if p not in ("", ".")]
        if ".." in parts:
            return (None, "路径中不允许出现 ..：请用「上级目录」返回上一层")
        try:
            full = os.path.abspath(os.path.normpath(raw))
        except Exception as e:
            return (None, "目录路径无法解析：%s" % (e.__class__.__name__,))
        try:
            if not os.path.exists(full):
                return (None, "目录不存在：%s" % full)
            if not os.path.isdir(full):
                return (None, "路径不是文件夹（可能是一个文件）：%s" % full)
        except Exception as e:
            return (None, "目录不可访问：%s: %s" % (e.__class__.__name__, e))
        return (full, None)

    def _items_of_rows(self, rows, n):
        """把 [(mtime, path, size)] 转成文件表条目；单文件失败不影响整表。"""
        now = time.time()
        items = []
        for mtime, path, size in rows[:n]:
            points, err = self._points_of(path, size)
            item = {
                "path": path,
                "name": os.path.basename(path),
                "size": int(size),
                "mtime": round(float(mtime), 3),
                "mtime_str": _fmt_time(mtime),
                "age_s": round(max(0.0, now - float(mtime)), 1),
                "points": points,
            }
            if err:
                item["error"] = err
            items.append(item)
        return items

    def list_local_files_in(self, dir_path, limit=300):
        """列出**任意目录**下的 CSV（不依赖 path.csv_dir）。

        -> [{path,name,size,mtime,mtime_str,age_s,points[,error]}]，mtime 倒序；
        目录不存在/是文件/无权限时返回 []（原因由 check_dir() 给出），绝不抛异常。
        """
        try:
            n = int(limit)
        except (TypeError, ValueError):
            n = 300
        if n <= 0:
            n = 300
        try:
            full, _err = self.check_dir(dir_path)
            if not full:
                return []
            try:
                names = glob.glob(os.path.join(full, "*.csv"))
            except Exception as e:
                self.log("glob 任意目录 csv 失败: %s" % e)
                return []
            rows = []
            for p in names:
                try:
                    if not os.path.isfile(p):
                        continue
                    st = os.stat(p)
                except Exception:
                    continue
                rows.append((st.st_mtime, p, st.st_size))
            rows.sort(key=lambda t: t[0], reverse=True)
            return self._items_of_rows(rows, n)
        except Exception as e:                       # 兜底：对外绝不抛
            self.log("list_local_files_in 异常：%s: %s" % (e.__class__.__name__, e))
            return []

    def list_subdirs(self, dir_path, limit=SUB_DIR_MAX):
        """-> [{name,path}]，按名称不区分大小写排序；目录不可用时 []，绝不抛异常。"""
        try:
            n = int(limit)
        except (TypeError, ValueError):
            n = SUB_DIR_MAX
        if n <= 0:
            n = SUB_DIR_MAX
        try:
            full, _err = self.check_dir(dir_path)
            if not full:
                return []
            try:
                names = os.listdir(full)
            except Exception as e:
                self.log("列出子目录失败（%s）：%s: %s"
                         % (full, e.__class__.__name__, e))
                return []
            subs = []
            for name in names:
                p = os.path.join(full, name)
                try:
                    if not os.path.isdir(p):
                        continue
                except Exception:
                    continue
                subs.append({"name": name, "path": p})
            subs.sort(key=lambda d: str(d.get("name") or "").lower())
            return subs[:n]
        except Exception as e:
            self.log("list_subdirs 异常：%s: %s" % (e.__class__.__name__, e))
            return []

    def list_roots(self):
        """-> [{name,path}]：可用盘符（Windows）或常见根目录（其它系统），绝不抛异常。"""
        out = []
        try:
            if os.name == "nt":
                for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                    root = "%s:\\" % ch
                    try:
                        if os.path.isdir(root):
                            out.append({"name": root, "path": root})
                    except Exception:
                        continue
            else:
                for root in ("/", os.path.expanduser("~")):
                    try:
                        if root and os.path.isdir(root):
                            out.append({"name": root, "path": root})
                    except Exception:
                        continue
        except Exception as e:
            self.log("list_roots 异常：%s: %s" % (e.__class__.__name__, e))
        return out

    def newest_local(self):
        """-> 最新一个 csv 的绝对路径；没有则 None。"""
        rows = self._scan_csv()
        if not rows:
            return None
        return rows[0][1]

    def local_count(self):
        return len(self._scan_csv())

    # ------------------------------------------------------------ 取数
    def _fail(self, mode, error, info=None):
        res = {
            "ok": False,
            "mode": mode,
            "x": [],
            "y": [],
            "info": info or {},
            "error": error,
            "detail": error,
        }
        self.last = res
        return res

    def resolve(self, mode=None, local_path=None):
        """按当前/指定模式取一份 (x, y)。

        -> {'ok','mode','x','y','info','error','detail'}
        `info` 原样透出 `luowen_datasource` 的 source / fallback_from /
        stale_seconds / n_points 等字段；`detail` 是给状态栏看的中文说明。
        """
        if mode is None:
            m = self._mode
        else:
            try:
                m = str(mode).strip().lower()
            except Exception:
                m = ""
            if m in ("本地", "本地复测", "file"):
                m = "local"
            elif m in ("联网", "联网通讯", "remote", "http"):
                m = "online"

        if m not in MODES:
            return self._fail(m or self._mode,
                              "非法取数模式 %r：只支持 local 或 online" % (mode,))
        try:
            if m == "local":
                return self._resolve_local(local_path)
            return self._resolve_online()
        except Exception as e:              # 兜底：本模块对外绝不抛
            self.log("resolve 异常: %s: %s" % (e.__class__.__name__, e))
            return self._fail(m, "取数过程异常：%s: %s" % (e.__class__.__name__, e))

    def _resolve_local(self, local_path):
        path = local_path
        if not path:
            path = self.newest_local()
            if not path:
                return self._fail(
                    "local",
                    "本地取数失败：目录 %s 下没有任何 CSV 文件"
                    % (self._csv_dir() or "(未配置 path.csv_dir)"))
            self.log("local 模式未指定文件，自动取最新: %s" % path)

        try:
            path = os.path.normpath(str(path))
        except Exception:
            return self._fail("local", "本地取数失败：文件路径无法识别 %r" % (local_path,))

        if not os.path.isfile(path):
            return self._fail("local", "本地取数失败：文件不存在 %s" % path)

        t0 = time.time()
        try:
            r = self._datasource().fetch(csv_path=path)
        except Exception as e:
            return self._fail("local", "本地取数异常：%s: %s"
                              % (e.__class__.__name__, e))

        info = dict(r.info or {})
        info["mode"] = "local"
        info["elapsed_ms"] = round((time.time() - t0) * 1000.0, 1)

        if not r.ok:
            return self._fail("local",
                              "本地文件没有有效数据：%s" % (r.error or path), info)

        res = {
            "ok": True,
            "mode": "local",
            "x": r.x,
            "y": r.y,
            "info": info,
            "error": None,
            "detail": "本地复测文件：%s（%d 点，%s）"
                      % (os.path.basename(path), len(r.x),
                         _fmt_size(info.get("bytes"))),
        }
        self.last = res
        return res

    def _resolve_online(self):
        t0 = time.time()
        try:
            r = self._datasource().fetch()
        except Exception as e:
            return self._fail("online", "联网取数异常：%s: %s"
                              % (e.__class__.__name__, e))

        info = dict(r.info or {})
        info["mode"] = "online"
        info["elapsed_ms"] = round((time.time() - t0) * 1000.0, 1)

        user, pwd, placeholder = self._credentials()
        src = str(info.get("source") or "")
        stale = info.get("stale_seconds")

        if src == "http":
            detail = ("联网下载成功：%s 字节，耗时 %.0f ms"
                      % (info.get("bytes", 0), float(info.get("http_ms") or 0.0)))
        elif src == "local_csv":
            # 降级的三种成因，逐一说明，绝不静默
            if placeholder:
                detail = ("联网模式：未配置密码（环境变量 LW_HTTP_PASSWORD），"
                          "已降级本地 CSV")
            elif info.get("fallback_from") == "http":
                detail = ("联网模式：HTTP 下载失败（%s），已降级本地 CSV"
                          % (info.get("http_error") or "原因未知"))
            elif self._get_bool("flags.prefer_local_csv", False):
                detail = "联网模式：配置了 flags.prefer_local_csv=1，直接读本地 CSV"
            else:
                detail = "联网模式：取数来源为本地 CSV"
            if stale is not None:
                try:
                    detail += "；该文件 %s" % _fmt_age(float(stale))
                except (TypeError, ValueError):
                    pass
        elif src == "cache":
            detail = ("联网模式：HTTP 与本地目录都没有可用数据，已回退到缓存文件 %s"
                      % (info.get("path") or self._get("path.csv_cache", "")))
            if stale is not None:
                try:
                    detail += "；该文件 %s" % _fmt_age(float(stale))
                except (TypeError, ValueError):
                    pass
        else:
            detail = "联网模式：取数来源 %r" % (src or "未知")

        if not r.ok:
            return self._fail(
                "online",
                "联网取数失败：%s（HTTP 下载与本地 CSV 兜底均不可用）"
                % (r.error or "原因未知"), info)

        res = {
            "ok": True,
            "mode": "online",
            "x": r.x,
            "y": r.y,
            "info": info,
            "error": None,
            "detail": detail,
        }
        self.last = res
        return res

    # ------------------------------------------------------------ 探活
    @staticmethod
    def _remaining(deadline):
        return max(0.0, float(deadline) - time.time())

    @staticmethod
    def _target(name, addr, ok, detail, t0):
        return {
            "name": name,
            "addr": addr,
            "ok": bool(ok),
            "detail": detail,
            "ms": round((time.time() - t0) * 1000.0, 1),
        }

    def _bind_error_text(self, ip, port, e):
        winerr = getattr(e, "winerror", None)
        code = getattr(e, "errno", None)
        in_use = (code in (getattr(errno, "EADDRINUSE", -1), 98, 10048)
                  or winerr == 10048)
        no_addr = (code in (getattr(errno, "EADDRNOTAVAIL", -1), 99, 10049)
                   or winerr == 10049)
        if in_use:
            return "端口 %s 已被占用（EADDRINUSE），本机无法监听或已有实例在跑" % (port,)
        if no_addr:
            return "本机没有 IP %s（EADDRNOTAVAIL），请检查网卡/网段配置" % (ip,)
        return "绑定 %s:%s 失败：%s" % (ip, port, e)

    def _probe_udp_bind(self, deadline):
        """本进程的 UDP 监听是否真的绑上了（**不再自己 bind 判活**）。

        原实现自己临时 bind 一次端口来定成败，语义是反的：页面进程里
        ParamListener 正常占着这个端口时，这里的 bind 必然失败 → 界面把
        「监听工作正常」报成「端口已被占用」报红；而监听线程真的挂了、
        端口空出来了，这里反而能绑上 → 报绿。两端都反。

        现在只读监听器的真实状态（``App`` 通过 ``set_bind_check`` 注入，
        底层就是 ``ParamListener.status()`` 的 ``bound``/``bind``/``last_error``）。
        没有注入回调时（例如独立跑 ``luowen_inputs`` 自检），结论退化为
        「未绑定（未知）」而不是「端口被占用」——不知道就说不知道。
        """
        ip = str(self._get("udp.bind_ip", "0.0.0.0"))
        port = self._get_int("udp.bind_port", 19967)
        addr = "%s:%d" % (ip, port)
        t0 = time.time()
        fn = getattr(self, "_bind_check", None)
        if fn is None:
            return self._target(
                "udp_bind", addr, False,
                "未绑定（未知）：没有拿到本进程监听状态，无法判断 %s 是否在监听"
                "（不是端口被占用）" % (addr,), t0)
        try:
            res = fn()
        except Exception as e:
            return self._target("udp_bind", addr, False,
                                "读取监听状态失败：%s: %s"
                                % (e.__class__.__name__, e), t0)
        if isinstance(res, dict):
            ok = bool(res.get("ok"))
            detail = str(res.get("detail") or "")
            addr = str(res.get("addr") or addr)
        else:
            ok = bool(res[0])
            detail = str(res[1] if len(res) > 1 else "")
            if len(res) > 2 and res[2]:
                addr = str(res[2])
        return self._target("udp_bind", addr, ok, detail, t0)

    def set_bind_check(self, fn):
        """注入「本进程监听状态」查询函数（由页面在启动/刷新监听后调用）。

        ``fn()`` 返回 ``(ok, detail, addr)`` 或同名字段的 dict；返回 None 或
        异常都按「未绑定（未知）」处理，不会把界面带偏成「端口被占用」。
        """
        self._bind_check = fn

    def _probe_udp(self, name, ip, port, deadline, label="对端"):
        """UDP 对端可达性（近似判断，不阻塞界面）。

        谁走 UDP：PLC —— 19966 收 E 结果报文，20067/19967 收 F 触发与参数帧，
        全仓库的 PLC 链路都是 UDP（``main.py`` 亦然）。上位机不走 UDP 了，
        它改走 DZDC 的 C10/C11 TCP，见 ``_probe_tcp``。

        用 TCP connect 去敲 UDP 端口必然得到「连接被拒绝/超时」，界面就把配置
        正确的 PLC 报成不可达 —— 这是原先的误报，已改掉。

        UDP 没有握手，探活只能给**近似结论**，这里刻意只做两件事：
          1. 解析本机到该地址的出口（UDP connect 只查路由，不发包）；没有出口
             就是确定的「不可达」（网线/网段/对端 IP 配错）；
          2. 有出口只说明本机网络侧没问题，**不证明对端进程在监听** —— 这条
             局限必须写进 detail，不能伪装成确定结论。
        特意**不发**任何数据报（连 0 字节也不发）：空包照样会进 PLC 的收包循环，
        工业 PLC 收到解析不了的帧可能报协议错、甚至把接收线程停掉，
        探活不该带这种副作用。对端到底在不在收，交给「通讯调试」发真实帧看回显。
        """
        addr = "%s:%s" % (ip, port)
        t0 = time.time()
        budget = self._remaining(deadline)
        if budget <= 0:
            return self._target(name, addr, False, "未探测：本目标的时间预算已用尽（前序目标占用），可加大 timeout 后重试", t0)
        if not str(ip or "").strip():
            return self._target(name, addr, False,
                                "未配置 %s 地址（peer.plc_ip 为空），UDP 无从探测"
                                % label, t0)
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            # 不设超时：下面一次包都不发，connect 只查路由不阻塞
            # UDP 的 connect 只做本机路由解析，不发包、不阻塞；失败即无路由
            s.connect((str(ip), int(port)))
        except Exception as e:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
            return self._target(name, addr, False,
                                "UDP 不可达：本机没有到 %s 的路由（%s: %s），"
                                "检查网线/网段/对端 IP"
                                % (addr, e.__class__.__name__, e), t0)
        src = ""
        try:
            pair = s.getsockname()
            src = "%s:%s" % (pair[0], pair[1])
        except Exception:
            src = ""
        try:
            s.close()
        except Exception:
            pass
        return self._target(
            name, addr, True,
            "%s（UDP，无连接，近似判断）：本机出口 %s 可达 %s，说明本机网络侧没问题；"
            "UDP 无法确认对端是否在监听，要看对端是否真在收，请到「通讯调试」"
            "发一帧看有没有回显" % (label, src or "?", addr), t0)

    def _probe_tcp(self, name, ip, port, deadline, label="对端"):
        """TCP 对端可达性（上位机 DZDC 的 C10/C11 走 TCP，TCP 连接成功即真结论）。

        与 UDP 不同，TCP 有握手，connect 成功就说明**对端进程在监听**，
        所以这里给的是确定结论，不需要加「近似判断」的免责说明。
        只连不发：不发 C10 请求，避免探活动作干扰上位机的业务节拍。
        """
        addr = "%s:%s" % (ip, port)
        t0 = time.time()
        budget = self._remaining(deadline)
        if budget <= 0:
            return self._target(name, addr, False,
                                "未探测：本目标的时间预算已用尽（前序目标占用），可加大 timeout 后重试", t0)
        if not str(ip or "").strip():
            return self._target(name, addr, False,
                                "未配置 %s 地址（dzdc.host 为空），TCP 无从探测" % label, t0)
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(max(0.05, budget))
            s.connect((str(ip), int(port)))
            return self._target(name, addr, True,
                                "%s（TCP）：%s 已接受连接（C10/C11 就走这条 TCP 链路）"
                                % (label, addr), t0)
        except Exception as e:
            return self._target(name, addr, False,
                                "%s（TCP）不可达：连接 %s 失败（%s: %s），"
                                "检查 DZDC 服务是否已启动、地址/端口是否配对"
                                % (label, addr, e.__class__.__name__, e), t0)
        finally:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass

    def _probe_http(self, deadline):
        url = str(self._get("http.url", "") or "")
        t0 = time.time()
        if not url:
            return self._target("http", "(未配置)", False,
                                "未配置 http.url", t0)
        budget = self._remaining(deadline)
        if budget <= 0:
            return self._target("http", url, False, "未探测：本目标的时间预算已用尽（前序目标占用），可加大 timeout 后重试", t0)
        try:
            import requests
        except ImportError as e:
            return self._target("http", url, False, "requests 未安装：%s" % e, t0)

        connect_to = min(budget, 1.0)
        try:
            resp = requests.get(url, timeout=(connect_to, max(budget, 0.05)),
                                allow_redirects=True)
            code = resp.status_code
            try:
                resp.close()
            except Exception:
                pass
            if code < 400:
                return self._target("http", url, True, "HTTP %d" % code, t0)
            if code in (401, 403):
                # 能拿到 401/403 说明目标可达，只是凭据/权限问题
                return self._target("http", url, True,
                                    "HTTP %d（目标可达，凭据/权限不足）" % code, t0)
            return self._target("http", url, False, "HTTP %d" % code, t0)
        except Exception as e:
            return self._target("http", url, False,
                                "HTTP 请求失败：%s" % (e,), t0)

    def probe(self, timeout=3.0):
        """探活。**总耗时受 timeout 约束**（含 HTTP），不阻塞界面。

        -> {'ok', 'targets':[{name,addr,ok,detail,ms}], 'detail'}
        `ok` 表示**全部**目标可达；只有部分可达时请以每个 target 的 ok 为准。
        """
        try:
            total = float(timeout)
        except (TypeError, ValueError):
            total = 3.0
        if total <= 0:
            total = 3.0
        if total > PROBE_MAX_TIMEOUT_S:
            total = PROBE_MAX_TIMEOUT_S
        deadline = time.time() + total
        t_start = time.time()

        # 上位机已改走 DZDC 的 C10/C11（TCP）；PLC 仍是 UDP（19966 收 E 报文，
        # 20067/19967 只负责收 F 触发与参数帧）。用错传输方式必然误判"不可达"，
        # 所以这两项各用各的协议探活：TCP 有握手→确定结论，UDP 无握手→近似结论。
        dzdc_ip = str(self._get("dzdc.host", "127.0.0.1"))
        dzdc_port = self._get_int("dzdc.port", 7122)
        plc_ip = str(self._get("peer.plc_ip", ""))
        plc_port = self._get_int("peer.plc_port", 19966)

        # 把总预算平均分给每个目标，而不是"先到先得"：否则第一个连不上的
        # 目标会把整个预算吃光，后面三项永远显示"未探测"，界面看起来像坏了。
        slice_s = max(0.05, total / 4.0)

        jobs = [
            ("udp_bind", lambda d: self._probe_udp_bind(d)),
            ("sensor", lambda d: self._probe_tcp("sensor", dzdc_ip, dzdc_port, d,
                                                 label="上位机 DZDC")),
            ("plc", lambda d: self._probe_udp("plc", plc_ip, plc_port, d,
                                              label="PLC")),
            ("http", lambda d: self._probe_http(d)),
        ]

        targets = []
        for name, fn in jobs:
            # 每个目标只拿到自己的那一份预算，且不超过全局 deadline
            sub_deadline = min(deadline, time.time() + slice_s)
            try:
                targets.append(fn(sub_deadline))
            except Exception as e:          # 一个目标失败不影响其它
                targets.append({
                    "name": name, "addr": "", "ok": False,
                    "detail": "探活异常：%s: %s" % (e.__class__.__name__, e),
                    "ms": 0.0,
                })

        reached = [t["name"] for t in targets if t["ok"]]
        missed = [t["name"] for t in targets if not t["ok"]]
        if not missed:
            detail = "全部 %d 项可达（%.1f 秒）" % (len(targets), time.time() - t_start)
        else:
            detail = "可达 %d/%d 项：%s；不可达：%s（%.1f 秒）" % (
                len(reached), len(targets), "、".join(reached) or "无",
                "、".join(missed), time.time() - t_start)

        return {
            "ok": not missed,
            "targets": targets,
            "detail": detail,
        }

    # ------------------------------------------------------------ 状态栏
    def describe(self):
        """一行中文摘要：模式 + 数据源。"""
        m = self._mode
        label = self.mode_label(m)
        rows = self._scan_csv()
        csv_dir = self._csv_dir()
        now = time.time()
        parts = ["模式：%s" % label]

        if m == "local":
            if not csv_dir:
                parts.append("CSV 目录未配置（path.csv_dir）")
            elif not rows:
                parts.append("CSV 目录不可用或为空：%s" % csv_dir)
            else:
                mtime, path, size = rows[0]
                parts.append("目录：%s" % csv_dir)
                parts.append("共 %d 个 CSV" % len(rows))
                parts.append("最新：%s（%s，%s）"
                             % (os.path.basename(path), _fmt_age(now - mtime),
                                _fmt_size(size)))
        else:
            url = str(self._get("http.url", "") or "(未配置 http.url)")
            parts.append("HTTP：%s" % url)
            user, pwd, placeholder = self._credentials()
            parts.append("凭据：%s / %s"
                         % (user, "未配置密码（将降级本地 CSV）"
                            if placeholder else "已配置密码"))
            # 标清各自的传输方式：上位机走 DZDC TCP(C10/C11)，PLC 走 UDP(19966)，
            # 写成裸地址会让人以为是同一种协议、配错端口也看不出来。
            parts.append("对端：上位机 DZDC（TCP C10/C11）%s:%d，PLC（UDP）%s:%d"
                         % (self._get("dzdc.host", "127.0.0.1"),
                            self._get_int("dzdc.port", 7122),
                            self._get("peer.plc_ip", "?"),
                            self._get_int("peer.plc_port", 19966)))
            if rows:
                parts.append("本地兜底：%d 个 CSV，最新 %s"
                             % (len(rows), _fmt_age(now - rows[0][0])))
            else:
                parts.append("本地兜底：无可用的 CSV（%s）"
                             % (csv_dir or "path.csv_dir 未配置"))
        return " | ".join(parts)


# ---------------------------------------------------------------- 自测
def _self_test():
    import sys

    cfg = luowen_config.Config(None) if luowen_config else None
    hub = InputHub(cfg, log=lambda s: None)
    ok_all = True

    print("== python %s ==" % sys.version.split()[0])
    print("== 0) 初始模式 == %r  (期望 'local')" % hub.get_mode())
    ok_all = ok_all and hub.get_mode() == "local"
    print("   set_mode('bogus') ->", hub.set_mode("bogus"))

    print("\n== 1) list_local_files() ==")
    files = hub.list_local_files()
    print("   数量: %d (期望 12)" % len(files))
    for f in files:
        print("   %-34s %8d B  points=%-6s %s  age=%.0fs %s"
              % (f["name"], f["size"], f["points"], f["mtime_str"],
                 f["age_s"], f.get("error", "")))
    ok_all = ok_all and len(files) == 12
    ok_all = ok_all and all(f["points"] is not None for f in files)
    mtimes = [f["mtime"] for f in files]
    print("   倒序检查:", mtimes == sorted(mtimes, reverse=True))
    ok_all = ok_all and mtimes == sorted(mtimes, reverse=True)

    print("\n== 2) resolve(mode='local', 最新文件) ==")
    newest = hub.newest_local()
    print("   newest_local():", newest)
    r = hub.resolve(mode="local", local_path=newest)
    n = len(r["x"]) if r["ok"] else -1
    print("   ok=%r n_points=%d source=%r" % (r["ok"], n, r["info"].get("source")))
    print("   detail:", r["detail"])
    print("   info:", r["info"])
    ok_all = ok_all and r["ok"] and n > 0
    print("   自动取最新（不传 local_path）:", hub.resolve(mode="local")["ok"])

    print("\n== 3) resolve(mode='local', 不存在.csv) ==")
    r2 = hub.resolve(mode="local", local_path="不存在.csv")
    is_cn = any(u"\u4e00" <= ch <= u"\u9fff" for ch in (r2["error"] or ""))
    print("   ok=%r error=%r  中文=%r" % (r2["ok"], r2["error"], is_cn))
    ok_all = ok_all and (r2["ok"] is False) and is_cn

    print("\n== 4) probe(timeout=3.0) ==")
    t0 = time.time()
    p = hub.probe(3.0)
    waste = time.time() - t0
    print("   总耗时 %.2fs (要求 <= 5s)  ok=%r" % (waste, p["ok"]))
    for t in p["targets"]:
        print("   %-9s %-24s ok=%-5r %7.1fms  %s"
              % (t["name"], t["addr"], t["ok"], t["ms"], t["detail"]))
    print("   detail:", p["detail"])
    ok_all = ok_all and waste <= 5.0

    print("\n== 5) describe() ==")
    print("  ", hub.describe())
    hub.set_mode("online")
    print("  ", hub.describe())

    print("\n== 6) 联网模式 resolve（未配密码 -> 必须显式说明降级） ==")
    r3 = hub.resolve(mode="online")
    print("   ok=%r source=%r n=%d" % (r3["ok"], r3["info"].get("source"),
                                       len(r3["x"])))
    print("   detail:", r3["detail"])
    if r3["info"].get("source") != "http":
        ok_all = ok_all and ("降级" in (r3["detail"] or "")
                             or "缓存" in (r3["detail"] or ""))

    print("\n== 7) 非法模式 / 无目录 ==")
    print("   resolve(mode='xx'):", hub.resolve(mode="xx")["error"])
    empty = InputHub(luowen_config.Config(None, defaults={"path.csv_dir": "Z:\\nope"}))
    print("   list_local_files(空目录):", empty.list_local_files())
    print("   newest_local(空目录):", empty.newest_local())
    print("   resolve(local, 无文件):", empty.resolve(mode="local")["error"])
    ok_all = ok_all and empty.list_local_files() == []

    print("\n== 8) 联网模式：配了密码但相机不可达 -> 降级必须带 fallback_from ==")
    cfg2 = luowen_config.Config(None)
    cfg2._values["http.password"] = "dummy-pwd"
    cfg2._values["http.url"] = "http://10.255.255.1/Example.csv"
    cfg2._values["http.timeout_s"] = "1.0"
    hub2 = InputHub(cfg2, log=lambda s: None)
    r4 = hub2.resolve(mode="online")
    print("   ok=%r source=%r fallback_from=%r" % (
        r4["ok"], r4["info"].get("source"), r4["info"].get("fallback_from")))
    print("   detail:", r4["detail"])
    ok_all = ok_all and r4["info"].get("source") == "local_csv"
    ok_all = ok_all and r4["info"].get("fallback_from") == "http"
    ok_all = ok_all and ("降级" in (r4["detail"] or ""))

    print("\n== 9) probe 预算分配（4 项都应有结论，不能有'未探测'） ==")
    names = [t["name"] for t in p["targets"]]
    covered = all("未探测" not in t["detail"] for t in p["targets"])
    print("   targets=%r  全部有结论=%r" % (names, covered))
    ok_all = ok_all and covered
    print("   set_mode('online') ->", hub.set_mode("online"), "get_mode=", hub.get_mode())
    print("   set_mode('local')  ->", hub.set_mode("local"), "get_mode=", hub.get_mode())
    print("   set_mode('local'), 再 resolve() 应走本地:", hub.resolve()["mode"])

    print("\n== 10) refresh(cfg)：界面改 IP 后换配置能生效 ==")
    hub.set_mode("online")
    cfg3 = luowen_config.Config(None)
    # 上位机端点已由 peer.sensor_* 改成 dzdc.host/dzdc.port（C10/C11 走 TCP），
    # describe() 现在展示的是 dzdc，所以这里改 dzdc 才有意义。
    cfg3._values["dzdc.host"] = "127.0.0.1"
    cfg3._values["dzdc.port"] = "1234"
    hub.refresh(cfg3)
    print("   refresh 后 get_mode 保持:", hub.get_mode())
    print("   新端点出现在 describe:", "127.0.0.1:1234" in hub.describe())
    ok_all = ok_all and hub.get_mode() == "online"
    ok_all = ok_all and ("127.0.0.1:1234" in hub.describe())
    hub.refresh(None)
    print("   refresh(None) 不动 cfg:", hub.cfg is cfg3)

    print("\n== 11) 任意目录浏览（list_local_files_in / list_subdirs / list_roots） ==")
    root = hub.data_root() or os.path.dirname(hub._csv_dir() or ".")
    print("   data_root():", root)
    print("   check_dir(合法):", hub.check_dir(root))
    ok_all = ok_all and hub.check_dir(root)[0] is not None
    print("   check_dir(不存在):", hub.check_dir("Z:\\不存在目录"))
    ok_all = ok_all and hub.check_dir("Z:\\不存在目录")[0] is None
    has_dotdot = hub.check_dir(os.path.join(root, "..", ".."))
    print("   check_dir(含 ..):", has_dotdot)
    ok_all = ok_all and has_dotdot[0] is None
    sub = hub.list_subdirs(root, 20)
    print("   list_subdirs(%s) 前 5 个: %r" % (root, [d["name"] for d in sub[:5]]))
    any_file = [f for f in files if f["name"] and not os.path.isdir(f["path"])]
    if any_file:
        one = any_file[0]["path"]
        print("   check_dir(指向文件):", hub.check_dir(one))
        ok_all = ok_all and hub.check_dir(one)[0] is None
    in_files = hub.list_local_files_in(hub._csv_dir(), 5)
    print("   任意目录枚举 csv（csv_dir 前 3 条）: %r"
          % ([f["name"] for f in in_files[:3]],))
    print("   必须与 list_local_files 同构:",
          all(set(["path", "name", "size", "mtime", "mtime_str", "age_s",
                   "points"]).issubset(set(f)) for f in in_files))
    ok_all = ok_all and all("points" in f for f in in_files)
    ok_all = ok_all and [f["path"] for f in in_files] == \
        [f["path"] for f in hub.list_local_files(5)]
    print("   不存在的目录枚举:", hub.list_local_files_in("Z:\\不存在目录"))
    ok_all = ok_all and hub.list_local_files_in("Z:\\不存在目录") == []
    roots = hub.list_roots()
    print("   list_roots():", [r["path"] for r in roots][:8])
    ok_all = ok_all and len(roots) > 0
    ok_all = ok_all and all("path" in r and "name" in r for r in roots)

    print("\n== 结果: %s ==" % ("全部通过" if ok_all else "有失败项"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(_self_test())
