// Unit tests for the new frontend's pure logic (ES modules, no DOM needed).
import { test } from 'node:test';
import assert from 'node:assert/strict';

const util = await import('../static/js/util.js');
const { uuid, fmtQuantity, debounce, sha256Hex, CONDITION_LABELS, IDENTITY_LABELS, PRECISION_LABELS } = util;

test('uuid returns valid v4 UUIDs and never repeats', () => {
  const seen = new Set();
  for (let i = 0; i < 500; i++) {
    const id = uuid();
    assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    seen.add(id);
  }
  assert.equal(seen.size, 500);
});

test('fmtQuantity: exact, estimate with 约, unknown and null', () => {
  assert.equal(fmtQuantity({ precision: 'exact', quantity: 3, unit: '件' }), '3 件');
  assert.equal(fmtQuantity({ precision: 'estimate', quantity: 20, unit: '个' }), '约 20 个');
  assert.equal(fmtQuantity({ precision: 'estimate', quantity: 40, unit: '根' }), '约 40 根');
  assert.equal(fmtQuantity({ precision: 'unknown', quantity: null, unit: '件' }), '数量未知');
  assert.equal(fmtQuantity({ precision: 'exact', quantity: 0, unit: '袋' }), '0 袋');
  assert.equal(fmtQuantity({ precision: 'exact', quantity: 1.5, unit: '米' }), '1.5 米');
  assert.equal(fmtQuantity(null), '数量未知');
  assert.equal(fmtQuantity({ precision: 'unknown', quantity: 5, unit: '件' }), '数量未知');
});

test('status label maps cover every backend enum value', () => {
  for (const v of ['untested', 'usable', 'broken', 'disposed', 'incoming']) assert.ok(CONDITION_LABELS[v], `condition ${v}`);
  for (const v of ['pending', 'confirmed']) assert.ok(IDENTITY_LABELS[v], `identity ${v}`);
  for (const v of ['unknown', 'exact', 'estimate']) assert.ok(PRECISION_LABELS[v], `precision ${v}`);
});

test('debounce coalesces calls and flush runs immediately', async () => {
  let calls = 0;
  const fn = debounce(() => { calls++; }, 30);
  fn(); fn(); fn();
  assert.equal(calls, 0);
  await new Promise(r => setTimeout(r, 60));
  assert.equal(calls, 1);
  fn();
  fn.flush();
  assert.equal(calls, 2);
  fn.cancel();
});

test('sha256Hex hashes bytes deterministically', async () => {
  const hex = await sha256Hex(new TextEncoder().encode('abc').buffer);
  assert.equal(hex, 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
});
