const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function element() {
  return {
    children: [], scrollTop: 0, classList: {add() {}},
    scrollIntoView() { this.revealed = true; },
    appendChild(child) { this.children.push(child); },
    set innerHTML(value) { this.html = value; this.children = []; },
    get innerHTML() { return this.html; },
  };
}

async function board() {
  const nodes = {};
  const document = {
    getElementById(id) { return nodes[id] ??= element(); },
    createElement: element, querySelectorAll: () => [],
  };
  const context = vm.createContext({
    document, location: {search: ''}, URLSearchParams, setInterval() {},
    AbortController, setTimeout, clearTimeout,
    fetch: async () => ({ok: true, json: async () => ({rows: []})}),
  });
  vm.runInContext(fs.readFileSync(`${__dirname}/../web/board.js`, 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  const poll = async (ids, detail = '') => {
    const rows = ids.map(id => ({id, kind: 'CC', title: 'same', tty: `ttys00${id}`, detail}));
    context.fetch = async () => ({ok: true, json: async () => ({rows})});
    await context.tick();
  };
  return {nodes, context, poll};
}

test('each session remembers its reading position and an update does not replace text mid-page', async () => {
  const {nodes, poll} = await board();
  await poll([1, 2], 'old');
  nodes.detail.scrollTop = 306;
  nodes.items.children[1].onclick();
  assert.equal(nodes.detail.scrollTop, 0);
  nodes.detail.scrollTop = 75;
  nodes.items.children[0].onclick();
  assert.equal(nodes.detail.scrollTop, 306);
  await poll([1, 2], 'new');
  assert.match(nodes.detail.innerHTML, /old/);
  nodes.detail.scrollTop = 0;
  nodes.detail.onscroll();
  assert.match(nodes.detail.innerHTML, /new/);
  nodes.items.children[1].onclick();
  assert.equal(nodes.detail.scrollTop, 75);
});

test('progress sits above the Markdown reader; raw terminal text is separate and collapsed', async () => {
  const {nodes, context} = await board();
  const row = {id: 'a', kind: 'CC', state: 'running', progress: {phase:'正在调用工具'},
    detailFmt: 'md', detail: '## 标题\n\n- **正文**\n\n```js\nlet a = 1;\n```', previousReply: true,
    snippet: '[Request interrupted by user for tool use]', pane: '<raw>\n## shell'};
  context.fetch = async () => ({ok:true, json:async()=>({rows:[row]})});
  await context.tick();
  const html = nodes.detail.innerHTML;
  assert.ok(html.indexOf('正在调用工具') < html.indexOf('上次回复'));
  assert.match(html, /<h2>标题<\/h2>.*<strong>正文<\/strong>.*<pre class="code">/s);
  assert.match(html, /<details(?![^>]* open)[^>]*>.*<summary>.*终端画面.*<\/summary>.*&lt;raw&gt;/s);
  assert.doesNotMatch(html, /interrupted|<raw>|<h2>shell/);
  nodes.detail.scrollTop = 150;
  row.detail = '### 本轮新结果';
  row.previousReply = false;
  await context.tick();
  assert.equal(nodes.detail.innerHTML, html);
  assert.equal(nodes.detail.scrollTop, 150);
  nodes.detail.scrollTop = 0;
  nodes.detail.onscroll();
  assert.match(nodes.detail.innerHTML, /<h3>本轮新结果<\/h3>/);
  assert.doesNotMatch(nodes.detail.innerHTML, /上次回复/);
  row.detail = '';
  delete row.progress;
  await context.tick();
  assert.doesNotMatch(nodes.detail.innerHTML, /interrupted/);
});

test('only a known Markdown response from the same conversation survives a new turn', async () => {
  const {nodes, context} = await board();
  const poll = async (id, kind, detail) => {
    const row = {id, kind, detail, detailFmt:'md', state:detail ? 'idle' : 'running',
      progress:detail ? undefined : {phase:'处理中'}};
    context.fetch = async () => ({ok:true, json:async()=>({rows:[row]})});
    await context.tick();
    return nodes.detail.innerHTML;
  };
  for (const kind of ['PI', 'AGY', 'DSH', 'CODEX']) {
    await poll('one', kind, '**first**');
    assert.match(await poll('one', kind, ''), /上次回复.*<strong>first<\/strong>/s);
    assert.doesNotMatch(await poll('two', kind, ''), /first|上次回复/);
    assert.doesNotMatch(await poll('two', kind, 'second'), /first|上次回复/);
  }
  await poll('pid', 'CC', 'before clear');
  assert.doesNotMatch(await poll('pid', 'CC', ''), /before clear/);
});

test('offline and unauthorized responses keep the last view; identical data clears the warning', async () => {
  const {nodes, context, poll} = await board();
  await poll([1, 2]);
  const first = nodes.items.children[0];
  nodes.detail.scrollTop = 90;
  context.fetch = async () => { throw new Error('offline'); };
  await context.tick();
  assert.match(nodes.head.textContent, /连接中断|离线/);
  context.fetch = async () => ({ok: false, status: 401});
  await context.tick();
  assert.match(nodes.head.textContent, /配对/);
  await poll([1, 2]);
  assert.equal(nodes.head.textContent, '0 在跑 · 2 等你');
  assert.equal(nodes.items.children[0], first);
  assert.equal(nodes.detail.scrollTop, 90);
});

test('notifications select by session ID even before data arrives or when rows are unchanged', async () => {
  const {nodes, context, poll} = await board();
  context.openSession('b');
  await poll(['a', 'b']);
  assert.equal(nodes.items.children[1].className, 'item sel');
  assert.ok(nodes.items.children[1].revealed);
  nodes.detail.scrollTop = 306;
  await poll(['a', 'b'], 'new reply');
  context.openSession('b');
  assert.match(nodes.detail.innerHTML, /new reply/);
  assert.equal(nodes.detail.scrollTop, 0);
  context.openSession('a');
  assert.equal(nodes.items.children[0].className, 'item sel');
  context.openSession('gone');
  await poll(['b', 'a']);
  assert.equal(nodes.items.children[1].className, 'item sel');
});

test('a prompt has its own badge and progress, and yields to the final response', async () => {
  const {nodes, context} = await board();
  const row = {id:'first', kind:'CC', title:'work', state:'waiting', attentionKind:'choice',
    attentionId:'prompt', progress:{phase:'需要你选择',startedAt:Date.now()-65000,completedTools:2}};
  context.fetch = async () => ({ok:true, json:async()=>({rows:[row]})});
  await context.tick();
  assert.match(nodes.head.textContent, /1 待处理/);
  assert.match(nodes.items.children[0].innerHTML, /待选择/);
  assert.match(nodes.detail.innerHTML, /需要你选择/);
  assert.match(nodes.detail.innerHTML, /2 次工具调用/);
  assert.doesNotMatch(nodes.detail.innerHTML, /无输出/);
  row.state = 'running';
  delete row.attentionId;
  delete row.attentionKind;
  row.progress.phase = '正在调用工具 · <script>';
  await context.tick();
  assert.match(nodes.detail.innerHTML, /&lt;script&gt;/);
  assert.doesNotMatch(nodes.detail.innerHTML, /待选择|<script>|无输出/);
  row.state = 'idle';
  delete row.progress;
  row.detail = 'actual answer';
  await context.tick();
  assert.match(nodes.detail.innerHTML, /actual answer/);
  assert.doesNotMatch(nodes.detail.innerHTML, /正在调用工具/);
});

test('selection follows the terminal across insertion, reordering, and removal', async () => {
  const {nodes, poll} = await board();
  await poll([1, 2]);
  nodes.items.children[1].onclick();
  const clicked = nodes.items.children[1];
  await poll([1, 2]);
  assert.equal(nodes.items.children[1], clicked);
  nodes.detail.scrollTop = 90;
  nodes.items.scrollTop = 12;
  await poll([1, 3, 2]);
  assert.match(nodes.detail.innerHTML, /ttys002/);
  assert.equal(nodes.items.children[2].className, 'item sel');
  assert.equal(nodes.detail.scrollTop, 90);
  assert.equal(nodes.items.scrollTop, 12);
  await poll([2, 1]);
  assert.match(nodes.detail.innerHTML, /ttys002/);
  const selected = nodes.items.children[0];
  await poll([2, 1]);
  assert.equal(nodes.items.children[0], selected);
  await poll([1]);
  assert.match(nodes.detail.innerHTML, /ttys001/);
  assert.equal(nodes.detail.scrollTop, 0);
  await poll([]);
  assert.doesNotMatch(nodes.detail.innerHTML, /ttys/);
});
