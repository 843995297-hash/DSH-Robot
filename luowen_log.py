# -*- coding: utf-8 -*-
"""luowen_log.py —— 日志层（仅用标准库 logging，零新增依赖）。

为什么不用 loguru：现场是打包好的 Python 3.6.5 exe，新增第三方依赖意味着
要重新验证 PyInstaller 打包、体积、和可能的 DLL 冲突。而本项目需要的
"按天轮转 + 保留 N 天 + 多线程安全" 标准库 `logging.handlers.TimedRotatingFileHandler`
已经完整提供，没有必要为此引入新依赖。

对外只暴露 `get_logger(name)` 与 `setup(...)`，签名模仿 loguru 的习惯以便日后替换：
    log = get_logger("main")
    log.info("...")
    log.warn("...")       # 同时兼容 warning()
    log.error("...")
    log.exception("...")  # 自动带 traceback
"""

from __future__ import division

import logging
import os
import sys

try:
    from logging.handlers import TimedRotatingFileHandler
except ImportError:                      # pragma: no cover
    TimedRotatingFileHandler = None

_CONSOLE_FMT = "%(asctime)s %(levelname)-5s [%(name)s] %(message)s"
_FILE_FMT = "%(asctime)s %(levelname)-5s [%(name)s] %(threadName)s] %(message)s"

_configured = False
_handlers = []


class _Logger(object):
    """薄包装，提供 loguru 风格的方法名，内部仍是标准 logging。"""

    __slots__ = ("_l",)

    def __init__(self, logger):
        self._l = logger

    def debug(self, msg, *a):
        self._l.debug(msg, *a)

    def info(self, msg, *a):
        self._l.info(msg, *a)

    def warning(self, msg, *a):
        self._l.warning(msg, *a)

    def warn(self, msg, *a):
        self._l.warning(msg, *a)

    def error(self, msg, *a):
        self._l.error(msg, *a)

    def exception(self, msg, *a):
        self._l.exception(msg, *a)

    def critical(self, msg, *a):
        self._l.critical(msg, *a)

    def bind(self, name):
        """loguru 的 bind() 在此实现为取同前缀的子 logger。"""
        return _Logger(self._l.getChild(name))


def setup(log_dir=None, level="INFO", console=True, retention_days=30,
          also_stderr=True):
    """初始化根 logger。重复调用是幂等的（不会重复加 handler）。"""
    global _configured
    if _configured:
        return True

    root = logging.getLogger("luowen")
    lvl = getattr(logging, str(level).upper(), logging.INFO)
    root.setLevel(lvl)
    root.propagate = False

    fmt = logging.Formatter(_FILE_FMT, datefmt="%Y-%m-%d %H:%M:%S")

    if console:
        ch = logging.StreamHandler(sys.stdout)
        ch.setLevel(lvl)
        ch.setFormatter(logging.Formatter(_CONSOLE_FMT, datefmt="%H:%M:%S"))
        root.addHandler(ch)
        _handlers.append(ch)

    if log_dir:
        try:
            if not os.path.isdir(log_dir):
                os.makedirs(log_dir)
            path = os.path.join(log_dir, "app.log")
            fh = TimedRotatingFileHandler(
                path, when="midnight", interval=1,
                backupCount=max(1, int(retention_days)), encoding="utf-8")
            fh.setLevel(lvl)
            fh.setFormatter(fmt)
            root.addHandler(fh)
            _handlers.append(fh)
        except Exception as e:
            # 日志目录不可写绝不能带崩程序
            root.warning("file logging disabled: %s: %s" % (e.__class__.__name__, e))

    if also_stderr:
        # PyInstaller 无控制台打包时 sys.stdout 可能为 None，需容错
        pass

    _configured = True
    return True


def get_logger(name="main"):
    if not _configured:
        setup(console=True)
    return _Logger(logging.getLogger("luowen").getChild(name))


def reset():
    """测试用：摘掉所有 handler。"""
    global _configured
    root = logging.getLogger("luowen")
    for h in list(root.handlers):
        try:
            h.close()
        except Exception:
            pass
        root.removeHandler(h)
    _handlers[:] = []
    _configured = False


if __name__ == "__main__":
    import tempfile
    d = tempfile.mkdtemp(prefix="lwlog_")
    setup(log_dir=d, level="DEBUG")
    log = get_logger("selftest")
    log.debug("debug line")
    log.info("info line")
    log.warn("warn line")
    log.error("error line")
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("exception line")
    sub = log.bind("sub")
    sub.info("from child logger")
    for h in logging.getLogger("luowen").handlers:
        h.flush()
    p = os.path.join(d, "app.log")
    print("log file exists:", os.path.isfile(p), "size:", os.path.getsize(p))
    with open(p, "r", encoding="utf-8") as f:
        txt = f.read()
    for needle in ("info line", "warn line", "error line", "ValueError: boom",
                   "from child logger"):
        print("  contains %-24r: %r" % (needle, needle in txt))
