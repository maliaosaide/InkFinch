// 看板：5 秒轮询 /api.json，数据没变就不重绘（墨水屏），重绘保住滚动位置。
const TOKEN = new URLSearchParams(location.search).get('token') || '';
let data = null, sel = null, lastSig = '', resetScroll = false;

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

function render() {
  const items = data || [];
  const run = items.filter(x => x.state === 'running').length;
  document.getElementById('head').textContent = run + ' 在跑 · ' + (items.length - run) + ' 等你';
  const box = document.getElementById('items');
  const el = document.getElementById('detail');
  const boxTop = box.scrollTop, detailTop = el.scrollTop;
  box.innerHTML = '';
  items.forEach(x => {
    const d = document.createElement('div');
    d.className = 'item' + (sel === x.id ? ' sel' : '');
    const ageTxt = x.since
      ? '<span class="age" data-since="' + x.since + '">' + age(x.since) + '</span>前' : '';
    // 同名会话（同一个文件夹开两个）只靠 ttys 分不清，所以给一个「这个会话在聊什么」的标签。
    // 有会话标签就显示标签（ttys 对你没意义，只在没标签时兜底），后面接「多久之前」。
    const meta = [esc(x.hint || x.tty || ''), ageTxt].filter(Boolean).join(' · ');
    // 状态徽标前面再加一个同尺寸的「哪个 agent」徽标：CC / DSH / AGY / CODEX …
    const kind = (x.kind || '').toLowerCase();
    d.innerHTML = '<span class="cur">&gt;</span><div class="t">'
      + (kind ? '<span class="badge kind">' + esc(kind) + '</span>' : '')
      + '<span class="badge ' + (x.state === 'running' ? 'run' : '')
      + '">' + (x.err ? '出错' : x.state === 'running' ? '运行中' : '等你') + '</span>'
      + esc(x.title) + '</div><div class="m">' + meta + '</div>';
    d.onclick = () => {
      sel = x.id; resetScroll = true; render();
      document.getElementById('app').classList.add('detail');
      document.getElementById('detail').classList.add('show');
    };
    box.appendChild(d);
  });
  const x = items.find(row => row.id === sel);
  if (!x) {
    el.innerHTML = '<div class="empty">选一个终端</div>';
    box.scrollTop = boxTop;
    return;
  }
  let h = '<h1>' + esc(x.title) + '</h1>';
  h += '<div class="kv">' + [esc((x.kind || '').toLowerCase()), esc(x.tty || ''), esc(x.cwd || '')]
    .filter(Boolean).join(' · ') + '</div>';
  if (x.err) h += '<div class="kv err">错误：' + esc(x.err) + '</div>';
  const body = x.detail || x.snippet || '';
  if (x.detailFmt === 'md' && body) {
    h += '<div class="snippet md">' + mdToHtml(body) + '</div>';
  } else {
    h += '<div class="snippet plain">' + esc(body || '无输出') + '</div>';
  }
  if (x.pane)
    h += '<div class="kv paneh">终端画面</div><pre class="pane">' + esc(x.pane) + '</pre>';
  if (x.pending && x.pending.length)
    h += '<div class="kv">未返回：' + esc(x.pending.slice(0, 5).join(', ')) + '</div>';
  if (x.subs && x.subs.length) {
    h += '<div class="kv" style="margin-top:14px;font-weight:700">子 agent（' + x.subs.length + '）</div>';
    x.subs.forEach(s => {
      h += '<div class="sub">' + esc(s.type) + ' · ' + esc(s.desc) + ' · '
        + (s.finished ? '完成' : '在跑') + ' ' + s.age + '秒前</div>';
    });
  }
  el.innerHTML = h;
  box.scrollTop = boxTop;
  el.scrollTop = resetScroll ? 0 : detailTop;
  resetScroll = false;
}

function refreshAges() {
  document.querySelectorAll('.age').forEach(el => {
    const s = el.dataset.since;
    if (s) el.textContent = age(+s);
  });
}

async function tick() {
  try {
    const r = await fetch('api.json?token=' + encodeURIComponent(TOKEN), {cache: 'no-store'});
    if (!r.ok) return;
    const j = await r.json();
    data = j.rows;
    // 运行状态或终端数量变化时行号会变，只有选中的终端退出才切换。
    if (!data.some(x => x.id === sel)) {
      sel = data.length ? data[0].id : null;
      resetScroll = true;
    }
    const sig = JSON.stringify(data);
    if (sig === lastSig) { refreshAges(); return; }
    lastSig = sig;
    render();
  } catch (e) {}
}

tick();
setInterval(tick, 5000);
