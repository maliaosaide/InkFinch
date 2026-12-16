// 墨雀控制台 — 无头 Chrome + mock 桥接集成测试（不联网、不写真实数据）
// 运行：node --test macos/ConsoleTests/ui.test.mjs
import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { cpSync, mkdirSync, mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { tmpdir } from 'node:os';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const consoleDir = path.resolve(here, '..', 'Console');
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const verifyDir = mkdtempSync(path.join(tmpdir(), 'inkfinch-console-'));
const siteDir = path.join(verifyDir, 'site');
const shotsDir = process.env.CONSOLE_SCREENSHOTS;
const CHROME = process.env.CONSOLE_CHROME || process.env.CHROME_PATH ||
  (process.platform === 'darwin' ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : '/usr/bin/google-chrome');

let browser;

function clone(value) { return JSON.parse(JSON.stringify(value)); }

function typicalSnapshot(overrides = {}) {
  return Object.assign({
    service: 'online',
    compatible: true,
    server: {
      version: '0.8.0', port: 8099, phonePort: 8100, pid: 1234,
      lan: [{ iface: 'en0', ip: '192.168.1.24' }, { iface: 'en1', ip: '10.20.0.8' }],
      pollSec: 20, uptimeSec: 8040, phoneAge: 42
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
      { id: 'claude', name: 'Claude Code', installed: true, version: '0.1.0', availableVersion: '0.1.0', state: 'ready', detail: '已安装 0.1.0，磁盘文件与服务自带的一致', action: null, visible: 3, registered: 3, ready: 3, blocked: {} },
      { id: 'pi', name: 'pi', installed: true, version: '0.2.0', availableVersion: '0.2.0', state: 'ready', detail: 'pi 扩展已加载', action: null, visible: 1, registered: 1, ready: 1, blocked: {} },
      { id: 'dsh', name: 'DSH 桌面版', installed: true, version: '0.1.0', availableVersion: '0.1.0', state: 'ready', detail: '支持聚焦与通知，不支持回复', action: null, visible: 1, registered: 1, ready: 0, blocked: {} },
      { id: 'codex', name: 'Codex 桌面版', installed: true, version: '', availableVersion: '', state: 'ready', detail: 'Codex 桌面版已连接本地 App Server', action: null, visible: 2, registered: 2, ready: 2, blocked: {}, runtime: { connected: true, loaded: true, detail: '' } },
      { id: 'vscode', name: 'VS Code', installed: true, version: '0.1.0', availableVersion: '0.1.0', state: 'ready', detail: '已安装 0.1.0', action: null, visible: 0, registered: 0, ready: 0, blocked: {} },
      { id: 'omp', name: 'OMP（Oh My Pi）', installed: true, version: '0.9.3', availableVersion: '0.9.3', state: 'ready', detail: '已安装 OMP 扩展', action: null, visible: 1, registered: 1, ready: 1, blocked: {} }
    ],
    settings: { login: false, approvalRequired: false, notifications: true }
  }, overrides);
}

function oldSnapshot() {
  return typicalSnapshot({
    compatible: false,
    voice: null,
    integrations: [],
    server: { version: '0.7.0', port: 8099, phonePort: 8100, pid: 1234, lan: [{ iface: 'en0', ip: '192.168.1.24' }], pollSec: 20, uptimeSec: 3600, phoneAge: 600 },
    release: {
      version: '0.7.0', buildId: '20261101.1', bundledVersion: '0.8.0', bundledBuildId: '20261215.1',
      state: 'upgrade', detail: '可从 0.7.0 更新到 0.8.0。', digest: 'old123', bundledDigest: 'new456'
    }
  });
}

function stoppedSnapshot() {
  return {
    service: 'stopped', compatible: false, server: null, voice: null, integrations: [],
    release: { version: null, buildId: null, bundledVersion: '0.8.0', bundledBuildId: '20261215.1', state: 'unavailable', detail: '未找到可用的随附服务。', digest: null, bundledDigest: 'new456' },
    settings: { login: true, approvalRequired: false, notifications: false }
  };
}

function missingSnapshot() {
  const snap = stoppedSnapshot();
  snap.service = 'missing';
  snap.release = { version: null, buildId: null, bundledVersion: '0.8.0', bundledBuildId: '20261215.1', state: 'upgrade', detail: '可安装 0.8.0。', digest: null, bundledDigest: 'new456' };
  return snap;
}

function mockInit(cfg) {
  const clone = value => JSON.parse(JSON.stringify(value));
  window.__bridgeCalls = [];
  window.__mock = {
    snapshot: clone(cfg.snapshot),
    board: clone(cfg.board || { rows: [] }),
    logs: clone(cfg.logs || { out: [], err: [] }),
    failures: Object.assign({}, cfg.failures || {}),
    delays: Object.assign({}, cfg.delays || {}),
    pairTtlMs: cfg.pairTtlMs || 120000,
    pairCode: cfg.pairCode || '482913',
    pairFingerprint: cfg.pairFingerprint || 'abcdef0123456789',
    afterInstall: cfg.afterInstall ? clone(cfg.afterInstall) : null,
    afterStart: cfg.afterStart ? clone(cfg.afterStart) : null
  };
  window.webkit = {
    messageHandlers: {
      inkfinch: {
        postMessage(payload) {
          window.__bridgeCalls.push(clone(payload));
          const mock = window.__mock;
          const delay = Number(mock.delays[payload.action] || 0);
          return new Promise((resolve, reject) => {
            setTimeout(() => {
              try {
                const action = payload.action;
                if (mock.failures[action]) { reject(new Error(mock.failures[action])); return; }
                if (action === 'snapshot') { resolve(clone(mock.snapshot)); return; }
                if (action === 'board') { resolve(clone(mock.board)); return; }
                if (action === 'logs') { resolve(clone(mock.logs)); return; }
                if (action === 'pair') {
                  if (mock.snapshot.voice) mock.snapshot.voice.pairing = true;
                  resolve({
                    code: mock.pairCode,
                    fingerprint: mock.pairFingerprint,
                    expires: Math.floor(Date.now() / 1000) + Math.max(1, Math.round(mock.pairTtlMs / 1000)),
                    lan: clone(mock.snapshot.server ? mock.snapshot.server.lan : [])
                  });
                  return;
                }
                if (action === 'cancelPair') {
                  if (mock.snapshot.voice) mock.snapshot.voice.pairing = false;
                  resolve(clone(mock.snapshot.voice || {}));
                  return;
                }
                if (action === 'revoke') {
                  if (mock.snapshot.voice && Array.isArray(mock.snapshot.voice.devices)) {
                    mock.snapshot.voice.devices = mock.snapshot.voice.devices.filter(d => d.id !== payload.value);
                  }
                  resolve(clone(mock.snapshot.voice || {}));
                  return;
                }
                if (action === 'provider') {
                  if (mock.snapshot.voice) mock.snapshot.voice.provider = payload.value;
                  resolve(clone(mock.snapshot.voice || {}));
                  return;
                }
                if (action === 'installModel') {
                  if (mock.snapshot.voice) {
                    mock.snapshot.voice.installing = true;
                    mock.snapshot.voice.installError = null;
                  }
                  resolve(clone(mock.snapshot.voice || {}));
                  return;
                }
                if (action === 'login') {
                  if (!mock.snapshot.settings) mock.snapshot.settings = {};
                  mock.snapshot.settings.login = payload.value === true;
                  resolve({ settings: clone(mock.snapshot.settings) });
                  return;
                }
                if (action === 'notifications') {
                  resolve({ notifications: !!(mock.snapshot.settings && mock.snapshot.settings.notifications) });
                  return;
                }
                if (action === 'poll') {
                  if (!mock.snapshot.server) mock.snapshot.server = {};
                  mock.snapshot.server.pollSec = payload.value;
                  resolve({ pollSec: payload.value });
                  return;
                }
                if (action === 'integration') {
                  resolve({ message: '已完成。' });
                  return;
                }
                if (action === 'install') {
                  if (mock.afterInstall) mock.snapshot = clone(mock.afterInstall);
                  resolve({ service: mock.snapshot.service || 'online', note: '' });
                  return;
                }
                if (action === 'start') {
                  if (mock.afterStart) mock.snapshot = clone(mock.afterStart);
                  else mock.snapshot.service = 'online';
                  resolve({ service: mock.snapshot.service || 'online' });
                  return;
                }
                if (action === 'stop') {
                  const old = mock.snapshot;
                  mock.snapshot = {
                    service: 'stopped', compatible: false, server: null, voice: null, integrations: [],
                    release: { version: null, buildId: null, bundledVersion: '0.8.0', bundledBuildId: '20261215.1', state: 'unavailable', detail: '服务已停止。', digest: null, bundledDigest: 'new456' },
                    settings: clone(old.settings || {})
                  };
                  resolve({ service: 'stopped' });
                  return;
                }
                if (action === 'restart') {
                  resolve({ service: mock.snapshot.service || 'online' });
                  return;
                }
                resolve({});
              } catch (error) { reject(error); }
            }, delay);
          });
        }
      }
    }
  };
}

function prepareSite() {
  mkdirSync(path.join(siteDir, 'board'), { recursive: true });
  if (shotsDir) mkdirSync(shotsDir, { recursive: true });
  for (const file of ['index.html', 'styles.css', 'bridge.js', 'ui.js', 'views.js', 'app.js']) {
    cpSync(path.join(consoleDir, file), path.join(siteDir, file));
  }
  writeFileSync(path.join(siteDir, 'board', 'index.html'), `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>看板测试桩</title></head>
<body>
<p id="status">waiting</p>
<button id="settings" type="button">打开设置</button>
<script>
window.__msgs = [];
window.addEventListener('message', function (event) {
  var data = event.data;
  if (!data || typeof data !== 'object') return;
  window.__msgs.push(data);
  if (data.type === 'snapshot' && Array.isArray(data.rows)) {
    document.getElementById('status').textContent = 'rows:' + data.rows.length + ':' + data.rows.map(function (r) { return r.id; }).join(',');
  } else if (data.type === 'connection') {
    document.getElementById('status').textContent = 'offline:' + data.message;
  }
});
document.getElementById('settings').addEventListener('click', function () {
  parent.postMessage({ type: 'boardSettings' }, '*');
});
parent.postMessage({ type: 'boardReady' }, '*');
</script>
</body></html>`);
}

const siteUrl = pathToFileURL(path.join(siteDir, 'index.html')).href;

async function openPage(cfg, viewport) {
  const context = await browser.newContext({ viewport: viewport || { width: 1120, height: 740 }, locale: 'zh-CN' });
  const page = await context.newPage();
  const errors = [];
  const requests = [];
  page.on('pageerror', error => errors.push('pageerror: ' + error.message));
  page.on('console', message => {
    if (message.type() === 'error') errors.push('console: ' + message.text());
  });
  page.on('request', request => requests.push(request.url()));
  await page.addInitScript(mockInit, cfg);
  await page.goto(siteUrl);
  return { context, page, errors, requests };
}

async function closePage(session, errors) {
  try { await session.page.close(); } catch (error) { /* ignore */ }
  try { await session.context.close(); } catch (error) { /* ignore */ }
  assert.deepEqual(errors || session.errors, [], 'unexpected page/console errors');
  for (const url of session.requests) {
    assert.ok(url.startsWith('file://'), 'unexpected network request: ' + url);
  }
}

async function waitFor(fn, timeout) {
  const deadline = Date.now() + (timeout || 3000);
  let last;
  while (Date.now() < deadline) {
    last = await fn();
    if (last) return last;
    await new Promise(resolve => setTimeout(resolve, 40));
  }
  throw new Error('waitFor timeout');
}

async function shot(page, name) {
  if (shotsDir) await page.screenshot({ path: path.join(shotsDir, name + '.png') });
}

before(async () => {
  prepareSite();
  browser = await chromium.launch({
    executablePath: CHROME,
    headless: true
  });
});

after(async () => {
  if (browser) await browser.close();
  rmSync(verifyDir, { recursive: true, force: true });
});

test('routes, hash changes, keyboard focus and responsive screenshots', async () => {
  const session = await openPage({ snapshot: typicalSnapshot(), logs: { out: ['2026-12-15 启动完成'], err: ['warn line'] } });
  const { page } = session;
  try {
    await page.waitForSelector('.hero');
    assert.equal(await page.evaluate(() => innerWidth + 'x' + innerHeight), '1120x740');
    assert.equal(await page.locator('.nav-item').count(), 7);
    assert.equal(await page.locator('#view h1').textContent(), '概览');
    await shot(page, 'desktop-overview');

    // 跳转链接可用键盘到达并把焦点移到主内容
    await page.focus('.skip-link');
    await page.keyboard.press('Enter');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'main');

    // 键盘激活导航并切换路由
    await page.focus('a[data-route="integrations"]');
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => document.querySelector('#view h1')?.textContent === '集成');
    assert.equal(await page.evaluate(() => location.hash), '#integrations');
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute('data-focus')), 'view-title');

    // hash 直接变化
    await page.evaluate(() => { location.hash = 'phone'; });
    await page.waitForFunction(() => document.querySelector('#view h1')?.textContent === '手机与设备');
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute('data-focus')), 'view-title');

    // 七个路由逐一可渲染
    const labels = { voice: '语音识别', maintenance: '维护', settings: '设置', overview: '概览' };
    for (const route of ['voice', 'maintenance', 'settings', 'overview']) {
      await page.click('a[data-route="' + route + '"]');
      await page.waitForFunction(expected => document.querySelector('#view h1')?.textContent === expected, labels[route]);
    }
    await page.click('a[data-route="board"]');
    await page.waitForFunction(() => !document.getElementById('board-stage').hidden && document.getElementById('view').hidden);
    assert.equal(await page.evaluate(() => location.hash), '#board');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'board-stage');
    await page.frameLocator('#board-frame').locator('#status').waitFor();

    // 每个页面无横向溢出
    await page.setViewportSize({ width: 1120, height: 740 });
    for (const route of ['overview', 'integrations', 'phone', 'voice', 'maintenance', 'settings']) {
      await page.click('a[data-route="' + route + '"]');
      await page.waitForTimeout(60);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert.ok(overflow <= 0, route + ' horizontal overflow ' + overflow);
    }

    // 窄屏 760x480
    await page.setViewportSize({ width: 760, height: 480 });
    await page.click('a[data-route="overview"]');
    await page.waitForTimeout(80);
    assert.equal(await page.evaluate(() => innerWidth + 'x' + innerHeight), '760x480');
    const narrowOverflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(narrowOverflow <= 0, 'narrow overflow ' + narrowOverflow);
    await shot(page, 'narrow-overview');
    await page.click('a[data-route="settings"]');
    await page.waitForTimeout(80);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    await shot(page, 'narrow-settings');
  } finally { await closePage(session); }
});

