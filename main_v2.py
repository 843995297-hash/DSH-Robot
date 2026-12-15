# -*- coding: utf-8 -*-
"""main_v2.py —— 加固版启动入口（替代 main.py 末尾的裸 main()）。

## 为什么单独一个文件而不是改 main.py

`main.py` 里混着**算法类**（luowenClass / paraClass / 工具函数）和**服务入口**。
算法是被现场验证过的，不该为了改造入口而冒险改动。
所以本文件只做入口层：把 main.py 当库用（剥掉末尾裸 main()），
在其上叠运行所需的基础设施。

回退方式：删掉本文件、改回 `pyinstaller -F main.py` 即可，原有代码未被修改。

## 启动顺序（每一步失败都能给出可执行的诊断）

    1. 读配置（config.ini / 环境变量），日志落盘
    2. 建 SQLite（WAL）+ 恢复 seq
    3. 构造 MeasureEngine
    4. 构造 Runtime 并 bind
    5. 装信号处理（SIGINT / SIGBREAK）
    6. start() 并等主线程（信号或 STOP.flag 退出）

## 命令行

    python main_v2.py                 # 正常服务
    python main_v2.py --selftest      # 不 bind、用假测量跑一遍链路
    python main_v2.py --check         # 自检：配置/依赖/磁盘/DB，不启动服务
    python main_v2.py --once          # 跑一次真实测量后退出（现场调试用）
"""

from __future__ import division, print_function

import os
import sys
import time

import luowen_config
import luowen_log
import luowen_measure
import luowen_proto
import luowen_runtime
import luowen_store


APP_NAME = "luowen-detector"
VERSION = "2.0.0"


def _print_json(obj):
    import json
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


# ---------------------------------------------------------------- 自检
def run_check(cfg, log):
    """不启动服务，逐项检查运行条件。返回 (ok, report)。

    分三级：
      * ok=False        → 致命，服务跑不起来（依赖缺失、算法模块加载失败、DB 建不上）
      * warn（ok=True）  → 能跑但降级（HTTP 凭据缺失 → 只能用本地 CSV；目录不可写 → 画图/落库受限）
    """
    rep = {"version": VERSION, "checks": [], "warns": [], "ok": True}

    def add(name, ok, detail="", warn=False):
        level = "ok" if ok else ("warn" if warn else "fail")
        rep["checks"].append({"name": name, "ok": bool(ok), "detail": detail,
                              "level": level})
        if not ok:
            if warn:
                rep["warns"].append(name)
            else:
                rep["ok"] = False

    # ① 配置
    add("config", True, cfg.describe())
    ep = cfg.udp_endpoints()
    add("udp.endpoints", bool(ep["bind"][0]),
        "bind=%s:%s sensor=%s:%s plc=%s:%s" % (
            ep["bind"][0], ep["bind"][1], ep["sensor"][0], ep["sensor"][1],
            ep["plc"][0], ep["plc"][1]))

    # ② 依赖
    deps = {}
    missing = []
    for name in ("numpy", "scipy", "matplotlib", "openpyxl", "requests"):
        try:
            m = __import__(name)
            deps[name] = getattr(m, "__version__", "ok")
        except ImportError as e:
            deps[name] = "MISSING: %s" % e
            missing.append(name)
    add("deps", not missing, str(deps))

    # ③ 算法模块可加载（剥尾 main() 后）
    try:
        m = luowen_measure.load_main_module()
        add("algorithm.load", True,
            "luowenClass=%r paraClass=%r" % (m.luowenClass is not None,
                                             m.paraClass is not None))
    except Exception as e:
        add("algorithm.load", False, "%s: %s" % (e.__class__.__name__, e))

    # ④ 目录可写（数据/日志目录不可写=致命；画图目录不可写只影响出图=降级）
    for key in ("path.data_root", "path.csv_dir", "path.plot_dir", "path.pic_dir",
                "path.log_dir"):
        p = cfg.get(key)
        warn = key in ("path.plot_dir", "path.pic_dir")
        try:
            if not os.path.isdir(p):
                os.makedirs(p)
            probe = os.path.join(p, ".write_probe")
            with open(probe, "w") as f:
                f.write("x")
            os.remove(probe)
            add("dir:%s" % key, True, p)
        except Exception as e:
            add("dir:%s" % key, False, "%s -> %s: %s"
                % (p, e.__class__.__name__, e), warn=warn)

    # ⑤ DB
    try:
        st = luowen_store.MeasurementStore(cfg.get("path.db"))
        ok_init = st.init()
        add("db.init", ok_init, "%s count=%r err=%r"
            % (cfg.get("path.db"), st.count(), st.last_error))
    except Exception as e:
        add("db.init", False, "%s: %s" % (e.__class__.__name__, e))

    # ⑥ 凭据（缺失不致命：可从本地 CSV 取数，只是不能走 HTTP）
    u, p, placeholder = cfg.http_credentials()
    add("http.credentials", not placeholder,
        "user=%r password=%s" % (u, "MISSING(LW_HTTP_PASSWORD)" if placeholder else "set"),
        warn=True)

    # ⑦ 帧编解码往返
    try:
        raw = luowen_proto.build_v2(luowen_proto.MT_RESULT, "E,1;1,1", seq=5, ack_seq=4)
        f = luowen_proto.parse(raw)
        add("proto.roundtrip", f.ok and f.seq == 5 and f.ack_seq == 4, repr(f))
        v1 = luowen_proto.build_v1("F,+70434,1030,")
        f1 = luowen_proto.parse(v1)
        add("proto.v1_compat", f1.ok and f1.payload == "F,+70434,1030,", repr(f1))
    except Exception as e:
        add("proto.roundtrip", False, "%s: %s" % (e.__class__.__name__, e))

    return rep["ok"], rep


