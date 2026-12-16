"""墨雀 Mac 通知的本机事件源。只通过父进程的管道传递，不走看板 HTTP 接口。"""

import hashlib
import json
import os
import select
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from app import agy
from app.codex import desktop_completions
from app.dsh_focus import dsh_event, focus_dsh
from app.mac_hooks import claude_event, listen, omp_event, pi_event, submit
from app.terminal_focus import focus_terminal


class CodexWatcher:
    """首轮只建基线。重读近五分钟，容忍同秒多轮、数据库短时繁忙和延迟写入。"""

    def __init__(self):
        self.since = None
        self.seen = {}

    def poll(self, home, now):
        since = now if self.since is None else max(self.since, now - 300)
        turns = desktop_completions(home, since)
        self.seen = {k: t for k, t in self.seen.items() if t >= since}
        events = []
        for turn in turns:
            key = (turn['thread_id'], turn['turn_id'])
            if key in self.seen:
                continue
            self.seen[key] = turn['completed_at']
            if self.since is None:
                continue
            digest = hashlib.sha256('\0'.join(key).encode()).hexdigest()
            events.append({
                'id': 'codex:' + digest,
                'target': 'codex:' + turn['thread_id'],
                'title': 'Codex · 回合失败' if turn['failed'] else 'Codex · 已完成',
                'body': ' '.join(turn['title'].split())[:80] or '点击返回会话',
            })
        self.since = since
        return events


class AgyWatcher:
    """以真实完成时间为准；跳过启动前的旧回复，不要求先轮询到运行中。"""

    def __init__(self):
        self.started = None
        self.seen = {}

    def poll(self, home, now):
        initial = self.started is None
        if initial:
            self.started = int(now * 1000)
        since = max(self.started, int((now - 300) * 1000))
        self.seen = {key: ts for key, ts in self.seen.items() if ts >= since}
        events = []
        for session, row in agy.readings(home).items():
            finished = row['finishedAt']
            if not finished or finished < since:
                continue
            key = (session.conversation, row['turnId'])
            if key in self.seen:
                continue
            self.seen[key] = finished
            if not initial:
                digest = hashlib.sha256('\0'.join(key).encode()).hexdigest()
                events.append({'id': 'agy:' + digest, 'target': 'agy:' + session.key,
                               'title': 'AGY · 出错' if row['err'] else 'AGY · 已完成',
                               'body': '点击返回原终端'})
        return events


def emit(event):
    print(json.dumps(event), flush=True)


def watch(home, inbox):
    watcher = CodexWatcher()
    agy_watcher = AgyWatcher()
    previous = None
    parent = os.getppid()
    next_poll = 0
    while os.getppid() == parent:
        if time.monotonic() >= next_poll:
            try:
                events = watcher.poll(home, int(time.time()))
                status = ''
            except sqlite3.Error:
                events = []
                status = 'Codex 数据暂不可用，正在重试'
            if status != previous:
                emit({'status': status})
                previous = status
            for event in events:
                emit(event)
            for event in agy_watcher.poll(home, time.time()):
                emit(event)
            next_poll = time.monotonic() + 5
        if select.select([inbox], [], [], max(0, next_poll - time.monotonic()))[0]:
            try:
                emit(json.loads(inbox.recv(4096)))
            except ValueError:
                continue


def main():
    home = Path.home()
    args = sys.argv[1:]
    if len(args) == 2 and args[0] == '--service':
        from app.mac_control import manage
        try:
            emit(manage(args[1]))
        except (ValueError, OSError, subprocess.SubprocessError):
            emit({'service': 'unavailable', 'note': '服务操作失败，请检查安装及登录项权限'})
    elif args[:1] == ['--manage-voice'] and len(args) <= 3:
        # 只转发给正在运行的后台，菜单不再另起一个设备管理器或安装脚本。
        from app.mac_control import voice_request
        try:
            emit(voice_request(*args[1:]))
        except (KeyError, ValueError, OSError, subprocess.SubprocessError):
            raise SystemExit('本机语音管理请求失败') from None
    elif args[:1] == ['--console']:
        # 管理窗口的单次请求：成败都只写一份 JSON，动作名由 Swift 校验后才传到这里。
        from app.console import run
        return run(args[1:])
    elif args in (['--claude-hook'], ['--pi-hook'], ['--omp-hook'], ['--dsh-hook']):
        # 不阻塞 CLI，未运行墨雀时也不把事件落到磁盘。
        decode = {'--claude-hook': claude_event, '--pi-hook': pi_event,
                  '--omp-hook': omp_event, '--dsh-hook': dsh_event}[args[0]]
        try:
            submit(home, decode(json.load(sys.stdin)))
        except (OSError, ValueError, TypeError):
            pass
    elif len(args) == 3 and args[0] == '--focus-terminal' and args[1] in ('claude', 'pi', 'omp', 'agy'):
        os.environ['PATH'] = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'
        emit({'status': focus_terminal(args[2], args[1])})
    elif len(args) == 2 and args[0] == '--focus-dsh':
        emit({'status': focus_dsh(args[1])})
    elif args == ['--test-latest']:
        try:
            turns = desktop_completions(home, 0)
        except sqlite3.Error:
            turns = []
        if not turns:
            emit({'status': '没有可测试的 Codex 桌面会话'})
            return
        emit({'id': 'codex:test', 'target': 'codex:' + turns[-1]['thread_id'],
              'title': '墨雀 · 跳转测试', 'body': '点击打开最近一次完成或失败的 Codex 会话'})
    elif not args:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        with listen(home) as inbox:
            watch(home, inbox)


if __name__ == '__main__':
    main()
