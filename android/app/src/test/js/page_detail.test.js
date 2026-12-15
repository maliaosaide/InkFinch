const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const script = fs.readFileSync(`${__dirname}/../../main/res/raw/page_detail.js`, 'utf8');

function board(scrollHeight = 1560, initialTop = 0) {
  let top = initialTop, writes = 0;
  const detail = {
    clientHeight: 360, scrollHeight,
    get scrollTop() { return top; },
    set scrollTop(value) { top = value; writes++; },
  };
  const document = {getElementById(id) { assert.equal(id, 'detail'); return detail; }};
  const page = vm.runInNewContext(`(${script})`, {document});
  return {document, turn(...steps) { page(steps); return top; }, writes: () => writes};
}

test('only the right detail pages, from the current touch position with reading overlap', () => {
  const b = board(1560, 75);
  assert.equal(b.turn(1), 381);
  assert.equal(b.turn(-1), 75);
});

test('the draft panel is excluded from the visible page height', () => {
  const b = board();
  b.document.querySelector = () => ({offsetHeight: 160});
  assert.equal(b.turn(1), 170);
  assert.equal(b.turn(-1), 0);
});

test('fast turns clamp each step including reversals, with one scroll per frame', () => {
  const b = board();
  assert.equal(b.turn(-1, -1, 1), 306);
  assert.equal(b.writes(), 1);
  assert.equal(b.turn(1, 1, 1, 1, -1), 894);
  assert.equal(b.writes(), 2);
});

test('short replies and hidden boards do not scroll', () => {
  const short = board(360);
  short.turn(1);
  assert.equal(short.writes(), 0);
  const hidden = board();
  hidden.document.hidden = true;
  hidden.turn(1);
  assert.equal(hidden.writes(), 0);
});
