"""本机插件登记、目标绑定与投递账本。

插件经 ~/.agentdesk/reply/reply.sock（HTTP over AF_UNIX）登记真实会话、领取待投递消息、
回报回执和即时状态。服务为每个真实会话生成稳定的 conversationKey，为当前插件实例与回合
生成短期 replyRef。手机只能凭 replyRef 投递，服务端每次都重新核对设备、实例、回合与状态。

投递记录保存在墨雀自己的 SQLite：以 (deviceId, messageId) 唯一，正文和音频不入表。
正文只在等待领取的内存里保留，交给插件后即丢弃。
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from hashlib import sha256
from pathlib import Path

from .config import voice_dir

LEASE_MS = 30_000          # 插件必须在此期限内轮询，否则实例与 replyRef 失效
ACCEPT_WINDOW_MS = 10_000  # 请求等待插件领取的窗口
CLAIM_WINDOW_MS = 30_000   # 领取后等待回执的窗口
OUTCOMES = ("confirmed", "rejected", "unknown")
STATUSES = ("accepted", "claimed", "confirmed", "unknown", "rejected")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class ReplyError(Exception):
    def __init__(self, detail: str, status: int = 409):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def _now():
    return int(time.time() * 1000)


def _server_secret():
    """conversationKey 的 HMAC 密钥，保存在私有目录，服务重启后保持不变。"""
    path = voice_dir(create=True) / "secret"
    try:
        secret = bytes.fromhex(path.read_text(encoding="utf-8").strip())
        if len(secret) == 32:
            return secret
    except (OSError, ValueError):
        pass
    secret = secrets.token_bytes(32)
    temp = path.with_name(f".secret.{secrets.token_hex(6)}")
    try:
        with temp.open("x", encoding="utf-8") as stream:
            temp.chmod(0o600)
            stream.write(secret.hex())
        try:
            os.link(temp, path)      # 已有文件时失败，沿用先到者的密钥
        except FileExistsError:
            return bytes.fromhex(path.read_text(encoding="utf-8").strip())
    finally:
        temp.unlink(missing_ok=True)
    return secret


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 20_000 or "\x00" in value:
        raise ReplyError("消息内容无效", 422)
    return value


def _message_id(value):
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise ReplyError("messageId 无效", 422)
    return value.lower()


def _key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ReplyError("目标标识无效", 422)
    return value


def _reply_ref(value):
    if not isinstance(value, str) or not re.fullmatch(r"ref_[0-9a-f]{32}", value):
        raise ReplyError("目标标识无效", 422)
    return value


class ReplyLedger:
    """SQLite 投递记录。唯一键 (device_id, message_id)，崩溃后原样恢复。"""

    def __init__(self, path: Path):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("""CREATE TABLE IF NOT EXISTS replies (
            device_id TEXT NOT NULL, message_id TEXT NOT NULL, conversation_key TEXT NOT NULL,
            reply_ref TEXT NOT NULL, turn_revision TEXT NOT NULL, digest TEXT NOT NULL,
            status TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', updated_at INTEGER NOT NULL,
            PRIMARY KEY (device_id, message_id))""")
        # 上次崩溃时停在 accepted/claimed 的记录进入待核实，绝不自动重投。
        self._db.execute("UPDATE replies SET status='unknown', note='service_restarted' "
                         "WHERE status IN ('accepted', 'claimed')")

    def close(self):
        with self._lock:
            self._db.close()

    def get(self, device_id, message_id):
        with self._lock:
            row = self._db.execute(
                "SELECT status, note FROM replies WHERE device_id=? AND message_id=?",
                (device_id, message_id)).fetchone()
        if not row:
            raise ReplyError("没有这条消息", 404)
        return {"messageId": message_id, "status": row[0], "message": row[1] or None}

    def accept(self, device_id, body):
        """登记请求。相同 ID 与内容返回已有状态，内容不同返回冲突。调用方持有服务锁。"""
        message_id = _message_id(body.get("messageId"))
        conversation_key = _key(body.get("conversationKey"))
        reply_ref = _reply_ref(body.get("replyRef"))
        turn_revision = body.get("turnRevision")
        if not isinstance(turn_revision, str) or not 1 <= len(turn_revision) <= 200:
            raise ReplyError("回合标识无效", 422)
        text = _text(body.get("text"))
        digest = sha256(json.dumps([conversation_key, reply_ref, turn_revision, text],
                                   ensure_ascii=False).encode()).hexdigest()
        with self._lock:
            row = self._db.execute(
                "SELECT digest, status, note FROM replies WHERE device_id=? AND message_id=?",
                (device_id, message_id)).fetchone()
            if row:
                if row[0] != digest:
                    raise ReplyError("同一消息 ID 对应了不同的内容", 409)
                return {"messageId": message_id, "status": row[1], "message": row[2] or None}
            self._db.execute(
                "INSERT INTO replies VALUES (?,?,?,?,?,?,'accepted','',?)",
                (device_id, message_id, conversation_key, reply_ref, turn_revision, digest, _now()))
        return {"messageId": message_id, "status": "accepted", "message": None}

    def set_status(self, device_id, message_id, status, note=""):
        if status not in STATUSES:
            raise ValueError(status)
        with self._lock:
            self._db.execute(
                "UPDATE replies SET status=?, note=?, updated_at=? WHERE device_id=? AND message_id=?",
                (status, note or "", _now(), device_id, message_id))


class ReplyService:
    """把设备请求、插件实例与账本接在一起。单个可重入锁覆盖全部状态转换。"""

    def __init__(self, ledger: ReplyLedger):
        self._lock = threading.RLock()
        self._ledger = ledger
        self._instances = {}      # instanceId -> dict
        self._secret = _server_secret()
        self._listeners = []
        self._ambiguous = set()   # 采集中出现在多个位置的 conversationKey

    def subscribe(self, callback):
        """登记状态变化回调，供看板唤醒长轮询。只在可见状态变化时调用。"""
        with self._lock:
            self._listeners.append(callback)

    def _notify(self):
        for callback in self._listeners:
            callback()

    # ---- 身份

    def conversation_key(self, tool, session_id):
        """同一真实会话在插件重载和服务重启后保持不变。"""
        return hmac.new(self._secret, f"{tool}\0{session_id}".encode(), sha256).hexdigest()[:32]

    @staticmethod
    def _turn(value):
        if not isinstance(value, str) or not 1 <= len(value) <= 200:
            raise ReplyError("回合标识无效", 400)
        return value

    def _instance(self, body):
        nonce = body.get("nonce")
        instance_id = body.get("instanceId")
        if not isinstance(instance_id, str) or not instance_id or not isinstance(nonce, str) or not nonce:
            raise ReplyError("缺少实例标识", 400)
        instance = self._instances.get(instance_id)
        # 字段齐全但实例已失效或不匹配：插件应重新登记。
        if not instance or not hmac.compare_digest(instance["nonce"], nonce):
            raise ReplyError("实例未登记或已失效，请重新登记", 404)
        return instance

    @staticmethod
    def _ready(instance):
        return instance["idle"] and instance["state"] == "idle" and instance["editorEmpty"]

    @staticmethod
    def _visible(instance):
        """会改变看板或投递结果的字段。租约与心跳时间不在其中。"""
        return (instance["turnId"], instance["idle"], instance["editorEmpty"], instance["state"],
                instance.get("outcome"), instance.get("kind"), instance["replyRef"],
                bool(instance["pending"]), bool(instance["claimed"] and instance["claimed"]["open"]))

    # ---- 插件侧

    def register(self, body):
        tool, session_id = body.get("tool"), body.get("sessionId")
        if tool not in ("claude", "pi", "omp", "dsh", "codex") or not isinstance(session_id, str) or not 1 <= len(session_id) <= 200:
            raise ReplyError("登记信息无效", 400)
        turn_id = self._turn(body.get("turnId"))
        idle = body.get("idle") is True
        with self._lock:
            self._expire()
            # 同一工具的同一真实会话只允许一个活跃实例；歧义时一律拒绝。
            if any(i["tool"] == tool and i["sessionId"] == session_id for i in self._instances.values()):
                raise ReplyError("session_ambiguous", 409)
            instance_id = "ins_" + secrets.token_hex(12)
            nonce = secrets.token_urlsafe(24)
            self._instances[instance_id] = {
                "instanceId": instance_id, "nonce": nonce, "tool": tool, "sessionId": session_id,
                "conversationKey": self.conversation_key(tool, session_id),
                "turnId": turn_id, "idle": idle, "editorEmpty": body.get("editorEmpty") is not False,
                "state": "idle" if idle else "running",
                "lease": _now() + LEASE_MS, "replyRef": "ref_" + secrets.token_hex(16),
                "pending": None, "claimed": None}
            self._notify()
            return {"instanceId": instance_id, "nonce": nonce, "leaseMs": LEASE_MS}

    def unregister(self, body):
        """宿主释放会话时立即作废引用，避免重开同一会话还要等租约过期。"""
        with self._lock:
            self._drop(self._instance(body))
            return {"ok": True}

    def _drop(self, instance):
        pending, claimed = instance["pending"], instance["claimed"]
        if pending:
            self._settle(instance, pending, "rejected", "target_gone")
        if claimed and claimed["open"]:
            self._settle(instance, claimed, "unknown", "target_gone")
        del self._instances[instance["instanceId"]]
        self._notify()

    def note_ambiguous(self, keys):
        """记下采集层发现的歧义会话。调用方每轮采集后调用；新出现的歧义会作废 replyRef 并拒绝在途消息。"""
        with self._lock:
            self._expire()
            appeared = set(keys) - self._ambiguous
            self._ambiguous = set(keys)
            for instance in self._instances.values():
                # 只在歧义新出现时作废引用，避免每轮采集都让看板版本前进。
                if instance["conversationKey"] in appeared:
                    instance["replyRef"] = "ref_" + secrets.token_hex(16)
                    if instance["pending"]:
                        self._settle(instance, instance["pending"], "rejected", "target_ambiguous")
                    self._notify()

    def _observe(self, instance, body):
        """插件每次轮询或上报都重新核对回合和输入状态。返回可见状态是否变化。"""
        turn_id = self._turn(body.get("turnId"))
        idle = body.get("idle") is True
        editor_empty = body.get("editorEmpty") is not False
        state = body.get("state") or ("idle" if idle else "running")
        if state not in ("running", "waiting", "idle"):
            raise ReplyError("状态无效", 400)
        outcome, kind = body.get("outcome"), body.get("kind")
        if outcome is not None and (state != "idle" or outcome not in ("completed", "failed", "interrupted")):
            raise ReplyError("结果状态无效", 400)
        if kind is not None and (state != "waiting" or kind not in ("approval", "choice", "input")):
            raise ReplyError("待处理类型无效", 400)
        before = self._visible(instance)
        changed = turn_id != instance["turnId"]
        instance.update(turnId=turn_id, idle=idle, editorEmpty=editor_empty, state=state)
        instance.pop("outcome", None)
        instance.pop("kind", None)
        if outcome is not None:
            instance["outcome"] = outcome
        if kind is not None:
            instance["kind"] = kind
        if changed or state != before[3]:
            # 新回合或状态切换后，旧 replyRef 立即作废。
            instance["replyRef"] = "ref_" + secrets.token_hex(16)
        if instance["pending"] and (changed or not self._ready(instance)):
            # 发现忙、等待输入、回合变化或输入框有字：立即拒绝，不等下一次空闲。
            self._settle(instance, instance["pending"], "rejected", "turn_changed" if changed else "session_busy")
        return self._visible(instance) != before

    def _settle(self, instance, record, status, note):
        self._ledger.set_status(record["deviceId"], record["messageId"], status, note)
        if instance["pending"] is record:
            instance["pending"] = None
        if instance["claimed"] is record:
            record["open"] = False
        self._notify()

    def renew(self, body):
        with self._lock:
            self._expire()
            instance = self._instance(body)
            if self._observe(instance, body):
                self._notify()
            instance["lease"] = _now() + LEASE_MS
            return {"leaseMs": LEASE_MS}

    def poll(self, body):
        with self._lock:
            self._expire()
            instance = self._instance(body)
            if self._observe(instance, body):
                self._notify()
            instance["lease"] = _now() + LEASE_MS
            pending = instance["pending"]
            if not pending or not self._ready(instance) or instance["conversationKey"] in self._ambiguous:
                return {"messageId": None}
            ticket = secrets.token_urlsafe(24)
            text, pending["text"] = pending["text"], None      # 交接后不再保留正文
            instance["pending"] = None
            instance["claimed"] = {"messageId": pending["messageId"], "deviceId": pending["deviceId"],
                                   "ticket": ticket, "open": True, "at": _now()}
            self._ledger.set_status(pending["deviceId"], pending["messageId"], "claimed")
            self._notify()
            return {"messageId": pending["messageId"], "text": text,
                    "ticket": ticket, "expiresAtMs": _now() + CLAIM_WINDOW_MS}

    def ack(self, body):
        outcome = body.get("outcome")
        reason = body.get("reason")
        if outcome not in OUTCOMES:
            raise ReplyError("回执类型无效", 400)
        reason = reason if isinstance(reason, str) and reason.strip() else ""
        with self._lock:
            self._expire()
            instance = self._instance(body)
            claimed = instance["claimed"]
            # 票据按实例、消息与一次性 ticket 关联；回合在领取后变化也不作废。
            if (not claimed or not claimed["open"] or claimed["messageId"] != body.get("messageId")
                    or not hmac.compare_digest(claimed["ticket"], str(body.get("ticket")))):
                raise ReplyError("票据无效或已使用", 409)
            self._settle(instance, claimed, outcome, reason)
            return {"ok": True}

    def report(self, body):
        with self._lock:
            self._expire()
            instance = self._instance(body)
            if self._observe(instance, dict(body, idle=body.get("state") == "idle")):
                self._notify()
            instance["lease"] = _now() + LEASE_MS
            return {"ok": True}

    def _expire(self):
        """租约到期的实例整体失效；仍在租约内的实例结算超时的消息。调用方持有服务锁。"""
        now = _now()
        for instance in list(self._instances.values()):
            pending, claimed = instance["pending"], instance["claimed"]
            if now >= instance["lease"]:
                self._drop(instance)
            elif pending and now >= pending["at"] + ACCEPT_WINDOW_MS:
                self._settle(instance, pending, "rejected", "session_busy")
            elif claimed and claimed["open"] and now >= claimed["at"] + CLAIM_WINDOW_MS:
                self._settle(instance, claimed, "unknown", "ack_timeout")

    # ---- 手机侧

    def board_state(self, ambiguous=None):
        """在同一把锁里处理身份冲突并取出状态和投递能力，避免两次读取跨回合。"""
        with self._lock:
            if ambiguous is None:
                self._expire()
            else:
                self.note_ambiguous(ambiguous)
            out, live = {}, {}
            for instance in self._instances.values():
                ready = (instance["conversationKey"] not in self._ambiguous
                         and self._ready(instance) and not instance["pending"]
                         and not (instance["claimed"] and instance["claimed"]["open"]))
                reason = None
                if not ready:
                    reason = ("同一会话出现在多个位置" if instance["conversationKey"] in self._ambiguous
                              else "等待输入" if instance["state"] == "waiting"
                              else "会话忙" if not instance["idle"] or instance["state"] != "idle"
                              else "本机输入框已有草稿" if not instance["editorEmpty"] else "有消息待确认")
                key = instance["conversationKey"]
                out[key] = {"canRecord": True, "canSend": ready, "replyRef": instance["replyRef"],
                            "turnRevision": instance["turnId"], "reason": reason}
                # sessionId 只留在本机看板采集使用，不进入任何给手机的行。
                live[key] = {"tool": instance["tool"], "sessionId": instance["sessionId"],
                             "state": instance["state"], "turnId": instance["turnId"],
                             "outcome": instance.get("outcome"), "kind": instance.get("kind")}
            return out, live

    def bindings(self):
        return self.board_state()[0]

    def live_states(self):
        return self.board_state()[1]

    def _target(self, conversation_key, reply_ref, turn_revision):
        if conversation_key in self._ambiguous:
            raise ReplyError("同一会话出现在多个位置，请先在 Mac 上处理", 409)
        instance = next((i for i in self._instances.values()
                         if i["conversationKey"] == conversation_key), None)
        if not instance:
            raise ReplyError("目标会话已失效，请刷新", 410)
        if not hmac.compare_digest(instance["replyRef"], _reply_ref(reply_ref)):
            raise ReplyError("目标已变化，请刷新后重试", 409)
        if not isinstance(turn_revision, str) or instance["turnId"] != turn_revision:
            raise ReplyError("会话已进入新回合，请先查看最新回复", 409)
        if not self._ready(instance):
            raise ReplyError("会话正在运行或等待输入，稍后再试", 423)
        return instance

    def submit(self, device_id, body):
        """校验目标后登记请求。账本与服务状态在同一把锁内核对，跨设备也只有一个写入者。"""
        message_id = _message_id(body.get("messageId"))
        with self._lock:
            self._expire()
            record = self._ledger.accept(device_id, body)
            if record["status"] != "accepted" or self._held_by(device_id, message_id):
                return record           # 重复提交（含在途）：返回原状态，不再入队
            try:
                instance = self._target(_key(body["conversationKey"]), body["replyRef"], body["turnRevision"])
            except ReplyError as error:
                self._ledger.set_status(device_id, message_id, "rejected", error.detail)
                self._notify()
                raise
            if instance["pending"] or (instance["claimed"] and instance["claimed"]["open"]):
                self._ledger.set_status(device_id, message_id, "rejected", "in_flight")
                self._notify()
                raise ReplyError("这个会话已有一条消息待确认，请先查询它", 429)
            instance["pending"] = {"messageId": message_id, "text": body["text"],
                                   "deviceId": device_id, "at": _now()}
            self._notify()
            return record

    def _held_by(self, device_id, message_id):
        """这台设备的这条消息是否正由某个实例持有（等待领取或已领取）。"""
        def held(record):
            return bool(record) and (record["deviceId"], record["messageId"]) == (device_id, message_id)

        return any(held(i["pending"]) or held(i["claimed"]) for i in self._instances.values())

    def status(self, device_id, message_id):
        message_id = _message_id(message_id)
        with self._lock:
            self._expire()          # 查询时结算超时，即使插件一直在续租
            return self._ledger.get(device_id, message_id)