# ---------------------------------------------------------------- 服务
def run_service(cfg, log, once=False):
    store = luowen_store.MeasurementStore(cfg.get("path.db"))
    if not store.init():
        log.error("SQLite init failed: %s" % store.last_error)
        # DB 不可用不应阻止检测（宁可丢历史也不能停线），降级为无存储运行
        store = None
        log.warn("running WITHOUT persistence (results will not be archived)")
    else:
        log.info("SQLite ready at %s (rows=%r pending=%r)"
                 % (cfg.get("path.db"), store.count(), store.count(acked=0)))

    engine = luowen_measure.MeasureEngine(
        cfg, logger=log.info,
        plot_enabled=cfg.get_bool("flags.plot_enabled", True))

    if once:
        # 单次真实测量（需要现场数据源；离线时用 JSON payload 覆盖）
        payload = os.environ.get("LW_ONCE_PAYLOAD", "")
        t0 = time.time()
        res = engine(payload, {"seq": 1, "addr": None})
        log.info("once result: ok=%r payload=%r elapsed=%.1fms"
                 % (res.ok, res.payload, (time.time() - t0) * 1000.0))
        _print_json(res.values)
        return 0 if res.ok else 2

    rt = luowen_runtime.Runtime(cfg, engine, store=store, logger=log.info)
    if not rt.bind():
        log.error("cannot bind UDP %r - another instance running?"
                  % (rt.bind_addr,))
        return 3

    log.info("%s v%s started (v2=%r retry=%d ack=%dms)"
             % (APP_NAME, VERSION, rt.use_v2, rt.retry_attempts,
                int(rt.ack_timeout_s * 1000)))

    luowen_runtime.install_signal_handlers(rt, log.info)

    if not rt.start():
        log.error("runtime failed to start")
        return 4

    # 主线程只做守候：信号处理器会把 rt.stop() 调起来
    try:
        while not rt._stop.is_set():
            time.sleep(0.5)
            if rt.stop_flag_path and os.path.isfile(rt.stop_flag_path):
                log.info("STOP.flag detected, shutting down")
                break
    except KeyboardInterrupt:
        log.info("KeyboardInterrupt")
    finally:
        rt.stop(reason="main exit")

    # 退出前做一次 WAL 检查点并清掉 STOP.flag
    if store is not None:
        store.checkpoint()
    try:
        if rt.stop_flag_path and os.path.isfile(rt.stop_flag_path):
            os.remove(rt.stop_flag_path)
    except Exception:
        pass

    _print_json(rt.snapshot())
    return 0


