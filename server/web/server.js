// 服务端控制台：状态 / 地址 / 配对 / 重启停止 / 日志。全部要 token。
const TOKEN = new URLSearchParams(location.search).get('token') || '';
const api = p => '/api/' + p + '?token=' + encodeURIComponent(TOKEN);
const $ = id => document.getElementById(id);

document.getElementById('backBoard').href = '/?token=' + encodeURIComponent(TOKEN);
document.getElementById('backSettings').href = '/settings?token=' + encodeURIComponent(TOKEN);

function fmtUptime(s) {
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? h + ' 小时 ' + m + ' 分' : m + ' 分 ' + (s % 60) + ' 秒';
}
function fmtLeft(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}

let st = null;

let lastAddrSig = '';
function renderAddrs(list) {
  // 5 秒一次的状态刷新别重建地址行，否则「已复制」提示一秒就被冲掉。
  const sig = JSON.stringify(list) + '|' + (st && st.port);
  if (sig === lastAddrSig) return;
  lastAddrSig = sig;
  const box = $('addrs');
  box.innerHTML = '';
  if (!list || !list.length) { box.textContent = '没找到局域网地址（没连 WiFi？）'; return; }
  list.forEach(a => {
    const url = 'http://' + a.ip + ':' + st.port + '/?token=' + TOKEN;
    const row = document.createElement('div');
    row.className = 'row';
    const label = document.createElement('div');
    label.className = 'kv';
    label.textContent = a.iface + ' · ' + a.ip + ':' + st.port;
    // 页面上不给 token 明文（屏幕是敞着的），只显示掩码；复制走隐藏输入框。
    const masked = document.createElement('div');
    masked.className = 'kv mono';
    masked.textContent = 'http://' + a.ip + ':' + st.port + '/?token=••••••••';
    const btn = document.createElement('button');
    btn.className = 'btn';
    btn.textContent = '复制看板链接';
    btn.onclick = () => {
      const ta = document.createElement('textarea');
      ta.value = url;
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand('copy'); } catch (e) {}
      document.body.removeChild(ta);
      btn.textContent = ok ? '已复制' : '复制失败，手动打开该地址';
    };
    row.appendChild(label); row.appendChild(masked); row.appendChild(btn);
    box.appendChild(row);
  });
}

async function loadStatus() {
  try {
    const r = await fetch(api('server'), {cache: 'no-store'});
    if (!r.ok) return;
    st = await r.json();
    $('ver').textContent = st.version;
    $('pid').textContent = st.pid;
    $('uptime').textContent = fmtUptime(st.uptimeSec);
    $('launchd').textContent = st.launchd.loaded
      ? 'loaded · PID ' + (st.launchd.pid || '?') : '未加载';
    $('port').textContent = st.port;
    $('fp').textContent = st.tokenFp;
    $('poll').textContent = st.pollSec;
    renderAddrs(st.lan);
  } catch (e) {}
}

let pair = null;
function paintPair() {
  if (!pair) return;
  const active = !!pair.active;
  const left = (pair.expires || 0) - Date.now();
  $('pairState').textContent = active
    ? (left > 0 ? '配对窗口已开启，剩余 ' + fmtLeft(left) + '（已试 ' + (pair.tries || 0) + ' 次）'
                : '配对码已过期，重新开启即可')
    : '当前没有开启配对窗口。';
  $('pairCode').textContent = active && left > 0 ? pair.code : '';
  $('pairStart').textContent = active ? '重新生成' : '开启配对';
  $('pairCancel').disabled = !(active && left > 0);
}

async function loadPair() {
  try {
    const r = await fetch(api('info'), {cache: 'no-store'});
    if (!r.ok) return;
    const j = await r.json();
    pair = j.pair;
    paintPair();
  } catch (e) {}
}

async function post(path, body) {
  const r = await fetch(api(path), {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return r.json();
}

$('pairStart').onclick = async () => {
  try { await post('pair', {action: 'start'}); await loadPair(); }
  catch (e) { $('ctlMsg').textContent = '开启配对失败：' + e.message; }
};
$('pairCancel').onclick = async () => {
  try { await post('pair', {action: 'cancel'}); await loadPair(); }
  catch (e) { $('ctlMsg').textContent = '关闭配对失败：' + e.message; }
};

async function loadLogs() {
  try {
    const r = await fetch(api('logs'), {cache: 'no-store'});
    if (!r.ok) return;
    const j = await r.json();
    $('logOut').textContent = (j.out || []).join('\n') || '（空）';
    $('logErr').textContent = (j.err || []).join('\n') || '（空）';
    $('logHint').textContent = '更新于 ' + new Date().toLocaleTimeString();
  } catch (e) {}
}

$('logRefresh').onclick = loadLogs;

// WebView 里 confirm()/alert() 不弹（没装 WebChromeClient），危险操作改成两步确认。
function arm(btn, label, run) {
  if (btn.dataset.armed === '1') {
    btn.dataset.armed = '';
    btn.textContent = label;
    run();
    return;
  }
  btn.dataset.armed = '1';
  btn.textContent = '再点一次确认';
  setTimeout(() => {
    if (btn.dataset.armed === '1') { btn.dataset.armed = ''; btn.textContent = label; }
  }, 5000);
}

$('restart').onclick = () => arm($('restart'), '重启服务', async () => {
  try {
    await post('service', {action: 'restart'});
    $('ctlMsg').textContent = '已发送重启指令，3 秒后自动刷新…';
    setTimeout(() => location.reload(), 3500);
  } catch (e) { $('ctlMsg').textContent = '重启失败：' + e.message; }
});

$('stop').onclick = () => arm($('stop'), '停止服务', async () => {
  try {
    await post('service', {action: 'stop'});
    $('ctlMsg').textContent = '已发送停止指令，服务正在关闭。';
  } catch (e) { $('ctlMsg').textContent = '停止失败：' + e.message; }
});

loadStatus();
loadPair();
loadLogs();
setInterval(loadStatus, 5000);
setInterval(loadPair, 3000);
