"""Codex 桌面版共享 App Server 的登录项：按需只读检查，用户在本机控制台授权后修复。

管理的只有墨雀自己的用户登录项 com.inkfinch.codex-shared，内容与真机验证过的
~/Library/LaunchAgents/com.inkfinch.codex-shared.plist 逐字一致：登录时复用或启动
受管守护进程（codex app-server daemon version / start），核对当前用户的默认 Unix
套接字，再用 launchctl setenv 为之后启动的 GUI 应用同时设置
CODEX_APP_SERVER_USE_LOCAL_DAEMON=1 和明确的 CODEX_APP_SERVER_WS_URL。只设标志不够：
桌面版带启动配置时仍会走 stdio。

status() 只读：注册的登录项、launchd 环境、CLI 与守护进程版本、套接字。
apply() 只走固定命令：备份并写入自己的 plist、bootstrap / kickstart / bootout 自己的
标签、等待并复核。不碰其他登录项和环境变量，不重启桌面版、不停止任务，不运行
daemon update / restart / stop，不连接套接字，不发起 initialize。
桌面版当前走 stdio 还是 WebSocket 由回复 worker 核对，这里不重复探测。
守护进程与桌面内置 CLI 版本不同只作提示：两版都已验证可用，墨雀从不更新守护进程。
"""

import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

from . import config

ID = "codex"
NAME = "Codex 桌面版"
LABEL = "com.inkfinch.codex-shared"
LAUNCHCTL = "/bin/launchctl"
SH = "/bin/sh"
WS_URL_VAR = "CODEX_APP_SERVER_WS_URL"
FLAG = "CODEX_APP_SERVER_USE_LOCAL_DAEMON"
# 这些变量一旦被别处设置，桌面版就不会走我们配置的连接：只识别，不修改。
FOREIGN_ENV = ("CODEX_APP_SERVER_FORCE_CLI", "CODEX_HOME")
FOREIGN_MARKS = (b"CODEX_APP_SERVER_WS_URL", b"CODEX_APP_SERVER_FORCE_CLI")
HOME = Path.home()
SYSTEM_AGENTS = Path("/Library/LaunchAgents")
# (应用包, 内置 CLI 相对路径)，顺序与 scripts/open-codex.sh 一致。
APPS = (
    (Path("/Applications/ChatGPT.app"), "Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"),
    (Path("/Applications/Codex.app"), "Contents/Resources/codex"),
)
# 与已安装 plist 的 ProgramArguments[2] 逐字一致：这是真机验证过的互通路径。
SCRIPT = """set -eu
cli="$1"
if ! "$cli" app-server daemon version >/dev/null 2>&1
then
    "$cli" app-server daemon start >/dev/null 2>&1
fi
"$cli" app-server daemon version >/dev/null
socket="$HOME/.codex/app-server-control/app-server-control.sock"
[ -S "$socket" ] && [ -O "$socket" ] || exit 1
url="ws+unix://localhost${socket}:/rpc"
current=$(/bin/launchctl getenv CODEX_APP_SERVER_WS_URL || :)
[ -z "$current" ] || [ "$current" = "$url" ] || exit 1
/bin/launchctl setenv CODEX_APP_SERVER_USE_LOCAL_DAEMON 1
exec /bin/launchctl setenv CODEX_APP_SERVER_WS_URL "$url"
""".rstrip("\n")
TIMEOUT = 10        # 单条命令
JOB_TIMEOUT = 30    # 登录项一次运行，可能包含守护进程启动
POLL = 0.2
RETRY_DELAY = 1.0   # bootout 之后紧接着 bootstrap 会报 5: Input/output error，等它退干净
RETRIES = 5


class SetupError(Exception):
    """apply() 没有完成；文本是给用户看的简体中文说明，不含敏感内容。"""


class _Layout(NamedTuple):
    plist: Path
    socket: Path
    url: str


def _layout():
    socket = HOME / ".codex/app-server-control/app-server-control.sock"
    return _Layout(HOME / "Library/LaunchAgents" / f"{LABEL}.plist", socket,
                   f"ws+unix://localhost{socket}:/rpc")


def _run(argv, timeout=TIMEOUT):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def _brief(value):
    """诊断用的最后一行：去掉控制字符并截断，不带回完整输出。"""
    lines = [line.strip() for line in str(value).splitlines() if line.strip()]
    return re.sub(r"[\x00-\x1f\x7f]", "", lines[-1] if lines else "")[:160]


def _field(text, key):
    found = re.search(rf"^\s*{re.escape(key)} = (.*)$", text, re.M)
    return found.group(1).strip() if found else None


