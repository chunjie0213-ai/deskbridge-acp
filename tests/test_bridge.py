"""Runs the bridge as an editor would, against a fake GeminiDock. No Gemini app, no quota.

    python3 -m unittest discover -s tests
"""
import contextlib
import json
import os
import queue
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent / "gemini_app_acp.py"


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.state = self.root / "run"
        self.state.mkdir()
        runner = self.root / "gemini-app-run"
        source = (HERE / "fake_gemini_app_run.py").read_text(encoding="utf-8").split("\n", 1)[1]
        runner.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        runner.chmod(0o755)
        self.sessions = self.root / "sessions"
        self.env = {**os.environ, "GEMINI_APP_RUN_BIN": str(runner), "GEMINI_APP_RUN_STATE_DIR": str(self.state),
                    "GEMINI_APP_ACP_STATE_DIR": str(self.sessions), "GEMINI_APP_ACP_POLL": "0.05",
                    "GEMINI_APP_ACP_BUSY_WAIT": "0.1", "GEMINI_APP_ACP_LANG": "en"}
        self.proc = None
        self.start()

    def tearDown(self):
        self.close()
        self.folder.cleanup()

    def start(self, **env):
        self.env.update(env)
        self.proc = subprocess.Popen([sys.executable, str(BRIDGE), "--acp", "--approval-mode", "default"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", env=self.env)
        self.frames, self.last_id, self.updates, self.others = queue.Queue(), 0, [], {}
        threading.Thread(target=self.read, args=(self.proc.stdout, self.frames), daemon=True).start()
        self.info = self.call("initialize", {"protocolVersion": 1})[0]["result"]
        self.assertEqual(self.info["protocolVersion"], 1)

    @staticmethod
    def read(stream, frames):
        with contextlib.suppress(ValueError):  # a test closed the stream
            for line in stream:
                frames.put(json.loads(line))

    def close(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(10)
        self.proc.stdout.close()

    def restart(self, **env):
        self.close()
        self.start(**env)

    def write(self, **frame):
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **frame}) + "\n")
        self.proc.stdin.flush()

    def call(self, method, params, during=None):
        """Send a request. Returns (response, all text shown meanwhile). `during` runs after the first text."""
        self.last_id += 1
        request_id, text = self.last_id, ""
        self.write(id=request_id, method=method, params=params)
        while True:
            frame = self.frames.get(timeout=15)
            if frame.get("id") == request_id:
                return frame, text
            if "id" in frame:
                self.others[frame["id"]] = frame
                continue
            update = frame["params"]["update"]
            self.updates.append(update)
            if update["sessionUpdate"].endswith("message_chunk"):
                text += update["content"]["text"]
                if during:
                    during()
                    during = None

    def new(self):
        return self.call("session/new", {"cwd": "/tmp", "mcpServers": []})[0]["result"]["sessionId"]

    def ask(self, session, text, **more):
        return self.call("session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": text}]}, **more)

    def error(self, session, text):
        return self.ask(session, text)[0]["error"]["message"]

    def calls(self):
        log = self.state / "calls.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def pick(self, session, value, option="model"):
        return self.call("session/set_config_option", {"sessionId": session, "configId": option, "value": value})[0]

    @staticmethod
    def models(result):
        option, = result["configOptions"]
        return option["currentValue"], [choice["value"] for choice in option["options"]]


