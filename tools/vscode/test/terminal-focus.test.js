const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createTerminal, createVscode, tempBase } = require('./stub-vscode');
const { createTerminalFocus } = require('../terminal-focus');

// server/app/terminal_focus.py 只认这个格式的回调。
const CALLBACK = /^vscode:\/\/inkfinch\.terminal-focus\/focus\/[0-9a-f]{32}\?windowId=[0-9]+$/;
const nonce = (n) => n.toString(16).padStart(32, '0');
const callback = (text, windowId = 1) => `vscode://inkfinch.terminal-focus/focus/${text}?windowId=${windowId}`;

const opened = [];
test.after(() => {
  for (const { focus, base } of opened) {
    focus.deactivate();
    fs.rmSync(base, { recursive: true, force: true });
  }
});

function setup(options = {}, deps = {}) {
  let issued = 0;
  const vscode = createVscode(options);
  const base = tempBase();
  const focus = createTerminalFocus(vscode, {
    randomNonce: () => nonce(issued++), socketDir: path.join(base, 'vscode'), ...deps,
  });
  focus.activate({ subscriptions: [] });
  opened.push({ focus, base });
  // 与 VS Code 投递回调的路径一致：经过注册的 UriHandler。
  const deliver = (uri) => vscode.handler.handleUri(vscode.Uri.parse(uri));
  return { vscode, focus, deliver, terminals: vscode.window.terminals };
}

test('a pid owned by exactly one terminal gets a single-use callback for that terminal in this window', async () => {
  const { focus, deliver, terminals } = setup({ windowId: 7 });
  const shell = createTerminal(100), other = createTerminal(200);
  terminals.push(shell, other);

  const reply = await focus.answer('{"pids": [300, 100]}');
  assert.deepEqual(reply, { pid: 100, uri: callback(nonce(0), 7) });
  assert.match(reply.uri, CALLBACK);
  assert.deepEqual(shell.calls, []);   // 请求本身不触碰任何终端

  await deliver(`${reply.uri}&from=mac#top`);   // 查询串和片段不参与匹配
  await deliver(reply.uri);                     // 重放
  assert.deepEqual(shell.calls, [false]);
  assert.deepEqual(other.calls, []);
});

test('no match, ambiguous matches and malformed requests answer {}', async () => {
  const { focus, terminals } = setup();
  terminals.push(createTerminal(100), createTerminal(100));
  assert.deepEqual(await focus.answer('{"pids":[100]}'), {});        // 两个终端共用一个 PID
  terminals.length = 0;
  terminals.push(createTerminal(100), createTerminal(200));
  assert.deepEqual(await focus.answer('{"pids":[100,200]}'), {});    // 两个终端都在请求里
  for (const line of ['', '   ', 'null', '[]', '{"pid":[100]}', '{"pids":"100"}', '{"pids":[]}',
    '{"pids":[0]}', '{"pids":[-1]}', '{"pids":[1.5]}', '{"pids":["100"]}', '{"pids":[null]}',
    '{"pids":[99999999999999999]}', '{"pids":[100]}{"pids":[100]}']) {
    assert.deepEqual(await focus.answer(line), {}, JSON.stringify(line));
  }

  const reply = await focus.answer('{"pids":[100,100],"title":"ignored"}');   // 重复的 PID 不构成歧义
  assert.deepEqual(Object.keys(reply).sort(), ['pid', 'uri']);               // 不回传任何别的东西
  assert.equal(reply.pid, 100);
});