def _job(domain):
    """已注册登录项的 path / state / runs / exit；未注册返回 None，launchd 不可达抛 OSError。"""
    proc = _run([LAUNCHCTL, "print", f"{domain}/{LABEL}"])
    if proc.returncode == 0:
        runs = _field(proc.stdout, "runs")
        return {"path": _field(proc.stdout, "path"), "state": _field(proc.stdout, "state"),
                "runs": int(runs) if runs and runs.isdigit() else 0,
                "exit": _field(proc.stdout, "last exit code")}
    if "Could not find service" in proc.stderr:
        return None
    raise OSError(_brief(proc.stderr) or f"launchctl 退出码 {proc.returncode}")


def _getenv(name):
    return _run([LAUNCHCTL, "getenv", name]).stdout.strip()


def _desktop():
    """(应用包, 内置 CLI)；找到第一个带可执行 CLI 的包，只有包没有 CLI 时 CLI 为 None。"""
    found = None
    for app, relative in APPS:
        if not (app / "Contents/Info.plist").is_file():
            continue
        found = found or app
        cli = app / relative
        if os.access(cli, os.X_OK):
            return app, cli
    return found, None


def _daemon(cli):
    """codex app-server daemon version 的 JSON；命令失败或不是 JSON 时视为未运行。"""
    try:
        data = json.loads(_run([str(cli), "app-server", "daemon", "version"]).stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _cli_version(cli):
    try:
        proc = _run([str(cli), "--version"])
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r"\d\S*", proc.stdout)
    return found.group(0) if proc.returncode == 0 and found else None


def _template(cli):
    return {"Label": LABEL, "LimitLoadToSessionType": "Aqua",
            "ProgramArguments": [SH, "-c", SCRIPT, LABEL, str(cli)], "RunAtLoad": True}


def _owned_job(plist):
    # 同名不是所有权证据。只接管本版及曾发布的、仅设置旧开关的启动脚本。
    args = plist.get('ProgramArguments') if isinstance(plist, dict) else None
    if not isinstance(args, list) or len(args) != 5 or not isinstance(args[2], str):
        return False
    script = '\n'.join(line for line in args[2].splitlines() if line.strip() and not line.startswith('#'))
    legacy = SCRIPT.split('\nsocket=')[0] + '\nexec /bin/launchctl setenv CODEX_APP_SERVER_USE_LOCAL_DAEMON 1'
    for app, relative in APPS:
        template = _template(app / relative)
        template['ProgramArguments'][2] = args[2]
        if template == plist and script in (SCRIPT, legacy):
            return True
    return False


def _read_plist(path):
    """None 表示文件不存在，False 表示无法当作墨雀的登录项辨认，否则是解析后的字典。"""
    if path.is_symlink() or path.parent.is_symlink():
        return False
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return False
    try:
        parsed = plistlib.loads(data)
    except Exception:
        return False
    return parsed if isinstance(parsed, dict) else False


def _socket_problem(path):
    try:
        info = path.stat()
    except OSError:
        return "找不到当前用户的 Codex 共享套接字"
    if not stat.S_ISSOCK(info.st_mode):
        return "Codex 共享套接字路径上不是套接字"
    if info.st_uid != os.getuid():
        return "Codex 共享套接字不属于当前用户"
    return None


def _foreign_agents(lay):
    """其他登录项里也在设置 Codex 连接的文件名；只读扫描，不改。"""
    names = []
    for folder in (lay.plist.parent, SYSTEM_AGENTS):
        try:
            paths = sorted(folder.glob("*.plist"))
        except OSError:
            continue
        for path in paths:
            if path == lay.plist:
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if any(mark in data for mark in FOREIGN_MARKS):
                names.append(path.name)
    return names


def _conflicts(facts):
    """别人设置的值和别人的脚本：只报告，apply() 拒绝处理。"""
    lay, env, job, plist, daemon = (facts[k] for k in ("layout", "env", "job", "plist", "daemon"))
    found = facts["conflicts"]
    if env[WS_URL_VAR] and env[WS_URL_VAR] != lay.url:
        found.append(f"{WS_URL_VAR} 已被设为其他地址，不是本机默认套接字")
    if env["CODEX_APP_SERVER_FORCE_CLI"] not in ("", "0"):
        found.append("CODEX_APP_SERVER_FORCE_CLI 已设置，桌面版会被强制使用独立的 App Server")
    if env["CODEX_HOME"] and env["CODEX_HOME"] != str(HOME / ".codex"):
        found.append("CODEX_HOME 已指向非默认目录，共享套接字不在默认位置")
    if job and job["path"] != str(lay.plist):
        found.append(f"登录项 {LABEL} 是从 {job['path']} 注册的，不是墨雀写入的文件")
    if plist is not None and not _owned_job(plist):
        found.append(f"{lay.plist.name} 不是墨雀生成的登录项")
    if daemon and daemon.get("status") == "running" and daemon.get("socketPath") not in (None, str(lay.socket)):
        found.append("共享 App Server 正在监听其他套接字")
    foreign = _foreign_agents(lay)
    if foreign:
        found.append("其他登录项也在设置 Codex 连接：" + "、".join(foreign))


