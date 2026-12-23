<p align="center"><sub><a href="../../README.md">English</a> · 简体中文</sub></p>

<p align="center">
  <img src="../../server/web/inkfinch.svg" width="96" height="96" alt="InkFinch">
</p>

<h1 align="center">InkFinch 墨雀</h1>

<p align="center">
  <strong>把闲置的 Android 手机或墨水屏，变成 Mac 上 AI 编程会话的进度牌。</strong>
</p>

<p align="center">
  哪一轮在跑、哪一轮写完了、哪一步正等你确认——设备横放在键盘旁，一眼就能看到。<br>
  为墨水屏做了黑白高对比、无动画和不重绘优化：内容不变就不刷屏，翻页只滚正文。<br>
  点手机通知读回复；点 Mac 通知，直接回到发出提醒的 VS Code 终端、Codex 对话或 DSH 会话。
</p>

<p align="center">
  <a href="https://github.com/maliaosaide/InkFinch/releases/latest"><img src="https://img.shields.io/github/v/release/maliaosaide/InkFinch?style=flat-square" alt="最新版本"></a>
  <img src="https://img.shields.io/badge/platform-macOS%2013%2B%20%7C%20Android%2010%2B-blue?style=flat-square" alt="macOS 13+ / Android 10+">
  <img src="https://img.shields.io/badge/display-e--ink%20optimized-black?style=flat-square" alt="墨水屏优化">
  <img src="https://img.shields.io/badge/network-LAN%20only-success?style=flat-square" alt="仅局域网">
  <a href="../../LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-blue?style=flat-square" alt="AGPL-3.0"></a>
</p>

<p align="center">
  <a href="https://github.com/maliaosaide/InkFinch/releases/latest"><strong>下载最新版</strong></a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#为墨水屏优化">墨水屏优化</a> ·
  <a href="#支持的工具">支持的工具</a> ·
  <a href="#常见问题">常见问题</a> ·
  <a href="#配套插件">配套插件</a> ·
  <a href="../../macos/README.md">Mac 应用</a>
</p>

![墨雀横屏看板：左侧按待处理、在跑、等你排列会话，右侧展示所选任务的阶段、用时和工具调用进度](../board-example.png)

<p align="center"><sub>示例数据。黑白高对比、无动画、内容不变不重绘；手机与 Mac 通过局域网直连，不需要云端中转，也不需要 Google 移动服务。</sub></p>

## 它解决什么问题

同时开几个 AI 编程会话时，真正消耗注意力的不是写代码，而是反复确认「现在该看哪一块」：这一轮在跑，那一轮在等你批准权限，第三轮已经写完。切窗口、翻终端、追通知，思路被切得支离破碎。

墨雀把状态挪到一块闲置的 Android 手机或墨水屏上。设备横放在键盘旁，左栏按 **待处理 → 在跑 → 等你** 排好，右栏显示当前阶段、用时、工具调用和 Markdown 回复。不用切窗口，也不用一直盯着通知中心；点 Mac 通知，直接回到发出提醒的会话。

墨水屏常亮不刺眼、功耗低，适合长期放在桌角；但它刷新慢、容易残影，普通网页直接搬上去会闪、会糊。墨雀因此没有照搬普通页面，而是单独做了黑白高对比、无动画和不重绘的布局。

适合这些场景：

- 同时跑多个 Claude Code、Codex、DSH、pi 或 OMP 会话；
- 手边有一台闲置 Android 手机，或一块墨水屏设备；
- 希望状态牌长期亮在桌角，又不想多一块刺眼的屏幕；
- 希望代码和回复只留在自己的局域网里。

## 它怎么工作

墨雀由两部分组成：Mac 后台服务读取本机 AI 工具的会话记录并提供看板，Android 设备（手机或墨水屏）负责显示和提醒。两者通过局域网直连，不经过云端。

