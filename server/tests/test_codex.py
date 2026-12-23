import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from app import collect
from app.codex import desktop_completions


class CodexDesktopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.home = home
        self.enterContext(patch.object(collect, 'HOME', home))
        self.enterContext(patch.object(collect, '_ps_agents', return_value=[]))
        self.enterContext(patch.object(collect, '_pane_map', return_value=({}, set())))
        self.root = home / '.codex'
        self.root.mkdir()
        self.now = int(time.time())

    def setup_databases(self):
        self.state = self.enterContext(closing(sqlite3.connect(self.root / 'state_5.sqlite', isolation_level=None)))
        self.history = self.enterContext(closing(sqlite3.connect(self.root / 'thread_history_1.sqlite', isolation_level=None)))
        self.state.execute('''CREATE TABLE threads (id, originator, thread_source, archived,
                              cwd, title, name, updated_at)''')
        self.history.execute('''CREATE TABLE thread_turns (thread_id, turn_id, rollout_ordinal,
                                status, started_at, completed_at)''')
        self.history.execute('''CREATE TABLE thread_items (thread_id, turn_id, rollout_ordinal,
                                item_type, item_json)''')

    def add_thread(self, tid, origin='Codex Desktop', source='user', archived=0, age=0):
        self.state.execute('INSERT INTO threads VALUES (?,?,?,?,?,?,?,?)',
                           (tid, origin, source, archived, '/project', 'same title', '', self.now - age))
        self.history.execute('INSERT INTO thread_turns VALUES (?,?,?,?,?,?)',
                             (tid, 'one', 1, 'completed', self.now - age - 2, self.now - age))

    def add_turn(self, tid, turn, order, status, completed):
        self.history.execute('INSERT INTO thread_turns VALUES (?,?,?,?,?,?)',
                             (tid, turn, order, status, completed - 2, completed))

    def item(self, tid, turn, order, kind, text):
        self.history.execute('INSERT INTO thread_items VALUES (?,?,?,?,?)',
                             (tid, turn, order, kind, json.dumps({'text': text})))

    def test_only_recent_desktop_user_threads_and_public_responses(self):
        self.setup_databases()
        self.add_thread('a')
        self.add_thread('b')
        self.add_thread('child', source='subagent')
        self.add_thread('other', origin='codex_cli_rs')
        self.add_thread('archived', archived=1)
        self.add_thread('old', age=3600)
        self.item('a', 'one', 2, 'agentMessage', 'draft')
        self.item('a', 'one', 3, 'agentMessage', 'final')
        self.item('a', 'one', 4, 'reasoning', 'private')
        self.item('b', 'one', 2, 'agentMessage', 'second')
        rows = collect.scan()
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r['id'] for r in rows}), 2)
        self.assertEqual({r['detail'] for r in rows}, {'final', 'second'})
        self.assertTrue(all(r['state'] == 'idle' and r['finishedAt'] == self.now * 1000 for r in rows))

    def test_rename_and_next_turn_preserve_thread_but_not_old_reply(self):
        self.setup_databases()
        self.add_thread('a')
        self.item('a', 'one', 2, 'agentMessage', 'old reply')
        first, = collect.scan()
        self.state.execute("UPDATE threads SET name='renamed'")
        self.history.execute("INSERT INTO thread_turns VALUES ('a','two',3,'inProgress',NULL,NULL)")
        busy, = collect.scan()
        self.assertEqual((busy['id'], busy['title']), (first['id'], 'renamed'))
        self.assertNotEqual(first['turnId'], busy['turnId'])
        self.assertEqual(busy['since'], self.now * 1000)
        self.assertEqual((busy['state'], busy['finishedAt'], busy['detail']), ('running', 0, ''))
        self.item('a', 'two', 4, 'agentMessage', 'new reply')
        for status in ('completed', 'failed', 'interrupted'):
            self.history.execute("UPDATE thread_turns SET status=?, completed_at=? WHERE turn_id='two'",
                                 (status, self.now))
            row, = collect.scan()
            self.assertEqual((row['state'], row['turnId'], row['detail']), ('idle', busy['turnId'], 'new reply'))
            self.assertEqual(bool(row['err']), status == 'failed')
            self.assertEqual(bool(row['finishedAt']), status != 'interrupted')

    def test_segmented_rollout_keeps_thread_identity_and_finishes_on_the_current_turn(self):
        self.setup_databases()
        tid = '0195f0aa-1111-7111-8111-00000000000a'
        segment = '0195f0aa-2222-7222-8222-00000000000b'
        self.add_thread(tid, age=7200)
        self.item(tid, 'one', 2, 'agentMessage', 'old reply')
        self.state.execute('ALTER TABLE threads ADD COLUMN rollout_path TEXT')
        path = f'/sessions/rollout-2026-12-18T20-47-26-{tid}_{segment}.jsonl'
        self.state.execute('UPDATE threads SET rollout_path=?', (path,))
        self.history.execute("INSERT INTO thread_turns VALUES (?,'current',3,'inProgress',?,NULL)",
                             (segment, self.now - 3300))
        self.history.execute("INSERT INTO thread_items VALUES (?,'current',4,'commandExecution',?)",
                             (segment, '{"status":"completed"}'))
        self.history.execute("INSERT INTO thread_items VALUES (?,'current',5,'mcpToolCall',?)",
                             (segment, '{"status":"inProgress"}'))
        running, = collect.scan()
        self.assertEqual(running['state'], 'running')
        self.assertEqual(running['progress']['completedTools'], 1)
        self.assertEqual(running['progress']['phase'], '正在调用工具')
        self.assertEqual((running['detail'], running['finishedAt']), ('', 0))

        self.item(segment, 'current', 6, 'agentMessage', 'final reply')
        self.history.execute("UPDATE thread_turns SET status='completed', completed_at=? WHERE thread_id=?",
                             (self.now, segment))
        targets = []
        with patch.object(collect.time, 'time', return_value=self.now + 1800):
            done, = collect.scan(lambda tool, sid: 'opaque', codex_targets=targets)
        self.assertEqual((done['id'], done['turnId']), (running['id'], running['turnId']))
        self.assertEqual((done['state'], done['detail'], done['finishedAt']),
                         ('idle', 'final reply', self.now * 1000))
        self.assertEqual((targets[0]['threadId'], targets[0]['desktopTurnId']), (tid, 'current'))
        self.assertNotIn(tid, str(done))
        self.assertNotIn(segment, str(done))
        self.assertEqual(desktop_completions(self.home, self.now), [
            dict(thread_id=tid, turn_id='current', completed_at=self.now, title='same title', failed=False)])
        self.assertEqual([t['turn_id'] for t in desktop_completions(self.home, 0)], ['one', 'current'])
        self.state.execute('UPDATE threads SET updated_at=?', (self.now + 1801,))
        with patch.object(collect.time, 'time', return_value=self.now + 1801):
            self.assertEqual(collect.scan(), [])

    def test_rollout_segment_must_belong_to_this_thread_and_not_be_another_thread(self):
        self.setup_databases()
        tid = '0195f0aa-1111-7111-8111-00000000000a'
        other = '0195f0aa-2222-7222-8222-00000000000b'
        segment = '0195f0aa-3333-7333-8333-00000000000c'
        self.add_thread(tid)
        self.add_thread(other, source='subagent')
        self.add_turn(segment, 'foreign', 2, 'failed', self.now)
        self.item(tid, 'one', 2, 'agentMessage', 'original')
        self.state.execute('ALTER TABLE threads ADD COLUMN rollout_path TEXT')
        for suffix in (f'{other}_{segment}', f'{tid}_{other}', f'{tid}_invalid', tid):
            with self.subTest(suffix=suffix):
                path = f'/sessions/rollout-2026-12-18T20-47-26-{suffix}.jsonl'
                self.state.execute('UPDATE threads SET rollout_path=? WHERE id=?', (path, tid))
                row, = collect.scan()
                self.assertEqual(row['detail'], 'original')
                turn, = desktop_completions(self.home, self.now)
                self.assertEqual((turn['thread_id'], turn['turn_id']), (tid, 'one'))

    def test_voice_targets_keep_host_ids_out_of_both_board_responses(self):
        self.setup_databases()
        self.add_thread('private-desktop-id')
        self.add_turn('private-desktop-id', 'private-turn-id', 3, 'completed', self.now)
        targets = []
        row, = collect.scan(lambda tool, sid: 'opaque-' + tool, codex_targets=targets)
        self.assertEqual(row['conversationKey'], 'opaque-codex')
        target, = targets
        self.assertEqual((target['threadId'], target['desktopTurnId'], target['turnId']),
                         ('private-desktop-id', 'private-turn-id', row['turnId']))
        public, = collect.scan()
        self.assertNotIn('conversationKey', public)
        for data in (public, row):
            self.assertNotIn('private-desktop-id', str(data))
            self.assertNotIn('private-turn-id', str(data))

    def test_only_recent_running_or_runtime_active_threads_appear_using_index_provenance(self):
        self.setup_databases()
        recent, old, busy, race = 'id-recent', 'id-old', 'id-busy', 'id-race'
        self.add_thread(recent)
        self.add_thread(old, age=3600)
        self.item(old, 'one', 2, 'agentMessage', 'old reply')
        self.add_thread('id-archived', archived=1, age=3600)
        self.add_thread('id-cli', origin='codex_cli_rs', age=3600)
        self.add_thread('id-sub', source='subagent', age=3600)
        self.add_thread(busy, age=3600)
        self.history.execute("INSERT INTO thread_turns VALUES (?,'live',3,'inProgress',?,NULL)",
                             (busy, self.now - 3600))
        self.add_thread(race, age=3600)
        self.item(race, 'one', 2, 'agentMessage', 'old reply')
        self.history.execute("UPDATE thread_turns SET status='failed' WHERE thread_id=?", (race,))
        # 旧的空闲线程即使仍在 loaded 列表里也不该出现；后台并行运行的主会话由索引 inProgress 保留，
        # 不需要等共享连接加载，也不受 30 分钟时间窗限制。
        self.assertEqual({r['title'] for r in collect.scan()}, {'same title'})
        self.assertEqual(len(collect.scan()), 2)
        self.assertEqual(len(collect.scan(codex_active=())), 2)
        # 本地索引还没写入新回合时，运行时的 active 也不能把上一轮答案或失败标记带出来。
        targets = []

        def key(tool, sid):   # 与服务一致：会话键由 ID 派生，不含原 ID。
            return 'key-' + sha256(sid.encode()).hexdigest()[:8]
        # old 是空闲的已加载历史线程，不在运行时 active 集合里。
        active = {busy, race, 'id-archived', 'id-cli', 'id-sub', 'id-missing'}
        rows = collect.scan(key, codex_targets=targets, codex_active=active)
        by_id = {r['id']: r for r in rows}
        self.assertEqual(len(rows), len(by_id))                # 同一线程只出一行
        shown = {t['threadId']: by_id[t['id']] for t in targets}
        # 即使混入归档、CLI、子任务和索引外 ID，也仍只显示近期线程与通过来源过滤的 active 线程。
        self.assertEqual(set(shown), {recent, busy, race})
        self.assertEqual({tid: r['state'] for tid, r in shown.items()},
                         {recent: 'idle', busy: 'running', race: 'running'})
        self.assertEqual((shown[recent]['detail'], shown[recent]['conversationKey']),
                         ('', key('codex', recent)))
        self.assertEqual((shown[race]['detail'], shown[race]['snippet'], shown[race]['err'], shown[race]['finishedAt']),
                         ('', '', '', 0))
        self.assertEqual({t['threadId']: t['desktopTurnId'] for t in targets},
                         {recent: 'one', busy: 'live', race: 'one'})
        # 公开扫描同样过滤，两种行里都没有原始线程 ID。
        public = collect.scan(codex_active=active)
        self.assertEqual(len(public), 3)
        self.assertTrue(all('conversationKey' not in r for r in public))
        for data in (rows, public):
            self.assertNotIn('old reply', str(data))
            for tid in active | {old}:
                self.assertNotIn(tid, str(data))

    def test_indexed_running_thread_not_loaded_is_visible_but_not_a_voice_target(self):
        self.setup_databases()
        self.add_thread('background', age=7200)
        self.item('background', 'one', 2, 'agentMessage', '旧答案')
        self.add_turn('background', 'two', 3, 'inProgress', self.now - 1800)
        self.history.execute("UPDATE thread_turns SET completed_at=NULL WHERE thread_id='background' AND turn_id='two'")
        targets = []
        rows = collect.scan(lambda tool, sid: 'opaque-' + tool, codex_targets=targets, codex_active=())
        row, = rows
        self.assertEqual((row['state'], row['title'], row['finishedAt'], row['detail'], row['err']),
                         ('running', 'same title', 0, '', ''))
        target, = targets
        self.assertEqual((target['threadId'], target['desktopTurnId'], target['state']),
                         ('background', 'two', 'running'))
        # 仅索引可见不等于可投递：没有宿主加载确认时不会成为空闲录音目标。
        self.assertNotIn('background', json.dumps(rows))

    def test_active_progress_and_only_the_current_unanswered_question(self):
        self.setup_databases()
        self.add_thread('a')
        self.add_turn('a', 'live', 3, 'inProgress', self.now)
        def add(order, kind, **fields):
            self.history.execute('INSERT INTO thread_items VALUES (?,?,?,?,?)',
                                 ('a', 'live', order, kind, json.dumps(fields)))
            return collect.scan()[0]
        add(4, 'commandExecution', status='completed', command='private')
        row = add(5, 'mcpToolCall', status='inProgress', arguments='private')
        self.assertEqual(row['progress']['completedTools'], 1)
        self.assertNotIn('private', str(row))
        self.assertNotIn('attentionId', row)
        ask = add(6, 'agentMessage', questions=[{'title': 'private', 'options': ['1', '2']}])
        self.assertEqual((ask['state'], ask['attentionKind']), ('waiting', 'choice'))
        self.assertNotIn('private', str(ask))
        self.assertEqual(collect.scan()[0]['attentionId'], ask['attentionId'])
        self.assertNotIn('attentionId', add(7, 'reasoning', text='private'))
        add(8, 'agentMessage', questions=[{'options': ['1', '2']}])
        self.history.execute("UPDATE thread_turns SET status='completed' WHERE turn_id='live'")
        self.assertNotIn('attentionId', collect.scan()[0])

    def test_missing_or_incompatible_storage_does_not_create_files_or_break_scan(self):
        self.assertEqual(collect.scan(), [])
        self.assertEqual(list(self.root.iterdir()), [])
        (self.root / 'state_5.sqlite').touch()
        self.assertEqual(collect.scan(), [])
        self.assertFalse((self.root / 'thread_history_1.sqlite').exists())
        (self.root / 'thread_history_1.sqlite').touch()
        self.assertEqual(collect.scan(), [])

    def test_completions_list_every_finished_turn_in_window_oldest_first(self):
        self.setup_databases()
        a, b = '0195f0aa-1111-7111-8111-00000000000a', '0195f0aa-2222-7222-8222-00000000000b'
        excluded = ('0195f0aa-3333-7333-8333-00000000000c', '0195f0aa-4444-7444-8444-00000000000d',
                    '0195f0aa-5555-7555-8555-00000000000e')
        self.add_thread(a)
        self.add_thread(b)
        self.add_thread(excluded[0], source='subagent')
        self.add_thread(excluded[1], origin='codex_cli_rs')
        self.add_thread(excluded[2], archived=1)
        self.state.execute("UPDATE threads SET name='renamed' WHERE id=?", (a,))
        self.add_turn(a, 'turn-old', 2, 'completed', self.now - 100)
        self.add_turn(a, 'turn-failed', 3, 'failed', self.now - 20)
        self.add_turn(a, 'turn-busy', 4, 'inProgress', self.now - 10)
        self.add_turn(a, 'turn-stopped', 5, 'interrupted', self.now - 10)
        self.add_turn(a, 'turn-again', 6, 'completed', self.now - 5)
        self.item(a, 'turn-again', 7, 'agentMessage', 'private reply')
        now = self.now
        done = desktop_completions(self.home, now - 30)
        self.assertEqual(done, [
            {'thread_id': a, 'turn_id': 'turn-failed', 'completed_at': now - 20, 'title': 'renamed', 'failed': True},
            {'thread_id': a, 'turn_id': 'turn-again', 'completed_at': now - 5, 'title': 'renamed', 'failed': False},
            {'thread_id': a, 'turn_id': 'one', 'completed_at': now, 'title': 'renamed', 'failed': False},
            {'thread_id': b, 'turn_id': 'one', 'completed_at': now, 'title': 'same title', 'failed': False},
        ])
        self.assertTrue(all(type(c['completed_at']) is int for c in done))
        # 起点是闭区间：正好落在 since 上的回合要回来，由调用方按 ID 去重。
        self.assertEqual(desktop_completions(self.home, now - 20)[0]['turn_id'], 'turn-failed')
        self.assertEqual([c['turn_id'] for c in desktop_completions(self.home, now - 19)],
                         ['turn-again', 'one', 'one'])
        self.assertEqual(desktop_completions(self.home, now + 1), [])
        # 看板行的任何字段都不带原始线程/回合 ID，完成记录里的标题和看板一致。
        raw = {a, b, *excluded} | {c['turn_id'] for c in done}
        rows = collect.scan()
        self.assertEqual(len(rows), 2)
        self.assertEqual({c['thread_id']: c['title'] for c in done},
                         {a: 'renamed', b: 'same title'})
        self.assertEqual({r['title'] for r in rows}, {'renamed', 'same title'})
        for row in rows:
            for value in row.values():
                self.assertFalse(any(i in str(value) for i in raw), row)

    def test_completions_order_ties_by_thread_and_turn_id(self):
        self.setup_databases()
        self.add_thread('z-thread')
        self.add_thread('a-thread')
        self.add_turn('a-thread', 'turn-2', 2, 'completed', self.now)
        self.add_turn('a-thread', 'turn-1', 3, 'completed', self.now)
        self.add_turn('z-thread', 'turn-9', 2, 'failed', self.now - 1)
        self.assertEqual([(c['thread_id'], c['turn_id']) for c in desktop_completions(self.home, 0)],
                         [('z-thread', 'turn-9'), ('a-thread', 'one'), ('a-thread', 'turn-1'),
                          ('a-thread', 'turn-2'), ('z-thread', 'one')])

    def test_completions_raise_on_missing_or_incompatible_storage_without_creating_files(self):
        with self.assertRaises(sqlite3.Error):
            desktop_completions(self.home, 0)
        self.assertEqual(list(self.root.iterdir()), [])
        (self.root / 'state_5.sqlite').touch()
        with self.assertRaises(sqlite3.Error):
            desktop_completions(self.home, 0)
        self.assertFalse((self.root / 'thread_history_1.sqlite').exists())
        (self.root / 'thread_history_1.sqlite').touch()
        with self.assertRaises(sqlite3.Error):  # 空库：还没有表
            desktop_completions(self.home, 0)
        (self.root / 'state_5.sqlite').write_bytes(b'not a sqlite file' * 20)
        with self.assertRaises(sqlite3.Error):
            desktop_completions(self.home, 0)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ['state_5.sqlite', 'thread_history_1.sqlite'])

    def test_completions_raise_on_busy_database_while_board_keeps_scanning(self):
        self.setup_databases()
        self.add_thread('a')
        self.state.execute('BEGIN EXCLUSIVE')
        with self.assertRaises(sqlite3.Error):
            desktop_completions(self.home, 0)
        busy = []
        self.assertEqual(collect.scan(on_codex_busy=lambda: busy.append(True)), [])
        self.assertEqual(busy, [True])
        self.state.execute('ROLLBACK')
        self.assertEqual([(c['thread_id'], c['failed']) for c in desktop_completions(self.home, 0)],
                         [('a', False)])
