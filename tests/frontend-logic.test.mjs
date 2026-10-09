import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as L from '../static/js/logic.js';

const locs = [
  { id: 'u', code: 'UNLOCATED', name: '未定位', parent_id: null, system_type: 'unlocated', is_system: 1, count: 2, created_at: '1' },
  { id: 'c', code: 'CARRY', name: '随身 / 在用', parent_id: null, system_type: 'carry', is_system: 1, count: 1, created_at: '2' },
  { id: 'cab', code: 'CAB', name: '柜', parent_id: null, system_type: null, is_system: 0, count: 0, created_at: '0' },
  { id: 'box', code: 'A', name: 'A盒', parent_id: 'cab', system_type: null, is_system: 0, count: 1, created_at: '3' },
  { id: 'a03', code: 'A03', name: 'A03', parent_id: 'box', system_type: null, is_system: 0, count: 3, created_at: '4' },
  // A user location whose code looks like a system one must not be treated as one.
  { id: 'fake', code: 'UNLOCATED2', name: '未定位', parent_id: null, system_type: null, is_system: 0, count: 0, created_at: '5', archived: 1 },
];
const index = L.locationIndex(locs);

test('quantity formatting keeps precision visible', () => {
  assert.equal(L.formatQuantity({ precision: 'exact', quantity: 3, unit: '块' }), '3 块');
  assert.equal(L.formatQuantity({ precision: 'estimate', quantity: 40.0, unit: '根' }), '约 40 根');
  assert.equal(L.formatQuantity({ precision: 'unknown', quantity: null, unit: '件' }), '数量未知');
  assert.equal(L.formatQuantity({ precision: 'exact', quantity: 1.5, unit: '米' }), '1.5 米');
});

test('location tree puts system locations first and hides archived by default', () => {
  const rows = L.locationTree(locs);
  assert.deepEqual(rows.map(r => r.loc.id), ['c', 'u', 'cab', 'box', 'a03']);
  assert.deepEqual(rows.map(r => r.depth), [0, 0, 0, 1, 2]);
  assert.ok(L.locationTree(locs, { archived: true }).some(r => r.loc.id === 'fake'));
  assert.equal(L.locationPath(index, 'a03'), '柜 / A盒 / A03');
  assert.deepEqual([...L.descendants(locs, 'cab')].sort(), ['a03', 'box', 'cab']);
  assert.equal(L.totalCounts(locs).get('cab'), 4);
});

test('system identity comes from system_type, never names or codes', () => {
  assert.ok(L.isUnlocated(index.get('u')));
  assert.ok(L.isCarry(index.get('c')));
  assert.ok(!L.isUnlocated(index.get('fake')));
});

test('search covers name, model, category, notes and location path; filters combine', () => {
  const items = [
    { id: 1, name: '开发板', model: 'ESP32-WROOM-32', category: '开发板与模块/开发板', notes: '', location_id: 'a03', identity: 'pending', condition: 'untested' },
    { id: 2, name: '数据线', model: '', category: '', notes: '买 ESP32 时送的', location_id: 'u', identity: 'confirmed', condition: 'usable' },
    { id: 3, name: '旧手机', model: '', category: '', notes: '', location_id: 'fake', identity: 'confirmed', condition: 'usable' },
    { id: 4, name: '坏掉的', model: '', category: '', notes: '', location_id: 'c', identity: 'confirmed', condition: 'disposed' },
  ];
  const ids = o => L.filterItems(items, { index, ...o }).map(i => i.id);
  assert.deepEqual(ids({ query: 'esp32' }), [1, 2]);
  assert.deepEqual(ids({ query: 'wroom' }), [1]);
  assert.deepEqual(ids({ query: 'A盒' }), [1]);
  assert.deepEqual(ids({ status: 'unlocated' }), [2]);
  assert.deepEqual(ids({ status: 'pending' }), [1]);
  assert.deepEqual(ids({ status: 'usable' }), [2, 3]);
  assert.deepEqual(ids({ locationIds: L.descendants(locs, 'cab') }), [1]);
  assert.deepEqual(ids({}), [1, 2, 3], 'disposed items hide from the default list');
  assert.deepEqual(ids({ query: '坏掉' }), [4], 'but remain searchable');
});

test('auto reason describes the edit so users never have to type one', () => {
  const before = { name: 'a', location_id: 'u', quantity: null, precision: 'unknown', unit: '件', photos: ['p1', 'p2'], identity: 'pending', condition: 'untested' };
  assert.equal(L.autoReason(before, { ...before, quantity: 3, precision: 'exact', location_id: 'a03' }), '移动位置、修改数量');
  assert.equal(L.autoReason(before, { ...before, photos: ['p1', 'p3'] }), '更换照片');
  assert.equal(L.autoReason(before, { ...before, photos: ['p1'] }), '删除 1 张照片');
  assert.equal(L.autoReason(before, { ...before, identity: 'confirmed' }), '确认身份');
  assert.equal(L.autoReason(before, { ...before, condition: 'usable' }), '状态改为可用');
});

