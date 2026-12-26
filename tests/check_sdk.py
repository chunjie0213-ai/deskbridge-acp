"""Talks to the bridge with the official ACP Python SDK, which rejects anything that does not match the schema.

    uv run --with agent-client-protocol python tests/check_sdk.py
"""
import asyncio
import logging
import os
import sys
import tempfile
from pathlib import Path

import acp
from acp.schema import ImageContentBlock, TextContentBlock

HERE = Path(__file__).resolve().parent
problems = []


class Problems(logging.Handler):
    """The SDK logs updates it cannot validate instead of raising."""

    def emit(self, record):
        problems.append(record.getMessage())


class Editor(acp.Client):
    def __init__(self):
        self.text, self.kinds = "", []

    async def session_update(self, session_id, update, **kwargs):
        self.kinds.append(update.session_update)
        if update.session_update.endswith("message_chunk"):
            self.text += update.content.text


async def check(folder):
    state = Path(folder) / "run"
    state.mkdir()
    runner = Path(folder) / "gemini-app-run"
    source = (HERE / "fake_gemini_app_run.py").read_text(encoding="utf-8").split("\n", 1)[1]
    runner.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    runner.chmod(0o755)
    env = {**os.environ, "GEMINI_APP_RUN_BIN": str(runner), "GEMINI_APP_RUN_STATE_DIR": str(state),
           "DESKBRIDGE_ACP_STATE_DIR": f"{folder}/sessions", "DESKBRIDGE_ACP_POLL": "0.05"}
    editor = Editor()
    async with acp.spawn_agent_process(editor, sys.executable, str(HERE.parent / "deskbridge_acp.py"), "--acp", env=env) as (agent, _):
        info = await agent.initialize(protocol_version=1)
        assert info.agent_info.name == "deskbridge-acp" and info.agent_capabilities.load_session
        session = await agent.new_session(cwd=folder, mcp_servers=[])
        changed = await agent.set_config_option(config_id="model", session_id=session.session_id, value="Neon")
        assert changed.config_options[0].current_value == "Neon"

        async def ask(text):
            return await agent.prompt(session_id=session.session_id, prompt=[TextContentBlock(type="text", text=text)])

        assert (await ask("hello")).stop_reason == "end_turn"
        assert editor.text == "first\nsecond DONE is not the end", editor.text
        assert editor.kinds[0] == "tool_call" and editor.kinds[-1] == "tool_call_update", editor.kinds

        assert info.agent_capabilities.prompt_capabilities.image
        image = ImageContentBlock(type="image", data="aGk=", mime_type="image/png")
        assert (await agent.prompt(session_id=session.session_id, prompt=[image])).stop_reason == "end_turn"
        await ask("STEPS")
        assert "agent_thought_chunk" in editor.kinds, editor.kinds

        slow = asyncio.create_task(ask("SLOW"))
        await asyncio.sleep(1)
        await agent.cancel(session_id=session.session_id)
        assert (await slow).stop_reason == "cancelled"

        try:  # an unknown model teaches the bridge the real names, which it reports in an update
            await ask("NOMODEL")
        except acp.RequestError:
            assert "config_option_update" in editor.kinds, editor.kinds
        else:
            raise AssertionError("a failed task was reported as done")

        editor.text = ""
        await agent.load_session(cwd=folder, session_id=session.session_id, mcp_servers=[])
        assert editor.text.startswith("hellofirst"), editor.text
        try:
            await agent.load_session(cwd=folder, session_id="unknown", mcp_servers=[])
        except acp.RequestError as error:
            assert error.code == -32002, error.code
        else:
            raise AssertionError("an unknown session was accepted")
    assert not problems, problems


if __name__ == "__main__":
    logging.getLogger().addHandler(Problems(level=logging.WARNING))
    with tempfile.TemporaryDirectory() as temporary:
        asyncio.run(asyncio.wait_for(check(temporary), 60))
    print("ACP SDK check passed")
