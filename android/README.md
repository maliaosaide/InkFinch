# 墨雀 Android 客户端

**Android 10+，当前正式版 0.8.3（versionCode 12）。** 使用本文的构建命令生成正式签名 APK，安装后和对应版本的 Mac 后台配对一次。看板、通知、转写与回复共用设备身份和 HTTPS 接口。日常使用只需局域网。

## 日常使用

- 横屏时，左栏按「待处理 → 在跑 → 等你」排序。点左栏读回复，列表重排不会换掉正在读的会话。阅读到一半时保留正文，回到顶部或重新点选会话查看更新。
- 右栏上方是进度，下方是可滚动的 Markdown 正文。新一轮开始后，保留的旧正文会标为「上次回复」。Claude Code、Codex 桌面版和 pi 的 Markdown 正文上限为 32,000 字符。有结构化回复时，原始终端画面默认折叠，不会代替正文。
- 看板在前台时保持常亮。音量＋向下翻，音量－向上翻，支持发送这两个键的蓝牙旋钮。只翻右栏正文，不切换会话；离开看板后恢复系统音量控制。
- 允许通知后，回合完成、失败和需要操作会分别提醒。点通知进入对应的看板会话，**不会自动发送消息或批准操作**。待处理请求在回答或关闭会话后，于下次成功轮询时撤下。
- 前台用长轮询接收变化，后台通知在 Mac 应用的「设置」中可调为 5–120 秒。没有提醒时先检查通知权限、后台运行限制，以及手机能否连到 Mac。设备重启后请打开一次 App。
- Mac 换 IP 后，在「设置 → 更改地址或重新配对」扫描或填写新地址，再点「连接」。证书一致且原授权有效时会恢复连接。只在可信网络使用，避免在锁屏展示敏感回复。

## 语音回复

在 Mac 上打开墨雀，进入「手机与设备」发起配对。手机上扫描局域网，点「连接」。核对两端显示的证书指纹一致，再输入一次性六位码。之后可以从看板录音、核稿、发回原会话。

- **回复桌面会话**　DSH 需要[新版插件](../tools/dsh/README.md)，Codex 需要[共享 App Server](../macos/README.md#codex-桌面版语音回复)。目标会话已经在桌面端打开并处于空闲状态时，选中手机看板中的对应行即可看到麦克风。
- **连接**　手机通过 HTTPS 8100 连接 Mac。首次核对的是证书 SHA-256 的前 16 位十六进制字符，后续按整张证书校验。证书变化时停止传输并要求重新配对。
- **授权**　设备密钥保存在 Android Keystore，私钥不可导出。会话授权只在内存里，过期后自动重新换取。
- **识别引擎**　Mac 用本地引擎时，录音只在 Mac 上处理，首次录音只需允许麦克风。Mac 选择 DeepSeek 时，录音会转给它在云端的识别服务，需要单独同意一次，同意后记到重新配对、撤销或在设置里关闭为止。两种引擎下的录音都只识别成草稿，发送前需要你确认。
- **关闭**　在「设置 → 解除配对」断开这台手机的连接。Mac 上的设备记录需要在 Mac 本机撤销。

安全看板的页面在构建时从 `server/web` 打包进 APK，只加载 App 自带的文件，不从网络加载界面。看板界面有更新时需要同步发布新的 APK。

## 从源码构建

需要 JDK 21、Gradle 8.9、Android SDK Platform 34、Build-Tools 34.0.0 和 Platform-Tools。项目只在本机编译并签名，不使用云端构建。SDK、签名密钥和 `local.properties` 都不进仓库。以下命令在仓库根目录执行，按实际位置调整路径。

正式包使用 Gradle 的 `release` 构建，由本机保存的发布密钥签名，不包含调试标记。签名配置默认读取 `~/.config/inkfinch/android-release.properties`，也可以用 `INKFINCH_KEYSTORE_PROPERTIES` 指向其他仓库外文件。文件格式如下，路径、口令和别名按实际填写：

```properties
storeFile=/absolute/path/to/inkfinch-release.p12
storePassword=…
keyAlias=inkfinch-release
keyPassword=…
```

`storeFile` 指向用 `keytool` 生成并由维护者妥善备份的 PKCS#12 或 JKS 私钥；不要提交密钥、签名属性文件或把口令写进脚本。项目目录下的 `android/keystore.properties` 也已被忽略，可作为个人本地配置路径。

```bash
export INKFINCH_JAVA_HOME="$(/usr/libexec/java_home -v 21)"
export GRADLE="$HOME/.local/gradle-8.9/bin/gradle"
export ANDROID_HOME="/opt/homebrew/share/android-commandlinetools"
export INKFINCH_KEYSTORE_PROPERTIES="$HOME/.config/inkfinch/android-release.properties"
bash scripts/build-apk.sh
```

输出：`android/app/build/outputs/apk/InkFinch.apk`。如果 `android/local.properties` 已存在，确认 `sdk.dir` 和 `ANDROID_HOME` 指向同一个 SDK。

```bash
# 通知状态与去重（在 release 变体上运行）
JAVA_HOME="$INKFINCH_JAVA_HOME" GRADLE_USER_HOME="$HOME/.gradle" "$GRADLE" -p android :app:testReleaseUnitTest
# 音量键翻页和看板定位
node --test android/app/src/test/js/*.test.js server/tests/board.test.js
# 打包进 APK 的看板必须与 server/web 一致
for f in index.html board.js reply.js app.css inkfinch.svg; do cmp -s "server/web/$f" <(unzip -p android/app/build/outputs/apk/InkFinch.apk "assets/$f") && echo "same $f" || echo "DIFF $f"; done
# 可选：已在手机上允许 USB 调试后覆盖安装
"$ANDROID_HOME/platform-tools/adb" install -r android/app/build/outputs/apk/InkFinch.apk
```

覆盖安装要求新旧 APK 使用同一张发布证书。早期测试签名的客户端与正式版证书不同，首次切换到正式版需要先卸载旧客户端，代价是清除本机配对信息并重新配对；此后的正式版本使用同一把发布密钥即可直接覆盖升级。务必单独备份发布密钥与口令，丢失后无法再为已安装用户签发可覆盖升级的正式包。
