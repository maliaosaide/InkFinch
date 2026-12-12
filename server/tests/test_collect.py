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
        self.enterContext(patch.object(collect, '_pane_map', return_value={}))
        self.enterContext(patch.object(collect, '_cwd_of', return_value=self.cwd))
        self.enterContext(patch.object(collect.subprocess, 'run', side_effect=self.ps))

    def ps(self, args, **kwargs):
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

    def test_dsh_ids_do_not_depend_on_title(self):
        for name in ('session-one', 'session-two'):
            folder = self.home / '.dsh' / 'sessions' / 'profile' / name
            folder.mkdir(parents=True)
            (folder / 'session.v4.jsonl.zstd').touch()
        with patch.object(collect, '_decompress', return_value=''):
            rows = collect.scan()
        self.assertEqual(len({r['id'] for r in rows}), 2)
