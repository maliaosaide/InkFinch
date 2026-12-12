<img src="server/web/inkfinch.svg" width="88" height="88" align="right" alt="">

# InkFinch 墨雀

**把墨水屏手机变成 AI 编程的第二块屏。**

一个终端在改代码，另一个在跑测试，还有一个已经写完了，正等你看结果。把手机横放在键盘旁，抬眼就能看到 **「2 在跑 · 1 等你」**，不用来回切换窗口。

墨雀把 Mac 上的多个 AI 编程会话汇集到一块黑白看板。坐在桌前，点开任意一条看进度；离开电脑，手机检测到一轮任务结束时，会发出系统通知。

**Mac + Android · 局域网直连 · 无需云端中转 · 无需 Google 移动服务**

## 一眼看进度，点开看细节

- **多会话并排看。** 左栏列出工具、项目和状态。同一个目录开了几个 Claude Code 会话，可以靠开场白区分。列表重新排序时，右栏仍留在你选中的终端。
- **直接读结果。** 右栏按 Markdown 排版显示最近的回复，代码块、列表和表格都能在手机上阅读。使用 tmux 时，还能看到终端最近几行输出。
- **跑完了，手机提醒。** App 在后台检查状态，从「运行中」变为「等你」时发出通知。点一下通知，就能回到看板。
- **为墨水屏设计。** 黑白高对比、横屏双栏、无动画。内容没变就不重绘列表，更新时保留阅读位置。适合海信 A10 这样的墨水屏手机。

## 支持哪些工具？

| 工具 | 看板上能看到什么 |
| --- | --- |
| Claude Code | 独立会话、运行状态、最近回复、尚未返回的工具调用和近期子任务 |
| DSH 桌面端 | 最近 10 分钟有更新的会话、标题、回合状态、最近回复和错误提示 |
| Codex、`agy`、OpenCode、Gemini CLI、Kimi CLI | 识别对应的命令行进程；在可读取的 tmux 窗格中还能查看终端画面 |

## 快速开始

准备一台运行 Agent 的 **Mac** 和一部 **Android 10 或更高版本**的手机，连接到同一个可信局域网。以下命令在 Mac 上的项目根目录执行。

### 1. 在 Mac 上部署服务

推荐使用 Python 3.12。以 Homebrew 和 uv 为例，如果已有 `~/.local/bin/python3.12`，直接执行最后一行即可。

```bash
brew install uv
uv python install 3.12
bash scripts/install-server.sh
```

[安装脚本](scripts/install-server.sh) 会在 `~/.local/share/inkfinch/` 建立独立运行环境，安装依赖，并通过 macOS 的 `launchd` 在登录后自动启动服务。终端窗口可以关闭。

等几秒后，运行以下命令，返回 `ok` 就说明服务已启动：

```bash
curl -fsS http://127.0.0.1:8099/healthz
```

需要终端画面时，在 Mac 上安装 `tmux`，并在 tmux 窗格里运行 Agent。读取 DSH 会话需要 `zstd`。两者都可以用 Homebrew 安装。

### 2. 在 Android 手机上安装 App

用手机下载 [InkFinch-debug.apk](https://github.com/maliaosaide/InkFinch/releases/latest/download/InkFinch-debug.apk)（本地编译，使用 Debug 签名），在文件管理器中点开安装即可。日常使用通过局域网连接，不需要插着 USB 线。

<details>
<summary>从源码构建 APK，或用 USB 调试安装</summary>

准备 JDK 21、Gradle 8.9 和 Android SDK。在 Android Studio 的 SDK Manager 中安装 **Android SDK Platform 34**、**Build-Tools 34.0.0** 和 **Platform-Tools**。

[构建脚本](scripts/build-apk.sh) 支持指定工具路径。下面以系统已注册的 JDK 21、解压在 `~/.local/` 的 Gradle 和 Android Studio 默认 SDK 目录为例。请按实际位置调整，并确保 `android/local.properties` 里的 `sdk.dir` 与 `ANDROID_HOME` 指向同一个 SDK 绝对路径。

```bash
export INKFINCH_JAVA_HOME="$(/usr/libexec/java_home -v 21)"
export GRADLE="$HOME/.local/gradle-8.9/bin/gradle"
export ANDROID_HOME="$HOME/Library/Android/sdk"
bash scripts/build-apk.sh
```

生成的安装包位于 `android/app/build/outputs/apk/InkFinch-debug.apk`。

如果使用 USB 安装，在手机上开启 USB 调试，连接 Mac 并允许调试授权，然后执行：

```bash
"$ANDROID_HOME/platform-tools/adb" install -r android/app/build/outputs/apk/InkFinch-debug.apk
```

</details>

### 3. 用六位码配对

在 Mac 上运行：

```bash
cd ~/.local/share/inkfinch
./venv/bin/python -m app.main --pair
```

1. 打开手机上的 **墨雀**（非中文系统显示 **InkFinch**），点击 **扫描局域网**。
2. 确认找到的是你的 Mac，输入终端显示的六位配对码，点击 **配对**。配对码在 5 分钟内有效。
3. 进入看板后，允许 App 发送通知。

现在，像平时一样在 Mac 上启动 Claude Code。手机看板会自动列出新终端。试着在同一个项目里打开两个会话，分别交给它们不同的任务，点开任意一条就能查看各自的进度。

## 使用提示

- **扫描不到 Mac？** 在 Mac 的「系统设置 → 网络」中查看局域网 IP，在手机上手动填写 `http://<Mac 的局域网 IP>:8099`。默认连接使用 TCP `8099`，自动发现使用 UDP `9999`。
- **想更快收到提醒？** 看板每 5 秒检查一次更新。后台通知的检查间隔可以在右上角「设置」中调为 5–120 秒。间隔越短，越不容易错过短回合，也越耗电。手机重启后，打开一次 App 即可恢复监控。
- **只在可信网络中使用。** 看板通过 HTTP 传输，可能包含代码和终端输出。请勿将服务端口暴露到公网，也不要分享带有访问凭据的看板链接。
