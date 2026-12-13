# 墨雀插件

**按需要安装，不必把三个都装上。** 手机看板读取 Claude Code、Codex 桌面版、DSH 和 AGY 的本机记录，不需要插件；`pi` 需要扩展才能报告真实回合状态。Mac 通知的跳转能力则取决于会话所在的应用。

| 你想做什么 | 需要安装或配置 |
| --- | --- |
| 点击 Mac 通知回到 VS Code 里的 Claude Code | [VS Code 扩展](#vs-code) + [Claude Code Hook](../macos/README.md#claude-code-cli本地-vs-code) |
| 查看 pi 回合进度、正文，接收待处理提醒 | [pi CLI 扩展](#pi-cli) |
| 从 Mac 通知回到 VS Code 里的 pi | pi CLI 扩展 + VS Code 扩展 |
| 点击 Mac 通知回到 DSH 桌面版的原会话 | [DSH 桌面版插件](#dsh-桌面版) |
| 回到 VS Code 里的 `agy` | 仅需 VS Code 扩展，不需要给 AGY 加插件 |
| 回到 Codex 桌面版或系统「终端」里的 `agy` | 不需要这些插件，见 [Mac 通知定位](../macos/README.md#通知定位) |

Mac 通知需要运行 [InkFinch.app](../macos/README.md)，安装位置为 `~/Applications/InkFinch.app`。定位只切换到已确认的会话，不向终端发送文字。下面的源码命令都从仓库根目录执行。

## VS Code

下载 [inkfinch.terminal-focus-0.0.1.vsix](https://github.com/maliaosaide/InkFinch/releases/download/v0.5.1/inkfinch.terminal-focus-0.0.1.vsix)。在 VS Code 的扩展面板菜单中选择「从 VSIX 安装」，选中下载的文件。扩展声明支持 VS Code `^1.150.0`，只在本地窗口启用；首次跳转可能需要确认打开扩展链接。

```bash
python3 scripts/build-vscode-extension.py
node --test tools/vscode/test/*.test.js
```

构建产物在 `build/` 下。多个匹配、终端已关闭或请求过期时不猜测目标。[协议与限制](vscode/README.md)

## pi CLI

下载 [inkfinch.ts](https://github.com/maliaosaide/InkFinch/releases/download/v0.5.1/inkfinch.ts)，或使用[仓库里的文件](pi/inkfinch.ts)。将这一个文件放入 `~/.pi/agent/extensions/`，在 pi 中执行 `/reload` 或重启。不要复制测试文件。

适配 pi 1.5.0。扩展登记会话、回复位置、当前工具名和调用次数，阻塞式选择、确认和输入各有独立的请求标识。登记文件不复制聊天正文、选项或工具参数。手机待处理提醒需要服务端 0.6.0、Android 0.5.0 或更新版。

```bash
node --test tools/pi/inkfinch.test.mjs
```

测试需要支持直接加载 TypeScript 的 Node.js。

## DSH 桌面版

下载 [dsh-inkfinch-0.1.0.zip](https://github.com/maliaosaide/InkFinch/releases/download/v0.5.1/dsh-inkfinch-0.1.0.zip)。先启动过一次 DeepSeek Harness，再用 `⌘Q` 完全退出。在解压后的 `dsh-inkfinch/` 目录运行 `node install.mjs`，然后打开 DSH。只为桌面版 `desktop` 配置安装，不需要 VS Code 或 pi 插件。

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
