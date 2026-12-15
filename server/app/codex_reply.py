"""只向当前用户的共享 Codex App Server 已加载的桌面会话投递。

看板给出候选线程，宿主确认归属、空闲状态和最后一轮。整个过程不调用
thread/resume，不创建或接管线程。每次核对只查一条回合元数据。
worker 每次连接分别取回两份快照：已加载线程只用于投递资格，运行时处于 active
的线程才交给看板作为仍在进行的主会话；空闲的已加载历史线程不算当前活动。
快照变化时回调唤醒看板重新采集。
"""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from datetime import datetime
from pathlib import Path

from websockets.exceptions import WebSocketException
from websockets.sync.client import unix_connect

from .config import VERSION
from .replies import ReplyError

SOCKET = Path.home() / ".codex/app-server-control/app-server-control.sock"
DESKTOP_LOGS = Path.home() / "Library/Logs/com.openai.codex"

# 给本机看板的状态文案：只说连接情况，不含任何线程 ID 或路径。
_UNSEEN = "尚未连接 Codex 桌面端"
_MISSING = "未检测到 Codex 桌面端"
_WAITING = "等待 Codex 桌面端连接共享服务"
_CONNECTED = "已连接 Codex 桌面端"
_FAILED = "Codex 桌面端连接失败"
_CLOSED = "Codex 桌面端连接已关闭"


def _desktop_initialized(created):
    """首个普通客户端会决定 App Server 的进程级 originator，不能用 initialize 探活。"""
    # 只认本次套接字创建后的本机 WebSocket 握手。日志只决定何时能连接，
    # 不证明线程归属；实际投递仍须核对 loaded、回合和空闲状态。
    fields = {b"hostId=local", b"transport=websocket", b"initialized=true", b"next=connected"}
    for path in sorted(DESKTOP_LOGS.glob("????/??/??/codex-desktop-*.log"), reverse=True):
        try:
            if path.stat().st_mtime < created or not path.is_file():
                continue
            with path.open("rb") as log:
                for line in log:
                    stamp, _, args = line.partition(b" info [AppServerConnection] app_server_connection.state_changed ")
                    if not stamp.endswith(b"Z") or not fields.issubset(args.split()):
                        continue
                    try:
                        connected = datetime.fromisoformat(stamp.decode("ascii")).timestamp()
                    except ValueError:
                        continue
                    if created <= connected <= time.time():
                        return True
        except OSError:
            continue
    return False


class RpcError(Exception):
    """宿主明确拒绝该请求。"""


