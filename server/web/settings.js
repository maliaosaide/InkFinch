// 设置页：配对窗口开关、手机轮询间隔、连接信息（全部要求 token）。
const TOKEN = new URLSearchParams(location.search).get('token') || '';
const api = p => '/api/' + p + (p.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN);

document.getElementById('back').href = '/?token=' + encodeURIComponent(TOKEN);
// 控制台是给 Mac 浏览器用的（重启/停止服务不该在手机上误触），App 里直接不显示入口。
const consoleLink = document.getElementById('consoleLink');
if (navigator.userAgent.includes('AgentDeskApp')) {
  consoleLink.parentElement.remove();
} else {
  consoleLink.href = '/server?token=' + encodeURIComponent(TOKEN);
}
// 内嵌的 Mac 窗口始终管理本机服务，不显示 Android 专用入口。
if (navigator.userAgent.includes('InkFinchMac')) {
  document.getElementById('serverInput').closest('.card').hidden = true;
  document.querySelector('a[href="agentdesk://pair"]').closest('.card').hidden = true;
}

function fmtLeft(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}

let info = null;

function paint() {
  if (!info) return;
  const pair = info.pair || {};
  const active = !!pair.active;
  document.getElementById('origin').textContent = location.origin;
  document.getElementById('ver').textContent = info.version || '?';
  document.getElementById('fp').textContent = info.tokenFp || '?';
  document.getElementById('poll').textContent = info.pollSec;
  const input = document.getElementById('pollInput');
  if (document.activeElement !== input) input.value = info.pollSec;

  const state = document.getElementById('pairState');
  const code = document.getElementById('pairCode');
  const start = document.getElementById('pairStart');
  const cancel = document.getElementById('pairCancel');
  if (active) {
    const left = pair.expires - Date.now();
    state.textContent = left > 0
      ? '配对窗口已开启，剩余 ' + fmtLeft(left) + '（已试 ' + (pair.tries || 0) + ' 次）'
      : '配对码已过期，重新开启即可';
    code.textContent = left > 0 ? pair.code : '';
    start.textContent = '重新生成';
    cancel.disabled = !(left > 0);
  } else {
    state.textContent = '当前没有开启配对窗口。';
    code.textContent = '';
    start.textContent = '开启配对';
    cancel.disabled = true;
  }
}

async function load() {
  try {
    const r = await fetch(api('info'), {cache: 'no-store'});
    if (!r.ok) return;
    info = await r.json();
    paint();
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

document.getElementById('pairStart').onclick = async () => {
  try {
    const j = await post('pair', {action: 'start'});
    if (j.pair) info.pair = j.pair;
    await load();
    paint();
  } catch (e) { alert('开启失败：' + e.message); }
};

document.getElementById('pairCancel').onclick = async () => {
  try {
    await post('pair', {action: 'cancel'});
    await load();
    paint();
  } catch (e) { alert('关闭失败：' + e.message); }
};

document.getElementById('pollSave').onclick = async () => {
  const v = parseInt(document.getElementById('pollInput').value, 10);
  const msg = document.getElementById('pollMsg');
  if (!(v >= 5 && v <= 120)) { msg.textContent = '请在 5–120 之间'; return; }
  try {
    const j = await post('config', {pollSec: v});
    msg.textContent = '已保存，手机下一轮就会按 ' + j.pollSec + ' 秒轮询。';
    await load();
    paint();
  } catch (e) { msg.textContent = '保存失败：' + e.message; }
};

// 走配对入口，旧版 App 也不会把旧凭据发到新地址或清空原配对。
document.getElementById('serverInput').value = location.origin;
document.getElementById('serverSave').onclick = () => {
  const v = document.getElementById('serverInput').value.trim().replace(/\/+$/, '');
  const msg = document.getElementById('serverMsg');
  if (!/^https?:\/\/[^\s]+$/.test(v)) {
    msg.textContent = '请填写以 http:// 或 https:// 开头的完整地址，默认格式为 http://<Mac 的局域网 IP>:8099';
    return;
  }
  if (v === location.origin) { location.href = document.getElementById('back').href; return; }
  msg.textContent = '请在手机上完成配对，取消不会更改原连接。';
  location.href = 'agentdesk://pair?addr=' + encodeURIComponent(v);
};

load();
setInterval(load, 3000);
