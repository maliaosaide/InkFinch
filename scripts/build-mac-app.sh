#!/bin/bash
# 产物可直接在本机使用。仅构建，不注册登录项、不启动应用。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/build/macos"
APP="$OUT/InkFinch.app"
RES="$APP/Contents/Resources"
mkdir -p "$APP/Contents/MacOS" "$RES/server/app" "$RES/server/web" "$RES/scripts"
cp "$ROOT/macos/Info.plist" "$APP/Contents/Info.plist"
# 原生菜单、通知 Hook 和服务安装器直接共用这一份服务端源码。
cp "$ROOT/server/app/"*.py "$RES/server/app/"
cp "$ROOT/server/web/"*.{html,js,css,svg} "$RES/server/web/"
cp "$ROOT/server/requirements.txt" "$RES/server/"
cp "$ROOT/scripts/install-server.sh" "$RES/scripts/"
printf 'from app.mac_notify import main\nmain()\n' > "$RES/server/__main__.py"

ICONSET="$OUT/InkFinch.iconset"
mkdir -p "$ICONSET"
for size in 16 32 128 256 512; do
    for scale in 1 2; do
        px=$((size * scale))
        suffix=""
        if [ "$scale" = 2 ]; then suffix="@2x"; fi
        sips -s format png -z "$px" "$px" "$ROOT/server/web/inkfinch.svg" \
            --out "$ICONSET/icon_${size}x${size}${suffix}.png" >/dev/null
    done
done
iconutil -c icns "$ICONSET" -o "$RES/InkFinch.icns"
swift build --package-path "$ROOT/macos" --scratch-path "$OUT/swift" -c release
# SwiftPM 的调试映射包含构建机上的绝对路径。只清理要签名的副本，保留原构建产物。
/usr/bin/strip -S -o "$APP/Contents/MacOS/InkFinch" "$OUT/swift/release/InkFinch"
plutil -lint "$APP/Contents/Info.plist"
codesign --force --sign - "$APP"
codesign --verify --strict "$APP"
printf 'App: %s\n' "$APP"
