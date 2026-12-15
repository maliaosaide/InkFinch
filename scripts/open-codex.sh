#!/bin/bash
# 只为这次桌面启动指定共享 App Server，不改全局环境，也不重启已有任务。
set -euo pipefail

app=/Applications/ChatGPT.app
cli="$app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
if [[ ! -x "$cli" ]]; then
  app=/Applications/Codex.app
  cli="$app/Contents/Resources/codex"
fi
[[ -x "$cli" ]] || { printf '找不到桌面版内置的 Codex CLI。\n' >&2; exit 1; }
if pgrep -u "$UID" -x "$(basename "$app" .app)" >/dev/null; then
  printf '请等当前任务结束，按 ⌘Q 完全退出 %s 后再运行。\n' "$(basename "$app")" >&2
  exit 1
fi
if [[ "${CODEX_HOME:-$HOME/.codex}" != "$HOME/.codex" || "${CODEX_APP_SERVER_FORCE_CLI:-}" == 1 ]]; then
  printf '墨雀需要默认的 ~/.codex 目录，且不能强制使用独立 CLI。\n' >&2
  exit 1
fi

socket="$HOME/.codex/app-server-control/app-server-control.sock"
"$cli" app-server daemon start
"$cli" app-server daemon version
[[ -S "$socket" && -O "$socket" ]] || { printf '找不到当前用户的 Codex 共享套接字。\n' >&2; exit 1; }
open --env "CODEX_APP_SERVER_WS_URL=ws+unix://localhost${socket}:/rpc" -a "$app"
