#!/bin/bash
# 安装 InkFinch 墨雀后端为 launchd 常驻服务。
# 注意：launchd 默认无权读取 ~/Documents（macOS 隐私保护），所以源码会被复制到
# ~/.local/share/inkfinch 再运行；项目目录仍是唯一源码，改完重跑本脚本即可。
# FastAPI + uvicorn 装在 ~/.local/share/inkfinch/venv 里，不动系统 Python。
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUNTIME="$HOME/.local/share/inkfinch"
VENV="$RUNTIME/venv"
PLIST="$HOME/Library/LaunchAgents/com.agentdesk.server.plist"

PY="$HOME/.local/bin/python3.12"
[ -x "$PY" ] || PY="/usr/bin/python3"

# ---- 1. 复制源码（后端 app/ + 静态前端 web/）
mkdir -p "$RUNTIME" "$HOME/Library/Logs"
rm -rf "$RUNTIME/app" "$RUNTIME/web"
cp -R "$ROOT/server/app" "$RUNTIME/app"
# 别把本地的 __pycache__ 带过去（可能来自不同 Python 版本）
find "$RUNTIME/app" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
cp -R "$ROOT/server/web" "$RUNTIME/web"

# ---- 2. 依赖环境（只在 requirements.txt 变化时重装）
if [ ! -x "$VENV/bin/python" ]; then
  "$PY" -m venv "$VENV"
fi
REQ_SUM="$(shasum -a 256 "$ROOT/server/requirements.txt" | cut -d' ' -f1)"
if [ "$(cat "$RUNTIME/.req" 2>/dev/null)" != "$REQ_SUM" ]; then
  "$VENV/bin/pip" install -q --upgrade pip >/dev/null 2>&1 || true
  "$VENV/bin/pip" install -q -r "$ROOT/server/requirements.txt"
  echo "$REQ_SUM" > "$RUNTIME/.req"
fi

# ---- 3. launchd
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.agentdesk.server</string>
  <key>ProgramArguments</key>
  <array><string>$VENV/bin/python</string><string>-m</string><string>app.main</string></array>
  <key>WorkingDirectory</key><string>$RUNTIME</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/agentdesk.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/agentdesk.err</string>
</dict>
</plist>
PL

launchctl bootout gui/$(id -u)/com.agentdesk.server 2>/dev/null || true
# bootout 是异步的：紧接着 bootstrap 会报 "Bootstrap failed: 5: Input/output error"
# 然后服务就悄悄停了。等旧任务真的消失再加载，并重试几次。
for _ in 1 2 3 4 5 6 7 8 9 10; do
  launchctl print gui/$(id -u)/com.agentdesk.server >/dev/null 2>&1 || break
  sleep 0.5
done
for _ in 1 2 3 4 5; do
  if launchctl bootstrap gui/$(id -u) "$PLIST" 2>/dev/null; then break; fi
  sleep 1
done
if ! launchctl print gui/$(id -u)/com.agentdesk.server >/dev/null 2>&1; then
  echo "启动失败：launchctl bootstrap 没有把服务加载起来" >&2
  exit 1
fi
echo "InkFinch 墨雀已安装并启动: com.agentdesk.server"
echo "后端: $ROOT/server/app  →  $RUNTIME/app（venv: $VENV）"
echo "前端: $ROOT/server/web  →  $RUNTIME/web"
echo "配对: cd $RUNTIME && ./venv/bin/python -m app.main --pair"
