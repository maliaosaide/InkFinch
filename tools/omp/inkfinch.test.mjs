import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import inkfinch from './inkfinch.ts';

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

// 临时 HOME：登记文件与投递套接字都在这里，不碰真实 ~/.agentdesk 或 ~/.omp。
function sandbox(t) {
  const home = mkdtempSync(join(tmpdir(), 'inkfinch-omp-'));
  const old = process.env.HOME;
  process.env.HOME = home;
  t.after(() => { process.env.HOME = old; rmSync(home, {recursive: true, force: true}); });
  const file = join(home, '.agentdesk/omp', process.pid + '.json');
  return { home, file, read: () => JSON.parse(readFileSync(file, 'utf8')) };
}

function fakeOmp(handlers, sent = [], branch = []) {
  const ctx = {
    mode: 'tui', agent: {kind: 'main'}, hasUI: true,
    isIdle: () => true, hasPendingMessages: () => false, getAsyncJobSnapshot: () => ({running: []}),
    ui: {getEditorText: () => ''},
    sessionManager: {
      getSessionId: () => 'session-one', getSessionFile: () => '/tmp/omp-session.jsonl', getBranch: () => branch,
    },
  };
  const pi = {on(type, fn) { handlers[type] = fn; }, sendUserMessage: text => { sent.push(text); }};
  inkfinch(pi);
  return ctx;
}

