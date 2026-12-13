import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import terminal_focus as focus


class TerminalFocusTests(unittest.TestCase):
    def setUp(self):
        self.key = focus.session_key('session-a')
        self.records = {('20', 'started'): (None, {'sessionId': 'session-a'})}
        self.procs = {20: (10, 'ttys001', 'started'), 10: (1, 'ttys001', 'shell'),
                      1: (0, '??', 'init')}
        self.enterContext(patch.object(focus, '_claude_sessions', return_value=self.records))
        self.enterContext(patch.object(focus, '_processes', return_value=self.procs))
        self.panes = self.enterContext(patch.object(focus, '_pane_map', return_value=({}, set())))

    def test_direct_shell_change_pid_reuse_and_ambiguity(self):
        self.assertEqual(focus.terminal_pids(self.key), [20, 10])
        self.assertEqual(focus.terminal_pids(focus.session_key('different')), [])
        self.records['10', 'shell'] = self.records['20', 'started']
        self.assertEqual(focus.terminal_pids(self.key), [])
        del self.records['10', 'shell']
        self.procs[20] = (10, 'ttys001', 'later')
        self.assertEqual(focus.terminal_pids(self.key), [])

    def test_pi_switch_keeps_the_shell_but_invalidates_the_old_notification(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, 'home', return_value=home))
        path = home / '.agentdesk/pi/20.json'
        path.parent.mkdir(parents=True)
        record = dict(pid=20, sessionId='alpha', started='started', state='idle',
                      turnId='one', updated=1, finishedAt=1)
        path.write_text(json.dumps(record))
        key = focus.pi_key(record)
        self.assertEqual(focus.terminal_pids(key, 'pi'), [20, 10])
        path.write_text(json.dumps(dict(record, sessionId='beta')))
        self.assertEqual(focus.terminal_pids(key, 'pi'), [])

    def test_tmux_needs_a_unique_active_client(self):
        self.panes.return_value = ({'ttys001': ('test.sock', '%0')}, set())
        self.procs.update({40: (30, 'ttys002', 'client'), 30: (1, 'ttys002', 'shell')})
        for state in ('1 1 0', '0 1 1', '1 0 1', '1 1 2'):
            with patch.object(focus.subprocess, 'check_output', return_value=state):
                self.assertEqual(focus.terminal_pids(self.key), [])
        with patch.object(focus.subprocess, 'check_output', side_effect=['1 1 1', '40']):
            self.assertEqual(focus.terminal_pids(self.key), [40, 30])

    def test_window_must_be_unique_and_return_an_exact_callback(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir='/tmp')))
        uri = 'vscode://inkfinch.terminal-focus/focus/' + 'b' * 32 + '?windowId=3'
        reply = {'pid': 10, 'uri': uri}
        for n in ('a', 'b'):
            sock = self.enterContext(socket.socket(socket.AF_UNIX))
            sock.bind(str(folder / (n + '.sock')))
        for other, expected in [({}, uri), (reply, None), ({'pid': 77, 'uri': uri}, None),
                                ({'pid': 10, 'uri': 'file:///tmp/foo'}, None)]:
            with patch.object(focus, '_ask_window', side_effect=[reply, other]):
                self.assertEqual(focus.vscode_target(folder, [20, 10]), expected)
        os.chmod(folder, 0o755)
        self.assertIsNone(focus.vscode_target(folder, [20, 10]))

    def test_agy_terminal_app_focus_requires_verified_host_and_same_session(self):
        parent = '/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal'
        with patch.object(focus, 'terminal_pids', return_value=[20, 10]) as pids, \
                patch.object(focus.subprocess, 'check_output', return_value=parent + '\n'), \
                patch.object(focus.subprocess, 'run') as run, \
                patch.object(focus, 'vscode_target') as vscode:
            run.return_value.stdout = 'selected\n'
            self.assertIn('已在', focus.focus_terminal(self.key, 'agy'))
            vscode.assert_not_called()
            self.assertEqual(run.call_args.args[0], ['/usr/bin/osascript', '-', '/dev/ttys001'])
            script = run.call_args.kwargs['input'].lower()
            self.assertNotIn('do script', script)
            self.assertNotIn('keystroke', script)
            self.assertNotIn('shell script', script)
            run.reset_mock()
            pids.side_effect = [[20, 10], []]
            self.assertIn('已切换', focus.focus_terminal(self.key, 'agy'))
            run.assert_not_called()

    def test_session_changing_during_lookup_never_opens_editor(self):
        with patch.object(focus, 'terminal_pids', side_effect=[[20, 10], []]), \
                patch.object(focus, 'vscode_target', return_value='matched'), \
                patch.object(focus.subprocess, 'run') as launch:
            focus.focus_terminal(self.key, 'claude')
            launch.assert_not_called()