![墨雀工作方式：Android 看板通过局域网连接 Mac 后台服务，后台服务只读采集 Claude Code、Codex、DSH、pi 和 agy 的本机会话记录](../how-it-works.svg)

<p align="center"><sub>只读采集 · 局域网直连 · 不需要云端中转</sub></p>

## 为墨水屏优化

从布局、刷新到翻页，都按墨水屏的习惯设计；普通 Android 手机也能用，只是墨水屏把这些取舍的价值放得更大：

- **不闪屏**：数据没变化时只更新用时，不重绘列表；翻页只滚右栏，不切换会话。
- **高对比**：纯黑白、无动画、无底色；Markdown 只靠字号、粗细和留白分层；表格在窄屏上改成逐行卡片，不硬塞三列。
- **常亮但不刺眼**：前台保持常亮；运行用时随 5 秒轮询更新，不跑逐秒动画。
- **物理翻页**：音量＋/－翻页，兼容发送音量键的蓝牙旋钮；离开看板后恢复系统音量。
- **不丢阅读位置**：列表重排时跟随当前会话，读到一半不会被新内容顶回开头。
- **低功耗**：墨水屏本身不发光；后台轮询默认 20 秒，可调 5–120 秒，按需平衡及时性和耗电。

## 核心功能

### 一眼看到谁在等你

![看板示意：待处理会话排在最前，右栏显示当前阶段和待选择的问题](../board-attention.png)

<p align="center"><sub>待处理状态 · 示例数据</sub></p>

Agent 明确要求选择、确认或输入时，会话跳到最前面，手机单独提醒。同一请求不会随轮询反复响，回答后自动撤下；**选择仍在原会话完成**，墨雀不会替你点确认。

### 进度来自真实记录，不靠猜

![进度示意：右栏显示当前阶段、开始时间、已用时、工具调用次数和正在运行的子任务](../board-progress.png)

<p align="center"><sub>运行中状态 · 示例数据</sub></p>

右栏显示当前阶段、开始时间、已用时，以及能从工具记录确认的调用次数和子任务。没有足够信息时只显示已知状态，不会把上一轮回答当成新进度。看板每 5 秒刷新，重排时跟随当前选中的会话，读到一半不会被新内容顶回开头。

### 回复直接在手机上看

![阅读示意：右栏渲染 Markdown 标题、代码块和表格，正文可以滚动](../board-reader.png)

<p align="center"><sub>Markdown 阅读 · 示例数据</sub></p>

支持 Markdown、代码块、列表和表格，正文可滚动。新一轮还没写出回复时，旧正文会标为「上次回复」；有结构化回复时，原始终端画面默认收起，需要时再展开。

### 点通知，回到原会话

- **Mac 通知**：点一下回到发出提醒的 VS Code 终端、Codex 对话、DSH 会话或系统终端标签页。
- **手机通知**：点一下定位到对应看板会话，不会自动发送消息或批准操作。

定位按会话身份和进程信息匹配，不靠标题或窗口顺序猜测；找不到唯一目标时不会乱跳。完成、失败和待处理三类提醒相互独立，按会话和回合去重。

### 数据不出局域网