class Answers(BridgeTest):
    def test_answer_is_streamed_without_the_done_marker(self):
        reply, text = self.ask(self.new(), "hello")
        self.assertEqual(reply["result"], {"stopReason": "end_turn"})
        self.assertEqual(text, "first\nsecond DONE is not the end")
        calls = [u for u in self.updates if u["sessionUpdate"].startswith("tool_call")]
        self.assertEqual([c["status"] for c in calls], ["in_progress", "completed"])

    def test_files_and_embedded_text_reach_gemini(self):
        self.call("session/prompt", {"sessionId": self.new(), "prompt": [
            {"type": "text", "text": "look"},
            {"type": "resource_link", "name": "a", "uri": "file:///tmp/a%20b.py"},
            {"type": "resource", "resource": {"uri": "file:///tmp/c", "text": "inside"}}]})
        brief = self.calls()[0]["brief"]
        for part in ("look", "File: /tmp/a b.py", "inside", "## Rules"):
            self.assertIn(part, brief)

    def test_partial_and_rewritten_answers(self):
        session = self.new()
        self.assertIn("may be incomplete", self.ask(session, "PARTIAL")[1])
        self.assertIn("Final version", self.ask(session, "REWRITE")[1])

    def test_late_end_marker_does_not_repeat_the_answer(self):
        self.assertEqual(self.ask(self.new(), "MARKER")[1].strip(), "first")
        self.assertEqual(self.ask(self.new(), "VANISH")[1].strip(), "first")

    def test_message_without_text_is_refused(self):
        session = self.new()
        image = {"type": "image", "mimeType": "image/png", "data": ""}
        blob = {"type": "resource", "resource": {"uri": "file:///tmp/a.bin", "blob": ""}}
        for blocks in ([], [image], [blob], "hello", ["hello"], [{"type": "text"}]):
            with self.subTest(blocks):
                reply = self.call("session/prompt", {"sessionId": session, "prompt": blocks})[0]
                self.assertEqual(reply["error"]["code"], -32602)
        self.assertEqual(self.calls(), [])

    def test_task_records_of_other_users_are_ignored(self):
        self.ask(self.new(), "hello")
        code = ("import gemini_app_acp as bridge, os; print(len(list(bridge.tasks()))); me = os.getuid(); "
                "os.getuid = lambda: me + 1; print(len(list(bridge.tasks())))")
        result = subprocess.run([sys.executable, "-c", code], cwd=BRIDGE.parent, capture_output=True, text=True, env=self.env)
        self.assertEqual(result.stdout.split(), ["1", "0"], result.stderr)

    def test_old_task_with_the_same_process_id_is_never_shown(self):
        _, text = self.ask(self.new(), "STALE")
        self.assertNotIn("secret", text)
        self.assertIn("second", text)

    def test_cancel_stops_gemini(self):
        session = self.new()
        reply, _ = self.ask(session, "SLOW", during=lambda: self.write(method="session/cancel", params={"sessionId": session}))
        self.assertEqual(reply["result"], {"stopReason": "cancelled"})
        self.assertTrue((self.state / "stopped").exists())

    def test_closing_the_editor_stops_gemini(self):
        self.start_answer("SLOW")
        self.close()
        self.assertTrue((self.state / "stopped").exists())

    def start_answer(self, text):
        self.write(id=99, method="session/prompt",
                   params={"sessionId": self.new(), "prompt": [{"type": "text", "text": text}]})
        while self.frames.get(timeout=15).get("params", {}).get("update", {}).get("sessionUpdate") != "agent_message_chunk":
            pass

    def wait_until_stopped(self):
        limit = time.time() + 5
        while time.time() < limit and not (self.state / "stopped").exists():
            time.sleep(0.05)
        self.assertTrue((self.state / "stopped").exists(), "Gemini is still working")

    def test_editor_that_kills_the_bridge_stops_gemini(self):
        for kill in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            with self.subTest(kill.name):
                (self.state / "stopped").unlink(missing_ok=True)
                self.start_answer("SLOW")
                self.proc.send_signal(kill)
                self.proc.send_signal(signal.SIGTERM)
                self.wait_until_stopped()
                self.assertEqual(self.proc.wait(10), 0)
                self.proc.stdin.close()
                self.restart()

    def test_signals_during_the_clean_up_do_not_interrupt_it(self):
        self.start_answer("SLOW")
        self.proc.stdin.close()
        for _ in range(20):
            for kill in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                self.proc.send_signal(kill)
            time.sleep(0.002)
        self.wait_until_stopped()
        self.proc.wait(10)  # any exit code: once the clean-up is done, a signal may end Python itself

    def test_long_and_broken_lines_from_the_editor(self):
        session, text = self.new(), "很长" * 60000  # longer than one read from the pipe
        self.ask(session, text)
        self.assertIn(text, self.calls()[0]["brief"])
        self.proc.stdin.buffer.write(b"\xff not JSON\n")
        self.proc.stdin.flush()
        self.assertEqual(self.frames.get(timeout=15)["error"]["code"], -32700)
        self.new()  # still works

    def test_editor_that_stops_reading_stops_gemini(self):
        self.start_answer("LINES")
        self.proc.stdout.close()
        self.wait_until_stopped()

    def test_second_message_during_an_answer_is_refused(self):
        session = self.new()
        prompt = {"sessionId": session, "prompt": [{"type": "text", "text": "again"}]}
        self.ask(session, "one", during=lambda: self.write(id=77, method="session/prompt", params=prompt))
        self.assertEqual(self.others[77]["error"]["code"], -32600)
        self.assertEqual(len(self.calls()), 1)