test('OMP 只登记交互主会话，跟踪运行、工具、多个阻塞和成功/失败/中止', t => {
  const {file, read} = sandbox(t);
  const handlers = {};
  let branch = [];
  const ctx = fakeOmp(handlers, [], branch);
  const fire = (name, event = {}, context = ctx) => handlers[name]?.(event, context);

  ctx.mode = 'rpc'; fire('session_start'); assert.equal(existsSync(file), false);
  ctx.mode = 'tui'; ctx.agent = {kind: 'sub'}; fire('session_start'); assert.equal(existsSync(file), false);
  ctx.agent = {kind: 'main'}; fire('session_start');
  assert.equal(read().sessionId, 'session-one');
  assert.equal(read().state, 'idle');
  assert.equal(read().agent, undefined);

  fire('agent_start'); const firstTurn = read().turnId; assert.ok(firstTurn && read().startedAt > 0);
  assert.equal(read().state, 'running');
  fire('tool_execution_start', {toolCallId: 't1', toolName: 'read'});
  assert.equal(read().currentTool, 'read');
  fire('tool_approval_requested', {approvalId: 'a1', toolName: 'read', prompt: 'PRIVATE COMMAND'});
  assert.equal(read().state, 'waiting');
  assert.equal(read().promptKind, 'approval');
  assert.equal(read().promptId, 'approval:a1');
  fire('tool_execution_start', {toolCallId: 't2', toolName: 'ask', args: {html: 'PRIVATE FORM'}});
  fire('plan_review_requested', {reviewId: 'r1', planContent: 'PRIVATE PLAN'});
  assert.equal(read().promptKind, 'approval'); // 最早打开的阻塞排在最前。
  fire('tool_approval_resolved', {approvalId: 'a1', approved: true});
  assert.equal(read().state, 'waiting');
  assert.equal(read().promptId, 'ask:t2'); // 接着是最早的 ask，再后面才是计划审阅。
  assert.equal(read().promptKind, 'input');
  fire('tool_execution_end', {toolCallId: 't2', toolName: 'ask'});
  assert.equal(read().promptId, 'plan:r1');
  assert.equal(read().promptKind, 'choice');
  fire('plan_review_resolved', {reviewId: 'r1'});
  assert.equal(read().state, 'running');
  assert.equal(read().completedTools, 1);
  fire('tool_execution_end', {toolCallId: 't1', toolName: 'read'});
  assert.equal(read().completedTools, 2);
  fire('tool_execution_end', {toolCallId: 'unknown', toolName: 'read'});
  assert.equal(read().completedTools, 2);

  // 同进程的子代理/顾问带 ctx.agent.kind=sub 回调：工具、审批、表单和终态事件都不能污染主会话。
  const sub = {...ctx, agent: {kind: 'sub'}};
  fire('tool_execution_start', {toolCallId: 'sub-tool', toolName: 'ask'}, sub);
  fire('tool_execution_end', {toolCallId: 't1', toolName: 'read'}, sub);
  fire('tool_approval_requested', {approvalId: 'sub-approval'}, sub);
  fire('plan_review_requested', {reviewId: 'sub-review'}, sub);
  fire('turn_end', {message: {role: 'assistant', stopReason: 'stop'}}, sub);
  fire('agent_end', {messages: [{role: 'assistant', stopReason: 'error'}]}, sub);
  const afterSub = read();
  assert.equal(afterSub.state, 'running'); assert.equal(afterSub.failed, false);
  assert.equal(afterSub.completedTools, 2); assert.equal(afterSub.currentTool, '');
  assert.equal(afterSub.promptId, ''); assert.equal(afterSub.messageId, '');

  branch.splice(0, branch.length, {type: 'message', id: 'assistant-1', message: {role: 'assistant', content: [{type: 'text', text: 'PRIVATE REPLY'}]}});
  fire('turn_end', {turnIndex: 1, message: {role: 'assistant', stopReason: 'stop', content: [{type: 'text', text: 'PRIVATE REPLY'}]}});
  assert.equal(read().messageId, ''); // 只有真正结束才发布回复位置。
  fire('agent_end', {willContinue: false, messages: [{role: 'assistant', stopReason: 'stop'}]});
  let record = read();
  assert.equal(record.state, 'idle'); assert.equal(record.failed, false); assert.ok(record.finishedAt > 0);
  assert.equal(record.messageId, 'assistant-1');
  assert.ok(!readFileSync(file, 'utf8').includes('PRIVATE'));

  // 后台任务等待：OMP 的 agent_end 带 willContinue，不能当完成；唤醒后的 agent_start 还是同一回合。
  fire('agent_start'); const secondTurn = read().turnId; assert.notEqual(secondTurn, firstTurn);
  fire('tool_execution_start', {toolCallId: 'b1', toolName: 'bash'});
  fire('tool_execution_end', {toolCallId: 'b1', toolName: 'bash'});
  ctx.async = 1; fire('agent_end', {willContinue: true, awaitingAsyncWork: true, messages: [{role: 'assistant', stopReason: 'stop'}]});
  record = read(); assert.equal(record.state, 'running'); assert.equal(record.finishedAt, 0); assert.equal(record.turnId, secondTurn);
  ctx.async = 0; fire('agent_start'); assert.equal(read().turnId, secondTurn); assert.equal(read().state, 'running');
  branch.splice(0, branch.length, {type: 'message', id: 'assistant-2', message: {role: 'assistant', content: [{type: 'text', text: 'done'}]}});
  fire('turn_end', {turnIndex: 2, message: {role: 'assistant', stopReason: 'stop'}});
  fire('agent_end', {messages: [{role: 'assistant', stopReason: 'stop'}]});
  record = read(); assert.equal(record.messageId, 'assistant-2'); assert.equal(record.state, 'idle');

  // 失败时 OMP 不会把错误助手记录放在分支末尾，不能误用用户记录 ID。
  fire('agent_start'); assert.equal(read().messageId, '');
  branch.splice(0, branch.length, {type: 'message', id: 'user-last', message: {role: 'user'}});
  fire('turn_end', {message: {role: 'assistant', stopReason: 'error'}, toolResults: [], history: [{role: 'user'}]});
  fire('tool_execution_start', {toolCallId: 'failed-tool', toolName: 'bash'});
  // 仍按 OMP 实际的 getBranch 返回用户记录；测试用独立分支值。
  ctx.sessionManager.getBranch = () => branch;
  fire('turn_end', {message: {role: 'assistant', stopReason: 'error', content: []}});
  fire('agent_end', {messages: [{role: 'assistant', stopReason: 'error', content: []}]});
  record = read(); assert.equal(record.state, 'idle'); assert.equal(record.failed, true); assert.ok(record.finishedAt > 0);
  assert.equal(record.messageId, ''); assert.equal(record.err, undefined);

  fire('agent_start');
  fire('agent_end', {messages: [{role: 'assistant', stopReason: 'aborted', content: []}]});
  record = read(); assert.equal(record.state, 'idle'); assert.equal(record.failed, false); assert.equal(record.finishedAt, 0); assert.equal(record.messageId, '');

  // 同进程切换、分支与清空：新会话换身份，/clear 保留 ID 但不能保留旧回复。
  const branchB = [{type: 'message', id: 'old-reply', message: {role: 'assistant'}}];
  ctx.sessionManager.getBranch = () => branchB;
  ctx.sessionManager.getSessionId = () => 'session-two';
  ctx.sessionManager.getSessionFile = () => '/tmp/omp-two.jsonl';
  fire('session_switch', {reason: 'new'});
  record = read(); assert.equal(record.sessionId, 'session-two'); assert.equal(record.sessionFile, '/tmp/omp-two.jsonl');
  assert.equal(record.messageId, 'old-reply'); assert.equal(record.state, 'idle');
  fire('session_clear');
  record = read(); assert.equal(record.sessionId, 'session-two'); assert.equal(record.messageId, ''); assert.equal(record.state, 'idle');

  // 切换后旧上下文的迟到事件不能重新打开新会话的回合。
  const stale = {...ctx, sessionManager: {...ctx.sessionManager, getSessionId: () => 'session-old'}};
  const switchedTurn = read().turnId;
  fire('agent_start', {}, stale);
  assert.equal(read().turnId, switchedTurn); assert.equal(read().state, 'idle');
  fire('session_shutdown');
  assert.equal(existsSync(file), false);
});

