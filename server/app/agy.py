"""只读 Antigravity CLI 的进程、会话摘要和最终回复。不启动 CLI，不连接其服务。"""

import json
import os
import re
import sqlite3
import subprocess
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple

from .progress import activity


_LOCK = re.compile(r'([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.lock')
_RESPONSES = ('PLANNER_RESPONSE', 'EXECUTOR_RESPONSE')
# 普通日志约 2 千字就会截断，完整的单次回复也常超过终端画面的 4 千字上限。
_DETAIL_LIMIT = 32_000


class Session(NamedTuple):
    pid: int
    started: int
    conversation: str

    @property
    def key(self):
        return sha256(f'{self.pid}:{self.started}:{self.conversation}'.encode()).hexdigest()


def _processes():
    # Mac 通知监听也会调用，仅读可执行文件名，不采集命令行参数。
    text = subprocess.check_output(['/bin/ps', '-x', '-o', 'pid=,tty=,lstart=,comm='],
                                   env={**os.environ, 'TZ': 'UTC', 'LC_ALL': 'C'},
                                   text=True, errors='replace', timeout=3)
    result = {}
    for line in text.splitlines():
        fields = line.split(None, 7)
        if len(fields) != 8 or not fields[1].startswith('tty') or Path(fields[7]).name != 'agy':
            continue
        started = datetime.strptime(' '.join(fields[2:7]), '%a %b %d %H:%M:%S %Y')
        result[int(fields[0])] = int(started.replace(tzinfo=timezone.utc).timestamp())
    return result


def _open_files(pids):
    return subprocess.check_output(['/usr/sbin/lsof', '-nP', '-a', '-p', ','.join(map(str, pids)), '-Fpcftn'],
                                   text=True, errors='replace', stderr=subprocess.DEVNULL, timeout=3)


def active_sessions(home):
    """只认进程当前持有的唯一 presence 文件。退出后文件仍在，目录和文件时间都不能证明在线。"""
    presence = home / '.gemini/antigravity-cli/presence'
    if not presence.is_dir() or presence.is_symlink():
        return []
    try:
        processes = _processes()
        if not processes:
            return []
        files = _open_files(processes)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    owners = defaultdict(set)
    pid = None
    regular = False
    prefix = 'n' + str(presence) + '/'
    for line in files.splitlines():
        if line.startswith('p'):
            pid = int(line[1:]) if line[1:].isdecimal() else None
            regular = False
        elif line.startswith('c') and line != 'cagy':
            pid = None
        elif line.startswith('f') or line.startswith('t'):
            regular = line == 'tREG'
        elif pid in processes and regular and line.startswith(prefix):
            match = _LOCK.fullmatch(line[len(prefix):])
            if match and not (presence / match[0]).is_symlink():
                owners[pid].add(match[1])
    counts = Counter(sid for ids in owners.values() for sid in ids)
    return [Session(pid, processes[pid], sid) for pid, ids in owners.items() if len(ids) == 1
            for sid in ids if counts[sid] == 1]


def _query(path, sql, parameters):
    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
        return []
    wal, shm, journal = (path.with_name(path.name + suffix) for suffix in ('-wal', '-shm', '-journal'))
    # 活跃时必须读 WAL；最后一个写者退出后，不能为读取而新建 WAL/SHM。
    static = not wal.exists()
    if journal.exists() or static != (not shm.exists()) or wal.is_symlink() or shm.is_symlink():
        return []
    before = path.stat()
    uri = path.as_uri() + ('?mode=ro&immutable=1' if static else '?mode=ro')
    with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        rows = db.execute(sql, parameters).fetchall()
    if static and (wal.exists() or journal.exists() or before.st_mtime_ns != path.stat().st_mtime_ns):
        return []
    return rows


def _summaries(root, sessions):
    rows = _query(root / 'conversation_summaries.db', '''
        SELECT conversation_id, status, not_fully_idle, killed, step_count,
               last_modified_time, last_user_input_time, last_user_input_step_index
        FROM conversation_summaries
        WHERE nesting_depth=0 AND COALESCE(parent_conversation_id, '')=''
          AND conversation_id IN (''' + ','.join('?' for _ in sessions) + ')',
        [s.conversation for s in sessions])
    return {r['conversation_id']: r for r in rows}


def _ended_in_error(root, session, index, count):
    # AGY 1.5.30 的 ERROR_MESSAGE(17) 不写入 JSONL。仅当最后一步是已完成(3)的
    # 错误消息且属于这轮 USER_INPUT(14) 才算失败，不读错误正文或工具参数。
    path = root / 'conversations' / (session.conversation + '.db')
    return bool(_query(path, '''
        SELECT 1 FROM steps WHERE idx=? AND step_type=17 AND status=3
          AND idx=(SELECT MAX(idx) FROM steps)
          AND ?=(SELECT MAX(idx) FROM steps WHERE step_type=14)
    ''', (count - 1, index)))


def _millis(value):
    if not value or value.startswith('0001-'):
        return 0
    # 随包的系统 Python 3.9 只接受三位或六位小数。
    value = re.sub(r'\.(\d+)', lambda m: '.' + m[1][:6].ljust(6, '0'), value)
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp() * 1000)


