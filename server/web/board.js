// 看板：墨水屏低刷新。Mac 本地网页 5 秒轮询 /api/board，手机接收原生快照推送，
// Mac 控制台里的沙箱 iframe 只收父窗口推来的快照；
// 显示数据没变就不写 DOM，状态、列表、正文、回复控件分别按需更新。
const TOKEN = new URLSearchParams(location.search).get('token') || '';
const NATIVE = typeof window !== 'undefined' && window.InkFinchNative;
// 嵌入模式：file:// 下被控制台 iframe 装着、没有原生桥。不轮询、不回复，数据全靠父窗口 postMessage。
const EMBEDDED = !NATIVE && typeof window !== 'undefined' && window.parent !== window && location.protocol === 'file:';
let data = [], sel = null, lastSig = '', requested = null;
let polling = false;
let renderedBody = '', renderedSession = '';
const positions = new Map();

function nativePost(message) {
  if (NATIVE) window.InkFinchNative.postMessage(JSON.stringify(message));
}

// 沙箱 iframe 的来源是 opaque，发往父窗口只能用 '*'；收消息时只认 window.parent 这一个来源。
function parentPost(message) {
  window.parent.postMessage(message, '*');
}

document.getElementById('set').href = NATIVE || EMBEDDED
  ? '#'
  : 'settings?token=' + encodeURIComponent(TOKEN);

