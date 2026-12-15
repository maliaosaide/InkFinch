// 嵌入 Mac 控制台的只读看板端到端：用真实打包脚本生成 file:// 页面，装进 sandbox="allow-scripts" 的 iframe，
// 由父页面通过 postMessage 喂快照。只用合成会话行，不连真实服务，不运行 App 构建。浏览器依赖缺失时整组跳过。
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const os = require('node:os');
const {pathToFileURL} = require('node:url');
const {execFileSync} = require('node:child_process');

let pw = null;
try {
  pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
} catch {
  try { pw = require('playwright-core'); } catch { /* 下方按无浏览器处理 */ }
}
const CHROME = process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const SKIP = !pw || !fs.existsSync(CHROME);

const ROOT = path.join(__dirname, '..', '..');
const WEB = path.join(ROOT, 'server', 'web');
const PACKAGER = path.join(ROOT, 'scripts', 'package-board.py');
const ASSETS = ['index.html', 'app.css', 'board.js', 'reply.js', 'inkfinch.svg'];

const packageBoard = (source, dest) =>
  execFileSync('/usr/bin/python3', ['-I', '-B', PACKAGER, source, dest], {encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe']});

// 父页面沿用控制台正式页面的 CSP（父页面自己不能联网、内联脚本被禁），看板消息桥放在外部脚本里。
const HOST_HTML = `<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self' file:; style-src 'self' file:; img-src 'self' file: data:; connect-src 'none'; frame-src 'self' file:; object-src 'none'">
<title>host</title></head>
<body><iframe id="board-frame" sandbox="allow-scripts" src="board/index.html" title="看板" width="900" height="600"></iframe>
<script src="host.js"></script></body></html>
`;
const HOST_JS = `window.__received = [];
window.addEventListener('message', event => {
  if (event.source === document.getElementById('board-frame').contentWindow) window.__received.push(event.data);
});
window.__post = message => document.getElementById('board-frame').contentWindow.postMessage(message, '*');
`;

// 一个已就绪的嵌入看板：返回向 iframe 发消息、读父页面收到的消息、以及直接查 iframe 内部的快捷方式。
async function embedded(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'inkfinch-board-'));
  packageBoard(WEB, path.join(dir, 'console', 'board'));
  fs.writeFileSync(path.join(dir, 'console', 'index.html'), HOST_HTML);
  fs.writeFileSync(path.join(dir, 'console', 'host.js'), HOST_JS);
  const browser = await pw.chromium.launch({executablePath: CHROME, headless: true});
  t.after(async () => { await browser.close(); fs.rmSync(dir, {recursive: true, force: true}); });
  const page = await browser.newPage({viewport: {width: 1000, height: 700}});
  page.setDefaultTimeout(4000);
  const errors = [], requests = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('request', r => requests.push(r.url()));
  // 任何框架里的 fetch 都计数：嵌入模式一次都不该发生。父窗口发来的消息也计数：它在 board.js 之前注册，
  // 计数到位时看板自己的监听已经处理完这条消息，post() 以此等待，不靠猜延时。
  await page.addInitScript(() => {
    window.__fetches = 0;
    window.__inbox = 0;
    const original = window.fetch;
    window.fetch = (...args) => { window.__fetches++; return original(...args); };
    window.addEventListener('message', event => { if (event.source === window.parent) window.__inbox++; });
  });
  await page.goto(pathToFileURL(path.join(dir, 'console', 'index.html')).href);
  await page.waitForFunction(() => window.__received.some(m => m.type === 'boardReady'));
  const frame = page.frames().find(f => f !== page.mainFrame());
  let seq = 0;
  const post = async message => {
    await page.evaluate(m => window.__post(m), message);
    await frame.waitForFunction(n => window.__inbox >= n, ++seq, {polling: 20});
  };
  const received = () => page.evaluate(() => window.__received);
  const head = () => frame.evaluate(() => document.getElementById('head').textContent);
  const detail = () => frame.evaluate(() => {
    const el = document.getElementById('detail');
    return {title: el.querySelector('h1')?.textContent, top: el.scrollTop, text: el.textContent, html: el.innerHTML};
  });
  return {dir, page, frame, post, received, head, detail, errors, requests};
}

const row = extra => ({kind: 'PI', tty: '', cwd: '~/synthetic', state: 'idle', err: '', hint: '', snippet: '',
  detailFmt: 'md', ...extra});
const LONG = marker => Array.from({length: 80}, (_, i) => `第 ${i} 段 **${marker}** ${'填充'.repeat(8)}`).join('\n\n');

