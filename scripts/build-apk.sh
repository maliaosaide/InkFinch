#!/bin/bash
# 在本机构建并签名正式 Android 客户端。签名材料只从仓库外或 gitignore 的本地文件读取。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SIGNING="${INKFINCH_KEYSTORE_PROPERTIES:-$HOME/.config/inkfinch/android-release.properties}"
if [ ! -f "$SIGNING" ]; then
  printf '缺少正式签名配置：%s\n请按 android/README.md 准备本机签名文件，或设置 INKFINCH_KEYSTORE_PROPERTIES。\n' "$SIGNING" >&2
  exit 1
fi
SIGNING="$(cd "$(dirname "$SIGNING")" && pwd)/$(basename "$SIGNING")"
export INKFINCH_KEYSTORE_PROPERTIES="$SIGNING"

# AGP 8.5.2 只支持 JDK 17–21。机器上可能还有更新的 JDK（25）被导出成 JAVA_HOME，
# 那样 gradle 会报 "What went wrong: 25.0.5"，所以这里固定用项目自带的 JDK 21，
# 需要换用别的 JDK 时显式给 INKFINCH_JAVA_HOME，兼容原变量名。
export JAVA_HOME="${INKFINCH_JAVA_HOME:-${AGENTDESK_JAVA_HOME:-$HOME/.local/jdk/jdk-21.0.13.1+2/Contents/Home}}"
export ANDROID_HOME="${ANDROID_HOME:-/opt/homebrew/share/android-commandlinetools}"
GRADLE="${GRADLE:-$HOME/.local/gradle-8.9/bin/gradle}"

cd "$ROOT/android"
"$GRADLE" :app:assembleRelease --no-daemon -q
OUT="$ROOT/android/app/build/outputs/apk"
cp "$OUT/release/app-release.apk" "$OUT/InkFinch.apk"
echo "APK: $OUT/InkFinch.apk"
