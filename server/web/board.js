// 看板：5 秒轮询 /api.json，数据没变就不重绘（墨水屏），重绘保住滚动位置。
const TOKEN = new URLSearchParams(location.search).get('token') || '';
let data = [], sel = null, lastSig = '', requested = null;
let lastUpdate = 0, polling = false;
const positions = new Map();

document.getElementById('set').href = 'settings?token=' + encodeURIComponent(TOKEN);

function esc(s) {
  return (s || '').replace(/[&<>]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;'}[c]));
}
// ---- 极简 markdown：只做墨水屏上真正有用的那几样，不引第三方库 ----
// 先转义再套标签；链接不做可点（WebView 里点开会把看板顶掉），只加下划线。
function inlineMd(text) {
  return text
    .replace(/`([^`]+)`/g, '<code>$1</code>')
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
    const fence = line.match(/^\s*```(\w*)\s*$/);
    if (fence) {
      closeList();
      const buf = [];
      i++;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) { buf.push(lines[i]); i++; }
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
           !/^\s*(```|#{1,6}\s|>|[-*+]\s|\d+[.)]\s)/.test(lines[i])) {
      para.push(lines[i]); i++;
    }
    out.push('<p>' + para.map(b => inlineMd(esc(b))).join('<br>') + '</p>');
  }
  closeList();
  return out.join('');
}

function age(ms) {
  const s = Math.max(0, (Date.now() - ms) / 1000);
  if (s < 60) return Math.round(s) + '秒';
  if (s < 3600) return Math.round(s / 60) + '分';
  if (s < 86400) return Math.round(s / 3600) + '时';
  return Math.round(s / 86400) + '天';
}

function duration(start) {
  const seconds = Math.max(0, Math.floor((Date.now() - start) / 1000));
  if (seconds < 60) return seconds + ' 秒';
  if (seconds < 3600) return Math.floor(seconds / 60) + ' 分 ' + seconds % 60 + ' 秒';
  return Math.floor(seconds / 3600) + ' 小时 ' + Math.floor(seconds / 60) % 60 + ' 分';
}

function progressHtml(x) {
  const p = x.progress;
  if (!p) return '';
  const facts = [];
  if (Number.isFinite(p.startedAt) && p.startedAt > 0) {
    const start = new Date(p.startedAt).toTimeString().slice(0, 8);
    facts.push(start + ' 开始', '已用时 <span data-start="' + p.startedAt + '">' + duration(p.startedAt) + '</span>');
  }
  if (Number.isInteger(p.completedTools) && p.completedTools > 0) facts.push('已完成 ' + p.completedTools + ' 次工具调用');
  const active = (x.subs || []).filter(s => !s.finished).length;
  if (active) facts.push(active + ' 个子任务正在运行');
  return '<div class="progress"><strong>' + esc(p.phase) + '</strong>'
    + (facts.length ? '<div class="facts">' + facts.map(f => '<span>' + f + '</span>').join('') + '</div>' : '')
    + (x.attentionId ? '<div>请在原会话中处理</div>' : '') + '</div>';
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
  document.getElementById('items').children[index].scrollIntoView({block: 'nearest'});
}

function render(id, explicit = false) {
  const box = document.getElementById('items');
  const el = document.getElementById('detail');
  const boxTop = box.scrollTop;
  const reading = !explicit && id === sel && el.scrollTop > 0;
  const terminalOpen = id === sel && document.getElementById('terminal-output')?.open;
  if (sel !== null) positions.set(sel, el.scrollTop);
  sel = id;
  box.innerHTML = '';
  data.forEach(x => {
    const d = document.createElement('div');
    d.className = 'item' + (sel === x.id ? ' sel' : '');
    const ageTxt = x.since
      ? '<span class="age" data-since="' + x.since + '">' + age(x.since) + '</span>前' : '';
    // 同名会话（同一个文件夹开两个）只靠 ttys 分不清，所以给一个「这个会话在聊什么」的标签。
    // 有会话标签就显示标签（ttys 对你没意义，只在没标签时兜底），后面接「多久之前」。
    const meta = [esc(x.hint || x.tty || ''), ageTxt].filter(Boolean).join(' · ');
    // 状态徽标前面再加一个同尺寸的「哪个 agent」徽标：CC / DSH / AGY / CODEX …
    const kind = (x.kind || '').toLowerCase();
    const waiting = x.state === 'waiting';
    const ask = x.attentionKind === 'choice' ? '待选择' : x.attentionKind === 'approval' ? '待确认' : '待输入';
    const label = waiting ? ask : x.err ? '出错' : x.state === 'running' ? '运行中' : '等你';
    d.innerHTML = '<span class="cur">&gt;</span><div class="t">'
      + (kind ? '<span class="badge kind">' + esc(kind) + '</span>' : '')
      + '<span class="badge ' + (waiting ? 'wait' : x.state === 'running' ? 'run' : '')
      + '">' + label + '</span>'
      + esc(x.title) + '</div><div class="m">' + meta + '</div>';
    d.onclick = () => openSession(x.id, false);
    box.appendChild(d);
  });
  box.scrollTop = boxTop;
  // 正读到一半时不替换正文；回到顶部或主动点选会话再显示最新回复。
  if (reading) {
    el.onscroll = () => { if (el.scrollTop === 0) render(sel); };
    return;
  }
  el.onscroll = null;
  const x = data.find(row => row.id === sel);
  if (!x) {
    el.innerHTML = '<div class="empty">选一个终端</div>';
    return;
  }
  let h = '<h1>' + esc(x.title) + '</h1>';
  h += '<div class="kv">' + [esc((x.kind || '').toLowerCase()), esc(x.tty || ''), esc(x.cwd || '')]
    .filter(Boolean).join(' · ') + '</div>';
  if (x.err) h += '<div class="kv err">错误：' + esc(x.err) + '</div>';
  h += progressHtml(x);
  // Markdown 正文只来自会话回复；终端、工具调用和通知摘要都不是回复。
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
  if (pending.length && !(pending.length === 1 && x.progress?.phase === '正在调用工具 · ' + pending[0]))
    h += '<div class="kv">未返回：' + esc(pending.slice(0, 5).join(', ')) + '</div>';
  if (x.subs && x.subs.length) {
    h += '<div class="kv" style="margin-top:14px;font-weight:700">子 agent（' + x.subs.length + '）</div>';
    x.subs.forEach(s => {
      h += '<div class="sub">' + esc(s.type) + ' · ' + esc(s.desc) + ' · '
        + (s.finished ? '完成' : '在跑') + ' ' + s.age + '秒前</div>';
    });
  }
  el.innerHTML = h;
  el.scrollTop = positions.get(sel) || 0;
}

function refreshAges() {
  document.querySelectorAll('.age').forEach(el => {
    const s = el.dataset.since;
    if (s) el.textContent = age(+s);
  });
  document.querySelectorAll('[data-start]').forEach(el => {
    el.textContent = duration(+el.dataset.start);
  });
}

function statusText(text) {
  const head = document.getElementById('head');
  if (head.textContent !== text) head.textContent = text;
}

async function tick() {
  if (polling) return;
  polling = true;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const r = await fetch('api.json?token=' + encodeURIComponent(TOKEN), {
      cache: 'no-store', signal: controller.signal,
    });
    if (r.status === 401) { statusText('配对失效 · 请重新配对'); return; }
    if (!r.ok) throw new Error();
    const j = await r.json();
    if (!Array.isArray(j.rows)) throw new Error();
    // 其余工具的 ID 绑定具体对话。Claude 的终端 ID 在 /clear 后会复用，只信当前日志。
    const prior = new Map(data.map(row => [row.id, row]));
    for (const row of j.rows) {
      if (row.kind === 'CC' || row.detailFmt !== 'md' || !row.progress || row.detail || row.err) continue;
      const last = prior.get(row.id);
      if (last?.kind === row.kind && last.detailFmt === 'md' && last.detail && !last.err) {
        row.detail = last.detail;
        row.previousReply = true;
      }
    }
    data = j.rows;
    lastUpdate = Date.now();
  } catch {
    const seconds = Math.floor((Date.now() - lastUpdate) / 1000);
    statusText(lastUpdate && seconds < 30 ? '连接中断 · ' + seconds + ' 秒前更新' : '已离线 · 自动重连中');
    return;
  } finally {
    clearTimeout(timeout);
    polling = false;
  }
  const run = data.filter(x => x.state === 'running').length;
  const waiting = data.filter(x => x.state === 'waiting').length;
  statusText((waiting ? waiting + ' 待处理 · ' : '') + run + ' 在跑 · ' + (data.length - run - waiting) + ' 等你');
  const sig = JSON.stringify(data);
  const target = requested;
  requested = null;
  if (target !== null && data.some(x => x.id === target)) {
    openSession(target);
  } else if (sig === lastSig) {
    refreshAges();
  } else {
    render(data.some(x => x.id === sel) ? sel : data.length ? data[0].id : null);
  }
  lastSig = sig;
}

tick();
setInterval(tick, 5000);
