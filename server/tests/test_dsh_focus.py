import inspect
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from app import dsh_focus as dsh
from app import mac_notify
from app.dsh_focus import dsh_event, focus_dsh
from app.mac_hooks import listen, submit

SID = 'session-0195f0aa-1111-7111-8111-00000000000a'
OTHER = 'session-0195f0aa-2222-7222-8222-00000000000b'
REQUEST = b'{"sessionId":"' + SID.encode() + b'"}\n'
NOT_FOUND = '未找到 DSH 会话入口，请确认 DSH 桌面版已打开'
UNSAFE = 'DSH 会话入口目录不安全，未切换会话'
AMBIGUOUS = '无法唯一定位 DSH 会话入口，未切换会话'
INVALID = '会话标识无效，未切换会话'


def payload(**changes):
    return dict({'sessionId': SID, 'turn': 3, 'reason': 'completed', 'project': 'fixture',
                 'message': 'private reply', 'cwd': '/private/fixture'}, **changes)


class DshHome(unittest.TestCase):
    """临时 HOME 下的真实本机套接字。serve 返回宿主套接字、收到的请求行和处理线程。"""

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir='/tmp')))
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.folder = self.home / '.agentdesk/dsh'
        self.folder.mkdir(mode=0o700, parents=True)

    def serve(self, name, reply=b'{"status":"selected"}\n'):
        """reply 为 None 时宿主收下请求后保持连接但一直不应答。"""
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.folder / name))
        server.settimeout(5)
        server.listen(8)
        seen = []

        def run():
            try:
                conn, _ = server.accept()
                with conn:
                    seen.append(conn.makefile('rb').readline())
                    if reply is None:
                        time.sleep(1)
                    else:
                        conn.sendall(reply)
            except OSError:
                pass

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(server.close)
        return server, seen, thread

    def worker(self, *args, stdin=''):
        output = io.StringIO()
        with patch.object(mac_notify.sys, 'argv', ['worker', *args]), patch('sys.stdin', io.StringIO(stdin)), \
                redirect_stdout(output):
            mac_notify.main()
        return output.getvalue()


class DshHookTests(unittest.TestCase):
    def test_one_notice_per_turn_with_label_only(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(dir='/tmp')))
        with listen(home) as receiver:
            receiver.settimeout(1)
            for reason, title in (('completed', '已完成'), ('failed', '出错'), ('max-tokens', '已达上限')):
                self.assertTrue(submit(home, dsh_event(payload(reason=reason))))
                data = receiver.recv(2048)
                self.assertEqual(json.loads(data), {
                    'id': 'dsh:' + sha256(f'{SID}\0{3}'.encode()).hexdigest(), 'target': 'dsh:' + SID,
                    'title': 'DSH · ' + title, 'body': 'fixture'})
                self.assertNotIn(b'private', data)
            receiver.settimeout(0.2)
            with self.assertRaises(socket.timeout):
                receiver.recv(2048)
        self.assertFalse(submit(home, dsh_event(payload())))

    def test_id_is_stable_per_turn_and_separate_from_other_agents(self):
        first = dsh_event(payload())
        self.assertEqual(first['id'], dsh_event(payload(reason='failed'))['id'])
        self.assertEqual(first['target'], dsh_event(payload(turn=4))['target'])
        self.assertNotEqual(first['id'], dsh_event(payload(turn=4))['id'])
        self.assertNotEqual(first['id'], dsh_event(payload(sessionId=OTHER))['id'])
        self.assertNotEqual(first['target'], dsh_event(payload(sessionId=OTHER))['target'])
        self.assertEqual(len(first['id']), 68)
        self.assertTrue(first['id'].startswith('dsh:') and first['target'].startswith('dsh:'))

    def test_label_is_the_project_basename_only(self):
        self.assertEqual(dsh_event(payload(project='/private/fixture'))['body'], 'fixture')
        self.assertEqual(dsh_event(payload(project='  fixture\n spaced  '))['body'], 'fixture spaced')
        self.assertEqual(dsh_event(payload(project=''))['body'], '点击打开 DSH')
        self.assertEqual(len(dsh_event(payload(project='长' * 100))['body']), 80)
        self.assertEqual(sorted(dsh_event(payload())), ['body', 'id', 'target', 'title'])

    def test_canceled_interrupted_and_invalid_turns_are_silent(self):
        for reason in ('aborted', 'cancelled', 'canceled', 'interrupted', '', None, 1, ['completed']):
            self.assertIsNone(dsh_event(payload(reason=reason)))
        for sid in ('', 'session-', OTHER.upper(), SID + '\n', SID + '/other', SID[:-1],
                    SID.replace('session-', 'sessions-'), SID.replace('-', ''), 5, None):
            self.assertIsNone(dsh_event(payload(sessionId=sid)))
        for turn in (-1, '3', 3.0, True, None):
            self.assertIsNone(dsh_event(payload(turn=turn)))
        for project in (None, 5, ['fixture']):
            self.assertIsNone(dsh_event(payload(project=project)))
        for event in (None, [], 'text', 5):
            self.assertIsNone(dsh_event(event))
        self.assertEqual(dsh_event(payload(turn=0))['id'], 'dsh:' + sha256(f'{SID}\0{0}'.encode()).hexdigest())


