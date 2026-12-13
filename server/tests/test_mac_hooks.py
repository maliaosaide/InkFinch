import json
import tempfile
import unittest
from pathlib import Path

from app.mac_hooks import claude_event, listen, pi_event, submit
from app.terminal_focus import session_key


class MacHooksTests(unittest.TestCase):
    def setUp(self):
        self.payload = {'hook_event_name': 'Stop', 'session_id': 'one-private-id',
                        'cwd': '/private/project', 'last_assistant_message': 'sensitive'}

    def test_local_delivery_without_full_event(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(dir='/tmp')))
        with listen(home) as receiver:
            receiver.settimeout(1)
            for kind in ('Stop', 'StopFailure', 'Notification'):
                self.payload['hook_event_name'] = kind
                self.assertTrue(submit(home, claude_event(self.payload)))
                data = receiver.recv(2048)
                self.assertNotIn(b'private', data)
                self.assertNotIn(b'sensitive', data)
                self.assertEqual(json.loads(data)['target'], 'claude:' + session_key('one-private-id'))
        self.assertFalse(submit(home, claude_event(self.payload)))

    def test_pi_focus_is_per_session_but_notification_is_per_turn(self):
        payload = dict(pid=5, started='start', sessionId='one', turnId='first')
        first = pi_event(payload)
        second = pi_event(dict(payload, turnId='second', failed=True))
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(first['target'], second['target'])
        self.assertIn('出错', second['title'])
        self.assertNotEqual(first['target'], pi_event(dict(payload, sessionId='two'))['target'])
        self.assertIsNone(pi_event({}))

    def test_distinct_sessions_no_idle_duplicate_and_no_subagents(self):
        self.assertNotEqual(claude_event(self.payload)['target'],
                            claude_event(dict(self.payload, session_id='another'))['target'])
        self.assertIsNone(claude_event(dict(self.payload, agent_id='subagent')))
        self.assertIsNone(claude_event(dict(self.payload, hook_event_name='Notification',
                                           notification_type='idle_prompt')))
        self.assertIsNone(claude_event(dict(self.payload, session_id='')))
