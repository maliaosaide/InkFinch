import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app import collect, mac_notify, terminal_focus


def stamp(second):
    return datetime.fromtimestamp(second, timezone.utc).isoformat()


def user(index, second):
    return dict(type='USER_INPUT', source='USER_EXPLICIT', step_index=index, created_at=stamp(second),
                status='DONE', content='private input')


def reply(index, second, text, **extra):
    return dict(type='PLANNER_RESPONSE', source='MODEL', step_index=index, created_at=stamp(second),
                status='DONE', content=text, thinking='private reasoning', **extra)


class AgyTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / '.gemini/antigravity-cli'
        (self.root / 'presence').mkdir(parents=True)
        self.db = self.root / 'conversation_summaries.db'
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('''CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY, status TEXT, not_fully_idle NUMERIC, killed NUMERIC,
                nesting_depth INTEGER, parent_conversation_id TEXT, step_count INTEGER,
                last_modified_time DATETIME, last_user_input_step_index INTEGER, last_user_input_time DATETIME)''')
        self.a, self.b = str(uuid4()), str(uuid4())
        self.owners = {20: [self.a], 30: [self.b]}
        self.agents = [collect._Agent(str(pid), f'ttys{pid:03d}', 'agy', 100, '/same') for pid in self.owners]
        self.enterContext(patch.object(collect, 'HOME', self.home))
        self.enterContext(patch.object(collect, '_ps_agents', return_value=self.agents))
        self.enterContext(patch.object(collect, '_pane_map', return_value=({}, set())))
        self.enterContext(patch.object(collect, 'desktop_rows', return_value=[]))
        for sid in [self.a, self.b]:
            (self.root / 'presence' / (sid + '.lock')).touch()
            self.log(sid).parent.mkdir(parents=True)

    def log(self, sid):
        return self.root / 'brain' / sid / '.system_generated/logs/transcript_full.jsonl'

    def save(self, sid, events, modified, state='IDLE', busy=0, killed=0, parent='', count=None):
        path = self.log(sid)
        path.write_text(''.join(json.dumps(e) + '\n' for e in events))
        os.utime(path, (modified, modified))
        last_input = next(e for e in reversed(events) if e['type'] == 'USER_INPUT')
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('INSERT OR REPLACE INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (sid, 'CASCADE_RUN_STATUS_' + state, busy, killed, int(bool(parent)), parent,
                        count if count is not None else len(events), stamp(modified),
                        last_input['step_index'] or -1, last_input['created_at']))
            db.commit()

    def mock_owners(self):
        from app import agy
        self.enterContext(patch.object(agy, '_processes', return_value={20: 100, 30: 100}))

        def handles(*args, **kwargs):
            lines = []
            for pid, ids in self.owners.items():
                lines.extend([f'p{pid}', 'cagy', 'f3', 'tDIR', 'n' + str(self.root / 'presence')])
                for sid in ids:
                    lines.extend(['f4', 'tREG', 'n' + str(self.root / 'presence' / (sid + '.lock'))])
            return '\n'.join(lines)

        self.enterContext(patch.object(agy, '_open_files', side_effect=handles))

    def test_two_idle_terminals_full_replies_and_completion_time(self):
        text = '完整回复' * 1400
        self.save(self.a, [user(0, 900), reply(1, 910, text)], 1022)
        self.log(self.a).with_name('transcript.jsonl').write_text(json.dumps(reply(1, 910, 'short')) + '\n')
        self.save(self.b, [user(0, 900), reply(1, 900, 'other')], 920)
        self.mock_owners()
        rows = collect.scan()
        self.assertEqual([r['state'] for r in rows], ['idle', 'idle'])
        self.assertEqual([r['detail'] for r in rows], [text, 'other'])
        self.assertEqual([r['finishedAt'] for r in rows], [1022000, 920000])
        self.assertTrue(all(r['turnId'] and r['detailFmt'] == 'md' for r in rows))
        self.assertNotEqual(rows[0]['id'], rows[1]['id'])
        for private in ['private input', 'private reasoning', self.a, self.b]:
            self.assertNotIn(private, str(rows))

    def test_busy_wal_idle_and_new_turn_never_inherit_old_text(self):
        self.mock_owners()
        self.owners.pop(30)
        self.agents.pop()
        events = [user(0, 900), reply(1, 901, 'old')]
        self.save(self.a, events, 902)
        old, = collect.scan()
        events.extend([user(2, 930), reply(3, 935, 'tool plan', tool_calls=[{'args': 'private'}])])
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute('SELECT * FROM conversation_summaries').fetchall()
            self.save(self.a, events, 937, state='RUNNING', busy=1, count=3)
            busy, = collect.scan()
            self.assertEqual((busy['state'], busy['finishedAt']), ('running', 0))
            self.assertIn('正在', busy['progress']['phase'])
            for private in ('old', 'private', 'tool plan'):
                self.assertNotIn(private, str(busy))
            self.assertNotEqual(busy['turnId'], old['turnId'])
            self.save(self.a, events, 940)
            pending, = collect.scan()
            self.assertEqual((pending['finishedAt'], pending['detail']), (0, ''))
            events.append(reply(4, 941, 'new'))
            self.save(self.a, events, 950, busy=1)
            self.assertEqual(collect.scan()[0]['finishedAt'], 0)
            self.save(self.a, events, 952)
            done, = collect.scan()
            self.assertEqual((done['state'], done['detail'], done['turnId']), ('idle', 'new', busy['turnId']))
        self.assertFalse(Path(str(self.db) + '-wal').exists())
        self.assertEqual(collect.scan()[0]['detail'], 'new')
        self.assertFalse(Path(str(self.db) + '-shm').exists())

    def test_running_progress_uses_current_input_when_summary_still_names_previous_turn(self):
        self.mock_owners()
        self.owners.pop(30)
        self.agents.pop()
        events = [user(0, 900), reply(1, 905, 'old answer')]
        self.save(self.a, events, 910, state='RUNNING', busy=1)
        events += [user(2, 952), reply(3, 953, 'internal plan', tool_calls=[{'args': 'secret'}]),
                   dict(reply(4, 955, 'tool result'), type='GENERIC')]
        self.log(self.a).write_text(''.join(json.dumps(e) + '\n' for e in events))
        folder = self.root / 'conversations'
        folder.mkdir()
        with closing(sqlite3.connect(folder / (self.a + '.db'))) as db:
            db.execute('CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, status INTEGER)')
            db.executemany('INSERT INTO steps VALUES (?,?,?)',
                           [(0, 14, 3), (1, 15, 3), (2, 14, 3), (3, 15, 3), (4, 132, 3), (5, 15, 8)])
            db.commit()
            running, = collect.scan()
            self.assertEqual((running['state'], running['since'], running['finishedAt']), ('running', 952000, 0))
            self.assertEqual(running['progress'], {'phase': '正在生成回复', 'startedAt': 952000, 'completedTools': 1})
            for private in ('old answer', 'internal plan', 'tool result', 'secret', 'private'):
                self.assertNotIn(private, str(running))
            db.execute('UPDATE steps SET step_type=132, status=9 WHERE idx=5')
            db.commit()
            waiting, = collect.scan()
            self.assertIn('等待', waiting['progress']['phase'])
            self.assertNotIn('attentionId', waiting)
            self.assertEqual((waiting['turnId'], waiting['finishedAt']), (running['turnId'], 0))
            question = reply(4, 956, '', tool_calls=[{'name': 'ask_question', 'args': 'private'}])
            self.save(self.a, events[:4] + [question], 958, state='RUNNING', busy=1)
            asking, = collect.scan()
            self.assertEqual((asking['state'], asking['attentionKind']), ('waiting', 'choice'))
            self.assertNotIn('private', str(asking))
        events.append(reply(5, 956, 'new answer'))
        self.save(self.a, events, 972)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('UPDATE conversation_summaries SET last_user_input_time=?', (stamp(952.729),))
            db.commit()
        done, = collect.scan()
        self.assertEqual((done['turnId'], done['finishedAt'], done['detail']),
                         (running['turnId'], 972000, 'new answer'))

    def test_no_false_completion_for_cancel_incomplete_or_tool_failure(self):
        self.mock_owners()
        self.owners.pop(30)
        self.agents.pop()
        events = [user(0, 900), reply(1, 901, 'previous'), user(2, 905)]
        for last, flags in [([], {'count': 4}), ([reply(3, 906, 'cancelled')], {'killed': 1}),
                            ([dict(reply(3, 906, 'partial'), status='CANCELED')], {}),
                            ([dict(reply(3, 906, 'tool secret'), type='GENERIC', status='ERROR')], {})]:
            self.save(self.a, events + last, 912, **flags)
            row, = collect.scan()
            self.assertEqual((row['detail'], row['finishedAt'], row['err']), ('', 0, ''))
        self.save(self.a, events + [reply(3, 906, 'ok')], 913)
        with self.log(self.a).open('ab') as f:
            f.write(b'{"type":"USER_INPUT"')
        self.assertFalse(collect.scan()[0].get('finishedAt'))

    def test_native_error_step_omitted_from_transcript_is_a_failure_not_an_empty_reply(self):
        self.mock_owners()
        self.agents.pop()
        self.owners.pop(30)
        self.save(self.a, [user(0, 900), reply(1, 901, 'previous'), user(2, 950)], 972, count=4)
        folder = self.root / 'conversations'
        folder.mkdir()
        with closing(sqlite3.connect(folder / (self.a + '.db'))) as db:
            db.execute('CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, status INTEGER)')
            db.executemany('INSERT INTO steps VALUES (?,?,?)', [(0, 14, 3), (1, 15, 3), (2, 14, 3), (3, 17, 3)])
            db.commit()
            watcher = mac_notify.AgyWatcher()
            with patch.object(collect.agy, 'readings', return_value={}):
                self.assertEqual(watcher.poll(self.home, 940), [])
            row, = collect.scan()
            self.assertEqual((row['err'], row['finishedAt']), ('回合失败', 972000))
            self.assertNotIn('previous', str(row))
            notice, = watcher.poll(self.home, 975)
            self.assertIn('出错', notice['title'])
            self.assertEqual(watcher.poll(self.home, 980), [])
            for code, status in [(17, 6), (17, 12), (132, 7)]:
                db.execute('UPDATE steps SET step_type=?, status=? WHERE idx=3', (code, status))
                db.commit()
                self.assertFalse(collect.scan()[0]['finishedAt'])

    def test_stale_locks_ambiguous_owners_and_subagents_do_not_supply_answers(self):
        self.mock_owners()
        for sid in [self.a, self.b]:
            self.save(sid, [user(0, 900), reply(1, 901, 'reply')], 902)
        for owners in [{}, {20: [self.a, self.b]}, {20: [self.a], 30: [self.a]}]:
            self.owners = owners
            for row in collect.scan():
                self.assertNotEqual(row['state'], 'running')
                self.assertFalse(row.get('detail') or row.get('finishedAt'))
        self.owners = {20: [self.a]}
        self.save(self.a, [user(0, 903), reply(1, 904, 'child')], 905, parent=self.b)
        self.assertFalse(collect.scan()[0]['detail'])
        self.agents.clear()
        self.assertEqual(collect.scan(), [])

    def test_mac_silent_baseline_short_turn_dedupe_and_stale_click(self):
        self.mock_owners()
        for sid in (self.a, self.b):
            self.save(sid, [user(0, 900), reply(1, 901, 'old')], 902)
        watcher = mac_notify.AgyWatcher()
        self.assertEqual(watcher.poll(self.home, 1000), [])
        for sid in (self.a, self.b):
            self.save(sid, [user(0, 900), reply(1, 901, 'old'), user(2, 1001), reply(3, 1001, 'private')], 1002)
        notices = watcher.poll(self.home, 1005)
        self.assertEqual(len(notices), 2)
        self.assertEqual(len({m['id'] for m in notices}), 2)
        self.assertNotIn('private', str(notices))
        self.assertNotIn(self.a, str(notices))
        self.assertEqual(watcher.poll(self.home, 1010), [])
        with patch.object(Path, 'home', return_value=self.home), \
             patch.object(terminal_focus, '_processes', return_value={20: (10, 'ttys020', 'start'), 10: (1, 'ttys020', 'shell')}), \
             patch.object(terminal_focus, '_pane_map', return_value=({}, set())):
            targets = [m['target'].split(':')[1] for m in notices]
            self.assertIn([20, 10], [terminal_focus.terminal_pids(k, 'agy') for k in targets])
            self.owners = {20: [self.b]}
            self.assertEqual([terminal_focus.terminal_pids(k, 'agy') for k in targets], [[], []])
