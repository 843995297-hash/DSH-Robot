#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pythonProjectLluoWen_SEM 工作区自动提交脚本。

用法::

    python auto_commit.py             # 有改动就 add/commit/pull --rebase/push
    python auto_commit.py --dry-run   # 只显示将要提交什么，不做任何写操作
    python auto_commit.py --no-push   # 只提交，不推送

设计约束：
- 只在本仓库工作区内操作。
- git add -A 本身受 .gitignore 约束；另外硬性拦截 venv/build/dist 等目录，防止误提交。
- 没有改动时不产生空提交；但若存在未推送的历史提交，仍会补推。
- 用锁文件避免定时任务重入。
- 日志写入 交付/工具/auto_commit.log（已被 .gitignore 的 *.log 忽略）。
"""
from __future__ import annotations

import argparse
import datetime
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir))
LOG_PATH = os.path.join(HERE, "auto_commit.log")
LOCK_PATH = os.path.join(tempfile.gettempdir(), "luowen_auto_commit.lock")
LOCK_STALE_SEC = 600
MAX_LISTED = 20

FORBIDDEN = (
    "venv/", ".venv/", "env/", "build/", "dist/", "_build/",
    "__pycache__/", ".git/", "node_modules/",
)


def log(msg: str) -> None:
    line = "[%s] %s" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def git(args, check=False):
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if check and proc.returncode != 0:
        raise RuntimeError("git %s 失败(%d): %s" % (" ".join(args), proc.returncode,
                                                    (proc.stderr or proc.stdout).strip()))
    return proc


def out(proc) -> str:
    return (proc.stdout or "").strip()


def acquire_lock() -> bool:
    if os.path.exists(LOCK_PATH):
        age = time.time() - os.path.getmtime(LOCK_PATH)
        if age < LOCK_STALE_SEC:
            log("另一个实例正在运行（锁 %.0f 秒），本次跳过" % age)
            return False
        log("清理过期锁（%.0f 秒）" % age)
    with open(LOCK_PATH, "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))
    return True


def release_lock() -> None:
    try:
        os.remove(LOCK_PATH)
    except OSError:
        pass


def verify_repo() -> bool:
    top = git(["rev-parse", "--show-toplevel"], check=False)
    if top.returncode != 0:
        log("错误：%s 不是 git 仓库" % ROOT)
        return False
    real = os.path.normcase(os.path.realpath(out(top)))
    want = os.path.normcase(os.path.realpath(ROOT))
    if real != want:
        log("错误：脚本假设的仓库根 %s ≠ 实际 %s" % (want, real))
        return False
    if git(["rev-parse", "--verify", "--quiet", "HEAD"]).returncode != 0:
        log("错误：仓库还没有任何提交")
        return False
    return True


def rev_count(spec: str) -> int:
    proc = git(["rev-list", "--count", spec], check=False)
    if proc.returncode != 0:
        return 0
    try:
        return int(out(proc) or 0)
    except ValueError:
        return 0


def unpushed() -> int:
    return rev_count("origin/main..HEAD")


def behind() -> int:
    return rev_count("HEAD..origin/main")


def push() -> bool:
    if not git(["remote", "get-url", "origin"], check=False).returncode == 0:
        log("未配置 origin 远程，跳过推送")
        return False
    branch = out(git(["rev-parse", "--abbrev-ref", "HEAD"]))
    pull = git(["pull", "--rebase", "--autostash", "origin", branch], check=False)
    if pull.returncode != 0:
        git(["rebase", "--abort"], check=False)
        log("警告：拉取失败，先直接推送。git 输出：%s"
            % (out(pull) or out(git(["status", "-s"])))[:400])
    res = git(["push", "origin", branch], check=False)
    if res.returncode != 0:
        log("推送失败：%s" % ((res.stderr or res.stdout).strip())[:500])
        return False
    log("推送成功：origin/%s" % branch)
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="pythonProjectLluoWen_SEM 自动提交")
    parser.add_argument("--dry-run", action="store_true", help="只显示，不写入")
    parser.add_argument("--no-push", action="store_true", help="只提交不推送")
    parser.add_argument("--watch", type=int, default=0, metavar="SEC",
                        help="常驻模式：每隔 SEC 秒检查一次并提交（0=只运行一次）")
    parser.add_argument("--quiet", action="store_true", help="无改动时不写日志")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.watch > 0:
        log("常驻模式启动，间隔 %d 秒，仓库 %s" % (args.watch, ROOT))
        while True:
            try:
                run_once(args)
            except Exception as exc:  # 常驻模式不允许因单次异常退出
                log("异常：%r" % (exc,))
            time.sleep(args.watch)
    return run_once(args)


def run_once(args) -> int:
    if not acquire_lock():
        return 0
    try:
        if not verify_repo():
            return 2

        if not args.dry_run:
            add = git(["add", "-A"], check=False)
            if add.returncode != 0:
                log("git add 失败：%s" % (add.stderr or add.stdout).strip()[:400])
                return 3

        staged = [p for p in out(git(["diff", "--cached", "--name-only"])).splitlines() if p.strip()]
        if args.dry_run:
            unstaged = out(git(["status", "--porcelain"]))
            log("DRY-RUN 仓库=%s 改动条目=%d" % (ROOT, len(unstaged.splitlines())))
            for line in unstaged.splitlines()[:MAX_LISTED]:
                log("    %r" % line)
            return 0

        banned = [p for p in staged if any(p.replace("\\", "/").startswith(x) for x in FORBIDDEN)]
        if banned:
            git(["reset"], check=False)
            log("拦截：以下路径不允许提交，已取消本次提交：%s" % ", ".join(banned[:10]))
            return 4

        if staged:
            ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            subject = "自动提交 %s（%d 个文件）" % (ts, len(staged))
            body = "\n".join("- %s" % p for p in staged[:MAX_LISTED])
            if len(staged) > MAX_LISTED:
                body += "\n- ... 其余 %d 个文件" % (len(staged) - MAX_LISTED)
            commit = git(["commit", "-m", subject, "-m", body], check=False)
            if commit.returncode != 0:
                log("提交失败：%s" % (commit.stderr or commit.stdout).strip()[:400])
                return 5
            log("已提交 %s" % subject)
        else:
            if not args.quiet:
                log("工作区无改动")

        if args.no_push:
            log("--no-push：跳过推送")
            return 0

        if staged:
            if not push():
                return 6
        else:
            pending = unpushed()
            lag = behind()
            if pending or lag:
                if pending:
                    log("检测到 %d 个未推送提交，补推" % pending)
                if lag:
                    log("本地落后远端 %d 个提交，先同步" % lag)
                if not push():
                    return 6
        return 0
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
