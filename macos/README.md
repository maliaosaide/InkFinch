# 墨雀 InkFinch · Mac App

从 Dock 或访达打开 `~/Applications/InkFinch.app` 即可进入主窗口，不需要先开浏览器或启动后台。左侧提供「概览、看板、集成、手机与设备、语音识别、维护、设置」。关闭窗口后 Dock 图标收起，菜单栏小鸟继续保留；点菜单栏里的「设置…」可重新打开窗口并进入设置页。

`⌘1` 至 `⌘6` 切换前六页，`⌘,` 打开设置。`⌘W` 只关窗口；窗口打开时显示 Dock 图标，关闭后只保留菜单栏入口。`⌘Q` 退出 Mac 应用和桌面通知监听，不会停止手机所用的后台服务。

## 构建与安装

Apple Silicon、macOS 13 以上可解压与手机同版本的 `InkFinch-macOS-arm64.zip`。附件使用本地临时签名，未做 Apple 公证。若系统阻止打开，不要关闭系统安全检查，建议从源码构建。通知和服务管理依赖 `/usr/bin/python3`，请先确认已安装 Xcode Command Line Tools。

从源码构建需要 macOS 13 或更新版本、Swift 5.9 或更新版本。在仓库根目录执行：

```bash
bash scripts/build-mac-app.sh
```

将解压得到的 `InkFinch.app` 或从源码构建的 `build/macos/InkFinch.app` 放入 `~/Applications/` 后打开。首次安装后台服务需要 Python 3.12（推荐 `~/.local/bin/python3.12`）及联网安装 Python 依赖。

**先更新 Mac App，再从新版应用的「维护」更新后台。** 也可在同一版本的源码根目录运行 `bash scripts/install-server.sh`。0.8.0 起两种安装方式采用同一份服务与插件清单；不要再从旧版 App 执行「更新后台服务」，旧版安装器没有防回退检查。升级保留已有设备授权、证书和本地模型，证书到期换证时仍需重新核对配对。

- **维护**：安装或更新前检查版本和内容，确认后调用 App 内随附的 `scripts/install-server.sh`。服务与通知复用同一套采集源码，不另起第二个看板服务。
- **看板**：嵌入原有双栏看板，可查看会话正文与进度。看板子页面不能调用管理操作，本机凭据不会进入页面地址。
- **手机与设备**：显示 Mac 地址、证书指纹和五分钟有效的一次性六位码。一次配对供看板、通知、录音和回复使用。
- **手机最近访问**：指服务本次启动以来最近一次通过认证的 Android 轮询，不代表持续连接。会话数量来自当前看板，打开菜单时刷新。
- **启动 / 停止 / 重启服务**：管理 `com.agentdesk.server`。停止或重启会影响手机，操作前有确认。服务停止后可在「维护」重新启动。
- **设置**：可调整手机后台轮询间隔、打开系统通知设置、控制 Mac 应用登录时启动。若 macOS 要求批准，请在「系统设置 → 通用 → 登录项」中允许。后台服务由独立的用户 LaunchAgent 管理。
- **退出墨雀**：关闭 Mac 窗口及桌面通知监听，保留后台服务和手机看板。只关闭看板窗口不会退出 App。

## 宿主接入与更新保护

在「集成」查看各宿主的安装状态、已登记和可回复的会话数。后台服务统一处理接入操作。安装后台只会把插件资源放入 `~/.local/share/inkfinch/integrations/`，不会擅自改动其他工具。首次接入或更新某项时，在本机确认一次；此后照常打开对应工具，不需要给会话附加加载参数。

```bash
cd ~/.local/share/inkfinch
./venv/bin/python -m app.main --integrations
```

`state` 表示已安装文件或启动配置的检查结果，`visible` 是看板上的会话数，`registered` 是仍有租约的插件实例数，`ready` 才是当前能回复的会话数。宿主未启动、回合忙、等待权限或本机输入框已有草稿时，不必反复重装。VS Code 扩展只负责终端定位，后台检测并提供 VSIX 安装指引，不代替 VS Code 安装。

