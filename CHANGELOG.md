# Changelog

## 0.2.0 - 2026-12-26

The project is now called `deskbridge-acp`. It was `gemini-app-acp`, but Google asks other projects not to put its product names in their own. It works the same as before.

If you have the old version:

1. Run `uv tool uninstall gemini-app-acp`.
2. To keep your chats, run `mv ~/.local/state/gemini-app-acp ~/.local/state/deskbridge-acp`.
3. Install the new version as the README shows and put the new command in your editor's settings. For Orca, run `ln -sf "$(which deskbridge-acp)" ~/.local/bin/gemini`.
4. Settings that began with `GEMINI_APP_ACP_` now begin with `DESKBRIDGE_ACP_`.

## 0.1.1 - 2026-12-26

- The bridge's own messages are in Chinese when you write in Chinese. Before, they followed only `LANG`, which on a Mac is often `C.UTF-8` and says nothing about your language.

## 0.1.0 - 2026-12-26

First public version.

- Streams answers from the Gemini app into any ACP client.
- Follow-up messages, model switching, stopping, and reopening old chats.
- `gemini-app-acp doctor` checks the setup.
- Messages in English and Simplified Chinese.