test('integrations: confirm modal, focus trap, double submit guard, inline error and retry', async () => {
  const snap = typicalSnapshot();
  snap.integrations[1] = { id: 'pi', name: 'pi', installed: false, version: '', availableVersion: '0.2.0', state: 'missing', detail: '尚未安装；可安装 pi 扩展。', action: '安装', visible: 0, registered: 0, ready: 0, blocked: {} };
  snap.integrations[2] = { id: 'dsh', name: 'DSH 桌面版', installed: true, version: '0.1.0', availableVersion: '0.2.0', state: 'outdated', detail: '可更新到 0.2.0', action: '更新', visible: 1, registered: 1, ready: 0, blocked: {} };
  snap.integrations[3] = { id: 'codex', name: 'Codex 桌面版', installed: true, version: '', availableVersion: '', state: 'unavailable', detail: '已配置在磁盘，等待宿主启动。', action: null, visible: 0, registered: 0, ready: 0, blocked: {} };
  const session = await openPage({ snapshot: snap, delays: { integration: 220 }, failures: {} });
  const { page } = session;
  try {
    await page.waitForSelector('.hero');
    await page.click('a[data-route="integrations"]');
    await page.waitForSelector('#integration-row-pi');
    await shot(page, 'desktop-integrations');

    const trigger = page.locator('[data-action="integration"][data-id="pi"]');
    await trigger.click();
    await page.waitForSelector('.modal');
    assert.match(await page.locator('#modal-title').textContent(), /安装「pi」？/);
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute('data-focus')), 'modal-cancel');
    // 焦点限制在对话框内
    await page.keyboard.press('Shift+Tab');
    assert.ok(await page.evaluate(() => !!document.activeElement.closest('.modal')));
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('.modal').count(), 0);
    assert.equal((await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'integration').length, 0);
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute('data-focus')), 'int-action-pi');

    await trigger.click();
    await page.waitForSelector('.modal');
    await page.click('[data-modal-confirm]');
    await page.waitForSelector('#integration-row-pi .row-status');
    await page.evaluate(() => document.querySelector('[data-action="integration"][data-id="pi"]').click());
    await page.click('[data-action="integration"][data-id="pi"]', { force: true }).catch(() => {});
    await page.waitForFunction(() => window.__bridgeCalls.filter(c => c.action === 'integration').length >= 1);
    await page.waitForTimeout(320);
    const callsAfterPi = await page.evaluate(() => window.__bridgeCalls.filter(c => c.action === 'integration'));
    assert.equal(callsAfterPi.length, 1, 'double click must not submit twice');
    assert.deepEqual(callsAfterPi[0], { action: 'integration', value: 'pi', confirm: true });
    assert.ok((await page.locator('.toast-region').textContent()).length > 0);

    // 失败提示与重试（重试直接执行）
    await page.evaluate(() => { window.__mock.failures.integration = '宿主忙碌，请稍后重试。'; });
    await page.click('[data-action="integration"][data-id="dsh"]');
    await page.waitForSelector('.modal');
    await page.click('[data-modal-confirm]');
    await page.waitForSelector('#integration-row-dsh .row-error');
    assert.match(await page.locator('#integration-row-dsh .row-error').textContent(), /宿主忙碌，请稍后重试。/);
    await page.evaluate(() => { delete window.__mock.failures.integration; });
    await page.click('[data-action="integration"][data-id="dsh"][data-retry="1"]');
    await page.waitForFunction(() => window.__bridgeCalls.filter(c => c.action === 'integration').length >= 3);
    await page.waitForTimeout(260);
    assert.equal(await page.locator('#integration-row-dsh .row-error').count(), 0);
    assert.equal(await page.locator('.modal').count(), 0);
  } finally { await closePage(session); }
});

