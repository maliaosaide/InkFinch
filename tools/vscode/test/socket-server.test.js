const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const Module = require('node:module');
const { createTerminal, createVscode, tempBase } = require('./stub-vscode');
const { createTerminalFocus } = require('../terminal-focus');

// 每个测试窗口都用自己的临时目录，绝不碰真实的 ~/.agentdesk。
function openWindow(t, options = {}, deps = {}) {
  const base = tempBase();
  t.after(() => fs.rmSync(base, { recursive: true, force: true }));
  const vscode = createVscode(options);
  const subscriptions = [];
  const focus = createTerminalFocus(vscode, { socketDir: path.join(base, 'vscode'), ...deps });
  focus.activate({ subscriptions });
  t.after(() => focus.deactivate());
  return { vscode, focus, subscriptions, terminals: vscode.window.terminals };
}

// 与 server/app/terminal_focus.py 相同的收发方式：发一行，读到连接关闭。
function ask(socketPath, request = '{"pids":[100]}\n') {
  return new Promise((resolve, reject) => {
    const socket = net.connect(socketPath);
    let received = '';
    socket.setTimeout(5000, () => { socket.destroy(); reject(new Error('client timed out')); });
    socket.on('connect', () => socket.write(request));
    socket.on('data', (chunk) => { received += chunk; });
    socket.on('error', reject);
    socket.on('end', () => { socket.setTimeout(0); resolve(received); });
  });
}

test('a local window answers one JSON line per connection over a private unix socket', async (t) => {
  const base = tempBase();
  t.after(() => fs.rmSync(base, { recursive: true, force: true }));
  const dir = path.join(base, '.agentdesk', 'vscode');
  const { focus, subscriptions, terminals } = openWindow(t, { windowId: 3 }, { socketDir: dir });
  const shell = createTerminal(100);
  terminals.push(shell);
  const { socketPath } = focus;

  assert.equal(subscriptions.length, 1);   // 注册了 UriHandler
  assert.equal(path.dirname(socketPath), dir);
  assert.match(path.basename(socketPath), new RegExp(`^${process.pid}-[0-9a-f]{16}\\.sock$`));
  assert.equal(fs.statSync(dir).mode & 0o777, 0o700);
  assert.ok(fs.lstatSync(socketPath).isSocket());

  const line = await ask(socketPath);
  assert.equal(line, `${JSON.stringify(JSON.parse(line))}\n`);   // 恰好一行，以换行结束
  const first = JSON.parse(line);
  assert.match(first.uri, /^vscode:\/\/inkfinch\.terminal-focus\/focus\/[0-9a-f]{32}\?windowId=3$/);
  assert.equal(first.pid, 100);
  assert.notEqual(JSON.parse(await ask(socketPath)).uri, first.uri);   // 每次请求各自的 nonce
  assert.equal(await ask(socketPath, '{"pids":[7]}\n'), '{}\n');

  const twice = await ask(socketPath, '{"pids":[100]}\n{"pids":[7]}\n');
  assert.equal(twice.split('\n').length, 2);                          // 一条连接只回答第一行
  assert.equal(JSON.parse(twice).pid, 100);
  assert.deepEqual(shell.calls, []);                                  // 请求不会显示终端
});

test('oversized, unterminated and idle connections get {} and are closed', async (t) => {
  const { focus, terminals } = openWindow(t);
  const { socketPath } = focus;
  terminals.push(createTerminal(100));
  assert.equal(await ask(socketPath, `${'x'.repeat(5000)}\n`), '{}\n');   // 超过 4096 字节
  assert.equal(await ask(socketPath, `{"pids":[${'7,'.repeat(2100)}7]}\n`), '{}\n');
  assert.equal(await ask(socketPath, '{"pids":[100]}'), '{}\n');          // 没有换行，等到超时
  assert.equal(await ask(socketPath, ''), '{}\n');                       // 什么都不发，等到超时

  const line = `{"pids":[100]${' '.repeat(4096 - 14)}}`;                 // 恰好 4096 字节仍然处理
  assert.equal(Buffer.byteLength(line), 4096);
  assert.equal(JSON.parse(await ask(socketPath, `${line}\n`)).pid, 100);
});

