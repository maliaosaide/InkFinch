"""CodexReplyAdapter 的协议级测试：mock WebSocket over UDS 宿主 + 真实 ReplyService。

断言都落在服务可见状态（bindings/status/snapshot）与宿主收到的请求上，不探测 worker
内部实现，不用定时 sleep 等竞态。协议序列按实现：thread/loaded/list 给出投递资格，
逐个 thread/read 只读取得运行时 status（loaded 本身不代表 active）、再核对
status.type=idle 与 thread.id、thread/turns/list 核对最新回合，之后才 register；
poll 之前的核对失败或 IPC 断开都 unregister，账本记录 rejected(target_gone)；
turn/start 之后的传输失败为 unknown。
没有候选行时 worker 同样连宿主取已加载列表和 active 快照：只有 loaded 或 active
变化才回调看板；卸载、断开和守护进程更换都清空快照，握手门槛对发现路径同样生效。
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

try:
    import websockets
    from websockets.sync.server import unix_serve
except ImportError:
    websockets = None

from app import codex_reply
from app.codex_reply import CodexReplyAdapter
from app.replies import ReplyLedger, ReplyService

requires_ws = unittest.skipUnless(websockets is not None, "需要 websockets>=15")

THREAD_ID = "11111111-2222-7333-8444-555555555555"
TURN_ID = "66666666-7777-7333-8444-888888888888"
NEXT_TURN_ID = "99999999-aaaa-7333-8444-bbbbbbbbbbbb"
NEW_TURN_ID = "cccccccc-dddd-7333-8444-eeeeeeeeeeee"
TURN_REVISION = "deadbeefdeadbeefdeadbeefdeadbeef"


class MockDaemon:
    """临时 AF_UNIX 套接字上的 app-server：握手应答、可编程线程与回合。"""

    def __init__(self):
        self.threads = {}     # threadId -> 最新 turnId
        self.busy = set()     # 最新回合仍在运行的线程
        self.fail_turns = threading.Event()
        self.response = "success"
        self.requests = []
        self._lock = threading.Lock()
        self._tmp = tempfile.mkdtemp(prefix="codex-reply-test-")
        self.path = str(Path(self._tmp) / "daemon.sock")
        self._server = unix_serve(self._handler, path=self.path)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def _handler(self, ws):
        try:
            for raw in ws:
                message = json.loads(raw)
                method = message.get("method")
                if not method:
                    continue
                with self._lock:
                    self.requests.append(message)
                if method == "initialize":
                    ws.send(json.dumps({"method": "remoteControl/status/changed", "params": {}}))
                    ws.send(json.dumps({"id": message["id"], "result": {}}))
                elif method == "thread/loaded/list":
                    data = [] if self.fail_turns.is_set() else sorted(self.threads)
                    ws.send(json.dumps({"id": message["id"], "result": {"data": data}}))
                elif method == "thread/read":
                    thread_id = message["params"]["threadId"]
                    if thread_id not in self.threads or self.fail_turns.is_set():
                        ws.send(json.dumps({"id": message["id"],
                                            "error": {"code": -1, "message": "no such thread"}}))
                    else:
                        status = {"type": "active", "activeFlags": []} if thread_id in self.busy else {"type": "idle"}
                        ws.send(json.dumps({"id": message["id"], "result": {"thread": {
                            "id": thread_id, "status": status}}}))
                elif method == "thread/turns/list":
                    thread_id = message["params"]["threadId"]
                    if self.fail_turns.is_set():
                        ws.send(json.dumps({"id": message["id"],
                                            "error": {"code": -1, "message": "no such thread"}}))
                        continue
                    turn_id = self.threads.get(thread_id)
                    status = "inProgress" if thread_id in self.busy else "completed"
                    data = [{"id": turn_id, "items": [], "status": status}] if turn_id else []
                    ws.send(json.dumps({"id": message["id"],
                                        "result": {"data": data, "nextCursor": None}}))
                elif method == "turn/start":
                    if self.response == "disconnect":
                        ws.close()
                        return
                    if self.response == "reject":
                        ws.send(json.dumps({"id": message["id"], "error": {"code": -1}}))
                        continue
                    ws.send(json.dumps({"id": message["id"], "result": {"turn": {
                        "id": NEW_TURN_ID, "items": [], "status": "inProgress"}}}))
        except websockets.ConnectionClosed:
            pass                          # 客户端在断言后主动断开属正常收尾

    def calls(self, method):
        with self._lock:
            return [m for m in self.requests if m.get("method") == method]

    def stop(self):
        """模拟桌面端退出：关掉监听并删掉套接字，之后客户端只能看到文件不存在。"""
        if self._thread.is_alive():
            self._server.shutdown()
            self._thread.join(timeout=2)
        Path(self.path).unlink(missing_ok=True)

    def close(self):
        self.stop()
        shutil.rmtree(self._tmp, ignore_errors=True)


class ServiceCase(unittest.TestCase):
    """真实 ReplyService + 隔离临时目录，不触碰 ~/.agentdesk。"""

    def setUp(self):
        from app import config
        tmp = Path(tempfile.mkdtemp(prefix="codex-reply-svc-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        patcher = patch.object(config, "VOICE_DIR", tmp / "voice")
        patcher.start()
        self.addCleanup(patcher.stop)
        config.voice_dir(create=True)
        self.service = ReplyService(ReplyLedger(tmp / "voice" / "replies.db"))
        self.addCleanup(self.service._ledger.close)
        self.daemon = MockDaemon()
        self.addCleanup(self.daemon.close)
        self.adapter = CodexReplyAdapter(self.service, socket_path=self.daemon.path)
        self.addCleanup(self.adapter.close)
        self.key = self.service.conversation_key("codex", THREAD_ID)

    def row(self, state="idle"):
        return {"threadId": THREAD_ID, "desktopTurnId": TURN_ID,
                "turnId": TURN_REVISION, "state": state, "kind": "CODEX"}

    def _wait_for(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False


@requires_ws
class RegistrationTests(ServiceCase):
    """空闲候选通过 loaded/read/turns 核对后才出现在 bindings 里。"""

    def test_auto_discovery_waits_for_local_desktop_on_this_socket(self):
        # 抢在桌面端前 initialize 会改写该进程随后新建的所有线程来源。
        self.adapter.close()
        logs = Path(self.daemon.path).parent / "logs"
        log = logs / "2026/12/15/codex-desktop-test.log"
        log.parent.mkdir(parents=True)
        socket = logs.parent / "control.sock"
        socket.symlink_to(self.daemon.path)
        self.enterContext(patch.object(codex_reply, "SOCKET", socket))
        self.enterContext(patch.object(codex_reply, "DESKTOP_LOGS", logs))
        adapter = CodexReplyAdapter(self.service)
        self.addCleanup(adapter.close)
        self.daemon.threads[THREAD_ID] = TURN_ID

        def event(when, host="local", transport="websocket", initialized="true"):
            stamp = when.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            return (f"{stamp} info [AppServerConnection] app_server_connection.state_changed "
                    f"cause=post_initialize_connection_state hostId={host} initialized={initialized} "
                    f"next=connected transport={transport}\n")

        now = datetime.now(timezone.utc)
        log.write_text(event(now - timedelta(minutes=1)) + event(now, host="remote") +
                       event(now, transport="stdio") + event(now, initialized="false"))
        adapter.update([self.row()])
        self.assertFalse(self._wait_for(lambda: self.daemon.calls("initialize"), timeout=0.4))
        log.write_text(event(datetime.now(timezone.utc)))
        adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        self.assertEqual(self.daemon.calls("initialize")[0]["params"]["clientInfo"]["name"], "inkfinch")
        previous = self.service.bindings()[self.key]["replyRef"]

        # 守护进程换了，即使加载同一线程和回合也必须等新的握手，不能沿用旧引用。
        restarted = MockDaemon()
        self.addCleanup(restarted.close)
        restarted.threads[THREAD_ID] = TURN_ID
        socket.unlink()
        socket.symlink_to(restarted.path)
        adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key not in self.service.bindings()))
        self.assertEqual(restarted.calls("initialize"), [])
        log.write_text(event(datetime.now(timezone.utc)))
        adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        self.assertNotEqual(self.service.bindings()[self.key]["replyRef"], previous)

    def test_idle_candidate_binds_with_hashed_turn_revision(self):
        self.daemon.threads[THREAD_ID] = TURN_ID
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        binding = self.service.bindings()[self.key]
        self.assertEqual(binding["turnRevision"], TURN_REVISION)
        self.assertTrue(binding["canSend"])
        methods = [m["method"] for m in self.daemon.requests]
        self.assertEqual(methods[0], "initialize")
        self.assertEqual(methods[1], "initialized")
        self.assertEqual(methods.index("thread/loaded/list"), 2)
        self.assertEqual(methods.index("thread/read"), 3)
        self.assertEqual(methods.index("thread/turns/list"), 5)
        # 首次至少有一次取运行时状态、一次在投递前复核；都不带 includeTurns，也不读取正文。
        reads = self.daemon.calls("thread/read")
        self.assertGreaterEqual(len(reads), 2)
        self.assertTrue(all(r["params"] == {"threadId": THREAD_ID} for r in reads))
        turns = self.daemon.calls("thread/turns/list")[0]["params"]
        self.assertEqual(turns, {"threadId": THREAD_ID, "limit": 1,
                                 "sortDirection": "desc", "itemsView": "notLoaded"})

    def test_running_row_is_ignored(self):
        self.adapter.update([self.row(state="running")])
        # 没有可投递候选时仍会连宿主取已加载列表，但不会核对或登记这一行。
        self.assertTrue(self._wait_for(lambda: self.daemon.calls("thread/loaded/list")))
        self.assertFalse(self._wait_for(lambda: self.service.bindings(), timeout=0.8))
        self.assertEqual(self.daemon.calls("thread/read"), [])

    def test_stale_turn_gets_no_binding(self):
        self.daemon.threads[THREAD_ID] = NEXT_TURN_ID
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.daemon.calls("thread/turns/list")))
        self.assertFalse(self._wait_for(lambda: bool(self.service.bindings()), timeout=0.8))
        # 回合对不上只影响投递：线程仍算已加载、可被宿主核对，但不是运行时 active。
        self.assertEqual(self.adapter.loaded_ids(), frozenset({THREAD_ID}))
        self.assertEqual(self.adapter.active_ids(), frozenset())


@requires_ws
class DiscoveryTests(ServiceCase):
    """没有候选行也取回已加载列表和 active 快照；只有快照变化才唤醒看板，卸载、断开即清空。"""

    def setUp(self):
        super().setUp()
        self.notified = []
        self.adapter.set_notify(lambda: self.notified.append(1))

    def test_no_rows_wakeup_discovers_loaded_and_notifies_once_per_change(self):
        self.daemon.threads[THREAD_ID] = TURN_ID
        self.assertEqual(self.adapter.status(), {"connected": False, "loaded": 0, "detail": "尚未连接 Codex 桌面端"})
        self.adapter.update([])
        self.assertTrue(self._wait_for(lambda: self.adapter.loaded_ids() == frozenset({THREAD_ID})))
        status = self.adapter.status()
        self.assertEqual((status["connected"], status["loaded"]), (True, 1))
        self.assertEqual(set(status), {"connected", "loaded", "detail"})
        self.assertNotIn(THREAD_ID, status["detail"])
        self.assertIsInstance(self.adapter.loaded_ids(), frozenset)
        self.assertEqual(self.adapter.snapshot(), (frozenset({THREAD_ID}), frozenset()))
        self.assertEqual(len(self.notified), 1)
        # 快照没变就不再唤醒看板；发现路径只读一次运行时状态，不取回合、正文，更不会恢复或发消息。
        self.assertEqual([r["params"] for r in self.daemon.calls("thread/read")],
                         [{"threadId": THREAD_ID}])
        self.assertEqual(self.daemon.calls("thread/turns/list"), [])
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        self.assertEqual(len(self.notified), 1)
        self.assertEqual(self.daemon.calls("thread/resume"), [])
        self.assertEqual(self.daemon.calls("turn/start"), [])

    def test_busy_loaded_thread_is_listed_as_active_but_never_bound(self):
        # 宿主说最新回合还在跑：loaded 有它且运行时 active，但不是空闲候选，不登记；
        # 回合结束且与候选一致后才登记。
        self.daemon.threads[THREAD_ID] = TURN_ID
        self.daemon.busy.add(THREAD_ID)
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.adapter.loaded_ids() == frozenset({THREAD_ID})))
        self.assertEqual(self.adapter.active_ids(), frozenset({THREAD_ID}))
        self.assertTrue(self._wait_for(lambda: self.daemon.calls("thread/read")))
        self.assertEqual(self.daemon.calls("thread/turns/list"), [])
        self.assertFalse(self._wait_for(lambda: self.service.bindings(), timeout=0.8))
        self.daemon.busy.discard(THREAD_ID)
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.adapter.active_ids() == frozenset()))
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))

    def test_active_change_without_candidates_notifies_board(self):
        self.daemon.threads[THREAD_ID] = TURN_ID
        self.daemon.busy.add(THREAD_ID)
        self.adapter.update([])
        self.assertTrue(self._wait_for(lambda: self.adapter.active_ids() == frozenset({THREAD_ID})))
        self.assertEqual(len(self.notified), 1)
        self.assertEqual(self.adapter.loaded_ids(), frozenset({THREAD_ID}))
        self.daemon.busy.discard(THREAD_ID)
        self.adapter.update([])
        self.assertTrue(self._wait_for(lambda: self.adapter.active_ids() == frozenset()))
        self.assertEqual(self.adapter.loaded_ids(), frozenset({THREAD_ID}))
        self.assertEqual(len(self.notified), 2)
        # 看板唤醒只看快照变化；发现路径不核对候选、不读取回合正文、不登记投递。
        self.assertEqual(self.daemon.calls("thread/turns/list"), [])
        self.assertEqual(self.daemon.calls("turn/start"), [])
        self.assertEqual(self.service.bindings(), {})

    def test_locked_index_suspends_without_replacing_a_verified_lease(self):
        self.daemon.threads[THREAD_ID] = TURN_ID
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        ref = self.service.bindings()[self.key]['replyRef']
        before = len(self.daemon.calls('thread/loaded/list'))
        self.adapter.update(None)
        self.assertTrue(self._wait_for(lambda: len(self.daemon.calls('thread/loaded/list')) > before))
        self.assertEqual(self.service.bindings()[self.key]['replyRef'], ref)
        self.daemon.threads.clear()
        self.adapter.update(None)
        self.assertTrue(self._wait_for(lambda: self.key not in self.service.bindings()))
        self.assertEqual(self.daemon.calls('turn/start'), [])

    def test_unload_and_disconnect_clear_snapshot_and_leases(self):
        self.daemon.threads[THREAD_ID] = TURN_ID
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        self.assertEqual(len(self.notified), 1)
        # 桌面端关掉线程：快照变化唤醒看板，租约随之释放。
        del self.daemon.threads[THREAD_ID]
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key not in self.service.bindings()))
        self.assertEqual(self.adapter.loaded_ids(), frozenset())
        self.assertEqual(len(self.notified), 2)
        # 重新打开后再退出桌面端：套接字消失，状态改为未检测到，不再有租约。
        self.daemon.threads[THREAD_ID] = TURN_ID
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        self.daemon.stop()
        self.adapter.update([self.row()])
        # 在途连接可能先报「连接失败」，之后每次唤醒只 stat 到套接字不在，稳定为「未检测到」。
        self.assertTrue(self._wait_for(
            lambda: self.adapter.status()["detail"] == "未检测到 Codex 桌面端", timeout=4.0))
        self.assertEqual(self.adapter.status(), {"connected": False, "loaded": 0, "detail": "未检测到 Codex 桌面端"})
        self.assertEqual(self.adapter.loaded_ids(), frozenset())
        self.assertTrue(self._wait_for(lambda: self.key not in self.service.bindings()))
        self.assertEqual(len(self.notified), 4)

    def test_discovery_without_candidates_waits_for_desktop_handshake(self):
        # 没有候选也不能抢先 initialize：那会改写桌面端随后新建线程的来源。
        self.adapter.close()
        logs = Path(self.daemon.path).parent / "logs"
        log = logs / "2026/12/15/codex-desktop-test.log"
        log.parent.mkdir(parents=True)
        socket = logs.parent / "control.sock"
        socket.symlink_to(self.daemon.path)
        self.enterContext(patch.object(codex_reply, "SOCKET", socket))
        self.enterContext(patch.object(codex_reply, "DESKTOP_LOGS", logs))
        adapter = CodexReplyAdapter(self.service)
        self.addCleanup(adapter.close)
        notified = []
        adapter.set_notify(lambda: notified.append(1))
        self.daemon.threads[THREAD_ID] = TURN_ID
        adapter.update([])
        self.assertFalse(self._wait_for(lambda: self.daemon.calls("initialize"), timeout=0.4))
        self.assertEqual(adapter.status(), {"connected": False, "loaded": 0, "detail": "等待 Codex 桌面端连接共享服务"})
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        log.write_text(f"{stamp} info [AppServerConnection] app_server_connection.state_changed "
                       "cause=post_initialize_connection_state hostId=local initialized=true "
                       "next=connected transport=websocket\n")
        adapter.update([])
        self.assertTrue(self._wait_for(lambda: adapter.loaded_ids() == frozenset({THREAD_ID})))
        self.assertEqual(len(notified), 1)
        self.assertEqual([m["method"] for m in self.daemon.requests][:2], ["initialize", "initialized"])
        # 只取列表和运行时状态，不取回合正文。
        self.assertEqual([r["params"] for r in self.daemon.calls("thread/read")],
                         [{"threadId": THREAD_ID}])
        self.assertEqual(self.daemon.calls("thread/turns/list"), [])
        self.assertEqual(self.service.bindings(), {})


@requires_ws
class DeliveryTests(ServiceCase):
    """submit 直接唤醒 worker：poll -> 重新核对 -> turn/start -> ack。"""

    def _bind_and_submit(self):
        self.daemon.threads[THREAD_ID] = TURN_ID
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        binding = self.service.bindings()[self.key]
        message_id = str(uuid.uuid4())
        record = self.service.submit("dev-1", {"messageId": message_id,
                                               "conversationKey": self.key,
                                               "replyRef": binding["replyRef"],
                                               "turnRevision": TURN_REVISION,
                                               "text": "hi"})
        self.assertEqual(record["status"], "accepted")
        return message_id

    def test_submit_wakes_poll_and_turn_start_without_board_scan(self):
        message_id = self._bind_and_submit()
        self.assertTrue(self._wait_for(
            lambda: self.service.status("dev-1", message_id)["status"] == "confirmed"))
        self.assertEqual(len(self.daemon.calls("turn/start")), 1)
        started = self.daemon.calls("turn/start")[0]["params"]
        self.assertEqual(started["clientUserMessageId"], message_id)
        self.assertEqual(started["threadId"], THREAD_ID)
        self.assertEqual(started["input"], [{"type": "text", "text": "hi"}])

    def test_lost_candidate_rejects_dangling_request(self):
        message_id = self._bind_and_submit()
        self.adapter.update([])          # 候选行消失 -> 释放租约并结算
        self.assertTrue(self._wait_for(lambda: self.key not in self.service.bindings()))
        self.assertEqual(self.service.status("dev-1", message_id),
                         {"messageId": message_id, "status": "rejected",
                          "message": "target_gone"})

    def test_disconnect_after_dispatch_never_replays(self):
        self.daemon.response = "disconnect"
        message_id = self._bind_and_submit()
        self.assertTrue(self._wait_for(
            lambda: self.service.status("dev-1", message_id)["status"] == "unknown"))
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        self.assertEqual(len(self.daemon.calls("turn/start")), 1)

    def test_explicit_host_error_is_rejected(self):
        self.daemon.response = "reject"
        message_id = self._bind_and_submit()
        self.assertTrue(self._wait_for(
            lambda: self.service.status("dev-1", message_id)["status"] == "rejected"))
        self.assertEqual(self.service.status("dev-1", message_id)["message"], "host_rejected")

    def test_daemon_failure_before_poll_rejects_request(self):
        self.daemon.threads[THREAD_ID] = TURN_ID
        self.adapter.update([self.row()])
        self.assertTrue(self._wait_for(lambda: self.key in self.service.bindings()))
        # 在服务锁内先布置失败，再提交，保证提交唤醒时核对必然失败。
        with self.service._lock:
            self.daemon.fail_turns.set()
            binding = self.service.bindings()[self.key]
            message_id = str(uuid.uuid4())
            self.service.submit("dev-1", {"messageId": message_id,
                                          "conversationKey": self.key,
                                          "replyRef": binding["replyRef"],
                                          "turnRevision": TURN_REVISION, "text": "hi"})
        self.assertTrue(self._wait_for(lambda: self.key not in self.service.bindings()))
        self.assertEqual(self.service.status("dev-1", message_id)["status"], "rejected")

    def test_close_rejects_dangling_request(self):
        message_id = self._bind_and_submit()
        self.adapter.close()
        self.assertTrue(self._wait_for(lambda: self.key not in self.service.bindings()))
        self.assertEqual(self.service.status("dev-1", message_id)["status"], "rejected")