def _problems(facts):
    """墨雀自己的东西缺了或坏了：apply() 能修。"""
    lay, env, job, plist, daemon = (facts[k] for k in ("layout", "env", "job", "plist", "daemon"))
    found = facts["problems"]
    if plist is None:
        found.append("登录项未创建")
    if plist is not None and job is None:
        found.append("登录项未加载到 launchd")
    if env[WS_URL_VAR] != lay.url:
        found.append(f"{WS_URL_VAR} 未设置，桌面版可能仍走 stdio")
    if env[FLAG] != "1":
        found.append(f"{FLAG} 未设置")
    if not daemon or daemon.get("status") != "running":
        found.append("共享 App Server 守护进程未运行")
    elif (bad := _socket_problem(lay.socket)):
        found.append(bad)


def _inspect():
    """一次收集全部事实；launchd 不可达记在 error 里，不抛出。"""
    lay = _layout()
    facts = {"layout": lay, "domain": f"gui/{os.getuid()}", "app": None, "cli": None, "plist": None,
             "job": None, "env": {}, "daemon": None, "version": None, "error": None,
             "conflicts": [], "problems": []}
    facts["app"], facts["cli"] = _desktop()
    try:
        facts["job"] = _job(facts["domain"])
        facts["env"] = {name: _getenv(name) for name in (WS_URL_VAR, FLAG, *FOREIGN_ENV)}
    except (OSError, subprocess.SubprocessError) as e:
        facts["error"] = _brief(e)
    if facts["cli"] is None or facts["error"]:
        return facts
    facts["plist"] = _read_plist(lay.plist)
    facts["daemon"] = _daemon(facts["cli"])
    facts["version"] = (facts["daemon"] or {}).get("cliVersion") or _cli_version(facts["cli"])
    _conflicts(facts)
    if not facts["conflicts"]:
        _problems(facts)
    return facts


def _result(state, detail, **fields):
    return {"id": ID, "name": NAME, "installed": False, "version": None, "availableVersion": None,
            "state": state, "detail": detail, "action": None, **fields}


def _assess(facts):
    """由事实推出公开状态：缺前提 → 别人的东西 → 断连（repair）→ 连着但文件旧（outdated）→ ready。"""
    base = {"installed": facts["app"] is not None, "version": facts["version"]}
    if facts["app"] is None:
        return _result("missing", "未找到 Codex 桌面版（/Applications/ChatGPT.app 或 /Applications/Codex.app）")
    if facts["cli"] is None:
        return _result("unavailable", f"已找到 {facts['app'].name}，但没有内置的 Codex CLI，暂不支持这个版本", **base)
    if facts["error"]:
        return _result("unavailable", f"无法查询 launchd：{facts['error']}", **base)
    if facts["conflicts"]:
        return _result("conflict", "；".join(facts["conflicts"]) + "。墨雀不会改动这些设置，请先手动处理。", **base)
    if facts["problems"]:
        return _result("repair", "；".join(facts["problems"]), **base,
                       action="配置" if facts["plist"] is None else "修复")
    if facts["plist"] != _template(facts["cli"]):
        return _result("outdated", "连接已配置，但登录项文件是旧版本；更新会先备份原文件再重新注册。", **base, action="更新")
    server = (facts["daemon"] or {}).get("appServerVersion")
    detail = f"共享 App Server 已运行（{server or facts['version'] or '版本未知'}），登录项和环境变量已配置。"
    if server and facts["version"] and server != facts["version"]:
        detail += f"桌面内置 Codex 为 {facts['version']}，与运行中的共享 App Server 版本不同；墨雀不会更新守护进程。"
    return _result("ready", detail + "桌面版需完全退出后重新打开才会使用共享连接。", **base)


def status():
    """只读检查，不产生任何副作用；返回 {id, name, installed, version, availableVersion, state, detail, action}。"""
    if sys.platform != "darwin":
        return _result("unavailable", "仅支持 macOS")
    return _assess(_inspect())


