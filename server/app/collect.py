"""采集：终端 agent、tmux 画面、Claude transcript/subagent、DSH 会话。

从原来的单文件服务端原样搬过来，逻辑没动——只把配置路径拆到了 config.py。
"""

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

from .config import HOME

ZSTD = shutil.which("zstd") or "/opt/homebrew/bin/zstd"
AGENT_BINS = ("claude", "codex", "agy", "opencode", "gemini", "kimi")
RECENT_HOURS = 12
LIVE_WINDOW = 1800_000
SNIPPET = 200
DETAIL_MAX = 4000   # 详情页正文上限（手机端要能下滑看完，别无限长）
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
        kind = Path(parts[7].split()[0]).name
        projects, meta = sessions.get((pid, start), (None, {}))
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
            sid = meta.get("sessionId")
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

# TUI 底部的工作中断提示：claude / codex 都这么说。只认这个，不拿画面内容猜。
_PANE_BUSY = ("esc to interrupt", "ctrl+c to interrupt", "esc to cancel")


def _pane_view(sock, pane, short_n=3):
    """返回 (短摘要, 详情正文, 是否正在忙)。

    短摘要给通知和列表用（最后 n 行、截到 SNIPPET）；正文给详情页下滑用
    （最多 PANE_LINES 行 / DETAIL_MAX 字），只在页面里展示，不进通知。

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
    return short, full[-DETAIL_MAX:], busy


def _tool_brief(block):
    name = block.get("name") or "tool"
    args = block.get("input") or {}
    hint = ""
    if isinstance(args, dict):
        for k in ("description", "command", "prompt", "file_path", "path", "query", "url"):
            v = args.get(k)
            if isinstance(v, str) and v.strip():
                hint = v.strip().replace("\n", " ")
                break
    return f"{name} · {hint[:70]}" if hint else str(name)


def parse_claude(path):
    state, ts, snippet, cwd = "idle", 0, "", ""
    # body：最后一条 assistant 消息的完整文字，详情页按 markdown 排版用
    body = ""
    openers = []          # 用户开过的话题，用来给同名会话起个可读的标签
    calls, done, api_ts = {}, set(), 0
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
        cwd = d.get("cwd") or cwd
        raw = d.get("timestamp")
        if raw:
            try:
                ts = int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp() * 1000)
            except Exception:
                pass
        for b in (msg.get("content") or []):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                calls[b.get("id")] = b.get("name") or "?"
                snippet = _tool_brief(b)
            elif b.get("type") == "tool_result":
                done.add(b.get("tool_use_id"))
            elif b.get("type") == "text" and (b.get("text") or "").strip():
                snippet = b["text"].strip()
        if typ == "user":
            content = msg.get("content")
            if isinstance(content, str):        # 直接是字符串的老格式也要认
                blocks = [{"type": "text", "text": content}]
            else:
                blocks = content or []
            texts = " ".join(b.get("text", "") for b in blocks
                             if isinstance(b, dict) and b.get("type") == "text")
            has_result = any(isinstance(b, dict) and b.get("type") == "tool_result" for b in blocks)
            injected = "<system-reminder" in texts or "Available agent types" in texts
            if has_result or (texts.strip() and not injected):
                state = "running"
            if texts.strip() and not injected:
                openers.append(texts.strip())
        elif typ == "assistant":
            blocks = msg.get("content") or []
            texts = [b["text"].strip() for b in blocks
                     if isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip()]
            if texts:
                body = "\n\n".join(texts)[-DETAIL_MAX:]
            if any(isinstance(b, dict) and b.get("type") == "tool_use" for b in blocks):
                state = "running"
            elif msg.get("stop_reason") == "end_turn":
                state = "idle"
    pending = [n for i, n in calls.items() if i not in done]
    # 只有「仍在跑、且 api-request 晚于最后一条消息」才算生成中；否则被打断的旧回合
    # 会一直挂着「✍ 生成中」（实测出现过）。
    hint = _session_hint(openers)
    now_ms = time.time() * 1000
    if state == "running" and api_ts and api_ts > ts + 500 and now_ms - api_ts < 180_000:
        snippet = "✍ 生成中 · " + (snippet or "")
    return state, ts, snippet, cwd, pending, body, hint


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
    for line in _decompress(path).splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        t = d.get("type")
        ts = d.get("time") or ts
        if t == "session":
            cwd = d.get("cwd") or cwd
        elif t == "turn/start":
            state = "running"
        elif t == "turn/end":
            state = "idle"
            kind = ((d.get("data") or {}).get("reason") or {}).get("kind")
            err = "" if kind in (None, "completed") else str(kind)
        elif t == "session/title":
            title = (d.get("data") or {}).get("title") or title
        elif t == "assistant/message":
            for c in ((d.get("data") or {}).get("message") or {}).get("content") or []:
                if c.get("type") == "text" and (c.get("text") or "").strip():
                    snippet = c["text"].strip()
    return state, ts, title, snippet, cwd, err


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


def scan():
    now = time.time()
    rows = []
    pmap, detached = _pane_map()

    for agent in sorted(_ps_agents(), key=lambda a: a.started):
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
        f = agent.transcript
        if f:
            try:
                state, ts, snippet, _, pending, body, hint = _cached(str(f), f.stat(), parse_claude, f)
            except OSError:
                pass  # 切换会话时文件可能刚好消失，保留该终端，下一轮重读
            else:
                entry["state"] = state if (now * 1000 - (ts or 0)) < 600_000 else "idle"
                entry["snippet"] = snippet
                entry["hint"] = hint
                entry["detail"] = body or snippet
                entry["detailFmt"] = "md"
                entry["pending"] = pending
                entry["subs"] = _subagents(f)
        if agent.status in ("busy", "idle"):
            entry["state"] = "running" if agent.status == "busy" else "idle"
        if tty in pmap:
            live, full, busy = _pane_view(*pmap[tty])
            if live:
                entry["snippet"] = live
                # 终端画面单独一块（等宽、可滚），不再顶掉上面的模型输出
                entry["pane"] = "\n".join(full.splitlines()[-12:])
            if busy:
                # 只有 TUI 明确在干活时才盖成 running；空闲会话以 transcript 为准。
                entry["state"] = "running"
        rows.append(entry)

    for root in sorted(HOME.glob(".dsh*/sessions")):
        for d in root.glob("*"):
            for sdir in d.glob("session-*"):
                f = sdir / "session.v4.jsonl.zstd"
                if not f.is_file():
                    continue
                st = f.stat()
                if now - st.st_mtime > 600:
                    continue
                state, ts, title, snippet, cwd, err = _cached(str(f), st, parse_dsh, f)
                rows.append({"id": "dsh:" + sha256(os.fsencode(sdir)).hexdigest()[:16],
                             "kind": "DSH", "tty": "", "cwd": cwd, "title": title or "(未命名)",
                             "state": state, "pending": [], "subs": [], "err": err,
                             "snippet": snippet, "detail": snippet, "detailFmt": "md",
                             "since": ts})

    rows.sort(key=lambda r: ({"running": 0}.get(r["state"], 1), -(r.get("since") or 0)))
    return rows
