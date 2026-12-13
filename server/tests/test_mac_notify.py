import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

from app.mac_notify import CodexWatcher


def turn(thread, number, when, failed=False):
    return dict(thread_id=thread, turn_id=str(number), completed_at=when,
                title='同名会话', failed=failed)


class MacNotificationTests(unittest.TestCase):
    def setUp(self):
        self.home = Path('/fixture')
        self.watcher = CodexWatcher()
        self.read = self.enterContext(patch('app.mac_notify.desktop_completions'))

    def test_silent_baseline_and_simultaneous_same_title_and_same_second(self):
        old = turn('a', 1, 1000)
        self.read.return_value = [old]
        self.assertEqual(self.watcher.poll(self.home, 1000), [])
        self.read.return_value = [old, turn('a', 2, 1000), turn('b', 2, 1000), turn('a', 3, 1002, True)]
        events = self.watcher.poll(self.home, 1005)
        self.assertEqual([e['target'] for e in events], ['codex:a', 'codex:b', 'codex:a'])
        self.assertEqual(len({e['id'] for e in events}), 3)
        self.assertIn('失败', events[-1]['title'])
        self.assertEqual(self.watcher.poll(self.home, 1010), [])

    def test_busy_database_and_missing_snapshot_do_not_duplicate_or_skip(self):
        first, late = turn('a', 1, 1010), turn('b', 1, 1007)
        self.read.side_effect = [[], sqlite3.OperationalError(), [first], [], [late, first]]
        self.watcher.poll(self.home, 1000)
        with self.assertRaises(sqlite3.OperationalError):
            self.watcher.poll(self.home, 1005)
        self.assertEqual(self.watcher.poll(self.home, 1010)[0]['target'], 'codex:a')
        self.assertEqual(self.watcher.poll(self.home, 1015), [])
        self.assertEqual([e['target'] for e in self.watcher.poll(self.home, 1020)], ['codex:b'])
        self.read.assert_called_with(self.home, 1000)

    def test_first_success_after_failure_is_silent_and_replay_is_bounded(self):
        self.read.side_effect = [sqlite3.OperationalError(), [turn('a', 1, 1100)], []]
        with self.assertRaises(sqlite3.OperationalError):
            self.watcher.poll(self.home, 1000)
        self.assertEqual(self.watcher.poll(self.home, 1100), [])
        self.assertEqual(self.watcher.poll(self.home, 2000), [])
        self.read.assert_called_with(self.home, 1700)
        self.assertEqual(self.watcher.seen, {})
