"""读取 pi 扩展的本地登记。进程与会话身份都核对后，才读取指定回复。"""

import json
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from .progress import activity


def pi_record(home, pid, started):
    try:
        path = home / '.agentdesk/pi' / f'{int(pid)}.json'
        record = json.loads(path.read_text(encoding='utf-8'))
        if (not isinstance(record, dict) or record.get('pid') != int(pid) or
                not isinstance(record.get('sessionId'), str) or not record['sessionId'] or
                record.get('state') not in ('running', 'waiting', 'idle') or
                not isinstance(record.get('turnId'), str) or not record['turnId'] or
                not isinstance(record.get('updated'), int) or not isinstance(record.get('finishedAt'), int)):
            return None
        if isinstance(started, int):
            start = datetime.strptime(record['started'], '%a %b %d %H:%M:%S %Y')
            if int(start.replace(tzinfo=timezone.utc).timestamp()) != started:
                return None
        elif record['started'] != started:
            return None
        return record
    except (OSError, KeyError, ValueError, TypeError):
        return None


@lru_cache(maxsize=32)
def _reply(path, session_id, message_id, mtime, limit):
    with path.open(encoding='utf-8', errors='replace') as stream:
        header = json.loads(next(stream, '{}'))
        if header.get('type') != 'session' or header.get('id') != session_id:
            return ''
        for line in stream:
            row = json.loads(line)
            if row.get('type') != 'message' or row.get('id') != message_id:
                continue
            message = row.get('message') or {}
            if message.get('role') != 'assistant':
                return ''
            return '\n\n'.join(b['text'] for b in message.get('content', [])
                               if isinstance(b, dict) and b.get('type') == 'text'
                               and isinstance(b.get('text'), str))[:limit]
    return ''


def pi_fields(home, record, snippet_limit, detail_limit):
    text = ''
    if record.get('sessionFile') and record.get('messageId'):
        try:
            path = Path(record['sessionFile']).resolve()
            if path.suffix == '.jsonl' and (home / '.pi/agent/sessions').resolve() in path.parents:
                text = _reply(path, record['sessionId'], record['messageId'], path.stat().st_mtime_ns, detail_limit)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    sid = sha256(record['sessionId'].encode()).hexdigest()[:16]
    fields = {'id': f"pi:{record['pid']}:{sid}", 'state': record['state'], 'since': record['updated'],
              'turnId': record['turnId'], 'finishedAt': record['finishedAt'],
              'err': '回合失败' if record.get('failed') else '',
              'snippet': text[:snippet_limit], 'detail': text, 'detailFmt': 'md'}
    if record['state'] in ('running', 'waiting'):
        prompt = None
        if record['state'] == 'waiting':
            kind = {'select': 'choice', 'confirm': 'approval'}.get(record.get('promptKind'), 'input')
            prompt = (kind, fields['id'], record.get('promptId') or record['updated'])
        fields.update(activity(record.get('startedAt'), completed=record.get('completedTools'),
                               tool=record.get('currentTool'), prompt=prompt), err='', finishedAt=0)
    return fields