手机和 Mac 直连，不需要云端中转、Google 移动服务或 USB 常连。查看看板不会修改会话。[宿主接入管理](../../macos/README.md#宿主接入与更新保护)只在 Mac 本机开放，安装或修复指定接入需要本机明确确认。回复通过宿主接口发送，不模拟按键。

## 支持的工具

| 工具 | 手机看板与提醒 | 点击 Mac 通知 |
| --- | --- | --- |
| **Claude Code CLI** | 当前会话、回复、工具调用和子任务；识别选择与权限确认 | 配置 [Claude Hook](../../macos/README.md#claude-code-cli本地-vs-code) 和 [VS Code 扩展](../../tools/vscode/README.md)，定位本地集成终端 |
| **Codex 桌面版** | 共享 App Server 中正在运行或等待输入的本地用户会话（`status.type = active`），以及近 30 分钟有真实回合活动的会话；仅在内存中加载但已空闲的历史线程、子任务和归档不显示 | 通过 `codex://` 打开原对话，不需要插件 |
| **DeepSeek Harness（DSH）** | 近 10 分钟有实际回合活动的会话；识别提问和审批。只打开、恢复或改名不会重新计时 | 安装 [DSH 插件](../../tools/dsh/README.md)，按会话 ID 定位，不靠标题猜测 |
| **pi CLI** | [pi 扩展](../../tools/README.md#pi-cli)提供回合状态、工具进度、回复和待输入提醒 | pi 扩展配合 VS Code 扩展，回到原终端 |
| **OMP（Oh My Pi）** | [OMP 扩展](../../tools/omp/README.md)报告交互主会话的回合、工具进度、最终回复、审批、内置 `ask` 表单和计划审阅等待；后台任务、自动重试、压缩续跑不提前报完成 | OMP 扩展配合 VS Code 扩展，或按 TTY 定位系统「终端」，回到原终端 |
| **Antigravity CLI（`agy`）** | 只读当前终端绑定的本机会话；显示进度、最终回复和确认的失败 | VS Code 用扩展；系统「终端」按 TTY 定位，首次可能需要自动化权限。无需 AGY 插件 |
| **Codex CLI、未安装扩展的 `pi`** | 仅显示进程和可读取的 tmux 画面；「运行中」不代表正在生成回复 | 不提供可靠的回合完成提醒或定位 |

墨雀只读观察 `agy`，不会启动它、代发消息或修改它的配置；Antigravity 桌面版暂不支持。不同工具的等待信号不同，普通问句、空闲或等待后台任务不会自动算作「需要你选择」。具体识别条件见[运行进度和手机待处理提醒](../../macos/README.md#运行进度和手机待处理提醒)。

## 配套插件

墨雀为几个主要工具单独开发了插件和 Hook，用来补上通用通知做不到的状态识别和准确定位。**按需安装，不必全装。**

| 插件 / 集成 | 作用 | 什么时候需要 |
| --- | --- | --- |
| **VS Code 扩展** `inkfinch.terminal-focus` | 点 Mac 通知，定位到对应的 VS Code 集成终端，不按窗口顺序猜 | 用 Claude Code CLI、pi 或 agy，并希望从通知回到原终端 |
| **Claude Code Hook** | 把回合完成、失败和通知事件交给 Mac 端的墨雀 | 用 Claude Code CLI，需要桌面提醒和更准确的终端定位 |
| **pi 扩展** `inkfinch.ts` | 上报回合状态、工具进度、回复和待输入提醒 | 用 pi CLI，想在手机看板看到真实状态和 Markdown 正文 |
| **OMP 扩展** `omp/inkfinch.ts` | 上报 OMP 主会话的回合、工具、回复、审批/表单/计划审阅等待，支持完成提醒和受保护的语音回复 | 用 OMP CLI 19.7.0，想在手机看板看到真实状态和 Markdown 正文 |
| **DSH 桌面版插件** `dsh-inkfinch` | 点通知按会话 ID 打开原对话，同名会话也不会混 | 用 DeepSeek Harness 桌面版，并希望从通知回到原会话 |

这些插件都在本仓库的 [`tools/`](../../tools/README.md) 下维护，安装方式、版本要求和卸载步骤见[插件说明](../../tools/README.md)。只在手机看 Claude Code、Codex 桌面版、DSH 或 AGY，不需要安装插件；Codex 桌面版靠 `codex://` 跳转，系统「终端」里的 `agy` 按 TTY 定位。**pi 和 OMP 是例外：必须安装各自的扩展才能获得真实回合状态；OMP 只有扩展登记了交互主会话后才会出现在看板。**

## 语音回复

手机与 Mac 只需配对一次。看板、后台通知、录音转写和原会话回复共用 HTTPS 连接。可以在手机上录音、核稿，点「发送」回复 Claude Code、pi、OMP、DSH 或 Codex 桌面会话。OMP 与 pi 需要各自的扩展，DSH 需要 0.2.2 插件，Codex 桌面版需要使用共享 App Server。默认使用 Mac 本机的 Qwen3-ASR，选择 DeepSeek 并单独同意后才会将录音发送至云端计费。[Mac 配置](../../macos/README.md#语音回复) · [Android 操作](../../android/README.md#语音回复)

## 快速开始

**你需要**：一台 macOS 13+ 的 Mac 和一部 Android 10+ 手机或墨水屏设备，连接同一个可信局域网。Apple Silicon 可直接使用 Mac 应用；Intel Mac 需要从源码构建。日常使用不需要 USB。

**只想先在手机上看状态**：完成第 1、2 步即可；第 3 步是按需的 Mac 通知和插件。

### 1. 在 Mac 上启动后台服务

这一步只需要做一次。后台服务负责读取本机 AI 工具的会话记录、提供手机看板和完成配对。

**方式 A：Mac 应用（推荐，Apple Silicon + macOS 13+）**

1. 从 [GitHub Releases](https://github.com/maliaosaide/InkFinch/releases/tag/v0.9.4) 下载并解压 `InkFinch-macOS-arm64.zip`，或在项目根目录运行 `bash scripts/build-mac-app.sh` 使用 `build/macos/InkFinch.app`。
2. 把 `InkFinch.app` 放进 `~/Applications/`。后面的命令都按这个位置写；放到 `/Applications/` 也能用，但路径要相应替换。
3. 打开 `InkFinch.app`。如果 macOS 提示无法验证开发者，按[常见问题](#常见问题)处理，不要关闭系统安全检查。
4. 进入主窗口的「维护」，安装后台服务。首次安装会联网创建 Python 环境，通常需要几分钟。
5. 如果提示缺少 Python 3.12，先在终端运行：

    ```bash
    brew install uv
    uv python install 3.12
    ```

装完后，`curl -fsS http://127.0.0.1:8099/healthz` 返回 `ok` 就说明服务已经启动。服务离线时仍可在 Mac 应用的「维护」检查状态或重新启动。

**方式 B：只装后台服务（Intel Mac 或不想用 App）**

1. 使用与 Android 客户端相同版本的项目源码。
2. 在解压后的项目根目录运行：

    ```bash
    bash scripts/install-server.sh
    ```

服务会安装到 `~/.local/share/inkfinch/`，由用户级 `launchd` 管理并开机自启。安装脚本优先使用 `~/.local/bin/python3.12`；没有的话先按上面的 `brew install uv && uv python install 3.12` 安装。

两种方式使用同一套后台服务，不需要重复安装。**方式 B 不包含 Mac 应用，因此没有 Mac 桌面通知；需要通知时请用方式 A。** 读取 DSH 本地记录还需要 `zstd`，查看 tmux 窗格需要 `tmux`，按需安装：

```bash
brew install zstd   # DSH 本地记录
brew install tmux   # tmux 窗格
```

### 2. 安装 Android App 并配对

1. 从 [GitHub Releases](https://github.com/maliaosaide/InkFinch/releases/tag/v0.9.4) 下载正式签名的 `InkFinch-0.9.4.apk`，或在项目根目录运行 `bash scripts/build-apk.sh` 后，将生成的 `android/app/build/outputs/apk/InkFinch.apk` 传到设备。自行构建设备包需要按[Android 文档](../../android/README.md#从源码构建)在本机配置正式签名。
2. 用文件管理器打开 APK 安装。Android 可能提示「允许来自此来源的应用」，按系统提示允许本次安装。正式版使用项目的发布签名；如果设备上还装着旧版测试签名客户端，请先卸载一次再安装正式版。
3. 在 Mac 应用的「手机与设备」发起配对。窗口会显示局域网地址、证书指纹和六位配对码。只装后台时，在 Mac 终端运行以下命令。

    ```bash
    cd ~/.local/share/inkfinch
    ./venv/bin/python -m app.main --pair
    ```

4. 手机点「扫描局域网」，选「连接」。核对两端证书指纹一致，输入六位码并点「配对」。配对码 5 分钟内有效，只能使用一次。
5. 进入看板后允许通知权限。如果有正在运行的会话，左栏会开始出现条目。

扫描不到 Mac 时，可以直接填写 Mac 的局域网 IP。请确认两台设备在同一局域网，防火墙放行 TCP `8100`。自动发现使用 UDP `9999`。

### 3. 按需安装插件和开启桌面通知

这一步需要 Mac 应用（方式 A）；只用后台服务时没有 Mac 通知，可以跳过。插件也不是看板的前置条件：只在手机看 Claude Code、Codex 桌面版、DSH 或 AGY，可以不装。完整说明见[插件说明](../../tools/README.md)。

#### 3.1 VS Code 扩展（Claude Code / pi / agy 回终端）

1. 下载 [inkfinch.terminal-focus-0.0.1.vsix](https://github.com/maliaosaide/InkFinch/releases/download/v0.9.4/inkfinch.terminal-focus-0.0.1.vsix)。
2. 打开 VS Code，进入扩展面板，点右上角 `...` →「从 VSIX 安装」，选择刚下载的文件。
3. 扩展要求 VS Code `^1.150.0`；版本太老先升级 VS Code。首次从通知跳转时，VS Code 可能要求确认打开链接，允许即可。

从源码构建：

```bash
python3 scripts/build-vscode-extension.py
```

生成的 VSIX 在 `build/` 下。

#### 3.2 Claude Code Hook（完成 / 失败 / 待处理提醒）

先装好 3.1 的 VS Code 扩展。然后打开 Claude Code 的 `settings.json`（用户级 `~/.claude/settings.json`，或项目级 `.claude/settings.json`），在已有的 `hooks` 里加入下面三个事件。**合并到已有配置，不要覆盖其他 Hook。** 下面的 JSON 只展示需要新增的部分，不要整段替换你的 `settings.json`；同名事件已有数组时，把新对象追加进去。

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3 -I -B \"$HOME/Applications/InkFinch.app/Contents/Resources/server\" --claude-hook"
          }
        ]
      }
    ],
    "StopFailure": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3 -I -B \"$HOME/Applications/InkFinch.app/Contents/Resources/server\" --claude-hook"
          }
        ]
      }
    ],
    "Notification": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3 -I -B \"$HOME/Applications/InkFinch.app/Contents/Resources/server\" --claude-hook"
          }
        ]
      }
    ]
  }
}
```

如果 `InkFinch.app` 不在 `~/Applications/`，把命令里的路径改成实际位置。保存后新开一个 Claude Code 会话生效。验证：让两个终端分别完成任务，按相反顺序点击通知，应该各自回到对应终端。

#### 3.3 pi 扩展（回合状态 / 正文 / 待输入提醒）

1. 使用本版仓库中的 `tools/pi/inkfinch.ts`。
2. 把文件放进 pi 的扩展目录（下面按文件在 `~/Downloads` 为例）：

    ```bash
    mkdir -p ~/.pi/agent/extensions
    cp ~/Downloads/inkfinch.ts ~/.pi/agent/extensions/
    ```

3. 在 pi 里执行 `/reload`，或重启 pi。适配 pi 1.5.0；不要复制测试文件。
4. 想从 Mac 通知回到 pi 所在的 VS Code 终端，再装 3.1 的 VS Code 扩展。

#### 3.4 DSH 桌面版插件（按会话 ID 回原对话）

需要 Node.js。

1. 使用本版插件包里的 `dsh-inkfinch/` 或仓库中的 `tools/dsh/`。
2. 先启动一次 DeepSeek Harness，再用 `⌘Q` 完全退出。
3. 解压后进入目录并安装：

    ```bash
    cd dsh-inkfinch
    node install.mjs
    ```

4. 重新打开 DSH 和墨雀。插件只为桌面版 `desktop` 配置安装，不需要 VS Code 扩展或 pi 扩展。读取 DSH 本地记录需要 `zstd`（`brew install zstd`）。

#### 3.5 开启 macOS 通知

安装完需要的插件后，在墨雀「设置」中打开系统通知设置，在系统设置中允许墨雀通知。完成、失败和待处理提醒才会出现在 Mac 上。

**装好后确认**：`curl -fsS http://127.0.0.1:8099/healthz` 返回 `ok`；手机看板能看到本机会话；如果装了通知插件，跑完一个任务后 Mac 应收到通知，点击能回到原会话。

