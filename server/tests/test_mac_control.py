import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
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

    def test_menu_blocks_conflicting_payload_before_running_installer(self):
        for state in ('blocked', 'unavailable'):
            with patch.object(control, '_update_status', return_value={'state': state, 'detail': '版本不一致'}), \
                    patch.object(control, 'snapshot', return_value={'service': 'online'}), \
                    patch.object(subprocess, 'run') as run:
                for action in ('status', 'install'):
                    result = control.manage(action)
                    self.assertEqual((result['service'], result['updateState'], result['note']),
                                     ('online', state, '版本不一致'))
                run.assert_not_called()

    def test_web_control_reuses_the_same_commands_but_cannot_install_or_start(self):
        with patch.object(main, 'load_config', return_value={'token': 'fixture'}), \
                patch.object(subprocess, 'Popen') as launch:
            for action in ('install', 'start'):
                with self.assertRaises(HTTPException):
                    main.api_service(main.ServiceBody(action=action), 'fixture')
            launch.assert_not_called()
            for action in ('restart', 'stop'):
                main.api_service(main.ServiceBody(action=action), 'fixture')
                self.assertEqual(launch.call_args.args[0][4:], service.command(action))

    def test_dashboard_is_local_only_and_no_longer_serves_phone_pairing(self):
        paths = {getattr(route, 'path', None) for route in main.app.routes}
        self.assertIn('/api/board', paths)
        self.assertFalse({'/pair', '/api/pair', '/api.json', '/v1/pair'} & paths)
        with patch.object(main, 'load_config', return_value={'port': 8099}), \
                patch('sys.argv', ['main']), patch.object(main.uvicorn, 'run') as run:
            main.main()
        self.assertEqual(run.call_args.kwargs['host'], '127.0.0.1')
