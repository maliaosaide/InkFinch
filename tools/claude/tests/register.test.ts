// 运行：在仓库根目录执行 claude plugin test tools/claude
//
// Mod 发出的每个 `$.` 调用由测试回答：on('<调用>', () => ({ value: 结果 }))。
// 引擎事件（turn.start 等）由测试用 `$.<事件>(...)` 触发，经过 Mod 的钩子。
// 回答世界的钩子必须在第一次调用 `$` 之前登记。
import { test, expect, mock, tier } from 'claude-code/testing';

tier('user');

type Call = { path: string; body: Record<string, any>; socketPath: string; method: string };

const TEXT = '继续\n把 "引号" 和 /斜杠 当普通文字';
const SOCKET = '/tmp/inkfinch-home/.agentdesk/reply/reply.sock';
const REGISTERED = { instanceId: 'ins-1', nonce: 'nonce-1', leaseMs: 30000 };
const UUID = /^[0-9a-f-]{36}$/;

// 一个可编程的本机服务：记下每次调用，按路径给出应答。
function service(on: any) {
  const calls: Call[] = [];
  const submits: any[] = [];
  const answers: Record<string, () => { status: number; body: unknown }> = {};
  const world = {
    sessionId: 'sess-1',
    status: 'idle' as 'busy' | 'waiting' | 'idle' | undefined,
    waitingFor: undefined as string | undefined,
    box: '',
    dropSubmit: false,
    beforeSubmit: null as (() => Promise<void>) | null,
  };
  on('http.fetch', (_d: any, e: any) => {
    const path = e.url.slice('http://inkfinch.local'.length);
    calls.push({ path, body: JSON.parse(e.init.body), socketPath: e.init.socketPath, method: e.init.method });
    const reply = answers[path]?.() ?? { status: 200, body: { messageId: null } };
    return { value: { status: reply.status, ok: true, headers: {}, text: JSON.stringify(reply.body) } };
  });
  on('session.id', () => ({ value: world.sessionId }));
  on('session.info', () => ({ value: { transcriptPath: '', state: world.status ? { status: world.status, waitingFor: world.waitingFor } : undefined } }));
  on('prompt.read', () => ({ value: { text: world.box, cursor: world.box.length } }));
  on('prompt.submit', async (_d: any, e: any) => {
    submits.push(e);
    if (world.beforeSubmit) await world.beforeSubmit();
    if (world.dropSubmit) return { drop: 'blocked by a hook' };
    return { text: e.text };
  });
  on('session.start', (_d: any, e: any) => ({ cwd: e.cwd }));
  on('turn.start', (_d: any, e: any) => ({ turnId: e.turnId }));
  on('turn.complete', (_d: any, e: any) => ({ text: e.answer }));
  on('session.state', (_d: any, e: any) => ({ status: e.status }));
  on('prompt.change', (_d: any, e: any) => ({ text: e.text }));
  on('session.end', (_d: any, e: any) => ({ sessionId: e.sessionId }));
  return { calls, submits, answers, world };
}

type Svc = ReturnType<typeof service>;

const only = (svc: Svc, path: string) => svc.calls.filter(c => c.path === path);
const last = (svc: Svc, path: string) => only(svc, path).at(-1)?.body;
const idle = (svc: Svc) => Object.assign(svc.world, { status: 'idle', waitingFor: undefined, box: '' });

// 登记好一个空闲的交互会话。
async function registered($: any, on: any) {
  mock.env(on, { HOME: '/tmp/inkfinch-home' });
  const clock = mock.clock(on);
  const svc = service(on);
  svc.answers['/register'] = () => ({ status: 200, body: REGISTERED });
  await $.session.start({ surface: 'terminal', isInteractive: true, cwd: '/work' });
  await clock.advance(1000);
  expect(only(svc, '/register')).toHaveLength(1);
  return { clock, svc };
}

// 让接下来的 /poll 返回一条待投递消息。
function queue(svc: Svc, messageId = 'm-1', text = TEXT) {
  svc.answers['/poll'] = () => ({ status: 200, body: { messageId, text, ticket: 'ticket-' + messageId, expiresAtMs: 1 } });
}

