// 墨雀控制台 — 本地静态与纯逻辑测试（不启动浏览器、不联网）
// 运行：node --test macos/ConsoleTests/console.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const consoleDir = path.resolve(here, '..', 'Console');
const require = createRequire(import.meta.url);

globalThis.window = globalThis;
require(path.join(consoleDir, 'bridge.js'));
require(path.join(consoleDir, 'ui.js'));
require(path.join(consoleDir, 'views.js'));
const NS = globalThis.InkFinchConsole;
const { bridge, ui, views } = NS;

function clone(value) { return JSON.parse(JSON.stringify(value)); }

function setBridge(handler) {
  globalThis.webkit = { messageHandlers: { inkfinch: { postMessage: handler } } };
}
function clearBridge() { delete globalThis.webkit; }

function typicalSnapshot(overrides = {}) {
  return Object.assign({
    service: 'online',
    compatible: true,
    server: {
      version: '0.8.0', port: 8099, phonePort: 8100, pid: 1234,
      lan: [{ iface: 'en0', ip: '192.168.1.24' }], pollSec: 20, uptimeSec: 3720, phoneAge: 42
    },
    release: {
      version: '0.8.0', buildId: '20261215.1', bundledVersion: '0.8.0', bundledBuildId: '20261215.1',
      state: 'current', detail: '运行文件与随附服务一致。', digest: 'abc123def456', bundledDigest: 'abc123def456'
    },
    voice: {
      provider: 'qwen', installed: true,
      devices: [{ id: 'dev_0123456789abcdef', name: '我的 iPhone', createdAt: 1760000000000 }],
      installing: false, installError: null, pairing: false, fingerprint: 'abcdef1234567890'
    },
    integrations: [
      { id: 'claude', name: 'Claude Code', installed: true, version: '0.1.0', availableVersion: '0.1.0', state: 'ready', detail: '已安装 0.1.0', action: null, visible: 3, registered: 3, ready: 3, blocked: {} },
      { id: 'pi', name: 'pi', installed: true, version: '0.2.0', availableVersion: '0.2.0', state: 'ready', detail: '已加载', action: null, visible: 1, registered: 1, ready: 1, blocked: {} },
      { id: 'dsh', name: 'DSH 桌面版', installed: true, version: '0.1.0', availableVersion: '0.1.0', state: 'ready', detail: '支持聚焦与通知，不支持回复', action: null, visible: 1, registered: 1, ready: 0, blocked: {} },
      { id: 'codex', name: 'Codex 桌面版', installed: true, version: '', availableVersion: '', state: 'ready', detail: 'Codex 桌面版已连接本地 App Server', action: null, visible: 2, registered: 2, ready: 2, blocked: {}, runtime: { connected: true, loaded: true, detail: '' } },
      { id: 'vscode', name: 'VS Code', installed: true, version: '0.1.0', availableVersion: '0.1.0', state: 'ready', detail: '已安装 0.1.0', action: null, visible: 0, registered: 0, ready: 0, blocked: {} },
      { id: 'omp', name: 'OMP（Oh My Pi）', installed: true, version: '0.9.3', availableVersion: '0.9.3', state: 'ready', detail: '已安装 OMP 扩展', action: null, visible: 1, registered: 1, ready: 1, blocked: {} }
    ],
    settings: { login: false, approvalRequired: false, notifications: true }
  }, overrides);
}

function render(route, ctx) {
  return views.render(route, Object.assign({
    snap: typicalSnapshot(), pending: null, logs: { out: ['启动完成'], err: [] },
    logsLoading: false, logsError: '', logsUpdatedAt: '', logTab: 'out',
    integrationErrors: {}, pairing: null, pairExpired: false, pollDraft: null, pollError: ''
  }, ctx));
}

