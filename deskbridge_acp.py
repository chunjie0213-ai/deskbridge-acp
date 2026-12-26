#!/usr/bin/env python3
"""ACP agent that runs your tasks in the Gemini desktop app on macOS.

The editor speaks the Agent Client Protocol (JSON-RPC over stdio) to this file, and this file hands each
message to the Gemini app through GeminiDock. Standard library only.
"""
import argparse
import base64
import contextlib
import json
import os
import platform
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse

__version__ = "0.3.0"
# Orca only starts a command called "gemini" when it reports a recent enough Gemini CLI version.
# This value is reported only when the bridge is started through a link with that name.
ORCA_COMPAT_VERSION = "0.68.0"

def setting(name, default):
    return os.environ.get(name) or default  # an empty value counts as not set


GEMINI_APP = Path("/Applications/Gemini.app")
RUNNER = setting("GEMINI_APP_RUN_BIN", shutil.which("gemini-app-run") or str(Path.home() / ".local/bin/gemini-app-run"))
TASKS = Path(setting("GEMINI_APP_RUN_STATE_DIR", "/tmp/gemini-app-run-state")) / "tasks"
SESSIONS = Path(setting("DESKBRIDGE_ACP_STATE_DIR", Path.home() / ".local/state/deskbridge-acp"))
TIMEOUT_MIN = setting("DESKBRIDGE_ACP_TIMEOUT_MIN", "60")
POLL = float(setting("DESKBRIDGE_ACP_POLL", "1"))
BUSY_WAIT = float(setting("DESKBRIDGE_ACP_BUSY_WAIT", "5"))
NOTE_EVERY = float(setting("DESKBRIDGE_ACP_NOTE_EVERY", "120"))

# Exit codes of gemini-app-run.
NO_PERMISSION, NO_SLOT, NEEDS_USER, CONVERSATION_UNAVAILABLE, STOPPED = 10, 13, 17, 18, 130
# With these codes the message usually never reached Gemini. With any other code a second send could leave two
# tasks editing the same files. A timeout proves nothing: Gemini may have the message all the same.
NOT_SENT = (12, NO_SLOT, 14, NEEDS_USER, CONVERSATION_UNAVAILABLE)
MAYBE_SENT = re.compile(r"MAYBE_SENT|未拿到 conv_id|超时|timed out")
STILL_WORKING = "仍在运行中"
# GeminiDock keeps a conversation for its owner this long before other tasks may use it.
KEPT_SECONDS = 2 * 3600
# The last line of a finished result.md. GeminiDock accepts it with Markdown around it too.
DONE = re.compile(r"\n?^[`*_ \t]*DONE[`*_ \t]*\s*\Z", re.M)
# How Orca names a file in the text: @/folder/b.png, or @"/a folder/b.png" if there is a space in it. It is not a file
# in me@/x, "@/components/x" or curl -F f=@/x, where another character comes right before it.
MENTION = re.compile(r"""(?<![!-~])@(?:"(/[^"\n]+)"|'(/[^'\n]+)'|(/[^\s@，。；：！？、（）【】《》「」]+))""")

# Task mode in Gemini 1.159 offers these two. Others are learned from GeminiDock's replies.
MODELS = ["Neon", "Helium"]
MODELS_FILE = SESSIONS / ".models.json"

RULES = """## Rules
- result.md is shown to the user as it is. Write the answer itself, not a log of what you did.
- Answer in the language the user writes in.
- Read AGENTS.md or GEMINI.md in the project first, if there is one. Only change files inside the working
  folder, and keep the user's uncommitted changes.
- Unless the user asks for it below, do not commit, push, deploy, delete the user's files, change a database,
  or read secret files such as .env.
- If you changed code, say which files changed, which tests you really ran, their result, and what is unverified.
- The user is in another app, so nobody here can answer a question or give a permission. Never ask for access to
  files outside the working folder. Write your question, or which file you need, into result.md and finish.
- Files in .gemini-task/attachments are copies of what the user attached.
- When the work takes longer than a minute, add one short line about each step to progress.txt, next to result.md,
  before you start that step. The user sees these lines while waiting.
"""

