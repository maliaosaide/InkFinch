import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app import collect


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cwd = str(self.home / '同一目录')
        self.root = self.home / '.claude'
        self.project = self.root / 'projects' / 'project'
        self.project.mkdir(parents=True)
        (self.root / 'sessions').mkdir()
        self.start = time.strftime('%a %b %d %H:%M:%S %Y', time.gmtime(time.time() - 60))
        self.processes = []
        self.enterContext(patch.object(collect, 'HOME', self.home))
        self.panes = {}
        self.enterContext(patch.object(collect, '_cwd_of', return_value=self.cwd))
        self.enterContext(patch.object(collect.subprocess, 'run', side_effect=self.command))

    def command(self, args, **kwargs):
        if args[0] == 'tmux':
            self.assertEqual(args[3], 'list-panes')
            return SimpleNamespace(stdout=self.panes.get(args[2], ''))
        self.assertEqual(args[0], 'ps')
        self.assertIn('lstart=', args[-1])
        lines = [f'{pid} {tty} {self.start} {cmd}' for pid, tty, cmd in self.processes]
        return SimpleNamespace(stdout='\n'.join(lines))

    def register(self, pid, sid, status='idle', start=None):
        record = dict(pid=pid, cwd=self.cwd, procStart=start or self.start, sessionId=sid, status=status)
        (self.root / 'sessions' / f'{pid}.json').write_text(json.dumps(record))

    def transcript(self, sid, text):
        path = self.project / f'{sid}.jsonl'
        line = dict(type='assistant', cwd=self.cwd, message=dict(
            content=[dict(type='text', text=text)], stop_reason='end_turn'))
        path.write_text(json.dumps(line) + '\n')
        return path

    def rows(self):
        return {r['tty']: r for r in collect.scan()}

    def test_simultaneous_starts_clear_and_pending_first_message(self):
        self.processes = [(11, 'ttys001', 'claude'), (12, 'ttys002', 'claude')]
        a, b, c = (str(uuid4()) for _ in range(3))
        self.register(11, a, 'busy')
        self.register(12, b)
        self.transcript(b, 'second')
        first = self.transcript(a, 'first')
        subs = first.with_suffix('') / 'subagents'
        subs.mkdir(parents=True)
        (subs / 'agent-a.meta.json').write_text('{"agentType":"worker"}')
        (subs / 'agent-a.jsonl').touch()
        rows = self.rows()
        self.assertEqual(rows['ttys001']['detail'], 'first')
        self.assertEqual(rows['ttys001']['state'], 'running')
        self.assertEqual(len(rows['ttys001']['subs']), 1)
        self.assertEqual(rows['ttys002']['detail'], 'second')
        self.assertEqual(rows['ttys002']['subs'], [])
        self.assertNotEqual(rows['ttys001']['id'], rows['ttys002']['id'])

        self.register(11, c)
        self.processes.append((13, 'ttys003', 'claude'))
        self.register(13, str(uuid4()))
        pending = self.rows()
        self.assertEqual(pending['ttys001']['detail'], '')
        self.assertEqual(pending['ttys003']['detail'], '')
        self.assertEqual(pending['ttys003']['state'], 'idle')
        self.transcript(c, 'after clear')
        latest = self.rows()
        self.assertEqual(latest['ttys001']['id'], rows['ttys001']['id'])
        self.assertEqual(latest['ttys001']['detail'], 'after clear')
        self.assertEqual(latest['ttys002']['detail'], 'second')
        self.assertEqual(latest['ttys003']['detail'], '')

    def test_claude_progress_and_interruption_preserve_the_last_markdown_reply(self):
        self.processes = [(11, 'ttys001', 'claude')]
        sid = str(uuid4())
        self.register(11, sid)
        answer = '# 完整的标题\n\n' + ('- 可向下翻阅\n' * 800) + '\n```python\nprint(42)\n```'
        path = self.transcript(sid, answer)
        self.enterContext(patch.object(collect, '_pane_map', return_value=({'ttys001': ('sock', '%0')}, set())))
        self.enterContext(patch.object(collect, '_pane_view', return_value=('shell preview', 'raw terminal', False)))

        def append(role, *blocks, **extra):
            with path.open('a') as stream:
                stream.write(json.dumps(dict(type=role, message={'content': blocks}, **extra)) + '\n')

        self.assertEqual(self.rows()['ttys001']['detail'], answer)
        self.register(11, sid, 'busy')
        append('user', {'type': 'text', 'text': 'new request'})
        append('assistant', {'type': 'tool_use', 'name': 'Read', 'id': 'one', 'input': {'path': 'private'}})
        busy = self.rows()['ttys001']
        self.assertIn('Read', busy['progress']['phase'])
        self.assertEqual((busy['detail'], busy['detailFmt'], busy['previousReply']), (answer, 'md', True))
        self.assertNotEqual(busy['snippet'], 'shell preview')
        append('user', {'type': 'text', 'text': '[Request interrupted by user for tool use]'})
        self.register(11, sid, 'idle')
        idle = self.rows()['ttys001']
        self.assertEqual(idle['detail'], answer)
        self.assertNotIn('interrupted', str(idle))
        self.assertFalse(idle['pending'])
        append('assistant', {'type': 'text', 'text': 'internal only'}, isMeta=True)
        self.assertEqual(self.rows()['ttys001']['detail'], answer)
        append('assistant', {'type': 'text', 'text': '## 本轮新回复'})
        current = self.rows()['ttys001']
        self.assertEqual(current['detail'], '## 本轮新回复')
        self.assertFalse(current.get('previousReply'))

    def test_claude_never_uses_control_or_tool_text_as_an_answer(self):
        self.processes = [(11, 'ttys001', 'claude')]
        sid = str(uuid4())
        self.register(11, sid)
        path = self.project / f'{sid}.jsonl'
        events = [dict(type='user', message={'content': 'new request'}),
                  dict(type='assistant', message={'content': [{'type': 'tool_use', 'id': 'one', 'name': 'Bash'}]}),
                  dict(type='user', message={'content': [{'type': 'text', 'text': '[Request interrupted by user]'}]})]
        path.write_text('\n'.join(map(json.dumps, events)))
        row = self.rows()['ttys001']
        self.assertEqual((row['detail'], row['snippet']), ('', ''))
        self.assertFalse(row.get('previousReply'))

    def test_closed_continuity_terminals_disappear_until_reattached(self):
        self.processes = [(11, 'ttys000', 'claude'), (12, 'ttys002', 'claude'), (13, 'ttys003', 'claude')]
        for pid, _, _ in self.processes:
            self.register(pid, str(uuid4()))
        tmux = self.root / 'session-continuity' / 'runtime' / 'tmux'
        tmux.mkdir(parents=True)
        first, second = tmux / 'first.sock', tmux / 'second.sock'
        first.touch()
        second.touch()
        self.panes[str(first)] = '/dev/ttys000|%0|11|0\n'
        self.panes[str(second)] = '/dev/ttys003|%0|13|0\n'
        view = self.enterContext(patch.object(collect, '_pane_view', return_value=('', '', False)))
        self.assertEqual(set(self.rows()), {'ttys002'})
        view.assert_not_called()

        self.panes[str(first)] = '/dev/ttys000|%0|11|1\n'
        self.assertEqual(set(self.rows()), {'ttys000', 'ttys002'})
        view.assert_called_once_with(str(first), '%0')
        self.panes[str(second)] = '/dev/ttys003|%0|13|\n'
        self.assertEqual(len(self.rows()), 3)  # 无法确认连接数时不隐藏

    def test_detached_personal_tmux_remains_visible(self):
        self.processes = [(11, 'ttys001', 'claude')]
        self.register(11, str(uuid4()))
        self.enterContext(patch.object(collect.os.path, 'exists', return_value=True))
        default = f'/tmp/tmux-{collect.os.getuid()}/default'
        self.panes[default] = '/dev/ttys001|%1|11|0\n'
        self.enterContext(patch.object(collect, '_pane_view', return_value=('live', 'live', False)))
        self.assertEqual(self.rows()['ttys001']['pane'], 'live')

    def test_pi_registration_binds_process_session_and_public_message(self):
        self.processes = [(11, 'ttys001', 'node /some/path/pi/cli.js')]
        receipt = self.home / '.agentdesk/pi/11.json'
        receipt.parent.mkdir(parents=True)
        path = self.home / '.pi/agent/sessions/project/test.jsonl'
        path.parent.mkdir(parents=True)
        path.write_text('\n'.join(map(json.dumps, [
            {'type': 'session', 'id': 'first'},
            {'type': 'message', 'id': 'one', 'message': {'role': 'assistant', 'content': [
                {'type': 'thinking', 'thinking': 'private'}, {'type': 'text', 'text': 'visible'}]}},
            {'type': 'message', 'id': 'two', 'message': {'role': 'user', 'content': 'private'}},
        ])))
        state = dict(pid=11, sessionId='first', started=self.start, sessionFile=str(path),
                     messageId='one', state='idle', turnId='turn', updated=5000, finishedAt=5000)
        receipt.write_text(json.dumps(state))
        entry = self.rows()['ttys001']
        self.assertEqual((entry['kind'], entry['detail'], entry['finishedAt']), ('PI', 'visible', 5000))
        self.assertNotIn('private', str(entry))
        receipt.write_text(json.dumps(dict(state, messageId='two')))
        self.assertEqual(self.rows()['ttys001']['detail'], '')
        receipt.write_text(json.dumps(dict(state, sessionId='other')))
        other = self.rows()['ttys001']
        self.assertEqual(other['detail'], '')
        self.assertNotEqual(other['id'], entry['id'])
        receipt.write_text(json.dumps(dict(state, started='stale')))
        self.assertEqual(self.rows(), {})

    def test_cli_process_filter(self):
        names = ('codex', 'agy', 'pi', 'opencode', 'gemini', 'kimi')
        self.processes = [(i, f'ttys{i:03}', f'/usr/local/bin/{name}') for i, name in enumerate(names, 1)]
        self.assertCountEqual([row['kind'] for row in collect.scan()], ['CODEX', 'AGY', 'PI'])

    def test_codex_desktop_app_server_is_not_a_terminal(self):
        self.processes = [(11, '??', '/Applications/ChatGPT.app/bin/codex -c setting=value app-server'),
                          (12, 'ttys002', '/path/to/codex -c setting=value')]
        self.assertEqual(set(self.rows()), {'ttys002'})

    def test_process_identity_and_non_claude_isolation(self):
        self.processes = [(11, '??', '/path/to/versioned-cli'), (12, 'ttys002', 'codex'),
                          (13, 'ttys003', 'claude'), (14, 'ttys004', 'zsh')]
        sid = str(uuid4())
        self.register(11, sid)
        self.register(13, sid, start='Sat Jan 01 00:00:00 2000')
        self.transcript(sid, 'registered only')
        rows = self.rows()
        self.assertEqual(set(rows), {'', 'ttys002', 'ttys003'})
        self.assertEqual(rows['']['detail'], 'registered only')
        self.assertEqual(rows['ttys002']['detail'], '')
        self.assertEqual(rows['ttys003']['detail'], '')
        self.processes.pop(0)
        remaining = self.rows()
        self.assertNotIn('', remaining)
        self.assertEqual(remaining['ttys003']['detail'], '')

    def test_unregistered_terminal_does_not_borrow_history(self):
        self.processes = [(11, 'ttys001', 'claude')]
        self.transcript(str(uuid4()), 'one possible legacy session')
        self.assertEqual(self.rows()['ttys001']['detail'], 'one possible legacy session')
        self.transcript(str(uuid4()), 'ambiguous')
        self.assertEqual(self.rows()['ttys001']['detail'], '')

    def test_dsh_resume_and_rename_never_extend_the_activity_window(self):
        folder = self.home / '.dsh/sessions/profile/session-history'
        folder.mkdir(parents=True)
        path = folder / 'session.v4.jsonl.zstd'
        path.touch()
        now = int(time.time())
        end = (now - 599) * 1000
        events = [
            {'type': 'turn/end', 'time': end, 'data': {'turn': 1, 'reason': {'kind': 'completed'}}},
            {'type': 'session/end-seed', 'time': now * 1000, 'data': {}},
            {'type': 'session/title', 'time': now * 1000, 'data': {'title': 'renamed'}},
        ]
        clock = self.enterContext(patch.object(collect.time, 'time', return_value=now))
        decompress = self.enterContext(patch.object(collect, '_decompress', return_value='\n'.join(map(json.dumps, events))))
        row, = collect.scan()
        self.assertEqual((row['title'], row['since'], row['finishedAt']), ('renamed', end, end))
        clock.return_value += 2
        self.assertEqual(collect.scan(), [])  # 文件和缓存仍是新的，真实回合已过期。
        decompress.assert_called_once()

        events.append({'type': 'turn/start', 'time': (now + 2) * 1000, 'data': {'turn': 2}})
        path.write_bytes(b'new turn')
        decompress.return_value = '\n'.join(map(json.dumps, events))
        resumed, = collect.scan()
        self.assertEqual((resumed['id'], resumed['state'], resumed['finishedAt']), (row['id'], 'running', 0))

    def test_dsh_live_running_session_outside_window_is_visible_without_old_reply(self):
        folder = self.home / '.dsh/sessions/profile/session-background'
        folder.mkdir(parents=True)
        (folder / 'session.v4.jsonl.zstd').touch()
        now = int(time.time())
        old = (now - 3600) * 1000
        events = [
            {'type': 'session/title', 'time': old, 'data': {'title': '后台并行会话'}},
            {'type': 'turn/start', 'time': old, 'data': {'turn': 1}},
            {'type': 'assistant/message', 'time': old + 1, 'data': {'message': {'content': [{'type': 'text', 'text': '上一轮答案'}]}}},
            {'type': 'turn/end', 'time': old + 2, 'data': {'turn': 1, 'reason': {'kind': 'completed'}}},
        ]
        with patch.object(collect.time, 'time', return_value=now), \
                patch.object(collect, '_decompress', return_value='\n'.join(map(json.dumps, events))):
            self.assertEqual(collect.scan(), [])       # 旧空闲历史不展示。
            self.assertEqual(collect.scan(dsh_active=['session-other']), [])  # 只认宿主点名的会话。
            row, = collect.scan(dsh_active=['session-background'])
        self.assertEqual((row['title'], row['state'], row['turnId']), ('后台并行会话', 'running', '1'))
        # 运行时说还在跑、日志还停在上一轮：不能把旧答案或旧完成时间当成这一轮。
        self.assertEqual((row['detail'], row['snippet'], row['err'], row['finishedAt'], row.get('progress')),
                         ('', '', '', 0, None))
        self.assertNotIn('session-background', json.dumps({k: v for k, v in row.items() if k != 'conversationKey'}))
        # 没有运行时确认时仍按原时间窗过滤，已结束的后台会话不会永久留在看板上。
        with patch.object(collect.time, 'time', return_value=now), \
                patch.object(collect, '_decompress', return_value='\n'.join(map(json.dumps, events))):
            self.assertEqual(collect.scan(), [])

    def test_dsh_restored_history_and_empty_sessions_are_not_recent(self):
        now = int(time.time() * 1000)
        logs = {
            'history': [{'type': 'turn/end', 'time': now - 86_400_000, 'data': {'turn': 0}},
                        {'type': 'session/end-seed', 'time': now, 'data': {}}],
            'empty': [{'type': 'session', 'time': now}],
            'active': [{'type': 'turn/start', 'time': now - 700_000, 'data': {'turn': 0}},
                       {'type': 'tool/result', 'time': now - 1000}],
        }
        for name in logs:
            folder = self.home / '.dsh/sessions/profile' / ('session-' + name)
            folder.mkdir(parents=True)
            (folder / 'session.v4.jsonl.zstd').touch()

        def decompress(path):
            return '\n'.join(map(json.dumps, logs[path.parent.name.removeprefix('session-')]))

        with patch.object(collect, '_decompress', side_effect=decompress):
            self.assertEqual([(r['state'], r['since']) for r in collect.scan()], [('running', now - 1000)])

    def test_dsh_short_turn_cancel_and_failure_use_the_actual_end_time(self):
        self.enterContext(patch.object(collect.time, 'time', return_value=5))
        folder = self.home / '.dsh/sessions/profile/session-test'
        folder.mkdir(parents=True)
        path = folder / 'session.v4.jsonl.zstd'
        events = []

        def row(*changes):
            events.extend(changes)
            path.write_bytes(b'x' * len(events))
            with patch.object(collect, '_decompress', return_value='\n'.join(map(json.dumps, events))):
                result, = collect.scan()
                return result

        first = row({'type': 'turn/start', 'time': 1000, 'data': {'turn': 0}},
                    {'type': 'turn/end', 'time': 1200, 'data': {'turn': 0, 'reason': {'kind': 'completed'}}},
                    {'type': 'session/title', 'time': 1800, 'data': {'title': 'renamed'}})
        self.assertTrue(first['turnId'])
        self.assertEqual((first['state'], first['finishedAt'], first['err']), ('idle', 1200, ''))
        busy = row({'type': 'turn/start', 'time': 2000, 'data': {'turn': 1}})
        self.assertNotEqual(first['turnId'], busy['turnId'])
        self.assertEqual((busy['state'], busy['finishedAt']), ('running', 0))
        cancelled = row({'type': 'turn/end', 'time': 2100, 'data': {'turn': 1, 'reason': {'kind': 'aborted'}}})
        self.assertEqual((cancelled['turnId'], cancelled['finishedAt'], cancelled['err']),
                         (busy['turnId'], 0, ''))
        failed = row({'type': 'turn/start', 'time': 3000, 'data': {'turn': 2}},
                     {'type': 'turn/end', 'time': 3200, 'data': {'turn': 2, 'reason': {'kind': 'failed'}}})
        self.assertEqual((failed['finishedAt'], failed['err']), (3200, 'failed'))
        running = row({'type': 'turn/start', 'time': 4000, 'data': {'turn': 3}})
        self.assertEqual((running['finishedAt'], running['err']), (0, ''))

    def test_dsh_ids_do_not_depend_on_title(self):
        for name in ('session-one', 'session-two'):
            folder = self.home / '.dsh' / 'sessions' / 'profile' / name
            folder.mkdir(parents=True)
            (folder / 'session.v4.jsonl.zstd').touch()
        log = '\n'.join(map(json.dumps, [
            {'type': 'session/title', 'data': {'title': 'same'}},
            {'type': 'turn/start', 'time': int(time.time() * 1000), 'data': {'turn': 0}},
        ]))
        with patch.object(collect, '_decompress', return_value=log):
            rows = collect.scan()
        self.assertEqual(len({r['id'] for r in rows}), 2)