test('unknown, forged or cross-window callbacks reveal nothing', async () => {
  const mine = setup({}, { randomNonce: () => 'ab'.repeat(16) });
  const shell = createTerminal(100);
  mine.terminals.push(shell);
  const { uri } = await mine.focus.answer('{"pids":[100]}');

  for (const forged of [
    uri.replace('ab'.repeat(16), 'cd'.repeat(16)),          // 没有签发过的 nonce
    uri.replace('ab'.repeat(16), 'AB'.repeat(16)),          // 大小写不同的伪造
    uri.replace('ab'.repeat(16), 'ab'.repeat(15)),          // 长度不对
    uri.replace('?windowId', '/extra?windowId'),            // 多一段路径
    uri.replace('/focus/', '/other/'),
    uri.replace('inkfinch.terminal-focus', 'other.extension'),
    uri.replace('inkfinch.terminal-focus', ''),
  ]) {
    await mine.deliver(forged);
  }

  const otherWindow = setup({}, { randomNonce: () => 'ab'.repeat(16) });
  const theirShell = createTerminal(100);
  otherWindow.terminals.push(theirShell);
  await otherWindow.deliver(uri);                           // 另一个窗口不认识这个 nonce
  assert.deepEqual(theirShell.calls, []);

  await mine.deliver(uri);
  assert.deepEqual(shell.calls, [false]);
});

test('a closed terminal, a reused pid or a changed pid fails closed', async () => {
  const { focus, deliver, terminals } = setup();
  const first = createTerminal(100);
  terminals.push(first);
  const stale = (await focus.answer('{"pids":[100]}')).uri;

  terminals.length = 0;                       // 用户关掉了终端
  await deliver(stale);
  assert.deepEqual(first.calls, []);

  const reused = createTerminal(100);         // 新终端恰好拿到同一个 PID
  terminals.push(reused);
  await deliver(stale);
  assert.deepEqual(reused.calls, []);         // 旧票据不指向新终端

  const changed = (await focus.answer('{"pids":[100]}')).uri;
  reused.processId = Promise.resolve(101);    // 同一个终端换了进程
  await deliver(changed);
  assert.deepEqual(reused.calls, []);

  reused.processId = Promise.resolve(100);
  await deliver((await focus.answer('{"pids":[100]}')).uri);
  assert.deepEqual(reused.calls, [false]);    // 新请求可以定位新终端
});

test('each request gets its own ticket and tickets expire after 60 seconds', async () => {
  let now = 1000000;
  const { focus, deliver, terminals } = setup({}, { now: () => now });
  const shell = createTerminal(100);
  terminals.push(shell);
  const first = (await focus.answer('{"pids":[100]}')).uri;
  const second = (await focus.answer('{"pids":[100]}')).uri;
  assert.notEqual(first, second);

  now += 59999;
  await deliver(second);
  assert.deepEqual(shell.calls, [false]);

  now += 1;                                   // 第一张票据满 60 秒
  await deliver(first);
  assert.deepEqual(shell.calls, [false]);
});

test('a terminal whose pid never arrives neither blocks nor matches', async () => {
  const { focus, terminals } = setup();
  const pending = createTerminal(0, { processId: new Promise(() => {}) });
  const shell = createTerminal(100);
  terminals.push(pending, shell);

  const started = Date.now();
  assert.equal((await focus.answer('{"pids":[100]}')).pid, 100);
  assert.ok(Date.now() - started < 1500, 'answered within the request deadline');
  assert.deepEqual(await focus.answer('{"pids":[555]}'), {});
});

test('a failed asExternalUri answers {} and leaves no ticket', async () => {
  const { focus, deliver, terminals } = setup({ asExternalUri: () => Promise.reject(new Error('unavailable')) });
  const shell = createTerminal(100);
  terminals.push(shell);
  assert.deepEqual(await focus.answer('{"pids":[100]}'), {});
  await deliver(callback(nonce(0)));
  assert.deepEqual(shell.calls, []);
});

test('a remote window registers the handler but exposes no socket and reveals nothing', async () => {
  const dir = path.join(os.tmpdir(), `inkfinch-${process.pid}`);
  assert.equal(fs.existsSync(dir), false);
  const { focus, deliver, terminals } = setup({ remoteName: 'ssh-remote' }, { socketDir: dir });
  const shell = createTerminal(100);
  terminals.push(shell);
  assert.equal(focus.socketPath, null);
  assert.equal(fs.existsSync(dir), false);
  assert.deepEqual(await focus.answer('{"pids":[100]}'), {});
  await deliver(callback(nonce(0)));   // handler 已注册，但这个窗口从不签发票据
  assert.deepEqual(shell.calls, []);
});