class Conversations(BridgeTest):
    def test_followup_stays_in_the_conversation_until_another_task_used_it(self):
        session = self.new()
        self.ask(session, "one")
        self.ask(session, "two")
        second = self.calls()[1]
        self.assertTrue(second["conv"].startswith("c"))
        self.assertEqual(second["brief"], "two")
        (self.state / "tasks/other.json").write_text(json.dumps({"pid": 1, "conv_id": second["conv"], "started_ts": time.time() + 5}))
        self.ask(session, "three")
        third = self.calls()[2]
        self.assertEqual(third["conv"], "")
        self.assertIn("User: two", third["brief"])

    def test_followup_waits_for_gemini_to_settle(self):
        session = self.new()
        self.ask(session, "one")
        self.assertIn("result", self.ask(session, "BUSY")[0])
        _, second, third = self.calls()
        self.assertTrue(second["conv"])
        self.assertEqual(second["conv"], third["conv"])

    def test_lost_conversation_restarts_with_the_history(self):
        session = self.new()
        self.ask(session, "one")
        self.assertIn("result", self.ask(session, "GONE")[0])
        self.assertIn("User: one", self.calls()[-1]["brief"])
        self.assertEqual(len(self.calls()), 3)  # no waiting for a conversation that does not exist

    def test_no_second_task_while_the_conversation_is_still_working(self):
        session = self.new()
        self.ask(session, "one")
        self.assertIn("still working", self.error(session, "FOREVER"))
        self.assertTrue(all(c["conv"] for c in self.calls()[1:]))

    def test_old_chat_without_a_task_record_gets_a_new_conversation(self):
        session = self.new()
        self.ask(session, "one")
        for record in (self.state / "tasks").iterdir():  # macOS empties /tmp when it restarts
            record.unlink()
        path = self.sessions / f"{session}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "last_ts": time.time() - 3 * 3600}))
        self.ask(session, "two")
        self.assertEqual(self.calls()[1]["conv"], "")
        self.assertIn("User: one", self.calls()[1]["brief"])

    def test_cancel_while_waiting_starts_nothing_new(self):
        self.restart(GEMINI_APP_ACP_BUSY_WAIT="8")
        session = self.new()
        self.ask(session, "one")
        started = time.time()
        threading.Timer(1.5, lambda: self.write(method="session/cancel", params={"sessionId": session})).start()
        self.assertEqual(self.ask(session, "BUSY")[0]["result"], {"stopReason": "cancelled"})
        self.assertLess(time.time() - started, 6)
        self.assertEqual(len(self.calls()), 2)

    def test_new_chat_opens_its_own_conversation_and_retries_once(self):
        session = self.new()
        self.ask(session, "ONCE")
        self.ask(session, "two")
        self.assertEqual([(c["new"], bool(c["conv"])) for c in self.calls()], [(True, False), (True, False), (False, True)])

    def test_chat_can_be_reopened_later(self):
        session = self.new()
        self.ask(session, "remember")
        self.restart()
        reply, text = self.call("session/load", {"sessionId": session, "cwd": "/tmp", "mcpServers": []})
        self.assertIn("result", reply)
        self.assertTrue(text.startswith("rememberfirst"))

    def test_history_is_readable_by_the_owner_only(self):
        self.ask(self.new(), "private")
        for path in self.sessions.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path)
        self.assertEqual(stat.S_IMODE(self.sessions.stat().st_mode), 0o700)