需要新装、更新或修复时，指定**一个**目标（`claude`、`pi`、`omp`、`dsh`、`codex`）。OMP 扩展由墨雀单独提供并校验摘要，不与 pi 同名文件混用。例如 `./venv/bin/python -m app.main --apply-integration claude` 只处理当前用户的墨雀 Mod。DSH 需先启动过一次并完全退出；Codex 会检查本机共享服务和用户登录项，不重启桌面端、不接管现有线程。遇到自定义来源或冲突时先核对原因，不要删除其他插件或覆盖配置。

Mac 应用和本机命令通过回环管理接口使用后台的设备授权、语音设置和会话快照。手机端 `8100`、旧看板链接、插件套接字均不能执行管理操作。停服时仍可从主窗口独立启动或安装服务。

更新前检查版本、构建号和 `release.json` 中的内容摘要。比当前版本旧、同版本不同内容、已有清单与本机文件不匹配，均不会直接换入。旧服务文件保留在 `~/.local/share/inkfinch/backups/`；换入或启动健康检查失败时尝试还原原文件和原运行状态。开发中代码有变更时不要复用已安装的版本号。

## 语音回复

1. 打开本次构建的 InkFinch.app，在「维护」安装或更新后台服务。已安装旧版的机器也要更新后台。
2. 在「语音识别」选择本机 Qwen3-ASR 1.7B。首次安装会下载约 2.5 GB 的 MLX 8 位模型，需 Apple Silicon 和 Python 3.12。源码目录已有模型时，在项目根目录执行 `bash scripts/setup-asr.sh` 可直接复用。也可用 `--model 目录` 指定已下载的模型，或用 `--download` 下载。
3. 在「手机与设备」发起配对。手机上扫描局域网或填写 Mac 地址，点「连接」。确认两端指纹一致后输入六位码。配对完成后检查设备列表。手机统一使用 HTTPS 8100，授权可在「手机与设备」中撤销。
4. 一次性安装 [Claude Code Mod](../tools/claude/README.md#安装)、[pi 扩展](../tools/README.md#pi-cli)、[OMP 扩展](../tools/omp/README.md) 或 [DSH 桌面版插件 0.2.2](../tools/dsh/README.md)。以后照常启动 `claude`、`pi`、`omp` 或 DSH，宿主自动加载，不用额外参数。Codex 桌面版按下节启用共享服务。服务确认会话空闲且可接收输入后，手机显示麦克风。

**可选 DeepSeek**　在 macOS「钥匙串访问」中新建通用密码，服务名称填 `InkFinch.DeepSeek`，密码填 DeepSeek API Key。手动运行服务时也可通过进程环境传入 `INKFINCH_DEEPSEEK_API_KEY` 或 `DEEPSEEK_API_KEY`。在 Mac 应用切换后，手机还需单独同意。该模式会把整段录音发给 DeepSeek，按音频时长计费。本地识别失败时不会自动转云端。[官方说明](https://api-docs.deepseek.com/zh-cn/guides/asr/)

只装服务的用户可在 `~/.local/share/inkfinch/` 运行 `./venv/bin/python -m app.main` 并追加对应参数。

| 参数 | 用途 |
| --- | --- |
| `--pair` | 打开 5 分钟配对窗口，显示指纹和一次性配对码 |
| `--list-devices` | 列出设备 ID |
| `--revoke-device ID` | 撤销指定设备 |
| `--asr-provider qwen` 或 `--asr-provider deepseek` | 切换识别引擎 |

### Codex 桌面版语音回复

**能看到 Codex 的回复，不代表手机能发送。** 看板和通知可以直接读本机索引；语音回复还需要桌面版和墨雀连到同一个 App Server。只启动守护进程或设置 `CODEX_APP_SERVER_USE_LOCAL_DAEMON=1` 并不可靠：桌面版带启动配置时仍可能使用独立的 `stdio`。

**已配置共享服务登录项的 Mac** 可以从 Dock 或访达正常打开应用。用户登录项 `com.inkfinch.codex-shared` 先启动或复用守护进程，再通过 `launchctl setenv` 为当前用户后续启动的 GUI 应用设置 `CODEX_APP_SERVER_WS_URL=ws+unix://localhost$HOME/.codex/app-server-control/app-server-control.sock:/rpc`（`$HOME` 要展开为实际路径）。这不是系统级设置，也不会改变已经运行的进程。首次配置后，等桌面任务结束，按 `⌘Q` 完全退出再正常打开一次。可用 `launchctl getenv CODEX_APP_SERVER_WS_URL` 检查当前登录会话的地址。

**首次配置**：在「集成」中找到 Codex 桌面版，确认配置共享服务。若仅希望临时启用而不配置登录项，等桌面任务结束，按 `⌘Q` 完全退出 ChatGPT / Codex，再在仓库根目录运行：

```bash
bash scripts/open-codex.sh
```

使用新版 Mac 安装包时可改用 `bash ~/Applications/InkFinch.app/Contents/Resources/scripts/open-codex.sh`。脚本优先使用 `/Applications/ChatGPT.app`，其次是 `/Applications/Codex.app`，不要求 `codex` 在 PATH 中。它用应用内置的 CLI 启动或复用共享服务，只为这次启动设置 `CODEX_APP_SERVER_WS_URL`，通过 `ws+unix://localhost` 连接 `~/.codex/app-server-control/app-server-control.sock`，不开放 TCP 端口。需要默认的 `~/.codex` 目录。下次按平时的方式打开应用即可恢复原启动方式；脚本不会停止已运行的任务或守护进程。

打开一个未归档的本地用户会话，等当前回合结束。后台并行运行的主会话由本地索引中的 `inProgress` 回合保留在看板上，不要求它正被窗口展示或被共享连接加载，也不受 30 分钟限制；索引里已经结束、但未被共享服务加载的会话只在近 30 分钟内保留只读展示。运行中的会话只展示状态，不提供麦克风。墨雀从 `~/Library/Logs/com.openai.codex` 核对本次启动的本地 WebSocket 连接成功事件，再向宿主核对线程已加载、空闲、末轮与看板一致。满足这些条件后手机才显示麦克风，已送达表示宿主已接收新回合。

如果仍然只读，先看桌面日志中 `hostId=local` 且 `next=connected` 的记录：`transport=stdio` 表示没有共享连接，确认完全退出后再用脚本启动；`transport=websocket` 且 `initialized=true` 时再核对是否已打开目标会话。桌面日志不可读、版本不兼容、线程未加载时，墨雀不会主动恢复或接管会话。

## 运行进度和手机待处理提醒

看板按错误、待处理、运行中、等你排列。点右上角的状态可查看已有的详细信息。墨水屏按内容变化更新，权限确认仍需回到原会话处理。

手机端从服务端 0.6.0 和 Android 0.5.0 起判断当前等待状态，不依赖 Mac 通知权限或 Hook 转发。Claude Code 使用本机交互会话的 `waiting` 登记；pi 需要更新墨雀扩展；DSH 根据 `ask_user_question` 和待审批请求判断。Codex 桌面版只认运行中最后一个结构化问题，AGY 需同时识别交互工具和等待步骤。普通空闲、已回答的问题、模型写在正文里的问句均不是待处理通知。

## 通知定位

从「设置」打开 macOS 的通知权限页。允许后，墨雀自动开始监听，不依赖手机在线。通知只携带受支持的会话标识，不执行自定义命令，也不向终端输入。其他程序发出的旧通知不能被接管。

### Codex 桌面版

点击完成或失败通知，进入对应的 Codex 桌面会话。客户端需要支持 `codex://threads/<线程 UUID>`。墨雀只读本地桌面回合索引，每 5 秒检查一次；首次启动不补发历史。按线程和回合去重，忽略主动中断、归档、子任务及其他来源。数据库忙时自动重试，最多回看 5 分钟。常规通知显示会话标题，不包含回复正文；原始线程 ID 不进入看板接口。

开发时如需验证跳转，先退出墨雀，再运行 `open -g "$HOME/Applications/InkFinch.app" --args --test-latest`。点击测试横幅会打开最近一次完成或失败的会话。

### DSH 桌面版

完全退出 DeepSeek Harness 后，在仓库根目录运行 `node tools/dsh/install.mjs`，再打开 DSH 和本版墨雀。安装细节与卸载方式见 [DSH 插件说明](../tools/dsh/README.md)。不需要 VS Code 插件，也不需要重装看板服务。

点击墨雀发出的 DSH 通知，桌面版会按会话 ID 打开对应对话，不按标题或列表位置猜测。通知只显示回合结果和项目目录名，不显示对话正文。归档或找不到的会话不会被打开；可点菜单栏小鸟查看定位结果。旧通知和其他程序发出的通知不受影响。

### Claude Code CLI（本地 VS Code）

1. 执行 `python3 scripts/build-vscode-extension.py`，在 VS Code 的「扩展 → 从 VSIX 安装」选择生成的扩展。
2. 将下列命令添加到 Claude Code 的 `Stop`、`StopFailure` 和 `Notification` 命令 Hook。合并到已有配置，不要覆盖其他 Hook。

   ```bash
   /usr/bin/python3 -I -B "$HOME/Applications/InkFinch.app/Contents/Resources/server" --claude-hook
   ```

3. 让两个不同终端分别完成任务，按相反顺序点击通知，确认能回到各自的原终端。首次打开扩展链接时，VS Code 可能要求确认。验证成功后再按需关闭其他插件的本机重复提醒。

只按会话身份、进程启动时间和外层终端进程定位。会话已更换、多个窗口同时命中、tmux 未连接或目标不是唯一客户端当前窗格时，不猜测目标。扩展仅使用当前用户的 Unix 套接字。卸载前先移除这些 Hook，再退出应用并卸载 `inkfinch.terminal-focus`。

### Antigravity CLI（agy）

已在 `agy` 1.5.30 上验证本机会话识别。无需给 AGY 安装插件或设置 Hook。墨雀用进程持有的 `presence/<会话 ID>.lock` 识别当前会话，只读 `~/.gemini/antigravity-cli/` 下对应的摘要和记录。不调用 AGY、不向终端输入，也不根据同目录的最近会话猜测目标。

- **状态和回复**：可执行文件仍在不代表回合还在跑。运行时看板显示本轮开始时间、当前阶段和已完成的工具调用次数，不逐字转播。最终回复与空闲状态对齐后，正文替换进度（最多 32,000 字符）。不展示思考过程或工具参数，也不把中间报错当成回合失败。已确认的失败提示去原终端查看详情。无法确认归属时显示「等待会话确认」。
- **通知**：Mac 每 5 秒检查一次；手机按看板轮询间隔检查。按会话和回合去重，首次启动不补发旧回复。关闭 CLI 会移除看板条目，不删除对话。在两次检查之间已结束并退出的进程可能无法捕获。
- **点击 Mac 通知**：VS Code 使用[墨雀终端扩展](../tools/vscode/README.md)；系统「终端」按 TTY 选择现有标签页，首次点击可能需要在 macOS「隐私与安全性 → 自动化」中授权。终端关闭、对话已切换或匹配不唯一时不自动跳转。

### pi CLI

适配 pi 1.5.0。将 [`tools/pi/inkfinch.ts`](../tools/pi/inkfinch.ts) 放入 `~/.pi/agent/extensions/`，再 `/reload` 或重新打开 pi。Mac 点击定位复用 VS Code 扩展，不需要 Claude Hook。扩展只在当前用户的 `~/.agentdesk/pi/` 登记进程、会话、消息标识及状态，不复制聊天正文。主动中断不提醒，自动重试期间不提前报完成。

### OMP（Oh My Pi）

适配 OMP 19.7.0。安装 [OMP 扩展](../tools/omp/README.md)，即 `~/.omp/agent/extensions/inkfinch.ts`，重启 `omp` 后自动加载。它与 pi 同源但扩展事件不同，使用独立登记 `~/.agentdesk/omp/` 和独立 `omp` 回复身份，不改 pi 文件。只观察交互主会话：汇报工具进度、最终回复、工具审批、内置 `ask` 表单和计划审阅等待；后台任务、自动重试和压缩续跑期间保持运行，只有真正产出后才提醒。语音回复只在空闲、无阻塞、无在途工具或后台任务时领取，用 `before_agent_start` 与用户消息 `message_end` 确认送达，不拿 Promise 完成时间猜测。点击 Mac 通知复用 VS Code 扩展或系统终端原有定位。