test('a request not answered before the deadline gets {}', async (t) => {
  const { focus, terminals } = openWindow(t, { asExternalUri: () => new Promise(() => {}) });
  terminals.push(createTerminal(100));
  assert.equal(await ask(focus.socketPath), '{}\n');
});

test('a client that hangs up early cannot break later requests', async (t) => {
  let calls = 0;
  const { focus, terminals } = openWindow(t, {
    asExternalUri: (uri) => (++calls === 1 ? new Promise(() => {}) : Promise.resolve(uri.with({ query: 'windowId=1' }))),
  });
  terminals.push(createTerminal(100));
  await new Promise((resolve) => {
    const socket = net.connect(focus.socketPath, () => {
      socket.write('{"pids":[100]}\n');
      socket.destroy();
    });
    socket.on('close', resolve);
  });
  assert.equal(JSON.parse(await ask(focus.socketPath)).pid, 100);
});

test('only its own socket file is removed', async (t) => {
  const base = tempBase();
  t.after(() => fs.rmSync(base, { recursive: true, force: true }));
  const dir = path.join(base, 'vscode');
  fs.mkdirSync(dir, { recursive: true });
  const foreignPath = path.join(dir, '999999-deadbeefdeadbeef.sock');
  const foreign = net.createServer((socket) => socket.end('{"other":"window"}\n'));   // 另一个窗口的套接字
  await new Promise((resolve) => foreign.listen(foreignPath, resolve));
  t.after(() => foreign.close());

  const { focus } = openWindow(t, {}, { socketDir: dir });
  const own = focus.socketPath;
  assert.notEqual(own, foreignPath);
  assert.equal(fs.readdirSync(dir).length, 2);
  focus.deactivate();
  focus.deactivate();                                          // 重复 deactivate 无害
  assert.equal(fs.existsSync(own), false);
  assert.equal(await ask(foreignPath), '{"other":"window"}\n');   // 别人的套接字原样保留
});

test('a symlinked socket directory is refused and a loose one is tightened', (t) => {
  const base = tempBase();
  t.after(() => fs.rmSync(base, { recursive: true, force: true }));
  const real = path.join(base, 'real');
  fs.mkdirSync(real);
  const link = path.join(base, 'link');
  fs.symlinkSync(real, link);
  const errors = t.mock.method(console, 'error', () => {});

  const refused = openWindow(t, {}, { socketDir: link });
  assert.equal(refused.focus.socketPath, null);
  assert.deepEqual(fs.readdirSync(real), []);
  assert.equal(errors.mock.callCount(), 1);

  const loose = path.join(base, 'loose');
  fs.mkdirSync(loose, { mode: 0o755 });
  openWindow(t, {}, { socketDir: loose });
  assert.equal(fs.statSync(loose).mode & 0o777, 0o700);
});

test('extension.js activates and deactivates a focus instance under ~/.agentdesk/vscode', async (t) => {
  const base = tempBase();
  const vscode = createVscode({ windowId: 1 });
  const previous = { home: process.env.HOME, load: Module._load };
  process.env.HOME = base;
  Module._load = function (request, parent, isMain) {
    return request === 'vscode' ? vscode : previous.load.call(this, request, parent, isMain);
  };
  t.after(() => {
    process.env.HOME = previous.home;
    Module._load = previous.load;
    fs.rmSync(base, { recursive: true, force: true });
  });

  const entry = require.resolve('../extension.js');
  delete require.cache[entry];
  const extension = require(entry);
  assert.deepEqual(Object.keys(extension).sort(), ['activate', 'deactivate']);
  const subscriptions = [];
  extension.activate({ subscriptions });

  const dir = path.join(base, '.agentdesk', 'vscode');
  const socketPath = path.join(dir, fs.readdirSync(dir)[0]);
  vscode.window.terminals.push(createTerminal(100));
  assert.equal(JSON.parse(await ask(socketPath)).pid, 100);
  extension.deactivate();
  assert.equal(fs.existsSync(socketPath), false);
});
