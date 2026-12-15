// pi 1.5：登记交互终端和可见回复的位置，并接收墨雀手机看板发来的回复。不复制聊天内容。
//
// 两件事共用同一份会话身份：
//   1. 登记文件 ~/.agentdesk/pi/<pid>.json 给本机采集器读，只含标识、状态和工具名。
//   2. 本机投递服务 ~/.agentdesk/reply/reply.sock：登记会话、领取消息、回报状态。
// 服务端没有运行时，第 2 件保持安静，第 1 件照常工作。
import { execFileSync, spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { request } from 'node:http';
import { homedir } from 'node:os';
import { join } from 'node:path';
import type { ExtensionAPI, ExtensionContext } from '@earendil-works/pi-coding-agent';

const POLL_MS = 1000;
// 服务的回执窗口是 30 秒。留出余量，赶在服务判定超时之前给出结论。
const CLAIM_DEADLINE_MS = 25_000;
// 登记冲突多半是旧实例的租约还没过期，等一个租约周期再试。
const CONFLICT_BACKOFF_MS = 32_000;
// pi 的等待类型里 editor 和 custom 都是在等用户做选择或输入。
const KIND: Record<string, 'approval' | 'choice' | 'input'> = {
  confirm: 'approval', select: 'choice', input: 'input', editor: 'input', custom: 'choice',
};

type Instance = { instanceId: string; nonce: string };
type Outcome = 'confirmed' | 'rejected' | 'unknown';
type Claim = {
  messageId: string;
  ticket: string;
  text: string;
  sessionId: string;
  turnId: string;
  at: number;
  dispatched: boolean;   // input 事件带着这段文字经过了本扩展
  started: boolean;      // 有以这段文字开始的回合
  recorded: boolean;     // 这条用户消息已进入会话记录
};

export default function inkfinch(pi: ExtensionAPI) {
  const dir = join(homedir(), '.agentdesk', 'pi');
  const file = join(dir, `${process.pid}.json`);
  let started = '', sessionId = '', turnId = '', messageId = '';
  let running = false, failed = false, finishedAt = 0;
  let startedAt = 0, completedTools = 0, promptId = '', promptKind = '';
  const tools = new Map<string, string>();

  const socketPath = join(homedir(), '.agentdesk', 'reply', 'reply.sock');
  let instance: Instance | null = null;
  let instanceSession = '';
  let claim: Claim | null = null;
  let conflictAt = -Infinity;
  let lastOutcome: 'completed' | 'failed' | 'interrupted' | undefined;
  let timer: ReturnType<typeof setInterval> | null = null;
  let ctx: ExtensionContext | null = null;
  let ticking = false;

  function resetProgress() {
    startedAt = completedTools = 0;
    promptId = promptKind = '';
    tools.clear();
  }

  function publish(context: ExtensionContext) {
    if (!sessionId || context.sessionManager.getSessionId() !== sessionId) return;
    const record = {
      pid: process.pid, started, sessionId, turnId, finishedAt, failed,
      sessionFile: context.sessionManager.getSessionFile(), messageId,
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

  // ---- 本机投递服务 ----

  // 服务端每次轮询都会清掉缺省的字段，所以状态、等待类型和回合结果每次都一起发。
  function view() {
    const body: Record<string, unknown> = {
      instanceId: instance!.instanceId, nonce: instance!.nonce, turnId,
      idle: !running && !promptId, editorEmpty: ctx?.ui.getEditorText() === '',
      state: promptId ? 'waiting' : running ? 'running' : 'idle',
    };
    if (promptId) body.kind = KIND[promptKind] ?? 'input';
    if (!running && !promptId && lastOutcome) body.outcome = lastOutcome;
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

  // idle 只说明没有回合在跑。可投递还要求没有排队消息、编辑框为空、没有等待中的弹窗。
  // 这里不看在途消息，好让调用方在领取之后还能用同一套条件复核。
  function receptive(context: ExtensionContext) {
    return context.isIdle() && !context.hasPendingMessages() && !promptId && context.ui.getEditorText() === '';
  }

  // 一次轮询。读取和领取之间有 await，所以提交之前会再核对一遍。
  async function tick() {
    const context = ctx;
    if (ticking || !context || (!instance && conflictAt > Date.now() - CONFLICT_BACKOFF_MS)) return;
    ticking = true;
    try {
      const id = context.sessionManager.getSessionId();
      if (id !== instanceSession) {
        instance = null;
        instanceSession = id;
        claim = null;
      }
      if (!instance) {
        const reply = await post('/register', {
          tool: 'pi', sessionId: id, turnId, idle: context.isIdle(), editorEmpty: context.ui.getEditorText() === '',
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
      const polled = {id, turnId};
      const reply = await post('/poll', view());
      if (reply.status !== 200) {
        if (reply.status === 409) conflictAt = Date.now();
        instance = null;               // 服务重启、租约过期或歧义：下一轮重新登记。
        claim = null;
        return;
      }
      const data = reply.data;
      if (typeof data.messageId !== 'string' || typeof data.text !== 'string' || typeof data.ticket !== 'string') return;
      // 应答回来时这些都可能是 await 之前读的旧值。全部重新读一遍，中间没有 await。
      const unchanged = claim === null && context.sessionManager.getSessionId() === polled.id &&
        turnId === polled.turnId && receptive(context);
      if (!unchanged) {
        await ack({messageId: data.messageId, ticket: data.ticket} as Claim, 'rejected', '领取后会话状态已变化');
        return;
      }
      claim = {
        messageId: data.messageId, ticket: data.ticket, text: data.text,
        sessionId: polled.id, turnId: polled.turnId,
        at: Date.now(), dispatched: false, started: false, recorded: false,
      };
      pi.sendUserMessage(data.text);
      // pi.sendUserMessage 不做命令、技能和模板展开。它不返回结果，之后的 input、
      // before_agent_start、message_end 事件用来确认这条消息确实进入了会话。
    } catch {
      // 套接字不存在或服务未响应：保持安静，稍后再试。
    } finally {
      ticking = false;
    }
  }

  function startPolling() {
    if (timer) return;
    timer = setInterval(() => { void tick(); }, POLL_MS);
    timer.unref();
  }

  function stopPolling() {
    if (timer) clearInterval(timer);
    timer = null;
    instance = null;
    claim = null;
  }

  // 证据到齐才确认：input 事件证明派发，before_agent_start 证明回合以这段文字开始，
  // message_end 证明这条用户消息进了会话记录。
  function settleIfProven(held: Claim) {
    if (claim !== held || !held.dispatched || !held.started || !held.recorded) return;
    claim = null;
    void ack(held, 'confirmed');
  }

  pi.on('input', async (event, context) => {
    const held = claim;
    if (!held || event.source !== 'extension' || event.text !== held.text) return;
    held.dispatched = true;
    settleIfProven(held);
    // 不改动输入。别的扩展仍可拦截或改写，那样就凑不齐证据，消息按待核实处理。
  });
  pi.on('before_agent_start', async (event, context) => {
    const held = claim;
    if (held && event.messageType === 'user' && event.prompt === held.text) {
      held.started = true;
      settleIfProven(held);
    }
  });

  // ---- 会话与回合状态 ----

  pi.on('session_start', (_, context) => {
    ctx = context;
    instanceSession = '';
    instance = null;
    claim = null;
    lastOutcome = undefined;
    if (context.mode !== 'tui') return;
    try {
      started = execFileSync('/bin/ps', ['-p', String(process.pid), '-o', 'lstart='], {
        encoding: 'utf8', env: {LC_ALL: 'C', TZ: 'UTC'}, timeout: 1500,
      }).trim().replace(/\s+/g, ' ');
      mkdirSync(dir, {recursive: true, mode: 0o700});
    } catch { return; }
    sessionId = context.sessionManager.getSessionId();
    turnId = randomUUID();
    running = failed = false;
    resetProgress();
    finishedAt = 0;
    const latest = context.sessionManager.getBranch().findLast(e => e.type === 'message' &&
      (e.message.role === 'user' || e.message.role === 'assistant'));
    messageId = latest?.type === 'message' && latest.message.role === 'assistant' ? latest.id : '';
    publish(context);
    startPolling();
  });
  pi.on('agent_start', (_, context) => {
    running = true;
    failed = false;
    finishedAt = 0;
    messageId = '';
    turnId = randomUUID();
    lastOutcome = undefined;
    resetProgress();
    startedAt = Date.now();
    publish(context);
  });
  pi.on('tool_execution_start', (event, context) => {
    if (!running) return;
    tools.set(event.toolCallId, event.toolName);
    publish(context);
  });
  pi.on('tool_execution_end', (event, context) => {
    if (!running || !tools.delete(event.toolCallId)) return;
    completedTools++;
    publish(context);
  });
  pi.on('ui_prompt_start', (event, context) => {
    promptId = randomUUID();
    promptKind = event.kind;
    publish(context);
  });
  pi.on('ui_prompt_end', (_, context) => {
    promptId = promptKind = '';
    publish(context);
  });
  pi.on('message_end', event => {
    const held = claim;
    if (held && event.message.role === 'user' && !held.recorded) {
      const text = (event.message.content as Array<{ type: string; text?: string }>)
        .filter(part => part.type === 'text').map(part => part.text ?? '').join('\n');
      if (text === held.text) {
        held.recorded = true;
        settleIfProven(held);
      }
    }
  });
  pi.on('turn_end', event => {
    if (event.message.role !== 'assistant') return;
    messageId = event.messageEntryId;
    failed = event.message.stopReason === 'error';
  });
  // agent_end 后仍有可能自动重试。只有 settled 才是本轮最终结果。
  pi.on('agent_settled', (event, context) => {
    if (!running || !sessionId || context.sessionManager.getSessionId() !== sessionId) return;
    running = false;
    resetProgress();
    if (event.aborted) {
      failed = false;
      lastOutcome = 'interrupted';
    } else {
      finishedAt = Date.now();
      lastOutcome = failed ? 'failed' : 'completed';
    }
    publish(context);
    const worker = join(homedir(), 'Applications/InkFinch.app/Contents/Resources/server');
    if (event.aborted || !existsSync(worker)) return;
    const child = spawn('/usr/bin/python3', ['-I', '-B', worker, '--pi-hook'], {stdio: ['pipe', 'ignore', 'ignore']});
    child.on('error', () => {});
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify({pid: process.pid, started, sessionId, turnId, failed}));
  });
  pi.on('session_shutdown', () => {
    stopPolling();
    if (!sessionId) return;
    sessionId = '';
    try { rmSync(file, {force: true}); } catch {}
  });
}