class DshRouteTests(DshHome):
    def test_hook_route_submits_once_and_stays_silent_for_invalid_input(self):
        with listen(self.home) as receiver:
            receiver.settimeout(1)
            self.assertEqual(self.worker('--dsh-hook', stdin=json.dumps(payload())), '')
            self.assertEqual(json.loads(receiver.recv(2048))['target'], 'dsh:' + SID)
            receiver.settimeout(0.2)
            for stdin in (json.dumps(payload(reason='canceled')), json.dumps(payload(turn=-1)),
                          json.dumps(payload(sessionId=OTHER.upper())), '{bad json', '[]', 'null'):
                self.assertEqual(self.worker('--dsh-hook', stdin=stdin), '')
                with self.assertRaises(socket.timeout):
                    receiver.recv(2048)

    def test_focus_route_emits_one_human_status_without_ids_or_paths(self):
        server, seen, thread = self.serve('40-cccccccccccccccc.sock')
        output = self.worker('--focus-dsh', SID)
        self.assertEqual(json.loads(output), {'status': dsh.REPLIES['selected']})
        self.assertNotIn(SID, output)
        self.assertNotIn(str(self.home), output)
        thread.join(2)
        self.assertEqual(seen, [REQUEST])
        server.close()
        self.assertEqual(json.loads(self.worker('--focus-dsh', 'session-not-a-uuid')), {'status': INVALID})