test('登记：交互式会话经 Unix 套接字登记真实会话，之后来的非交互启动不重复登记', async ($, on) => {
  const { clock, svc } = await registered($, on);
  await $.session.start({ surface: null, isInteractive: false, cwd: '/work' });
  await clock.advance(3000);
  expect(only(svc, '/register')).toHaveLength(1);
  const call = only(svc, '/register')[0]!;
  expect(call.socketPath).toBe(SOCKET);
  expect(call.method).toBe('POST');
  expect(Object.keys(call.body).sort()).toEqual(['editorEmpty', 'idle', 'sessionId', 'tool', 'turnId']);
  expect(call.body).toMatchObject({ tool: 'claude', sessionId: 'sess-1', idle: true, editorEmpty: true });
  expect(call.body.turnId).toMatch(UUID);
  // 登记和轮询只带标识与状态，不带任何会话正文。
  expect(JSON.stringify(svc.calls)).not.toContain(TEXT);
  expect(svc.submits).toEqual([]);
});

test('非交互的启动不登记，之后进入交互会话才登记', async ($, on) => {
  mock.env(on, { HOME: '/tmp/inkfinch-home' });
  const clock = mock.clock(on);
  const svc = service(on);
  svc.answers['/register'] = () => ({ status: 200, body: REGISTERED });
  await $.session.start({ surface: null, isInteractive: false, cwd: '/work' });
  await clock.advance(3000);
  expect(svc.calls).toEqual([]);
  await $.session.start({ surface: 'terminal', isInteractive: true, cwd: '/work' });
  await clock.advance(1000);
  expect(only(svc, '/register')).toHaveLength(1);
});

test('轮询沿用登记的实例，每次带上状态、等待类型和回合结果', async ($, on) => {
  const { clock, svc } = await registered($, on);
  await clock.advance(1000);
  expect(only(svc, '/poll')[0]!.body).toEqual({
    instanceId: 'ins-1', nonce: 'nonce-1', turnId: only(svc, '/register')[0]!.body.turnId,
    idle: true, editorEmpty: true, state: 'idle',
  });
  svc.world.status = 'busy';
  await $.turn.start({ text: '去做', turnId: 'turn-1' });
  svc.world.status = 'idle';
  await $.turn.complete({ answer: '好', durationMs: 1, isAborted: false, turnId: 'turn-1', reason: 'answer' });
  await clock.advance(1000);
  expect(last(svc, '/poll')).toMatchObject({ turnId: 'turn-1', state: 'idle', outcome: 'completed' });
  svc.world.status = 'waiting';
  svc.world.waitingFor = 'permission prompt';
  await clock.advance(1000);
  expect(last(svc, '/poll')).toMatchObject({ state: 'waiting', kind: 'approval', idle: false });
  expect(last(svc, '/poll')).not.toHaveProperty('outcome');
  svc.world.status = 'busy';
  await clock.advance(1000);
  expect(last(svc, '/poll')).toMatchObject({ state: 'running', idle: false });
});

test('投递：空闲且编辑框为空时提交为用户的原话，主会话以相同文字开始回合后才确认', async ($, on) => {
  const { clock, svc } = await registered($, on);
  queue(svc);
  await clock.advance(1000);
  expect(svc.submits).toHaveLength(1);
  expect(svc.submits[0]!).toMatchObject({ text: TEXT, origin: { kind: 'plugin', name: 'inkfinch', asUser: true } });
  // 不排队到运行中的回合，一次只提交一条。
  expect(svc.submits[0]!.wait).toBe(false);
  expect(svc.submits[0]!).not.toHaveProperty('deliverAs');
  // 已提交但回合尚未开始：不能提前报送达。
  expect(only(svc, '/ack')).toEqual([]);
  await $.turn.start({ text: TEXT, turnId: 'turn-9' });
  expect(only(svc, '/ack')).toHaveLength(1);
  expect(last(svc, '/ack')).toMatchObject({ messageId: 'm-1', ticket: 'ticket-m-1', outcome: 'confirmed' });
  expect(last(svc, '/ack')?.reason).toBeUndefined();
  expect(last(svc, '/report')).toMatchObject({ turnId: 'turn-9', state: 'running' });
  // 同一条消息不会再次提交。
  delete svc.answers['/poll'];
  await clock.advance(2000);
  expect(svc.submits).toHaveLength(1);
  expect(only(svc, '/ack')).toHaveLength(1);
});

