"""管理窗口 --console 入口：固定动作、单一 JSON 输出、旧后台回退、错误不带隐私。

全部使用隔离夹具：不碰 launchd、本机配置和真实后台，可在系统 Python 3.9 下运行。
"""

import contextlib
import http.client
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import console, mac_notify
from app import mac_control as control
from app import service

TOKEN = 'f' * 32      # 仅夹具使用的控制台令牌
MANAGE = 'm' * 64     # 仅夹具使用的管理令牌
DEVICE = 'dev_0123456789abcdef'


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.plist = folder / 'test.plist'
        config = folder / 'config.json'
        config.write_text(json.dumps({'port': 8099, 'token': TOKEN}))
        self.patch(service, 'PLIST', self.plist)
        self.patch(control, 'CONFIG', config)
        self.job = self.patch(service, 'launchd_status', return_value={'loaded': False, 'pid': None})
        self.probe = self.patch(control, '_probe', return_value=True)
        self.update = self.patch(control, '_update_status', return_value={
            'state': 'upgrade', 'version': '0.7.0', 'bundledVersion': '0.8.1', 'detail': '可从 0.7.0 更新到 0.8.1'})
        self.admin = self.patch(control, 'admin_request')
        self.send = self.patch(control, 'send')
        self.manage = self.patch(control, 'manage')
        self.voice = self.patch(control, 'voice_request')

    def patch(self, obj, name, *replacements, **kwargs):
        patcher = patch.object(obj, name, *replacements, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def online(self):
        self.job.return_value = {'loaded': True, 'pid': 50}

    def run_console(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = console.run(list(args))
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1, out.getvalue())
        self.assertEqual(code, 0)
        return json.loads(lines[0]), lines[0]

    def assert_error(self, message, *args):
        result, raw = self.run_console(*args)
        self.assertEqual(result, {'error': message}, raw)
        return raw

    # ------------------------------------------------------------ 快照与兼容
    def test_cold_states_report_without_contacting_the_backend(self):
        self.assertEqual(self.run_console('snapshot')[0], {
            'service': 'missing', 'compatible': False, 'server': None, 'voice': None,
            'integrations': [], 'release': self.update.return_value})
        self.plist.touch()
        self.assertEqual(self.run_console('snapshot')[0]['service'], 'stopped')
        self.online()
        self.probe.return_value = False
        self.assertEqual(self.run_console('snapshot')[0]['service'], 'unavailable')
        self.admin.assert_not_called()
        self.send.assert_not_called()
        self.voice.assert_not_called()

    def test_new_backend_snapshot_keeps_management_contract_and_this_bundles_release(self):
        self.online()
        self.admin.return_value = {
            'server': {'version': '0.8.1', 'port': 8099, 'pid': 50, 'lan': []},
            'release': {'state': 'current', 'detail': '后台自报的发布状态'},
            'integrations': [{'id': 'claude', 'state': 'ready'}],
            'voice': {'provider': 'qwen', 'pairing': False}, 'revision': 7, 'collectError': None}
        result, raw = self.run_console('snapshot')
        self.admin.assert_called_once_with('')
        self.send.assert_not_called()
        self.assertEqual(result, {
            'service': 'online', 'compatible': True, 'server': self.admin.return_value['server'],
            'release': self.update.return_value, 'integrations': self.admin.return_value['integrations'],
            'voice': self.admin.return_value['voice'], 'revision': 7, 'collectError': None})
        self.assertNotIn('后台自报', raw)
        self.assertNotIn(TOKEN, raw)
        self.assertNotIn(MANAGE, raw)
        self.assertEqual(self.update.call_count, 1)

    def test_legacy_backend_falls_back_to_verified_loopback_reads_and_flags_upgrade(self):
        self.online()
        self.admin.side_effect = control.RequestFailed(404)
        self.send.side_effect = [{'version': '0.7.0', 'port': 8099, 'pid': 50, 'lan': []},
                                 {'rows': [{'kind': 'CC'}], 'phoneAge': 3}]
        result, raw = self.run_console('snapshot')
        self.assertEqual([call.args for call in self.send.call_args_list],
                         [(8099, '/api/server?token=' + TOKEN), (8099, '/api/board?token=' + TOKEN)])
        self.assertEqual(self.admin.call_count, 1)
        self.assertEqual(result, {
            'service': 'online', 'compatible': False, 'server': {'version': '0.7.0', 'port': 8099, 'pid': 50, 'lan': [],
                                                             'phoneAge': 3, 'sessionCount': 1},
            'voice': None, 'integrations': [], 'release': self.update.return_value,
            'note': '后台服务版本较旧，请先更新；看板与日志仍可查看'})
        self.assertNotIn(TOKEN, raw)
        self.assertEqual(self.update.call_count, 1)
        self.send.side_effect = [{'version': '0.8.0'}, {'revision': 4, 'collectError': '采集失败', 'rows': []}]
        result = self.run_console('snapshot')[0]
        self.assertEqual((result['compatible'], result['revision'], result['collectError']), (False, 4, '采集失败'))

    def test_unusable_management_interface_degrades_without_claiming_compatibility(self):
        self.online()
        self.admin.side_effect = control.RequestFailed(401)
        self.send.side_effect = [{'version': '0.8.0'}, OSError('服务不可用')]
        result = self.run_console('snapshot')[0]
        self.assertEqual((result['service'], result['compatible'], result['server']['version']),
                         ('online', False, '0.8.0'))
        self.assertEqual(result['note'], '后台管理接口不可用，请更新或重启后台服务')
        self.assertNotIn('revision', result)
        self.admin.side_effect = FileNotFoundError('secret')
        self.send.side_effect = TimeoutError()
        result = self.run_console('snapshot')[0]
        self.assertEqual((result['service'], result['compatible'], result['server']), ('unavailable', False, None))
        self.admin.return_value, self.admin.side_effect = [], None
        self.send.side_effect = [{'version': '0.8.0'}, {'rows': []}]
        result = self.run_console('snapshot')[0]
        self.assertEqual((result['service'], result['compatible'], result['note']),
                         ('online', False, '后台管理接口不可用，请更新或重启后台服务'))

    # ------------------------------------------------------------ 只读页面
    def test_board_and_logs_use_readonly_loopback_without_management_credentials(self):
        self.online()
        self.send.return_value = {'rows': [{'kind': 'CC', 'title': 'fixture', 'conversationKey': 'private',
                                            'turnRevision': 'private', 'reply': {'replyRef': 'private'}}],
                                  'phoneAge': 14, 'revision': 3,
                                  'collectError': None, 'token': 'must-not-leak'}
        result, raw = self.run_console('board')
        self.assertEqual(result, {'rows': [{'kind': 'CC', 'title': 'fixture'}], 'phoneAge': 14,
                                   'revision': 3, 'collectError': None})
        self.send.assert_called_once_with(8099, '/api/board?token=' + TOKEN)
        self.assertNotIn('must-not-leak', raw)
        long_line = 'x' * 500
        self.send.return_value = {
            'out': [console.HOME + 'Library/Logs/agentdesk.log', 'GET /api/board?token=abcd HTTP/1.1',
                    'Authorization: Bearer abc.def', 'secret ' + 'a' * 64, long_line],
            'err': None, 'outPath': console.HOME + 'Library/Logs/agentdesk.log', 'errPath': '/elsewhere'}
        result, raw = self.run_console('logs')
        self.send.assert_called_with(8099, '/api/logs?token=' + TOKEN)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(set(result), {'out', 'err'})
        self.assertEqual(result['err'], [])
        self.assertEqual(result['out'][0], '~/Library/Logs/agentdesk.log')
        self.assertEqual(len(result['out'][4]), 400)
        for private in (console.HOME, 'abcd', 'a' * 64, 'Bearer', 'elsewhere', TOKEN):
            self.assertNotIn(private, raw)
        self.admin.assert_not_called()
        self.send.reset_mock()
        self.job.return_value = {'loaded': False, 'pid': None}
        self.assert_error('后台服务未运行，请先启动服务', 'board')
        self.assert_error('后台服务未运行，请先启动服务', 'logs')
        self.send.assert_not_called()
        self.plist.touch()
        self.assert_error('后台服务未运行，请先启动服务', 'logs')
        self.send.assert_not_called()

    def test_board_rejects_malformed_payload_and_unready_service(self):
        self.online()
        self.send.return_value = {'rows': 'not-a-list'}
        self.assert_error('看板数据格式无效', 'board')
        self.send.side_effect = OSError('服务不可用')
        self.assert_error(console.UNAVAILABLE, 'board')
        self.probe.return_value = False
        self.assert_error(console.UNAVAILABLE, 'logs')

    # ------------------------------------------------------------ 轮询间隔
    def test_poll_validates_before_sending_and_never_retries(self):
        self.online()
        for bad in ('4', '121', '0', 'abc', '20.5', '', '+20', ' 20', '0x14', '１２'):
            self.assert_error('轮询间隔必须是 5 到 120 之间的整数', 'poll', bad)
        self.send.assert_not_called()
        self.send.return_value = {'ok': True, 'pollSec': 20}
        self.assertEqual(self.run_console('poll', '20')[0], {'pollSec': 20})
        self.send.assert_called_once_with(8099, '/api/config?token=' + TOKEN, {'pollSec': 20})
        self.assertEqual(self.run_console('poll', '120')[0], {'pollSec': 20})
        self.send.reset_mock()
        self.send.side_effect = control.RequestFailed(500)
        self.assert_error('后台操作失败，请检查安装位置和权限', 'poll', '20')
        self.send.assert_called_once()
        self.send.side_effect = control.RequestFailed(400, 'pollSec 要在 5–120 之间')
        self.assert_error('pollSec 要在 5–120 之间', 'poll', '20')
        self.send.side_effect = TimeoutError()
        self.assert_error(console.UNAVAILABLE, 'poll', '20')
        self.assert_error('不支持的控制台操作', 'poll')

    # ------------------------------------------------------------ 语音与设备
    def test_voice_actions_forward_only_explicit_allowlisted_requests(self):
        self.online()
        self.voice.return_value = {'code': '123456', 'fingerprint': 'ABCD EFGH', 'expires': 123,
                                   'lan': [{'iface': 'en0', 'ip': '10.0.0.2'}], 'extra': 'drop me'}
        result, raw = self.run_console('pair')
        self.assertEqual(result, {'code': '123456', 'fingerprint': 'ABCD EFGH', 'expires': 123,
                                  'lan': [{'iface': 'en0', 'ip': '10.0.0.2'}]})
        self.assertNotIn('drop me', raw)
        self.voice.assert_called_once_with('pair')
        self.voice.return_value = {'pairing': False}
        self.assertEqual(self.run_console('cancelPair')[0], {'pairing': False})
        self.voice.assert_called_with('cancel')
        self.run_console('installModel')
        self.voice.assert_called_with('install')
        for bad in ('dev_123', 'dev_ZZZZZZZZZZZZZZZZ', 'x', '', 'dev_0123456789abcdef\'; rm'):
            self.assert_error('设备标识无效', 'revoke', bad)
        self.assertEqual(self.voice.call_count, 3)
        self.voice.return_value = {'devices': []}
        self.assertEqual(self.run_console('revoke', DEVICE)[0], {'devices': []})
        self.voice.assert_called_with('revoke', DEVICE)
        self.assert_error('识别引擎只认 qwen / deepseek', 'provider', 'other')
        self.run_console('provider', 'deepseek')
        self.voice.assert_called_with('provider', 'deepseek')
        for action in ('pair', 'cancelPair', 'installModel'):
            self.assert_error('不支持的控制台操作', action, 'x')
        self.assertEqual(self.voice.call_count, 5)
        self.assertEqual(self.send.call_count, 0)

    def test_voice_rejections_surface_backend_detail_without_retry(self):
        self.online()
        self.voice.side_effect = control.RequestFailed(404, '设备不存在或已撤销')
        self.assert_error('设备不存在或已撤销', 'revoke', DEVICE)
        self.voice.side_effect = control.RequestFailed(409, '本机模型正在安装，请等待完成')
        self.assert_error('本机模型正在安装，请等待完成', 'installModel')
        self.voice.side_effect = control.RequestFailed(404, None)
        self.assert_error('后台服务版本较旧，请先更新后再操作', 'pair')
        self.assertEqual(self.voice.call_count, 3)
        self.voice.side_effect = control.OfflineError('未加载墨雀后台')
        self.assert_error('后台服务未运行，请先启动服务', 'pair')

    # ------------------------------------------------------------ 接入维护
    def test_integration_allowlist_returns_updated_row_and_safe_detail(self):
        self.online()
        row = {'id': 'claude', 'name': 'Claude Code', 'state': 'ready', 'detail': '', 'message': '已安装'}
        self.admin.return_value = row
        self.assertEqual(self.run_console('integration', 'claude')[0], row)
        self.admin.assert_called_once_with('/integrations/claude', {})
        for host in ('pi', 'dsh', 'codex'):
            self.run_console('integration', host)
            self.admin.assert_called_with('/integrations/' + host, {})
        self.assertEqual(self.admin.call_count, 4)
        self.admin.reset_mock()
        for bad in ('vscode', 'claude;rm', '', 'CLAUDE', '../claude'):
            self.assert_error('不支持的接入', 'integration', bad)
        self.admin.assert_not_called()
        self.admin.side_effect = control.RequestFailed(409, '宿主正在忙碌，请稍后再试')
        self.assert_error('宿主正在忙碌，请稍后再试', 'integration', 'pi')
        self.admin.side_effect = control.RequestFailed(409, None)
        self.assert_error('操作未完成，请稍后重试', 'integration', 'pi')
        self.admin.side_effect = control.RequestFailed(500, None)
        self.assert_error('后台操作失败，请检查安装位置和权限', 'integration', 'pi')
        self.admin.side_effect = control.RequestFailed(404, None)
        self.assert_error('后台服务版本较旧，请先更新后再操作', 'integration', 'pi')
        self.admin.side_effect = http.client.RemoteDisconnected('connection closed')
        self.assert_error(console.UNAVAILABLE, 'integration', 'pi')
        self.assertEqual(self.admin.call_count, 5)

    # ------------------------------------------------------------ 服务控制
    def test_service_actions_report_observed_state_and_notes_only(self):
        self.manage.return_value = {'service': 'online', 'note': '服务状态未按预期变化，请检查服务日志',
                                    'counts': {'CC': 1}, 'port': 8099, 'updateState': 'blocked'}
        for action in ('install', 'start', 'restart'):
            self.assertEqual(self.run_console(action)[0],
                             {'service': 'online', 'note': '服务状态未按预期变化，请检查服务日志'})
            self.manage.assert_called_with(action)
        self.assertEqual(self.manage.call_count, 3)
        self.manage.return_value = {'service': 'stopped'}
        self.assertEqual(self.run_console('stop')[0], {'service': 'stopped'})
        self.manage.assert_called_with('stop')
        self.assertEqual(self.manage.call_count, 4)
        self.manage.reset_mock()
        self.manage.side_effect = subprocess.CalledProcessError(1, 'launchctl')
        self.assert_error('服务操作失败，请检查安装及登录项权限', 'restart')
        self.manage.side_effect = subprocess.TimeoutExpired('launchctl', 15)
        self.assert_error('服务操作失败，请检查安装及登录项权限', 'install')
        self.manage.reset_mock()
        for bad in ('reload', 'install', 'start'):
            self.assert_error('不支持的控制台操作', bad, 'x')
        self.assert_error('不支持的控制台操作', 'bootstrap')
        self.assert_error('不支持的控制台操作', 'service.command')
        self.manage.assert_not_called()

    # ------------------------------------------------------------ 授权边界
    def test_login_notifications_and_unknown_actions_never_reach_any_backend(self):
        self.online()
        for args in (('login',), ('login', 'true'), ('notifications',), ('pair', 'dev_x'), ('snapshot', 'x'),
                     ('logs', 'x'), ('board', 'x'), ('cancelPair', 'x'), ('installModel', 'x'),
                     ('--service', 'start'), ('admin', 'token'), ('revoke',), ('provider',), ('integration',)):
            self.assert_error('不支持的控制台操作', *args)
        self.admin.assert_not_called()
        self.send.assert_not_called()
        self.manage.assert_not_called()
        self.voice.assert_not_called()

    # ------------------------------------------------------------ 进程入口
    def test_run_emits_exactly_one_json_line_and_zero_even_when_the_action_crashes(self):
        self.assert_error('控制台请求参数无效')
        self.assert_error('控制台请求参数无效', 'snapshot', 'x', 'y')
        with patch.object(console, 'dispatch', side_effect=RuntimeError(
                console.HOME + '.agentdesk/voice/secret token=' + TOKEN + ' Bearer ' + MANAGE)):
            result, raw = self.run_console('snapshot')
        self.assertEqual(result, {'error': console.FAILED})
        for private in (console.HOME, TOKEN, MANAGE, 'RuntimeError', 'Traceback'):
            self.assertNotIn(private, raw)

    def test_stray_output_during_an_action_never_mixes_into_the_result(self):
        def noisy(*args):
            print('noise from somewhere')
            print(json.dumps({'error': 'must not appear'}))
            return {'ok': True}
        with patch.object(console, 'dispatch', side_effect=noisy), contextlib.redirect_stderr(io.StringIO()) as err:
            result, raw = self.run_console('snapshot')
        self.assertEqual((result, raw), ({'ok': True}, '{"ok": true}'))
        self.assertEqual(err.getvalue().splitlines(), ['noise from somewhere', '{"error": "must not appear"}'])

    def test_entry_routes_console_arguments_and_keeps_service_actions(self):
        with patch('sys.argv', ['server', '--console', 'poll', '30']), patch.object(console, 'run') as run:
            self.assertEqual(mac_notify.main(), run.return_value)
        run.assert_called_once_with(['poll', '30'])
        self.manage.return_value = {'service': 'online'}
        with patch('sys.argv', ['server', '--service', 'start']), contextlib.redirect_stdout(io.StringIO()) as out:
            mac_notify.main()
        self.manage.assert_called_once_with('start')
        self.assertEqual(out.getvalue().splitlines(), ['{"service": "online"}'])


class RequestDetailTests(unittest.TestCase):
    """后台拒绝原因的筛选：只有不含路径、凭据和异常文字的简短中文才回显。"""

    def test_only_short_chinese_explanations_pass(self):
        self.assertEqual(control.shown_detail('{"detail": "设备不存在或已撤销"}'.encode()), '设备不存在或已撤销')
        self.assertEqual(control.shown_detail('{"detail": "识别引擎只认 qwen / deepseek"}'.encode()), None)
        for body in (b'{"detail": "Not Found"}', b'{"detail": "unauthorized"}', b'{"detail": [{"msg": "x"}]}',
                     b'{"detail": "open /Users/someone/x failed"}', b'{"detail": "[Errno 13] Permission denied"}',
                     b'{"detail": "OSError: boom"}', b'{"detail": "token=abc"}', b'{"detail": "Bearer x"}',
                     b'{"detail": ""}', '{"detail": "잘못된 요청"}'.encode(), b'{}', b'[]', b'not json', None,
                     ('{"detail": "' + '长' * 201 + '"}').encode()):
            self.assertIsNone(control.shown_detail(body), body)

    def test_admin_request_attaches_filtered_detail_and_sends_once(self):
        with patch.object(control, 'running_config', return_value=({'port': 8099, 'token': TOKEN}, 8099)), \
                patch.object(control, 'management_token', return_value=MANAGE), \
                patch.object(control.http.client, 'HTTPConnection') as http:
            response = http.return_value.getresponse.return_value
            response.status, response.read.return_value = 409, '{"detail": "正在维护其他接入，请稍后再试"}'.encode()
            with self.assertRaises(control.RequestFailed) as caught:
                control.admin_request('/integrations/pi', {})
            self.assertIsInstance(caught.exception, OSError)
            self.assertEqual((caught.exception.status, caught.exception.detail), (409, '正在维护其他接入，请稍后再试'))
            http.return_value.request.assert_called_once_with(
                'POST', '/api/manage/integrations/pi', b'{"confirm": true}', {'Authorization': 'Bearer ' + MANAGE,
                                                                             'Content-Type': 'application/json'})
            http.return_value.close.assert_called_once()
            http.reset_mock()
            response.status, response.read.return_value = 404, b'{"detail": "Not Found"}'
            with self.assertRaises(control.RequestFailed) as caught:
                control.admin_request('')
            self.assertEqual((caught.exception.status, caught.exception.detail), (404, None))
            http.return_value.request.assert_called_once()
            http.return_value.close.assert_called_once()

    def test_send_posts_json_body_once_without_redirects_or_retry(self):
        with patch.object(control.http.client, 'HTTPConnection') as http:
            response = http.return_value.getresponse.return_value
            response.status, response.read.return_value = 200, b'{"ok": true, "pollSec": 20}'
            self.assertEqual(control.send(8099, '/api/config?token=' + TOKEN, {'pollSec': 20}), {'ok': True, 'pollSec': 20})
            http.assert_called_once_with('127.0.0.1', 8099, timeout=15)
            http.return_value.request.assert_called_once_with(
                'POST', '/api/config?token=' + TOKEN, b'{"pollSec": 20}', {'Content-Type': 'application/json'})
            http.return_value.close.assert_called_once()
            http.reset_mock()
            response.status = 400
            with self.assertRaises(control.RequestFailed):
                control.send(8099, '/api/config?token=' + TOKEN, {'pollSec': 20})
            http.return_value.request.assert_called_once()


if __name__ == '__main__':
    unittest.main()