test('bridge sends only fixed allowlisted actions and validates values', async () => {
  const calls = [];
  setBridge(payload => { calls.push(payload); return Promise.resolve({ ok: true }); });
  try {
    assert.deepEqual(await bridge.snapshot(), { ok: true });
    await bridge.board();
    await bridge.logs();
    await bridge.integration('claude');
    await bridge.pair();
    await bridge.cancelPair();
    await bridge.revoke('dev_0123456789abcdef');
    await bridge.provider('qwen');
    await bridge.provider('deepseek');
    await bridge.installModel();
    await bridge.poll(5);
    await bridge.poll(120);
    await bridge.install();
    await bridge.start();
    await bridge.stop();
    await bridge.restart();
    await bridge.login(true);
    await bridge.login(false);
    await bridge.notifications();
    assert.deepEqual(calls, [
      { action: 'snapshot' }, { action: 'board' }, { action: 'logs' },
      { action: 'integration', value: 'claude', confirm: true },
      { action: 'pair', confirm: true },
      { action: 'cancelPair', confirm: true },
      { action: 'revoke', value: 'dev_0123456789abcdef', confirm: true },
      { action: 'provider', value: 'qwen', confirm: true },
      { action: 'provider', value: 'deepseek', confirm: true },
      { action: 'installModel', confirm: true },
      { action: 'poll', value: 5, confirm: true },
      { action: 'poll', value: 120, confirm: true },
      { action: 'install', confirm: true },
      { action: 'start', confirm: true },
      { action: 'stop', confirm: true },
      { action: 'restart', confirm: true },
      { action: 'login', value: true, confirm: true },
      { action: 'login', value: false, confirm: true },
      { action: 'notifications' }
    ]);
    for (const bad of ['', 'x'.repeat(161), null, 42]) {
      assert.throws(() => bridge.integration(bad), /集成标识无效/);
      assert.throws(() => bridge.revoke(bad), /设备标识无效/);
    }
    assert.throws(() => bridge.provider('openai'), /不支持的语音识别方式/);
    for (const bad of [4, 121, 5.5, 'abc', null, undefined]) {
      assert.throws(() => bridge.poll(bad), /5 到 120/);
    }
    assert.throws(() => bridge.login('true'), /登录项设置无效/);
    assert.equal(calls.length, 19);
  } finally { clearBridge(); }
});

test('bridge rejects safely when handler is missing or fails', async () => {
  clearBridge();
  await assert.rejects(() => bridge.snapshot(), /未连接到墨雀应用/);
  setBridge(() => Promise.reject(new Error('后台服务未响应')));
  try {
    await assert.rejects(() => bridge.snapshot(), /后台服务未响应/);
  } finally { clearBridge(); }
  setBridge(() => Promise.reject(new Error('x'.repeat(400))));
  try {
    await assert.rejects(() => bridge.snapshot(), err => err.message.length <= 301 && err.message.endsWith('…'));
  } finally { clearBridge(); }
  setBridge(() => null);
  try {
    await assert.rejects(() => bridge.snapshot(), /操作没有完成/);
  } finally { clearBridge(); }
  setBridge(() => { throw new Error('拒绝发送'); });
  try {
    await assert.rejects(() => bridge.snapshot(), /拒绝发送/);
  } finally { clearBridge(); }
});

test('ui formatting, compatibility and diagnostics', () => {
  assert.deepEqual(ui.pairingState(1000, 940000), { expired: false, remaining: 60, text: '01:00' });
  assert.deepEqual(ui.pairingState(1000, 1000000), { expired: true, remaining: 0, text: '00:00' });
  assert.equal(ui.groupFingerprint('abcdef0123456789'), 'abcd ef01 2345 6789');
  assert.equal(ui.fmtDate(0), '1970年1月1日');
  assert.equal(ui.fmtUptime(3720), '1 小时 2 分');
  assert.equal(ui.fmtPhoneAge(null), '暂无访问');

  const old = typicalSnapshot({ compatible: false, voice: null, integrations: [], release: { state: 'upgrade', version: '0.7.0', bundledVersion: '0.8.0', buildId: 'old', bundledBuildId: 'new', detail: '可从 0.7.0 更新到 0.8.0。' } });
  assert.equal(ui.canReadBoard(old), true);
  assert.equal(ui.canMutate(old), false);
  assert.equal(ui.servicePresentation(old).label, '服务运行中 · 需要更新');
  const banner = ui.updateBanner(old);
  assert.match(banner.title, /可更新到 0\.8\.0/);
  assert.equal(banner.action, 'update');
  assert.equal(ui.updateBanner(typicalSnapshot()), null);

  const stopped = typicalSnapshot({ service: 'stopped', server: null, voice: null, integrations: [], release: { state: 'unavailable', detail: '服务离线' } });
  assert.equal(ui.canReadBoard(stopped), false);
  assert.equal(ui.servicePresentation(stopped).tone, 'danger');
  const diag = ui.diagnostics(typicalSnapshot());
  assert.equal(diag.summary.pass, 7);
  const oldDiag = ui.diagnostics(old);
  assert.equal(oldDiag.checks.find(c => c.id === 'release').level, 'warn');
  assert.equal(oldDiag.checks.find(c => c.id === 'integrations').level, 'wait');
});