ENGLISH = {
    "working": "Gemini app is working",
    "started": "Gemini started after {seconds} s.",
    "still_busy": "{minutes} min: Gemini is still working.",
    "permission": "Accessibility permission is missing. Open System Settings → Privacy & Security → Accessibility "
                  "and turn on your editor and gemini-ax-helper.",
    "folder": "This folder is not connected to the Gemini app. Add it, or a folder above it, in the Gemini app under "
              "Settings → Tasks → Connected Folders, then send the message again.",
    "maybe_sent": "The message may have been sent, but that could not be confirmed. Check the Gemini app before "
                  "you send it again.",
    "still_working": "Gemini is still working in this conversation. Wait until it is done, or stop it in the Gemini app.",
    "needs_user": "Gemini asked for a permission in its own window and nobody answered. Usually it wants a file outside "
                  "the project. Attach that file to your message: Gemini then gets a copy that it can read.",
    "locked": "The Mac is locked, so Gemini cannot start. Unlock it and send the message again.",
    "empty": "The message is empty.",
    "no_runner": "GeminiDock is not installed ({path} not found). See https://github.com/hejingzhouai/geminidock",
    "failed": "Gemini app did not finish (code {code}): {reason}",
    "no_reason": "no reason given",
    "partial": "Note: Gemini app stopped before it finished (code {code}). The answer above may be incomplete.",
    "final": "Final version",
    "bridge": "Bridge error: {problem}",
    "option": "Gemini app has no such option: {value}",
    "busy": "The previous message is still being processed",
    "session": "Unknown session",
    "cwd": "cwd must be an absolute path",
}
CHINESE = {
    "working": "Gemini App 正在处理",
    "started": "等了 {seconds} 秒，Gemini 开始做了。",
    "still_busy": "已经 {minutes} 分钟，Gemini 还在做。",
    "permission": "缺少 macOS 辅助功能权限。请在「系统设置 → 隐私与安全性 → 辅助功能」打开你的编辑器和 gemini-ax-helper。",
    "folder": "这个文件夹还没有关联到 Gemini App。请在 Gemini App「设置 → 任务 → 关联的文件夹」加入它或它的上一层，再发一次。",
    "maybe_sent": "消息可能已经发出，但没确认到。请先到 Gemini App 看它有没有在做，再决定要不要重发。",
    "still_working": "Gemini 还在这个对话里工作。请等它完成，或在 Gemini App 里停掉它。",
    "needs_user": "Gemini 在自己的窗口里要许可，没人回答，所以停下了。通常是它想看项目外面的文件。"
                  "把那个文件附在消息里再发一次，它就会拿到一份能看的副本。",
    "locked": "Mac 锁着屏，Gemini 没法开始。解锁后再发一次。",
    "empty": "消息是空的。",
    "no_runner": "没有安装 GeminiDock（找不到 {path}）。见 https://github.com/hejingzhouai/geminidock",
    "failed": "Gemini App 没有完成（代码 {code}）：{reason}",
    "no_reason": "没有说明原因",
    "partial": "注意：Gemini App 没有写完就停了（代码 {code}），上面可能不完整。",
    "final": "最终版本",
    "bridge": "桥接出错：{problem}",
    "option": "Gemini App 没有这个选项：{value}",
    "busy": "上一条还在处理",
    "session": "找不到这个会话",
    "cwd": "cwd 必须是绝对路径",
}


def pick_language():
    names = ("DESKBRIDGE_ACP_LANG", "LC_ALL", "LC_MESSAGES", "LANG")
    return CHINESE if next((os.environ[n] for n in names if os.environ.get(n)), "").lower().startswith("zh") else ENGLISH


TEXT = pick_language()
out_lock = threading.Lock()
session_lock = threading.Lock()  # the model can be changed while an answer is being saved
running = {}  # sessionId -> Turn


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.body = {"code": code, "message": message, **({"data": data} if data else {})}


class Turn:
    """One message being answered."""

    def __init__(self, words):
        self.words = words  # what the bridge itself says, in the user's language
        self.proc, self.cancelled, self.lock = None, threading.Event(), threading.Lock()

    def start(self, command, **options):
        with self.lock:  # nothing may start after the user pressed stop
            if not self.cancelled.is_set():
                self.proc = subprocess.Popen(command, **options)
                return self.proc
        return None

    def stop(self):
        with self.lock:
            self.cancelled.set()
            if self.proc and self.proc.poll() is None:
                self.proc.send_signal(signal.SIGTERM)  # GeminiDock then stops the Gemini app