// ---- 本机投递服务 ----
const TEXT = '继续\n把 "引号" 和 /斜杠 当普通文字';

async function replyService(t) {
  const {home, file} = sandbox(t);
  const dir = join(home, '.agentdesk', 'reply');
  mkdirSync(dir, {recursive: true, mode: 0o700});
  let server;
  const state = {
    calls: [], sent: [], handlers: {}, idle: true, pending: false, editor: '', jobs: 0, running: false,
    sessionId: 'one', file: '/tmp/omp-one.jsonl', branch: [], queue: null, resolveSend: null,
    registerStatus: [200, {instanceId: 'ins-1', nonce: 'nonce-1', leaseMs: 30000}], pollStatus: null,
  };
  t.after(async () => {
    if (server) await new Promise(resolve => server.close(resolve));
  });
  server = createServer((req, res) => {
    let body = '';
    req.setEncoding('utf8');
    req.on('data', chunk => { body += chunk; });
    req.on('end', () => {
      const data = JSON.parse(body);
      state.calls.push({path: req.url, body: data});
      let status = 200, payload;
      if (req.url === '/register') {
        [status, payload] = state.registerStatus;
        if (status === 200) state.sessionId = data.sessionId;
      } else if (req.url === '/poll') {
        if (state.pollStatus) [status, payload] = state.pollStatus;
        else if (state.queue) { payload = {...state.queue, expiresAtMs: 1}; state.queue = null; }
        else payload = {messageId: null};
      } else if (req.url === '/ack') payload = {ok: true};
      res.writeHead(status, {'content-type': 'application/json'});
      res.end(JSON.stringify(payload));
    });
  });
  await new Promise(resolve => server.listen(join(dir, 'reply.sock'), resolve));
  const sent = [];
  const pi = {on(type, fn) { state.handlers[type] = fn; }, sendUserMessage: text => {
    sent.push(text);
    return new Promise(resolve => { state.resolveSend = resolve; });
  }};
  inkfinch(pi);
  state.ctx = {mode: 'tui', agent: {kind: 'main'}, hasUI: true,
    isIdle: () => state.idle, hasPendingMessages: () => state.pending,
    getAsyncJobSnapshot: () => ({running: Array.from({length: state.jobs}, (_, i) => ({id: i}))}),
    ui: {getEditorText: () => state.editor},
    sessionManager: {getSessionId: () => state.sessionId, getSessionFile: () => state.file, getBranch: () => state.branch}};
  const emit = (name, event = {}) => state.handlers[name]?.(event, state.ctx);
  return {state, sent, emit, file,
    read: () => JSON.parse(readFileSync(file, 'utf8')),
    until: async (predicate, ms = 4000) => {
      const end = Date.now() + ms;
      while (!predicate()) {
        if (Date.now() > end) throw new Error('timed out waiting for the service');
        await sleep(20);
      }
    },
    only: path => state.calls.filter(c => c.path === path),
  };
}