test('views render typical, old-service, offline and error states without raw values', () => {
  const typical = render('overview');
  assert.match(typical, /服务运行中/);
  assert.match(typical, /v0\.8\.0/);
  assert.match(typical, /Claude Code/);
  assert.doesNotMatch(typical, /undefined|NaN|\[object Object\]/);

  for (const route of ['overview', 'integrations', 'phone', 'voice', 'maintenance', 'settings']) {
    const html = render(route);
    assert.doesNotMatch(html, /undefined|NaN|\[object Object\]/, route);
    assert.match(html, /<h1 tabindex="-1" data-focus="view-title">/, route + ' heading');
  }

  // 预 0.8.0：在线但不兼容，只读，不提供语音/集成写入
  const oldSnap = typicalSnapshot({
    compatible: false, voice: null, integrations: [],
    release: { version: '0.7.0', buildId: 'old', bundledVersion: '0.8.0', bundledBuildId: 'new', state: 'upgrade', detail: '可从 0.7.0 更新到 0.8.0。' }
  });
  const oldIntegrations = render('integrations', { snap: oldSnap });
  assert.match(oldIntegrations, /后台服务需要更新/);
  assert.match(oldIntegrations, /data-action="install-service"/);
  assert.doesNotMatch(oldIntegrations, /data-action="integration"/);
  const oldVoice = render('voice', { snap: oldSnap });
  assert.match(oldVoice, /后台服务需要更新/);
  assert.match(oldVoice, /data-action="install-service"/);
  assert.doesNotMatch(oldVoice, /data-action="install-model"/);
  assert.doesNotMatch(oldVoice, /name="voice-provider"/);
  const oldSettings = render('settings', { snap: oldSnap });
  assert.match(oldSettings, /id="poll-input"[^>]*disabled/);
  assert.match(oldSettings, /id="login-toggle"/);

  // 离线：未安装允许安装；已停止允许启动；不可用都允许
  const missing = typicalSnapshot({ service: 'missing', server: null, voice: null, integrations: [] });
  const missingOverview = render('overview', { snap: missing });
  assert.match(missingOverview, /后台服务未安装/);
  assert.match(missingOverview, /data-action="install-service"/);
  const stopped = typicalSnapshot({ service: 'stopped', server: null, voice: null, integrations: [] });
  const stoppedOverview = render('overview', { snap: stopped });
  assert.match(stoppedOverview, /后台服务已停止/);
  assert.match(stoppedOverview, /data-action="start-service"/);
  const unavailable = typicalSnapshot({ service: 'unavailable', note: '服务进程未响应', server: null, voice: null, integrations: [] });
  const unavailableOverview = render('overview', { snap: unavailable });
  assert.match(unavailableOverview, /服务进程未响应/);
  assert.match(unavailableOverview, /data-action="start-service"/);
  assert.match(unavailableOverview, /data-action="install-service"/);
  const missingMaintenance = render('maintenance', { snap: missing });
  assert.match(missingMaintenance, /data-action="install-service"/);
  const stoppedMaintenance = render('maintenance', { snap: stopped });
  assert.match(stoppedMaintenance, /data-action="start-service"/);
});

test('views: localized integration action labels, blocked and pending states', () => {
  const snap = typicalSnapshot();
  snap.integrations[1] = {
    id: 'pi', name: 'pi', installed: false, version: '', availableVersion: '0.2.0',
    state: 'missing', detail: '尚未安装', action: '安装', visible: 0, registered: 0, ready: 0, blocked: {}
  };
  snap.integrations[2] = {
    id: 'dsh', name: 'DSH 桌面版', installed: true, version: '0.1.0', availableVersion: '0.2.0',
    state: 'outdated', detail: '可更新到 0.2.0', action: '更新', visible: 1, registered: 1, ready: 0, blocked: {}
  };
  snap.integrations[0].blocked = { '本机输入框已有草稿': 1, '会话忙': 2 };
  snap.integrations[3].runtime = { connected: true, loaded: 2 };
  const html = render('integrations', { snap });
  assert.match(html, /本机输入框已有草稿 × 1 · 会话忙 × 2/);
  assert.match(html, /已加载 2 个线程/);
  assert.match(html, /data-action="integration" data-id="pi"/);
  assert.match(html, />安装<\/button>/);
  assert.doesNotMatch(html, />install</i);
  assert.match(html, /data-id="dsh"/);
  assert.match(html, />更新<\/button>/);
  const pending = render('integrations', { snap, pending: { kind: 'integration', id: 'pi' } });
  assert.match(pending, /安装中…/);
  assert.match(pending, /aria-busy="true"/);
  assert.match(pending, /data-id="dsh"[^>]*disabled/);
  const errored = render('integrations', { snap, integrationErrors: { pi: '宿主忙碌，请稍后重试。' } });
  assert.match(errored, /操作未完成/);
  assert.match(errored, /宿主忙碌，请稍后重试。/);
  assert.match(errored, /data-retry="1"/);
});

