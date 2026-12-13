"""DSH 桌面版适配。回合结束只发本机通知；点击后只经当前用户的本机套接字请求定位，不向会话输入内容。"""

import json
import os
import re
import socket
import stat
import time
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path

SESSION_ID = re.compile(r'session-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
SOCKET_NAME = re.compile(r'[0-9]+-[0-9a-f]{16}\.sock')
# 与 collect.parse_dsh 一致：只有用户主动结束的回合不提醒，其余结束原因都算完成或出错。
INTERRUPTED = ('aborted', 'interrupted', 'cancelled', 'canceled')
TITLES = {'completed': '已完成', 'max-tokens': '已达上限'}
REPLIES = {
    'selected': '已在 DSH 中定位原会话',
    'missing': 'DSH 中没有找到该会话，未切换',
    'archived': '该会话已在 DSH 中归档，未切换',
    'unavailable': 'DSH 暂时无法切换到该会话',
    'superseded': '该请求已被更新的点击取代，未切换',
}
UNCONFIRMED = 'DSH 未确认切换，请手动打开原会话'


def dsh_event(payload):
    if not isinstance(payload, dict):
        return None
    sid, turn, reason, project = (payload.get(k) for k in ('sessionId', 'turn', 'reason', 'project'))
    if (not isinstance(sid, str) or not SESSION_ID.fullmatch(sid)
            or not isinstance(turn, int) or isinstance(turn, bool) or turn < 0
            or not isinstance(reason, str) or not reason or reason in INTERRUPTED
            or not isinstance(project, str)):
        return None
    # 同一会话同一回合重复上报时沿用同一标识，系统只保留一条通知。
    return {'id': 'dsh:' + sha256(f'{sid}\0{turn}'.encode()).hexdigest(), 'target': 'dsh:' + sid,
            'title': 'DSH · ' + TITLES.get(reason, '出错'),
            'body': ' '.join(Path(project).name.split())[:80] or '点击打开 DSH'}


def _live_sockets(folder):
    """试连目录内约定命名的套接字并保持连接；目录非当前用户的私有目录时返回 None。"""
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return []  # DSH 尚未启动。
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        return None
    live = []
    for path in sorted(folder.glob('*.sock')):
        try:
            if not SOCKET_NAME.fullmatch(path.name):
                continue
            info = path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                continue
        except OSError:
            continue
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            client.settimeout(1)
            client.connect(str(path))
        except OSError:
            client.close()  # 已退出的宿主留下的套接字会被拒绝。
            continue
        live.append(client)
    return live


def _ask(client, session_id, timeout):
    client.settimeout(timeout)
    client.sendall(json.dumps({'sessionId': session_id}, separators=(',', ':')).encode() + b'\n')
    with client.makefile('rb') as lines:
        reply = json.loads(lines.readline(8192))
    # 只认约定的回执，其余一律不当作成功。
    if (not isinstance(reply, dict) or not isinstance(reply.get('status'), str)
            or reply['status'] not in REPLIES):
        raise ValueError('未知回执')
    return REPLIES[reply['status']]


def focus_dsh(session_id, wait=10, timeout=8):
    """等待 DSH 启动并出现唯一在线的宿主套接字，再请求定位；任何不确定的情况都不报告成功。"""
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        return '会话标识无效，未切换会话'
    try:
        deadline = time.monotonic() + wait
        while True:
            live = _live_sockets(Path.home() / '.agentdesk/dsh')
            if live is None:
                return 'DSH 会话入口目录不安全，未切换会话'
            with ExitStack() as stack:
                for client in live:
                    stack.callback(client.close)
                # 多个宿主同时在线时不猜测目标，请求只发给唯一在线的那个。
                if len(live) > 1:
                    return '无法唯一定位 DSH 会话入口，未切换会话'
                if live:
                    return _ask(live[0], session_id, timeout)
            if time.monotonic() >= deadline:
                return '未找到 DSH 会话入口，请确认 DSH 桌面版已打开'
            time.sleep(0.2)
    except (OSError, ValueError):
        return UNCONFIRMED
