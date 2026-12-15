import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import collect


class AttentionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(collect, 'HOME', self.home))
        self.enterContext(patch.object(collect, '_pane_map', return_value=({}, set())))
        self.enterContext(patch.object(collect, '_cwd_of', return_value='/fixture'))
        self.enterContext(patch.object(collect, 'desktop_rows', return_value=[]))
        self.now = int(time.time() * 1000)
        self.started = 'Mon Feb 02 03:04:05 2026'
        self.meta = {'sessionId': 'private-id', 'procStart': self.started, 'status': 'busy',
                     'statusUpdatedAt': self.now - 2000}
        self.projects = self.home / 'projects'
        self.projects.mkdir()
        self.enterContext(patch.object(collect, '_claude_sessions', return_value={
            ('42', self.started): (self.projects, self.meta)}))
        self.enterContext(patch.object(collect.subprocess, 'run')).return_value.stdout = (
            f'42 ttys001 {self.started} claude')

    def scan(self):
        row, = collect.scan()
        return row

    def test_claude_wait_without_log_is_actionable_not_idle(self):
        self.meta.update(status='waiting', waitingFor='input needed')
        first = self.scan()
        self.assertEqual((first['state'], first['attentionKind']), ('waiting', 'choice'))
        self.assertNotIn('private-id', str(first))
        self.assertEqual(self.scan()['attentionId'], first['attentionId'])
        self.meta.update(status='busy')
        self.assertNotIn('attentionId', self.scan())
        self.meta.update(status='waiting', waitingFor='permission prompt', statusUpdatedAt=self.now)
        second = self.scan()
        self.assertNotEqual(first['attentionId'], second['attentionId'])
        self.assertEqual(second['attentionKind'], 'approval')
        self.meta.update(status='idle')
        idle = self.scan()
        self.assertNotIn('attentionId', idle)
        self.assertNotIn('progress', idle)

    def test_claude_current_turn_only_and_prompt_resolution(self):
        folder = self.projects / 'fixture'
        folder.mkdir()
        log = folder / 'private-id.jsonl'
        def append(kind, *blocks, end=False):
            event = {'type': kind, 'timestamp': '2026-12-13T09:10:20Z',
                     'message': {'content': blocks, 'stop_reason': 'end_turn' if end else None}}
            with log.open('a') as out:
                out.write(json.dumps(event) + '\n')
        append('user', {'type': 'text', 'text': 'previous task'})
        append('assistant', {'type': 'tool_use', 'id': 'old', 'name': 'AskUserQuestion'})
        append('user', {'type': 'text', 'text': 'new task'})
        append('assistant', {'type': 'tool_use', 'id': 'read', 'name': 'Read'})
        self.assertIn('Read', self.scan()['progress']['phase'])
        append('user', {'type': 'tool_result', 'tool_use_id': 'read'})
        append('assistant', {'type': 'tool_use', 'id': 'choice', 'name': 'AskUserQuestion',
                             'input': {'questions': ['never forward']}})
        self.meta.update(status='waiting', waitingFor='input needed')
        row = self.scan()
        self.assertEqual(row['progress']['completedTools'], 1)
        self.assertEqual(row['pending'], ['AskUserQuestion'])
        self.assertNotIn('never forward', str(row))
        self.assertEqual(row['attentionKind'], 'choice')
        append('user', {'type': 'tool_result', 'tool_use_id': 'choice'})
        self.meta.update(status='busy')
        row = self.scan()
        self.assertNotIn('attentionId', row)
        self.assertEqual(row['progress']['completedTools'], 2)
        append('assistant', {'type': 'text', 'text': 'finished'}, end=True)
        self.meta.update(status='idle')
        row = self.scan()
        self.assertNotIn('progress', row)
        self.assertEqual(row['detail'], 'finished')

    def test_dsh_question_approval_and_response_do_not_finish_turn(self):
        self.enterContext(patch.object(collect, '_ps_agents', return_value=[]))
        folder = self.home / '.dsh/sessions/profile/session-test'
        folder.mkdir(parents=True)
        path = folder / 'session.v4.jsonl.zstd'
        events = []
        def step(kind, **data):
            events.append({'type': kind, 'time': self.now + len(events), 'data': data})
            path.write_bytes(b'x' * len(events))
            with patch.object(collect, '_decompress', return_value='\n'.join(map(json.dumps, events))):
                return self.scan()
        step('turn/start', turn=0)
        step('step/start', turn=0, step=0)
        step('tool/call', callId='one', name='read')
        approval = step('approval/asked', id='A', toolName='read', reason='private')
        self.assertEqual(approval['attentionKind'], 'approval')
        self.assertNotIn('private', str(approval))
        self.assertNotIn('attentionId', step('approval/decided', id='A'))
        step('tool/result', message={'toolCallId': 'one'})
        ask = step('tool/call', callId='two', name='ask_user_question', arguments='private')
        self.assertEqual(ask['attentionKind'], 'choice')
        self.assertNotIn('private', str(ask))
        self.assertEqual(ask['progress']['completedTools'], 1)
        self.assertEqual(ask['progress']['startedAt'], self.now)
        self.assertEqual(ask['finishedAt'], 0)
        resumed = step('tool/result', message={'toolCallId': 'two'})
        self.assertEqual(resumed['state'], 'running')
        self.assertNotIn('attentionId', resumed)
        next_ask = step('tool/call', callId='three', name='ask_user_question')
        self.assertNotEqual(ask['attentionId'], next_ask['attentionId'])
        cancelled = step('turn/end', turn=0, reason={'kind': 'aborted'})
        self.assertNotIn('progress', cancelled)
        self.assertNotIn('attentionId', cancelled)
        self.assertEqual(cancelled['finishedAt'], 0)
        self.assertNotIn('conversationKey', cancelled)
        with patch.object(collect, '_decompress', return_value='\n'.join(map(json.dumps, events))):
            secure, = collect.scan(lambda tool, sid: f'{tool}/{sid}')
        self.assertEqual(secure['conversationKey'], 'dsh/session-test')
        self.assertEqual(secure['turnId'], '0')
