import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import inkfinch from './inkfinch.ts';

// 一个临时的 HOME：登记文件和投递套接字都在这里，不碰 ~/.agentdesk。
function sandbox(t) {
  const home = mkdtempSync(join(tmpdir(), 'inkfinch-pi-'));
  const old = process.env.HOME;
  process.env.HOME = home;
  t.after(() => { process.env.HOME = old; rmSync(home, {recursive:true, force:true}); });
  const file = join(home, '.agentdesk/pi', process.pid + '.json');
  return { home, file, read: () => JSON.parse(readFileSync(file, 'utf8')) };
}

// 只在 tui 模式下工作的假 pi：记下事件处理函数和发出的用户消息。
function fakePi(handlers, sent, mode = 'tui') {
  const ctx = {mode, isIdle: () => true, hasPendingMessages: () => false, ui: {getEditorText: () => ''},
    sessionManager: {getSessionId: () => 'one', getSessionFile: () => undefined, getBranch: () => []}};
  const pi = {on(type, fn) { handlers[type] = fn; }, sendUserMessage: text => sent.push(text)};
  inkfinch(pi);
  return ctx;
}

test('pi CLI tracks the active session, waits for settled, and stores no text', t => {
  const home = mkdtempSync(join(tmpdir(), 'inkfinch-pi-'));
  const old = process.env.HOME;
  process.env.HOME = home;
  t.after(() => { process.env.HOME = old; rmSync(home, {recursive:true, force:true}); });
  const file = join(home, '.agentdesk/pi', process.pid + '.json');
  const read = () => JSON.parse(readFileSync(file, 'utf8'));
  let id = 'one';
  const ctx = {mode:'rpc', sessionManager: {
    getSessionId: () => id, getSessionFile: () => undefined, getBranch: () => [],
  }};
  const handlers = {};
  inkfinch({on(type, fn) { handlers[type] = fn; }});
  const fire = (name, event={}) => handlers[name](event, ctx);
  fire('session_start'); assert.equal(existsSync(file), false);
  ctx.mode = 'tui'; fire('session_start'); assert.equal(read().sessionId, 'one');
  fire('agent_start'); const first = read().turnId;
  fire('tool_execution_start', {toolCallId:'call',toolName:'read',args:{path:'private'}});
  assert.equal(read().currentTool, 'read');
  fire('ui_prompt_start', {kind:'select',title:'private'});
  const prompt = read();
  assert.equal(prompt.state, 'waiting');
  assert.ok(prompt.promptId && prompt.startedAt);
  assert.equal(prompt.promptKind, 'select');
  fire('tool_execution_end', {toolCallId:'call',toolName:'read'});
  assert.equal(read().completedTools, 1);
  assert.equal(read().promptId, prompt.promptId);
  fire('ui_prompt_end');
  assert.ok(!read().promptId);
  fire('ui_prompt_start', {kind:'confirm'});
  assert.notEqual(read().promptId, prompt.promptId);
  fire('ui_prompt_end'); assert.equal(read().state, 'running');
  fire('turn_end', {messageEntryId:'e1',message:{role:'assistant',stopReason:'error'}});
  assert.equal(read().finishedAt, 0);
  fire('agent_start'); assert.notEqual(read().turnId,first);
  fire('turn_end', {messageEntryId:'e2',message:{role:'assistant',stopReason:'stop',content:'private'}});
  fire('agent_settled',{aborted:false});
  assert.equal(read().failed,false); assert.ok(read().finishedAt>0); assert.equal(read().messageId,'e2');
  assert.ok(!readFileSync(file,'utf8').includes('private'));
  fire('agent_start'); fire('agent_settled',{aborted:true}); assert.equal(read().finishedAt,0);
  fire('session_shutdown'); assert.equal(existsSync(file),false);
  id='two'; fire('session_start'); assert.equal(read().sessionId,'two');
  fire('agent_start'); fire('turn_end',{messageEntryId:'e3',message:{role:'assistant',stopReason:'error'}});
  fire('agent_settled',{aborted:false}); assert.equal(read().failed,true);
  fire('session_shutdown');
});

