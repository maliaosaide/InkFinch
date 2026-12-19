import { request } from 'node:http';
import { sessionPattern } from './bridge.js';

function post(socketPath, path, body) {
  return new Promise((resolve, reject) => {
    const payload = JSON.stringify(body);
    const req = request({
      socketPath, path, method: 'POST',
      headers: {'content-type': 'application/json', 'content-length': Buffer.byteLength(payload)},
      signal: AbortSignal.timeout(4000),
    }, response => {
      let text = '';
      response.setEncoding('utf8');
      response.on('data', chunk => { text += chunk; });
      response.on('error', reject);
      response.on('end', () => {
        if (response.statusCode !== 200) return reject(new Error('InkFinch HTTP ' + response.statusCode));
        try { resolve(JSON.parse(text)); } catch (error) { reject(error); }
      });
    });
    req.on('error', reject);
    req.end(payload);
  });
}

// 只检查当前宿主已持有的普通会话。绝不为了回复而恢复历史会话或切换桌面焦点。
function snapshot(ctx, agent) {
  const {id, session} = agent;
  if (!sessionPattern.test(id) || session.header.id !== id || session.header.origin === 'subagent' ||
      ctx.agents.get(id) !== agent || ctx.workspaceRegistry.archivedSessionIds.includes(id)) return;
  const {lastTurn, openTurnStartSeq} = ctx.agents.turnBoundaryOf(session);
  const idle = agent.status === 'idle' && openTurnStartSeq === null &&
    !agent.inbox.nextTurn.length && !agent.inbox.nextStep.some(item => item.source.kind === 'user');
  return {turnId: String(lastTurn), idle};
}

async function deliver(ctx, agent, claim) {
  const {session} = agent;
  const offset = session.seq;
  const prompt = {
    requestId: claim.messageId, sessionId: agent.id, mode: 'queue',
    content: [{type: 'text', text: claim.text}],
  };
  // DSH 将 requestId 放在 source.rpcId。只核对本次调用以后新增的入队/用户事件。
  try {
    const result = await ctx.sessionController.prompt(prompt, AbortSignal.timeout(5000));
    if (result?.accepted !== true) return 'unknown';
    for (const event of session.snapshotEvents(offset)) {
      if (event.type !== 'agent/inbox/spliced' && event.type !== 'user/message') continue;
      const messages = event.type === 'user/message' ? [event.data] : event.data.inserted;
      if (messages.some(m => m.source.kind === 'user' && m.source.rpcId === prompt.requestId &&
          m.content.length === 1 && m.content[0].text === claim.text)) return 'confirmed';
    }
  } catch {
    // prompt 已经交给宿主，不能从一次异常推断它没有接收，更不能重发。
  }
  return 'unknown';
}

export function createReplies(ctx, socketPath) {
  const leases = new Map();
  let closed = false;
  let polling = false;

  async function release(agent) {
    const lease = leases.get(agent);
    leases.delete(agent);
    if (lease) await post(socketPath, '/unregister', lease).catch(() => {});
  }

  async function poll(agent) {
    const view = snapshot(ctx, agent);
    if (!view) return release(agent);
    let lease = leases.get(agent);
    if (!lease) {
      // 运行中的会话也登记，只用于看板展示并行进度；空闲状态才可能领取消息。
      lease = await post(socketPath, '/register', {tool: 'dsh', sessionId: agent.id, ...view});
      leases.set(agent, lease);
      if (closed) await release(agent);
      return;
    }
    const claim = await post(socketPath, '/poll', {...lease, ...view});
    if (!claim.messageId) return;
    const current = snapshot(ctx, agent);
    const valid = !closed && current?.idle && current.turnId === view.turnId &&
      Date.now() < claim.expiresAtMs;
    const outcome = valid ? await deliver(ctx, agent, claim) : 'rejected';
    await post(socketPath, '/ack', {...lease, messageId: claim.messageId, ticket: claim.ticket, outcome});
  }

  async function tick() {
    if (closed || polling) return;
    polling = true;
    try {
      const agents = new Set(ctx.agents.list());
      for (const agent of leases.keys()) if (!agents.has(agent)) await release(agent);
      await Promise.all([...agents].map(async agent => {
        try { await poll(agent); } catch { await release(agent); }
      }));
    } finally {
      polling = false;
    }
  }

  async function close() {
    closed = true;
    await Promise.all([...leases.keys()].map(release));
  }
  return {tick, close};
}
