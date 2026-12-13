import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException, Request
from app import mac_control as control, main, service


class MacControlTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.plist = folder / 'test.plist'
        self.enterContext(patch.object(service, 'PLIST', self.plist))
        config = folder / 'config.json'
        config.write_text(json.dumps(dict(port=8099, token='fixture')))
        self.enterContext(patch.object(control, 'CONFIG', config))
        self.job = self.enterContext(patch.object(service, 'launchd_status', return_value={'loaded': False}))
        self.probe = self.enterContext(patch.object(control, '_probe', return_value=True))
        self.rows = self.enterContext(patch.object(control, '_rows', return_value={
            'rows': [{'kind': 'CC'}, {'kind': 'CODEX'}, {'kind': 'CC'}], 'phoneAge': 14}))

    def test_missing_stopped_unavailable_and_online(self):
        self.assertEqual(control.snapshot(), {'service': 'missing'})
        self.plist.touch()
        self.assertEqual(control.snapshot(), {'service': 'stopped'})
        self.job.return_value = {'loaded': True, 'pid': 50}
        self.probe.return_value = False
        self.assertEqual(control.snapshot(), {'service': 'unavailable'})
        self.rows.assert_not_called()
        self.probe.return_value = True
        self.assertEqual(control.snapshot(), {'service': 'online', 'port': 8099,
                         'counts': {'CC': 2, 'CODEX': 1}, 'phoneAge': 14})
        self.rows.side_effect = TimeoutError()
        partial = control.snapshot()
        self.assertEqual(partial['service'], 'online')
        self.assertNotIn('counts', partial)
        self.assertIn('note', partial)

    def test_commands_use_one_launchd_target_and_no_untrusted_action(self):
        self.assertEqual(service.command('start')[-1], str(self.plist))
        self.assertEqual(service.command('restart')[1:3], ['kickstart', '-k'])
        self.assertEqual(service.command('stop')[1], 'bootout')
        self.assertEqual(service.command('stop')[-1], service.command('restart')[-1])
        with self.assertRaises(ValueError):
            service.command('anything-else')
        with patch.object(subprocess, 'run') as run:
            with self.assertRaises(ValueError):
                control.manage('unknown')
            run.assert_not_called()

    def test_service_actions_wait_for_the_expected_state(self):
        for action, end in [('stop', 'stopped'), ('start', 'online'), ('restart', 'online')]:
            with patch.object(control, 'snapshot', return_value={'service': end}), \
                    patch.object(subprocess, 'run') as run:
                self.assertEqual(control.manage(action)['service'], end)
                self.assertEqual(run.call_args.args[0], service.command(action))

    def test_web_control_reuses_the_same_commands_but_cannot_install_or_start(self):
        request = Request({'type': 'http', 'headers': []})
        with patch.object(main, 'load_config', return_value={'token': 'fixture'}), \
                patch.object(subprocess, 'Popen') as launch:
            for action in ('install', 'start'):
                with self.assertRaises(HTTPException):
                    main.api_service(main.ServiceBody(action=action), request, 'fixture')
            launch.assert_not_called()
            for action in ('restart', 'stop'):
                main.api_service(main.ServiceBody(action=action), request, 'fixture')
                self.assertEqual(launch.call_args.args[0][4:], service.command(action))

    def test_only_authenticated_android_reads_refresh_last_seen(self):
        def request(ua):
            return Request({'type': 'http', 'headers': [(b'user-agent', ua.encode())]})
        def read(ua, token='fixture'):
            return json.loads(main.api_rows(request(ua), token).body)['phoneAge']
        with patch.object(main, 'load_config', return_value={'token': 'fixture'}), \
                patch.object(main, 'scan', return_value=[]), patch.object(main, '_last_phone', None), \
                patch.object(main.time, 'monotonic', return_value=100) as clock:
            self.assertIsNone(read('InkFinch Desktop'))
            with self.assertRaises(HTTPException):
                read('AgentDeskApp/0.4', 'bad')
            self.assertIsNone(read('Browser'))
            self.assertEqual(read('Mozilla AgentDeskApp/0.4'), 0)
            clock.return_value = 127
            self.assertEqual(read('InkFinch Desktop'), 27)
            self.assertEqual(read('Dalvik/2.1.0 (Linux; U; Android 16)'), 0)
