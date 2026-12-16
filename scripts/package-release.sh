#!/bin/bash
# 将本机已编译并校验的正式 APK、Mac App 和插件整理成 GitHub Release 附件。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(sed -n 's/^VERSION = "\([^"]*\)"/\1/p' "$ROOT/server/app/config.py")"
OUT="${1:-$ROOT/build/releases/v$VERSION}"
APK="$ROOT/android/app/build/outputs/apk/InkFinch.apk"
APP="$ROOT/build/macos/InkFinch.app"
[ -n "$VERSION" ]
[ -f "$APK" ] || { printf '缺少正式 APK：%s，请先运行 bash scripts/build-apk.sh\n' "$APK" >&2; exit 1; }
[ -d "$APP" ] || { printf '缺少 Mac App：%s，请先运行 bash scripts/build-mac-app.sh\n' "$APP" >&2; exit 1; }
if [ -e "$OUT" ]; then
  printf '发布目录已存在，未覆盖：%s\n' "$OUT" >&2
  exit 1
fi
mkdir -p "$OUT"

cp "$APK" "$OUT/InkFinch-$VERSION.apk"
python3 "$ROOT/scripts/build-vscode-extension.py" --output-dir "$OUT" >/dev/null
ditto -c -k --keepParent --sequesterRsrc "$APP" "$OUT/InkFinch-macOS-arm64.zip"
python3 - "$ROOT" "$OUT" <<'PY'
from pathlib import Path
import json, sys
from zipfile import ZipFile, ZIP_DEFLATED
root, out = map(Path, sys.argv[1:])
tools = root / 'tools'
with ZipFile(out / 'InkFinch-plugins.zip', 'w', ZIP_DEFLATED) as archive:
    for path in sorted((tools / 'claude').rglob('*')):
        if path.is_file() and '__pycache__' not in path.parts:
            archive.write(path, 'claude/' + path.relative_to(tools / 'claude').as_posix())
    archive.write(tools / 'pi/inkfinch.ts', 'pi/inkfinch.ts')
    archive.write(tools / 'omp/inkfinch.ts', 'omp/inkfinch.ts')
    dsh = tools / 'dsh'
    package = json.loads((dsh / 'package.json').read_text(encoding='utf-8'))
    for name in ['package.json', 'install.mjs', 'README.md', *package['files']]:
        archive.write(dsh / name, 'dsh-inkfinch/' + name)
    archive.write(root / 'LICENSE', 'LICENSE')
PY

(
  cd "$OUT"
  shasum -a 256 "InkFinch-$VERSION.apk" InkFinch-macOS-arm64.zip InkFinch-plugins.zip \
    inkfinch.terminal-focus-0.0.1.vsix > SHA256SUMS
)
printf 'Release assets: %s\n' "$OUT"
cat "$OUT/SHA256SUMS"