关闭主窗口后 Dock 图标收起，菜单栏图标保留；点菜单栏里的「设置…」可以重开并进入设置页。关闭主窗口不会停止通知。退出 Mac 应用只会停止 Mac 通知；**停止后台服务**才会让设备离线。

## 注意事项

下面几项会直接影响提醒是否及时、以及看板会显示什么，使用前请确认：

- **轮询节奏**：手机后台默认每 20 秒检查一次，可在 Mac 看板的「设置」中调到 5–120 秒。设为 5 秒更及时，也更耗电。手机重启后，打开一次墨雀恢复监控。
- **提醒不补发**：两次轮询之间已经解决的问题不会补发；首次轮询也不补发历史完成记录。同一会话连跑多轮时，只追踪最新一轮。
- **锁屏可见**：手机和 Mac 的通知都可能出现在锁屏上。看板能显示项目路径、代码、回复和部分终端输出。
- **局域网安全**　手机固定信任配对时核对的 Mac 证书。证书变更时请重新核对并配对。本机控制台只监听 `127.0.0.1:8099`。

## 常见问题

**手机扫描不到 Mac？**<br>
扫描不到 Mac 时，可以直接填写 Mac 的局域网 IP。请确认两台设备在同一局域网，防火墙放行 TCP `8100`。自动发现使用 UDP `9999`。