test('OMP 投递：登记 tool=omp，sendUserMessage 的 Promise 不算送达，两条事件证据到齐才确认', async t => {
  const svc = await replyService(t);
  svc.emit('session_start');
  await svc.until(() => svc.only('/poll').length > 0);
  assert.deepEqual(svc.only('/register')[0].body, {
    tool: 'omp', sessionId: 'one', turnId: svc.read().turnId, idle: true, editorEmpty: true,
  });
  assert.equal(svc.only('/poll')[0].body.state, 'idle');
  svc.state.queue = {messageId: 'm-1', text: TEXT, ticket: 'ticket-1'};
  await svc.until(() => svc.sent.length === 1);
  assert.deepEqual(svc.sent, [TEXT]);
  // 模拟 OMP：Promise 到回合结束才 resolve；即使它已经 resolve，也不能当送达证据。
  svc.state.resolveSend?.();
  await sleep(30);
  assert.deepEqual(svc.only('/ack'), []);
  // OMP 程序化发送不再有 input(source=extension)；即使伪造出来也不能确认。
  await svc.emit('input', {text: TEXT, source: 'extension'});
  await svc.emit('before_agent_start', {reason: 'prompt', prompt: TEXT});
  await svc.emit('agent_start');
  assert.equal(svc.read().state, 'running');
  assert.deepEqual(svc.only('/ack'), []);
  await svc.emit('message_end', {message: {role: 'user', content: [{type: 'text', text: TEXT}]}});
  await svc.until(() => svc.only('/ack').length > 0);
  assert.deepEqual(svc.only('/ack').map(c => [c.body.messageId, c.body.ticket, c.body.outcome]), [['m-1', 'ticket-1', 'confirmed']]);
  assert.ok(!readFileSync(svc.file, 'utf8').includes('引号'));
  svc.emit('session_shutdown');
});