class Models(BridgeTest):
    def test_app_model_is_left_alone_until_the_user_picks_one(self):
        reply = self.call("session/new", {"cwd": "/tmp", "mcpServers": []})[0]["result"]
        session = reply["sessionId"]
        self.assertEqual(self.models(reply), ("Helium", ["Neon", "Helium"]))
        self.ask(session, "one")
        self.assertEqual(self.models(self.pick(session, "Neon")["result"])[0], "Neon")
        self.ask(session, "two")
        self.assertEqual([c["model"] for c in self.calls()], ["", "Neon"])
        for value, option in (("Neon High", "model"), ("high", "effort")):
            self.assertEqual(self.pick(session, value, option)["error"]["code"], -32602)

    def test_model_picked_during_an_answer_is_kept(self):
        session = self.new()
        change = {"sessionId": session, "configId": "model", "value": "Neon"}
        self.ask(session, "one", during=lambda: self.write(id=999, method="session/set_config_option", params=change))
        self.ask(session, "two")
        self.assertEqual([c["model"] for c in self.calls()], ["", "Neon"])

    def test_saving_at_the_same_time_loses_nothing(self):
        code = """if True:
            import threading
            import gemini_app_acp as bridge
            bridge.save({"id": "s", "model": "Neon", "messages": []})
            def add():
                for _ in range(50):
                    with bridge.session_lock:
                        session = bridge.load("s")
                        session["messages"].append(1)
                        bridge.save(session)
            def pick():
                for _ in range(50):
                    bridge.set_config_option({"sessionId": "s", "configId": "model", "value": "Helium"})
                    bridge.write_private(bridge.MODELS_FILE, ["Neon"])
            threads = [threading.Thread(target=work) for work in (add, add, pick, pick)]
            [thread.start() for thread in threads]
            [thread.join() for thread in threads]
            session = bridge.load("s")
            print(len(session["messages"]), session["model"], len(list(bridge.SESSIONS.glob("*.tmp"))))
        """
        result = subprocess.run([sys.executable, "-c", code], cwd=BRIDGE.parent, capture_output=True, text=True, env=self.env)
        self.assertEqual((result.stdout.split(), result.stderr), (["100", "Helium", "0"], ""))

    def test_new_models_are_learned(self):
        session = self.new()
        self.assertIn("Argon", self.error(session, "NOMODEL"))
        shown = [u for u in self.updates if u["sessionUpdate"] == "config_option_update"]
        self.assertEqual(self.models(shown[0])[1], ["Neon", "Helium", "Argon"])
        self.assertEqual(self.models(self.pick(session, "Argon")["result"]), ("Argon", ["Neon", "Helium", "Argon"]))

    def test_unknown_app_model_falls_back_to_neon(self):
        for label in ("Auto", "Neonate", ""):
            with self.subTest(label):
                self.restart(FAKE_MODEL=label)
                reply = self.call("session/new", {"cwd": "/tmp", "mcpServers": []})[0]["result"]
                self.assertEqual(self.models(reply)[0], "Neon")