**为什么 Codex CLI 和未安装扩展的 pi 没有完成提醒？**<br>
这两种情况只能看到进程和可读取的 tmux 画面，「运行中」也不代表正在生成回复。需要可靠的回合状态、正文和待处理提醒时，安装对应的[插件](../../tools/README.md)。

**系统提示无法打开 InkFinch.app？**<br>
发布版只提供 Apple Silicon 包，使用本地临时签名、未经公证。请从源码构建，不要关闭系统安全检查。

**墨雀会替我发消息或点确认吗？**<br>
手机只在你核对草稿并点「发送」后提交回复。权限确认、选择等操作仍在原会话完成。

## 开发与校验

各端的构建、安装和测试命令都在对应文档里，这里只做索引：

- [Android 客户端](../../android/README.md)：构建 APK、安装、通知和音量键测试。
- [Mac App](../../macos/README.md)：Mac 应用构建、后台服务、通知定位与限制。
- [插件总览](../../tools/README.md)：VS Code、pi、OMP、DSH 的安装选择和版本要求。
- [VS Code 扩展](../../tools/vscode/README.md)：终端定位协议、安装与卸载。
- [DSH 桌面版插件](../../tools/dsh/README.md)：安装、备份与卸载。
- [pi 扩展](../../tools/README.md#pi-cli)：文件位置、`/reload` 和兼容版本。
- [发布附件及 SHA-256 校验文件](https://github.com/maliaosaide/InkFinch/releases/tag/v0.9.4)：APK、macOS App 和插件。

## 友情链接

[LINUX DO](https://linux.do/)

## 许可证

本项目采用 [AGPL-3.0](../../LICENSE) 许可证。