test('views: OMP uses its own monogram and is installable from the console', () => {
  const snap = typicalSnapshot();
  const omp = snap.integrations.find(item => item.id === 'omp');
  assert.equal(ui.MONOGRAMS.omp, 'OMP');
  assert.equal(ui.SHORT_NAMES.omp, 'OMP');
  let html = render('integrations', { snap });
  assert.match(html, /id="integration-row-omp"/);
  assert.match(html, />OMP（Oh My Pi）</);
  assert.match(html, />OMP<\/span>/);
  assert.match(html, /已安装 · 0\.9\.3/);
  // pi 的安装按钮与 OMP 的安装按钮各自独立，互不借用宿主 ID。
  Object.assign(omp, { installed: false, version: '', state: 'missing', action: '安装' });
  Object.assign(snap.integrations.find(item => item.id === 'pi'), { installed: false, version: '', state: 'missing', action: '安装' });
  html = render('integrations', { snap });
  assert.match(html, /data-action="integration" data-id="omp"/);
  assert.match(html, /data-action="integration" data-id="pi"/);
});

test('views: pairing code appears only after explicit active pairing', () => {
  const withoutPair = render('phone');
  assert.doesNotMatch(withoutPair, /482913/);
  assert.match(withoutPair, /data-action="pair"/);
  assert.match(withoutPair, /生成配对码/);
  assert.doesNotMatch(withoutPair, /pair-preview|仅预览|••••/);

  const active = render('phone', {
    pairing: {
      code: '482913', fingerprint: 'abcdef0123456789',
      expires: Math.floor(Date.now() / 1000) + 119,
      lan: [{ iface: 'en0', ip: '192.168.1.24' }]
    }
  });
  assert.match(active, /482913/);
  assert.match(active, /abcd ef01 2345 6789/);
  assert.match(active, /https:\/\/192\.168\.1\.24:8100/);
  assert.match(active, /data-action="pair-cancel"/);
  assert.match(active, /id="pair-expiry-value"/);

  const expired = render('phone', {
    pairing: { code: '482913', fingerprint: 'abcdef', expires: Math.floor(Date.now() / 1000) - 2, lan: [] }
  });
  assert.doesNotMatch(expired, /482913/);
  assert.match(expired, /配对码已过期/);

  const external = render('phone', {
    snap: typicalSnapshot({ voice: Object.assign(clone(typicalSnapshot().voice), { pairing: true }) })
  });
  assert.doesNotMatch(external, /482913/);
  assert.match(external, /配对窗口已开启/);
  assert.match(external, /data-action="pair-cancel"/);
});

test('views: settings poll draft and error stay in the field', () => {
  const html = render('settings', { pollDraft: '45', pollError: '请输入 5 到 120 之间的整数。' });
  assert.match(html, /id="poll-input"[^>]*value="45"/);
  assert.match(html, /aria-invalid="true"/);
  assert.match(html, /请输入 5 到 120 之间的整数。/);
  const base = render('settings');
  assert.match(base, /id="poll-input"[^>]*value="20"/);
  assert.match(base, /name="login-setting"/);
  assert.match(base, /data-action="check-notifications"/);
});

test('views: logs, errors and dynamic text are escaped', () => {
  const snap = typicalSnapshot();
  snap.integrations[0].name = '<img src=x onerror="boom">';
  snap.integrations[0].detail = '</span><script>alert(1)</script>';
  snap.voice.devices[0].name = '<b>设备</b>';
  snap.note = '<svg onload=alert(1)>';
  snap.collectError = '<script>x</script>';
  const html = render('overview', { snap });
  assert.doesNotMatch(html, /<img src=x/);
  assert.doesNotMatch(html, /<script>/);
  assert.doesNotMatch(html, /<svg onload/);
  assert.match(html, /&lt;img src=x onerror=&quot;boom&quot;&gt;/);
  const logs = render('maintenance', { snap, logs: { out: ['<b>line</b>'], err: ['<i>err</i>'] }, logTab: 'err' });
  assert.match(logs, /&lt;i&gt;err&lt;\/i&gt;/);
  assert.doesNotMatch(logs, /<i>err<\/i>/);
  const failed = render('maintenance', { snap, logsError: '<error>' });
  assert.match(failed, /日志读取失败/);
  assert.doesNotMatch(failed, /<error>/);
});