class _Host:
    def __init__(self, connection):
        self.connection = connection
        self.sequence = 0
        self.call("initialize", {"clientInfo": {"name": "inkfinch", "version": VERSION},
                                 "capabilities": {"experimentalApi": True}})
        connection.send(json.dumps({"method": "initialized"}))

    def call(self, method, params, timeout=3):
        self.sequence += 1
        self.connection.send(json.dumps({"id": self.sequence, "method": method, "params": params}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = json.loads(self.connection.recv(timeout=max(0, deadline - time.monotonic())))
            # 宿主可能先推送通知或自己的请求，只有匹配的响应才能作为回执。
            if not isinstance(msg, dict) or "method" in msg or msg.get("id") != self.sequence:
                continue
            if "error" in msg:
                raise RpcError(method)
            result = msg.get("result")
            if not isinstance(result, dict):
                raise ValueError("缺少宿主响应")
            return result
        raise TimeoutError(method)

    def loaded(self):
        # 省略 limit 时，当前协议默认返回全部已加载线程。
        ids = self.call("thread/loaded/list", {}).get("data")
        if not isinstance(ids, list) or not all(isinstance(tid, str) for tid in ids):
            raise ValueError("宿主返回的线程列表无效")
        return set(ids)

    def active(self, thread_ids):
        """只读查询已加载线程的运行时状态；loaded 列表本身不代表正在运行。"""
        active = set()
        for thread_id in thread_ids:
            try:
                thread = self.call("thread/read", {"threadId": thread_id}).get("thread")
            except RpcError:
                continue  # 线程刚被卸载时不再算活动；传输故障仍由调用方处理。
            if not isinstance(thread, dict) or thread.get("id") != thread_id:
                continue
            status = thread.get("status")
            if isinstance(status, dict) and status.get("type") == "active":
                active.add(thread_id)
        return frozenset(active)

    def matches(self, thread_id, turn_id):
        thread = self.call("thread/read", {"threadId": thread_id}).get("thread")
        if not isinstance(thread, dict) or thread.get("id") != thread_id:
            return False
        status = thread.get("status")
        if not isinstance(status, dict) or status.get("type") != "idle":
            return False
        turns = self.call("thread/turns/list", {"threadId": thread_id, "limit": 1,
                          "sortDirection": "desc", "itemsView": "notLoaded"}).get("data")
        return bool(isinstance(turns, list) and turns and isinstance(turns[0], dict)
                    and turns[0].get("id") == turn_id and
                    turns[0].get("status") in ("completed", "failed", "interrupted"))


class CodexReplyAdapter:
    """后台只处理最新一份候选，设备提交会立即唤醒领取流程。

    没有候选时也连宿主取回已加载列表及其运行时状态：只有 active 线程会作为
    当前活动会话唤醒看板；loaded 仅保留为投递资格。连接只在被唤醒时发生，不自行轮询。
    """

    def __init__(self, service, socket_path=None):
        self._service = service
        self._path = Path(socket_path or SOCKET)
        self._socket_id = None
        self._targets = {}
        self._leases = {}
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._lock = threading.Lock()   # 只保护快照、状态和回调，看板线程读取时不等宿主。
        self._loaded = frozenset()
        self._active = frozenset()
        self._status = {"connected": False, "loaded": 0, "detail": _UNSEEN}
        self._board = None
        service.subscribe(self._wake.set)
        self._worker = threading.Thread(target=self._run, name="inkfinch-codex", daemon=True)
        self._worker.start()

    def set_notify(self, callback):
        """看板登记唤醒回调。已加载或运行时 active 快照变化时在 worker 线程调用，没有变化不调用。"""
        with self._lock:
            self._board = callback

    def snapshot(self):
        """同一连接上的 (已加载线程, 运行时 active 线程) 不可变快照。"""
        with self._lock:
            return self._loaded, self._active

    def loaded_ids(self):
        """宿主最近一次确认已加载的线程 ID，不可变快照；从未连上或已断开时为空。"""
        with self._lock:
            return self._loaded

    def active_ids(self):
        """宿主最近一次确认处于 active 的线程 ID；空闲的已加载线程不在这里。"""
        with self._lock:
            return self._active

    def status(self):
        with self._lock:
            return dict(self._status)

    def update(self, rows):
        # None 表示索引暂时被锁住：保留原租约至恢复或自然过期，但不能领取或投递。
        self._targets = None if rows is None else {
            r["threadId"]: (r["desktopTurnId"], r["turnId"])
            for r in rows if r["state"] == "idle" and r.get("desktopTurnId")}
        self._wake.set()

    def close(self):
        self._closed.set()
        self._wake.set()
        self._worker.join(timeout=4)

    def _publish(self, loaded, active, detail, connected):
        """更新快照和状态。只在已加载或 active 集合变化时唤醒看板，避免无变化的反复连接。"""
        with self._lock:
            changed = loaded != self._loaded or active != self._active
            self._loaded = loaded
            self._active = active
            self._status = {"connected": connected, "loaded": len(loaded), "detail": detail}
            board = self._board
        if changed and board:
            board()

    def _fail(self, detail):
        for tid in list(self._leases):
            self._release(tid)
        self._publish(frozenset(), frozenset(), detail, False)

    def _release(self, thread_id):
        lease = self._leases.pop(thread_id, None)
        if lease:
            try:
                self._service.unregister(lease)
            except ReplyError:
                pass  # 租约已过期。

    def _run(self):
        try:
            while True:
                self._wake.wait()
                self._wake.clear()
                if self._closed.is_set():
                    return
                targets = self._targets
                if targets is not None:
                    for tid in self._leases.keys() - targets.keys():
                        self._release(tid)
                try:
                    info = self._path.stat()
                    if info.st_uid != os.getuid() or not stat.S_ISSOCK(info.st_mode):
                        raise OSError("Codex 套接字不属于当前用户")
                    created = getattr(info, "st_birthtime", info.st_ctime)
                    socket_id = (info.st_dev, info.st_ino, created)
                    if socket_id != self._socket_id:
                        for tid in list(self._leases):
                            self._release(tid)
                        if self._path == SOCKET and not _desktop_initialized(created):
                            # 新套接字还没等到桌面端握手，不能抢先 initialize；旧快照属于旧进程，一并作废。
                            self._publish(frozenset(), frozenset(), _WAITING, False)
                            continue
                        self._socket_id = socket_id
                    with unix_connect(str(self._path), uri="ws://localhost/rpc", proxy=None,
                                      open_timeout=2, close_timeout=1) as connection:
                        if not os.path.samestat(info, self._path.stat()):
                            raise OSError("Codex 套接字已切换")
                        host = _Host(connection)
                        loaded = host.loaded()
                        active = host.active(loaded)
                        self._publish(frozenset(loaded), active, _CONNECTED, True)
                        if targets is None:
                            for tid in self._leases.keys() - loaded:
                                self._release(tid)
                        else:
                            self._sync(host, targets, loaded)
                except FileNotFoundError:
                    self._fail(_MISSING)
                except (OSError, WebSocketException, ValueError, RpcError):
                    self._fail(_FAILED)
        finally:
            for tid in list(self._leases):
                self._release(tid)
            self._publish(frozenset(), frozenset(), _CLOSED, False)

    def _sync(self, host, targets, loaded):
        for tid, (turn, revision) in targets.items():
            if self._closed.is_set():
                return
            try:
                if (tid not in loaded or not host.matches(tid, turn) or
                        (self._targets or {}).get(tid) != (turn, revision)):
                    self._release(tid)
                    continue
                view = {"turnId": revision, "idle": True}
                if tid not in self._leases:
                    self._leases[tid] = self._service.register({"tool": "codex", "sessionId": tid, **view})
                lease = self._leases[tid]
                claim = self._service.poll({**lease, **view})
                if claim["messageId"]:
                    self._deliver(host, tid, turn, revision, lease, claim)
            except (RpcError, ReplyError):
                self._release(tid)

    def _deliver(self, host, tid, turn, revision, lease, claim):
        # 领取后重新核对。进入 turn/start 以后，断线和响应异常都只能标为待核实。
        outcome, reason = "rejected", "turn_changed"
        try:
            if (tid in host.loaded() and host.matches(tid, turn) and not self._closed.is_set()
                    and (self._targets or {}).get(tid) == (turn, revision)
                    and time.time() * 1000 < claim["expiresAtMs"]):
                outcome, reason = "unknown", "ipc_error"
                reply = host.call("turn/start", {
                    "threadId": tid, "clientUserMessageId": claim["messageId"],
                    "input": [{"type": "text", "text": claim["text"]}],
                }, timeout=12)
                started = reply.get("turn")
                if not isinstance(started, dict):
                    return
                new_id = started.get("id")
                if (isinstance(new_id, str) and new_id and new_id != turn
                        and started.get("status") in ("inProgress", "completed", "failed", "interrupted")):
                    outcome, reason = "confirmed", ""
        except RpcError:
            outcome, reason = "rejected", "host_rejected"
        finally:
            self._service.ack({**lease, "messageId": claim["messageId"], "ticket": claim["ticket"],
                               "outcome": outcome, "reason": reason})
            self._release(tid)