test('embedded board: the packaged file:// page loads without network and reports readiness to the parent', {skip: SKIP}, async t => {
  const b = await embedded(t);
  // 打包副本自足：样式、脚本、图标都在页面里；网页版源文件保持 /static/ 不变。
  const page = fs.readFileSync(path.join(b.dir, 'console', 'board', 'index.html'), 'utf8');
  assert.doesNotMatch(page, /\/static\//);
  assert.match(fs.readFileSync(path.join(WEB, 'index.html'), 'utf8'), /\/static\/app\.css/);
  const inside = await b.frame.evaluate(() => ({
    embedded: EMBEDDED, native: Reply.native, receive: typeof window.inkfinchReceive,
    fetches: window.__fetches, head: document.getElementById('head').textContent,
    dock: document.getElementById('dock').innerHTML, set: document.getElementById('set').getAttribute('href'),
    layout: getComputedStyle(document.getElementById('app')).display,
    scripts: [...document.scripts].map(s => s.src), sheets: document.styleSheets.length,
    icon: document.querySelector('#list img').naturalWidth > 0,
  }));
  assert.deepEqual(await b.received(), [{type: 'boardReady'}]);
  assert.deepEqual(inside, {embedded: true, native: false, receive: 'undefined', fetches: 0, head: '加载中…',
    dock: '', set: '#', layout: 'flex', scripts: ['', ''], sheets: 1, icon: true});
  // 只加载了控制台目录里的三个文件：没有兄弟资源、没有 http(s)、没有轮询接口、没有设置页。
  const prefix = pathToFileURL(path.join(b.dir, 'console') + path.sep).href;
  assert.deepEqual(b.requests.map(u => u.slice(prefix.length)).sort(), ['board/index.html', 'host.js', 'index.html']);
  assert.deepEqual(b.errors, []);
});

test('embedded board: snapshots drive the list, selection, reading position, previous reply and connection state', {skip: SKIP}, async t => {
  const b = await embedded(t);
  const rows = [
    row({id: 'a', title: '甲', detail: LONG('旧正文')}),
    row({id: 'b', title: '乙', detail: '乙的正文'}),
    row({id: 'c', kind: 'CC', title: '丙', detail: '丙的旧回复'}),
  ];
  await b.post({type: 'snapshot', rows});
  assert.equal(await b.head(), '0 在跑 · 3 等你');
  assert.deepEqual(await b.frame.locator('#items .item').evaluateAll(els => els.map(e => e.className)), ['item sel', 'item', 'item']);
  assert.equal((await b.detail()).title, '甲');
  assert.equal(await b.frame.locator('#detail .snippet.md strong').first().textContent(), '旧正文');

  // 每个会话记住自己的阅读位置；读到一半时新快照不替换正文，回到顶部才换。
  await b.frame.evaluate(() => { document.getElementById('detail').scrollTop = 300; });
  assert.equal((await b.detail()).top, 300);
  await b.frame.locator('[data-row="b"]').click();
  await b.frame.locator('[data-row="b"].sel').waitFor();
  assert.equal((await b.detail()).title, '乙');
  assert.equal((await b.detail()).top, 0);
  await b.frame.getByRole('button', {name: /甲/}).press('Enter');
  await b.frame.locator('[data-row="a"].sel').waitFor();
  assert.equal((await b.detail()).top, 300);
  rows[0].detail = LONG('新正文');
  await b.post({type: 'snapshot', rows});
  assert.equal(await b.frame.locator('#detail .snippet.md strong').first().textContent(), '旧正文');
  assert.equal((await b.detail()).top, 300);
  await b.frame.evaluate(() => { document.getElementById('detail').scrollTop = 0; });
  await b.frame.waitForFunction(() => document.querySelector('#detail .snippet.md strong')?.textContent === '新正文');

  // 相同快照不写 DOM。
  await b.frame.evaluate(() => {
    window.__writes = [];
    new MutationObserver(list => window.__writes.push(...list)).observe(document.getElementById('app'),
      {subtree: true, childList: true, attributes: true, characterData: true});
  });
  await b.post({type: 'snapshot', rows});
  assert.deepEqual(await b.frame.evaluate(() => window.__writes), []);

  // 新回合运行期间继续显示上一回合的回复；CC 的终端 ID 会复用，不信旧回复。
  await b.post({type: 'snapshot', rows: [
    row({id: 'a', title: '甲', state: 'running', progress: {phase: '正在生成'}}),
    row({id: 'b', title: '乙', detail: '乙的正文'}),
    row({id: 'c', kind: 'CC', title: '丙', state: 'running', progress: {phase: '正在生成'}}),
  ]});
  assert.equal(await b.head(), '2 在跑 · 1 等你');
  let view = await b.detail();
  assert.match(view.text, /上次回复/);
  assert.match(view.text, /新正文/);
  assert.match(view.text, /正在生成/);
  await b.frame.locator('[data-row="c"]').click();
  view = await b.detail();
  assert.doesNotMatch(view.text, /丙的旧回复|上次回复/);

  // 连接状态按父窗口给的文字显示；下一份快照或恢复在线后回到摘要。
  await b.post({type: 'connection', online: false, message: '后台服务已停止'});
  assert.equal(await b.head(), '后台服务已停止');
  await b.post({type: 'connection', online: false, message: null});
  assert.match(await b.head(), /离线/);
  await b.post({type: 'snapshot', rows});
  assert.equal(await b.head(), '0 在跑 · 3 等你');
  await b.post({type: 'connection', online: true});
  assert.equal(await b.head(), '0 在跑 · 3 等你');
  assert.equal((await b.detail()).title, '丙');

  // 全程没有轮询、没有原生桥消息：父页面只收到过 boardReady。
  assert.equal(await b.frame.evaluate(() => window.__fetches), 0);
  assert.deepEqual(await b.received(), [{type: 'boardReady'}]);
  assert.equal(await b.frame.locator('#dock [data-action]').count(), 0);
  assert.deepEqual(b.errors, []);
});

test('embedded board: the settings link routes to the parent without navigating; foreign messages are ignored', {skip: SKIP}, async t => {
  const b = await embedded(t);
  const rows = [row({id: 'a', title: '甲', detail: '甲的正文'})];
  await b.post({type: 'snapshot', rows});
  const url = b.frame.url();
  await b.frame.evaluate(() => { window.__marker = 1; });
  await b.frame.locator('#set').click();
  await b.page.waitForFunction(() => window.__received.some(m => m.type === 'boardSettings'));
  assert.deepEqual(await b.received(), [{type: 'boardReady'}, {type: 'boardSettings'}]);
  assert.equal(b.frame.url(), url);
  assert.equal(await b.frame.evaluate(() => window.__marker), 1);
  assert.equal(b.page.url(), b.page.url().split('#')[0]);

  // 不是父窗口发的、不是约定类型的消息一律不碰界面。
  await b.frame.evaluate(() => window.postMessage({type: 'connection', online: false, message: '伪造'}, '*'));
  await b.post({type: 'connection', online: false, message: '<b>只作文本</b>', extra: 1});
  assert.equal(await b.head(), '<b>只作文本</b>');
  assert.equal(await b.frame.locator('#head b').count(), 0);
  await b.post({type: 'receipt', messageId: 'x', status: 'confirmed'});
  await b.post('not an object');
  await b.post({type: 'snapshot', rows: 'nope'});
  await b.post({type: 'select', rowId: 'a'});
  await b.frame.waitForTimeout(100);
  assert.equal(await b.head(), '<b>只作文本</b>');
  assert.equal((await b.detail()).title, '甲');
  assert.equal(await b.frame.evaluate(() => window.__fetches), 0);
  assert.deepEqual(b.errors, []);
});

test('package-board: inlines the board assets into one page, leaves /static/ in the source, and fails loudly on broken input', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'inkfinch-pack-'));
  try {
    const dest = path.join(dir, 'console', 'board');
    packageBoard(WEB, dest);
    assert.deepEqual(fs.readdirSync(dest), ['index.html']);
    const page = fs.readFileSync(path.join(dest, 'index.html'), 'utf8');
    assert.doesNotMatch(page, /\/static\//);
    for (const ref of page.match(/(?:src|href)="([^"]+)"/g).map(s => s.slice(s.indexOf('"') + 1, -1))) {
      assert.match(ref, /^(data:image\/svg\+xml;base64,|#)/, ref);
    }
    for (const name of ASSETS.slice(1, 4)) {
      assert.ok(page.includes(fs.readFileSync(path.join(WEB, name), 'utf8')), name);
    }
    assert.match(fs.readFileSync(path.join(WEB, 'index.html'), 'utf8'), /\/static\/app\.css/);

    const copyWeb = name => {
      const target = path.join(dir, name);
      fs.mkdirSync(target);
      for (const asset of ASSETS) fs.copyFileSync(path.join(WEB, asset), path.join(target, asset));
      return target;
    };
    // 目标目录已存在、源目录缺文件、改写后仍引用包外、未知资源类型、脚本含 </script>：非零退出并说明原因。
    assert.throws(() => packageBoard(WEB, dest), /目标目录已存在/);
    const partial = copyWeb('partial');
    fs.rmSync(path.join(partial, 'reply.js'));
    assert.throws(() => packageBoard(partial, path.join(dir, 'out1')), /缺少看板资源：reply\.js/);
    const odd = copyWeb('odd');
    fs.writeFileSync(path.join(odd, 'index.html'), '<script src=\'/static/board.js\'></script>');
    assert.throws(() => packageBoard(odd, path.join(dir, 'out2')), /看板页面仍引用包外资源/);
    const font = copyWeb('font');
    fs.writeFileSync(path.join(font, 'index.html'), '<img src="/static/font.woff2">');
    assert.throws(() => packageBoard(font, path.join(dir, 'out3')), /不认识看板资源类型：font\.woff2/);
    const closed = copyWeb('closed');
    fs.appendFileSync(path.join(closed, 'reply.js'), '\n// </script>\n');
    assert.throws(() => packageBoard(closed, path.join(dir, 'out4')), /不能内联/);
  } finally {
    fs.rmSync(dir, {recursive: true, force: true});
  }
});
