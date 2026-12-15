"""Mac 看板、手机和管理统计只能消费同一个后台实例的会话快照。"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app import collect, config, main, voice
from app.replies import ReplyLedger, ReplyService


class SharedBoardTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, 'VOICE_DIR', root / 'voice'))
        config.voice_dir(create=True)
        ledger = ReplyLedger(root / 'voice' / 'test.db')
        self.addCleanup(ledger.close)
        self.replies = ReplyService(ledger)
        self.key = self.replies.conversation_key('claude', 'private-session')
        self.scan = self.enterContext(patch.object(collect, 'scan', return_value=[{
            'id': 'claude:123:456', 'kind': 'CC', 'state': 'running', 'conversationKey': self.key,
            'title': '当前会话', 'detail': '本机正文', 'err': ''}]))
        self.board = voice.BoardState(self.replies)
        self.enterContext(patch.object(main.app.state, 'management', SimpleNamespace(board=self.board), create=True))
        self.enterContext(patch.object(main, 'load_config', return_value={'token': 'fixture'}))
        self.enterContext(patch.object(voice, 'load_config', return_value={'pollSec': 20}))
        self.phone = self.enterContext(TestClient(voice.build_voice_app(
            Mock(), self.replies, self.board, voice.Transcriptions())))

    def test_same_snapshot_but_only_phone_has_reply_capabilities(self):
        lease = self.replies.register({'tool': 'claude', 'sessionId': 'private-session',
                                       'turnId': 'private-revision', 'idle': True})
        phone = self.phone.get('/v1/board').json()
        local = json.loads(main.api_rows('fixture').body)
        self.assertEqual(self.scan.call_count, 1)
        self.assertEqual(phone['revision'], local['revision'])
        self.assertTrue(phone['rows'][0]['reply']['canSend'])
        self.assertEqual(local['rows'][0]['state'], 'idle')
        for secret in [self.key, 'private-revision', 'replyRef', phone['rows'][0]['reply']['replyRef']]:
            self.assertNotIn(secret, json.dumps(local))
        self.replies.report({**lease, 'state': 'waiting', 'kind': 'approval', 'turnId': 'private-revision'})
        changed = json.loads(main.api_rows('fixture').body)
        self.assertNotEqual(local['revision'], changed['revision'])
        self.assertEqual(changed['rows'][0]['attentionKind'], 'approval')
        self.assertNotIn('reply', self.scan.return_value[0])

    def test_before_and_after_restart_never_share_a_revision(self):
        previous = self.phone.get('/v1/board').json()['revision']
        restarted = voice.BoardState(self.replies)
        self.assertNotEqual(previous, restarted.refresh().revision)

    def test_empty_board_and_scan_failure_are_distinct(self):
        self.scan.return_value = []
        previous = self.phone.get('/v1/board').json()
        self.scan.side_effect = OSError('private error')
        failed = self.phone.get('/v1/board').json()
        self.assertNotEqual(previous['revision'], failed['revision'])
        self.assertEqual(failed['collectError'], '采集暂时不可用')
        self.scan.side_effect = None
        self.assertNotEqual(failed['revision'], self.phone.get('/v1/board').json()['revision'])

    def test_only_runtime_active_snapshot_flows_to_the_shared_collector(self):
        codex = Mock()
        loaded = frozenset(['private-loaded-idle', 'private-active'])
        active = frozenset(['private-active'])
        codex.snapshot.return_value = (loaded, active)
        board = voice.BoardState(self.replies, codex)
        board.refresh()
        self.assertEqual(self.scan.call_args.kwargs['codex_active'], active)
        self.assertNotIn('codex_loaded', self.scan.call_args.kwargs)
        self.assertNotIn('private-loaded-idle', str(self.scan.call_args))
        codex.update.assert_called_once_with([])
        codex.set_notify.assert_called_once()
        codex.set_notify.call_args.args[0]()
        board.refresh(max_age=5)
        self.assertEqual(self.scan.call_count, 2)

    def test_busy_codex_index_only_retains_already_loaded_read_only_rows(self):
        adapter = Mock()
        loaded = frozenset({'host-private'})
        adapter.snapshot.return_value = (loaded, frozenset())
        board = voice.BoardState(self.replies, adapter)
        key = self.replies.conversation_key('codex', 'host-private')
        self.replies.register({'tool': 'codex', 'sessionId': 'host-private', 'turnId': 'rev', 'idle': True})
        row = dict(kind='CODEX', id='row', state='idle', turnId='rev', detail='unchanged', conversationKey=key)

        def source(_, *, codex_targets, on_codex_busy, **kwargs):
            if self.scan.call_count == 1:
                codex_targets.append(dict(row, threadId='host-private', desktopTurnId='turn-private'))
                return [row]
            on_codex_busy()
            return []

        self.scan.side_effect = source
        self.assertTrue(board.refresh().rows[0]['reply']['canSend'])
        busy = board.refresh()
        adapter.update.assert_called_with(None)
        self.assertIn('索引忙', busy.error)
        self.assertEqual(busy.rows[0]['detail'], 'unchanged')
        self.assertFalse(busy.rows[0]['reply']['canSend'])
        self.assertNotIn('turnRevision', busy.rows[0])
        self.assertNotIn('host-private', str(busy.rows))
        adapter.snapshot.return_value = (frozenset(), frozenset())
        self.assertEqual(board.refresh().rows, [])

    def test_stale_pi_registration_cannot_enable_the_new_turn(self):
        key = self.replies.conversation_key('pi', 'private-pi')
        self.replies.register({'tool': 'pi', 'sessionId': 'private-pi', 'turnId': 'old', 'idle': True})
        self.scan.return_value = [{'kind': 'PI', 'state': 'idle', 'conversationKey': key, 'turnId': 'new'}]
        row = self.phone.get('/v1/board').json()['rows'][0]
        self.assertFalse(row['reply']['canSend'])
        self.assertIsNone(row['reply']['replyRef'])
