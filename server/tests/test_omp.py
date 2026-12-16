"""OMP 宿主接入：注册读取、采集识别、回复绑定、等待提醒与终端定位。全部在临时 HOME 下。"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app import board, collect, config, terminal_focus as focus
from app.mac_hooks import omp_event
from app.omp_sessions import omp_fields, omp_record
from app.replies import ReplyError, ReplyLedger, ReplyService


def record(**changes):
    base = {'pid': 123, 'started': 'Wed Dec 16 09:00:00 2026', 'sessionId': 'session-omp',
            'turnId': 'turn-one', 'finishedAt': 0, 'failed': False,
            'sessionFile': None, 'messageId': '', 'startedAt': 0, 'completedTools': 0,
            'currentTool': '', 'promptId': '', 'promptKind': '', 'state': 'idle', 'updated': 1000}
    return dict(base, **changes)


class OmpSessionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir='/tmp')))
        self.sid = '01a27e3e-1bce-7430-a304-d300d1e36fb1'
        self.path = self.home / f'.omp/agent/sessions/project/2026-12-16T09-45-29-294Z_{self.sid}.jsonl'
        self.path.parent.mkdir(parents=True)
        rows = [
            {'type': 'title', 'title': 'private title'},
            {'type': 'session', 'id': self.sid, 'version': 3, 'cwd': '/private/project'},
            {'type': 'model_change', 'id': 'm', 'parentId': None},
            {'type': 'message', 'id': 'u1', 'parentId': 'm', 'message': {'role': 'user', 'content': [{'type': 'text', 'text': 'private prompt'}]}},
            {'type': 'message', 'id': 'a1', 'parentId': 'u1', 'message': {'role': 'assistant', 'stopReason': 'stop',
                'content': [{'type': 'thinking', 'thinking': 'private thought'}, {'type': 'text', 'text': '## 完整回复'},
                            {'type': 'text', 'text': '第二段 **Markdown**'}]}},
            {'type': 'message', 'id': 'tool-result', 'parentId': 'a1', 'message': {'role': 'toolResult', 'content': [{'type': 'text', 'text': 'private tool'}]}},
            {'type': 'message', 'id': 'a2', 'parentId': 'tool-result', 'message': {'role': 'assistant', 'content': '字符串正文'}},
        ]
        self.path.write_text('\n'.join(json.dumps(row, ensure_ascii=False) for row in rows) + '\n', encoding='utf-8')

    def test_reads_omp_layout_with_title_slot_and_only_selected_assistant(self):
        self.enterContext(patch.object(config, 'VOICE_DIR', self.home / '.agentdesk/voice'))
        config.voice_dir(create=True)
        self.enterContext(patch.object(__import__('app.replies', fromlist=['_server_secret']), 'voice_dir', lambda create=False: config.voice_dir(create)))
        rec = record(sessionId=self.sid, sessionFile=str(self.path), messageId='a1', state='idle', finishedAt=555)
        # 进程启动时间是 UTC 的 ps lstart，整数和规范字符串都能核对。
        import calendar, time
        start = calendar.timegm(time.strptime(rec['started'], '%a %b %d %H:%M:%S %Y'))
        reg = self.home / '.agentdesk/omp/123.json'
        reg.parent.mkdir(parents=True)
        reg.write_text(json.dumps(rec))
        self.assertEqual(omp_record(self.home, 123, rec['started'])['messageId'], 'a1')
        self.assertEqual(omp_record(self.home, 123, start)['messageId'], 'a1')
        self.assertIsNone(omp_record(self.home, 123, start + 1))
        self.assertIsNone(omp_record(self.home, 124, rec['started']))
        reg.write_text(json.dumps(dict(rec, state='broken')))
        self.assertIsNone(omp_record(self.home, 123, start))

        fields = omp_fields(self.home, rec, 20, 32000)
        self.assertEqual(fields['id'], 'omp:123:' + __import__('hashlib').sha256(self.sid.encode()).hexdigest()[:16])
        self.assertEqual(fields['state'], 'idle')
        self.assertEqual(fields['detail'], '## 完整回复\n\n第二段 **Markdown**')
        self.assertEqual(fields['snippet'], '## 完整回复\n\n第二段 **Markd')
        self.assertEqual(fields['detailFmt'], 'md')
        self.assertEqual(fields['finishedAt'], 555)
        self.assertEqual(fields['err'], '')
        # 其他消息、用户正文、思考块和工具结果都不能冒充最终回复。
        self.assertNotIn('private', json.dumps(fields, ensure_ascii=False))
        self.assertEqual(omp_fields(self.home, dict(rec, messageId='a2'), 20, 100)['detail'], '字符串正文')
        for wrong in ('u1', 'tool-result', 'missing', ''):
            self.assertEqual(omp_fields(self.home, dict(rec, messageId=wrong), 20, 100)['detail'], '')

    def test_refuses_paths_outside_session_roots_and_mismatched_header(self):
        outside = self.home / 'elsewhere/private.jsonl'
        outside.parent.mkdir()
        outside.write_bytes(self.path.read_bytes())
        rec = record(sessionId=self.sid, sessionFile=str(outside), messageId='a1')
        self.assertEqual(omp_fields(self.home, rec, 20, 100)['detail'], '')
        link = self.path.parent / 'linked.jsonl'
        link.symlink_to(outside)
        self.assertEqual(omp_fields(self.home, dict(rec, sessionFile=str(link)), 20, 100)['detail'], '')
        # 命名 profile 的会话目录也是 OMP 自己的位置。
        prof = self.home / '.omp/profiles/work/agent/sessions/p'
        prof.mkdir(parents=True)
        copy = prof / 'one.jsonl'
        copy.write_bytes(self.path.read_bytes())
        self.assertEqual(omp_fields(self.home, dict(rec, sessionFile=str(copy)), 20, 100)['detail'], '## 完整回复\n\n第二段 **Markdown**')
        # 会话头 ID 必须匹配登记；仅有同名 message id 不够。
        self.assertEqual(omp_fields(self.home, dict(rec, sessionId='another', sessionFile=str(self.path)), 20, 100)['detail'], '')

    def test_running_waiting_failed_and_legacy_prompt_shapes(self):
        rec = record(state='running', startedAt=777, completedTools=2, currentTool='edit', messageId='')
        fields = omp_fields(self.home, rec, 20, 100)
        self.assertEqual(fields['state'], 'running')
        self.assertEqual(fields['progress'], {'phase': '正在调用工具 · edit', 'startedAt': 777, 'completedTools': 2})
        self.assertNotIn('err', fields) if fields.get('err') else None
        waiting = omp_fields(self.home, record(state='waiting', startedAt=777, promptId='approval:a1', promptKind='approval', currentTool='bash', completedTools=1), 20, 100)
        self.assertEqual((waiting['state'], waiting['attentionKind'], waiting['progress']['phase']), ('waiting', 'approval', '需要你确认'))
        self.assertEqual(waiting['finishedAt'], 0)
        self.assertTrue(waiting['attentionId'])
        asking = omp_fields(self.home, record(state='waiting', promptId='ask:c1', promptKind='input'), 20, 100)
        self.assertEqual((asking['attentionKind'], asking['progress']['phase']), ('input', '需要你输入'))
        legacy = omp_fields(self.home, record(state='waiting', promptId='p', promptKind='confirm'), 20, 100)
        self.assertEqual(legacy['attentionKind'], 'approval')
        failed = omp_fields(self.home, record(state='idle', failed=True, finishedAt=999), 20, 100)
        self.assertEqual((failed['err'], failed['finishedAt'], failed['state']), ('回合失败', 999, 'idle'))
        # 请求 ID 不直接出现在看板，只给不可逆派生标识。
        self.assertNotIn('approval:a1', json.dumps(waiting, ensure_ascii=False))


class OmpCollectTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir='/tmp')))
        self.cwd = str(self.home / '项目')
        self.start = 'Wed Dec 16 09:00:00 2026'
        self.enterContext(patch.object(collect, 'HOME', self.home))
        self.enterContext(patch.object(collect, '_cwd_of', return_value=self.cwd))
        self.enterContext(patch.object(collect, '_pane_map', return_value=({}, set())))
        self.processes = []

    def command(self, args, **kwargs):
        self.assertEqual(args[0], 'ps')
        return SimpleNamespace(stdout='\n'.join(f'{pid} {tty} {self.start} {cmd}' for pid, tty, cmd in self.processes))

    def write_record(self, **changes):
        path = self.home / '.agentdesk/omp/123.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        data = record(started=self.start)
        data.update(changes)
        path.write_text(json.dumps(data))
        return path

    def test_omp_process_only_listed_when_registered_main_is_verified(self):
        self.enterContext(patch.object(collect.subprocess, 'run', side_effect=self.command))
        session = self.home / '.omp/agent/sessions/project/one.jsonl'
        session.parent.mkdir(parents=True)
        session.write_text('\n'.join(json.dumps(row, ensure_ascii=False) for row in [
            {'type': 'title'}, {'type': 'session', 'id': 'session-omp'},
            {'type': 'message', 'id': 'a1', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'OMP 的 **回复**'}]}},
        ]) + '\n')
        key = lambda tool, sid: tool + ':' + sid

        self.processes = [(123, 'ttys007', '/opt/homebrew/bin/omp')]
        self.assertEqual(collect.scan(key), [])   # 未加载墨雀扩展的 OMP 不冒充可观测会话。
        self.write_record(sessionId='session-omp', sessionFile=str(session), messageId='a1', turnId='turn-one',
                          state='waiting', promptId='ask:t1', promptKind='input', startedAt=111, completedTools=1, currentTool='ask')
        row = {r['tty']: r for r in collect.scan(key)}['ttys007']
        self.assertEqual((row['kind'], row['state'], row['attentionKind'], row['detailFmt']), ('OMP', 'waiting', 'input', 'md'))
        self.assertEqual(row['conversationKey'], 'omp:session-omp')
        self.assertEqual(row['detail'], 'OMP 的 **回复**')
        self.assertEqual(row['progress']['phase'], '需要你输入')
        self.assertEqual(row['progress']['completedTools'], 1)
        self.assertEqual(row['progress']['startedAt'], 111)
        self.assertTrue(row['id'].startswith('omp:123:'))

        # npm/bun 启动器的进程名不是 omp；仍由匹配 pid+启动时间的扩展登记识别。
        self.processes = [(123, 'ttys007', '/opt/homebrew/bin/bun /Users/x/omp/dist/cli.js')]
        row = collect.scan(key)[0]
        self.assertEqual((row['kind'], row['conversationKey']), ('OMP', 'omp:session-omp'))

    def test_stale_pid_or_non_tty_registration_is_not_collected(self):
        self.enterContext(patch.object(collect.subprocess, 'run', side_effect=self.command))
        self.write_record(started='Wed Dec 16 09:00:01 2026', sessionId='session-omp')
        self.processes = [(123, 'ttys007', '/opt/homebrew/bin/omp')]
        self.assertEqual(collect.scan(), [])
        self.write_record(sessionId='session-omp')
        self.processes = [(123, '??', '/opt/homebrew/bin/omp __omp_worker_daemon')]
        self.assertEqual(collect.scan(), [])
        # 普通 node 进程不是 OMP 的官方运行时形态；只有 bun/node 中明确带有效 OMP 登记的才算。
        self.processes = [(456, 'ttys008', 'node server.js')]
        self.assertNotIn('OMP', [row['kind'] for row in collect.scan()])


class OmpReplyBoardTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir='/tmp')))
        self.voice = self.home / 'voice'
        self.enterContext(patch.object(config, 'VOICE_DIR', self.voice))
        import app.replies as replies_module
        self.enterContext(patch.object(replies_module, 'voice_dir', lambda create=False: config.voice_dir(create)))
        config.voice_dir(create=True)
        self.ledger = ReplyLedger(self.voice / 'replies.db')
        self.addCleanup(self.ledger.close)
        self.service = ReplyService(self.ledger)
        self.sid = str(uuid4())
        self.instance = self.service.register({'tool': 'omp', 'sessionId': self.sid, 'turnId': 'turn-one', 'idle': True})
        self.key = self.service.conversation_key('omp', self.sid)

    def observe(self, **changes):
        return self.service.report(dict({'instanceId': self.instance['instanceId'], 'nonce': self.instance['nonce'],
                                         'turnId': 'turn-one', 'idle': False, 'editorEmpty': True, 'state': 'running'}, **changes))

    def row(self):
        fields = omp_fields(self.home, record(sessionId=self.sid, turnId='turn-one', state='running', startedAt=100), 20, 100)
        fields.update(kind='OMP', title='项目', conversationKey=self.key)
        return fields

    def test_omp_identity_and_reply_roundtrip(self):
        self.assertNotEqual(self.key, self.service.conversation_key('pi', self.sid))
        binding = self.service.bindings()[self.key]
        self.assertTrue(binding['canSend'])
        # 另一个工具的相同 sessionId 不冲突，会话密钥域也不同。
        self.service.register({'tool': 'pi', 'sessionId': self.sid, 'turnId': 'turn-one', 'idle': True})
        self.sid2 = str(uuid4())
        msg = str(uuid4())
        body = {'messageId': msg, 'conversationKey': self.key, 'replyRef': binding['replyRef'],
                'turnRevision': 'turn-one', 'text': '继续'}
        self.assertEqual(self.service.submit('dev', body)['status'], 'accepted')
        poll = dict({'instanceId': self.instance['instanceId'], 'nonce': self.instance['nonce'],
                     'turnId': 'turn-one', 'idle': True, 'editorEmpty': True, 'state': 'idle'})
        claimed = self.service.poll(poll)
        self.assertEqual((claimed['messageId'], claimed['text']), (msg, '继续'))
        self.assertEqual(self.service.ack({**poll, 'messageId': msg, 'ticket': claimed['ticket'], 'outcome': 'confirmed'}), {'ok': True})
        self.assertEqual(self.service.poll(poll), {'messageId': None})   # 确认后同一票据不会再次交给插件。

    def test_waiting_outcomes_and_live_overlay_on_collected_row(self):
        row = self.row()
        self.observe(state='waiting', kind='approval', turnId='turn-one')
        raw = self.service.board_state()[0]
        b, live = self.service.board_state()
        board._decorate([row], b, live)
        self.assertEqual((row['state'], row['attentionKind'], row['reply']['canSend']), ('waiting', 'approval', False))
        self.assertIn('等待输入', row['reply']['reason'])
        self.assertEqual(row['progress']['phase'], '需要你确认')
        counts = board.Snapshot('r', [row], 'qwen', None, __import__('collections').Counter({'omp': 1})).host_counts('omp')
        self.assertEqual((counts['visible'], counts['registered'], counts['ready']), (1, 1, 0))
        self.assertEqual(counts['blocked'], {'等待输入': 1})

        self.observe(state='idle', idle=True, outcome='completed')
        row = self.row()
        b, live = self.service.board_state()
        board._decorate([row], b, live)
        self.assertEqual((row['state'], row['outcome'], row['reply']['canSend'], row['err']), ('idle', 'completed', True, ''))

        self.observe(state='idle', idle=True, outcome='failed')
        row = self.row()
        b, live = self.service.board_state()
        board._decorate([row], b, live)
        self.assertEqual((row['outcome'], row['err']), ('failed', '回合失败'))

        self.observe(state='idle', idle=True, outcome='interrupted')
        row = self.row()
        b, live = self.service.board_state()
        board._decorate([row], b, live)
        self.assertEqual((row['outcome'], row['err'], row['reply']['canSend']), ('interrupted', '', True))
        # wait/kind/outcome 必须和状态匹配，伪造字段被拒。
        for bad in ({'state': 'idle', 'idle': True, 'kind': 'approval'}, {'state': 'waiting', 'kind': 'approval', 'outcome': 'failed'}, {'state': 'busy'}):
            with self.assertRaises(ReplyError):
                self.observe(**bad)


class OmpNotificationFocusTests(unittest.TestCase):
    def test_notification_targets_omp_and_never_turns_or_body(self):
        payload = dict(pid=5, started='start', sessionId='one-private', turnId='turn-a')
        first = omp_event(payload)
        second = omp_event(dict(payload, turnId='turn-b', failed=True))
        self.assertTrue(first['id'].startswith('omp:'))
        self.assertTrue(first['target'].startswith('omp:'))
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(first['target'], second['target'])
        self.assertEqual(first['title'], 'OMP · 已完成')
        self.assertEqual(second['title'], 'OMP · 出错')
        self.assertNotIn('private', json.dumps(first, ensure_ascii=False))
        self.assertIsNone(omp_event({}))

    def test_terminal_focus_reads_only_omp_registry_and_checks_process_identity(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(dir='/tmp')))
        path = home / '.agentdesk/omp/20.json'
        path.parent.mkdir(parents=True)
        rec = record(pid=20, sessionId='alpha', started='started', state='idle', updated=1, finishedAt=1)
        path.write_text(json.dumps(rec))
        procs = {20: (10, 'ttys001', 'started'), 10: (1, 'ttys001', 'shell'), 1: (0, '??', 'init')}
        with patch.object(focus, '_processes', return_value=procs), patch.object(Path, 'home', return_value=home), \
                patch.object(focus, '_pane_map', return_value=({}, set())):
            key = focus.pi_key(rec)
            self.assertEqual(focus.terminal_pids(key, 'omp'), [20, 10])
            # pi 只扫自己的目录，不会拿 OMP 登记去打开 pi 的终端。
            self.assertEqual(focus.terminal_pids(key, 'pi'), [])
            path.write_text(json.dumps(dict(rec, sessionId='beta')))
            self.assertEqual(focus.terminal_pids(key, 'omp'), [])
            path.write_text(json.dumps(dict(rec, pid=21)))
            self.assertEqual(focus.terminal_pids(key, 'omp'), [])

    def test_omp_notification_focus_prefers_vscode_then_apple_terminal_by_tty(self):
        with patch.object(focus, 'terminal_pids', return_value=[20, 10]), \
                patch.object(focus, 'vscode_target', return_value='/tmp/matched') as vscode, \
                patch.object(focus, '_apple_terminal') as apple, \
                patch.object(focus.subprocess, 'run') as run:
            self.assertEqual(focus.focus_terminal('key', 'omp'), '已向 VS Code 请求定位原终端')
            vscode.assert_called_once()
            apple.assert_not_called()
        with patch.object(focus, 'terminal_pids', return_value=[20, 10]), \
                patch.object(focus, 'vscode_target', return_value=None) as vscode, \
                patch.object(focus, '_apple_terminal', return_value='/dev/ttys001') as apple, \
                patch.object(focus.subprocess, 'run') as run:
            run.return_value.stdout = 'selected\n'
            self.assertEqual(focus.focus_terminal('key', 'omp'), '已在系统终端中定位原标签页')
            vscode.assert_called_once()
            apple.assert_called_once_with([20, 10])
            self.assertEqual(run.call_args.args[0], ['/usr/bin/osascript', '-', '/dev/ttys001'])
            self.assertNotIn('do script', run.call_args.kwargs['input'].lower())


if __name__ == '__main__':
    unittest.main()