@lru_cache(maxsize=24)
def _transcript(path, inode, modified, size):
    # 只缓存回合起点和可见回答，不保留用户输入、思考过程或工具参数。
    anchor = answer = last = None
    with path.open('rb') as stream:
        for line in stream:
            if not line.endswith(b'\n'):
                return anchor, None, None
            if not line.strip():
                continue
            last = line
            if b'USER_INPUT' in line:
                event = json.loads(line)
                if event.get('type') == 'USER_INPUT' and event.get('source') == 'USER_EXPLICIT':
                    anchor = (event['step_index'], _millis(event.get('created_at')))
    if not anchor or not last:
        return None, None, None
    event = json.loads(last)
    if event.get('type') not in _RESPONSES or event.get('source') != 'MODEL':
        return anchor, None, None
    # 不能单凭 WAITING 推断用户正在做选择，必须同时看到对应的单一交互工具。
    request = None
    calls = event.get('tool_calls') or []
    if len(calls) == 1 and isinstance(calls[0], dict) and event.get('status') == 'DONE':
        kind = {'ask_question': 'choice', 'exit_plan_mode': 'approval'}.get(calls[0].get('name'))
        if kind:
            request = (kind, event['step_index'])
    elif not calls and event.get('status') in ('DONE', 'ERROR', 'FAILED'):
        failed = event['status'] != 'DONE'
        text = event.get('content')
        if failed or (isinstance(text, str) and text.strip()):
            answer = (event['step_index'], failed, '' if failed else text[:_DETAIL_LIMIT])
    return anchor, answer, request


def _progress(root, session, index, started, request):
    # 仅查本轮步骤类型和状态。AGY 的摘要在生成期间可能一直停在上一轮。
    phase = '正在处理本轮任务'
    try:
        steps = _query(root / 'conversations' / (session.conversation + '.db'),
                       'SELECT step_type, status FROM steps WHERE idx >= ? ORDER BY idx', (index,))
    except (OSError, sqlite3.Error):
        steps = []
    completed = prompt = None
    if steps and steps[0]['step_type'] == 14 and not any(s['step_type'] == 14 for s in steps[1:]):
        kind, status = steps[-1]
        if status == 9:
            phase = '正在等待下一步'
            if kind == 132 and request and request[1] == index + len(steps) - 2:
                prompt = (request[0], session.key, request[1])
        elif status == 11:
            phase = '正在排队'
        elif kind == 15 and status in (2, 8):
            phase = '正在生成回复'
        elif kind == 132 and status in (1, 2):
            phase = '正在调用工具'
        completed = sum(s['step_type'] == 132 and s['status'] == 3 for s in steps)
    return activity(started, phase, completed=completed, prompt=prompt)


def _fields(root, session, summary):
    state = summary['status']
    running = not summary['killed'] and (state in ('CASCADE_RUN_STATUS_RUNNING', 'CASCADE_RUN_STATUS_BUSY')
                                         or summary['not_fully_idle'])
    started = _millis(summary['last_user_input_time'])
    modified = _millis(summary['last_modified_time'])
    # AGY 1.5.30 把第 0 步的用户输入在索引里记成 -1；回合键不随工具步骤变化。
    index = max(0, summary['last_user_input_step_index'])
    logs = root / 'brain' / session.conversation / '.system_generated/logs'
    path = logs / 'transcript_full.jsonl'
    if not path.exists() or (running and (logs / 'transcript.jsonl').is_file()):
        path = logs / 'transcript.jsonl'
    anchor = answer = request = None
    if path.is_file() and path.resolve() == root.resolve() / path.relative_to(root):
        st = path.stat()
        anchor, answer, request = _transcript(path, st.st_ino, st.st_mtime_ns, st.st_size)
    if running and anchor and anchor[0] >= index and anchor[1]:
        index, started = anchor
    # 日志精确到秒，摘要精确到微秒；两处必须产生同一个回合标识。
    fields = {'id': 'agy:' + session.key[:16], 'state': 'running' if running else 'idle',
              'turnId': f'{index}:{started // 1000}', 'since': modified or started, 'finishedAt': 0,
              'detail': '', 'detailFmt': 'md', 'err': ''}
    if running:
        fields.update(_progress(root, session, index, started, request), since=started)
        return fields
    if summary['killed'] or state != 'CASCADE_RUN_STATUS_IDLE' or not started:
        return fields
    # 摘要与日志会先后写入。两边对齐后才发布，不能把上一轮答复配给新输入。
    if answer and anchor[0] == index and answer[0] == summary['step_count'] - 1:
        _, failed, text = answer
        # 回复的 created_at 可能比实际完成早几分钟；改名等摘要更新也不能重新触发通知。
        finished = min(modified, st.st_mtime_ns // 1_000_000)
    elif _ended_in_error(root, session, index, summary['step_count']):
        finished, failed, text = modified, True, ''
    else:
        return fields
    if finished >= started:
        if failed:
            fields['err'] = '回合失败'
            text = 'AGY 未生成本轮回复，请在原终端查看错误详情。'
        fields.update(detail=text, since=finished, finishedAt=finished)
    return fields


def readings(home):
    """看板与 Mac 通知共用一次只读快照的判定规则。"""
    sessions = active_sessions(home)
    if not sessions:
        return {}
    root = home / '.gemini/antigravity-cli'
    try:
        summaries = _summaries(root, sessions)
    except (OSError, sqlite3.Error):
        return {}
    result = {}
    for session in sessions:
        summary = summaries.get(session.conversation)
        if summary:
            try:
                result[session] = _fields(root, session, summary)
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                continue
    return result
