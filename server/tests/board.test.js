const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

// 极简 DOM，只实现 board.js 用到的部分。innerHTML 会解析成子节点，子节点改写后
// 父节点的 innerHTML 也跟着更新（与浏览器一致），所以对 detail.innerHTML 的断言
// 能看到嵌套写入的状态短句，选择器也能按真实结构找到 .head、.status-slot 等节点。
function parse(html) {
  const root = element('div');
  const stack = [root];
  const tag = /<(\/)?([a-z][\w-]*)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*(\/?)>/gi;
  let last = 0, m;
  const addText = value => {
    if (!value) return;
    const node = element('#text');
    node._text = value;
    node._open = '';
    node.outer = () => value;
    stack[stack.length - 1].appendChild(node);
  };
  while ((m = tag.exec(html))) {
    addText(html.slice(last, m.index).replace(/<[^>]*$/, ''));
    last = tag.lastIndex;
    if (m[1]) { if (stack.length > 1) stack.pop(); continue; }
    const node = element(m[2]);
    node._open = m[0].replace(/\/>$/, '>');
    for (const a of m[3].matchAll(/([\w-]+)(?:="([^"]*)")?/g)) {
      if (a[1] === 'id') node.id = a[2];
      else if (a[1] === 'class') node.className = a[2];
      else node.dataset[a[1]] = String(a[2] ?? '');
      if (a[1] === 'hidden') node.hidden = true;
    }
    stack[stack.length - 1].appendChild(node);
    if (!m[4] && !['br', 'hr'].includes(m[2].toLowerCase())) stack.push(node);
  }
  addText(html.slice(last));
  return root.children;
}

function element(name = 'div') {
  const el = {
    tagName: name.replace('#', '').toUpperCase(), children: [], parentNode: null, scrollTop: 0, dataset: {}, style: {setProperty() {}},
    _class: '', _text: '', _open: '<div>', hidden: false, onscroll: null, onclick: null,
    get className() { return el._class; },
    set className(v) { el._class = v; el._dirty(); },
    get classList() { return {add: (...names) => { el.className = [...new Set([...el.className.split(/\s+/), ...names])].filter(Boolean).join(' '); }}; },
    get textContent() {
      return el._text || el.children.map(c => c.textContent).join('')
        .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
    },
    set textContent(v) { el._text = String(v); el.children = []; el._dirty(); },
    get innerHTML() { return el._text || el.children.map(c => c.outer()).join(''); },
    set innerHTML(v) { el._text = ''; el.children = parse(String(v)); el._dirty(); },
    outer() {
      if (el.tagName === '#TEXT') return el._text;
      const body = el.innerHTML;
      return /^<(?:br|hr)\b/i.test(el._open) ? el._open + body : el._open + body + '</' + el.tagName.toLowerCase() + '>';
    },
    // 子节点变了，开标签要带上当前 class 和 hidden，序列化结果才与浏览器一致。
    _dirty() {
      el._open = '<' + el.tagName.toLowerCase() + (el.id ? ' id="' + el.id + '"' : '')
        + (el.className ? ' class="' + el.className + '"' : '') + (el.hidden ? ' hidden' : '') + '>';
      if (el.parentNode) el.parentNode._dirty();
    },
    appendChild(child) { child.parentNode = el; el.children.push(child); el._dirty(); },
    insertBefore(child, ref) {
      if (child.parentNode) child.parentNode.children = child.parentNode.children.filter(c => c !== child);
      child.parentNode = el;
      const index = ref ? el.children.indexOf(ref) : -1;
      if (index < 0) el.children.push(child); else el.children.splice(index, 0, child);
      el._dirty();
    },
    remove() { if (el.parentNode) el.parentNode.children = el.parentNode.children.filter(c => c !== el); },
    scrollIntoView() { el.revealed = true; },
    setAttribute(name, value) { if (name === 'hidden') el.hidden = value !== 'false'; el._dirty(); },
    getAttribute() { return null; }, focus() {}, addEventListener() {},
    matches(selector) {
      return selector.split(',').some(part => {
        const m = part.trim().match(/^([a-z]*)(?:#([\w-]+))?((?:\.[\w-]+)*)(?:\[([\w-]+)(?:="([^"]*)")?\])?$/i);
        if (!m) return false;
        if (m[1] && m[1].toUpperCase() !== el.tagName) return false;
        if (m[2] && el.id !== m[2]) return false;
        if (m[3] && !m[3].slice(1).split('.').every(c => el.className.split(/\s+/).includes(c))) return false;
        // 属性 data-row 对应 dataset.row，与真实 DOM 的 camelCase 规则一致；值总是字符串。
        const key = m[4] && m[4].replace(/^data-/, '').replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        if (m[4] && (m[5] === undefined ? el.dataset[key] === undefined : String(el.dataset[key]) !== m[5])) return false;
        return true;
      });
    },
    querySelectorAll(selector) {
      const out = [];
      const walk = node => { for (const c of node.children) { if (c.matches(selector)) out.push(c); walk(c); } };
      walk(el);
      return out;
    },
    querySelector(selector) { return el.querySelectorAll(selector)[0] || null; },
  };
  return el;
}

async function board() {
  const nodes = {};
  const document = {
    getElementById(id) { return nodes[id] ??= Object.assign(element(), {id}); },
    createElement: tag => element(tag),
    addEventListener() {},
  };
  const context = vm.createContext({
    document, location: {search: ''}, URLSearchParams, setInterval() {},
    AbortController, setTimeout, clearTimeout,
    fetch: async () => ({ok: true, json: async () => ({rows: []})}),
  });
  // 与 index.html 的加载顺序一致：reply.js 先于 board.js。
  for (const file of ['reply.js', 'board.js']) {
    vm.runInContext(fs.readFileSync(`${__dirname}/../web/${file}`, 'utf8'), context);
  }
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
  // 状态短句在右上角，展开原因独立成区；正文不重复这些内容。
  assert.match(nodes.detail.innerHTML, /需要你选择/);
  assert.match(nodes.detail.innerHTML, /2 次工具调用/);
  assert.match(nodes.detail.innerHTML, /class="status-more"[^>]*hidden/);
  assert.doesNotMatch(nodes.detail.innerHTML, /无输出/);
  row.state = 'running';
  delete row.attentionId;
  delete row.attentionKind;
  row.progress.phase = '正在调用工具 · <script>';
  await context.tick();
  assert.match(nodes.detail.innerHTML, /&lt;script&gt;/);
  assert.doesNotMatch(nodes.detail.innerHTML, /<script>|待选择|无输出/);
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
