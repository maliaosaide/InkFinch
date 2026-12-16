"""定位本地 VS Code 和系统终端。绝不向终端输入文字，也不按目录或标题猜测。"""

import json
import os
import re
import socket
import stat
import subprocess
from hashlib import sha256
from pathlib import Path

from . import agy
from .collect import _claude_sessions, _pane_map
from .omp_sessions import omp_record
from .pi_sessions import pi_record


def session_key(session_id):
    return sha256(session_id.encode()).hexdigest()


def _processes():
    # 与 Claude 登记表的 procStart 使用同一时区；这里只查进程关系，不取命令参数。
    text = subprocess.check_output(
        ['ps', '-A', '-o', 'pid=,ppid=,tty=,lstart='], text=True, timeout=5,
        env={**os.environ, 'TZ': 'UTC', 'LC_ALL': 'C'})
    result = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) == 8:
            result[int(fields[0])] = (int(fields[1]), fields[2], ' '.join(fields[3:]))
    return result


def _tmux_client(sock, pane):
    def query(*args):
        return subprocess.check_output(['tmux', '-S', sock, *args], text=True,
                                       stderr=subprocess.DEVNULL, timeout=2).strip()

    # 多连接、非当前窗格不能靠聚焦外层终端准确跳转。
    state = query('display-message', '-p', '-t', pane,
                  '#{window_active} #{pane_active} #{session_attached}')
    if state != '1 1 1':
        return None
    clients = query('list-clients', '-t', pane, '-F', '#{client_pid}')
    return int(clients) if clients.isdecimal() else None


def pi_key(record):
    return session_key(f"{record['pid']}:{record['started']}:{record['sessionId']}")


def terminal_pids(key, source='claude'):
    processes = _processes()
    matches = []
    if source == 'claude':
        for (pid, started), (_, meta) in _claude_sessions().items():
            sid = meta.get('sessionId')
            if not isinstance(sid, str) or session_key(sid) != key:
                continue
            if int(pid) in processes and processes[int(pid)][2] == started:
                matches.append(int(pid))
    elif source == 'agy':
        matches = [s.pid for s in agy.active_sessions(Path.home()) if s.key == key and s.pid in processes]
    elif source in ('pi', 'omp'):
        home = Path.home()
        read = pi_record if source == 'pi' else omp_record
        for path in (home / '.agentdesk' / source).glob('*.json'):
            if not path.stem.isdecimal() or int(path.stem) not in processes:
                continue
            pid = int(path.stem)
            record = read(home, pid, processes[pid][2])
            if record and pi_key(record) == key:
                matches.append(pid)
    if len(matches) != 1:
        return []
    pid = matches[0]
    tty = processes[pid][1]
    panes, detached = _pane_map()
    if (tty, str(pid)) in detached:
        return []
    if tty in panes:
        pid = _tmux_client(*panes[tty])
    if pid not in processes or not processes[pid][1].startswith('tty'):
        return []
    tty = processes[pid][1]
    # Terminal.processId 是外层 shell，而非一定是 CLI 本身。
    candidates = []
    while pid in processes and processes[pid][1] == tty and pid not in candidates:
        candidates.append(pid)
        pid = processes[pid][0]
    return candidates


def _ask_window(path, pids):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(1)
        client.connect(str(path))
        client.sendall(json.dumps({'pids': pids}).encode() + b'\n')
        with client.makefile('rb') as f:
            return json.loads(f.readline(4096))


def vscode_target(directory, pids):
    if not pids or not directory.exists():
        return None
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        return None
    targets = []
    for path in directory.glob('*.sock'):
        try:
            info = path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                continue
            reply = _ask_window(path, pids)
        except (ConnectionRefusedError, FileNotFoundError):
            continue  # 已退出的扩展宿主留下的套接字。
        if not reply:
            continue
        # 只认指定扩展生成、绑定具体窗口的一次性回调。
        if (not isinstance(reply, dict) or reply.get('pid') not in pids or
                not isinstance(reply.get('uri'), str) or not re.fullmatch(
                    r'vscode://inkfinch\.terminal-focus/focus/[0-9a-f]{32}\?windowId=[0-9]+', reply['uri'])):
            return None
        targets.append(reply['uri'])
    return targets[0] if len(targets) == 1 else None


# 固定脚本只选中已有的标签页，设备号通过 argv 传递，不拼接任何脚本或终端输入。
_SELECT_TAB = '''
on run argv
    set deviceName to item 1 of argv
    if application id "com.apple.Terminal" is not running then return "missing"
    tell application id "com.apple.Terminal"
        set foundTab to missing value
        repeat with w in windows
            repeat with t in tabs of w
                if tty of t is deviceName then
                    if foundTab is not missing value then return "ambiguous"
                    set foundTab to contents of t
                    set foundWindow to contents of w
                end if
            end repeat
        end repeat
        if foundTab is missing value then return "missing"
        if tty of foundTab is not deviceName then return "changed"
        set selected of foundTab to true
        set miniaturized of foundWindow to false
        set index of foundWindow to 1
        activate
        if tty of selected tab of front window is deviceName then return "selected"
    end tell
    return "unconfirmed"
end run
'''


def _apple_terminal(pids):
    # 只在这条 TTY 的上层进程确为系统终端时才向它请求自动化权限。
    host = _processes().get(pids[-1])
    if not host or not re.fullmatch(r'ttys\d+', host[1]):
        return None
    parent = subprocess.check_output(['/bin/ps', '-p', str(host[0]), '-o', 'comm='], text=True, timeout=2).strip()
    if parent == '/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal':
        return '/dev/' + host[1]
    return None


def focus_terminal(key, source):
    try:
        pids = terminal_pids(key, source)
        if not pids:
            return '未找到唯一的原会话，未切换终端'
        tty = None
        if source == 'agy':
            tty = _apple_terminal(pids)
            target = None
        else:
            # pi 只回 VS Code；OMP 既可能在 VS Code 终端，也可能在系统「终端」运行。
            target = vscode_target(Path.home() / '.agentdesk/vscode', pids)
            if source == 'omp' and not target:
                tty = _apple_terminal(pids)
        if not tty and not target:
            return '无法唯一定位终端，请检查 VS Code 墨雀扩展'
        if terminal_pids(key, source) != pids:
            return '会话已切换，未打开其他终端'
        if tty:
            result = subprocess.run(['/usr/bin/osascript', '-', tty], input=_SELECT_TAB, text=True,
                                    capture_output=True, timeout=30)
            if result.stdout.strip() == 'selected':
                return '已在系统终端中定位原标签页'
            if '-1743' in result.stderr:
                return '请在系统设置的「隐私与安全性 → 自动化」中允许墨雀访问终端'
            return '未确认原终端标签页，未打开其他会话'
        subprocess.run(['/usr/bin/open', '-b', 'com.microsoft.VSCode', target], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        return '已向 VS Code 请求定位原终端'
    except (OSError, ValueError, subprocess.SubprocessError):
        return '终端定位失败，请检查 VS Code 和原会话'
