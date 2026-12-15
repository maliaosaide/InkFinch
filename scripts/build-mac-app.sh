#!/bin/bash
# 产物可直接在本机使用。仅构建，不注册登录项、不启动应用。
#   bash scripts/build-mac-app.sh       # 产物在 build/macos
#   bash scripts/build-mac-app.sh DIR   # 产物放在 DIR，供测试时保留 build/macos 里的旧产物
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$ROOT/build/macos}"
[ "$#" -le 1 ] || { echo "用法：$0 [输出目录]" >&2; exit 2; }
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
APP="$OUT/InkFinch.app"
# 在临时目录里从空壳构建，成功后再替换上一次的产物：旧产物里可能留有已删除的资源，
# 构建中途失败时上一次可用的 App 也还在。mv 不能把目录移到非空目录上，所以先挪走旧的。
STAGE="$(mktemp -d "$OUT/.InkFinch-build.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
APP="$STAGE/InkFinch.app"
RES="$APP/Contents/Resources"
mkdir -p "$APP/Contents/MacOS" "$RES/scripts" "$RES/console"
cp "$ROOT/macos/Info.plist" "$APP/Contents/Info.plist"
# 主窗口随应用离线加载；只打包生产脚本，不带预览数据和测试。
cp "$ROOT/macos/Console/"{index.html,styles.css,bridge.js,ui.js,views.js,app.js} "$RES/console/"
# 与源码安装共用清单、插件和内容校验。VSIX 在暂存区生成，不改动历史构建。
/usr/bin/python3 -I -B "$ROOT/server/app/release.py" "$ROOT" "$RES/server"
cp "$ROOT/scripts/"{install-server.sh,install_runtime.py,setup-asr.sh,open-codex.sh} "$RES/scripts/"
printf 'from app.mac_notify import main\nmain()\n' > "$RES/server/__main__.py"
# 控制台里的看板 iframe 以 file:// 从包内加载。沙箱框架来源是 opaque，读不到兄弟文件，
# 所以脚本与样式整体内联成一张自足页面。
/usr/bin/python3 -I -B "$ROOT/scripts/package-board.py" "$RES/server/web" "$RES/console/board"

ICONSET="$STAGE/InkFinch.iconset"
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
swift run --package-path "$ROOT/macos" --scratch-path "$OUT/swift" CheckRoutes >/dev/null
# SwiftPM 的调试映射包含构建机上的绝对路径。只清理要签名的副本，保留原构建产物。
/usr/bin/strip -S -o "$APP/Contents/MacOS/InkFinch" "$OUT/swift/release/InkFinch"
plutil -lint "$APP/Contents/Info.plist"
codesign --force --sign - "$APP"
codesign --verify --strict "$APP"
PREVIOUS="$STAGE/previous.app"
[ ! -e "$OUT/InkFinch.app" ] || mv "$OUT/InkFinch.app" "$PREVIOUS"
mv "$APP" "$OUT/InkFinch.app"
printf 'App: %s\n' "$OUT/InkFinch.app"