# ---------- protocol output ----------

def send(frame):
    with out_lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **frame}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def update(session_id, event, /, **fields):
    send({"method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": event, **fields}}})


def say(session_id, text, kind="agent_message_chunk"):
    if text:
        update(session_id, kind, content={"type": "text", "text": text})


# ---------- saved sessions ----------

def write_private(path, data):
    """Chat history is private: the file is readable by its owner only, from the moment it exists."""
    SESSIONS.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(dir=SESSIONS, prefix=".", suffix=".tmp")
    try:
        with open(descriptor, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def session_file(session_id):
    if not re.fullmatch(r"[A-Za-z0-9-]+", str(session_id)):
        raise RpcError(-32002, TEXT["session"], {"sessionId": session_id})
    return SESSIONS / f"{session_id}.json"


def save(session):
    write_private(session_file(session["id"]), session)


def load(session_id):
    try:
        session = json.loads(session_file(session_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RpcError(-32002, TEXT["session"], {"sessionId": session_id}) from None
    session["model"] = task_model(session.get("model", ""))
    return session


# ---------- models ----------

def model_names():
    try:
        learned = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        learned = []
    return MODELS + [name for name in learned if name not in MODELS]


def learn_models(error):
    """GeminiDock lists the models the app really has when it cannot find the requested one."""
    found = re.search(r"当前可切换模型：([^\n，。；（(\[]+)", error)
    names = [n.strip() for n in found.group(1).split(",") if n.strip()] if found else []
    if names:
        write_private(MODELS_FILE, names)
    return bool(names)


def task_model(label, otherwise=MODELS[0]):
    """The Task model behind a label in the app, e.g. "Neon High" in a normal chat is Neon here."""
    names = sorted(model_names(), key=len, reverse=True)
    return next((n for n in names if re.match(re.escape(n) + r"(?!\w)", label)), otherwise)


def app_model():
    try:
        return task_model(str(runner_json("read-model", timeout=20).get("model_tier") or ""))
    except (OSError, subprocess.TimeoutExpired):
        return MODELS[0]


def config_options(session):
    return [{"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": session["model"],
             "options": [{"value": name, "name": name} for name in model_names()]}]


# ---------- GeminiDock ----------

def runner_json(*arguments, timeout=60):
    result = subprocess.run([RUNNER, *arguments, "--json"], stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, timeout=timeout)
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def folder_linked(folder):
    # "ok" is true for folders that are not linked too, so look at the mode.
    return runner_json("resolve-mount", "--dir", folder).get("folder_mode") in ("exact", "parent")


def tasks():
    for path in TASKS.glob("*.json"):
        try:
            if path.lstat().st_uid == os.getuid():  # /tmp is shared, and a record names a file that we show
                yield json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue


def task_of(pid, since):
    """Our task record. Process IDs are reused, so an older task with the same ID does not count."""
    return next((t for t in tasks() if t.get("pid") == pid and t.get("started_ts", 0) >= since), {})


def conversation_reused(session):
    """True when another task may have used this Gemini conversation after us, so it no longer holds only our context."""
    uses = [t.get("started_ts", 0) for t in tasks() if t.get("conv_id") == session["conv_id"]]
    # Without any record, for example after a restart of the Mac, nobody can tell.
    return max(uses) > session["last_ts"] if uses else time.time() - session["last_ts"] > KEPT_SECONDS


# ---------- attached files ----------

def attachment(session, name):
    """A place in the project for a file that comes with a message, because Gemini may only read files there."""
    folder = Path(os.path.realpath(session["cwd"]), ".gemini-task", "attachments", uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    return folder / (name.lstrip(".") or "file")


def save_data(session, name, data):
    content = base64.b64decode(data)
    path = attachment(session, name)
    path.write_bytes(content)
    return f"File: {path}"


def readable(session, path):
    """The same path if Gemini can read it, or else the path of a copy in the project.

    For any other file the Gemini app asks for access in its own window, where a user who is in the editor never
    sees it. Files with a hidden part in their path, such as ~/.ssh/id_rsa or .env, are never copied.
    """
    source, project = os.path.realpath(path), os.path.realpath(session["cwd"])
    if not os.path.isfile(source) or "/." in source or os.path.commonpath([source, project]) == project:
        return path
    copy = attachment(session, os.path.basename(path))
    shutil.copy(source, copy)
    return str(copy)


def with_copies(session, text):
    """The user's text, with every @file pointing to something that Gemini can read."""
    def replace(mention):
        path = mention[1] or mention[2] or mention[3].rstrip(".,;:!?)]}\"'")
        copy = readable(session, path)
        return mention[0] if copy == path else f'@"{copy}"' + (mention[3] or "")[len(path):]
    return MENTION.sub(replace, text)


# ---------- one message ----------

def prompt_text(session, blocks):
    parts = []
    for block in blocks:
        kind = block.get("type")
        if kind == "text":
            parts.append(with_copies(session, block["text"]))
        elif kind == "image" and block["data"]:
            extension = re.sub(r"\W.*", "", block["mimeType"].split("/")[-1])  # image/svg+xml -> svg
            parts.append(save_data(session, f"image.{extension}", block["data"]))
        elif kind == "resource_link":
            uri = urlparse(block.get("uri", ""))
            parts.append(f"File: {readable(session, unquote(uri.path)) if uri.scheme == 'file' else block.get('uri')}")
        elif kind == "resource":
            resource = block["resource"]
            uri = resource.get("uri", "")
            if "text" in resource:
                parts.append(f"Attached content ({uri}):\n{resource['text']}")
            elif resource["blob"]:
                parts.append(save_data(session, os.path.basename(unquote(urlparse(uri).path)), resource["blob"]))
    return "\n\n".join(parts).strip()


def words_for(session, blocks):
    """Chinese for a user who writes Chinese. LANG cannot tell: macOS makes it C.UTF-8 when nothing else sets it."""
    if os.environ.get("DESKBRIDGE_ACP_LANG"):
        return TEXT
    typed = "".join(block["text"] for block in blocks if block.get("type") == "text")  # not the attached files
    if re.search("[\u3040-\u30ff]", typed):  # kana: Japanese uses Chinese characters as well
        return TEXT
    return CHINESE if session.get("chinese") or re.search("[\u4e00-\u9fff]", typed) else TEXT


def recap(session):
    lines = [f"{'User' if m['role'] == 'user' else 'You'}: {m['text'][:3000]}" for m in session["messages"][-6:]]
    return "## Earlier in this chat\n" + "\n\n".join(lines) + "\n\n" if lines else ""


def visible(raw):
    """result.md without the closing DONE. An unfinished last line is held back."""
    done = DONE.search(raw)
    return raw[: done.start()] if done else raw[: raw.rfind("\n") + 1]


def run(session, brief, conv_id, turn):
    """Run one task and stream result.md into the chat. Returns (exit code, shown text, stderr, task record)."""
    with tempfile.TemporaryDirectory(prefix="deskbridge-acp-") as folder:
        brief_path = Path(folder) / "brief.md"
        brief_path.write_text(brief, encoding="utf-8")
        command = [RUNNER, "--dir", session["cwd"], "--brief", str(brief_path), "--timeout", TIMEOUT_MIN]
        if session.get("picked", True):  # leave the app's own model alone until the user picks one
            command += ["--model", session["model"]]
        command += ["--conv-id", conv_id] if conv_id else ["--allow-folder-menu"]
        # GeminiDock waits 5 minutes when Gemini asks for something, but the user is not there to answer it.
        # Versions that do not know the second variable ignore it and may reuse an idle conversation.
        env = {"GEMINI_APP_RUN_NEEDS_ATTENTION_SEC": "60", **os.environ,
               "GEMINI_APP_RUN_NEW_CONVERSATION": "" if conv_id else "1"}
        with open(Path(folder) / "err", "w+", encoding="utf-8", errors="replace") as err:
            since = time.time() - 1
            proc = turn.start(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err, env=env)
            if not proc:
                return STOPPED, "", "", {}
            try:
                shown, task = stream(session["id"], proc, since, turn.words)
            finally:  # an answer that nobody can read any more, for example because the editor crashed
                if proc.poll() is None:
                    turn.stop()
            err.seek(0)
            return proc.returncode, shown.strip(), err.read().strip(), task


def read_task_file(task, name):
    try:
        return Path(task["result_path"]).with_name(name).read_text(encoding="utf-8")
    except (KeyError, OSError, UnicodeDecodeError):
        return ""


class Waiting:
    """Tells a user who is waiting what is going on, until the answer itself shows it."""

    def __init__(self, words, since):
        self.words, self.since = words, since
        self.started, self.steps, self.last = False, "", time.time()

    def news(self, task):
        note, now = "", time.time()
        if task.get("dispatched_at") and not self.started:
            self.started, note = True, self.words["started"].format(seconds=round(now - self.since)) + "\n"
        steps = read_task_file(task, "progress.txt").strip()
        if steps and steps != self.steps:  # Gemini adds a line, or writes the file again
            note += steps[len(self.steps) if steps.startswith(self.steps) else 0:].strip() + "\n"
            self.steps = steps
        if not note and now - self.last >= NOTE_EVERY and task.get("app_state") == "working":
            note = self.words["still_busy"].format(minutes=round((now - self.since) / 60)) + "\n"
        if note:
            self.last = now
        return note


def stream(session_id, proc, since, words):
    shown, task, finished, waiting = "", {}, False, Waiting(words, since)
    while not finished:
        finished = proc.poll() is not None
        task = task_of(proc.pid, since) or task
        raw = read_task_file(task, "result.md")
        text = raw if finished and not DONE.search(raw) else visible(raw)
        if not shown and not text:  # a note in the middle of the answer would split it
            say(session_id, waiting.news(task), "agent_thought_chunk")
        if text.startswith(shown):
            say(session_id, text[len(shown):])
            shown = text
        elif finished and text.strip() and text.strip() != shown.strip():  # Gemini rewrote text that is already on screen
            say(session_id, f"\n\n---\n\n**{words['final']}**\n\n{text}")
            shown = text
        if not finished:
            time.sleep(POLL)
    return shown, task


def can_resend(result, turn):
    """Only when it is certain that Gemini never got the message and is not working on an earlier one."""
    code, answer, error, task = result
    started = answer or task.get("conv_id") or task.get("dispatched_at")
    return (code in NOT_SENT and not started and not turn.cancelled.is_set()
            and not MAYBE_SENT.search(error) and STILL_WORKING not in error)


def answer_prompt(session, text, turn):
    """Send one message, and send it again only when it is certain that Gemini never got it."""
    conv_id = "" if session["conv_id"] and conversation_reused(session) else session["conv_id"]
    fresh = f"{RULES}\n{recap(session)}## Request\n{text}\n"
    result = run(session, text if conv_id else fresh, conv_id, turn)
    for _ in range(12):  # Gemini needs a moment to settle after it wrote its answer
        if not (conv_id and result[0] == CONVERSATION_UNAVAILABLE and STILL_WORKING in result[2]):
            break
        if turn.cancelled.wait(BUSY_WAIT):
            break
        result = run(session, text, conv_id, turn)
    if conv_id and can_resend(result, turn):  # the old conversation is gone: start over with the history
        conv_id, result = "", run(session, fresh, "", turn)
    # A Gemini app that has just restarted can miss the folder once.
    if result[0] == NO_SLOT and can_resend(result, turn) and folder_linked(session["cwd"]):
        conv_id, result = "", run(session, fresh, "", turn)
    return conv_id, result


def failure_reason(words, session, code, error, task):
    if code == NEEDS_USER:
        return words["needs_user"]
    if STILL_WORKING in error:
        return words["still_working"]
    if code in NOT_SENT and (MAYBE_SENT.search(error) or task.get("conv_id") or task.get("dispatched_at")):
        return words["maybe_sent"]
    if code == NO_PERMISSION:
        return words["permission"]
    if "screen_locked=True" in error:
        return words["locked"]
    if code == NO_SLOT and not folder_linked(session["cwd"]):
        return words["folder"]
    return (error.splitlines() or [words["no_reason"]])[-1][:400]


def prompt(request_id, session_id, text, turn):
    call = {"toolCallId": f"task-{uuid.uuid4().hex[:8]}"}
    status, reply, words = "failed", {}, turn.words
    try:
        update(session_id, "tool_call", **call, title=words["working"], kind="other", status="in_progress")
        session = load(session_id)
        conv_id, (code, answer, error, task) = answer_prompt(session, text, turn)
        if turn.cancelled.is_set():
            reply = {"result": {"stopReason": "cancelled"}}
        elif code and not answer:
            if learn_models(error):
                update(session_id, "config_option_update", configOptions=config_options(load(session_id)))
            message = words["failed"].format(code=code, reason=failure_reason(words, session, code, error, task))
            reply = {"error": {"code": -32603, "message": message}}  # -32000 would mean "sign in" in ACP
        else:
            if code:
                note = words["partial"].format(code=code)
                say(session_id, f"\n\n> {note} {words['needs_user'] if code == NEEDS_USER else ''}".rstrip())
            status = "completed" if not code else "failed"
            reply = {"result": {"stopReason": "end_turn"}}
        if answer or not code:
            with session_lock:
                latest = load(session_id)  # the model may have been changed during the answer
                session["model"], session["picked"] = latest["model"], latest.get("picked", True)
                if not session["picked"]:  # nobody can read the app's model while its window is closed
                    session["model"] = task_model(task.get("model_tier") or "", latest["model"])
                session["messages"] += [{"role": "user", "text": text}, {"role": "agent", "text": answer}]
                session["conv_id"], session["last_ts"] = task.get("conv_id") or conv_id, time.time()
                session["chinese"] = words is CHINESE
                save(session)
                if session["model"] != latest["model"]:
                    update(session_id, "config_option_update", configOptions=config_options(session))
    except FileNotFoundError as problem:
        missing = str(problem.filename) == RUNNER
        message = words["no_runner"].format(path=RUNNER) if missing else words["bridge"].format(problem=problem)
        reply = {"error": {"code": -32603, "message": message}}
    except Exception as problem:  # always answer, or the chat spins forever
        reply = {"error": {"code": -32603, "message": words["bridge"].format(problem=problem)}}
    finally:
        running.pop(session_id, None)
        with contextlib.suppress(BrokenPipeError):  # the editor is gone
            update(session_id, "tool_call_update", **call, status=status)
            send({"id": request_id, **reply})


# ---------- requests ----------

def version():
    return ORCA_COMPAT_VERSION if Path(sys.argv[0]).name == "gemini" else __version__


def initialize(_params):
    return {
        "protocolVersion": 1,
        "agentInfo": {"name": "deskbridge-acp", "version": version()},
        "agentCapabilities": {"loadSession": True, "promptCapabilities": {"image": True, "embeddedContext": True}},
        "authMethods": [],
    }


def check_cwd(params):
    if not os.path.isabs(params["cwd"]):
        raise RpcError(-32602, TEXT["cwd"])


def new_session(params):
    check_cwd(params)
    session = {"id": str(uuid.uuid4()), "cwd": params["cwd"], "conv_id": "", "last_ts": 0, "messages": [],
               "model": app_model(), "picked": False}
    save(session)
    return {"sessionId": session["id"], "configOptions": config_options(session)}


def load_session(params):
    session = load(params["sessionId"])
    check_cwd(params)
    for message in session["messages"]:
        say(session["id"], message["text"], "user_message_chunk" if message["role"] == "user" else "agent_message_chunk")
    return {"configOptions": config_options(session)}


def set_config_option(params):
    if params["configId"] != "model" or params["value"] not in model_names():
        raise RpcError(-32602, TEXT["option"].format(value=params["value"]))
    with session_lock:
        session = load(params["sessionId"])
        session["model"], session["picked"] = params["value"], True
        save(session)
    return {"configOptions": config_options(session)}


METHODS = {
    "initialize": initialize,
    "authenticate": lambda _params: {},
    "session/new": new_session,
    "session/load": load_session,
    "session/set_config_option": set_config_option,
}


def start_prompt(request_id, params):
    session_id, blocks = params["sessionId"], params["prompt"]
    if not isinstance(blocks, list) or not all(isinstance(block, dict) for block in blocks):
        raise TypeError("prompt must be a list of content blocks")
    session = load(session_id)
    words = words_for(session, blocks)
    if session_id in running:
        raise RpcError(-32600, words["busy"])
    try:
        text = prompt_text(session, blocks)
    except OSError as problem:  # an attached file could not be copied
        raise RpcError(-32603, words["bridge"].format(problem=problem)) from None
    if not text:
        raise RpcError(-32602, words["empty"])
    turn = running[session_id] = Turn(words)
    threading.Thread(target=prompt, args=(request_id, session_id, text, turn)).start()


def handle(frame):
    method, params, request_id = frame.get("method"), frame.get("params") or {}, frame.get("id")
    if method == "session/cancel":
        turn = running.get(str(params.get("sessionId"))) if isinstance(params, dict) else None
        if turn:
            turn.stop()
        return
    if not method or request_id is None:
        return
    try:
        if method == "session/prompt":
            start_prompt(request_id, params)
        elif method in METHODS:
            send({"id": request_id, "result": METHODS[method](params)})
        else:
            raise RpcError(-32601, f"Method not found: {method}")
    except RpcError as problem:
        send({"id": request_id, "error": problem.body})
    except (KeyError, TypeError, ValueError) as problem:
        send({"id": request_id, "error": {"code": -32602, "message": f"Invalid params: {problem}"}})
    except Exception as problem:
        send({"id": request_id, "error": {"code": -32603, "message": TEXT["bridge"].format(problem=problem)}})


STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)  # editors may send one instead of closing stdin


def incoming():
    """Lines from the editor, until it closes the chat or tells the bridge to stop."""
    wake, alarm = os.pipe()
    os.set_blocking(alarm, False)
    # A signal may reach any thread, so a plain read could sleep through it. The pipe always wakes this one.
    signal.set_wakeup_fd(alarm, warn_on_full_buffer=False)
    for name in STOP_SIGNALS:  # nothing else to do: raising here could interrupt the clean-up
        signal.signal(name, lambda *_: None)
    editor, rest = sys.stdin.fileno(), bytearray()
    while True:
        ready = select.select([editor, wake], [], [])[0]
        if wake in ready:
            return
        data = os.read(editor, 65536)
        if not data:
            break
        rest += data
        if b"\n" in data:
            *lines, rest = rest.split(b"\n")
            yield from lines
    if rest:
        yield rest


def serve():
    try:
        for line in incoming():
            try:
                frame = json.loads(line)
            except ValueError:
                send({"id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            if isinstance(frame, dict):
                handle(frame)
    finally:
        for turn in list(running.values()):
            turn.stop()


# ---------- doctor ----------

def doctor(folder):
    """Check every requirement and say how to fix what is missing. Sends nothing to Gemini."""
    checks = [("macOS on Apple silicon", platform.system() == "Darwin" and platform.machine() == "arm64",
               "The Gemini desktop app only runs on Apple silicon Macs."),
              ("Gemini app", GEMINI_APP.exists(), "Install it from https://gemini.google.com and sign in.")]
    found = os.path.isfile(RUNNER) and os.access(RUNNER, os.X_OK)
    checks.append(("GeminiDock", found, TEXT["no_runner"].format(path=RUNNER)))
    try:
        if found:
            check = subprocess.run([RUNNER, "check"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            why = (check.stderr or check.stdout).strip().splitlines() or [TEXT["no_reason"]]
            checks.append(("GeminiDock can control the app", check.returncode == 0,
                           TEXT["permission"] if check.returncode == NO_PERMISSION else why[0]))
            checks.append((f"Folder is connected: {folder}", folder_linked(folder), TEXT["folder"]))
    except subprocess.TimeoutExpired:
        checks.append(("GeminiDock answers in time", False, "Restart the Gemini app and run this check again."))
    for name, passed, fix in checks:
        print(f"{'ok  ' if passed else 'FAIL'}  {name}" + ("" if passed else f"\n      {fix}"))
    return 0 if all(passed for _name, passed, _fix in checks) else 1


def main():
    if "--acp" in sys.argv[1:]:  # editors may add flags of the Gemini CLI, such as --approval-mode default
        return serve()
    parser = argparse.ArgumentParser(prog="deskbridge-acp", description="Use the Gemini desktop app from any ACP editor.")
    parser.add_argument("command", nargs="?", choices=["doctor"], help="check the setup of this Mac")
    parser.add_argument("folder", nargs="?", default=os.getcwd(), help="project folder for doctor (default: current)")
    parser.add_argument("--acp", action="store_true", help="serve ACP on stdin and stdout (this is what editors run)")
    parser.add_argument("--version", action="version", version=version())
    options = parser.parse_args()
    if options.command == "doctor":
        return doctor(os.path.abspath(os.path.expanduser(options.folder)))
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
