# -*- coding: utf-8 -*-
"""把页面服务打包成单文件 EXE（内嵌 ui/ 静态资源）。

用法（在仓库根目录，用开发机 Python 执行）：

    python build_exe.py             # 清理旧缓存 → 打包 → 冒烟自检
    python build_exe.py --verify    # 打包后追加完整验收（真跑一次测量、验 4 张图、历史库）
    python build_exe.py --quick     # 不清构建缓存，第二次起快很多
    python build_exe.py --no-smoke  # 只打包，不启动 EXE

产物：``dist\\luowen_ui.exe``。dist 里已有的 ui_settings.json / ui_measurement.db
等现场数据不会被清掉——PyInstaller 只覆盖同名 exe，不碰其它文件。

打包配置在 ``luowen_ui.spec``（datas 必须带 ui/ 与 main.py，原因写在那份文件头）。
本脚本只负责：检查环境 → 调 PyInstaller → 自检产物真的能用。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
SPEC = os.path.join(ROOT, "luowen_ui.spec")
EXE = os.path.join(ROOT, "dist", "luowen_ui.exe")
ACCEPT = os.path.join(ROOT, "_execheck", "exe_accept.py")

# 冒烟自检用的参数帧：8 组窗口齐全，与页面「下发」按钮吃的是同一种格式。
SMOKE_FRAME = (
    "K,1;1.6,6,2,0.19,1;"
    "300.5,-300.5,0.25;288.5,-288.5,0.5;270.5,-270.5,0.75;"
    "9.5,-9.5,0.125;1.7,-1.7,0.05;30.5,-30.5,0.01;"
    "31.5,-31.5,0.02;29.5,-29.5,0.03"
)


def say(msg=""):
    print(msg)
    sys.stdout.flush()


def hr(title):
    say()
    say("=" * 62)
    say("  " + title)
    say("=" * 62)


def check_pyinstaller():
    """PyInstaller 不在当前解释器里时，直接给出可执行的解决办法。"""
    try:
        import PyInstaller
    except ImportError:
        say("[ERROR] 当前 Python 里没有 PyInstaller：%s" % sys.executable)
        say("        先装：%s -m pip install pyinstaller" % sys.executable)
        return None
    return getattr(PyInstaller, "__version__", "?")


def build(clean=True):
    cmd = [sys.executable, "-m", "PyInstaller", SPEC, "--noconfirm",
           "--distpath", os.path.join(ROOT, "dist"),
           "--workpath", os.path.join(ROOT, "build")]
    if clean:
        cmd.append("--clean")
    say("$ " + " ".join(cmd))
    say()
    rc = subprocess.call(cmd, cwd=ROOT)
    return rc == 0


def port_free(port):
    s = socket.socket()
    try:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) != 0
    finally:
        s.close()


def exe_locked_by():
    """返回还占着 dist\\luowen_ui.exe 的进程 PID 列表。

    单文件 EXE 是「引导进程 + 真正干活的孩子进程」两层，只 terminate 父进程
    时孩子还活着、exe 文件被它锁住，下一次构建写 exe 就会 WinError 5。
    """
    pids = []
    try:
        out = subprocess.check_output(
            ["tasklist", "-FI", "IMAGENAME eq luowen_ui.exe", "-FO", "CSV", "-NH"],
            stderr=subprocess.STDOUT)
    except Exception:
        return pids
    text = out.decode("mbcs", "replace")
    for line in text.splitlines():
        line = line.strip()
        if not line or "luowen_ui.exe" not in line.lower():
            continue
        parts = [p.strip('" ') for p in line.split('","')]
        for p in parts:
            if p.isdigit():
                pids.append(int(p))
                break
    return pids


def kill_stray_exe(wait_s=15.0):
    """结束残留的 luowen_ui.exe 进程树，并等到 exe 文件可写。"""
    pids = exe_locked_by()
    if not pids:
        return True
    say("发现残留进程占用 EXE：%s，正在结束（单文件 EXE 有两层进程，要连孩子一起）"
        % pids)
    for pid in pids:
        # /T 连子进程一起杀，/F 强制；只 terminate 父进程会留下锁文件的孩子
        subprocess.call(["taskkill", "/F", "/T", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if not exe_locked_by() and writable(EXE):
            say("  已清理，EXE 可写")
            return True
        time.sleep(0.3)
    say("[WARN] 仍有进程占用 EXE，构建可能失败")
    return False


def kill_tree(pid):
    """结束整个进程树（Windows 上 subprocess.terminate 只杀直接子进程）。"""
    if os.name == "nt":
        subprocess.call(["taskkill", "/F", "/T", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    try:
        os.kill(pid, 15)
    except Exception:
        pass


def writable(path):
    """EXE 能不能被覆盖：拿独占句柄试一下，失败即被占用。"""
    if not os.path.exists(path):
        return True
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return False
    else:
        os.close(fd)
        return True


def pick_port(start=8765):
    p = start
    while p < start + 200 and not port_free(p):
        p += 1
    return p


def smoke():
    """启动 EXE，验证「打包之后才可能坏」的那几条。

    源码模式跑通不代表 EXE 跑通：资源走 sys._MEIPASS，一旦 ui/ 或 main.py
    没进包，表现是「能打开页面但点测量报错」，只看构建成功是发现不了的。
    """
    hr("冒烟自检：启动 EXE")
    work = tempfile.mkdtemp(prefix="lwbuild_")
    settings = os.path.join(work, "ui_settings.json")
    hist_db = os.path.join(work, "smoke_history.db")
    port = pick_port()
    base = "http://127.0.0.1:%d" % port
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    logf = open(os.path.join(work, "exe.log"), "wb")
    say("启动 %s --port %d（单文件 EXE 首次解包较慢，最多等 60s）" % (EXE, port))
    t0 = time.time()
    pr = subprocess.Popen(
        [EXE, "--host", "127.0.0.1", "--port", str(port), "--no-browser",
         "--settings", settings, "--history-db", hist_db],
        cwd=work, stdout=logf, stderr=subprocess.STDOUT, env=env)
    fails = []

    def check(name, ok, extra=""):
        say("  [%s] %s%s" % ("OK" if ok else "FAIL", name,
                             ("  " + str(extra)) if extra else ""))
        if not ok:
            fails.append(name)

    def get(path, timeout=60):
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            return r.status, r.read()

    def post(path, obj, timeout=180):
        req = urllib.request.Request(
            base + path, data=json.dumps(obj).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        health = None
        for _ in range(400):
            if pr.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=2) as r:
                    health = json.loads(r.read().decode("utf-8"))
                break
            except Exception:
                time.sleep(0.15)
        check("EXE 未崩溃退出", pr.poll() is None)
        check("/api/health 有响应（冷启动 %.1fs）" % (time.time() - t0), bool(health))
        if not health:
            return fails

        # ① ui/ 三件套确实进了包
        st, body = get("/")
        check("GET / 200 且是 HTML", st == 200 and b"<" in body, len(body))
        check("首页带参数下发面板", b'id="param-entry"' in body)
        st, body = get("/static/app.js")
        check("GET /static/app.js 200", st == 200 and len(body) > 10000, len(body))
        check("app.js 带参数概览渲染", b"renderParamSummary" in body)
        st, body = get("/static/style.css")
        check("GET /static/style.css 200", st == 200, len(body))
        # 首页通讯卡与历史独立页都靠这两个文件，spec 漏打包时这里立刻拦住
        st, body = get("/static/comm-view.js")
        check("GET /static/comm-view.js 200", st == 200 and b"renderCommRows" in body, len(body))
        st, body = get("/runs")
        check("GET /runs 200 且是历史页", st == 200 and b"runs-table" in body, len(body))
        st, body = get("/config")
        check("GET /config 200", st == 200, len(body))

        # ② 新增的 luowen_param / luowen_param_udp 在包里
        st, body = get("/api/state")
        state = json.loads(body.decode("utf-8"))
        check("state 带 effective_params", "effective_params" in state)
        check("state 带 param_channel", "param_channel" in state)
        r = post("/api/param", {"payload": SMOKE_FRAME})
        check("POST /api/param 解析 8 组窗口",
              bool(r.get("ok")) and not (r.get("missing") or []),
              r.get("err") or ("missing=%s" % (r.get("missing"),)))
        ep = r.get("effective_params") or {}
        check("窗口已同步到生效参数",
              (ep.get("windows") or {}).get("win_luoDiGao_upper") == 300.5,
              (ep.get("windows") or {}).get("win_luoDiGao_upper"))

        # ③ 设置文件必须落在 exe 旁边（--settings 指定处），不能写进临时解包目录
        r = post("/api/settings", {"section": "algo",
                                   "values": {"tanZhen": 123.0},
                                   "reason": "打包冒烟"})
        check("保存参数成功", bool(r.get("ok")), r.get("err") or "")
        ok_land = False
        if os.path.isfile(settings):
            with open(settings, "r", encoding="utf-8") as f:
                ok_land = (json.load(f).get("algo") or {}).get("tanZhen") == 123.0
        check("ui_settings.json 落在指定目录且可回读", ok_land, settings)
    finally:
        # 单文件 EXE 的引导进程会再起一个孩子进程跑真正的服务，只 terminate
        # 父进程的话孩子继续持有 exe 文件，下次构建会 PermissionError。
        kill_tree(pr.pid)
        try:
            pr.wait(timeout=10)
        except Exception:
            pass
        logf.close()
        # 服务停了但进程还没退净时，exe 仍被锁；这里再兜一次底
        time.sleep(0.3)
        kill_stray_exe(wait_s=10.0)
    if fails:
        say()
        say("EXE 日志：%s" % os.path.join(work, "exe.log"))
    return fails


def main(argv):
    do_clean = "--quick" not in argv
    do_smoke = "--no-smoke" not in argv
    do_verify = "--verify" in argv

    hr("螺纹检测页面服务 → 单文件 EXE")
    ver = check_pyinstaller()
    if ver is None:
        return 2
    say("Python     : %s" % sys.version.split()[0])
    say("解释器     : %s" % sys.executable)
    say("PyInstaller: %s" % ver)
    say("打包配置   : %s" % SPEC)
    if not os.path.isfile(SPEC):
        say("[ERROR] 找不到 %s" % SPEC)
        return 2
    if not os.path.isdir(os.path.join(ROOT, "ui")):
        say("[ERROR] 找不到 ui/ 目录，前端资源没得打")
        return 2

    hr("开始打包" + ("" if do_clean else "（--quick：保留构建缓存）"))
    # PyInstaller 会先 os.remove 旧 exe；若还有 luowen_ui.exe 在跑，
    # 这里会直接 PermissionError: [WinError 5]，先清理掉再构建。
    kill_stray_exe()
    if not writable(EXE):
        say("[ERROR] %s 被占用且无法自动释放，手动结束 luowen_ui.exe 后重试。" % EXE)
        return 1
    if not build(clean=do_clean):
        say()
        say("[ERROR] PyInstaller 构建失败，看上面的报错。")
        return 1
    if not os.path.isfile(EXE):
        say("[ERROR] 构建返回成功但没找到 %s" % EXE)
        return 1

    hr("产物")
    size_mb = os.path.getsize(EXE) / (1024.0 * 1024.0)
    say("  %s" % EXE)
    say("  %.1f MB" % size_mb)
    say("  启动：双击 dist\\启动操作界面_EXE.bat，或 %s --port 8765" % EXE)

    fails = []
    if do_smoke:
        fails = smoke()

    if do_verify:
        hr("完整验收（_execheck/exe_accept.py）")
        if os.path.isfile(ACCEPT):
            rc = subprocess.call([sys.executable, ACCEPT], cwd=ROOT)
            if rc != 0:
                fails.append("完整验收")
        else:
            say("[WARN] 找不到 %s，跳过" % ACCEPT)

    hr("结论")
    if fails:
        say("失败 %d 项：" % len(fails))
        for f in fails:
            say("  - " + f)
        return 1
    say("打包完成，自检全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
