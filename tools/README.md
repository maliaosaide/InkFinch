# 墨雀插件

**按需接入一次，以后随宿主自动加载。** 0.8.0 起优先使用 [Mac 后台的接入检查与安装入口](../macos/README.md#宿主接入与更新保护)，下面保留各工具的独立安装与开发说明。手机看板读取 Claude Code、Codex 桌面版、DSH 和 AGY 的本机记录；`pi` 与 OMP 需要各自的扩展才能报告真实回合状态。语音回复需要 Claude Code、pi、OMP 或 DSH 的对应插件。Codex 桌面版通过共享 App Server 接收回复。

| 你想做什么 | 需要安装或配置 |
| --- | --- |
| 点击 Mac 通知回到 VS Code 里的 Claude Code | [VS Code 扩展](#vs-code) + [Claude Code Hook](../macos/README.md#claude-code-cli本地-vs-code) |
| 查看 pi 回合进度、正文，接收待处理提醒 | [pi CLI 扩展](#pi-cli) |
| 查看 OMP 回合进度、正文、审批/表单等待，接收完成提醒 | [OMP 扩展](#omp) |
| 从 Mac 通知回到 VS Code 里的 pi 或 OMP | 对应扩展 + VS Code 扩展 |
| 点击 Mac 通知回到 DSH 桌面版的原会话 | [DSH 桌面版插件](#dsh-桌面版) |
| 回到 VS Code 里的 `agy` | 仅需 VS Code 扩展，不需要给 AGY 加插件 |
| 回到 Codex 桌面版或系统「终端」里的 `agy` | 不需要这些插件，见 [Mac 通知定位](../macos/README.md#通知定位) |
| 用语音回复 Claude Code 的原会话 | [Claude Code Mod](#claude-code-mod) + 已配对的墨雀服务 |
| 用语音回复 pi 的原会话 | [pi CLI 扩展](#pi-cli) + 已配对的墨雀服务 |
| 用语音回复 OMP 的原会话 | [OMP 扩展](#omp) + 已配对的墨雀服务 |
| 用语音回复 DSH 的原会话 | [DSH 桌面版插件 0.2.2](#dsh-桌面版) + 已配对的墨雀服务 |
| 用语音回复 Codex 桌面会话 | [启用本机共享 App Server](../macos/README.md#codex-桌面版语音回复) |

Mac 通知需要运行 [InkFinch.app](../macos/README.md)，安装位置为 `~/Applications/InkFinch.app`。定位只切换到已确认的会话，不向终端发送文字。下面的源码命令都从仓库根目录执行。

## VS Code

下载 [inkfinch.terminal-focus-0.0.1.vsix](https://github.com/maliaosaide/InkFinch/releases/download/v0.9.3/inkfinch.terminal-focus-0.0.1.vsix)。在 VS Code 的扩展面板菜单中选择「从 VSIX 安装」，选中下载的文件。扩展声明支持 VS Code `^1.150.0`，只在本地窗口启用；首次跳转可能需要确认打开扩展链接。

```bash
python3 scripts/build-vscode-extension.py
node --test tools/vscode/test/*.test.js
```

构建产物在 `build/` 下。多个匹配、终端已关闭或请求过期时不猜测目标。[协议与限制](vscode/README.md)

## pi CLI

将[扩展文件](pi/inkfinch.ts)安装到 `~/.pi/agent/extensions/inkfinch.ts`。以后直接启动 `pi` 就会自动加载，不需要 `-e`。安装时已经打开的会话可在空闲时执行一次 `/reload`，或等下次启动生效。不要复制测试文件。

适配 pi 1.5.0。扩展登记会话、回复位置、当前工具名和调用次数，阻塞式选择、确认和输入各有独立的请求标识。登记文件不复制聊天正文、选项或工具参数。手机待处理提醒需要服务端 0.6.0、Android 0.5.0 或更新版。

同一个文件还负责接收语音回复。开启语音回复后（存在 `~/.agentdesk/reply/reply.sock`），扩展每秒向本机服务登记一次，会话空闲且输入框为空时领取一条消息，用 `pi.sendUserMessage()` 作为普通用户文字发出，不展开命令、技能和模板。只有宿主的事件证明这段文字确实进入了当前会话，才回报送达；拿不准时回报待核实，不会重发。服务没有运行时，扩展只做登记这一件事。

```bash
node --test tools/pi/inkfinch.test.mjs
```

测试需要支持直接加载 TypeScript 的 Node.js。

## OMP

把 [扩展文件](omp/inkfinch.ts) 装到 `~/.omp/agent/extensions/inkfinch.ts`，或使用 Mac 应用「集成」里的 **OMP（Oh My Pi）**。重启 `omp` 自动加载。适配 OMP 19.7.0；它与 pi 同源但事件契约不同，必须使用这份独立扩展，不要拿 pi 的文件改名顶替。命名 profile 有自己的 agent 目录，需要单独安装。

扩展报告交互主会话的回合、工具、最终回复和阻塞：工具审批、内置 `ask` 表单、计划审阅都进入等待，后台任务等待和自动重试不误报完成。语音回复只在真正空闲且无阻塞、无在途工具或后台任务时领取；用 `before_agent_start` 与用户消息 `message_end` 确认送达，拿不齐回报待核实、不重发。登记文件只含标识和元数据，不含正文、问题、审批命令或草稿。详细限制和测试见 [OMP 扩展说明](omp/README.md)。

```bash
node --test tools/omp/inkfinch.test.mjs
```

## Claude Code Mod

按[安装说明](claude/README.md#安装)将 Mod 一次性装到 `~/.claude/skills/inkfinch/`，以后直接启动 `claude` 自动加载。适配 Claude Code 2.1.346，只对交互式会话生效。Mod 在会话空闲且输入框为空时领取一条消息，用 `$.prompt.submit({ text, asUser: true })` 作为用户的原话提交；主会话以相同文字开始新一轮后才回报送达。`/clear` 和恢复会话后以新的会话 ID 重新登记，旧草稿不会进入新会话。

```bash
claude plugin validate tools/claude
claude plugin test tools/claude
```

[安装、回执规则与限制](claude/README.md)

## DSH 桌面版

先启动过一次 DeepSeek Harness，再用 `⌘Q` 完全退出。解压本版 `InkFinch-plugins.zip`，在 `dsh-inkfinch/` 目录运行 `node install.mjs`，然后打开 DSH。只为桌面版 `desktop` 配置安装。旧的 0.1.0 下载包只含通知定位。

使用源码时改在仓库根目录执行：

```bash
node tools/dsh/install.mjs
node --test tools/dsh/test/*.test.js
```

点击墨雀发出的系统通知后，插件按会话 ID 切换，确认主视图确实选中才报告成功。同名会话不会混淆；找不到或已归档时不打开替代会话。[安装、备份与卸载](dsh/README.md)

## 新增插件约定

1. 墨雀自研插件统一放在 `tools/<插件名>/` 下，各自维护源码、清单和测试。
2. 在本页登记用途、安装方法与测试入口；插件特有协议和限制写在对应目录内。
3. 仓库级构建脚本放入 `scripts/`，安装包放入 `build/`。不要提交本机配置、凭据或真实会话数据。