def _write_plist(lay, cli):
    """确保 plist 是当前模板；改写前先把原文件备份到 ~/.agentdesk/backups。返回 (是否改写, 备份路径)。"""
    current = _template(cli)
    existing = _read_plist(lay.plist)
    if existing == current:
        return False, None
    backup = None
    if existing is not None:
        if not _owned_job(existing):
            raise SetupError('登录项已变化，未覆盖')
        folder = config.APP_DIR / 'backups'
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, prefix=LABEL + '.', suffix='.plist', delete=False) as saved:
            saved.write(lay.plist.read_bytes())
            backup = Path(saved.name)
    lay.plist.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=lay.plist.parent, prefix='.inkfinch-') as stage:
        temp = Path(stage) / lay.plist.name
        temp.write_bytes(plistlib.dumps(current, fmt=plistlib.FMT_XML))
        temp.chmod(0o600)
        os.replace(temp, lay.plist)
    return True, backup


def _bootout(domain):
    proc = _run([LAUNCHCTL, "bootout", f"{domain}/{LABEL}"])
    if _job(domain) is not None:
        raise OSError(_brief(proc.stderr) or "launchctl bootout 后登录项仍在")


def _bootstrap(domain, lay):
    proc = None
    for attempt in range(RETRIES):
        proc = _run([LAUNCHCTL, "bootstrap", domain, str(lay.plist)])
        if proc.returncode == 0 and _job(domain) is not None:
            return
        if attempt + 1 < RETRIES:
            time.sleep(RETRY_DELAY)
    raise OSError(_brief(proc.stderr) or "launchctl bootstrap 失败")


def _wait_job(domain, minimum_runs):
    """等登录项这次运行结束；minimum_runs 不大于当前 runs 时只等它不在运行。"""
    deadline = time.monotonic() + JOB_TIMEOUT
    while True:
        job = _job(domain)
        if job and job["state"] != "running" and job["runs"] >= minimum_runs:
            return job
        if time.monotonic() >= deadline:
            raise SetupError("登录项运行超时，请稍后刷新查看；墨雀不会终止它")
        time.sleep(POLL)


def _rollback(domain, lay, wrote, backup, was_loaded):
    """写入或加载失败时恢复原文件和原注册；尽力而为，不覆盖最初的错误。"""
    if not wrote:
        return '原登录项文件未变动'
    try:
        if _job(domain) is not None:
            _bootout(domain)
        if backup is None:
            lay.plist.unlink(missing_ok=True)
        else:
            shutil.copy2(backup, lay.plist)
        if was_loaded:
            _bootstrap(domain, lay)
        return '已恢复原来的登录项'
    except (OSError, subprocess.SubprocessError):
        return '恢复登录项未完成，请检查墨雀的登录项备份'


def apply():
    """按 status() 的结论补齐或更新登录项、环境和守护进程；遇到冲突或缺前提时抛 SetupError，不做任何改动。"""
    if sys.platform != "darwin":
        raise SetupError("仅支持 macOS")
    facts = _inspect()
    result = _assess(facts)
    if result["state"] in ("missing", "unavailable", "conflict"):
        raise SetupError(result["detail"])
    if result["state"] == "ready":
        return result
    lay, domain, job = facts["layout"], facts["domain"], facts["job"]
    if job and job["state"] == "running":
        _wait_job(domain, job["runs"])        # 登录刚触发的那次还没结束，先等它
        facts = _inspect()
        result = _assess(facts)
        if result["state"] == "ready":
            return result
        if not result["action"]:
            raise SetupError(result["detail"])
        job = facts["job"]
    wrote, backup = _write_plist(lay, facts["cli"])
    try:
        if job is None or wrote:
            # 改写过文件就必须重新注册，launchd 才会拿到新内容；RunAtLoad 会立刻跑一次。
            if job is not None:
                _bootout(domain)
            _bootstrap(domain, lay)
            done = _wait_job(domain, 1)
        else:
            runs = job["runs"]
            _run([LAUNCHCTL, "kickstart", f"{domain}/{LABEL}"])
            done = _wait_job(domain, runs + 1)
    except (OSError, subprocess.SubprocessError) as e:
        recovery = _rollback(domain, lay, wrote, backup, job is not None)
        raise SetupError(f"{_brief(e)}；{recovery}") from e
    after = _assess(_inspect())
    if after["state"] != "ready":
        raise SetupError(f"登录项运行后仍未就绪（退出码 {done['exit']}）：{after['detail']}")
    return after


if __name__ == "__main__":
    print(json.dumps(status(), ensure_ascii=False, indent=2))
