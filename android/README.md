# 墨雀 Android 客户端

**Android 10+，当前版本 0.5.1。** 安装 [InkFinch-debug.apk](https://github.com/maliaosaide/InkFinch/releases/download/v0.5.1/InkFinch-debug.apk) 后，按[快速开始](../README.md#快速开始)连接 Mac。看板由 Mac 提供，手机用 WebView 显示，后台服务单独轮询。无需 Google 移动服务或 USB 常连。

## 日常使用

- 横屏时，左栏按「待处理 → 在跑 → 等你」排序。点左栏读回复，列表重排不会换掉正在读的会话。阅读到一半时保留正文，回到顶部或重新点选会话查看更新。
- 右栏上方是进度，下方是可滚动的 Markdown 正文。新一轮开始后，保留的旧正文会标为「上次回复」。Claude Code、Codex 桌面版和 pi 的 Markdown 正文上限为 32,000 字符。有结构化回复时，原始终端画面默认折叠，不会代替正文。
- 看板在前台时保持常亮。音量＋向下翻，音量－向上翻，支持发送这两个键的蓝牙旋钮。只翻右栏正文，不切换会话；离开看板后恢复系统音量控制。
- 允许通知后，回合完成、失败和需要操作会分别提醒。点通知进入对应的看板会话，**不会自动发送消息或批准操作**。待处理请求在回答或关闭会话后，于下次成功轮询时撤下。
- 前台每 5 秒刷新；后台通知在「设置」中可调为 5–120 秒。没有提醒时先检查通知权限、后台运行限制，以及手机能否连到 Mac。设备重启后请打开一次 App。
- Mac 地址改变时，在「设置」里重新连接并完成配对。取消配对流程不会将原凭据交给新地址。只在可信网络使用，避免在锁屏展示敏感回复。

## 从源码构建

需要 JDK 21、Gradle 8.9、Android SDK Platform 34、Build-Tools 34.0.0 和 Platform-Tools。项目使用本地 Gradle，无需把 SDK、签名密钥或 `local.properties` 提交到仓库。以下命令在仓库根目录执行，按实际位置调整路径。

```bash
export INKFINCH_JAVA_HOME="$(/usr/libexec/java_home -v 21)"
export GRADLE="$HOME/.local/gradle-8.9/bin/gradle"
export ANDROID_HOME="$HOME/Library/Android/sdk"
bash scripts/build-apk.sh
```

输出：`android/app/build/outputs/apk/InkFinch-debug.apk`。如果 `android/local.properties` 已存在，确认 `sdk.dir` 和 `ANDROID_HOME` 指向同一个 SDK。

```bash
# 通知状态与去重
JAVA_HOME="$INKFINCH_JAVA_HOME" "$GRADLE" -p android :app:testDebugUnitTest
# 音量键翻页和看板定位
node --test android/app/src/test/js/*.test.js server/tests/board.test.js
# 可选：已在手机上允许 USB 调试后覆盖安装
"$ANDROID_HOME/platform-tools/adb" install -r android/app/build/outputs/apk/InkFinch-debug.apk
```

覆盖安装要求新旧 APK 的签名匹配。自己构建的 Debug 包通常与 GitHub 附件使用不同的证书。签名不匹配时，不要为强行升级直接卸载旧版，卸载会清除本机配对信息。
