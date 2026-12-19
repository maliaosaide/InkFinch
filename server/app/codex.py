"""Codex 桌面端：只读本地会话索引、最新回合和已结束回合，不把 app-server 当成会话。"""

import json
import sqlite3
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path

from .progress import activity


# 看板和完成通知认同一批会话：Codex 桌面端里用户自己的、未归档的线程；子任务和其他来源不算。
_DESKTOP_THREADS = "t.originator = 'Codex Desktop' AND t.thread_source = 'user' AND t.archived = 0"

# 只读最新一轮的可见回复。新回合还没输出时，不能把上一轮的答案带过来。
# {window} 由调用方填：最近有活动的，或 App Server 确认运行时 active 的（不限时间）。
_DESKTOP_TURNS = f"""
SELECT t.id, t.name, t.title, t.cwd, r.turn_id, r.status, r.completed_at,
       r.started_at, t.updated_at,
       (SELECT item_json FROM history.thread_items
        WHERE thread_id = t.id AND turn_id = r.turn_id AND item_type = 'agentMessage'
        ORDER BY rollout_ordinal DESC LIMIT 1) AS message,
       CASE WHEN r.status='inProgress' THEN (
         SELECT json_object('type', item_type, 'ordinal', rollout_ordinal,
                            'status', CASE WHEN json_valid(item_json) THEN json_extract(item_json, '$.status') END)
         FROM history.thread_items WHERE thread_id=t.id AND turn_id=r.turn_id
         ORDER BY rollout_ordinal DESC LIMIT 1) END AS latest,
       CASE WHEN r.status='inProgress' THEN (
         SELECT COUNT(*) FROM history.thread_items WHERE thread_id=t.id AND turn_id=r.turn_id
           AND item_type IN ('commandExecution','mcpToolCall','fileChange','collabAgentToolCall')
           AND json_valid(item_json) AND json_extract(item_json, '$.status') IN ('completed','failed')) END AS completed_tools
FROM threads t JOIN history.thread_turns r ON r.thread_id = t.id AND r.turn_id = (
    SELECT turn_id FROM history.thread_turns WHERE thread_id = t.id
    ORDER BY rollout_ordinal DESC LIMIT 1
)
WHERE {_DESKTOP_THREADS}
  AND ({{window}})
"""

# 最近有活动的线程；运行时 active 的线程由宿主快照按 ID 补进来，两条路径同样受归属和归档过滤。
# 仅出现在 loaded 列表里的空闲历史线程不是活动，不能据此补行。
_RECENT = "t.updated_at >= :since AND (r.completed_at IS NULL OR r.completed_at >= :since)"
_ACTIVE = "t.id IN (SELECT value FROM json_each(:active))"
# 索引里最新回合仍在进行的主会话不限更新时间：后台并行运行、没被前台展示或共享连接加载时也要显示。
# 仅用于看板展示；录音资格仍须宿主确认同一线程已加载、空闲且末轮一致。
_RUNNING = "r.status = 'inProgress'"

# 通知用：时间窗内每个已结束的回合各一行，两次轮询之间连着完成多轮、或直接失败都不会漏。
# 只取状态和时间，不碰 thread_items 里的消息正文。
_DESKTOP_COMPLETIONS = f"""
SELECT t.id, t.name, t.title, t.cwd, r.turn_id, r.status, r.completed_at
FROM threads t JOIN history.thread_turns r ON r.thread_id = t.id
WHERE {_DESKTOP_THREADS}
  AND r.status IN ('completed', 'failed') AND r.completed_at >= :since
"""


