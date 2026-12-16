"""仅 Mac 的管理命令、宿主汇总及与手机共用的设备授权。测试不连接实际后台。"""

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app import collect, config, integrations, mac_control, main, management, plugin_api, release, voice
from app.devices import DeviceManager, ensure_certificate
from app.replies import ReplyLedger, ReplyService
from app.voice_admin import VoiceAdmin


class ManagementTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, 'VOICE_DIR', home / 'voice'))
        self.enterContext(patch.object(main, 'VOICE_DIR', home / 'voice'))
        self.enterContext(patch.object(config, 'CONFIG', home / 'config.json'))
        self.enterContext(patch.object(mac_control, 'CONFIG', home / 'config.json'))
        self.enterContext(patch.object(main, 'load_config', return_value={'token': 'board-only', 'port': 8099}))
        self.enterContext(patch.object(voice, '_last_phone', None))
        ensure_certificate()
        ledger = ReplyLedger(home / 'voice' / 'replies.db')
        self.addCleanup(ledger.close)
        self.replies = ReplyService(ledger)
        self.devices = DeviceManager()
        self.board = voice.BoardState(self.replies)
        self.admin = VoiceAdmin(self.devices)
        self.management = management.Management(self.board, self.admin, lambda: {'lan': []})
        self.enterContext(patch.object(main.app.state, 'management', self.management, create=True))
        self.scan = self.enterContext(patch.object(collect, 'scan', return_value=[]))
        self.enterContext(patch.object(integrations, 'status', side_effect=lambda: [
            {'id': name, 'state': 'ready'} for name in ('claude', 'pi', 'omp', 'codex', 'dsh', 'vscode')]))
        self.enterContext(patch.object(release, 'status', return_value={'state': 'current'}))
        self.apply = self.enterContext(patch.object(integrations, 'apply', return_value={'id': 'pi'}))
        # 不进入主应用的 lifespan：各测试有自己的服务对象，不能打开用户端口。
        self.client = TestClient(main.app, base_url='http://127.0.0.1:8099', client=('127.0.0.1', 54321))
        self.addCleanup(self.client.close)
        self.auth = {'authorization': 'Bearer ' + mac_control.management_token()}
        self.phone = self.enterContext(TestClient(voice.build_voice_app(
            self.devices, self.replies, self.board, voice.Transcriptions())))

    def post(self, route, **params):
        return self.client.post('/api/manage/' + route, headers=self.auth, json={'confirm': True, **params})

    def test_management_is_not_addressable_by_devices_plugins_or_board_credentials(self):
        for path in ('/api/manage', '/api/manage/voice'):
            self.assertEqual(self.client.get(path + '?token=board-only').status_code, 401)
            self.assertEqual(self.client.get(path, headers={'authorization': 'Bearer board-only'}).status_code, 401)
            self.assertEqual(self.phone.get(path, headers=self.auth).status_code, 404)
            with TestClient(plugin_api.build_plugin_app(self.replies)) as plugin:
                self.assertEqual(plugin.get(path, headers=self.auth).status_code, 404)
        action = '/api/manage/integrations/pi'
        for header in ({'origin': 'http://localhost:1234'}, {'host': 'other.invalid'},
                       {'sec-fetch-site': 'cross-site'}, {'origin': 'null'}):
            response = self.client.post(action, headers={**self.auth, **header}, json={'confirm': True})
            self.assertEqual(response.status_code, 403)
        foreign = TestClient(main.app, base_url='http://127.0.0.1:8099', client=('192.0.2.1', 1234))
        self.addCleanup(foreign.close)
        self.assertEqual(foreign.post(action, headers=self.auth, json={'confirm': True}).status_code, 403)
        self.assertEqual(self.phone.post(action, headers=self.auth, json={'confirm': True}).status_code, 404)
        self.apply.assert_not_called()

    def test_only_explicit_single_fixed_target_is_accepted(self):
        url = '/api/manage/integrations/pi'
        for body in ({}, {'confirm': 1}, {'confirm': 'true'}, {'confirm': True, 'path': '/tmp'}, ['pi']):
            self.assertEqual(self.client.post(url, headers=self.auth, json=body).status_code, 400)
        self.assertEqual(self.client.post(url, headers=self.auth, content='test').status_code, 415)
        self.assertEqual(self.post('integrations/unknown').status_code, 400)
        self.assertEqual(self.post('voice/provider', provider='other').status_code, 400)
        self.assertEqual(self.post('voice/install', path='/tmp').status_code, 400)
        self.apply.assert_not_called()
        with self.management._install:
            self.assertEqual(self.post('integrations/pi').status_code, 409)
        self.assertEqual(self.post('integrations/pi').status_code, 200)
        self.apply.assert_called_once_with('pi')
        self.apply.side_effect = OSError('private')
        rejected = self.post('integrations/claude')
        self.assertEqual(rejected.status_code, 500)
        self.assertNotIn('private', rejected.text)
        self.apply.side_effect = None
        self.assertEqual(self.post('integrations/claude').status_code, 200)
        # OMP 与 pi 一样可由 Mac 控制台安装；未知/未授权目标仍被拒绝。
        self.apply.reset_mock()
        self.assertEqual(self.post('integrations/omp').status_code, 200)
        self.apply.assert_called_once_with('omp')

    def test_aggregates_distinguish_files_sessions_and_actual_sendability(self):
        rows = []
        for i, idle in enumerate([False, True, True]):
            sid = 'sensitive-test-' + str(i)
            key = self.replies.conversation_key('claude', sid)
            self.replies.register({'tool': 'claude', 'sessionId': sid, 'idle': idle,
                                   'turnId': 'private-turn', 'editorEmpty': i != 2})
            rows.append({'kind': 'CC', 'conversationKey': key, 'state': 'idle', 'detail': 'never include me'})
        self.scan.return_value = rows
        status = self.client.get('/api/manage', headers=self.auth)
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.headers['cache-control'], 'no-store')
        hosts = {h['id']: h for h in status.json()['integrations']}
        self.assertEqual([hosts['claude'][k] for k in ('visible', 'registered', 'ready')], [3, 3, 1])
        self.assertEqual(hosts['claude']['blocked'], {'会话忙': 1, '本机输入框已有草稿': 1})
        self.assertEqual(hosts['pi']['registered'], 0)
        self.assertEqual(hosts['pi']['ready'], 0)
        for private in (key, 'never include me', 'private-turn', 'sensitive-test-', 'replyRef', 'publicKey'):
            self.assertNotIn(private, status.text)

    def test_local_pairing_authorizes_phone_and_revocation_is_immediate(self):
        result = self.post('voice/pair')
        self.assertEqual(result.status_code, 200)
        pair = result.json()
        self.assertEqual(len(pair['fingerprint']), 16)
        self.assertNotIn('code', self.client.get('/api/manage/voice', headers=self.auth).json())
        key = ec.generate_private_key(ec.SECP256R1())
        public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        device = self.phone.post('/v1/pair', json={'code': pair['code'], 'publicKey': base64.b64encode(public).decode()}).json()
        challenge = self.phone.post('/v1/challenge', json=device).json()['challenge']
        signed = key.sign(challenge.encode(), ec.ECDSA(hashes.SHA256()))
        token = self.phone.post('/v1/auth', json={**device, 'signature': base64.b64encode(signed).decode()}).json()['token']
        headers = {'authorization': 'Bearer ' + token}
        self.assertEqual(self.phone.get('/v1/board', headers=headers).status_code, 200)
        self.assertEqual(self.client.get('/api/manage', headers=headers).status_code, 401)
        self.assertEqual(self.post('voice/revoke', **device).status_code, 200)
        self.assertEqual(self.phone.get('/v1/board', headers=headers).status_code, 401)
        self.assertEqual(self.post('voice/cancel').status_code, 200)

    def test_online_menu_failure_does_not_repeat_the_action_offline(self):
        with patch.object(mac_control, 'voice_request', side_effect=TimeoutError), patch.object(main, 'DeviceManager') as offline:
            with self.assertRaises(TimeoutError):
                main._voice_request('pair')
            offline.assert_not_called()

    def test_native_control_checks_owner_before_authorizing_and_never_uses_query_token(self):
        config.save_config({'port': 8099, 'token': 'old-token'})
        with patch.object(mac_control.service, 'launchd_status', return_value={'loaded': True, 'pid': 14}), \
                patch.object(mac_control, '_probe', return_value=False) as probe, \
                patch.object(mac_control.http.client, 'HTTPConnection') as http:
            with self.assertRaises(OSError):
                mac_control.voice_request('pair')
            http.assert_not_called()
            probe.return_value = True
            response = http.return_value.getresponse.return_value
            response.status, response.read.return_value = 200, b'{"ok":true}'
            mac_control.voice_request('provider', 'qwen')
            method, path, data, headers = http.return_value.request.call_args.args
            self.assertEqual((method, path), ('POST', '/api/manage/voice/provider'))
            self.assertEqual(json.loads(data), {'confirm': True, 'provider': 'qwen'})
            self.assertTrue(headers['Authorization'] == self.auth['authorization'])
