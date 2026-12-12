#!/bin/bash
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# AGP 8.5.2 只支持 JDK 17–21。机器上可能还有更新的 JDK（25）被导出成 JAVA_HOME，
# 那样 gradle 会报 "What went wrong: 25.0.5"，所以这里固定用项目自带的 JDK 21，
# 需要换用别的 JDK 时显式给 INKFINCH_JAVA_HOME，兼容原变量名。
export JAVA_HOME="${INKFINCH_JAVA_HOME:-${AGENTDESK_JAVA_HOME:-$HOME/.local/jdk/jdk-21.0.13.1+2/Contents/Home}}"
export ANDROID_HOME="${ANDROID_HOME:-/opt/homebrew/share/android-commandlinetools}"
GRADLE="${GRADLE:-$HOME/.local/gradle-8.9/bin/gradle}"
cd "$ROOT/android"
"$GRADLE" :app:assembleDebug --no-daemon -q
OUT="$ROOT/android/app/build/outputs/apk"
cp "$OUT/debug/app-debug.apk" "$OUT/InkFinch-debug.apk"
echo "APK: $OUT/InkFinch-debug.apk"