@contextmanager
def _desktop_db(home):
    """只读打开桌面端的本地索引。没安装、被占用或版本不兼容时抛 sqlite3.Error，由调用方决定要不要吞掉。"""
    root = home / '.codex'
    state = (root / 'state_5.sqlite').as_uri() + '?mode=ro'
    history = (root / 'thread_history_1.sqlite').as_uri() + '?mode=ro'
    with closing(sqlite3.connect(state, uri=True, timeout=0.2)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only = ON')
        db.execute('ATTACH DATABASE ? AS history', (history,))
        yield db


def _thread_title(name, title, cwd):
    return name or title or Path(cwd or '').name or 'Codex'


def desktop_rows(home, since, snippet_max, detail_max, conversation_key=None, targets=None, active=(), on_busy=None):
    """active 是 App Server 确认运行时 status.type=active 的线程 ID。索引确认仍在运行的主会话、
    或运行时 active 的会话，即使最近没有索引活动或没被共享连接加载也一并给出；
    空闲的 loaded 历史线程不算。来源、归属、归档和公开内容仍只认本地索引。"""
    active = frozenset(active)
    params = {'since': since}
    window = f"({_RECENT}) OR {_RUNNING}"
    if active:
        params['active'] = json.dumps(sorted(active))
        window += " OR " + _ACTIVE
    try:
        with _desktop_db(home) as db:
            turns = db.execute(_DESKTOP_TURNS.format(window=window), params).fetchall()
    except sqlite3.Error as error:
        if on_busy and getattr(error, 'sqlite_errorcode', 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            on_busy()
        return  # 未安装、数据库忙或版本不兼容时，不影响其他工具。

    for turn in turns:
        try:
            message = json.loads(turn['message'] or '{}')
        except ValueError:
            message = {}
        text = message.get('text') if isinstance(message, dict) else None
        body = text.strip()[:detail_max] if isinstance(text, str) else ''
        status = turn['status']
        runtime_active = turn['id'] in active
        running = status == 'inProgress' or runtime_active
        if runtime_active and status != 'inProgress':
            # 运行时已开始新回合而索引还没追上：不能把上一轮的答案当成当前回复。
            body = ''
        cwd = turn['cwd'] or ''
        title = _thread_title(turn['name'], turn['title'], cwd)
        ended = (turn['completed_at'] or 0) * 1000
        row = {
            'id': 'codex-desktop:' + sha256(turn['id'].encode()).hexdigest()[:16],
            'kind': 'CODEX', 'tty': '', 'cwd': cwd, 'title': title, 'hint': '桌面端',
            'state': 'running' if running else 'idle',
            'err': '回合失败' if status == 'failed' and not running else '',
            'snippet': body[:snippet_max], 'detail': body, 'detailFmt': 'md',
            'pending': [], 'subs': [], 'pane': '', 'since': ended or (turn['started_at'] or turn['updated_at']) * 1000,
            'turnId': sha256(turn['turn_id'].encode()).hexdigest()[:16],
            'finishedAt': ended if not running and status in ('completed', 'failed') else 0,
        }
        if running:
            latest = json.loads(turn['latest'] or '{}')
            kind = latest.get('type')
            phase = '正在处理任务'
            if latest.get('status') == 'inProgress':
                phase = {'commandExecution': '正在执行命令', 'fileChange': '正在修改文件',
                         'collabAgentToolCall': '正在协调子任务', 'mcpToolCall': '正在调用工具'}.get(kind, phase)
            prompt = None
            # 只认运行中且最后一项仍为结构化问题。回答后出现的后续步骤会解除等待。
            if (kind == 'agentMessage' and isinstance(message, dict)
                    and isinstance(message.get('questions'), list) and message['questions']):
                prompt = ('choice', row['id'], latest['ordinal'])
            row.update(activity((turn['started_at'] or 0) * 1000, phase,
                                completed=turn['completed_tools'], prompt=prompt))
        if conversation_key:
            row['conversationKey'] = conversation_key('codex', turn['id'])
            if targets is not None:
                # 原始 ID 仅供本机核实会话与回合，不能混入交给手机的行。
                targets.append(dict(row, threadId=turn['id'], desktopTurnId=turn['turn_id']))
        yield row


def desktop_completions(home, since):
    """[since, ...) 内 Codex 桌面端已结束的回合，最旧在前；同一秒按 thread_id、turn_id 排。

    只供本机的通知轮询用：返回完整线程和回合 ID 供调用方去重，不能原样进 API。
    数据库缺失、被占用或版本不兼容时抛 sqlite3.Error，调用方据此区分「查询失败」和「没有新回合」。
    """
    with _desktop_db(home) as db:
        turns = db.execute(_DESKTOP_COMPLETIONS, {'since': since}).fetchall()
    done = [{'thread_id': t['id'], 'turn_id': t['turn_id'], 'completed_at': int(t['completed_at']),
             'title': _thread_title(t['name'], t['title'], t['cwd']), 'failed': t['status'] == 'failed'}
            for t in turns]
    return sorted(done, key=lambda t: (t['completed_at'], t['thread_id'], t['turn_id']))
