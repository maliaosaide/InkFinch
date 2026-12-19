import test from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { once } from 'node:events';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { createReplies } from '../replies.js';

function agent(turn = 0) {
  const id = 'session-' + randomUUID();
  const events = [];
  return {
    id, status: 'idle', inbox: {nextTurn: [], nextStep: []},
    session: {
      header: {id, title: '同名会话'}, lastTurn: turn, openTurnStartSeq: null, events,
      get seq() { return events.length; },
      snapshotEvents(offset) { return events.slice(offset); },
    },
  };
}

async function fixture(t) {
  const a = agent(), b = agent(3);
  const live = new Map([[a.id, a], [b.id, b]]);
  const calls = [], prompts = [];
  const ctx = {
    agents: {get: id => live.get(id), list: () => [...live.values()], turnBoundaryOf: session => session},
    workspaceRegistry: {archivedSessionIds: []},
    sessionController: {
      async prompt(input, signal) {
        signal.throwIfAborted();
        prompts.push(input);
        const session = live.get(input.sessionId).session;
        const message = {source: {kind: 'user', rpcId: input.requestId}, content: input.content};
        session.events.push({type: 'agent/inbox/spliced', data: {inserted: [message]}});
        return {accepted: true};
      },
    },
  };
  const dir = mkdtempSync('/tmp/inkfinch-dsh-');
  const socket = dir + '/reply.sock';
  let onPoll;
  const server = createServer(async (req, res) => {
    let text = '';
    for await (const chunk of req) text += chunk;
    const body = JSON.parse(text);
    calls.push({path: req.url, ...body});
    let data = {ok: true};
    if (req.url === '/register') data = {instanceId: body.sessionId, nonce: randomUUID()};
    if (req.url === '/poll') data = onPoll?.(body, res) ?? {messageId: null};
    res.end(JSON.stringify(data));
  });
  server.listen(socket);
  await once(server, 'listening');
  const replies = createReplies(ctx, socket);
  t.after(async () => {
    await replies.close();
    server.close();
    server.closeAllConnections();
    rmSync(dir, {recursive: true, force: true});
  });
  const claim = {messageId: randomUUID(), text: '/help\n照原文发送', ticket: 'ticket', expiresAtMs: Date.now() + 30000};
  return {a, b, live, ctx, calls, prompts, claim, ...replies,
    poll(fn) { onPoll = (body, res) => body.instanceId === a.id ? fn(body, res) : null; }};
}

test('only the claimed session receives a plain-text prompt and a matching event confirms it', async t => {
  const f = await fixture(t);
  await f.tick();
  assert.deepEqual(f.calls.map(x => [x.tool, x.turnId]).sort(), [['dsh', '0'], ['dsh', '3']]);
  f.poll(() => f.claim);
  await Promise.all([f.tick(), f.tick()]);
  assert.deepEqual(f.prompts, [{requestId: f.claim.messageId, sessionId: f.a.id,
    mode: 'queue', content: [{type: 'text', text: f.claim.text}]}]);
  assert.equal(f.calls.find(x => x.path === '/ack').outcome, 'confirmed');
  assert.equal(f.b.session.events.length, 0);
});

test('excluded sessions never register and disposal releases the exact lease', async t => {
  const f = await fixture(t);
  f.b.session.header.origin = 'subagent';
  await f.tick();
  assert.deepEqual(f.calls.map(x => [x.path, x.sessionId]), [['/register', f.a.id]]);
  f.live.delete(f.a.id);
  await f.tick();
  assert.deepEqual(f.calls.map(x => x.path), ['/register', '/unregister']);
  assert.equal(f.calls[1].instanceId, f.a.id);
});

test('a background running session registers for visibility but cannot claim or receive a prompt', async t => {
  const f = await fixture(t);
  f.b.session.header.origin = 'subagent';
  f.a.status = 'running';
  f.a.inbox.nextTurn.push({});
  await f.tick();
  assert.equal(f.calls.length, 1);
  assert.deepEqual({path: f.calls[0].path, tool: f.calls[0].tool, sessionId: f.calls[0].sessionId,
    idle: f.calls[0].idle, turnId: f.calls[0].turnId}, {path: '/register', tool: 'dsh',
    sessionId: f.a.id, idle: false, turnId: '0'});
  // 即使服务端错误地返回了一条待领取消息，插件也必须按此刻的运行态拒绝交付。
  f.poll(() => f.claim);
  await f.tick();
  assert.equal(f.prompts.length, 0);
  assert.equal(f.calls.find(x => x.path === '/ack').outcome, 'rejected');
  // 同一后台会话跑完后仍是同一个租约，状态更新为空闲后才可以领取。
  f.a.status = 'idle';
  f.a.inbox.nextTurn.length = 0;
  await f.tick();
  assert.equal(f.prompts.length, 1);
  assert.equal(f.prompts[0].sessionId, f.a.id);
});

test('recheck the exact agent, turn, archive, queues and deadline after claiming', async t => {
  for (const change of [
    f => f.live.set(f.a.id, agent()), f => f.a.session.lastTurn++,
    f => f.ctx.workspaceRegistry.archivedSessionIds.push(f.a.id),
    f => { f.a.status = 'running'; }, f => f.a.inbox.nextStep.push({source: {kind: 'user'}}),
    f => { f.claim.expiresAtMs = 0; },
  ]) {
    const f = await fixture(t);
    await f.tick();
    f.poll(() => { change(f); return f.claim; });
    await f.tick();
    assert.equal(f.prompts.length, 0);
    assert.equal(f.calls.find(x => x.path === '/ack').outcome, 'rejected');
  }
});

test('lost registration renews, uncorrelated acceptance stays unknown and never resubmits', async t => {
  const f = await fixture(t);
  await f.tick();
  f.poll((body, res) => { res.statusCode = 404; });
  await f.tick();
  await f.tick();
  assert.equal(f.calls.filter(x => x.path === '/register' && x.sessionId === f.a.id).length, 2);
  const original = f.ctx.sessionController.prompt;
  f.ctx.sessionController.prompt = (input, signal) => original({...input, requestId: randomUUID()}, signal);
  f.poll(() => f.claim);
  await f.tick();
  f.poll(() => null);
  await f.tick();
  assert.equal(f.calls.find(x => x.path === '/ack').outcome, 'unknown');
  assert.equal(f.prompts.length, 1);
});
