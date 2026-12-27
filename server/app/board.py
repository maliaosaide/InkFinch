"""同一轮采集只合并一次。Mac、手机和管理统计消费同一份快照，不共用投递凭据。"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
import time
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256

from . import collect
from .config import asr_provider
from .progress import PROMPT_PHASES, attention_id
from .replies import ReplyService

LONG_POLL_SEC = 5


def _outcome(row):
    """补齐结果状态。旧接口已有的明确 err 映射为失败，其余按已有信号判断。"""
    if row.get("err"):
        return "failed"
    if row.get("finishedAt"):
        return "completed"
    return "unknown"


# 只随时间变化、不改变可见内容的字段，比较版本时排除。
_VOLATILE = ("since", "finishedAt", "startedAt", "updated", "age")


def _visible(value):
    if isinstance(value, dict):
        return {k: _visible(v) for k, v in value.items() if k not in _VOLATILE}
    if isinstance(value, list):
        return [_visible(v) for v in value]
    return value


def _digest(rows, provider):
    payload = json.dumps([_visible(rows), provider], ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def _apply_live(row, live):
    """插件即时事件优先于同一回合的旧扫描结果。旧回合的迟到事件不覆盖新回合。"""
    if not live:
        return
    current = row.get("turnId")
    if current and current != live["turnId"]:
        return
    was_waiting = row["state"] == "waiting"
    row["state"] = live["state"]
    if live["state"] != "idle":
        row.update(err="", finishedAt=0)
    if live["state"] == "waiting":
        kind = live.get("kind") or "input"
        row["attentionKind"] = kind
        row["progress"] = {"startedAt": 0, **(row.get("progress") or {}), "phase": PROMPT_PHASES[kind]}
    elif live["state"] == "idle" or was_waiting:
        for key in ("progress", "attentionKind", "attentionId"):
            row.pop(key, None)
    outcome = live.get("outcome")
    if live["state"] == "idle" and outcome:
        row["outcome"] = outcome
        row["err"] = "回合失败" if outcome == "failed" else ""
    else:
        row["outcome"] = _outcome(row)


def _duplicates(rows):
    """出现在多个采集行的 conversationKey：手机看不出该投给哪一个，全部关闭回复。"""
    counts = {}
    for row in rows:
        key = row.get("conversationKey")
        if key:
            counts[key] = counts.get(key, 0) + 1
    return {key for key, count in counts.items() if count > 1}


def _decorate(rows, bindings, live):
    """把插件状态合并到采集行。多个采集行共用同一真实会话时，全部关闭发送。"""
    duplicates = _duplicates(rows)
    for row in rows:
        key = row.get("conversationKey")
        binding = bindings.get(key) if key and key not in duplicates else None
        desktop = row.get("kind") in ("DSH", "CODEX")
        # 桌面日志独立刷新，不让心跳覆盖已采集到的审批或忙碌状态。
        # pi 也有采集回合：旧插件租约不能让新一轮提前获得发送能力。
        mismatch = binding and (desktop or row.get("turnId")) and row.get("turnId") != binding["turnRevision"]
        if mismatch or (desktop and row["state"] != "idle"):
            binding = None
        if not desktop:
            _apply_live(row, live.get(key) if key and key not in duplicates else None)
        row.setdefault("outcome", _outcome(row))
        if binding:
            row["reply"] = {k: binding[k] for k in ("canRecord", "canSend", "replyRef", "reason")}
            row["turnRevision"] = binding["turnRevision"]
        else:
            reason = "需要会话插件"
            if key in duplicates:
                reason = "同一会话出现在多个位置"
            elif desktop and row["state"] in ("running", "waiting"):
                reason = "等待输入" if row["state"] == "waiting" else "会话忙"
            elif mismatch:
                reason = "正在核对最新回合"
            elif row.get("kind") == "CODEX" and key:
                reason = "请在使用共享服务的 Codex 桌面端打开此会话"
            elif row.get("kind") == "DSH":
                reason = "请在已启用墨雀插件的 DSH 桌面端打开此会话"
            elif key:
                reason = "会话已失效"
            row["reply"] = {"canRecord": False, "canSend": False, "replyRef": None,
                            "reason": reason if key or row.get("kind") in ("CC", "PI", "OMP") else None}


@dataclass(frozen=True)
class Snapshot:
    revision: str
    rows: list[dict]
    provider: str
    error: str | None
    registered: Counter

    def local_rows(self):
        # 本机看板是只读视图，不持有设备端用于核稿和发送的引用。
        private = {"conversationKey", "turnRevision", "reply"}
        return [{k: v for k, v in row.items() if k not in private} for row in self.rows]

    def host_counts(self, host):
        kind = {"claude": "CC", "pi": "PI", "omp": "OMP", "codex": "CODEX", "dsh": "DSH"}.get(host)
        rows = [r for r in self.rows if kind and r["kind"] == kind
                and (host != "codex" or r.get("conversationKey"))]
        blocked = Counter()
        for row in rows:
            if row["state"] == "waiting":
                blocked["等待输入"] += 1
            elif row["state"] == "running":
                blocked["会话忙"] += 1
            elif not row["reply"]["canSend"]:
                blocked[row["reply"]["reason"] or "未接入"] += 1
        return {"visible": len(rows), "registered": self.registered[host],
                "ready": len(rows) - sum(blocked.values()), "blocked": dict(blocked)}


class BoardState:
    def __init__(self, replies: ReplyService, codex=None):
        self._replies = replies
        self._codex = codex
        self._scan_lock = threading.Lock()
        self._changed = threading.Condition()
        self._events = 0
        self._sampled_event = -1
        self._finished = 0.0
        self._snapshot = None
        self._last_desktop = {}
        self._prompts = {}
        self._digest = None
        self._epoch = secrets.token_hex(8)
        self._revision = 0
        replies.subscribe(self.notify)
        if codex is not None:
            codex.set_notify(self.notify)

    def _match_prompts(self, rows):
        # 插件可能先于磁盘报告等待。replyRef 在状态或回合切换时更新，心跳不变。
        # 采集器补齐同一请求的 ID 后沿用已通知的 ID；下一条不同的请求仍要提醒。
        active = {}
        for row in rows:
            ref = row["reply"]["replyRef"]
            if row["state"] != "waiting" or not ref:
                continue
            kind = row["attentionKind"]
            key = (ref, kind)
            scanned = row.get("attentionId")
            previous, shown = self._prompts.get(key, (None, None))
            if not shown or (scanned and previous and scanned != previous):
                shown = scanned or attention_id(row["conversationKey"], f"{ref}:{kind}")
            row["attentionId"] = shown
            active[key] = (scanned or previous, shown)
        self._prompts = active

    def refresh(self, max_age=0) -> Snapshot:
        """并发请求等同一轮扫描。插件变化优先于缓存，锁内不等待插件回调。"""
        requested = time.monotonic()
        with self._scan_lock:
            provider = asr_provider()
            with self._changed:
                event = self._events
                if (self._snapshot and self._finished >= requested - max_age
                        and self._sampled_event == event and self._snapshot.provider == provider):
                    return self._snapshot
            rows, error, targets = [], None, []
            busy = False

            def index_busy():
                nonlocal busy
                busy = True

            try:
                loaded, active = self._codex.snapshot() if self._codex else ((), ())
                # 插件新登记的运行中会话没有磁盘活动也要进入看板；空闲与否仍由回合和索引核对。
                dsh_active = tuple(state["sessionId"] for state in self._replies.live_states().values()
                                   if state["tool"] == "dsh" and state["state"] == "running")
                raw = collect.scan(self._replies.conversation_key, codex_targets=targets,
                                   codex_active=active, on_codex_busy=index_busy, dsh_active=dsh_active)
                rows = [dict(row) for row in raw]
            except Exception:
                error = "采集暂时不可用"
                busy = False
                targets = []
            if self._codex:
                self._codex.update(None if busy else targets)
            bindings, live = self._replies.board_state(_duplicates(rows))
            _decorate(rows, bindings, live)
            if not error:
                self._match_prompts(rows)
            if busy:
                # SQLite 暂时被写事务占用，不能视为用户关闭会话。只短暂保留已加载行的只读正文。
                error = "Codex 索引忙，正在重试"
                for tid, (at, row) in self._last_desktop.items():
                    if tid in loaded and requested - at < 2 * LONG_POLL_SEC:
                        rows.append(row)
            else:
                self._last_desktop = {}
                ids = {r["id"]: r["threadId"] for r in targets}
                for row in rows:
                    if row.get("id") in ids:
                        cached = dict(row, hint="索引忙，正在重试", reply={"canRecord": False, "canSend": False,
                                      "replyRef": None, "reason": "Codex 索引忙，正在重试"})
                        cached.pop("turnRevision", None)
                        self._last_desktop[ids[row["id"]]] = (requested, cached)
            digest = (_digest(rows, provider), error)
            registered = Counter(state["tool"] for state in live.values())
            with self._changed:
                if digest != self._digest:
                    self._digest = digest
                    self._revision += 1
                    self._changed.notify_all()
                revision = f"{self._epoch}-{self._revision}"
                self._snapshot = Snapshot(revision, rows, provider, error, registered)
                self._sampled_event = event
                self._finished = time.monotonic()
                return self._snapshot

    def notify(self):
        with self._changed:
            self._events += 1
            self._changed.notify_all()

    def _wait(self, after):
        # 一位客户端刷新不能清除另一位客户端尚未处理的唤醒。
        with self._changed:
            self._changed.wait_for(lambda: self._events != self._sampled_event
                                   or self._snapshot.revision != after, LONG_POLL_SEC)

    async def rows_after(self, after) -> Snapshot | None:
        snapshot = await asyncio.to_thread(self.refresh, 1 if after else 0)
        if after != snapshot.revision:
            return snapshot
        await asyncio.to_thread(self._wait, after)
        snapshot = await asyncio.to_thread(self.refresh)
        return None if after == snapshot.revision else snapshot

    def codex_status(self):
        return self._codex.status() if self._codex else None
