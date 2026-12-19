"""采集终端 agent、tmux 画面、Claude transcript/subagent 和 Codex、DSH 桌面会话。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from . import agy
from .codex import desktop_rows
from .config import HOME
from .omp_sessions import omp_fields, omp_record
from .pi_sessions import pi_fields, pi_record
from .progress import activity

ZSTD = shutil.which("zstd") or "/opt/homebrew/bin/zstd"
AGENT_BINS = ("claude", "codex", "agy", "pi", "omp")
RECENT_HOURS = 12
LIVE_WINDOW = 1800_000
DSH_WINDOW_SECONDS = 10 * 60
DSH_ACTIVITY = {
    'turn/start', 'turn/end', 'step/start', 'step/end', 'user/message', 'assistant/message',
    'tool/call', 'tool/result', 'approval/asked', 'approval/decided', 'llm/retry', 'llm/retry-started',
}
SNIPPET = 200
DETAIL_MAX = 32_000  # Markdown 正文与终端预览分开限长，保留长回复的标题和开头。
PANE_MAX = 4000
PANE_LINES = 40     # 详情页从 pane 里抓多少行（TUI 一屏大约 48 行）

_cache = {}
_lock = threading.Lock()


# ---------------------------------------------------------------- 采集

def _decompress(path):
    try:
        return subprocess.run([ZSTD, "-dc", str(path)], capture_output=True, timeout=20).stdout.decode("utf-8", "replace")
    except Exception:
        return ""


def _cwd_of(pid):
    try:
        out = subprocess.run(["lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"],
                             capture_output=True, text=True, timeout=6).stdout
        for line in out.splitlines():
            if line.startswith("n/"):
                return line[1:]
    except Exception:
        pass
    return ""


@dataclass
class _Agent:
    pid: str
    tty: str
    kind: str
    started: int
    cwd: str
    status: str = ""
    transcript: Path | None = None
    status_at: int = 0
    waiting_for: str = ""
    session_id: str = ""


def _claude_sessions():
    """Claude Code 的登记表会随 /clear、恢复会话更新。PID 可能复用，必须同时核对启动时间。"""
    sessions = {}
    for path in HOME.glob(".claude*/sessions/[0-9]*.json"):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict) or str(meta.get("pid")) != path.stem:
            continue
        start = meta.get("procStart")
        if isinstance(start, str):
            sessions[path.stem, " ".join(start.split())] = (path.parent.parent / "projects", meta)
    return sessions


def _ps_agents():
    # 与登记表的 procStart 一样，取 UTC 的绝对时间；不能用每轮取整的 etime 作行标识。
    out = subprocess.run(["ps", "-Aww", "-o", "pid=,tty=,lstart=,command="],
                         env={**os.environ, "TZ": "UTC", "LC_ALL": "C"},
                         capture_output=True, text=True, errors="replace", timeout=10).stdout
    sessions = _claude_sessions()
    agents, unregistered = [], []
    for line in out.splitlines():
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        pid, tty = parts[:2]
        start = " ".join(parts[2:7])
        command = parts[7].split()
        kind = Path(command[0]).name
        if kind == "codex" and tty == "??" and "app-server" in command:
            continue  # 桌面进程会把 -c 等选项放在 app-server 前面。
        projects, meta = sessions.get((pid, start), (None, {}))
        if kind == "node" and tty.startswith("tty") and pi_record(HOME, pid, start):
            kind = "pi"  # 通过 Node 启动时，只凭当前进程的扩展登记识别。
        elif kind in ("node", "bun") and tty.startswith("tty") and omp_record(HOME, pid, start):
            # npm/bun 安装的 OMP 启动器进程名可能是 bun/node；仍以扩展登记、TTY 和进程身份为准。
            kind = "omp"
        if kind == "omp" and not (tty.startswith("tty") and omp_record(HOME, pid, start)):
            # OMP 的子代理、守护进程、headless/RPC 和尚未加载扩展的进程都不算可观测主会话。
            continue
        if kind not in AGENT_BINS:
            if not meta:
                continue
            kind = "claude"  # 由启动器或带版本号的可执行文件拉起
        if kind != "claude":
            meta = {}
        dt = datetime.strptime(start, "%a %b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
        cwd = meta.get("cwd") or _cwd_of(pid)
        agent = _Agent(pid, tty if tty.startswith("tty") else "", kind, int(dt.timestamp()), cwd)
        agents.append(agent)
        if meta:
            agent.status = meta.get("status")
            agent.status_at = meta.get('statusUpdatedAt') or 0
            agent.waiting_for = meta.get('waitingFor') or ''
            sid = meta.get("sessionId")
            agent.session_id = sid or ''
            # 新终端尚未写入第一条消息时，宁可留空，也不能借用同目录其他会话。
            if isinstance(sid, str) and re.fullmatch(r"[\w-]+", sid):
                agent.transcript = next(projects.glob(f"*/{sid}.jsonl"), None)
        elif kind == "claude":
            unregistered.append(agent)

    for agent in unregistered:
        if agent.cwd and sum(a.kind == "claude" and a.cwd == agent.cwd for a in agents) == 1:
            agent.transcript = _legacy_transcript(agent)
    return agents


def _pane_map():
    import glob as _glob
    socks = _glob.glob(str(HOME / ".claude*" / "session-continuity" / "runtime" / "tmux" / "*.sock"))
    default = f"/tmp/tmux-{os.getuid()}/default"
    if os.path.exists(default):
        socks.append(default)
    panes, detached = {}, set()
    for sock in socks:
        try:
            out = subprocess.run(["tmux", "-S", sock, "list-panes", "-a", "-F",
                                  "#{pane_tty}|#{pane_id}|#{pane_pid}|#{session_attached}"],
                                 capture_output=True, text=True, timeout=5).stdout
        except Exception:
            continue
        for line in out.splitlines():
            fields = line.split("|")
            if len(fields) != 4:
                continue
            tty, pane, pid, clients = fields
            tty = os.path.basename(tty)
            # Claude Code 关窗后仍会托管进程。只认私有 tmux 明确报告的零连接，
            # 不把用户主动放到普通 tmux 后台的任务当成已关闭。
            if sock != default and clients == "0":
                detached.add((tty, pid))
            else:
                panes[tty] = (sock, pane)
    return panes, detached


_PANE_NOISE = ("─", "bypass permissions", "esc to interrupt", "Tip:", "shift+tab",
               " tokens", "⏵⏵", "Max |", "Budget", "% ·", "k |")

# 只认 TUI 底部的中断提示，不拿画面内容猜是否正在工作。
_PANE_BUSY = ("esc to interrupt", "ctrl+c to interrupt", "esc to cancel")


def _pane_view(sock, pane, short_n=3):
    """返回 (短摘要, 详情正文, 是否正在忙)。

    短摘要给通知和列表用（最后 n 行、截到 SNIPPET）；正文给详情页下滑用
    （最多 PANE_LINES 行 / PANE_MAX 字），只在页面里展示，不进通知。

    忙与否只看 TUI 底部的「esc to interrupt」提示，不能用画面有没有内容来判断：
    空闲会话的 pane 里也有上一轮的文字，那样会永远显示"运行中"、永远不触发通知。
    """
    try:
        out = subprocess.run(["tmux", "-S", sock, "capture-pane", "-p", "-t", pane],
                             capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return "", "", False
    busy = any(m in out for m in _PANE_BUSY)
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    keep = []
    for l in reversed(lines):
        if l.startswith("❯") or any(x in l for x in _PANE_NOISE):
            continue
        keep.append(l)
        if len(keep) >= PANE_LINES:
            break
    keep.reverse()

    def clean(s):
        return re.sub(r"[\U0001F000-\U0001FAFF\u2190-\u2BFF\u25A0-\u25FF\uFE0F\uFFFD]", "", s)

    short = " / ".join(clean(x) for x in keep[-short_n:])
    short = re.sub(r"\s{2,}", " ", short).strip()[:SNIPPET]
    full = "\n".join(clean(x) for x in keep).strip()
    return short, full[-PANE_MAX:], busy


def parse_claude(path):
    state, ts = 'idle', 0
    # 回合状态和阅读正文各自推进。用户输入和工具记录不能覆盖最近一条可见回复。
    body, previous = '', False
    openers = []          # 用户开过的话题，用来给同名会话起个可读的标签
    calls, done, api_ts, turn_start = {}, set(), 0, 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        typ, msg = d.get("type"), d.get("message") or {}
        if typ not in ("user", "assistant"):
            if typ in ("api-request", "api-request-blob") and d.get("timestamp"):
                try:
                    api_ts = max(api_ts, int(datetime.fromisoformat(
                        d["timestamp"].replace("Z", "+00:00")).timestamp() * 1000))
                except Exception:
                    pass
            continue
        content = msg.get('content') or []
        if isinstance(content, str):
            content = [{'type': 'text', 'text': content}]
        blocks = [b for b in content if isinstance(b, dict)]
        texts = [b['text'].strip() for b in blocks
                 if b.get('type') == 'text' and isinstance(b.get('text'), str) and b['text'].strip()]
        text = '\n\n'.join(texts)
        if text in ('[Request interrupted by user]', '[Request interrupted by user for tool use]'):
            state = 'idle'
            calls.clear()
            done.clear()
            continue
        if typ == 'assistant' and (d.get('isMeta') or d.get('isApiErrorMessage') or msg.get('model') == '<synthetic>'):
            continue
        raw = d.get('timestamp')
        if raw:
            try:
                ts = int(datetime.fromisoformat(raw.replace('Z', '+00:00')).timestamp() * 1000)
            except (AttributeError, ValueError):
                pass
        if typ == 'user':
            results = [b.get('tool_use_id') for b in blocks if b.get('type') == 'tool_result']
            if results:
                done.update(results)
                state = 'running'
            elif (text and not d.get('isMeta') and not d.get('sourceToolUseID')
                  and '<system-reminder' not in text and 'Available agent types' not in text):
                openers.append(text)
                turn_start, previous, state = ts, bool(body), 'running'
                calls.clear()
                done.clear()
        else:
            if text:
                body, previous = text[:DETAIL_MAX], False
            tools = [b for b in blocks if b.get('type') == 'tool_use']
            if tools:
                calls.update((b.get('id'), b.get('name') or '?') for b in tools)
                state = 'running'
            elif msg.get('stop_reason') == 'end_turn':
                state = 'idle'
    pending = [n for i, n in calls.items() if i not in done]
    question = next((key for key, name in calls.items() if name == 'AskUserQuestion' and key not in done), None)
    generating = state == 'running' and api_ts > ts + 500 and time.time() * 1000 - api_ts < 180_000
    phase = '正在生成回复' if generating else '正在处理任务'
    return state, ts, pending, body, previous, _session_hint(openers), turn_start, len(calls.keys() & done), question, phase


_ACKS = {"继续", "好", "好的", "ok", "okay", "yes", "嗯", "可以", "行", "对"}


def _session_hint(openers):
    """给会话起一个短标签：优先第一句像人话的开场白，退而求其次用最近一句。

    跳过 URL、系统注入、skill 前言、单字确认——这些不能说明这个会话在干什么。
    """
    def usable(t):
        t = t.strip()
        if len(t) < 6 or t.lower() in _ACKS:
            return False
        if t.startswith(("http", "<", "[", "Base directory", "Caveat:", "This session")):
            return False
        return any(c.isalpha() or "\u4e00" <= c <= "\u9fff" for c in t)

    def shape(t):
        t = " ".join(t.split())
        t = re.split(r"[。？！?！\n]|\s\u2014\s", t)[0].strip("，,。.、:：;；")
        return t[:20] + ("…" if len(t) > 20 else "")

    for t in openers:
        if usable(t):
            return shape(t)
    for t in reversed(openers):
        if usable(t):
            return shape(t)
    return ""


def parse_dsh(path):
    state, ts, title, snippet, cwd, err = "idle", 0, "", "", "", ""
    turn_id, finished_at = "", 0
    started, completed, generating = 0, 0, False
    calls, approvals = {}, {}
    for line in _decompress(path).splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        t = d.get("type")
        data = d.get('data') or {}
        # 恢复旧对话会写 session/end-seed；它和标题更新都不是新的回合活动。
        event_time = d.get("time")
        if isinstance(t, str) and t in DSH_ACTIVITY and isinstance(event_time, int):
            ts = max(ts, event_time)
        if t == "session":
            cwd = d.get("cwd") or cwd
        elif t in ("turn/start", "turn/end"):
            turn = data.get("turn")
            if turn is not None:
                turn_id = str(turn)  # 第 0 轮也是有效回合。
            elif t == "turn/start" or not turn_id:
                turn_id = f"start:{ts}"
            err, finished_at = "", 0
            if t == "turn/start":
                state, snippet = "running", ""
                started, completed, generating = ts, 0, False
                calls.clear()
                approvals.clear()
            else:
                state = "idle"
                kind = (data.get("reason") or {}).get("kind")
                # 取消只结束运行态，不发完成或失败通知。标题更新也不能改变结束时间。
                if kind not in ("aborted", "interrupted", "cancelled", "canceled"):
                    finished_at = d.get("time") or 0
                    err = "" if kind in (None, "completed") else str(kind)
        elif t == 'tool/call' and data.get('callId'):
            calls[data['callId']] = data.get('name') or 'tool'
        elif t == 'tool/result':
            if calls.pop((data.get('message') or {}).get('toolCallId'), None) is not None:
                completed += 1
        elif t == 'approval/asked' and data.get('id'):
            approvals[data['id']] = data.get('toolName')
        elif t == 'approval/decided':
            approvals.pop(data.get('id'), None)
        elif t in ('step/start', 'step/end'):
            generating = t == 'step/start'
        elif t == "session/title":
            title = data.get("title") or title
        elif t == "assistant/message":
            generating = False
            for c in (data.get("message") or {}).get("content") or []:
                if c.get("type") == "text" and (c.get("text") or "").strip():
                    snippet = c["text"].strip()
    extra = {}
    if state == 'running':
        scope = f'dsh:{path.parent.name}:{turn_id}'
        choice = next((i for i, name in calls.items() if name == 'ask_user_question'), None)
        prompt = None
        if approvals:
            prompt = ('approval', scope, next(iter(approvals)))
        elif choice:
            prompt = ('choice', scope, choice)
        phase = '正在生成回复' if generating else '正在处理任务'
        extra = activity(started, phase, completed=completed, tool=next(iter(calls.values()), ''), prompt=prompt)
    return state, ts, title, snippet, cwd, err, turn_id, finished_at, extra


def _cached(key, stat, parser, path):
    with _lock:
        hit = _cache.get(key)
    if hit and hit[:2] == (stat.st_mtime, stat.st_size):
        return hit[2]
    data = parser(path)
    with _lock:
        _cache[key] = (stat.st_mtime, stat.st_size, data)
    return data


def _subagents(trans):
    out = []
    # 同一项目下其他会话的子任务不属于当前终端。
    for meta_f in (trans.with_suffix("") / "subagents").glob("agent-*.meta.json"):
        try:
            meta = json.loads(meta_f.read_text())
            mt = meta_f.with_suffix("").with_suffix(".jsonl").stat().st_mtime
        except (OSError, ValueError):
            continue
        if time.time() - mt > 1800:
            continue
        out.append({"type": meta.get("agentType") or "subagent",
                    "desc": (meta.get("description") or "")[:60],
                    "finished": bool(meta.get("finished")),
                    "age": int(time.time() - mt)})
    out.sort(key=lambda x: (x["finished"], x["age"]))
    return out[:5]


def _legacy_transcript(agent):
    """旧版没有登记表：仅允许单进程、启动后 15 分钟内创建、同 cwd 的唯一候选。"""
    if any(HOME.glob(f".claude*/sessions/{agent.pid}.json")):
        return None  # 登记表暂时不完整或 PID 已复用，不能拿旧文件兜底
    match = None
    for path in HOME.glob(".claude*/projects/*/*.jsonl"):
        try:
            st = path.stat()
            birth = getattr(st, "st_birthtime", st.st_ctime)
            if not agent.started <= birth <= agent.started + 900:
                continue
            with path.open(encoding="utf-8", errors="replace") as fh:
                for _ in range(40):
                    line = fh.readline()
                    if not line:
                        break
                    if '"cwd"' not in line:
                        continue
                    cwd = json.loads(line).get("cwd")
                    if cwd == agent.cwd:
                        if match is not None:
                            return None
                        match = path
                    if cwd:
                        break
        except (OSError, ValueError):
            continue
    return match


def scan(conversation_key=None, *, codex_targets=None, codex_active=(), on_codex_busy=None, dsh_active=()):
    """采集全部会话。调用方提供 conversation_key(tool, sessionId) 时，为有真实会话 ID 的行附上 conversationKey。
    codex_active 是 Codex 宿主确认运行时 status.type=active 的线程 ID，只用来保留仍在进行的主会话。
    dsh_active 是 DSH 插件确认正在运行的普通会话 ID，用来保留并行运行、但日志暂时未落盘或已超出时间窗的会话。"""
    now = time.time()
    dsh_live = frozenset(dsh_active)
    rows = []
    pmap, detached = _pane_map()

    agents = sorted(_ps_agents(), key=lambda a: a.started)
    agy_rows = {}
    if any(a.kind == 'agy' for a in agents):
        agy_rows = {(str(s.pid), s.started): row for s, row in agy.readings(HOME).items()}
    for agent in agents:
        kind, tty, cwd = agent.kind, agent.tty, agent.cwd
        # 终端号会复用，且同一窗格可能同时链接到有连接的会话。
        if (tty, agent.pid) in detached and tty not in pmap:
            continue
        entry = {"id": f"{kind}:{agent.pid}:{agent.started}",
                 "kind": kind.upper() if kind != "claude" else "CC",
                 "tty": tty, "cwd": cwd, "title": Path(cwd).name or tty,
                 "state": "idle" if kind == "claude" else "running", "pending": [], "subs": [], "err": "",
                 # detailFmt: "md" = 模型写的 markdown（按 markdown 排版）；
                 #            "text" = tmux 抓的终端画面（保留换行，当纯文本）
                 "snippet": "", "detail": "", "detailFmt": "text", "pane": "", "hint": "", "since": 0}
        if kind == 'agy':
            row = agy_rows.get((agent.pid, agent.started))
            if row:
                entry.update(row, snippet=row['detail'][:SNIPPET])
            else:
                # 未开始对话或无法唯一绑定时，不借用历史输出，也不把进程存活当成正在跑。
                entry.update(state='idle', hint='等待会话确认')
            rows.append(entry)
            continue
        f = agent.transcript
        started = completed = question = None
        phase = '正在处理任务'
        if kind == 'claude':
            entry['detailFmt'] = 'md'
        if f:
            try:
                state, ts, pending, body, previous, hint, started, completed, question, phase = _cached(
                    str(f), f.stat(), parse_claude, f)
            except OSError:
                pass  # 切换会话时文件可能刚好消失，保留该终端，下一轮重读
            else:
                entry["state"] = state if (now * 1000 - (ts or 0)) < 600_000 else "idle"
                entry['snippet'] = '' if previous else body[:SNIPPET]
                entry['hint'] = hint
                entry['detail'] = body
                entry['previousReply'] = previous
                entry['pending'] = pending
                entry['subs'] = _subagents(f)
        if agent.session_id:
            _bind(entry, conversation_key, 'claude', agent.session_id)
        if agent.status in ("busy", "idle"):
            entry["state"] = "running" if agent.status == "busy" else "idle"
        if tty in pmap:
            live, full, busy = _pane_view(*pmap[tty])
            if live:
                if entry['detailFmt'] != 'md':
                    entry['snippet'] = live
                entry['pane'] = full
            if busy:
                # 只有 TUI 明确在干活时才盖成 running；空闲会话以 transcript 为准。
                entry["state"] = "running"
        if kind == 'claude':
            prompt = None
            scope = f'claude:{agent.session_id or entry["id"]}'
            if agent.status == 'waiting':
                action = 'approval' if agent.waiting_for == 'permission prompt' else 'choice'
                prompt = (action, scope, agent.status_at or question or agent.started)
            elif not agent.status and question and entry['state'] == 'running':
                prompt = ('choice', scope, question)
            if prompt or entry['state'] == 'running':
                tool = entry['pending'][-1] if entry['pending'] else ''
                entry.update(activity(started, phase, tool=tool, completed=completed, prompt=prompt))
                if prompt:
                    entry['snippet'] = entry['progress']['phase']
        if kind == "pi":
            record = pi_record(HOME, agent.pid, agent.started)
            if record:
                entry.update(pi_fields(HOME, record, SNIPPET, DETAIL_MAX))
                _bind(entry, conversation_key, 'pi', record['sessionId'])
        if kind == "omp":
            record = omp_record(HOME, agent.pid, agent.started)
            if record:
                entry.update(omp_fields(HOME, record, SNIPPET, DETAIL_MAX))
                _bind(entry, conversation_key, 'omp', record['sessionId'])
        rows.append(entry)

    rows.extend(desktop_rows(HOME, int(now - LIVE_WINDOW / 1000), SNIPPET, DETAIL_MAX,
                             conversation_key, codex_targets, codex_active, on_codex_busy))

    dsh_cutoff = now - DSH_WINDOW_SECONDS
    for root in sorted(HOME.glob(".dsh*/sessions")):
        for d in root.glob("*"):
            for sdir in d.glob("session-*"):
                f = sdir / "session.v4.jsonl.zstd"
                if not f.is_file():
                    continue
                live = sdir.name in dsh_live
                st = f.stat()
                if not live and st.st_mtime < dsh_cutoff:  # 仅用于跳过旧文件，避免每轮解压全部历史。
                    continue
                state, ts, title, snippet, cwd, err, turn_id, finished_at, extra = _cached(str(f), st, parse_dsh, f)
                if not live and (not ts or ts < dsh_cutoff * 1000):
                    continue
                if live and state not in ("running", "waiting"):
                    # 宿主确认这一轮仍在运行，但日志还停在上一轮：不能展示旧答案或把它当空闲。
                    state, snippet, err, finished_at, extra = "running", "", "", 0, {}
                entry = {"id": "dsh:" + sha256(os.fsencode(sdir)).hexdigest()[:16],
                         "kind": "DSH", "tty": "", "cwd": cwd, "title": title or "(未命名)",
                         "state": state, "pending": [], "subs": [], "err": err,
                         "snippet": snippet, "detail": snippet, "detailFmt": "md",
                         "since": ts, "turnId": turn_id, "finishedAt": finished_at, **extra}
                _bind(entry, conversation_key, 'dsh', sdir.name)
                rows.append(entry)

    rows.sort(key=lambda r: ({'waiting': 0, 'running': 1}.get(r['state'], 2), -(r.get('since') or 0)))
    return rows


def _bind(entry, conversation_key, tool, session_id):
    if conversation_key and isinstance(session_id, str) and session_id:
        entry['conversationKey'] = conversation_key(tool, session_id)
