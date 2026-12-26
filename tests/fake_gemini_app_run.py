#!/usr/bin/env python3
"""Stands in for gemini-app-run in the tests: no Gemini app, no quota. Words in the brief pick the behaviour."""
import json
import os
import signal
import sys
import time
from pathlib import Path

args = sys.argv[1:]
state = Path(os.environ["GEMINI_APP_RUN_STATE_DIR"])


def option(name):
    return args[args.index(name) + 1] if name in args else ""


def fail(code, message=""):
    print(message, file=sys.stderr)
    sys.exit(code)


if args[0] == "read-model":
    print(json.dumps({"model_readable": True, "model_tier": os.environ.get("FAKE_MODEL", "Helium High, Choose model")}))
    sys.exit(0)
if args[0] == "resolve-mount":  # the real command says "ok" for folders that are not linked as well
    linked = not (state / "unlinked").exists()
    print(json.dumps({"ok": True, "code": 0, "folder_mode": "parent" if linked else "unconnected"}))
    sys.exit(0)
if args[0] == "check":
    sys.exit(int(os.environ.get("FAKE_CHECK", "0")))

brief = Path(option("--brief")).read_text(encoding="utf-8")
conv = option("--conv-id")
with open(state / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({"brief": brief, "conv": conv, "model": option("--model"), "dir": option("--dir"),
                          "patience": os.environ.get("GEMINI_APP_RUN_NEEDS_ATTENTION_SEC"),
                          "new": "--allow-folder-menu" in args and os.environ.get("GEMINI_APP_RUN_NEW_CONVERSATION") == "1"}) + "\n")


def first_time(name):
    flag = state / name
    seen = flag.exists()
    flag.touch()
    return not seen


if "NOFOLDER" in brief:
    (state / "unlinked").touch()
    fail(13, "no slot")
if "MISMATCH" in brief or ("ONCE" in brief and first_time("once")):
    fail(13, "no slot")
if "ASKED" in brief and conv:
    fail(17, f"原会话 {conv} 处于「需要注意」(等人确认)，无法追问，请改用新派")
if "FOREVER" in brief and conv or "BUSY" in brief and conv and first_time("busy"):
    fail(18, f"原会话 {conv} 仍在运行中，无法追问，请改用新派")
if "NOMODEL" in brief:
    fail(14, "当前模式/账号无法切换到模型「X」，当前可切换模型：Helium, Argon，请改用新派 [screen_locked=false]")
if "NOPERMISSION" in brief:
    fail(10, "no permission")
if "PASSWORD" in brief:
    fail(11, "派发失败（退出码 11）：Gemini.app 已运行但未能获取主窗口（macOS 当前处于真密码锁屏状态，请解锁屏幕后重试）"
             " [screen_locked=True, display_asleep=False, password_required=True]")
if "UNSURE" in brief:
    fail(14, "MAYBE_SENT not confirmed")
if "LOST" in brief:
    fail(124, "timed out")
if "GONE" in brief and conv:
    fail(18, f"原会话 {conv} 未找到或不可用，无法追问，请改用新派")
if "HELPER" in brief:
    fail(13, "gemini-ax-helper dispatch 超时（超过 150.0s）")

result = state / str(os.getpid()) / "result.md"
result.parent.mkdir(exist_ok=True)
tasks = state / "tasks"
tasks.mkdir(exist_ok=True)
if "STALE" in brief:  # an old task that happened to have the same process ID
    old = state / "old.md"
    old.write_text("secret answer from another task\nDONE\n", encoding="utf-8")
    (tasks / "0-old.json").write_text(json.dumps({"pid": os.getpid(), "result_path": str(old), "conv_id": "old", "started_ts": 100.0}))
    time.sleep(0.3)
(tasks / f"t-{os.getpid()}.json").write_text(json.dumps(
    {"pid": os.getpid(), "result_path": str(result), "conv_id": conv or f"c{os.getpid()}", "started_ts": time.time(),
     "dispatched_at": time.time(), "app_state": "working", "model_tier": os.environ.get("FAKE_USED_MODEL", "")}))


def stopped(*_):
    (state / "stopped").touch()
    sys.exit(130)


signal.signal(signal.SIGTERM, stopped)
if "CONFIRM" in brief:
    fail(17, "waiting for someone to confirm")
if "VANISH" in brief:  # the answer file is empty when the task ends
    result.write_text("first\n", encoding="utf-8")
    time.sleep(0.4)
    result.write_text("", encoding="utf-8")
    sys.exit(0)
if "STEPS" in brief:  # Gemini adds a line to its notes, and later writes the file again
    for content in ("read the code\n", "read the code\nchange the button\n", "", "\n", "run the tests"):
        result.with_name("progress.txt").write_text(content, encoding="utf-8")
        time.sleep(0.3)
if "QUIET" in brief:  # works for a while without any news
    time.sleep(1)
if "HALFWAY" in brief:  # started, then failed before it wrote an answer
    fail(13, "改开新对话重派仍失败")
result.write_text("first\n", encoding="utf-8")
time.sleep(0.3)
if "STEPS" in brief:  # too late: the user is already reading the answer
    result.with_name("progress.txt").write_text("late\n", encoding="utf-8")
    time.sleep(0.3)
if "MARKER" in brief:  # the end marker arrives later than the last line, in Markdown
    time.sleep(0.3)
    with open(result, "a", encoding="utf-8") as file:
        file.write("**DONE**\n")
    time.sleep(0.3)
    sys.exit(0)
if "SLOW" in brief:
    time.sleep(20)
if "LINES" in brief:
    for number in range(100):
        with open(result, "a", encoding="utf-8") as file:
            file.write(f"line {number}\n")
        time.sleep(0.2)
if "PARTIAL" in brief:
    sys.exit(16)
if "BLOCKED" in brief:
    fail(17, "waiting for someone to confirm")
if "REWRITE" in brief:
    result.write_text("all new\nDONE\n", encoding="utf-8")
    sys.exit(0)
with open(result, "a", encoding="utf-8") as file:
    file.write("second DONE is not the end\nDONE\n")