test('rebase keeps my edits on top of a newer server copy', () => {
  const base = { name: 'a', notes: '', model: '' };
  const mine = { name: 'b', notes: '', model: '' };
  const latest = { name: 'a', notes: 'other tab', model: '', version: 3 };
  assert.deepEqual(L.rebase(base, mine, latest), { name: 'b', notes: 'other tab', model: '', version: 3 });
});

test('quantity validation follows precision', () => {
  assert.equal(L.validateQuantity({ precision: 'unknown', quantity: null }), null);
  assert.ok(L.validateQuantity({ precision: 'exact', quantity: '' , unit: '件' }));
  assert.equal(L.validateQuantity({ precision: 'estimate', quantity: 20, unit: '个' }), null);
  assert.deepEqual(L.normalizeFields({ precision: 'unknown', quantity: 5, unit: ' ' }), { precision: 'unknown', quantity: null, unit: '件' });
  assert.deepEqual(L.normalizeFields({ precision: 'exact', quantity: '3', unit: '块' }), { precision: 'exact', quantity: 3, unit: '块' });
});

test('batch reconcile: local edits survive the same version, server wins on newer', () => {
  const server = { version: 2, candidates: [{ id: 'x', name: 'srv', saved: false }] };
  assert.equal(L.reconcileBatch(null, server).base, 2);
  const local = { base: 2, dirty: true, candidates: [{ id: 'x', name: 'mine', selected: true }] };
  assert.equal(L.reconcileBatch(local, server).candidates[0].name, 'mine');
  const newer = { version: 3, candidates: [{ id: 'x', name: 'srv2' }] };
  const r = L.reconcileBatch(local, newer);
  assert.equal(r.replaced, true);
  assert.equal(r.candidates[0].name, 'srv2');
  assert.equal(L.reconcileBatch({ base: 2, dirty: false, candidates: [] }, newer).replaced, false);
});

test('merging resets quantity to unknown and caps photos at 8', () => {
  const a = { id: 'a', name: '正面', photos: ['1', '2'], notes: 'n1', quantity: 1, precision: 'exact', selected: true };
  const b = { id: 'b', name: '反面', photos: ['2', '3'], notes: 'n2', quantity: 1, precision: 'exact', selected: true };
  const m = L.mergeCandidates([a, b], 'm');
  assert.deepEqual(m.photos, ['1', '2', '3']);
  assert.equal(m.precision, 'unknown');
  assert.equal(m.quantity, null);
  assert.equal(m.notes, 'n1\nn2');
  assert.equal(m.selected, false);
  const many = n => ({ id: String(n), photos: [`${n}a`, `${n}b`, `${n}c`], notes: '' });
  assert.throws(() => L.mergeCandidates([many(1), many(2), many(3)], 'z'));
});

test('review rows exclude saved and already-linked candidates', () => {
  const batch = { status: 'ready', existing_links: { p2: [{ id: 'item', name: '旧物' }] }, candidates: [
    { id: 'a', photos: ['p1'], saved: false }, { id: 'b', photos: ['p2'], saved: false }, { id: 'c', photos: ['p1'], saved: true }] };
  const busy = { status: 'running', existing_links: {}, candidates: [{ id: 'd', photos: ['p9'], saved: false }] };
  assert.deepEqual(L.reviewRows([batch, busy], b => b.candidates).map(r => r.candidate.id), ['a']);
  assert.deepEqual(L.linkedRows([batch]).map(r => r.item.id), ['item']);
});

test('collect draft: content changes get a new batch id, retries keep it; duplicate photos collapse', () => {
  const d = L.emptyDraft();
  const t = L.touchDraft({ ...d, conflict: { batch_id: 'x' } });
  assert.notEqual(t.batchId, d.batchId);
  assert.equal(t.conflict, null);
  const body = L.batchBody({ batchId: 'b', location_id: 'l', note: '', photos: [{ uploaded: 'p1' }, { uploaded: 'p1' }, { uploaded: 'p2' }] });
  assert.deepEqual(body, { id: 'b', photos: ['p1', 'p2'], location_id: 'l' });
  assert.equal(L.batchBody({ batchId: 'b', location_id: 'l', note: ' 原样 ', photos: [] }).note, ' 原样 ');
});

test('category options flatten the two-level table', () => {
  assert.deepEqual(L.categoryOptions([{ name: '电子元器件', children: ['芯片', '被动元件'] }, { name: '其他', children: [] }]),
    ['电子元器件/芯片', '电子元器件/被动元件', '其他']);
});

test('suggested codes are unique and follow the parent', () => {
  assert.equal(L.suggestCode(locs, 'box'), 'A01');
  assert.equal(L.suggestCode([...locs, { code: 'A01' }], 'box'), 'A02');
  assert.equal(L.suggestCode(locs, 'u'), 'L01');
});

test('uuid is RFC 4122 v4', () => {
  assert.match(L.uuid(), /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
});