function esc(s) {
  return (s || '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
}

// ---- 极简 markdown：只做墨水屏上真正有用的那几样，不引第三方库 ----
// 先转义再套标签；链接不做可点（WebView 里点开会把看板顶掉），只加下划线。
function inlineMd(text) {
  return text
    .replace(/\`([^\`]+)\`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/~~([^~]+)~~/g, '<s>$1</s>')
    .replace(/(^|[^*\w])\*([^*\n]+)\*/g, '$1<em>$2</em>')
    .replace(/!\[([^\]]*)\]\([^)\s]*\)/g, '<span class="mdlink">[图] $1</span>')
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, '<span class="mdlink">$1</span>');
}

function mdToHtml(src) {
  const lines = (src || '').replace(/\r/g, '').split('\n');
  const out = [];
  let i = 0, list = null;
  const closeList = () => { if (list) { out.push('</' + list + '>'); list = null; } };

  while (i < lines.length) {
    const line = lines[i];

    // 围栏代码块
    const fence = line.match(/^\s*\```(\w*)\s*$/);
    if (fence) {
      closeList();
      const buf = [];
      i++;
      while (i < lines.length && !/^\s*\`\`\`\s*$/.test(lines[i])) { buf.push(lines[i]); i++; }
      i++;
      out.push('<pre class="code">' + esc(buf.join('\n')) + '</pre>');
      continue;
    }
    if (/^\s*$/.test(line)) { closeList(); i++; continue; }

    // 标题
    let m = line.match(/^(#{1,6})\s+(.*)$/);
    if (m) {
      closeList();
      const lv = Math.min(m[1].length, 4);
      out.push('<h' + lv + '>' + inlineMd(esc(m[2])) + '</h' + lv + '>');
      i++; continue;
    }
    // 分隔线
    if (/^\s*([-*_])\s*\1\s*\1[-\s*_]*$/.test(line)) { closeList(); out.push('<hr>'); i++; continue; }

    // 表格：| a | b | 加一行 |---| 分隔。窄屏上三列硬排版没法看，改成「一行一块、列名加粗」。
    if (/^\s*\|/.test(line) && i + 1 < lines.length &&
        /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) && /-/.test(lines[i + 1])) {
      closeList();
      const cells = t => t.replace(/^\s*\|/, '').replace(/\|\s*$/, '').split('|').map(c => c.trim());
      const head = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) { rows.push(cells(lines[i])); i++; }
      out.push('<div class="mdtable">');
      rows.forEach(cellsRow => {
        out.push('<div class="trow">');
        head.forEach((hName, ci) => {
          const val = cellsRow[ci] || '';
          if (!val) return;
          out.push('<div class="tcell"><b>' + inlineMd(esc(hName)) + '：</b>' +
                   inlineMd(esc(val)) + '</div>');
        });
        out.push('</div>');
      });
      out.push('</div>');
      continue;
    }

    // 引用
    if (/^\s*>/.test(line)) {
      closeList();
      const buf = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) {
        buf.push(inlineMd(esc(lines[i].replace(/^\s*>\s?/, '')))); i++;
      }
      out.push('<blockquote>' + buf.join('<br>') + '</blockquote>');
      continue;
    }
    // 无序 / 有序列表
    m = line.match(/^\s*[-*+]\s+(.*)$/);
    if (m) {
      if (list !== 'ul') { closeList(); out.push('<ul>'); list = 'ul'; }
      out.push('<li>' + inlineMd(esc(m[1])) + '</li>'); i++; continue;
    }
    m = line.match(/^\s*(\d+)[.)]\s+(.*)$/);
    if (m) {
      if (list !== 'ol') { closeList(); out.push('<ol>'); list = 'ol'; }
      out.push('<li>' + inlineMd(esc(m[2])) + '</li>'); i++; continue;
    }
    // 普通段落：连续行合并，行内换行保留
    closeList();
    const para = [line]; i++;
    while (i < lines.length && !/^\s*$/.test(lines[i]) &&
           !/^\s*(\```|#{1,6}\s|>|[-*+]\s|\d+[.)]\s)/.test(lines[i])) {
      para.push(lines[i]); i++;
    }
    out.push('<p>' + para.map(b => inlineMd(esc(b))).join('<br>') + '</p>');
  }
  closeList();
  return out.join('');
}


// 通知可能先于第一次轮询到达，等下一份有效列表再定位。
function openSession(id, fromNotification = true) {
  const index = data.findIndex(x => x.id === id);
  requested = index < 0 ? id : null;
  if (index < 0) return;
  document.getElementById('app').classList.add('detail');
  document.getElementById('detail').classList.add('show');
  render(id, true);
  if (fromNotification) document.getElementById('detail').scrollTop = 0;
  const item = [...document.getElementById('items').children].find(node => node.dataset.row === String(id));
  item?.scrollIntoView({block: 'nearest'});
}

// 回答「这个会话正在做什么」。旧回合的迟到事件不能覆盖新回合，
// 所以每回合都换 statusKey；statusKey 变了才允许撤下终态「错误」。
const runRank = {running: 2, waiting: 1, idle: 3};

function sentJob(x) {
  return Reply.native ? Reply.jobFor(x) : null;
}

function statusFor(x) {
  const phase = (x.progress || {}).phase;
  const old = runRank[x.state] === undefined ? 3 : runRank[x.state];
  // interrupted 只是回合被打断，不是终态错误；单独出现时按普通状态处理。
  if (x.outcome === 'failed' || (x.err && old === 3)) {
    return {kind: 'error', label: '错误'};
  }
  if (x.state === 'waiting') {
    const ask = x.attentionKind === 'choice' ? '需要你选择' : x.attentionKind === 'approval' ? '需要你确认' : '需要你输入';
    const facts = [];
    if (Number.isInteger((x.progress || {}).completedTools) && x.progress.completedTools > 0) {
      facts.push('已完成 ' + x.progress.completedTools + ' 次工具调用');
    }
    const active = (x.subs || []).filter(s => !s.finished).length;
    if (active) facts.push(active + ' 个子任务正在运行');
    return {kind: 'waiting', label: ask, more: facts.length ? facts.join(' · ') : '请回到原会话查看并处理。'};
  }
  if (delivered(x)) return {kind: 'idle', label: '已送达', more: '原会话已收到回复'};
  if (x.state === 'running') {
    if (phase) {
      const facts = [];
      if (Number.isInteger((x.progress || {}).completedTools) && x.progress.completedTools > 0) {
        facts.push('已完成 ' + x.progress.completedTools + ' 次工具调用');
      }
      const active = (x.subs || []).filter(s => !s.finished).length;
      if (active) facts.push(active + ' 个子任务正在运行');
      return {kind: 'running', label: phase, more: facts.join(' · ')};
    }
    return {kind: 'running', label: '正在处理任务'};
  }
  if (x.outcome === 'completed') return {kind: 'idle', label: '已完成'};
  return {kind: 'idle', label: runRank[x.state] === undefined ? '状态待确认' : '等你'};
}

// 回合、运行态、结果与可见阶段。时间戳类字段不参与，所以时钟走过不会触发重画。
const statusKeyFor = Reply.statusKey;

// 「错误」的展开内容。回合失败这类只重复标签的原因不显示，统一引导回原会话。
function errorDetail(x) {
  const reason = (x.err || '').trim();
  return reason && reason !== '回合失败' && reason !== '错误' ? reason : '请回到原会话查看详情';
}

// 「已送达」只在原会话正要开始下一步时显示：等这一行的下一条状态，或它空闲下来，就交给真实状态。
function delivered(x) {
  const job = sentJob(x);
  return !!job && job.phase === 'sent' && job.sentKey === statusKeyFor(x);
}

// 状态已经越过了回执：撤下「已送达」，任务回到待机。
function settleDelivered(x) {
  const job = sentJob(x);
  if (job && job.phase === 'sent' && !delivered(x)) job.phase = 'read';
}

function renderStatus(x, el) {
  if (!x) return;
  const head = el.querySelector('.head');
  if (!head) return;
  const key = statusKeyFor(x) + (delivered(x) ? '|sent' : '');
  if (head.dataset.key === key) return;
  head.dataset.key = key;
  settleDelivered(x);
  const status = statusFor(x);
  const slot = head.querySelector('.status-slot');
  if (slot.dataset.phase === status.label && slot.dataset.kind === status.kind) {
    // 相同短句不再触发 DOM 写入；只有计数变化才改展开内容。
    const panel = el.querySelector('.status-more');
    if (panel && status.more && panel.textContent !== status.more) panel.textContent = status.more;
    return;
  }
  slot.dataset.phase = status.label;
  slot.dataset.kind = status.kind;
  const text = '<b>' + esc(status.label) + '</b>';
  const more = status.more || (status.kind === 'error' ? errorDetail(x) : '');
  slot.innerHTML = more
    ? '<button type="button" class="status" data-kind="' + status.kind + '" aria-expanded="false" aria-controls="status-more">' + text + '</button>'
    : '<span class="status" data-kind="' + status.kind + '">' + text + '</span>';
  const panel = el.querySelector('.status-more');
  if (panel) {
    panel.hidden = true;
    panel.textContent = more;
  }
  const toggle = slot.querySelector('button.status');
  if (toggle) toggle.onclick = () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
  };
}

// 左栏排序：错误 → 待处理 → 在跑 → 等你，同级保持稳定。
const rankOf = x => (x.err || x.outcome === 'failed') && (runRank[x.state] ?? 2) === 3 ? 0 : runRank[x.state] ?? 2;
const badgeFor = x => x.state === 'waiting'
  ? (x.attentionKind === 'choice' ? '待选择' : x.attentionKind === 'approval' ? '待确认' : '待输入')
  : (x.err || x.outcome === 'failed') ? '错误' : x.state === 'running' ? '运行中' : '等你';

function renderList() {
  const box = document.getElementById('items');
  const top = box.scrollTop;
  const kept = new Set();
  data.forEach(x => {
    let d = box.querySelector('[data-row="' + x.id + '"]');
    if (!d) {
      d = document.createElement('div');
      d.className = 'item';
      d.dataset.row = x.id;
      d.onclick = () => openSession(x.id, false);
      if (EMBEDDED) {
        d.tabIndex = 0;
        d.setAttribute('role', 'button');
        d.onkeydown = event => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            d.click();
          }
        };
      }
      box.appendChild(d);
    }
    kept.add(d);
    const cls = x.state === 'waiting' ? 'badge wait' : (x.err || x.outcome === 'failed') ? 'badge err' : x.state === 'running' ? 'badge run' : 'badge';
    const html = '<span class="cur">&gt;</span><div class="t">'
      + (x.kind ? '<span class="badge kind">' + esc(x.kind.toLowerCase()) + '</span>' : '')
      + '<span class="' + cls + '">' + badgeFor(x) + '</span>'
      + esc(x.title) + '</div><div class="m">' + esc(x.hint || x.tty || '') + '</div>';
    if (d.innerHTML !== html) d.innerHTML = html;
    const cur = sel === x.id ? 'item sel' : 'item';
    if (d.className !== cur) d.className = cur;
    if (EMBEDDED && d.getAttribute('aria-pressed') !== String(sel === x.id)) {
      d.setAttribute('aria-pressed', String(sel === x.id));
    }
  });
  // 只移动顺序不对的节点，未变的行不重排。
  [...data].sort((a, b) => rankOf(a) - rankOf(b) || (b.since || 0) - (a.since || 0))
    .forEach((x, index) => {
      const d = box.querySelector('[data-row="' + x.id + '"]');
      if (box.children[index] !== d) box.insertBefore(d, box.children[index] || null);
    });
  [...box.children].forEach(child => { if (!kept.has(child)) child.remove(); });
  if (box.scrollTop !== top) box.scrollTop = top;
}

function renderBody(x, el, explicit) {
  const session = x && (x.conversationKey || x.id);
  const reading = !explicit && x && session === renderedSession && el.scrollTop > 0;
  if (reading) {
    // 读到一半：只更新状态，正文等回到顶部再换。
    renderStatus(x, el);
    el.onscroll = () => { if (el.scrollTop === 0) render(sel); };
    return false;
  }
  el.onscroll = null;
  const bodyKey = JSON.stringify(x && [
    session, x.title, x.tty, x.cwd, x.kind, x.detail, x.detailFmt, x.previousReply,
    x.detail ? null : [x.snippet, Boolean(x.progress)], x.pane, x.pending, x.attentionKind,
    (x.subs || []).map(s => [s.type, s.desc, s.finished])
  ]);
  if (renderedBody === bodyKey && !explicit) {
    renderStatus(x, el);
    return false;
  }
  const terminalOpen = session === renderedSession && document.getElementById('terminal-output')?.open;
  renderedBody = bodyKey;
  renderedSession = session;
  let h = '<div class="head"><div class="heading"><h1>' + esc(x ? x.title : '') + '</h1>'
    + '<div class="status-slot" aria-live="polite" aria-atomic="true"></div></div>'
    + '<div class="meta">'
    + [x ? x.kind.toLowerCase() : '', x ? x.tty : '', x ? x.cwd : ''].filter(Boolean).map(esc).join(' · ')
    + '</div><div class="status-more" id="status-more" hidden></div></div>';
  if (!x) {
    el.innerHTML = '<div class="empty">选一个终端</div>';
    return true;
  }
  // 失败原因只放在右上角「错误」的展开内容里，正文不重复。
  const markdown = x.detailFmt === 'md';
  const body = x.detail || (!markdown && !x.progress && !x.pane && x.snippet) || '';
  if (markdown && body) {
    if (x.previousReply) h += '<div class="reply-label">上次回复</div>';
    h += '<div class="snippet md">' + mdToHtml(body) + '</div>';
  } else if (body || (!x.progress && !x.pane)) {
    h += '<div class="snippet plain">' + esc(body || '暂无回复') + '</div>';
  }
  if (x.pane) {
    const pane = '<pre class="pane">' + esc(x.pane) + '</pre>';
    h += markdown
      ? '<details id="terminal-output"' + (terminalOpen ? ' open' : '') + '><summary>原始终端画面</summary>' + pane + '</details>'
      : '<div class="kv paneh">终端画面</div>' + pane;
  }
  const pending = (x.pending || []).filter(name => !(x.attentionKind === 'choice' && name === 'AskUserQuestion'));
  if (pending.length) h += '<div class="kv">未返回：' + esc(pending.slice(0, 5).join(', ')) + '</div>';
  if (x.subs && x.subs.length) {
    h += '<div class="kv subs-title">子 agent（' + x.subs.length + '）</div>';
    x.subs.forEach(s => {
      h += '<div class="sub">' + esc(s.type) + ' · ' + esc(s.desc) + ' · '
        + (s.finished ? '完成' : '在跑') + '</div>';
    });
  }
  el.innerHTML = h;
  renderStatus(x, el);   // 替换正文后立即补上当前状态。
  return true;
}

function render(id, explicit = false) {
  const el = document.getElementById('detail');
  const x = data.find(row => row.id === id) || null;
  const session = x && (x.conversationKey || x.id);
  if (renderedSession) positions.set(renderedSession, el.scrollTop);
  const changed = sel !== id || session !== renderedSession;
  sel = id;
  if (changed) {
    nativePost({type: 'select', rowId: id});
    Reply.stopAll();
  }
  renderList();
  const replaced = renderBody(x, el, explicit);
  if (replaced) el.scrollTop = positions.get(session) || 0;
  if (Reply.native) Dock.render();
}

function statusText(text) {
  const head = document.getElementById('head');
  if (head.textContent !== text) head.textContent = text;
}

function summaryText() {
  const error = data.filter(x => x.err || x.outcome === 'failed').length;
  const run = data.filter(x => x.state === 'running').length;
  const waiting = data.filter(x => x.state === 'waiting').length;
  return (error ? error + ' 错误 · ' : '') + (waiting ? waiting + ' 待处理 · ' : '')
    + run + ' 在跑 · ' + (data.length - run - waiting - error) + ' 等你';
}

// 显示签名：排除只随时间变化的字段，内容相同就不写 DOM。
function signature(rows) {
  return JSON.stringify(rows.map(row => ({...row,
    since: undefined, finishedAt: undefined,
    subs: (row.subs || []).map(({age, ...rest}) => rest)})));
}

// 换了一份列表：通知定位优先，其余按签名决定是否重画。
function present() {
  const sig = signature(data);
  const target = requested;
  requested = null;
  if (target !== null && data.some(x => x.id === target)) {
    openSession(target);
  } else if (sig !== lastSig) {
    // 选中行被移除后改选其它行必须整段重建；否则沿用同会话的增量渲染。
    const gone = sel !== null && !data.some(x => x.id === sel);
    render(data.some(x => x.id === sel) ? sel : data.length ? data[0].id : null, gone);
  }
  lastSig = sig;
}

// 上一回合的 Markdown 回复在新回合运行期间继续显示。
// 其余工具的 ID 绑定具体对话；Claude 的终端 ID 在 /clear 后会复用，只信当前日志。
function carryPrevious(rows) {
  const prior = new Map(data.map(row => [row.id, row]));
  for (const row of rows) {
    if (row.kind === 'CC' || row.detailFmt !== 'md' || !row.progress || row.detail || row.err) continue;
    const last = prior.get(row.id);
    if (last?.kind === row.kind && last.detailFmt === 'md' && last.detail && !last.err) {
      row.detail = last.detail;
      row.previousReply = true;
    }
  }
  return rows;
}

async function tick() {
  if (NATIVE || polling) return;
  polling = true;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const r = await fetch('api/board?token=' + encodeURIComponent(TOKEN), {
      cache: 'no-store', signal: controller.signal,
    });
    if (r.status === 401) { statusText('配对失效 · 请重新配对'); return; }
    if (!r.ok) throw new Error();
    const j = await r.json();
    if (!Array.isArray(j.rows)) throw new Error();
    data = carryPrevious(j.rows);
  } catch {
    statusText('已离线 · 自动重连中');
    return;
  } finally {
    clearTimeout(timeout);
    polling = false;
  }
  statusText(summaryText());
  present();
}

// 快照与连接状态的展示：只改列表、正文与状态区，回复控件由调用方按需处理。
function showRows(message) {
  if (message.type === 'snapshot' && Array.isArray(message.rows)) {
    data = message.rows;
    statusText(summaryText());
    present();
  }
  if (message.type === 'connection') {
    statusText(message.online === false ? (message.message || '已离线 · 自动重连中') : summaryText());
  }
}

function applyRows(message) {
  if (!message || !message.type) return;
  showRows(message);
  // 回执、录音进展和连接变化只影响回复控件与状态区，不碰列表以外的正文。
  Reply.receive(message);
  const x = data.find(row => row.id === sel);
  if (x && message.type !== 'snapshot') renderStatus(x, document.getElementById('detail'));
  if (Reply.native) Dock.render();
}

// 嵌入模式只认父窗口发来的快照与连接状态；其它来源、其它类型一律忽略。
function receiveFromParent(event) {
  const message = event.data;
  if (event.source !== window.parent || !message || typeof message !== 'object') return;
  if (message.type === 'snapshot' && Array.isArray(message.rows)) carryPrevious(message.rows);
  if (message.type === 'snapshot' || message.type === 'connection') showRows(message);
}

if (NATIVE) {
  window.inkfinchReceive = applyRows;
  document.getElementById('set').addEventListener('click', event => {
    event.preventDefault();
    nativePost({type: 'settings'});
  });
  nativePost({type: 'ready'});
} else if (EMBEDDED) {
  window.addEventListener('message', receiveFromParent);
  document.getElementById('set').addEventListener('click', event => {
    event.preventDefault();
    parentPost({type: 'boardSettings'});
  });
  // 监听装好以后再通知父窗口，它据此推来的第一份快照一定有人接。
  parentPost({type: 'boardReady'});
} else {
  tick();
  setInterval(tick, 5000);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) Reply.stopAll();
  });
}
