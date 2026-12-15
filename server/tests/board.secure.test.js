// 安全原生模式端到端：假 WebView 桥 + 真浏览器，验证从 ready 到回执的完整链路。
// 只用合成会话行，不连真实设备或 Mac。浏览器依赖缺失时整组跳过。
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const http = require('node:http');

let pw = null;
try {
  pw = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
} catch {
  try { pw = require('playwright-core'); } catch { /* 下方按无浏览器处理 */ }
}
const CHROME = process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const SKIP = !pw || !fs.existsSync(CHROME);

const WEB = path.join(__dirname, '..', 'web');
const MIME = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml'};

function serve() {
  return new Promise(resolve => {
    const server = http.createServer((req, res) => {
      const file = req.url.split('?')[0] === '/' ? '/index.html' : req.url.split('?')[0];
      const p = path.join(WEB, file.replace('/static/', ''));
      if (!p.startsWith(WEB) || !fs.existsSync(p)) { res.writeHead(404); res.end(); return; }
      res.writeHead(200, {'content-type': MIME[path.extname(p)] || 'text/plain', 'cache-control': 'no-store'});
      res.end(fs.readFileSync(p));
    });
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

const CONVERSATION = 'a'.repeat(32);
const REF = 'ref_' + 'b'.repeat(32);
const row = extra => ({
  id: 'row-1', kind: 'CC', title: 'InkFinch', tty: 'ttys004', cwd: '~/synthetic',
  state: 'idle', err: '', detail: '已连接的正文', detailFmt: 'md', snippet: '', hint: '',
  conversationKey: CONVERSATION, turnRevision: 'turn-1',
  reply: {canRecord: true, canSend: true, replyRef: REF}, ...extra,
});

// 一个已启动的看板：假桥记录页面发出的每条消息，并提供收发与点击的快捷方式。
async function board(t) {
  const server = await serve();
  const browser = await pw.chromium.launch({executablePath: CHROME, headless: true});
  const page = await browser.newPage({viewport: {width: 824, height: 360}, hasTouch: true});
  t.after(async () => { await browser.close(); server.close(); });
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await page.addInitScript(() => {
    window.__messages = [];
    window.InkFinchNative = {postMessage(text) { window.__messages.push(JSON.parse(text)); }};
  });
  await page.goto('http://127.0.0.1:' + server.address().port + '/');
  await page.waitForFunction(() => window.__messages.length > 0);
  const receive = message => page.evaluate(m => window.inkfinchReceive(m), message);
  const posts = type => page.evaluate(t => window.__messages.filter(m => m.type === t), type);
  const click = action => page.evaluate(a => document.querySelector('#dock [data-action=' + a + ']').click(), action);
  const open = id => page.evaluate(id => window.openSession(id), id);
  const view = () => page.evaluate(() => {
    const job = Reply.jobFor(data.find(x => x.id === sel));
    const editor = document.getElementById('reply-editor');
    return {phase: job.phase,
      actions: [...document.querySelectorAll('#dock [data-action]')].map(c => c.dataset.action + (c.disabled ? ':off' : '')),
      text: editor ? editor.value : null, readonly: editor ? editor.readOnly : null,
      status: (document.querySelector('#detail .status-slot') || {}).textContent};
  });
  // 录一段并转写成草稿：返回这次录音的 start 消息。
  const record = async text => {
    await click('record');
    const start = (await posts('start')).pop();
    await receive({type: 'recording', captureId: start.captureId});
    await click('stop');
    await receive({type: 'transcribing', captureId: start.captureId});
    await receive({type: 'transcript', captureId: start.captureId, text});
  };
  return {page, errors, receive, posts, click, open, view, record};
}

test('secure board: ready, select, record, transcript, edit, send, receipt', {skip: SKIP}, async t => {
  const b = await board(t);
  assert.deepEqual(await b.page.evaluate(() => window.__messages), [{type: 'ready'}]);

  await b.receive({type: 'snapshot', revision: 1, provider: 'qwen', rows: [row()]});
  await b.open('row-1');
  assert.ok(await b.page.evaluate(() => window.__messages.some(m => m.type === 'select' && m.rowId === 'row-1')));
  assert.ok(await b.page.locator('#detail .snippet.md').innerText());
  assert.deepEqual((await b.view()).actions, ['record']);

  // 点麦克风：先 starting，原生确认 recording 后才显示录音条。
  await b.click('record');
  const start = (await b.posts('start'))[0];
  assert.equal(start.rowId, 'row-1');
  assert.equal(start.conversationKey, CONVERSATION);
  assert.equal(start.replyRef, REF);
  assert.equal(start.turnRevision, 'turn-1');
  assert.match(start.captureId, /^[0-9a-f-]{36}$/);
  assert.deepEqual((await b.view()).actions, ['cancel']);
  assert.equal(await b.page.getByText('录音中').count(), 0);

  await b.receive({type: 'recording', captureId: start.captureId});
  assert.deepEqual((await b.view()).actions, ['cancel', 'stop']);
  assert.ok(await b.page.getByText('录音中').isVisible());
  assert.equal(await b.page.evaluate(() => document.activeElement.id), '');
  // 录音条是静态的：没有计时器驱动的文字变化。
  const strip = await b.page.locator('#dock').innerHTML();
  await b.page.waitForTimeout(150);
  assert.equal(await b.page.locator('#dock').innerHTML(), strip);

  await b.click('stop');
  assert.ok((await b.posts('stop')).some(m => m.captureId === start.captureId));
  await b.receive({type: 'transcribing', captureId: start.captureId});
  await b.receive({type: 'transcript', captureId: start.captureId, text: '帮我确认配对状态'});
  assert.equal((await b.view()).text, '帮我确认配对状态');
  assert.equal((await b.view()).readonly, false);

  // 打字不触发重建：保留焦点与光标。
  const editor = b.page.locator('#reply-editor');
  await editor.click();
  await editor.press('End');
  await editor.type('，谢谢');
  assert.equal(await editor.inputValue(), '帮我确认配对状态，谢谢');
  assert.equal(await b.page.evaluate(() => document.activeElement.id), 'reply-editor');

  // 重复快照不改 dock 结构、不丢焦点、不写 DOM。
  await b.page.evaluate(() => {
    window.__editor = document.getElementById('reply-editor');
    window.__writes = [];
    window.__observer = new MutationObserver(list => window.__writes.push(...list.map(m => m.attributeName || m.type)));
    window.__observer.observe(document.getElementById('app'), {subtree: true, childList: true, attributes: true, characterData: true});
  });
  await b.receive({type: 'snapshot', revision: 2, provider: 'qwen', rows: [row()]});
  await b.receive({type: 'snapshot', revision: 3, provider: 'qwen', rows: [row()]});
  assert.deepEqual(await b.page.evaluate(() => {
    window.__observer.disconnect();
    return window.__writes;
  }), []);
  assert.ok(await editor.evaluate(el => el === window.__editor));
  assert.equal(await b.page.evaluate(() => document.activeElement.id), 'reply-editor');
  assert.equal(await editor.inputValue(), '帮我确认配对状态，谢谢');

  await b.click('send');
  const send = (await b.posts('send'))[0];
  assert.equal(send.text, '帮我确认配对状态，谢谢');
  assert.equal(send.conversationKey, CONVERSATION);
  assert.equal(send.turnRevision, 'turn-1');
  assert.match(send.messageId, /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
  assert.equal((await b.view()).phase, 'sending');

  // accepted/claimed 只是进度，不改变界面；confirmed 后才收起并显示「已送达」。
  await b.receive({type: 'receipt', messageId: send.messageId, status: 'accepted'});
  assert.equal((await b.view()).phase, 'sending');
  await b.receive({type: 'receipt', messageId: send.messageId, status: 'claimed'});
  assert.equal((await b.view()).phase, 'sending');
  await b.receive({type: 'receipt', messageId: send.messageId, status: 'confirmed'});
  assert.equal((await b.view()).phase, 'sent');
  assert.equal(await b.page.locator('#dock').getAttribute('data-compose'), 'false');
  assert.equal(await b.page.evaluate(() => Reply.state.drafts.size), 0);
  assert.equal((await b.view()).status, '已送达');

  // 回执显示到下一条有效工作状态为止，然后恢复回复入口。
  await b.receive({type: 'snapshot', revision: 4, provider: 'qwen', rows: [row()]});
  assert.equal((await b.view()).status, '已送达');
  await b.receive({type: 'snapshot', revision: 5, provider: 'qwen', rows: [row({turnRevision: 'turn-2', state: 'running', progress: {phase: '正在生成回复'}})]});
  assert.equal((await b.view()).status, '正在生成回复');
  await b.receive({type: 'snapshot', revision: 6, provider: 'qwen', rows: [row({turnRevision: 'turn-2', outcome: 'completed'})]});
  assert.equal((await b.view()).status, '已完成');
  assert.deepEqual((await b.view()).actions, ['record']);
  assert.deepEqual(b.errors, []);
});

test('secure board: retake replaces the draft; cancelling or failing a retake restores it', {skip: SKIP}, async t => {
  const b = await board(t);
  await b.receive({type: 'snapshot', revision: 1, provider: 'qwen', rows: [row()]});
  await b.open('row-1');
  await b.record('第一版草稿');

  // 重录并取消：旧稿原样恢复。
  await b.click('record');
  const second = (await b.posts('start'))[1];
  await b.receive({type: 'recording', captureId: second.captureId});
  await b.click('cancel');
  assert.ok((await b.posts('cancel')).some(m => m.captureId === second.captureId));
  assert.equal((await b.view()).text, '第一版草稿');
  // 原生随后确认取消，不能再次改写草稿。
  await b.receive({type: 'cancelled', captureId: second.captureId});
  assert.equal((await b.view()).text, '第一版草稿');

  // 重录失败：旧稿仍在，失败提示可收起。
  await b.click('record');
  const third = (await b.posts('start'))[2];
  await b.receive({type: 'captureError', captureId: third.captureId, message: '麦克风被占用 <b>'});
  assert.equal((await b.view()).phase, 'failed');
  assert.equal(await b.page.evaluate(() => Reply.state.drafts.get(Reply.keyFor(data[0]))), '第一版草稿');
  assert.ok(await b.page.getByText('麦克风被占用 <b>').isVisible());
  assert.equal(await b.page.locator('#dock b').count(), 0);
  await b.click('cancel');
  assert.equal((await b.view()).phase, 'review');
  assert.equal((await b.view()).text, '第一版草稿');

  // 重录成功：整段替换。
  await b.click('record');
  const fourth = (await b.posts('start'))[3];
  await b.receive({type: 'recording', captureId: fourth.captureId});
  await b.click('stop');
  await b.receive({type: 'transcript', captureId: fourth.captureId, text: '第二版草稿'});
  assert.equal((await b.view()).text, '第二版草稿');
  assert.deepEqual(b.errors, []);
});

test('secure board: an old draft is never sent to a new revision or a reused row id', {skip: SKIP}, async t => {
  const b = await board(t);
  await b.receive({type: 'snapshot', revision: 1, provider: 'qwen', rows: [row()]});
  await b.open('row-1');
  await b.record('发给旧回合的草稿');

  // 同一真实会话进入新回合：草稿保留但只读，发送换成「核对目标」。
  await b.receive({type: 'snapshot', revision: 2, provider: 'qwen',
    rows: [row({turnRevision: 'turn-2', reply: {canRecord:true, canSend:true, replyRef: 'ref_' + 'c'.repeat(32)}})]});
  let view = await b.view();
  assert.equal(view.phase, 'verify');
  assert.equal(view.readonly, true);
  assert.equal(view.text, '发给旧回合的草稿');
  assert.ok(!view.actions.includes('send'));
  // 绕过按钮直接调用也不发：目标只认显式核对。
  await b.page.evaluate(() => { const r = data.find(x => x.id === sel); Reply.send(Reply.jobFor(r), r); });
  assert.equal((await b.posts('send')).length, 0);

  // 显式核对后才可发送，并且带的是核对时的回合与引用。
  await b.click('check');
  view = await b.view();
  assert.equal(view.phase, 'review');
  assert.equal(view.readonly, false);
  await b.click('send');
  const send = (await b.posts('send'))[0];
  assert.equal(send.turnRevision, 'turn-2');
  assert.equal(send.replyRef, 'ref_' + 'c'.repeat(32));
  assert.equal(send.text, '发给旧回合的草稿');

  // Claude /clear 复用行 ID：真实会话变了，旧草稿不再属于这一行，也不会出现在新会话里。
  await b.receive({type: 'receipt', messageId: send.messageId, status: 'rejected', message: '目标已变化，请重新核对后再发送'});
  await b.receive({type: 'snapshot', revision: 3, provider: 'qwen',
    rows: [row({conversationKey: 'e'.repeat(32), turnRevision: 'turn-9', title: '新会话'})]});
  view = await b.view();
  assert.equal(view.phase, 'read');
  assert.equal(view.text, null);
  assert.deepEqual(view.actions, ['record']);
  await b.page.evaluate(() => { const r = data.find(x => x.id === sel); Reply.send(Reply.jobFor(r), r); });
  assert.equal((await b.posts('send')).length, 1);

  // 回执只归它自己的消息：别的 messageId 不能把这条任务带出核对状态。
  await b.record('新会话的草稿');
  await b.receive({type: 'snapshot', revision: 4, provider: 'qwen', rows: [row({conversationKey: 'e'.repeat(32), turnRevision: 'turn-10', title: '新会话'})]});
  assert.equal((await b.view()).phase, 'verify');
  await b.receive({type: 'receipt', messageId: '00000000-0000-4000-8000-000000000000', status: 'confirmed'});
  assert.equal((await b.view()).phase, 'verify');
  assert.equal((await b.view()).text, '新会话的草稿');
  assert.deepEqual(b.errors, []);
});

test('secure board: offline blocks sending and recording; a rejected receipt keeps the draft', {skip: SKIP}, async t => {
  const b = await board(t);
  await b.receive({type: 'snapshot', revision: 1, provider: 'qwen', rows: [row()]});
  await b.open('row-1');
  await b.record('离线前的草稿');

  await b.receive({type: 'connection', online: false, message: null});
  let view = await b.view();
  assert.ok(view.actions.includes('send:off') && view.actions.includes('record:off'), JSON.stringify(view.actions));
  assert.equal(view.text, '离线前的草稿');
  await b.page.evaluate(() => { const r = data.find(x => x.id === sel); Reply.send(Reply.jobFor(r), r); });
  assert.equal((await b.posts('send')).length, 0);
  assert.ok(await b.page.getByText('已离线，连接 Mac 后再发送，草稿已保留。').isVisible());

  await b.receive({type: 'connection', online: true, message: null});
  await b.click('send');
  const send = (await b.posts('send'))[0];
  // 原生给出的原因按纯文本显示，不能当作标记执行。
  await b.receive({type: 'receipt', messageId: send.messageId, status: 'rejected', message: '<img src=x onerror="window.__xss=1">'});
  view = await b.view();
  assert.equal(view.phase, 'review');
  assert.equal(view.text, '离线前的草稿');
  assert.equal(await b.page.locator('#dock img').count(), 0);
  assert.equal(await b.page.evaluate(() => window.__xss), undefined);
  assert.ok(await b.page.getByText('<img src=x onerror="window.__xss=1">').isVisible());

  // 连接原因同样只作文本。
  await b.receive({type: 'connection', online: false, message: '<script>alert(1)</script>'});
  assert.equal(await b.page.locator('#reply-announce script').count(), 0);
  assert.equal(await b.page.locator('#reply-announce').textContent(), '<script>alert(1)</script>');
  assert.deepEqual(b.errors, []);
});

test('secure board: canRecord keeps the microphone visible when the session cannot send yet', {skip: SKIP}, async t => {
  const b = await board(t);
  const waitingDraft = row({
    reply: {canRecord: true, canSend: false, replyRef: REF, reason: '本机输入框已有草稿'},
  });
  await b.receive({type: 'snapshot', revision: 1, provider: 'qwen', rows: [waitingDraft]});
  await b.open('row-1');
  assert.deepEqual((await b.view()).actions, ['record']);

  await b.record('先录成草稿');
  const view = await b.view();
  assert.equal(view.phase, 'review');
  assert.equal(view.text, '先录成草稿');
  assert.ok(view.actions.includes('record'));
  assert.ok(view.actions.includes('send:off'));
  assert.ok(await b.page.getByText('本机输入框已有草稿，草稿已保留。').isVisible());

  await b.receive({type: 'snapshot', revision: 2, provider: 'qwen', rows: [row()]});
  assert.ok(!(await b.view()).actions.includes('send:off'));
  assert.deepEqual(b.errors, []);
});

test('secure board: an unconfirmed result can only be checked, never resent', {skip: SKIP}, async t => {
  const b = await board(t);
  await b.receive({type: 'snapshot', revision: 1, provider: 'qwen', rows: [row()]});
  await b.open('row-1');
  await b.record('结果不明的草稿');
  await b.click('send');
  const send = (await b.posts('send'))[0];

  await b.receive({type: 'receipt', messageId: send.messageId, status: 'unknown', message: '没有收到明确回执，请核对结果'});
  let view = await b.view();
  assert.equal(view.phase, 'unknown');
  assert.equal(view.readonly, true);
  assert.deepEqual(view.actions, ['fold', 'cancel', 'check']);
  await b.page.evaluate(() => { const r = data.find(x => x.id === sel); Reply.send(Reply.jobFor(r), r); });
  assert.equal((await b.posts('send')).length, 1);

  // 查询只带原 messageId，不会再次投递。重复的 unknown 回执不重复查询。
  await b.click('check');
  await b.click('check');
  await b.receive({type: 'receipt', messageId: send.messageId, status: 'unknown'});
  assert.deepEqual(await b.posts('check'), [{type: 'check', messageId: send.messageId}, {type: 'check', messageId: send.messageId}]);
  assert.equal((await b.posts('send')).length, 1);

  // 收起再展开仍是待确认，不能变成可发送的草稿。
  await b.click('fold');
  assert.deepEqual((await b.view()).actions, ['expand']);
  await b.click('expand');
  assert.equal((await b.view()).phase, 'unknown');

  // 补到可靠回执后更新；明确放弃时通知原生层清掉那条记录。
  await b.click('cancel');
  assert.equal((await b.view()).phase, 'read');
  assert.equal(await b.page.evaluate(() => Reply.state.drafts.size), 0);
  assert.deepEqual(await b.posts('discard'), [{type: 'discard', messageId: send.messageId}]);
  assert.deepEqual((await b.view()).actions, ['record']);
  assert.deepEqual(b.errors, []);
});

test('secure board: a submitted message is restored read-only after a process restart', {skip: SKIP}, async t => {
  const b = await board(t);
  const messageId = '11111111-2222-4333-8444-555555555555';
  const pending = {type: 'restorePending', rowId: 'row-1', conversationKey: CONVERSATION,
    turnRevision: 'turn-0', replyRef: 'ref_' + 'd'.repeat(32), text: '重启前已提交', messageId};

  // 快照之前、会话不符、或内存里已有草稿时都不恢复。
  await b.receive(pending);
  assert.equal(await b.page.evaluate(() => Reply.state.drafts.size), 0);
  await b.receive({type: 'snapshot', revision: 1, provider: 'qwen', rows: [row({turnRevision: 'turn-3'})]});
  await b.open('row-1');
  await b.receive({...pending, conversationKey: 'f'.repeat(32)});
  assert.equal(await b.page.evaluate(() => Reply.state.drafts.size), 0);
  await b.page.evaluate(() => { Reply.state.drafts.set(Reply.keyFor(data[0]), '正在编辑的草稿'); });
  await b.receive(pending);
  assert.equal(await b.page.evaluate(() => Reply.state.drafts.get(Reply.keyFor(data[0]))), '正在编辑的草稿');
  await b.page.evaluate(() => Reply.state.drafts.clear());

  await b.receive(pending);
  let view = await b.view();
  assert.equal(view.phase, 'unknown');
  assert.equal(view.readonly, true);
  assert.equal(view.text, '重启前已提交');
  assert.deepEqual(view.actions, ['fold', 'cancel', 'check']);
  assert.equal((await b.posts('send')).length, 0);

  // 查询用原来的 messageId，不受已经变化的回合或引用影响。
  await b.click('check');
  assert.deepEqual(await b.posts('check'), [{type: 'check', messageId}]);
  await b.receive({type: 'receipt', messageId, status: 'unknown'});
  assert.equal((await b.view()).phase, 'unknown');

  // 明确拒绝：草稿回到核对状态，确认后才带着新的 messageId 重发。
  await b.receive({type: 'receipt', messageId, status: 'rejected', message: '没有这条消息'});
  view = await b.view();
  assert.equal(view.phase, 'verify');
  assert.equal(view.readonly, true);
  assert.equal(view.text, '重启前已提交');
  await b.click('check');
  await b.click('send');
  const sends = await b.posts('send');
  assert.equal(sends.length, 1);
  assert.notEqual(sends[0].messageId, messageId);
  assert.equal(sends[0].turnRevision, 'turn-3');
  assert.equal(await b.page.evaluate(() => Reply.jobFor(data[0]).restored), false);

  // 放弃待确认的消息时通知原生层清掉记录。
  await b.receive({type: 'receipt', messageId: sends[0].messageId, status: 'unknown'});
  await b.click('cancel');
  assert.deepEqual(await b.posts('discard'), [{type: 'discard', messageId: sends[0].messageId}]);
  assert.deepEqual((await b.view()).actions, ['record']);
  assert.deepEqual(b.errors, []);
});

test('secure board: the error badge reads 错误 with expandable details and never repeats the label', {skip: SKIP}, async t => {
  const b = await board(t);
  const failed = {state: 'idle', outcome: 'failed', err: '回合失败'};
  await b.receive({type: 'snapshot', revision: 1, provider: 'qwen', rows: [
    row({id: 'generic', ...failed}),
    row({id: 'reason', ...failed, err: '模型请求超时'}),
    row({id: 'ok', outcome: 'completed'}),
  ]});
  // 左栏错误徽标与右上角统一写「错误」，右栏徽标是唯一的黑底。
  assert.deepEqual(await b.page.locator('#items .item .badge:not(.kind)').allTextContents(), ['错误', '错误', '等你']);
  assert.equal(await b.page.locator('#items .badge.err').first().evaluate(el => getComputedStyle(el).backgroundColor), 'rgba(0, 0, 0, 0)');

  await b.open('generic');
  assert.equal(await b.page.locator('#detail .status[data-kind=error] b').innerText(), '错误');
  assert.equal(await b.page.locator('#detail .status[data-kind=error]').evaluate(el => getComputedStyle(el.querySelector('b')).backgroundColor), 'rgb(0, 0, 0)');
  assert.equal(await b.page.locator('#detail').innerText().then(text => /回合失败|错误：/.test(text)), false);
  await b.page.locator('#detail button.status').click();
  assert.equal(await b.page.locator('#status-more').isVisible(), true);
  assert.equal(await b.page.locator('#status-more').innerText(), '请回到原会话查看详情');

  await b.open('reason');
  await b.page.locator('#detail button.status').click();
  assert.equal(await b.page.locator('#status-more').innerText(), '模型请求超时');

  // 错误提示在读长回复时保持可见；同一回合内不撤下，新回合后才恢复。
  await b.open('reason');
  await b.page.locator('#detail').evaluate(el => { el.scrollTop = 400; });
  assert.equal(await b.page.locator('#detail .status[data-kind=error] b').isVisible(), true);
  await b.receive({type: 'snapshot', revision: 2, provider: 'qwen', rows: [row({id: 'reason', ...failed, err: '模型请求超时', turnRevision: 'same'}), row({id: 'generic', ...failed}), row({id: 'ok'})]});
  assert.equal(await b.page.locator('#detail .status[data-kind=error] b').innerText(), '错误');
  await b.receive({type: 'snapshot', revision: 3, provider: 'qwen', rows: [row({id: 'reason', state: 'running', turnRevision: 'next', progress: {phase: '正在生成回复'}}), row({id: 'generic', ...failed}), row({id: 'ok'})]});
  assert.equal(await b.page.locator('#detail .status b').innerText(), '正在生成回复');
  // 「正在调用工具」里的尖括号只作文本。
  await b.receive({type: 'snapshot', revision: 4, provider: 'qwen', rows: [row({id: 'reason', state: 'running', turnRevision: 'next2', progress: {phase: '正在调用工具 · <script>'}}), row({id: 'ok'})]});
  assert.equal(await b.page.locator('#detail script').count(), 0);
  assert.equal(await b.page.locator('#detail .status b').innerText(), '正在调用工具 · <script>');
  assert.deepEqual(b.errors, []);
});

test('secure board: the dock stays at the right edge and resizes between 2 and 8 lines', {skip: SKIP}, async t => {
  const b = await board(t);
  await b.receive({type: 'snapshot', revision: 1, provider: 'qwen', rows: [row()]});
  await b.open('row-1');
  // 未录音时只有麦克风：白底细描边圆，触控区 48px，没有计时器。
  const mic = await b.page.locator('#dock .fab').evaluate(el => {
    const r = el.getBoundingClientRect();
    const svg = el.querySelector('svg').getBoundingClientRect();
    return {box: [r.x, r.y, r.width, r.height].map(Math.round), icon: [svg.width, svg.height].map(Math.round)};
  });
  assert.deepEqual(mic.box, [762, 300, 48, 48]);
  assert.deepEqual(mic.icon, [21, 21]);

  await b.record(Array.from({length: 9}, (_, i) => '第' + (i + 1) + '行').join('\n'));
  const lines = () => b.page.locator('#reply-editor').evaluate(el => Math.round((parseFloat(getComputedStyle(el).height) - 12) / parseFloat(getComputedStyle(el).lineHeight)));
  assert.equal(await lines(), 4);
  assert.equal(await b.page.locator('#dock').evaluate(el => Math.round(el.getBoundingClientRect().height)), 162);

  // 轻点分隔线展开到上限，再点恢复；椭圆握把只在按住时出现。
  const grip = await b.page.locator('#dock .grip').boundingBox();
  assert.equal(await b.page.locator('#dock .grip span').isVisible(), false);
  await b.page.touchscreen.tap(grip.x + grip.width * 0.2, grip.y + grip.height - 10);
  assert.equal(await lines(), 8);
  const expanded = await b.page.locator('#dock .grip').boundingBox();
  await b.page.touchscreen.tap(expanded.x + expanded.width * 0.8, expanded.y + expanded.height - 10);
  assert.equal(await lines(), 4);

  // 键盘弹出把可视高度压到 2 行；收起后回到用户选定的 4 行，编辑器节点不换。
  await b.page.evaluate(() => { window.__editor = document.getElementById('reply-editor'); });
  await b.page.setViewportSize({width: 824, height: 170});
  await b.page.waitForFunction(() => window.__editor.offsetHeight < 70);
  assert.equal(await lines(), 2);
  await b.page.setViewportSize({width: 824, height: 360});
  await b.page.waitForFunction(() => window.__editor.offsetHeight > 100);
  assert.equal(await lines(), 4);
  assert.equal(await b.page.evaluate(() => document.getElementById('reply-editor') === window.__editor), true);

  // 拖动：向上跨 3 行到 7 行；触摸取消回到拖动前的高度。
  const box = await b.page.locator('#dock .grip').boundingBox();
  const rowHeight = await b.page.locator('#reply-editor').evaluate(el => parseFloat(getComputedStyle(el).lineHeight));
  await b.page.mouse.move(box.x + box.width * 0.7, box.y + box.height - 6);
  await b.page.mouse.down();
  assert.equal(await b.page.locator('#dock .grip span').isVisible(), true);
  await b.page.mouse.move(box.x + box.width * 0.7, box.y + box.height - 6 - rowHeight * 3.2, {steps: 4});
  await b.page.mouse.up();
  assert.equal(await lines(), 7);
  assert.equal(await b.page.locator('#dock .grip span').isVisible(), false);
  assert.equal(await b.page.evaluate(() => document.getElementById('reply-editor') === window.__editor), true);
  assert.deepEqual(b.errors, []);
});
