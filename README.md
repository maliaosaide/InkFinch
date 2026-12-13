<img src="server/web/inkfinch.svg" width="88" height="88" align="right" alt="">

# InkFinch 墨雀

**把一部 Android 手机变成 Mac 上 AI 编程会话的第二块屏。**

把手机横放在键盘旁，就能看到哪一轮还在跑、哪一轮写完了、哪个工具正等你确认。点手机通知读回复；在 Mac 上点墨雀通知，回到发出提醒的对话或终端。

[下载最新版](https://github.com/maliaosaide/InkFinch/releases/latest) · [快速开始](#快速开始) · [工具支持](#工具支持) · [Mac 菜单栏](macos/README.md) · [插件安装](tools/README.md) · [从旧版升级](#从旧版升级)

![墨雀横屏看板示例：左侧按待处理、运行中、等你排列会话，右侧展示所选任务的阶段、用时和工具调用进度](doc/board-example.png)

*使用示例数据渲染。墨雀通过局域网直连，不需要云端中转或 Google 移动服务。*

## 看板和通知怎么用

- **待处理**：Agent 明确要求选择、确认或输入时，会话排到最前面，手机单独提醒。点通知可定位到对应会话，**选择仍在原会话完成**。同一请求不随轮询重复提醒；回答后，下次成功轮询会撤掉这条提醒。
- **在跑**：右栏显示当前阶段、开始时间、用时，以及能从工具记录确认的调用次数和子任务。没有足够信息时只显示已知状态，不把上一轮回答当作新输出。
- **等你**：任务暂时空闲。点开可阅读最近回复，支持 Markdown、代码块、列表和表格。完成和失败通知与待处理提醒相互独立。

**右栏上方看状态，下方读 Markdown 正文。** 新一轮还没有写出回复时，能确认属于同一会话的旧正文会标明「上次回复」。有结构化回复的会话默认收起原始终端画面，需要时再展开。看板每 5 秒刷新，列表重排时跟随选中的会话，读到一半不会被新内容顶回开头。

墨水屏上采用黑白高对比、无动画布局，内容不变时不重绘列表。Android 看板在前台保持常亮，**音量＋向下翻页，音量－向上翻页**，也支持发送音量键的蓝牙旋钮。翻页不会切换会话。

## 工具支持

| 工具 | 手机看板与提醒 | 点击 Mac 通知 |
| --- | --- | --- |
| Claude Code CLI | 当前会话、回复、工具调用和子任务；识别选择与权限确认 | 配置 [Claude Hook](macos/README.md#claude-code-cli本地-vs-code) 和 [VS Code 扩展](tools/vscode/README.md)，定位本地集成终端 |
| Codex 桌面版 | 近 30 分钟的本地用户会话，排除子任务和归档；读取回合状态、回复及可识别的结构化问题 | 通过 `codex://` 打开原对话，不需要插件 |
| DeepSeek Harness（DSH）桌面版 | 近 10 分钟有实际回合活动的会话；识别提问和审批。只打开、恢复或改名不会重新计时 | 安装 [DSH 插件](tools/dsh/README.md)，按会话 ID 定位，不靠标题猜测 |
| `pi` CLI | [pi 扩展](tools/README.md#pi-cli)提供回合状态、工具进度、回复和待输入提醒 | pi 扩展配合 VS Code 扩展，回到原终端 |
| Antigravity CLI（`agy`） | 只读当前终端绑定的本机会话；显示进度、最终回复和确认的失败 | VS Code 用扩展；系统「终端」按 TTY 定位，首次可能需要自动化权限。无需 AGY 插件 |
| Codex CLI、未安装扩展的 `pi` | 仅显示进程和可读取的 tmux 画面；「运行中」不代表正在生成回复 | 不提供可靠的回合完成提醒或定位 |

墨雀只读观察 `agy`，不会启动它、代发消息或修改它的配置。Antigravity 桌面版暂不支持。不同工具的等待信号不同，普通问句、空闲或等待后台任务不会自动算作「需要你选择」。具体识别条件见[运行进度和手机待处理提醒](macos/README.md#运行进度和手机待处理提醒)。

## 快速开始

准备一台 Mac 和一部 **Android 10 或更新版本**的手机，连接同一个可信局域网。日常使用不需要 USB。当前发布版为 **墨雀 v0.5.0**，含 Android 0.5.0、Mac 后台服务 0.6.0 和可选的菜单栏 App。

### 1. 在 Mac 上启动服务

首次安装需要 Python 3.12 和网络连接。安装脚本优先使用 `~/.local/bin/python3.12`。已有该版本可跳过下面两行：

```bash
brew install uv
uv python install 3.12
```

**使用菜单栏 App**：Apple Silicon、macOS 13 及以上可下载 [InkFinch-macOS-arm64.zip](https://github.com/maliaosaide/InkFinch/releases/download/v0.5.0/InkFinch-macOS-arm64.zip)，解压后将 `InkFinch.app` 放入 `~/Applications/`。打开小鸟菜单，点「安装后台服务」。Mac 版采用本地临时签名，未公证；如系统拦截或使用 Intel Mac，请按 [Mac 构建说明](macos/README.md#构建与安装)从源码构建。

**只装后台服务**：下载并解压 [v0.5.0 源码](https://github.com/maliaosaide/InkFinch/archive/refs/tags/v0.5.0.zip)，在项目根目录运行：

```bash
bash scripts/install-server.sh
```

两种方式使用同一套服务，不需要重复安装。服务安装在 `~/.local/share/inkfinch/`，由用户级 `launchd` 管理。`curl -fsS http://127.0.0.1:8099/healthz` 返回 `ok` 即表示服务已启动。读取 DSH 本地记录需要 `zstd`，查看 tmux 窗格需要 `tmux`，按需用 Homebrew 安装。

### 2. 安装 Android App 并配对

1. 在手机上下载 [InkFinch-debug.apk](https://github.com/maliaosaide/InkFinch/releases/download/v0.5.0/InkFinch-debug.apk)，从文件管理器打开安装。当前为 Debug 签名版本。
2. 在 Mac 的小鸟菜单选择「配对手机」，再点「开启配对」。只装了后台服务时，在 Mac 上运行下方命令获取六位码。
3. 手机上打开「墨雀」，点「扫描局域网」，核对 Mac 地址，输入六位码并点「配对」。配对码 5 分钟内有效。进入看板后允许通知。

```bash
cd ~/.local/share/inkfinch
./venv/bin/python -m app.main --pair
```

扫描不到时，在手机上手动填写 `http://<Mac 的局域网 IP>:8099`。默认使用 TCP `8099` 提供服务，UDP `9999` 用于自动发现。

### 3. 按需开启桌面通知

Mac 菜单栏提供看板、控制台、配对、后台服务管理和通知设置。允许 macOS 通知后，按[插件说明](tools/README.md)安装需要的组件。只在手机看 Claude Code、Codex 桌面版、DSH 或 AGY，不需要安装 VS Code 扩展。

退出菜单栏 App 会停止 Mac 通知，不会停止后台服务或手机看板。**停止后台服务**才会让手机离线。

## 从旧版升级

从 v0.4.x 升级，请同时更新 **Mac 后台服务和 Android App**。只更换菜单栏 App 不会更新已经部署的采集程序。

1. 下载新版本源码，在项目根目录重新运行 `bash scripts/install-server.sh`。脚本会更新服务和看板并短暂重启后台，保留已有配对和轮询设置。
2. 使用菜单栏 App 时，先退出旧 App，再将新版放到 `~/Applications/`。使用 pi 的用户请同步更新 `inkfinch.ts`，再执行 `/reload` 或重启 pi。
3. 用新 APK 覆盖安装手机端，打开一次墨雀，确认通知权限。GitHub 上的 v0.4.2 和 v0.5.0 附件使用相同的 Android 签名证书。

## 提醒时机和隐私

- 手机后台轮询默认 **20 秒**，可在「设置」中调到 **5–120 秒**。设为 5 秒会更快，也更耗电。手机重启后，打开一次墨雀恢复监控。
- 如果一个问题在两次轮询之间已经解决，手机不会补发。对于提供回合标识和结束时间的工具，手机不必先看到「运行中」也能提醒；首次轮询不补发历史完成记录。同一会话连跑多轮时，手机只追踪最新一轮。
- 手机和 Mac 的通知都可能出现在锁屏上。看板能显示项目路径、代码、回复和部分终端输出；**默认使用明文 HTTP，请只在可信局域网中使用，不要映射到公网**。不要分享配对码或带访问凭据的链接。

## 开发与校验

- [Android 构建、安装与测试](android/README.md) · [Mac App 构建与通知配置](macos/README.md) · [VS Code、pi、DSH 插件](tools/README.md)
- [发布附件及 SHA-256 校验文件](https://github.com/maliaosaide/InkFinch/releases/tag/v0.5.0) · [后续计划（未上线）](doc/ROADMAP.md) · [Apache-2.0 许可证](LICENSE)

## 友情链接

[LINUX DO](https://linux.do/)
