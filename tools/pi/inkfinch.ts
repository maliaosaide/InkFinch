// pi 1.5：仅登记交互终端和可见回复的位置，不复制聊天内容。
import { execFileSync, spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import type { ExtensionAPI, ExtensionContext } from '@earendil-works/pi-coding-agent';

export default function inkfinch(pi: ExtensionAPI) {
  const dir = join(homedir(), '.agentdesk', 'pi');
  const file = join(dir, `${process.pid}.json`);
  let started = '', sessionId = '', turnId = '', messageId = '';
  let running = false, failed = false, finishedAt = 0;
  let startedAt = 0, completedTools = 0, promptId = '', promptKind = '';
  const tools = new Map<string, string>();

  function resetProgress() {
    startedAt = completedTools = 0;
    promptId = promptKind = '';
    tools.clear();
  }

  function publish(ctx: ExtensionContext) {
    if (!sessionId || ctx.sessionManager.getSessionId() !== sessionId) return;
    const record = {
      pid: process.pid, started, sessionId, turnId, finishedAt, failed,
      sessionFile: ctx.sessionManager.getSessionFile(), messageId,
      startedAt, completedTools, currentTool: tools.values().next().value, promptId, promptKind,
      state: promptId ? 'waiting' : running ? 'running' : 'idle', updated: Date.now(),
    };
    const temp = `${file}.${randomUUID()}`;
    try {
      writeFileSync(temp, JSON.stringify(record), {mode: 0o600, flag: 'wx'});
      renameSync(temp, file);
    } catch {
      // 监视失败不能打断 pi 本身。
      try { rmSync(temp, {force: true}); } catch {}
    }
  }

  pi.on('session_start', (_, ctx) => {
    if (ctx.mode !== 'tui') return;
    try {
      started = execFileSync('/bin/ps', ['-p', String(process.pid), '-o', 'lstart='], {
        encoding: 'utf8', env: {LC_ALL: 'C', TZ: 'UTC'}, timeout: 1500,
      }).trim().replace(/\s+/g, ' ');
      mkdirSync(dir, {recursive: true, mode: 0o700});
    } catch { return; }
    sessionId = ctx.sessionManager.getSessionId();
    turnId = randomUUID();
    running = failed = false;
    resetProgress();
    finishedAt = 0;
    const latest = ctx.sessionManager.getBranch().findLast(e => e.type === 'message' &&
      (e.message.role === 'user' || e.message.role === 'assistant'));
    messageId = latest?.type === 'message' && latest.message.role === 'assistant' ? latest.id : '';
    publish(ctx);
  });
  pi.on('agent_start', (_, ctx) => {
    running = true;
    failed = false;
    finishedAt = 0;
    messageId = '';
    turnId = randomUUID();
    resetProgress();
    startedAt = Date.now();
    publish(ctx);
  });
  pi.on('tool_execution_start', (event, ctx) => {
    if (!running) return;
    tools.set(event.toolCallId, event.toolName);
    publish(ctx);
  });
  pi.on('tool_execution_end', (event, ctx) => {
    if (!running || !tools.delete(event.toolCallId)) return;
    completedTools++;
    publish(ctx);
  });
  pi.on('ui_prompt_start', (event, ctx) => {
    promptId = randomUUID();
    promptKind = event.kind;
    publish(ctx);
  });
  pi.on('ui_prompt_end', (_, ctx) => {
    promptId = promptKind = '';
    publish(ctx);
  });
  pi.on('turn_end', event => {
    if (event.message.role !== 'assistant') return;
    messageId = event.messageEntryId;
    failed = event.message.stopReason === 'error';
  });
  // agent_end 后仍有可能自动重试。只有 settled 才是本轮最终结果。
  pi.on('agent_settled', (event, ctx) => {
    if (!running || !sessionId || ctx.sessionManager.getSessionId() !== sessionId) return;
    running = false;
    resetProgress();
    if (event.aborted) failed = false;
    else finishedAt = Date.now();
    publish(ctx);
    const worker = join(homedir(), 'Applications/InkFinch.app/Contents/Resources/server');
    if (event.aborted || !existsSync(worker)) return;
    const child = spawn('/usr/bin/python3', ['-I', '-B', worker, '--pi-hook'], {stdio: ['pipe', 'ignore', 'ignore']});
    child.on('error', () => {});
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify({pid: process.pid, started, sessionId, turnId, failed}));
  });
  pi.on('session_shutdown', () => {
    if (!sessionId) return;
    sessionId = '';
    try { rmSync(file, {force: true}); } catch {}
  });
}
