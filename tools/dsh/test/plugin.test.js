import test from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { once } from 'node:events';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createConnection } from 'node:net';
import { setTimeout as delay } from 'node:timers/promises';
import vm from 'node:vm';
import { createBridge, listen } from '../bridge.js';
import { turnNotice } from '../index.js';

const a = `session-${randomUUID()}`, b = `session-${randomUUID()}`;
const source = readFileSync(new URL('../client.js', import.meta.url), 'utf8');

function fixture(t, {archived = [], focused = true, switchView = true} = {}) {
  const bridge = createBridge();
  const window = new EventTarget(), document = new EventTarget();
  document.hasFocus = () => focused;
  let plugin, dispose;
  window.__ModuleLoader__ = {load(module) {
    assert.equal(module.id, 'dsh-inkfinch');
    plugin = module.factory();
  }};
  const fetch = (path, options) => {
    assert.equal(path, 'api/inkfinch/focus');
    return bridge.fetch(new Request('http://localhost/' + path, options));
  };
  vm.runInNewContext(source, {window, document, AbortController, setTimeout, fetch});
  const list = {phase: 'ready', byId: {
    [a]: {id: a, title: 'same', retainedBy: {}},
    [b]: {id: b, title: 'same', retainedBy: {mainView: 1}},
  }};
  const calls = [];
  plugin.apply({
    effect(run) { dispose = run(); },
    sessions: {list: {getSnapshot: () => list}},
    workspaces: {list: {getSnapshot: () => ({phase: 'ready', archivedSessionIds: archived})}},
    uiWorkspace: {openSession(id) {
      calls.push(id);
      if (!switchView) return;
      for (const row of Object.values(list.byId)) row.retainedBy.mainView = Number(row.id === id);
    }},
  });
  t.after(() => { dispose(); bridge.close(); });
  return {
    bridge, calls, list,
    blur() { focused = false; },
    focus() { focused = true; window.dispatchEvent(new Event('focus')); },
    request: id => new Promise(resolve => bridge.request(id, resolve)),
  };
}

async function socketFixture(t, bridge) {
  const dir = mkdtempSync('/tmp/inkfinch-dsh-');
  const listener = listen(dir, bridge);
  t.after(() => { listener.close(); rmSync(dir, {recursive: true, force: true}); });
  await once(listener.server, 'listening');
  return listener;
}

test('only completed and failed top-level turns, without message contents', () => {
  const session = {header: {id: a, cwd: '/private/fixture'}};
  const end = kind => ({type: 'turn/end', data: {turn: 0, reason: {kind}, message: 'private'}});
  for (const reason of ['completed', 'error', 'max-tokens', 'blocked']) {
    assert.deepEqual(turnNotice(session, end(reason)), {sessionId: a, turn: 0, reason, project: 'fixture'});
  }
  for (const reason of ['aborted', 'cancelled', 'canceled', 'interrupted', null, {}]) {
    assert.equal(turnNotice(session, end(reason)), undefined);
  }
  assert.equal(turnNotice({header: {id: a, origin: 'subagent'}}, end('completed')), undefined);
  assert.equal(turnNotice(session, {type: 'turn/start'}), undefined);
});

test('real socket to DSH client module selects by ID, not title', async t => {
  const f = fixture(t);
  const listener = await socketFixture(t, f.bridge);
  const client = createConnection(listener.path);
  client.write(JSON.stringify({sessionId: a}) + '\n');
  const [answer] = await once(client, 'data');
  client.destroy();
  assert.equal(JSON.parse(answer).status, 'selected');
  assert.deepEqual(f.calls, [a]);
  assert.equal(f.list.byId[a].retainedBy.mainView, 1);
});

test('opening the window without switching the main view is not success', async t => {
  const f = fixture(t, {switchView: false});
  assert.equal(await f.request(a), 'unavailable');
  assert.deepEqual(f.calls, [a]);
  assert.equal(f.list.byId[b].retainedBy.mainView, 1);
});

test('missing, archived, and invalid identifiers never switch', async t => {
  const f = fixture(t, {archived: [a]});
  assert.equal(await f.request(a), 'archived');
  assert.equal(await f.request(`session-${randomUUID()}`), 'missing');
  assert.equal(await f.request('same'), 'unavailable');
  assert.deepEqual(f.calls, []);
});

test('only the latest click survives startup; web requests cannot specify targets', async t => {
  const f = fixture(t, {focused: false});
  const first = f.request(a);
  const latest = f.request(b);
  assert.equal(await first, 'superseded');
  const invalid = new Request('http://localhost/api/inkfinch/focus', {
    method: 'POST', body: JSON.stringify({method: 'open', sessionId: a}),
  });
  assert.equal((await f.bridge.fetch(invalid)).status, 400);
  f.focus();
  assert.equal(await latest, 'selected');
  assert.deepEqual(f.calls, [b]);
});

test('a click received just before the desktop regains focus waits for activation', async t => {
  const f = fixture(t);
  f.blur();
  const result = f.request(a);
  await delay(20);
  assert.deepEqual(f.calls, []);
  f.focus();
  assert.equal(await result, 'selected');
  assert.deepEqual(f.calls, [a]);
});

test('a newer click revokes an already delivered ticket while sessions load', async t => {
  const f = fixture(t);
  f.list.phase = 'loading';
  const old = f.request(a);
  await delay(20);
  const latest = f.request(`session-${randomUUID()}`);
  assert.equal(await old, 'superseded');
  f.list.phase = 'ready';
  assert.equal(await latest, 'missing');
  assert.deepEqual(f.calls, []);
});

test('closing the local helper revokes its unclaimed ticket', async t => {
  const f = fixture(t, {focused: false});
  const listener = await socketFixture(t, f.bridge);
  const connected = once(listener.server, 'connection');
  const client = createConnection(listener.path);
  const [peer] = await connected;
  const closed = once(peer, 'close');
  client.end(JSON.stringify({sessionId: a}) + '\n');
  await closed;
  f.focus();
  await delay(20);
  assert.deepEqual(f.calls, []);
});