class DshFocusTests(DshHome):
    def test_only_the_single_live_contract_socket_is_asked(self):
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(self.folder / '10-0000000000000000.sock'))
        stale.close()
        (self.folder / '11-0000000000000001.sock').write_text('not a socket')
        datagram = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        datagram.bind(str(self.folder / '12-0000000000000002.sock'))
        self.addCleanup(datagram.close)
        _, upper, upper_thread = self.serve('13-ABCDEF0123456789.sock')
        _, other, other_thread = self.serve('notes.sock')
        _, seen, thread = self.serve('14-abcdef0123456789.sock')
        os.symlink(self.folder / '14-abcdef0123456789.sock', self.folder / '15-1111111111111111.sock')

        self.assertEqual(focus_dsh(SID, wait=0), dsh.REPLIES['selected'])
        thread.join(2)
        self.assertEqual(seen, [REQUEST])
        for unknown_thread, unknown in ((upper_thread, upper), (other_thread, other)):
            unknown_thread.join(0.5)
            self.assertEqual(unknown, [])

    def test_duplicate_live_sockets_fail_closed_without_a_request(self):
        _, first, first_thread = self.serve('20-aaaaaaaaaaaaaaaa.sock')
        _, second, second_thread = self.serve('21-bbbbbbbbbbbbbbbb.sock')
        self.assertEqual(focus_dsh(SID, wait=0), AMBIGUOUS)
        for thread, seen in ((first_thread, first), (second_thread, second)):
            thread.join(2)
            self.assertEqual(seen, [b''])

    def test_only_a_matching_receipt_counts_and_only_selected_is_success(self):
        receipts = [(json.dumps({'status': status}).encode() + b'\n', text) for status, text in dsh.REPLIES.items()]
        receipts += [(b'{"status":"ok"}\n', dsh.UNCONFIRMED), (b'{"status":"selected"\n', dsh.UNCONFIRMED),
                     (b'{"status":["selected"]}\n', dsh.UNCONFIRMED), (b'[{"status":"selected"}]\n', dsh.UNCONFIRMED),
                     (b'\n', dsh.UNCONFIRMED), (None, dsh.UNCONFIRMED)]
        for number, (reply, expected) in enumerate(receipts):
            with self.subTest(reply=reply):
                server, seen, thread = self.serve(f'3{number:02d}-0123456789abcdef.sock', reply=reply)
                started = time.monotonic()
                self.assertEqual(focus_dsh(SID, wait=0, timeout=0.3), expected)
                if reply is None:
                    self.assertGreaterEqual(time.monotonic() - started, 0.3)
                thread.join(2)
                self.assertEqual(seen, [REQUEST])
                server.close()  # 只留下会被拒绝的旧套接字文件，下一个用例仍只有一个在线宿主。

    def test_invalid_identifier_never_opens_a_socket(self):
        _, seen, thread = self.serve('50-dddddddddddddddd.sock')
        with patch.object(dsh.socket, 'socket') as open_socket:
            for invalid in ('', 'session-', OTHER.upper(), SID + '\n', SID + '/other', 5, None):
                self.assertEqual(focus_dsh(invalid, wait=0), INVALID)
            open_socket.assert_not_called()
        thread.join(0.5)
        self.assertEqual(seen, [])

    def test_directory_and_sockets_must_be_private_and_owned_by_the_current_user(self):
        _, seen, thread = self.serve('60-eeeeeeeeeeeeeeee.sock')
        os.chmod(self.folder, 0o755)
        self.assertEqual(focus_dsh(SID, wait=0), UNSAFE)
        os.chmod(self.folder, 0o700)
        uid = os.getuid()
        with patch.object(dsh.os, 'getuid', return_value=uid + 1):
            self.assertEqual(focus_dsh(SID, wait=0), UNSAFE)
        with patch.object(dsh.os, 'getuid', side_effect=[uid, uid + 1]):  # 目录是本人的，套接字不是。
            self.assertEqual(focus_dsh(SID, wait=0), NOT_FOUND)
        elsewhere = self.home / 'elsewhere'
        self.folder.rename(elsewhere)
        os.symlink(elsewhere, self.folder)
        self.assertEqual(focus_dsh(SID, wait=0), UNSAFE)
        thread.join(0.5)
        self.assertEqual(seen, [])

    def test_waits_for_launch_within_bound(self):
        self.assertEqual(inspect.signature(focus_dsh).parameters['wait'].default, 10)
        self.assertEqual(inspect.signature(focus_dsh).parameters['timeout'].default, 8)
        os.rmdir(self.folder)
        started = time.monotonic()
        self.assertEqual(focus_dsh(SID, wait=0), NOT_FOUND)
        self.assertLess(time.monotonic() - started, 1)

        def launch():
            time.sleep(0.3)
            self.folder.mkdir(mode=0o700)
            self.serve('70-ffffffffffffffff.sock')

        threading.Thread(target=launch, daemon=True).start()
        started = time.monotonic()
        self.assertEqual(focus_dsh(SID, wait=3), dsh.REPLIES['selected'])
        self.assertGreaterEqual(time.monotonic() - started, 0.3)

    def test_gives_up_after_bounded_wait_without_a_socket(self):
        started = time.monotonic()
        self.assertEqual(focus_dsh(SID, wait=0.5), NOT_FOUND)
        self.assertGreaterEqual(time.monotonic() - started, 0.5)
