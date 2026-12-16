// OMP 19.7：登记交互主会话的状态和回复位置，并接收墨雀手机看板发来的回复。
// 只使用公开的扩展 API，不读取或修改 OMP 的私有存储，不复制聊天正文。
//
// 两件事共用同一份会话身份：
//   1. 登记文件 ~/.agentdesk/omp/<pid>.json 给本机采集器读，只含标识、状态和工具名。
//   2. 本机投递服务 ~/.agentdesk/reply/reply.sock：登记会话、领取消息、回报状态。
// 服务端没有运行时，第 2 件保持安静，第 1 件照常工作。

import { execFileSync, spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { request } from 'node:http';
import { homedir } from 'node:os';
import { join } from 'node:path';
import type { ExtensionAPI } from '@oh-my-pi/pi-coding-agent';

const POLL_MS = 1000;
// 服务的回执窗口是 30 秒。留出余量，赶在服务判定超时之前给出结论。
const CLAIM_DEADLINE_MS = 25_000;
// 登记冲突多半是旧实例的租约还没过期，等一个租约周期再试。
const CONFLICT_BACKOFF_MS = 32_000;

type PromptKind = 'approval' | 'choice' | 'input';
type Instance = { instanceId: string; nonce: string };
type Outcome = 'confirmed' | 'rejected' | 'unknown';
type Claim = {
  messageId: string;
  ticket: string;
  text: string;
  turnId: string;
  at: number;
  started: boolean;   // before_agent_start 证明这一轮以这段文字开始
  recorded: boolean;  // message_end 证明这条用户消息进入了会话
};

export default function inkfinch(pi: ExtensionAPI) {
  const dir = join(homedir(), '.agentdesk', 'omp');
  const file = join(dir, `${process.pid}.json`);
  let ctx: any = null;
  let active = false;
  let started = '', sessionId = '', turnId = '', messageId = '', replyId = '';
  let running = false, failed = false, finishedAt = 0;
  let startedAt = 0, completedTools = 0;
  let lastOutcome: 'completed' | 'failed' | 'interrupted' | undefined;
  const tools = new Map<string, string>();
  // OMP 可能同时有多个审批或表单；阻塞存在时状态为 waiting，不假定只有一个。
  const blockers = new Map<string, { id: string; kind: PromptKind }>();

  const socketPath = join(homedir(), '.agentdesk', 'reply', 'reply.sock');
  let instance: Instance | null = null;
  let instanceSession = '';
  let claim: Claim | null = null;
  let conflictAt = -Infinity;
  let timer: ReturnType<typeof setInterval> | null = null;
  let ticking = false;

  function firstBlocker() {
    return blockers.values().next().value as { id: string; kind: PromptKind } | undefined;
  }

  function state() {
    const blocker = firstBlocker();
    return blocker ? 'waiting' : running ? 'running' : 'idle';
  }

  function editorEmpty(context: any) {
    try { return context?.ui?.getEditorText() === ''; } catch { return false; }
  }

  function runningJobs(context: any) {
    try {
      const jobs = context?.getAsyncJobSnapshot?.()?.running;
      return Array.isArray(jobs) ? jobs.length : 0;
    } catch { return -1; }
  }

  function resetProgress() {
    startedAt = completedTools = 0;
    tools.clear();
    blockers.clear();
    replyId = '';
  }

  function publish(context: any) {
    if (!active || !sessionId) return;
    let id = '';
    try { id = context.sessionManager.getSessionId(); } catch { return; }
    if (id !== sessionId) return;
    const blocker = firstBlocker();
    const record = {
      pid: process.pid, started, sessionId, turnId, finishedAt, failed,
      sessionFile: context.sessionManager.getSessionFile() ?? null, messageId,
      startedAt, completedTools, currentTool: tools.values().next().value || '',
      promptId: blocker?.id || '', promptKind: blocker?.kind || '',
      state: state(), updated: Date.now(),
    };
    const temp = `${file}.${randomUUID()}`;
    try {
      writeFileSync(temp, JSON.stringify(record), {mode: 0o600, flag: 'wx'});
      renameSync(temp, file);
    } catch {
      // 监视失败不能打断 OMP 本身。
      try { rmSync(temp, {force: true}); } catch {}
    }
  }

  function lastAssistantId(context: any): string {
    try {
      const branch = context.sessionManager.getBranch();
      for (let i = branch.length - 1; i >= 0; i--) {
        const entry = branch[i];
        if (entry?.type === 'message' && entry.message?.role === 'assistant' && entry.id) return entry.id;
      }
    } catch {}
    return '';
  }

  // ---- 本机投递服务 ----

  // 服务端每次轮询都会清掉缺省的字段，所以状态、等待类型和回合结果每次都一起发。
  function view() {
    const blocker = firstBlocker();
    const current = state();
    const body: Record<string, unknown> = {
      instanceId: instance!.instanceId, nonce: instance!.nonce, turnId,
      idle: !running && !blocker, editorEmpty: editorEmpty(ctx), state: current,
    };
    if (blocker) body.kind = blocker.kind;
    if (current === 'idle' && lastOutcome) body.outcome = lastOutcome;
    return body;
  }

  async function post(path: string, body: Record<string, unknown>): Promise<{ status: number; data: any }> {
    // 路径固定，JSON 里的正文不会被求值。
    return new Promise((resolve, reject) => {
      const payload = JSON.stringify(body);
      const req = request({
        socketPath, path, method: 'POST', headers: { 'content-type': 'application/json', 'content-length': Buffer.byteLength(payload) },
      } as any, res => {
        let text = '';
        res.setEncoding('utf8');
        res.on('data', chunk => { text += chunk; });
        res.on('end', () => {
          let data: any = null;
          try { data = JSON.parse(text); } catch {}
          resolve({ status: res.statusCode ?? 0, data });
        });
      });
      req.on('error', reject);
      req.setTimeout(5000, () => req.destroy(new Error('timeout')));
      req.end(payload);
    });
  }

  async function ack(held: Claim, result: Outcome, reason?: string) {
    if (!instance) return;
    const body: Record<string, unknown> = { ...view(), messageId: held.messageId, ticket: held.ticket, outcome: result };
    if (reason) body.reason = reason;
    try { await post('/ack', body); } catch {}
  }

  // OMP 的 ctx.isIdle() 只表示当前没有流式输出；后台任务等待期间也可能为真。
  // 可投递还要求本扩展没有运行中的回合、没有阻塞、没有在途工具、队列为空、编辑框为空。
  function receptive(context: any) {
    return active && context === ctx && !running && blockers.size === 0 && tools.size === 0 &&
      context.isIdle() && !context.hasPendingMessages() && runningJobs(context) === 0 && editorEmpty(context);
  }

  // 一次轮询。读取和领取之间有 await，所以提交之前会再核对一遍。
  async function tick() {
    const context = ctx;
    if (ticking || !active || !context || (!instance && conflictAt > Date.now() - CONFLICT_BACKOFF_MS)) return;
    ticking = true;
    try {
      let id = '';
      try { id = context.sessionManager.getSessionId(); } catch {}
      if (!id || id !== sessionId) return;
      if (id !== instanceSession) {
        instance = null;
        instanceSession = id;
        claim = null;
      }
      if (!instance) {
        const reply = await post('/register', {
          tool: 'omp', sessionId: id, turnId, idle: !running && blockers.size === 0, editorEmpty: editorEmpty(context),
        });
        if (reply.status === 200 && typeof reply.data?.instanceId === 'string') {
          conflictAt = -Infinity;
          instance = reply.data as Instance;
        } else if (reply.status === 409) {
          conflictAt = Date.now();     // 同一会话已有别的实例，等它的租约过期。
        }
        return;
      }
      const held = claim;
      if (held && Date.now() - held.at >= CLAIM_DEADLINE_MS) {
        claim = null;
        await ack(held, 'unknown', '宿主没有开始新一轮');
        return;
      }
      // 轮询要等网络。先记下发起时的身份和回合，应答回来后据此判断这期间有没有变化。
      const polled = {ctx: context, turnId};
      const reply = await post('/poll', view());
      if (reply.status !== 200) {
        if (reply.status === 409) conflictAt = Date.now();
        instance = null;               // 服务重启、租约过期或歧义：下一轮重新登记。
        claim = null;
        return;
      }
      const data = reply.data;
      if (typeof data.messageId !== 'string' || typeof data.text !== 'string' || typeof data.ticket !== 'string') return;
      // 应答回来时这些都可能已变化。重新读一遍，中间没有 await。
      const unchanged = claim === null && active && ctx === polled.ctx && sessionId === id &&
        turnId === polled.turnId && receptive(context);
      if (!unchanged) {
        await ack({messageId: data.messageId, ticket: data.ticket} as Claim, 'rejected', '领取后会话状态已变化');
        return;
      }
      const next: Claim = {
        messageId: data.messageId, ticket: data.ticket, text: data.text,
        turnId: polled.turnId, at: Date.now(), started: false, recorded: false,
      };
      claim = next;
      try {
        // OMP 的 Promise 到本轮产出结束才 resolve，不能 await；它也不保证表示已落盘。
        // 真正开始与进入会话分别由 before_agent_start、message_end 证明。
        const pending = pi.sendUserMessage(next.text) as unknown as Promise<void> | undefined;
        if (pending && typeof pending.then === 'function') pending.catch(() => {});
      } catch {
        if (claim === next) {
          claim = null;
          await ack(next, 'rejected', '宿主拒绝接收');
        }
      }
    } catch {
      // 套接字不存在或服务未响应：保持安静，稍后再试。
    } finally {
      ticking = false;
    }
  }

  function startPolling() {
    if (timer) return;
    timer = setInterval(() => { void tick(); }, POLL_MS);
    (timer as any).unref?.();
  }

  function stopPolling() {
    if (timer) clearInterval(timer);
    timer = null;
    instance = null;
    instanceSession = '';
    claim = null;
  }

  // 两条证据到齐才确认：before_agent_start 证明回合以这段文字开始，
  // 用户消息的 message_end 证明它确实进入了会话。OMP 程序化发送不再触发 input。
  function settleIfProven(held: Claim) {
    if (claim !== held || !held.started || !held.recorded) return;
    claim = null;
    void ack(held, 'confirmed');
  }

  function userText(message: any): string {
    const content = message?.content;
    if (typeof content === 'string') return content;
    if (!Array.isArray(content)) return '';
    return content.filter(part => part?.type === 'text').map(part => part.text ?? '').join('\n');
  }

  pi.on('input', (event: any) => {
    // OMP 的 input 只有 interactive / rpc 来源；程序化发送不会到这里。
    // 保留监听只为在测试与宿主版本变化时能发现意外的第三来源，不作为确认依据。
    if (event?.source === 'extension') { /* 不参与确认 */ }
  });

  pi.on('before_agent_start', (event: any) => {
    const held = claim;
    if (held && event?.reason === 'prompt' && event.prompt === held.text) {
      held.started = true;
      settleIfProven(held);
    }
  });

  // ---- 会话与回合状态 ----

  function resetTracked() {
    running = false;
    failed = false;
    finishedAt = 0;
    lastOutcome = undefined;
    messageId = '';
    resetProgress();
  }

  function begin(context: any, clearReply: boolean) {
    ctx = context;
    sessionId = context.sessionManager.getSessionId();
    turnId = randomUUID();
    resetTracked();
    if (!clearReply) messageId = lastAssistantId(context);
    publish(context);
    startPolling();
  }

  function rebind(context: any, clearReply: boolean) {
    if (!active || !context) return;
    if (context.mode !== 'tui' || context.agent?.kind !== 'main') return;
    const id = context.sessionManager.getSessionId();
    if (!id) return;
    ctx = context;
    if (id !== sessionId) {
      instance = null;
      instanceSession = '';
    }
    claim = null;
    sessionId = id;
    turnId = randomUUID();
    resetTracked();
    if (!clearReply) messageId = lastAssistantId(context);
    publish(context);
    startPolling();
  }

  pi.on('session_start', (_: any, context: any) => {
    active = false;
    if (context?.mode !== 'tui' || context.agent?.kind !== 'main') return;
    try {
      started = execFileSync('/bin/ps', ['-p', String(process.pid), '-o', 'lstart='], {
        encoding: 'utf8', env: {LC_ALL: 'C', TZ: 'UTC'}, timeout: 1500,
      }).trim().replace(/\s+/g, ' ');
      if (!started) return;
      mkdirSync(dir, {recursive: true, mode: 0o700});
    } catch { return; }
    active = true;
    stopPolling();
    begin(context, false);
  });

  // /new、/resume、fork 等会换会话；同一进程里要登记新的真实会话，不能沿用旧身份。
  pi.on('session_switch', (_: any, context: any) => rebind(context, false));
  pi.on('session_branch', (_: any, context: any) => rebind(context, false));
  pi.on('session_tree', (_: any, context: any) => rebind(context, false));
  // /clear 保留会话 ID，但旧正文不再是当前回复。
  pi.on('session_clear', (_: any, context: any) => rebind(context, true));

  pi.on('agent_start', (_: any, context: any) => {
    if (!active || context?.agent?.kind !== 'main') return;
    let id = '';
    try { id = context.sessionManager.getSessionId(); } catch {}
    if (id !== sessionId) return;
    if (running) { publish(context); return; }   // 后台任务唤醒或重试续跑：仍属同一回合。
    running = true;
    failed = false;
    finishedAt = 0;
    lastOutcome = undefined;
    turnId = randomUUID();
    messageId = '';
    resetProgress();
    startedAt = Date.now();
    publish(context);
  });

  pi.on('tool_execution_start', (event: any, context: any) => {
    // 子代理和顾问共享宿主进程；它们的事件不能算进主会话的工具进度或阻塞。
    if (!active || !running || context?.agent?.kind !== 'main') return;
    const id = String(event?.toolCallId || '');
    const name = String(event?.toolName || '');
    if (!id || !name) return;
    tools.set(id, name);
    // OMP 的 ask 表单没有独立扩展事件，但表单打开期间这次工具调用不会结束。
    if (name === 'ask') blockers.set(`ask:${id}`, {id: `ask:${id}`, kind: 'input'});
    publish(context);
  });

  pi.on('tool_execution_end', (event: any, context: any) => {
    if (!active || context?.agent?.kind !== 'main') return;
    const id = String(event?.toolCallId || '');
    blockers.delete(`ask:${id}`);
    if (tools.delete(id)) completedTools++;
    publish(context);
  });

  pi.on('tool_approval_requested', (event: any, context: any) => {
    if (!active || !running || context?.agent?.kind !== 'main' || typeof event?.approvalId !== 'string') return;
    blockers.set(`approval:${event.approvalId}`, {id: `approval:${event.approvalId}`, kind: 'approval'});
    publish(context);
  });

  pi.on('tool_approval_resolved', (event: any, context: any) => {
    if (!active || context?.agent?.kind !== 'main') return;
    if (blockers.delete(`approval:${event?.approvalId}`)) publish(context);
  });

  pi.on('plan_review_requested', (event: any, context: any) => {
    if (!active || context?.agent?.kind !== 'main' || typeof event?.reviewId !== 'string') return;
    blockers.set(`plan:${event.reviewId}`, {id: `plan:${event.reviewId}`, kind: 'choice'});
    publish(context);
  });

  pi.on('plan_review_resolved', (event: any, context: any) => {
    if (!active || context?.agent?.kind !== 'main') return;
    if (blockers.delete(`plan:${event?.reviewId}`)) publish(context);
  });

  pi.on('message_end', (event: any, context: any) => {
    if (context?.agent?.kind !== 'main') return;
    const held = claim;
    if (!held || held.recorded) return;
    const message = event?.message;
    if (message?.role === 'user' && userText(message) === held.text) {
      held.recorded = true;
      settleIfProven(held);
    }
  });

  pi.on('turn_end', (event: any, context: any) => {
    if (!active || !running || context?.agent?.kind !== 'main' || event?.message?.role !== 'assistant') return;
    const reason = event.message.stopReason;
    if (reason === 'error' || reason === 'aborted' || reason === 'toolUse') return;
    // 中间工具轮次的末尾通常是 toolResult，不把它当最终回复。只有分支末尾确实是
    // 助手消息时才记下它的持久化 ID；失败时 OMP 不会把错误助手消息放在分支末尾。
    try {
      const branch = context.sessionManager.getBranch();
      const last = branch[branch.length - 1];
      if (last?.type === 'message' && last.message?.role === 'assistant' && typeof last.id === 'string') replyId = last.id;
    } catch {}
  });

  function lastAssistant(messages: any[]) {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i]?.role === 'assistant') return messages[i];
    }
    return null;
  }

  pi.on('agent_end', (event: any, context: any) => {
    if (!active || !running || context?.agent?.kind !== 'main' ||
        context.sessionManager.getSessionId() !== sessionId) return;
    // OMP 用 willContinue 标记非终态：自动重试、压缩续跑、后台任务等待都还会继续。
    if (event?.willContinue === true) return;
    const last = lastAssistant(Array.isArray(event?.messages) ? event.messages : []);
    const reason = last?.stopReason;
    if (reason === 'aborted') {
      running = false;
      failed = false;
      finishedAt = 0;
      lastOutcome = 'interrupted';
      messageId = '';
      resetProgress();
      publish(context);
      return;
    }
    const failedNow = reason === 'error';
    const reply = failedNow ? '' : replyId;
    running = false;
    failed = failedNow;
    finishedAt = Date.now();
    lastOutcome = failedNow ? 'failed' : 'completed';
    messageId = reply;
    resetProgress();
    publish(context);
    const worker = join(homedir(), 'Applications/InkFinch.app/Contents/Resources/server');
    if (!existsSync(worker)) return;
    try {
      const child = spawn('/usr/bin/python3', ['-I', '-B', worker, '--omp-hook'], {stdio: ['pipe', 'ignore', 'ignore']});
      child.on('error', () => {});
      child.stdin.on('error', () => {});
      child.stdin.end(JSON.stringify({pid: process.pid, started, sessionId, turnId, failed: failedNow}));
    } catch {}
  });

  pi.on('session_shutdown', (_: any, context: any) => {
    if (!active) return;
    if (context?.agent?.kind && context.agent.kind !== 'main') return;
    active = false;
    stopPolling();
    const id = sessionId;
    sessionId = '';
    resetTracked();
    if (!id) return;
    try { rmSync(file, {force: true}); } catch {}
  });
}