class Problems(BridgeTest):
    def test_unlinked_folder_says_what_to_do(self):
        self.assertIn("not connected", self.error(self.new(), "NOFOLDER"))
        self.assertEqual(len(self.calls()), 1)

    def test_missing_permission_says_what_to_do(self):
        self.assertIn("Accessibility", self.error(self.new(), "NOPERMISSION"))

    def test_repeated_failure_shows_the_real_reason(self):
        self.assertIn("no slot", self.error(self.new(), "MISMATCH"))
        self.assertEqual(len(self.calls()), 2)

    def test_task_that_may_be_running_is_never_sent_twice(self):
        session = self.new()
        self.ask(session, "one")
        self.assertIn("may have been sent", self.error(session, "UNSURE"))
        self.assertIn("timed out", self.error(session, "LOST"))
        self.assertIn("may have been sent", self.error(session, "HELPER"))
        self.assertIn("may have been sent", self.error(session, "HALFWAY"))
        self.assertIn("waiting for someone to confirm", self.error(session, "CONFIRM"))
        self.assertEqual(len(self.calls()), 6)

    def test_missing_geminidock_is_explained(self):
        self.restart(GEMINI_APP_RUN_BIN=str(self.root / "nowhere"))
        self.assertIn("GeminiDock is not installed", self.error(self.new(), "hello"))

    def test_messages_in_chinese(self):
        self.restart(GEMINI_APP_ACP_LANG="zh-CN")
        self.assertIn("关联的文件夹", self.error(self.new(), "NOFOLDER"))

    def title(self):
        return [u["title"] for u in self.updates if u["sessionUpdate"] == "tool_call"][-1]

    def test_messages_follow_the_language_the_user_writes(self):
        self.ask(self.new(), "你好")
        self.assertEqual(self.title(), "Gemini app is working")  # GEMINI_APP_ACP_LANG=en decides
        self.restart(GEMINI_APP_ACP_LANG="", LC_ALL="", LC_MESSAGES="", LANG="C.UTF-8")
        chinese, english = self.new(), self.new()
        busy = {"sessionId": chinese, "prompt": [{"type": "text", "text": "再来"}]}
        self.ask(chinese, "帮我看这个错误: File not found", during=lambda: self.write(id=77, method="session/prompt", params=busy))
        self.assertEqual(self.title(), "Gemini App 正在处理")
        self.assertEqual(self.others[77]["error"]["message"], "上一条还在处理")
        self.restart()  # the chat remembers it, so a short reply does not switch back
        self.ask(chinese, "ok")
        self.assertEqual(self.title(), "Gemini App 正在处理")
        self.assertIn("没有文字", self.call("session/prompt", {"sessionId": chinese, "prompt": []})[0]["error"]["message"])
        attached = {"type": "resource", "resource": {"uri": "file:///tmp/c", "text": "附件"}}
        for blocks in ([{"type": "text", "text": "hello"}], [{"type": "text", "text": "translate"}, attached],
                       [{"type": "text", "text": "日本語でお願いします"}]):
            with self.subTest(blocks):
                self.call("session/prompt", {"sessionId": english, "prompt": blocks})
                self.assertEqual(self.title(), "Gemini app is working")
        self.ask(english, "確認")  # could be Chinese, but the next message shows that it was not
        self.ask(english, "確認してください")
        self.assertEqual(self.title(), "Gemini app is working")
        self.assertIn("关联的文件夹", self.error(english, "NOFOLDER 怎么办"))

    def test_protocol_errors(self):
        for session in ("../x", "unknown"):
            reply = self.call("session/load", {"sessionId": session, "cwd": "/tmp", "mcpServers": []})[0]
            self.assertEqual((reply["error"]["code"], reply["error"]["data"]), (-32002, {"sessionId": session}))
        self.assertEqual(self.call("session/new", {"cwd": "here", "mcpServers": []})[0]["error"]["code"], -32602)
        self.assertEqual(self.call("session/new", {})[0]["error"]["code"], -32602)
        self.assertEqual(self.call("nope", {})[0]["error"]["code"], -32601)
        self.write(method="session/cancel", params=["x"])
        self.write(method="session/cancel", params={"sessionId": []})
        self.assertEqual(self.call("session/new", ["x"])[0]["error"]["code"], -32602)
        good = self.new()
        self.assertEqual(self.call("session/load", {"sessionId": good, "cwd": "here", "mcpServers": []})[0]["error"]["code"], -32602)
        self.proc.stdin.write("not json\n")
        self.proc.stdin.flush()
        self.assertEqual(self.frames.get(timeout=5)["error"]["code"], -32700)


class CommandLine(BridgeTest):
    def run_bridge(self, *args, program=BRIDGE):
        return subprocess.run([sys.executable, str(program), *args], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", env=self.env, timeout=30)

    def test_compatible_version_only_under_the_name_gemini(self):
        link = self.root / "gemini"
        link.symlink_to(BRIDGE)
        own = self.run_bridge("--version").stdout.strip()
        self.assertEqual(own, self.info["agentInfo"]["version"])
        self.assertNotEqual(own, "0.68.0")
        self.assertEqual(self.run_bridge("--version", program=link).stdout.strip(), "0.68.0")

    def test_doctor_names_the_problem(self):
        self.assertIn("ok    Folder is connected", self.run_bridge("doctor", "/tmp").stdout)
        (self.state / "unlinked").touch()
        self.env["FAKE_CHECK"] = "10"
        result = self.run_bridge("doctor", "/tmp")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL  Folder is connected", result.stdout)
        self.assertIn("Accessibility permission", result.stdout)

    def test_no_arguments_prints_help(self):
        result = self.run_bridge()
        self.assertEqual(result.returncode, 2)
        self.assertIn("--acp", result.stdout)


if __name__ == "__main__":
    unittest.main()