// ---- 本机投递服务 ----
//
// 起一个真实的 HTTP over Unix 套接字服务，按服务端的约定应答：
//   /register {tool,sessionId,turnId,idle,editorEmpty} -> {instanceId,nonce,leaseMs}
//   /poll    {instanceId,nonce,turnId,idle,editorEmpty,state,...} -> {messageId:null} 或 {messageId,text,ticket,expiresAtMs}
//   /ack     {instanceId,nonce,messageId,ticket,outcome,reason?} -> {ok:true}
const TEXT = '继续\n把 "引号" 和 /斜杠 当普通文字';
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function replyService(t) {
  const home = mkdtempSync(join(tmpdir(), 'inkfinch-pi-reply-'));
  const old = process.env.HOME;
  process.env.HOME = home;
  const dir = join(home, '.agentdesk', 'reply');
  mkdirSync(dir, {recursive: true, mode: 0o700});
  const file = join(home, '.agentdesk/pi', process.pid + '.json');
  let server;
  t.after(async () => {
    process.env.HOME = old;
    if (server) await new Promise(resolve => server.close(resolve));
    rmSync(home, {recursive:true, force:true});
  });
  const state = {
    calls: [], sent: [], handlers: {},
    idle: true, pending: false, editor: '', sessionId: 'one',
    queue: null,                 // 让下一次 /poll 返回这条消息：{messageId,text,ticket}
    registerStatus: [200, {instanceId: 'ins-1', nonce: 'nonce-1', leaseMs: 30000}],
    pollStatus: null,            // 设成 [404, {...}] 或 [409, {...}] 可模拟服务重启或歧义。
    ctx: null,
  };
  const emit = (name, event = {}) => state.handlers[name]?.(event, state.ctx);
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
  const pi = {on(type, fn) { state.handlers[type] = fn; }, sendUserMessage: text => state.sent.push(text)};
  inkfinch(pi);
  state.ctx = {mode: 'tui', isIdle: () => state.idle, hasPendingMessages: () => state.pending,
    ui: {getEditorText: () => state.editor}, sessionManager: {
      getSessionId: () => state.sessionId, getSessionFile: () => undefined, getBranch: () => []}};
  return {state, emit, file, home,
    read: () => JSON.parse(readFileSync(file, 'utf8')),
    // 等到谓词成立或超时。轮询间隔是 1 秒。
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

test('投递：登记后领取消息，用 sendUserMessage 发原话，三项证据到齐才确认', async t => {
  const svc = await replyService(t);
  svc.emit('session_start');
  await svc.until(() => svc.only('/poll').length > 0);
  assert.deepEqual(svc.only('/register')[0].body, {
    tool: 'pi', sessionId: 'one', turnId: svc.read().turnId, idle: true, editorEmpty: true,
  });
  assert.equal(svc.only('/poll')[0].body.state, 'idle');
  svc.state.queue = {messageId: 'm-1', text: TEXT, ticket: 'ticket-1'};
  await svc.until(() => svc.state.sent.length === 1);
  assert.deepEqual(svc.state.sent, [TEXT]);
  // 消息已发出，但宿主还没有开始回合：不报送达。
  assert.deepEqual(svc.only('/ack'), []);
  // input 事件证明这段文字确实由本扩展派发。interactive 来源不算。
  await svc.emit('input', {text: TEXT, source: 'interactive'});
  assert.deepEqual(svc.only('/ack'), []);
  await svc.emit('input', {text: TEXT, source: 'extension'});
  await svc.emit('before_agent_start', {messageType: 'user', prompt: TEXT});
  await svc.emit('message_end', {message: {role: 'user', content: [{type: 'text', text: TEXT}]}});
  await svc.until(() => svc.only('/ack').length > 0);
  assert.deepEqual(svc.only('/ack').map(c => [c.body.messageId, c.body.ticket, c.body.outcome]), [['m-1', 'ticket-1', 'confirmed']]);
  // 登记文件照常工作，且不含消息正文。
  assert.ok(!readFileSync(svc.file, 'utf8').includes('引号'));
  svc.emit('session_shutdown');
});

test('忙、有排队消息、编辑框有字或在等用户输入时不发送；服务端此时仍交出消息的话，领取后立即退回', async t => {
  const svc = await replyService(t);
  svc.emit('session_start');
  await svc.until(() => svc.only('/poll').length > 0);
  for (const change of [{idle: false}, {pending: true}, {editor: '草稿'}]) {
    Object.assign(svc.state, {idle: true, pending: false, editor: ''}, change);
    svc.state.queue = {messageId: 'm-' + Object.keys(change)[0], text: TEXT, ticket: 't'};
    await svc.until(() => svc.state.queue === null);
  }
  // 等待输入：扩展弹出了选择框，此时 state 应为 waiting 并带上类型。
  svc.state.handlers['ui_prompt_start']?.({kind: 'confirm'}, svc.state.ctx);
  const before = svc.only('/poll').length;
  await svc.until(() => svc.only('/poll').length > before);
  assert.equal(svc.only('/poll').at(-1).body.state, 'waiting');
  assert.equal(svc.only('/poll').at(-1).body.kind, 'approval');
  svc.state.queue = {messageId: 'm-w', text: TEXT, ticket: 't'};
  await svc.until(() => svc.state.queue === null);
  svc.state.handlers['ui_prompt_end']?.({}, svc.state.ctx);
  assert.deepEqual(svc.state.sent, []);
  // 服务端正常情况下不会在忙的时候交出消息；万一交出，也必须原样退回且说明原因。
  assert.deepEqual(svc.only('/ack').map(c => [c.body.messageId, c.body.outcome, c.body.reason]), [
    ['m-idle', 'rejected', '领取后会话状态已变化'],
    ['m-pending', 'rejected', '领取后会话状态已变化'],
    ['m-editor', 'rejected', '领取后会话状态已变化'],
    ['m-w', 'rejected', '领取后会话状态已变化'],
  ]);
  svc.emit('session_shutdown');
});

test('别的扩展拦截或改写了输入：不确认', async t => {
  const svc = await replyService(t);
  svc.emit('session_start');
  await svc.until(() => svc.only('/poll').length > 0);
  svc.state.queue = {messageId: 'm-1', text: TEXT, ticket: 'ticket-1'};
  await svc.until(() => svc.state.sent.length === 1);
  // 另一个扩展改了输入：before_agent_start 看到的不是原文。
  await svc.emit('input', {text: TEXT, source: 'extension'});
  await svc.emit('before_agent_start', {messageType: 'user', prompt: '改写后的文字'});
  assert.deepEqual(svc.only('/ack'), []);
  svc.emit('session_shutdown');
});

test('服务返回 404 或 409：丢弃实例，下一轮重新登记', async t => {
  const svc = await replyService(t);
  svc.emit('session_start');
  await svc.until(() => svc.only('/poll').length > 0);
  svc.state.pollStatus = [404, {detail: '实例未登记或已失效，请重新登记'}];
  await svc.until(() => svc.only('/register').length === 2);
  svc.state.pollStatus = null;
  await svc.until(() => svc.only('/poll').length > 1);
  assert.equal(svc.only('/poll').at(-1).body.instanceId, 'ins-1');
  svc.emit('session_shutdown');
});

test('服务没有运行时保持安静，登记文件照常工作', async t => {
  const home = mkdtempSync(join(tmpdir(), 'inkfinch-pi-'));
  const old = process.env.HOME;
  process.env.HOME = home;
  t.after(() => { process.env.HOME = old; rmSync(home, {recursive:true, force:true}); });
  const handlers = {}, sent = [];
  inkfinch({on(type, fn) { handlers[type] = fn; }, sendUserMessage: text => sent.push(text)});
  const ctx = {mode: 'tui', isIdle: () => true, hasPendingMessages: () => false, ui: {getEditorText: () => ''},
    sessionManager: {getSessionId: () => 'one', getSessionFile: () => undefined, getBranch: () => []}};
  handlers.session_start({}, ctx);
  await sleep(1200);
  assert.equal(JSON.parse(readFileSync(join(home, '.agentdesk/pi', process.pid + '.json'), 'utf8')).sessionId, 'one');
  assert.deepEqual(sent, []);
  handlers.session_shutdown({}, ctx);
});

test('登记冲突 409：等旧实例的租约过期后才重新登记', async t => {
  const svc = await replyService(t);
  svc.state.registerStatus = [409, {detail: 'session_ambiguous'}];
  svc.emit('session_start');
  await svc.until(() => svc.only('/register').length === 1);
  await sleep(1300);
  assert.equal(svc.only('/register').length, 1);
  assert.deepEqual(svc.state.sent, []);
  svc.emit('session_shutdown');
});
