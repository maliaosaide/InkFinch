const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function element() {
  return {
    children: [], scrollTop: 0, classList: {add() {}},
    appendChild(child) { this.children.push(child); },
    set innerHTML(value) { this.html = value; this.children = []; },
    get innerHTML() { return this.html; },
  };
}

test('selection follows the terminal across insertion, reordering, and removal', async () => {
  const nodes = {};
  const document = {
    getElementById(id) { return nodes[id] ??= element(); },
    createElement: element, querySelectorAll: () => [],
  };
  let rows = [];
  const context = vm.createContext({
    document, location: {search: ''}, URLSearchParams, setInterval() {},
    fetch: async () => ({ok: true, json: async () => ({rows})}),
  });
  vm.runInContext(fs.readFileSync(`${__dirname}/../web/board.js`, 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  const poll = async ids => {
    rows = ids.map(id => ({id, kind: 'CC', title: 'same', tty: `ttys00${id}`}));
    await context.tick();
  };
  await poll([1, 2]);
  nodes.items.children[1].onclick();
  const clicked = nodes.items.children[1];
  await poll([1, 2]);
  assert.equal(nodes.items.children[1], clicked);
  nodes.detail.scrollTop = 90;
  nodes.items.scrollTop = 12;
  await poll([1, 3, 2]);
  assert.match(nodes.detail.innerHTML, /ttys002/);
  assert.equal(nodes.items.children[2].className, 'item sel');
  assert.equal(nodes.detail.scrollTop, 90);
  assert.equal(nodes.items.scrollTop, 12);
  await poll([2, 1]);
  assert.match(nodes.detail.innerHTML, /ttys002/);
  const selected = nodes.items.children[0];
  await poll([2, 1]);
  assert.equal(nodes.items.children[0], selected);
  await poll([1]);
  assert.match(nodes.detail.innerHTML, /ttys001/);
  assert.equal(nodes.detail.scrollTop, 0);
  await poll([]);
  assert.doesNotMatch(nodes.detail.innerHTML, /ttys/);
});