test('pre-0.8 online service: read-only views, board allowed, banner update with confirmation', async () => {
  const old = oldSnapshot();
  const session = await openPage({
    snapshot: old,
    afterInstall: typicalSnapshot(),
    board: { rows: [{ id: 'row-1', kind: 'CC', state: 'running' }] },
    logs: { out: ['旧版服务日志'], err: [] }
  });
  const { page } = session;
  try {
    await page.waitForSelector('.hero');
    assert.match(await page.locator('#global-banner').textContent(), /后台服务可更新到 0\.8\.0/);
    assert.match(await page.locator('.hero').textContent(), /服务运行中 · 需要更新/);
    await shot(page, 'desktop-incompatible');

    await page.click('a[data-route="integrations"]');
    await page.waitForFunction(() => document.querySelector('#view h1')?.textContent === '集成');
    assert.match(await page.locator('#view').textContent(), /后台服务需要更新/);
    assert.equal(await page.locator('[data-action="integration"]').count(), 0);
    assert.equal(await page.locator('#global-banner [data-action="install-service"]').count(), 1);

    await page.click('a[data-route="voice"]');
    await page.waitForFunction(() => document.querySelector('#view h1')?.textContent === '语音识别');
    assert.match(await page.locator('#view').textContent(), /后台服务需要更新/);
    assert.equal(await page.locator('input[name="voice-provider"]').count(), 0);
    assert.equal(await page.locator('[data-action="install-model"]').count(), 0);

    await page.click('a[data-route="phone"]');
    await page.waitForFunction(() => document.querySelector('#view h1')?.textContent === '手机与设备');
    assert.match(await page.locator('#view').textContent(), /后台服务需要更新/);
    assert.equal(await page.locator('[data-action="pair"]').isDisabled(), true);

    await page.click('a[data-route="settings"]');
    await page.waitForFunction(() => document.querySelector('#view h1')?.textContent === '设置');
    assert.equal(await page.locator('#poll-input').isDisabled(), true);
    assert.equal(await page.locator('#login-toggle').isDisabled(), false);

    // 预 0.8 仍允许看板和日志
    await page.click('a[data-route="board"]');
    await page.frameLocator('#board-frame').locator('#status').waitFor();
    await waitFor(async () => (await page.frameLocator('#board-frame').locator('#status').textContent()).startsWith('rows:1:row-1'));
    await page.click('a[data-route="maintenance"]');
    await page.waitForFunction(() => document.querySelector('.log-view')?.textContent.includes('旧版服务日志'));

    // 全局横幅升级：先取消，再确认
    await page.click('a[data-route="overview"]');
    await page.waitForSelector('[data-focus="banner-update"]');
    await page.click('[data-focus="banner-update"]');
    await page.waitForSelector('.modal');
    assert.match(await page.locator('#modal-title').textContent(), /更新后台服务到 0\.8\.0？/);
    await page.keyboard.press('Escape');
    assert.equal((await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'install').length, 0);
    await page.click('[data-focus="banner-update"]');
    await page.waitForSelector('.modal');
    await page.click('[data-modal-confirm]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'install').length === 1);
    await waitFor(async () => (await page.locator('.hero').textContent()).includes('服务运行中') && !(await page.locator('.hero').textContent()).includes('需要更新'));
    assert.equal(await page.locator('#global-banner').isVisible(), false);
    await page.click('a[data-route="integrations"]');
    await page.waitForSelector('#integration-row-claude');
  } finally { await closePage(session); }
});

test('offline: missing allows install, stopped allows start, board shows offline message', async () => {
  // 未安装：概览与维护都能安装
  const missing = missingSnapshot();
  const missingSession = await openPage({ snapshot: missing, afterInstall: typicalSnapshot() });
  try {
    const { page } = missingSession;
    await page.waitForSelector('.hero');
    assert.match(await page.locator('.hero').textContent(), /后台服务未安装/);
    await shot(page, 'desktop-offline-missing');
    await page.click('[data-focus="hero-install"]');
    await page.waitForSelector('.modal');
    assert.match(await page.locator('#modal-title').textContent(), /安装墨雀后台服务？/);
    await page.click('[data-modal-confirm]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'install').length === 1);
    await waitFor(async () => (await page.locator('.hero').textContent()).includes('服务运行中'));
  } finally { await closePage(missingSession); }

  // 已停止：启动无需确认；看板收到离线连接消息
  const stoppedSession = await openPage({ snapshot: stoppedSnapshot(), afterStart: typicalSnapshot(), board: { rows: [] } });
  try {
    const { page } = stoppedSession;
    await page.waitForSelector('.hero');
    assert.match(await page.locator('.hero').textContent(), /后台服务已停止/);
    await page.click('a[data-route="board"]');
    await page.waitForFunction(() => location.hash === '#board');
    await waitFor(async () => (await page.frameLocator('#board-frame').locator('#status').textContent()).startsWith('offline:后台服务已停止'));
    const boardCalls = (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'board');
    assert.equal(boardCalls.length, 0);
    const msgs = await page.frameLocator('#board-frame').locator('body').evaluate(() => window.__msgs);
    assert.equal(msgs[msgs.length - 1].type, 'connection');
    assert.equal(msgs[msgs.length - 1].online, false);
    assert.deepEqual(Object.keys(msgs[msgs.length - 1]).sort(), ['message', 'online', 'type']);

    await page.click('a[data-route="overview"]');
    await page.waitForSelector('[data-focus="hero-start"]');
    await page.click('[data-focus="hero-start"]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'start').length === 1);
    await waitFor(async () => (await page.locator('.hero').textContent()).includes('服务运行中'));
    assert.equal(await page.locator('.modal').count(), 0);
  } finally { await closePage(stoppedSession); }
});

test('settings: poll validation, auto refresh keeps input focus/value, login and notifications', async () => {
  const session = await openPage({ snapshot: typicalSnapshot(), delays: { poll: 120 } });
  const { page } = session;
  try {
    await page.waitForSelector('.hero');
    await page.click('a[data-route="settings"]');
    await page.waitForSelector('#poll-input');
    await shot(page, 'desktop-settings');

    // 自动刷新期间不覆盖输入值、不丢焦点
    await page.focus('#poll-input');
    await page.fill('#poll-input', '45');
    await page.evaluate(() => {
      window.__mock.snapshot.note = '后台状态备注';
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await page.waitForFunction(() => document.getElementById('global-banner').textContent.includes('后台状态备注'));
    assert.equal(await page.inputValue('#poll-input'), '45');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'poll-input');

    // 非法值校验
    await page.fill('#poll-input', '4');
    await page.press('#poll-input', 'Enter');
    await page.waitForSelector('#poll-error:not([hidden])');
    assert.match(await page.locator('#poll-error').textContent(), /5 到 120/);
    assert.equal(await page.locator('#poll-input').getAttribute('aria-invalid'), 'true');
    assert.equal((await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'poll').length, 0);

    await page.fill('#poll-input', '130');
    await page.press('#poll-input', 'Enter');
    assert.match(await page.locator('#poll-error').textContent(), /5 到 120/);

    await page.fill('#poll-input', '45');
    await page.press('#poll-input', 'Enter');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'poll').length === 1);
    await waitFor(async () => (await page.locator('.toast-region').textContent()).includes('45 秒'));
    assert.equal(await page.inputValue('#poll-input'), '45');
    assert.equal(await page.locator('#poll-error').isVisible(), false);

    // 登录项开关
    await page.click('.switch');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'login').length === 1);
    await waitFor(async () => (await page.locator('#login-toggle').isChecked()) && (await page.locator('.switch').textContent()).includes('已开启'));
    const loginCalls = await page.evaluate(() => window.__bridgeCalls.filter(c => c.action === 'login'));
    assert.deepEqual(loginCalls[0], { action: 'login', value: true, confirm: true });

    await page.evaluate(() => { window.__mock.failures.login = '登录项未更改，请检查系统设置'; });
    await page.click('.switch');
    await waitFor(async () => (await page.locator('.toast-region').textContent()).includes('登录项未更改'));
    assert.equal(await page.locator('#login-toggle').isChecked(), true);

    // 打开系统设置，从下一次快照读取实际通知权限
    await page.evaluate(() => { window.__mock.snapshot.settings.notifications = false; });
    await page.click('[data-action="check-notifications"]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'notifications').length === 1);
    await waitFor(async () => (await page.locator('.settings-control .badge').textContent()).includes('未允许'));
  } finally { await closePage(session); }
});

test('phone pairing: explicit code, cancel, route dismissal and timeout', async () => {
  const session = await openPage({ snapshot: typicalSnapshot() });
  const { page } = session;
  try {
    await page.waitForSelector('.hero');
    await page.click('a[data-route="phone"]');
    await page.waitForSelector('[data-focus="pair-generate"]');
    assert.equal(await page.locator('body').textContent().then(t => t.includes('482913')), false);

    await page.click('[data-focus="pair-generate"]');
    await page.waitForSelector('.pair-active');
    assert.equal(await page.locator('.pair-code').textContent(), '482913');
    assert.match(await page.locator('.pair-code').textContent(), /^\d{6}$/);
    assert.match(await page.locator('.pair-meta').textContent(), /abcd ef01 2345 6789/);
    assert.match(await page.locator('.pair-meta').textContent(), /https:\/\/192\.168\.1\.24:8100/);
    assert.match(await page.locator('#pair-expiry-value').textContent(), /^0[0-2]:\d\d$/);
    await page.locator('.pair-active').scrollIntoViewIfNeeded();
    await page.waitForTimeout(120);
    await shot(page, 'desktop-phone-pairing');
    await page.setViewportSize({ width: 760, height: 480 });
    await page.waitForTimeout(180);
    await page.locator('.pair-active').scrollIntoViewIfNeeded();
    await page.waitForTimeout(120);
    await shot(page, 'narrow-phone-pairing');
    await page.setViewportSize({ width: 1120, height: 540 });
    await page.waitForTimeout(180);
    await page.locator('.pair-active').scrollIntoViewIfNeeded();
    await page.waitForTimeout(80);
    await page.setViewportSize({ width: 1120, height: 740 });

    // 取消按钮
    await page.click('[data-focus="pair-cancel-btn"]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'cancelPair').length === 1);
    await waitFor(async () => (await page.locator('.pair-active').count()) === 0);
    assert.equal(await page.locator('body').textContent().then(t => t.includes('482913')), false);

    // 离开路由自动取消并清除配对码
    await page.click('[data-focus="pair-generate"]');
    await page.waitForSelector('.pair-active');
    assert.equal(await page.locator('.pair-code').textContent(), '482913');
    await page.click('a[data-route="overview"]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'cancelPair').length === 2);
    assert.equal(await page.locator('body').textContent().then(t => t.includes('482913')), false);
    await page.click('a[data-route="phone"]');
    await waitFor(async () => (await page.locator('[data-focus="pair-generate"]').isEnabled()) === true);
    assert.equal(await page.locator('.pair-active').count(), 0);

    // 超时清理：使用较短有效期
    await page.evaluate(() => { window.__mock.pairTtlMs = 1200; });
    await page.click('[data-focus="pair-generate"]');
    await page.waitForSelector('.pair-active');
    await waitFor(async () => (await page.locator('.pair-code').count()) === 0, 4500);
    assert.equal(await page.locator('body').textContent().then(t => t.includes('482913')), false);
    assert.match(await page.locator('#view').textContent(), /配对码已过期/);
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'cancelPair').length === 3);
    await waitFor(async () => (await page.locator('[data-focus="pair-generate"]').isEnabled()) === true);

    // 离开再回来清除过期提示；其他入口开启的配对窗口只显示状态，不显示配对码
    await page.click('a[data-route="overview"]');
    await page.waitForFunction(() => location.hash === '#overview');
    await page.click('a[data-route="phone"]');
    await page.waitForSelector('[data-focus="pair-generate"]');
    assert.equal(await page.locator('.pair-active').count(), 0);
    assert.equal(await page.locator('#view').textContent().then(t => t.includes('配对码已过期')), false);
    await page.evaluate(() => {
      window.__mock.snapshot.voice.pairing = true;
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await page.waitForSelector('[data-focus="pair-close-external"]');
    assert.equal(await page.locator('body').textContent().then(t => t.includes('482913')), false);
    assert.equal(await page.locator('[data-focus="pair-generate"]').isDisabled(), true);
    await page.click('[data-focus="pair-close-external"]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'cancelPair').length === 4);
    await waitFor(async () => (await page.locator('[data-focus="pair-generate"]').isEnabled()) === true);
  } finally { await closePage(session); }
});

test('voice: DeepSeek consent, qwen install flow, error and revoke', async () => {
  const session = await openPage({ snapshot: typicalSnapshot(), delays: { provider: 60, installModel: 80 } });
  const { page } = session;
  try {
    await page.waitForSelector('.hero');
    await page.click('a[data-route="voice"]');
    await page.waitForSelector('#provider-radio-deepseek');
    await shot(page, 'desktop-voice');

    await page.check('#provider-radio-deepseek');
    await page.waitForSelector('.modal');
    assert.match(await page.locator('#modal-title').textContent(), /选择 DeepSeek 云端识别？/);
    assert.equal(await page.locator('[data-modal-confirm]').isDisabled(), true);
    await page.waitForTimeout(240);
    await shot(page, 'desktop-modal-consent');
    await page.keyboard.press('Escape');
    assert.equal((await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'provider').length, 0);
    assert.equal(await page.locator('#provider-radio-qwen').isChecked(), true);

    await page.check('#provider-radio-deepseek');
    await page.waitForSelector('.modal');
    await page.check('#modal-consent');
    assert.equal(await page.locator('[data-modal-confirm]').isDisabled(), false);
    await page.click('[data-modal-confirm]');
    await waitFor(async () => (await page.locator('#provider-radio-deepseek').isChecked()) && (await page.locator('.selection-cell').first().textContent()).includes('DeepSeek'));
    assert.match(await page.locator('.notice.info').textContent(), /已选择 DeepSeek 云端识别/);

    // 切回本机（已安装，无需确认）
    await page.check('#provider-radio-qwen');
    await waitFor(async () => (await page.locator('#provider-radio-qwen').isChecked()));
    assert.equal(await page.locator('.modal').count(), 0);

    // 本机未安装：切换时确认并开始安装
    await page.evaluate(() => {
      window.__mock.snapshot.voice.provider = 'deepseek';
      window.__mock.snapshot.voice.installed = false;
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await waitFor(async () => (await page.locator('#provider-radio-deepseek').isChecked()));
    await page.check('#provider-radio-qwen');
    await page.waitForSelector('.modal');
    assert.match(await page.locator('#modal-title').textContent(), /安装并使用 Qwen3-ASR 本机识别？/);
    await page.click('[data-modal-confirm]');
    await waitFor(async () => (await page.locator('.model-row').textContent()).includes('正在下载并安装本机模型'));
    const actions = (await page.evaluate(() => window.__bridgeCalls)).filter(c => ['provider', 'installModel'].includes(c.action)).map(c => c.action);
    assert.deepEqual(actions.slice(-2), ['provider', 'installModel']);
    assert.equal(await page.locator('#provider-radio-deepseek').isDisabled(), true);
    await page.waitForTimeout(160);

    // 安装完成后自动刷新并提示
    await page.evaluate(() => {
      window.__mock.snapshot.voice.installing = false;
      window.__mock.snapshot.voice.installed = true;
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await waitFor(async () => (await page.locator('#voice-model-panel').textContent()).includes('本机模型已安装'));
    await waitFor(async () => (await page.locator('.toast-region').textContent()).includes('本机语音模型已安装'));

    // 安装失败态与重试
    await page.evaluate(() => {
      window.__mock.snapshot.voice.installed = false;
      window.__mock.snapshot.voice.installError = '模型校验失败，请重试。';
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await waitFor(async () => (await page.locator('#voice-model-panel').textContent()).includes('模型校验失败，请重试。'));
    await page.click('[data-action="install-model"]');
    await page.waitForSelector('.modal');
    assert.match(await page.locator('#modal-title').textContent(), /重试安装本机语音模型？/);
    await page.click('[data-modal-confirm]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'installModel').length >= 2);
    await page.waitForTimeout(180);

    // 撤销设备（危险确认）
    await page.evaluate(() => {
      window.__mock.snapshot.voice.installed = true;
      window.__mock.snapshot.voice.installing = false;
      window.__mock.snapshot.voice.installError = null;
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await waitFor(async () => (await page.locator('#voice-model-panel').textContent()).includes('本机模型已安装'));
    await waitFor(async () => (await page.locator('#provider-radio-qwen').isEnabled()) === true);
    await page.click('a[data-route="phone"]');
    await page.waitForSelector('[data-action="revoke"]');
    await waitFor(async () => (await page.locator('[data-action="revoke"]').isEnabled()) === true);
    await page.click('[data-action="revoke"]');
    await page.waitForSelector('.modal');
    assert.match(await page.locator('#modal-title').textContent(), /撤销「我的 iPhone」的授权？/);
    assert.match(await page.locator('[data-modal-confirm]').getAttribute('class'), /btn-danger/);
    await page.click('[data-modal-confirm]');
    await waitFor(async () => (await page.locator('[data-action="revoke"]').count()) === 0);
    assert.match(await page.locator('.device-list, .empty-state').first().textContent(), /还没有已授权的手机/);
  } finally { await closePage(session); }
});

test('maintenance: logs, diagnostics, update, restart/stop/start and errors', async () => {
  const upgrade = typicalSnapshot({
    release: {
      version: '0.7.0', buildId: '20261101.1', bundledVersion: '0.8.0', bundledBuildId: '20261215.1',
      state: 'upgrade', detail: '可从 0.7.0 更新到 0.8.0。', digest: 'old123', bundledDigest: 'new456'
    }
  });
  const logs = { out: ['line one', '<b>line two</b>'], err: ['err line'] };
  const session = await openPage({ snapshot: upgrade, logs, afterInstall: typicalSnapshot(), afterStart: typicalSnapshot(), delays: { install: 80, restart: 60 } });
  const { page } = session;
  try {
    await page.waitForSelector('.hero');
    await page.click('a[data-route="maintenance"]');
    await page.waitForSelector('.log-view');
    await waitFor(async () => (await page.locator('.log-view').textContent()).includes('line one'));
    assert.match(await page.locator('.log-view').textContent(), /<b>line two<\/b>/);
    assert.equal((await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'logs').length, 1);
    await page.evaluate(() => { document.getElementById('main').scrollTop = 0; });
    await page.waitForTimeout(80);
    await shot(page, 'desktop-maintenance');
    await page.click('[data-focus="log-tab-err"]');
    await page.waitForFunction(() => document.querySelector('.log-view')?.textContent.includes('err line'));
    assert.equal(await page.locator('[data-focus="log-tab-err"]').getAttribute('aria-pressed'), 'true');
    await page.click('[data-focus="log-tab-out"]');

    // 日志失败可恢复
    await page.evaluate(() => { window.__mock.failures.logs = '日志读取失败，请检查服务权限。'; });
    await page.click('[data-focus="refresh-logs"]');
    await page.waitForFunction(() => document.querySelector('#view')?.textContent.includes('日志读取失败，请检查服务权限。'));
    await page.evaluate(() => { delete window.__mock.failures.logs; });
    await page.click('[data-focus="refresh-logs"]');
    await waitFor(async () => !(await page.locator('#view').textContent()).includes('日志读取失败'));

    // 诊断
    await page.click('[data-focus="run-diagnostics"]');
    await page.waitForSelector('.diag-result');
    assert.match(await page.locator('.diag-summary').textContent(), /6 项通过 · 1 项注意/);
    assert.equal(await page.locator('.diag-row').count(), 7);

    // 更新并重启服务
    await page.click('[data-focus="install-service"]');
    await page.waitForSelector('.modal');
    assert.match(await page.locator('#modal-title').textContent(), /更新后台服务到 0\.8\.0？/);
    await page.click('[data-modal-confirm]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'install').length === 1);
    await waitFor(async () => (await page.locator('.panel-head .badge').first().textContent()).includes('已是最新'));

    // 重启失败提示
    await page.evaluate(() => { window.__mock.failures.restart = '服务状态未按预期变化，请检查服务日志'; });
    await page.click('[data-focus="restart-service"]');
    await page.waitForSelector('.modal');
    await page.click('[data-modal-confirm]');
    await waitFor(async () => (await page.locator('.toast-region').textContent()).includes('服务状态未按预期变化'));
    await waitFor(async () => (await page.locator('[data-focus="restart-service"]').isDisabled()) === false);

    // 停止并重新启动
    await page.click('[data-focus="stop-service"]');
    await page.waitForSelector('.modal');
    assert.match(await page.locator('#modal-title').textContent(), /停止后台服务？/);
    await page.click('[data-modal-confirm]');
    await page.waitForSelector('[data-focus="control-start"]');
    await page.click('[data-focus="control-start"]');
    await waitFor(async () => (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'start').length === 1);
    await waitFor(async () => (await page.locator('#view').textContent()).includes('当前已是最新版本'));
  } finally { await closePage(session); }
});

test('board iframe: snapshot rows only, boardSettings switch, forged messages ignored, 5s while visible', async () => {
  const board = { rows: [{ id: 's1', kind: 'CC', state: 'running' }, { id: 's2', kind: 'pi', state: 'waiting' }] };
  const session = await openPage({ snapshot: typicalSnapshot(), board });
  const { page } = session;
  try {
    await page.waitForSelector('.hero');
    // 伪造的非 iframe 消息不应切换页面
    await page.evaluate(() => window.postMessage({ type: 'boardSettings' }, '*'));
    await page.waitForTimeout(120);
    assert.equal(await page.evaluate(() => location.hash), '');

    await page.click('a[data-route="board"]');
    await page.waitForFunction(() => location.hash === '#board');
    const frame = page.frameLocator('#board-frame');
    await waitFor(async () => (await frame.locator('#status').textContent()) === 'rows:2:s1,s2');
    await shot(page, 'desktop-board');
    const msgs = await frame.locator('body').evaluate(() => window.__msgs);
    assert.ok(msgs.length >= 1);
    for (const msg of msgs) {
      assert.equal(msg.type, 'snapshot');
      assert.deepEqual(Object.keys(msg).sort(), ['rows', 'type']);
      assert.equal(JSON.stringify(msg).includes('token'), false);
      assert.equal(JSON.stringify(msg).includes('settings'), false);
      assert.equal(JSON.stringify(msg).includes('voice'), false);
    }
    assert.deepEqual(msgs[0].rows.map(r => r.id), ['s1', 's2']);

    // 看板内点击设置 → 切到 #settings
    await frame.locator('#settings').click();
    await page.waitForFunction(() => location.hash === '#settings');
    await page.waitForFunction(() => document.querySelector('#view h1')?.textContent === '设置');

    // 伪造消息（即使内容为 boardSettings）被忽略
    await page.click('a[data-route="overview"]');
    await page.waitForFunction(() => location.hash === '#overview');
    await page.evaluate(() => window.postMessage({ type: 'boardSettings' }, '*'));
    await page.waitForTimeout(120);
    assert.equal(await page.evaluate(() => location.hash), '#overview');

    // 可见时每 5 秒再次推送
    await page.click('a[data-route="board"]');
    await page.waitForFunction(() => location.hash === '#board');
    const before = (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'board').length;
    await page.waitForTimeout(5300);
    const afterCount = (await page.evaluate(() => window.__bridgeCalls)).filter(c => c.action === 'board').length;
    assert.ok(afterCount > before, 'board data should refresh every 5s');
  } finally { await closePage(session); }
});

test('fatal snapshot error offers retry and recovers', async () => {
  const session = await openPage({ snapshot: typicalSnapshot(), failures: { snapshot: '无法连接本机后台服务，请稍后重试。' } });
  const { page } = session;
  try {
    await page.waitForSelector('.fatal-state');
    assert.match(await page.locator('.fatal-state').textContent(), /无法连接本机后台服务/);
    await shot(page, 'desktop-error');
    await page.click('[data-focus="retry-snapshot"]');
    await page.waitForTimeout(120);
    assert.equal(await page.locator('.fatal-state').count(), 1);
    await page.evaluate(() => { delete window.__mock.failures.snapshot; });
    await page.click('[data-focus="retry-snapshot"]');
    await page.waitForSelector('.hero');
    await waitFor(async () => (await page.locator('.hero').textContent()).includes('服务运行中'));
  } finally { await closePage(session); }
});
