"""Claude Code 事件只在本机同一账户的 Unix 套接字内传递，不记录原始 hook。"""

import json
import os
import socket
import stat
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .terminal_focus import pi_key, session_key


def claude_event(payload):
    if not isinstance(payload, dict) or payload.get('agent_id'):
        return None
    sid = payload.get('session_id')
    name = payload.get('hook_event_name')
    titles = {'Stop': '已完成', 'StopFailure': '出错', 'Notification': '需要你'}
    if name not in titles or not isinstance(sid, str) or not sid:
        return None
    # 空闲提醒不再紧跟着完成事件重复通知。
    if name == 'Notification' and payload.get('notification_type') == 'idle_prompt':
        return None
    folder = Path(payload.get('cwd') or '').name
    return {'id': 'claude:' + uuid4().hex, 'target': 'claude:' + session_key(sid),
            'title': 'Claude Code · ' + titles[name],
            'body': ' '.join(folder.split())[:80] or '点击返回原终端'}


def pi_event(payload):
    if not isinstance(payload, dict) or not all(payload.get(k) for k in ('pid', 'started', 'sessionId', 'turnId')):
        return None
    title = '出错' if payload.get('failed') else '已完成'
    return {'id': 'pi:' + session_key(payload['turnId']), 'target': 'pi:' + pi_key(payload),
            'title': 'pi · ' + title, 'body': '点击返回原终端'}


def omp_event(payload):
    if not isinstance(payload, dict) or not all(payload.get(k) for k in ('pid', 'started', 'sessionId', 'turnId')):
        return None
    title = '出错' if payload.get('failed') else '已完成'
    return {'id': 'omp:' + session_key(payload['turnId']), 'target': 'omp:' + pi_key(payload),
            'title': 'OMP · ' + title, 'body': '点击返回原终端'}


def _private_directory(home, create=False):
    folder = home / '.agentdesk/notify'
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('通知目录必须仅当前用户可访问')
    return folder


@contextmanager
def listen(home):
    path = _private_directory(home, create=True) / f'{os.getpid()}.sock'
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as inbox:
        inbox.bind(str(path))
        try:
            yield inbox
        finally:
            path.unlink(missing_ok=True)


def submit(home, event):
    if not event:
        return False
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.settimeout(0.2)
        for path in _private_directory(home).glob('*.sock'):
            try:
                client.sendto(json.dumps(event, ensure_ascii=False).encode(), str(path))
                return True
            except (FileNotFoundError, ConnectionRefusedError):
                continue
    return False
