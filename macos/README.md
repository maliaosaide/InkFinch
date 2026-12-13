# 墨雀 InkFinch · Mac App

打开 `~/Applications/InkFinch.app`，点菜单栏的小鸟。应用把服务管理、看板、配对和桌面通知放在同一个入口。再次打开已运行的 App 也能呼出菜单。

## 构建与安装

Apple Silicon、macOS 13 以上可直接下载 [InkFinch-macOS-arm64.zip](https://github.com/maliaosaide/InkFinch/releases/download/v0.5.0/InkFinch-macOS-arm64.zip) 并解压。附件使用本地临时签名，未做 Apple 公证。若系统阻止打开，不要关闭系统安全检查，建议从源码构建。通知和服务管理依赖 `/usr/bin/python3`，请先确认已安装 Xcode Command Line Tools。

从源码构建需要 macOS 13 或更新版本、Swift 5.9 或更新版本。在仓库根目录执行：

```bash
bash scripts/build-mac-app.sh
```

将解压得到的 `InkFinch.app` 或从源码构建的 `build/macos/InkFinch.app` 放入 `~/Applications/` 后打开。首次安装后台服务需要 Python 3.12（推荐 `~/.local/bin/python3.12`）及联网安装 Python 依赖。

**升级时要分别更新 App 和服务**：退出旧 App 后替换它；在新源码根目录运行 `bash scripts/install-server.sh` 更新后台服务和看板。现有配对和轮询设置会保留。详见[从旧版升级](../README.md#从旧版升级)。

- **安装后台服务**：未安装时才显示，调用 App 内随附的 `scripts/install-server.sh`。服务与通知复用同一套采集源码，不另起第二个看板服务。
- **打开看板 / 打开控制台**：在同一个非持久化 WebKit 窗口中打开本机服务原有页面，不把带凭据的链接交给外部浏览器。控制台可以查看地址和日志。
- **配对手机**：直接到控制台的配对区域，点「开启配对」，在 Android 输入六位码。打开该区域本身不会生成或替换配对码。
- **手机最近访问**：指服务本次启动以来最近一次通过认证的 Android 轮询，不代表持续连接。会话数量来自当前看板，打开菜单时刷新。
- **启动 / 停止 / 重启服务**：管理 `com.agentdesk.server`。停止或重启会影响手机，操作前有确认。服务停止后可在菜单重新启动。
- **登录时启动**：控制 Mac 菜单栏 App 的系统登录项。若 macOS 要求批准，请在「系统设置 → 通用 → 登录项」中允许。后台服务由独立的用户 LaunchAgent 管理。
- **退出墨雀**：关闭 Mac 窗口及桌面通知监听，保留后台服务和手机看板。只关闭看板窗口不会退出 App。

## 运行进度和手机待处理提醒

看板分别显示「待处理」「在跑」「等你」。待处理项排在最前面，点开可查看当前阶段和用时；需要选择、确认或输入时仍在原会话操作。只有采集到真实的开始时间、工具调用和子任务记录时才展示对应信息。运行中的用时随看板刷新，不逐秒重绘墨水屏。

手机端从服务端 0.6.0 和 Android 0.5.0 起判断当前等待状态，不依赖 Mac 通知权限或 Hook 转发。Claude Code 使用本机交互会话的 `waiting` 登记；pi 需要更新墨雀扩展；DSH 根据 `ask_user_question` 和待审批请求判断。Codex 桌面版只认运行中最后一个结构化问题，AGY 需同时识别交互工具和等待步骤。普通空闲、已回答的问题、模型写在正文里的问句均不是待处理通知。

## 通知定位

「通知设置」打开 macOS 的通知权限页。允许后，墨雀自动开始监听，不依赖手机在线。通知只携带受支持的会话标识，不执行自定义命令，也不向终端输入。其他程序发出的旧通知不能被接管。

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