test('OMP 忙、后台任务等待、草稿或阻塞时绝不发送，领取后状态变化要退回', async t => {
  const svc = await replyService(t);
  svc.emit('session_start');
  await svc.until(() => svc.only('/poll').length > 0);
  // 后台任务暂停：OMP ctx.isIdle() 为真，但本扩展仍在同一回合运行，不能发送。
  svc.emit('agent_start');
  svc.emit('agent_end', {willContinue: true, awaitingAsyncWork: true, messages: [{role: 'assistant', stopReason: 'stop'}]});
  Object.assign(svc.state, {idle: true, pending: false, editor: '', jobs: 1});
  const turn = svc.read().turnId;
  svc.state.queue = {messageId: 'm-bg', text: TEXT, ticket: 't'};
  await svc.until(() => svc.only('/poll').at(-1)?.body.state === 'running' && svc.only('/poll').length > 1);
  await sleep(1100);
  assert.deepEqual(svc.sent, []);
  assert.ok(svc.only('/ack').some(c => c.body.messageId === 'm-bg' && c.body.outcome === 'rejected'));
  // 唤醒后仍是同一回合；工具等待和审批也要拦住发送。
  svc.state.jobs = 0;
  svc.emit('agent_start');
  assert.equal(svc.read().turnId, turn);
  svc.emit('tool_execution_start', {toolCallId: 'call', toolName: 'read'});
  svc.emit('tool_approval_requested', {approvalId: 'ap', toolName: 'read'});
  await svc.until(() => svc.only('/poll').at(-1)?.body.state === 'waiting');
  assert.equal(svc.only('/poll').at(-1).body.kind, 'approval');
  // 完成这一回合，再测空闲但输入框有草稿。
  svc.emit('tool_approval_resolved', {approvalId: 'ap'});
  svc.emit('tool_execution_end', {toolCallId: 'call', toolName: 'read'});
  svc.emit('agent_end', {messages: [{role: 'assistant', stopReason: 'stop'}]});
  await svc.until(() => svc.only('/poll').at(-1)?.body.outcome === 'completed');
  const beforeDraft = svc.only('/poll').length;
  svc.state.editor = '草稿';
  svc.state.queue = {messageId: 'm-draft', text: TEXT, ticket: 't'};
  await svc.until(() => svc.only('/poll').length > beforeDraft);
  await sleep(1100);
  assert.deepEqual(svc.sent, []);
  svc.emit('session_shutdown');
});

test('OMP 事件顺序：before_agent_start 与 message_end 任一不符或改写都不确认；会话切换后重新登记', async t => {
  const svc = await replyService(t);
  svc.emit('session_start');
  await svc.until(() => svc.only('/poll').length > 0);
  svc.state.queue = {messageId: 'm-1', text: TEXT, ticket: 'ticket-1'};
  await svc.until(() => svc.sent.length === 1);
  await svc.emit('before_agent_start', {reason: 'prompt', prompt: '被改写后的文字'});
  await svc.emit('message_end', {message: {role: 'user', content: [{type: 'text', text: TEXT}]}});
  await sleep(30);
  assert.deepEqual(svc.only('/ack'), []);
  // 新会话必须用新 ID 重新登记，旧承诺不能沿用到新会话。
  svc.state.sessionId = 'two';
  svc.state.file = '/tmp/omp-two.jsonl';
  svc.state.registerStatus = [200, {instanceId: 'ins-2', nonce: 'nonce-2', leaseMs: 30000}];
  svc.emit('session_switch', {reason: 'new'});
  assert.equal(svc.read().sessionId, 'two');
  await svc.until(() => svc.only('/poll').at(-1)?.body.instanceId === 'ins-2', 5000);
  assert.equal(svc.only('/register').at(-1).body.sessionId, 'two');
  assert.ok(svc.only('/poll').some(c => c.body.instanceId === 'ins-2' && c.body.state === 'idle'));
  svc.emit('session_shutdown');
});

test('OMP 服务没有运行时保持安静，登记文件照常工作', async t => {
  const {file, read} = sandbox(t);
  const handlers = {}, sent = [];
  const ctx = fakeOmp(handlers, sent);
  handlers.session_start({}, ctx);
  await sleep(1200);
  assert.equal(read().sessionId, 'session-one');
  assert.deepEqual(sent, []);
  handlers.session_shutdown({}, ctx);
  assert.equal(existsSync(file), false);
});

test('OMP 登记冲突 409：等旧实例的租约过期后才重新登记', async t => {
  const svc = await replyService(t);
  svc.state.registerStatus = [409, {detail: 'session_ambiguous'}];
  svc.emit('session_start');
  await svc.until(() => svc.only('/register').length === 1);
  await sleep(1300);
  assert.equal(svc.only('/register').length, 1);
  assert.deepEqual(svc.sent, []);
  svc.emit('session_shutdown');
});
