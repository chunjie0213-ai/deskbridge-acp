# deskbridge-acp

[English](README.md) | 简体中文

在编辑器里直接使用 Mac 上的 **Gemini 桌面版**写代码。

编辑器通过 [Agent Client Protocol](https://agentclientprotocol.com)（ACP）和这个小桥接程序通信。它把每条消息作为一个任务交给 Gemini App，再把回答实时送回聊天。用的是你已经登录的 App：不需要 API key，不读 Cookie，不走代理。

```text
Orca / Zed / JetBrains  ──ACP──▶  deskbridge-acp  ──▶  GeminiDock  ──▶  Gemini.app
```

## 功能

- Gemini 边写，聊天里边显示；还没开始写时，也能看到它在做什么。
- 可以附图片和其他文件。
- Gemini App 没打开、或窗口已经关掉时也能用，它会自己启动。
- 每个聊天对应一个 Gemini 对话，追问时有上下文。那个对话不在了，就新开一个并带上最近的记录。
- 在编辑器里切换任务模式的模型（要看 GeminiDock 版本是否支持，见下面的限制）。
- 按停止或关掉编辑器时，Gemini 也会停下。
- 可以重新打开以前的聊天。
- 不确定 Gemini 有没有收到时，不会重发。同一个任务跑两份，可能会同时改同一批文件。

只有一个 Python 文件，不依赖第三方库。

## 需要什么

- Apple 芯片的 Mac，macOS 15 或更新
- 已登录、带任务模式的 [Gemini 桌面版](https://gemini.google.com)
- [GeminiDock](https://github.com/hejingzhouai/geminidock) 1.4.5 或更新，由它操作 App
- Python 3.9 或更新（Xcode Command Line Tools 自带的就行）

## 安装

1. 按 [GeminiDock 的说明](https://github.com/hejingzhouai/geminidock)装好它，并给它辅助功能权限。你的编辑器也要在同一个地方打开，因为 macOS 会检查每个启动桥接程序的 App。
2. 在 Gemini App 的「设置 → 任务 → 关联的文件夹」里加入你的项目文件夹，或它的上一层。
3. 用 [uv](https://docs.astral.sh/uv/) 或 pipx 安装：

   ```bash
   uv tool install git+https://github.com/chunjie0213-ai/deskbridge-acp
   ```

   以后要更新，运行 `uv tool upgrade deskbridge-acp`。

4. 检查环境，这一步不会给 Gemini 发消息：

   ```bash
   deskbridge-acp doctor ~/你的项目路径
   ```

   每一行都应该是 `ok`。出现 `FAIL` 时，下一行会告诉你怎么解决。

## 连接编辑器

Zed 和 JetBrains 的配置见[英文说明](README.md#connect-your-editor)。编辑器通常读不到终端的 `PATH`，请填 `which deskbridge-acp` 显示的完整路径。

Orca 会找名叫 `gemini` 的命令。如果你**不用** Gemini CLI，可以把这个名字指向桥接程序：

```bash
ln -s "$(which deskbridge-acp)" ~/.local/bin/gemini
```

然后在新聊天里选 Gemini。用这个名字启动时，它会报版本 0.68.0，因为 Orca 要求 Gemini CLI 不低于某个版本。以后要装真正的 Gemini CLI，先删掉这个链接。

作者自己在 Orca 里使用；ACP 官方 Python SDK 在 CI 里检查；Zed 和 JetBrains 按官方文档配置，还没有实测。

## 使用前请知道

- **Gemini 可以不问你就运行命令。** 任务进行时，GeminiDock 会自动按下「要运行 … 吗？」的允许。桥接程序会要求 Gemini 只改项目文件夹，不 commit、不 push、不删文件、不读密钥，但这只是要求，不是沙箱。请用在有版本控制的项目上，不要用在不信任的代码上。
- **每条消息都会在你的项目里留下文件。** GeminiDock 会把任务和回答写进项目文件夹的 `.gemini-task/`。你附的图片，还有项目以外的文件，也会复制一份进去，因为 Gemini 只能读项目里的文件。路径里有隐藏部分的文件（例如 `.env`、`~/.ssh/id_rsa`）不会复制。发第一条消息前，请先把 `.gemini-task/` 加进 `.gitignore`，否则可能把聊天内容一起 commit。
- 聊天记录也存在本机的 `~/.local/state/deskbridge-acp`（只有你自己能读），并且和其他对话一样留在 Gemini App 里。要彻底删掉一个聊天，三个地方都要删。
- 桥接程序本身不联网。你的消息会经 Gemini App 发给 Google，和你自己在 App 里输入一样。
- 这是非官方项目，与 Google 无关。它自动操作一个不是为自动化设计的 App，App 更新后可能失效。请自行确认这种用法符合你的 Google 方案条款。

## 限制

- 项目以外的文件，要附在消息里 Gemini 才看得到。如果它还是在自己的窗口里要许可，桥接程序大约两分钟后会停下，并在聊天里告诉你。
- 任务模式没有思考强度。
- 不会把编辑器里的 MCP 服务器传给 Gemini，请在 Gemini App 里设置。
- 一个任务最多跑 60 分钟，可用 `DESKBRIDGE_ACP_TIMEOUT_MIN` 调整。
- Gemini 开始任务时，Mac 不能锁屏。
- 新聊天的第一条消息开始得比较慢。用 GeminiDock 1.4.5、而且 Gemini 里有很多旧对话时，实测要等约 100 秒才开始；追问约 40 秒。
- App 是英文界面时，GeminiDock 1.4.5 还不能切换模型（[修复已提交](https://github.com/hejingzhouai/geminidock/pull/23)）。不手动选模型就能正常聊天。
- GeminiDock 1.4.5 可能把新聊天放进一个空闲的旧对话，而不是新开一个。
- GeminiDock 1.4.5 需要启动 Gemini App、或重新打开它的窗口时，Gemini 会跳到最前面。

如果消息开始得比以前慢，把 Gemini App 退出就好，下一条消息会重新打开它。侧边栏载入太多旧对话时，App 会变慢。

设置项、反馈问题和参与开发见[英文说明](README.md#settings)。提问题时用中文也可以。

## 许可证

[MIT](LICENSE)。Gemini 是 Google LLC 的商标。
