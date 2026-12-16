"""读取 OMP 扩展的本地登记。进程与会话身份都核对后，才读取指定助手回复。

OMP 与 pi 同源但存储和事件已经分化：登记在独立目录，回复在
~/.omp/agent/sessions/<项目>/<时间>_<会话>.jsonl，且物理首行可能是标题槽而不是会话头。
这里不执行 OMP，也不把正文写进登记文件。
"""

import json
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from .progress import activity


def _started_matches(record, started):
    if isinstance(started, int):
        try:
            start = datetime.strptime(record['started'], '%a %b %d %H:%M:%S %Y')
        except (KeyError, ValueError):
            return False
        return int(start.replace(tzinfo=timezone.utc).timestamp()) == started
    return record.get('started') == started


def omp_record(home, pid, started):
    try:
        path = home / '.agentdesk/omp' / f'{int(pid)}.json'
        record = json.loads(path.read_text(encoding='utf-8'))
        if (not isinstance(record, dict) or record.get('pid') != int(pid) or
                not record.get('started') or
                not isinstance(record.get('sessionId'), str) or not record['sessionId'] or
                len(record['sessionId']) > 200 or
                record.get('state') not in ('running', 'waiting', 'idle') or
                not isinstance(record.get('turnId'), str) or not record['turnId'] or
                len(record['turnId']) > 200 or
                not isinstance(record.get('updated'), int) or isinstance(record['updated'], bool) or
                not isinstance(record.get('finishedAt'), int) or isinstance(record['finishedAt'], bool)):
            return None
        if not _started_matches(record, started):
            return None
        file = record.get('sessionFile')
        if file is not None and (not isinstance(file, str) or not file or len(file) > 4096):
            return None
        mid = record.get('messageId')
        if mid is not None and (not isinstance(mid, str) or len(mid) > 128):
            return None
        return record
    except (OSError, KeyError, ValueError, TypeError):
        return None


def _session_path(home, value):
    """只接受默认 agent 或命名 profile 的 OMP 会话目录，并核对真实路径。"""
    try:
        path = Path(value).resolve()
        if path.suffix != '.jsonl':
            return None
        roots = [home / '.omp/agent/sessions', *(home / '.omp/profiles').glob('*/agent/sessions')]
        for base in roots:
            root = base.resolve()
            if root in path.parents:
                return path
    except (OSError, ValueError, RuntimeError):
        pass
    return None


@lru_cache(maxsize=32)
def _reply(path, session_id, message_id, mtime, limit):
    header = False
    with path.open(encoding='utf-8', errors='replace') as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue  # OMP 可能在写入过程中留下不完整的尾行。
            if not isinstance(row, dict):
                continue
            if row.get('type') == 'session':
                if header or row.get('id') != session_id:
                    return ''
                header = True
                continue
            if not header or row.get('type') != 'message' or row.get('id') != message_id:
                continue
            message = row.get('message') or {}
            if not isinstance(message, dict) or message.get('role') != 'assistant':
                return ''
            content = message.get('content')
            if isinstance(content, str):
                return content[:limit]
            if not isinstance(content, list):
                return ''
            return '\n\n'.join(block['text'] for block in content
                               if isinstance(block, dict) and block.get('type') == 'text'
                               and isinstance(block.get('text'), str))[:limit]
    return ''


def omp_fields(home, record, snippet_limit, detail_limit):
    text = ''
    if record.get('sessionFile') and record.get('messageId'):
        try:
            path = _session_path(home, record['sessionFile'])
            if path is not None and path.is_file():
                text = _reply(path, record['sessionId'], record['messageId'], path.stat().st_mtime_ns, detail_limit)
        except (OSError, ValueError, TypeError, RuntimeError):
            pass
    sid = sha256(record['sessionId'].encode()).hexdigest()[:16]
    fields = {'id': f"omp:{record['pid']}:{sid}", 'state': record['state'], 'since': record['updated'],
              'turnId': record['turnId'], 'finishedAt': record['finishedAt'],
              'err': '回合失败' if record.get('failed') else '',
              'snippet': text[:snippet_limit], 'detail': text, 'detailFmt': 'md'}
    if record['state'] in ('running', 'waiting'):
        prompt = None
        if record['state'] == 'waiting':
            kind = {'approval': 'approval', 'choice': 'choice', 'input': 'input',
                    'select': 'choice', 'confirm': 'approval'}.get(record.get('promptKind'), 'input')
            prompt = (kind, fields['id'], record.get('promptId') or record['updated'])
        fields.update(activity(record.get('startedAt'), completed=record.get('completedTools'),
                               tool=record.get('currentTool'), prompt=prompt), err='', finishedAt=0)
    return fields
