# Contributing

Bug reports and small, focused pull requests are welcome, in English or Chinese.

## Run the tests

They use a fake GeminiDock, so you need neither the Gemini app nor any quota.

```bash
python3 -m unittest discover -s tests
uv run --with agent-client-protocol python tests/check_sdk.py
```

The second command talks to the bridge with the official ACP SDK and fails when a message does not match the protocol.

## Pull requests

- Fix one thing at a time, and add a test that fails without your fix.
- Keep `gemini_app_acp.py` a single file with no dependencies that runs on Python 3.9.
- Say in the pull request whether you tried it with the real app, and in which editor.
- Keep the rule that a message is never sent twice unless it is certain that Gemini did not get it.

Problems with controlling the app itself, such as a button that is not found, belong to [GeminiDock](https://github.com/hejingzhouai/geminidock/issues).