test('回合在提交返回前开始：两边的证据都到齐才确认', async ($, on) => {
  const { clock, svc } = await registered($, on);
  queue(svc);
  let started = false;
  svc.world.beforeSubmit = async () => {
    if (started) return;
    started = true;
    await $.turn.start({ text: TEXT, turnId: 'turn-early' });
  };
  await clock.advance(1000);
  expect(svc.submits).toHaveLength(1);
  expect(only(svc, '/ack')).toHaveLength(1);
  expect(last(svc, '/ack')).toMatchObject({ messageId: 'm-1', outcome: 'confirmed' });
});

test('忙、等待输入、编辑框有字，或读不到宿主状态时，都不领取', async ($, on) => {
  const { clock, svc } = await registered($, on);
  const changes = [
    { status: 'busy' as 'busy' | 'waiting' | 'idle' },
    { status: 'waiting' as 'busy' | 'waiting' | 'idle', waitingFor: 'input needed' },
    { box: '还没发出去的草稿' },
    { status: undefined },
  ];
  for (const change of changes) {
    idle(svc);
    Object.assign(svc.world, change);
    queue(svc);
    await clock.advance(1000);
  }
  expect(svc.submits).toEqual([]);
  expect(only(svc, '/ack')).toEqual([]);
});

test('竞争：轮询之后、提交之前输入框出现文字，报告拒绝', async ($, on) => {
  const { clock, svc } = await registered($, on);
  // 服务端应答 /poll 的同时，用户开始在本地输入。
  svc.answers['/poll'] = () => {
    svc.world.box = '本地刚输入';
    return { status: 200, body: { messageId: 'm-1', text: TEXT, ticket: 'ticket-m-1', expiresAtMs: 1 } };
  };
  await clock.advance(1000);
  expect(svc.submits).toEqual([]);
  expect(last(svc, '/ack')).toMatchObject({ messageId: 'm-1', ticket: 'ticket-m-1', outcome: 'rejected', reason: '领取后会话状态已变化' });
});

test('宿主丢弃消息时报告拒绝，不再重试', async ($, on) => {
  const { clock, svc } = await registered($, on);
  svc.world.dropSubmit = true;
  queue(svc);
  await clock.advance(1000);
  expect(svc.submits).toHaveLength(1);
  expect(last(svc, '/ack')).toMatchObject({ messageId: 'm-1', ticket: 'ticket-m-1', outcome: 'rejected', reason: '宿主拒绝了这条消息' });
  delete svc.answers['/poll'];
  await clock.advance(2000);
  expect(svc.submits).toHaveLength(1);
  expect(only(svc, '/ack')).toHaveLength(1);
});

test('不确认：回合由别的输入开始，报告待核实', async ($, on) => {
  const { clock, svc } = await registered($, on);
  queue(svc);
  await clock.advance(1000);
  await $.turn.start({ text: '别人抢先输入', turnId: 'turn-2' });
  expect(only(svc, '/ack')).toHaveLength(1);
  expect(last(svc, '/ack')).toMatchObject({ messageId: 'm-1', ticket: 'ticket-m-1', outcome: 'unknown', reason: '回合由其他输入开始' });
});

test('不确认：提交后迟迟没有新回合，在回执窗口内报告待核实', async ($, on) => {
  const { clock, svc } = await registered($, on);
  queue(svc);
  await clock.advance(1000);
  await clock.advance(23_000);
  expect(svc.submits).toHaveLength(1);
  expect(only(svc, '/ack')).toEqual([]);
  await clock.advance(2000);
  expect(only(svc, '/ack')).toHaveLength(1);
  expect(last(svc, '/ack')).toMatchObject({ messageId: 'm-1', outcome: 'unknown', reason: '宿主没有开始新一轮' });
});

test('在途消息在回合开始前遇到会话结束：已提交的记为待核实', async ($, on) => {
  const { clock, svc } = await registered($, on);
  queue(svc);
  let ended = false;
  svc.world.beforeSubmit = async () => {
    if (ended) return;
    ended = true;
    await $.session.end({ reason: 'clear', sessionId: 'sess-1', resume: { id: 'sess-1' } });
  };
  await clock.advance(1000);
  expect(svc.submits).toHaveLength(1);
  expect(last(svc, '/ack')).toMatchObject({ messageId: 'm-1', ticket: 'ticket-m-1', outcome: 'unknown' });
});

