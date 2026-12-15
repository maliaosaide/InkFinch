// 服务端控制台：状态 / 地址 / 重启停止 / 日志。全部要 token。
const TOKEN = new URLSearchParams(location.search).get('token') || '';
const api = p => '/api/' + p + '?token=' + encodeURIComponent(TOKEN);
const $ = id => document.getElementById(id);

document.getElementById('backBoard').href = '/?token=' + encodeURIComponent(TOKEN);
document.getElementById('backSettings').href = '/settings?token=' + encodeURIComponent(TOKEN);

function fmtUptime(s) {
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? h + ' 小时 ' + m + ' 分' : m + ' 分 ' + (s % 60) + ' 秒';
}
let lastAddrs = '';
function renderAddrs(list, port) {
  const addresses = list.map(a => a.iface + ' · https://' + a.ip + ':' + port);
  const text = addresses.join('，') || '未找到局域网地址，请检查 Mac 网络连接。';
  if (text !== lastAddrs) {
    $('addrs').textContent = text;
    lastAddrs = text;
  }
}

async function loadStatus() {
  try {
    const r = await fetch(api('server'), {cache: 'no-store'});
    if (!r.ok) return;
    const st = await r.json();
    $('ver').textContent = st.version;
    $('pid').textContent = st.pid;
    $('uptime').textContent = fmtUptime(st.uptimeSec);
    $('launchd').textContent = st.launchd.loaded
      ? 'loaded · PID ' + (st.launchd.pid || '?') : '未加载';
    $('port').textContent = st.port;
    $('poll').textContent = st.pollSec;
    renderAddrs(st.lan, st.phonePort);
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
loadLogs();
setInterval(loadStatus, 5000);