test('static: CSP, local assets only and no preview/demo artifacts', () => {
  const html = readFileSync(path.join(consoleDir, 'index.html'), 'utf8');
  const css = readFileSync(path.join(consoleDir, 'styles.css'), 'utf8');
  const app = readFileSync(path.join(consoleDir, 'app.js'), 'utf8');
  const viewsSrc = readFileSync(path.join(consoleDir, 'views.js'), 'utf8');
  const uiSrc = readFileSync(path.join(consoleDir, 'ui.js'), 'utf8');
  const bridgeSrc = readFileSync(path.join(consoleDir, 'bridge.js'), 'utf8');

  assert.match(html, /http-equiv="Content-Security-Policy"/);
  const csp = html.match(/content="(default-src[^"]+)"/)[1];
  assert.match(csp, /default-src 'none'/);
  assert.match(csp, /script-src 'self' file:/);
  assert.doesNotMatch(csp, /script-src[^;]*unsafe-inline|unsafe-eval/);
  assert.match(csp, /style-src 'self' file: 'unsafe-inline'/);
  assert.match(csp, /connect-src 'none'/);
  assert.match(csp, /frame-src 'self' file:/);
  assert.match(csp, /object-src 'none'/);
  assert.match(csp, /base-uri 'none'/);
  assert.match(csp, /form-action 'none'/);

  const scripts = [...html.matchAll(/<script[^>]+src="([^"]+)"/g)].map(m => m[1]);
  assert.deepEqual(scripts, ['bridge.js', 'ui.js', 'views.js', 'app.js']);
  assert.doesNotMatch(html, /(?:src|href)=["']https?:/i);
  assert.doesNotMatch(html, /原型预览|示例数据|proto-bar|sample-chip|data-fixture/);
  assert.doesNotMatch(html.replace(/xmlns="http:\/\/www\.w3\.org\/2000\/svg"/g, ''), /https?:\/\//);
  assert.doesNotMatch(css, /@import|url\(\s*["']?https?:/i);
  assert.doesNotMatch(css, /url\(/); // 不使用任何外部或内嵌资源

  const allJs = [app, viewsSrc, uiSrc, bridgeSrc].join('\n');
  assert.doesNotMatch(allJs, /\bfetch\s*\(|XMLHttpRequest|WebSocket|sendBeacon|EventSource|import\s*\(/);
  assert.doesNotMatch(allJs, /\beval\s*\(|new\s+Function\s*\(|localStorage|sessionStorage|document\.cookie/);
  assert.doesNotMatch(app + viewsSrc, /原型预览|示例数据|sample-|data-fixture|仅预览/);
  assert.doesNotMatch(app + viewsSrc, /https?:\/\/[a-z0-9]/i);

  assert.equal((html.match(/class="nav-item"/g) || []).length, 7);
  for (const route of ['overview', 'board', 'integrations', 'phone', 'voice', 'maintenance', 'settings']) {
    assert.match(html, new RegExp('href="#' + route + '"'));
  }
  assert.match(html, /<iframe id="board-frame" sandbox="allow-scripts" src="board\/index\.html"/);
  assert.match(app, /event\.source !== frame\.contentWindow/);
  assert.match(app, /data\.type === 'boardReady'/);
  assert.match(app, /data\.type === 'boardSettings'/);
  assert.match(app, /postMessage\(message, '\*'\)/);
});

test('views: blocked release offers no unsafe update action', () => {
  const blocked = typicalSnapshot({
    compatible: false, voice: null, integrations: [],
    release: {
      version: '0.7.0', buildId: 'old', bundledVersion: '0.8.0', bundledBuildId: 'new',
      state: 'blocked', detail: '运行目录已被修改或清单损坏，未覆盖。'
    }
  });
  const overview = render('overview', { snap: blocked });
  assert.match(overview, /服务更新已暂缓/);
  assert.match(overview, /查看原因/);
  const integrations = render('integrations', { snap: blocked });
  assert.doesNotMatch(integrations, /data-action="install-service"/);
  assert.match(integrations, /运行目录已被修改或清单损坏/);
  const maintenance = render('maintenance', { snap: blocked });
  assert.match(maintenance, /更新已暂缓/);
  assert.doesNotMatch(maintenance, /data-action="install-service"/);
});

test('views: charts include direct labels, tooltip and table alternative', () => {
  const html = render('overview');
  assert.match(html, /viz-row/);
  assert.match(html, /style="width:\d+%"/);
  assert.match(html, /data-tip="Claude Code：可见 3 · 可回复 3 · 已注册 3"/);
  assert.match(html, /<details class="viz-table"><summary>以表格查看计数<\/summary>/);
  assert.match(html, /<table><caption class="sr-only">各集成会话计数<\/caption>/);
  assert.match(html, /aria-label="Claude Code：3 个可见会话，3 个可回复。前往集成"/);
});