test('状态上报：开始、完成、中断、失败和等待输入立即送达服务', async ($, on) => {
  const { svc } = await registered($, on);
  const first = only(svc, '/register')[0]!.body.turnId;
  const reports = () => only(svc, '/report').map(c => [c.body.state, c.body.turnId, c.body.kind, c.body.outcome]);
  svc.world.status = 'busy';
  await $.session.state({ status: 'busy' });
  expect(reports().at(-1)).toEqual(['running', first, undefined, undefined]);
  svc.world.status = 'waiting';
  svc.world.waitingFor = 'permission prompt';
  await $.session.state({ status: 'waiting', waitingFor: 'permission prompt' });
  expect(reports().at(-1)).toEqual(['waiting', first, 'approval', undefined]);
  svc.world.status = 'idle';
  await $.session.state({ status: 'idle' });
  svc.world.status = 'busy';
  await $.turn.start({ text: '去做', turnId: 'turn-1' });
  idle(svc);
  await $.turn.complete({ answer: '好', durationMs: 1, isAborted: false, turnId: 'turn-1', reason: 'answer' });
  expect(reports().at(-1)).toEqual(['idle', 'turn-1', undefined, 'completed']);
  await $.turn.start({ text: '再做', turnId: 'turn-2' });
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: true, turnId: 'turn-2', reason: 'aborted' });
  expect(reports().at(-1)).toEqual(['idle', 'turn-2', undefined, 'interrupted']);
  await $.turn.start({ text: '继续', turnId: 'turn-3' });
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: false, turnId: 'turn-3', reason: 'error' });
  expect(reports().at(-1)).toEqual(['idle', 'turn-3', undefined, 'failed']);
  // 子任务的回合不属于主会话。
  const count = only(svc, '/report').length;
  await $.turn.start({ text: 'sub', turnId: 'sub-turn', agentId: 'agent-1' });
  await $.turn.complete({ answer: 'sub', durationMs: 1, isAborted: false, turnId: 'sub-turn', reason: 'answer', agentId: 'agent-1' });
  expect(only(svc, '/report').length).toBe(count);
});

test('服务重启返回 404：丢弃旧实例，之后重新登记', async ($, on) => {
  const { clock, svc } = await registered($, on);
  svc.answers['/poll'] = () => ({ status: 404, body: { detail: '实例未登记或已失效，请重新登记' } });
  await clock.advance(1000);
  expect(only(svc, '/register')).toHaveLength(1);
  await clock.advance(1000);
  expect(only(svc, '/register')).toHaveLength(2);
  delete svc.answers['/poll'];
  await clock.advance(1000);
  expect(last(svc, '/poll')).toMatchObject({ instanceId: 'ins-1' });
});

test('/clear 换了会话 ID：不靠 session.start，下一轮以新身份登记并换新的回合标识', async ($, on) => {
  const { clock, svc } = await registered($, on);
  const first = only(svc, '/register')[0]!.body;
  svc.world.sessionId = 'sess-2';
  await clock.advance(1000);
  const second = only(svc, '/register')[1]!.body;
  expect(second).toMatchObject({ tool: 'claude', sessionId: 'sess-2', turnId: expect.stringMatching(UUID) });
  expect(second.turnId).not.toBe(first.turnId);
  await clock.advance(1000);
  expect(last(svc, '/poll')).toMatchObject({ turnId: second.turnId });
});

test('同一会话已有实例时服务端返回 409：等旧租约过期才重新登记', async ($, on) => {
  const { clock, svc } = await registered($, on);
  svc.answers['/register'] = () => ({ status: 409, body: { detail: 'session_ambiguous' } });
  svc.answers['/poll'] = () => ({ status: 409, body: { detail: '实例未登记或已失效，请重新登记' } });
  await clock.advance(1000);
  const before = svc.calls.length;
  await clock.advance(31_000);
  expect(only(svc, '/register')).toHaveLength(1);
  expect(svc.calls.slice(before)).toEqual([]);
  await clock.advance(2000);
  expect(only(svc, '/register')).toHaveLength(2);
});

test('插件卸载后停止轮询', async ($, on) => {
  const { clock, svc } = await registered($, on);
  await $.session.end({ reason: 'unload', sessionId: 'sess-1', resume: { id: 'sess-1' } });
  const atEnd = svc.calls.length;
  await clock.advance(3000);
  expect(svc.calls.length).toBe(atEnd);
});
