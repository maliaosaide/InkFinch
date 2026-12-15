// Mac 本机看板的后台轮询设置。
const TOKEN = new URLSearchParams(location.search).get('token') || '';
const api = path => '/api/' + path + '?token=' + encodeURIComponent(TOKEN);
const input = document.getElementById('pollInput');
const msg = document.getElementById('pollMsg');

document.getElementById('back').href = '/?token=' + encodeURIComponent(TOKEN);
document.getElementById('consoleLink').href = '/server?token=' + encodeURIComponent(TOKEN);

function paint(info) {
  document.getElementById('poll').textContent = info.pollSec;
  input.value = info.pollSec;
}

async function load() {
  try {
    const r = await fetch(api('info'), {cache: 'no-store'});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const info = await r.json();
    document.getElementById('ver').textContent = info.version;
    paint(info);
  } catch (e) {
    msg.textContent = '读取失败：' + e.message;
  }
}

document.getElementById('pollSave').onclick = async () => {
  const pollSec = Number(input.value);
  if (!Number.isInteger(pollSec) || pollSec < 5 || pollSec > 120) {
    msg.textContent = '请输入 5 到 120 之间的整数';
    return;
  }
  try {
    const r = await fetch(api('config'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({pollSec}),
    });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    paint(await r.json());
    msg.textContent = '已保存，手机下一次后台轮询时生效。';
  } catch (e) {
    msg.textContent = '保存失败：' + e.message;
  }
};

load();
