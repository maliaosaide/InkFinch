import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { homedir } from 'node:os';
import { basename, join } from 'node:path';
import { createBridge, listen, sessionPattern } from './bridge.js';
import { createReplies } from './replies.js';

export const name = 'dsh-inkfinch';
export const inject = ['connection'];

export function turnNotice(session, event) {
  const header = session?.header;
  if (event?.type !== 'turn/end' || typeof header?.id !== 'string' || !sessionPattern.test(header.id) || header.origin === 'subagent') return;
  const turn = event.data?.turn;
  const reason = event.data?.reason?.kind;
  if (!Number.isSafeInteger(turn) || turn < 0 || typeof reason !== 'string' || !reason ||
      ['aborted', 'cancelled', 'canceled', 'interrupted'].includes(reason)) return;
  return {sessionId: header.id, turn, reason, project: basename(header.cwd || '')};
}

export function apply(ctx) {
  ctx.plugin({
    name: 'inkfinch-replies',
    inject: ['agents', 'sessionController', 'workspaceRegistry'],
    apply(host) {
      host.effect(() => {
        const socket = join(homedir(), '.agentdesk/reply/reply.sock');
        const replies = createReplies(host, socket);
        const timer = setInterval(() => {
          if (existsSync(socket)) replies.tick().catch(() => {});
        }, 1500);
        timer.unref();
        return () => {
          clearInterval(timer);
          return replies.close();
        };
      }, 'inkfinch: 原会话回复');
    },
  });
  const bridge = createBridge();
  ctx.effect(() => ctx.connection.fetch.register({
    path: '/api/inkfinch/focus', methods: ['POST'], requestBody: 'buffered', fetch: bridge.fetch,
  }), 'inkfinch: 领取定位请求');
  ctx.effect(() => {
    const listener = listen(join(homedir(), '.agentdesk/dsh'), bridge);
    return () => listener.close();
  }, 'inkfinch: 本机通知定位');
  const worker = join(homedir(), 'Applications/InkFinch.app/Contents/Resources/server');
  ctx.on('session/event', (session, event) => {
    const notice = turnNotice(session, event);
    if (!notice || !existsSync(worker)) return;
    const child = spawn('/usr/bin/python3', ['-I', '-B', worker, '--dsh-hook'], {stdio: ['pipe', 'ignore', 'ignore']});
    child.on('error', () => {});
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify(notice));
  });
}
