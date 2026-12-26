# deskbridge-acp

[![CI](https://github.com/chunjie0213-ai/deskbridge-acp/actions/workflows/ci.yml/badge.svg)](https://github.com/chunjie0213-ai/deskbridge-acp/actions/workflows/ci.yml)

English | [简体中文](README.zh-CN.md)

Use the **Gemini desktop app** on your Mac as a coding agent inside your editor.

Your editor talks to this small bridge over the [Agent Client Protocol](https://agentclientprotocol.com) (ACP). The bridge gives each message to the Gemini app as a Task and streams the answer back into the chat. It uses the app you are already signed in to: no API key, no cookies, no proxy.

```text
Orca / Zed / JetBrains  ──ACP──▶  deskbridge-acp  ──▶  GeminiDock  ──▶  Gemini.app
```

## What it does

- Streams the answer while Gemini writes it, and shows what Gemini is doing while you wait.
- Accepts images and other files that you attach.
- Works while the Gemini app is closed or has no open window. The app then starts by itself.
- Keeps one Gemini conversation per chat, so follow-up questions have context. If that conversation is gone, it starts a new one and passes the recent history along.
- Lets you switch between the Task models from the editor, if your GeminiDock version can do it (see [Limits](#limits)).
- Stops Gemini when you press stop or close the editor.
- Reopens old chats.
- Never sends a message twice when it is unsure whether Gemini got it. Two copies of one task could edit the same files.

One Python file, standard library only.

## Requirements

- A Mac with Apple silicon and macOS 15 or later
- The [Gemini desktop app](https://gemini.google.com), signed in, with Task mode
- [GeminiDock](https://github.com/hejingzhouai/geminidock) 1.4.5 or later, which controls the app
- Python 3.9 or later (the one that comes with the Xcode Command Line Tools is fine)

## Install

1. Install GeminiDock and give it Accessibility permission, as its [setup guide](https://github.com/hejingzhouai/geminidock/blob/main/README.en.md) explains. Turn on your editor there too, because macOS asks for each app that starts the bridge.
2. In the Gemini app, open Settings → Tasks → Connected Folders and add your project folder, or a folder above it.
3. Install the bridge with [uv](https://docs.astral.sh/uv/) or pipx:

   ```bash
   uv tool install git+https://github.com/chunjie0213-ai/deskbridge-acp
   ```

   To update it later, run `uv tool upgrade deskbridge-acp`.

4. Check the setup. This sends nothing to Gemini:

   ```bash
   deskbridge-acp doctor ~/path/to/your/project
   ```

   Every line should say `ok`. If one says `FAIL`, the line below it tells you how to fix it.

## Connect your editor

Editors often do not see your shell's `PATH`, so use the full path that `which deskbridge-acp` prints.

### Zed

In `settings.json`:

```json
{
  "agent_servers": {
    "deskbridge-acp": {
      "type": "custom",
      "command": "/Users/you/.local/bin/deskbridge-acp",
      "args": ["--acp"],
      "env": {}
    }
  }
}
```

### JetBrains IDEs

In `~/.jetbrains/acp.json`:

```json
{
  "agent_servers": {
    "deskbridge-acp": {
      "command": "/Users/you/.local/bin/deskbridge-acp",
      "args": ["--acp"],
      "env": {}
    }
  }
}
```

### Orca

Orca looks for a command called `gemini`. If you do **not** use the Gemini CLI, link that name to the bridge:

```bash
ln -s "$(which deskbridge-acp)" ~/.local/bin/gemini
```

Then choose Gemini in a new chat. Under this name the bridge reports version 0.68.0, because Orca checks for a minimum Gemini CLI version. Remove the link before you install the real Gemini CLI.

### Tested with

| Client | Status |
|---|---|
| Orca | Used by the author |
| Official ACP Python SDK | Checked in CI |
| Zed, JetBrains | Set up from their documentation, not tested yet. [Tell me how it goes](https://github.com/chunjie0213-ai/deskbridge-acp/issues) |

## Before you use it

- **Gemini can run commands without asking you.** While a task runs, GeminiDock presses Allow on Gemini's "Run …?" prompts. The bridge asks Gemini to stay inside the project folder and not to commit, push, delete files or read secrets, but that is an instruction, not a sandbox. Use it on projects under version control, and not on code you do not trust.
- **Every message leaves files in your project.** GeminiDock writes the task and the answer to `.gemini-task/` in the project folder. Images and files from outside the project that you attach are copied there too, because Gemini may only read files inside the project. Files with a hidden part in their path, such as `.env` or `~/.ssh/id_rsa`, are never copied. Add `.gemini-task/` to your `.gitignore` before the first message, or you may commit your chats.
- Chats are also saved in `~/.local/state/deskbridge-acp`, readable only by you, and stay in the Gemini app like any other conversation. To remove a chat, delete it in all three places.
- The bridge itself makes no network requests. Your messages go to Google through the Gemini app, as if you had typed them there.
- This is an unofficial project, not connected to Google. It automates an app that was not made for automation, so an app update can break it. Check that this use fits the terms of your Google plan.

## Limits

- Gemini cannot open files outside the project unless you attach them. If it still asks for a permission in its own window, the bridge gives up after about two minutes and tells you in the chat.
- Gemini's Task mode has no reasoning effort setting.
- MCP servers from the editor are not passed on. Set them up in the Gemini app.
- One task can run for 60 minutes. Change this with `DESKBRIDGE_ACP_TIMEOUT_MIN`.
- The Mac must be unlocked while Gemini starts a task.
- The first message of a chat starts slowly. With GeminiDock 1.4.5 and a long list of old Gemini conversations it took about 100 seconds before Gemini began. Follow-up messages took about 40 seconds.
- Switching models needs a GeminiDock version that supports your app's language. With the app in English, GeminiDock 1.4.5 cannot switch yet ([fix proposed](https://github.com/hejingzhouai/geminidock/pull/23)). Chats work normally as long as you do not pick a model.
- GeminiDock 1.4.5 may put a new chat into an idle Gemini conversation instead of opening a fresh one.
- When GeminiDock 1.4.5 has to start the Gemini app or open its window again, Gemini comes to the front.

## Settings

Set these as environment variables, for example in `env` in the editor's settings.

| Variable | Default | Meaning |
|---|---|---|
| `DESKBRIDGE_ACP_LANG` | Chinese if you write in Chinese, otherwise from `LANG` | Language of the bridge's own messages: `en` or `zh` |
| `DESKBRIDGE_ACP_TIMEOUT_MIN` | `60` | Longest time for one task, in minutes |
| `DESKBRIDGE_ACP_STATE_DIR` | `~/.local/state/deskbridge-acp` | Where chats are saved |
| `GEMINI_APP_RUN_BIN` | found automatically | Path to GeminiDock's `gemini-app-run` |

## Help and contributing

If messages start more slowly than they used to, quit the Gemini app. The next message opens it again. The app gets slow when it has loaded many old conversations into its sidebar.

For anything else, run `deskbridge-acp doctor` first, then [open an issue](https://github.com/chunjie0213-ai/deskbridge-acp/issues) with its output. See [CONTRIBUTING.md](CONTRIBUTING.md) for how to run the tests, which need neither the Gemini app nor any quota.

## License

[MIT](LICENSE). Gemini is a trademark of Google LLC.