# ---------------------------------------------------------------- 假测量自测
def run_selftest(cfg, log):
    """用假测量 + 本地回环跑通整条链路（不碰现场 IP、不需要相机）。

    验证：收帧 → 队列 → 测量 → 落库 → 发结果 → 等 ACK → 标记 acked。
    """
    import random
    import socket
    import tempfile
    import threading

    tmpdir = tempfile.mkdtemp(prefix="lw_selftest_")
    db = os.path.join(tmpdir, "selftest.db")
    store = luowen_store.MeasurementStore(db)
    assert store.init(), store.last_error

    port = random.randint(31000, 38000)
    port_peer = port + 1
    peer_addr = ("127.0.0.1", port_peer)

    calls = {"n": 0}

    def fake_measure(payload, meta):
        calls["n"] += 1
        return luowen_runtime.MeasureResult(
            True, "E,1;1,1,1,1,1,1,1,1;1000,2000,3000",
            {"n": calls["n"], "payload": payload})

    class _TestCfg(object):
        def udp_endpoints(self):
            return {"bind": ("127.0.0.1", port),
                    "sensor": peer_addr, "plc": peer_addr}

        def get_bool(self, k, d=False):
            return True if k == "flags.use_frame_v2" else d

        def get_float(self, k, d=0.0):
            return {"flags.ack_timeout_ms": 150.0,
                    "flags.heartbeat_s": 0.3,
                    "udp.timeout_s": 1.0}.get(k, d)

        def get_int(self, k, d=0):
            return {"flags.retry_attempts": 3}.get(k, d)

        def get(self, k, d=None):
            return tmpdir if k == "path.data_root" else d

    rt = luowen_runtime.Runtime(_TestCfg(), fake_measure, store=store,
                                logger=log.info,
                                bind_addr=("127.0.0.1", port),
                                sensor_addr=peer_addr, plc_addr=peer_addr)
    assert rt.bind(), "bind failed"
    assert rt.start(), "start failed"

    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    peer.bind(peer_addr)
    peer.settimeout(4.0)

    got = {"result": [], "hb": 0}

    def peer_loop():
        deadline = time.time() + 8.0
        while time.time() < deadline:
            try:
                data, addr = peer.recvfrom(4096)
            except socket.timeout:
                break
            f = luowen_proto.parse(data)
            if not f.ok:
                continue
            if f.msg_type == luowen_proto.MT_RESULT:
                got["result"].append(f.payload)
                peer.sendto(luowen_proto.build_v2(
                    luowen_proto.MT_RESULT_ACK, "", seq=1, ack_seq=f.seq), addr)
            elif f.msg_type == luowen_proto.MT_HEARTBEAT:
                got["hb"] += 1
                peer.sendto(luowen_proto.build_v2(
                    luowen_proto.MT_HEARTBEAT_ACK, "", seq=1, ack_seq=f.seq), addr)

    t = threading.Thread(target=peer_loop)
    t.start()

    cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for i in range(3):
        cli.sendto(luowen_proto.build_v2(
            luowen_proto.MT_TRIGGER_REQ, "F,+70434,1030,", seq=i + 1),
            ("127.0.0.1", port))
        time.sleep(0.2)

    # 幂等：重发 seq=1
    cli.sendto(luowen_proto.build_v2(
        luowen_proto.MT_TRIGGER_REQ, "F,+70434,1030,", seq=1), ("127.0.0.1", port))
    time.sleep(0.5)

    t.join(timeout=9.0)
    time.sleep(0.3)
    rt.stop(reason="selftest")
    peer.close()
    cli.close()

    snap = rt.snapshot()
    rows = store.count()
    acked = store.count(acked=1)

    checks = {
        "results_received": len(got["result"]) == 3,
        "measure_called_3": calls["n"] == 3,
        "dup_filtered": snap["stats"]["rx_dup"] >= 1,
        "rows_persisted_3": rows == 3,
        "all_acked": acked == 3,
        "heartbeat_ok": got["hb"] >= 1,
        "no_bad_frames": snap["stats"]["rx_bad"] == 0,
    }
    _print_json({"checks": checks, "stats": snap["stats"],
                 "rows": rows, "acked": acked,
                 "results": got["result"]})
    ok = all(checks.values())
    log.info("SELFTEST %s" % ("OK" if ok else "FAIL"))
    return 0 if ok else 5


# ---------------------------------------------------------------- main
def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])

    cfg = luowen_config.get_config()
    luowen_log.setup(log_dir=cfg.get("path.log_dir"), level="INFO")
    log = luowen_log.get_logger("main")

    log.info("%s v%s starting: %s" % (APP_NAME, VERSION, cfg.describe()))

    if "--check" in argv:
        ok, rep = run_check(cfg, log)
        _print_json(rep)
        return 0 if ok else 1
    if "--selftest" in argv:
        return run_selftest(cfg, log)
    if "--once" in argv:
        return run_service(cfg, log, once=True)
    return run_service(cfg, log, once=False)


if __name__ == "__main__":
    sys.exit(main())
