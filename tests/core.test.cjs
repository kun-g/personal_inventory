'use strict';
// 覆盖 static/js/core.js 的纯逻辑与 API 客户端契约（不依赖真实 DOM/网络）。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const { webcrypto } = require('node:crypto');

const source = fs.readFileSync('static/js/core.js', 'utf8');

function boot({ fetchImpl } = {}) {
  const events = [];
  const context = vm.createContext({
    console,
    FormData: class {},
    crypto: webcrypto,
    AbortSignal: { timeout: () => undefined },
    navigator: { onLine: true },
    window: { addEventListener() {}, scrollTo() {} },
    document: { getElementById: () => null, querySelectorAll: () => [], createElement: () => ({}) },
    history: { state: null, pushState() {}, back() {} },
    setTimeout: () => 0,
    clearTimeout: () => {},
    fetch: fetchImpl || (async () => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({}) })),
  });
  vm.runInContext(source, context);
  vm.runInContext(`globalThis.core = {
    escapeHTML, uid, pathName, locationOptions, quantityText, conditionText, stateText,
    isCarry, isUnlocated, api, on, emit, state, itemsAt, registerView, currentView
  }`, context);
  return { context, events };
}

test('escapeHTML 转义全部危险字符且保留文本', () => {
  const { context } = boot();
  assert.equal(context.core.escapeHTML(`<a href="x">'&`), '&lt;a href=&quot;x&quot;&gt;&#39;&amp;');
  assert.equal(context.core.escapeHTML(null), '');
});

test('uid 生成符合 v4 形状且每次不同', () => {
  const { context } = boot();
  const a = context.core.uid();
  const b = context.core.uid();
  assert.match(a, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.notEqual(a, b);
});

test('pathName 与 system_type 依赖位置身份而非短编号', () => {
  const { context } = boot();
  context.core.state.locations = [
    { id: 'root', name: '柜子', code: 'C1', parent_id: null, system_type: null, archived: 0 },
    { id: 'box', name: 'A 盒', code: 'A', parent_id: 'root', system_type: null, archived: 0 },
    { id: 'carry', name: '随身 / 在用', code: 'LEGACY-CARRY', parent_id: null, system_type: 'carry', archived: 0 },
    { id: 'unloc', name: '未定位', code: 'LEGACY-UNLOC', parent_id: null, system_type: 'unlocated', archived: 0 },
  ];
  assert.equal(context.core.pathName('box'), '柜子 / A 盒');
  assert.equal(context.core.pathName('missing'), '未定位');
  assert.equal(context.core.isCarry('carry'), true);
  assert.equal(context.core.isCarry('box'), false);
  assert.equal(context.core.isUnlocated('unloc'), true);
  assert.equal(context.core.isUnlocated('carry'), false);
});

test('locationOptions 隐藏归档位置但保留已选中的归档位置', () => {
  const { context } = boot();
  context.core.state.locations = [
    { id: 'active', name: '在用盒', code: 'A', parent_id: null, system_type: null, archived: 0 },
    { id: 'arch', name: '旧盒', code: 'B', parent_id: null, system_type: null, archived: 1 },
  ];
  const html = context.core.locationOptions('选择位置', { activeOnly: true, selected: 'arch' });
  assert.match(html, /value="arch"/);
  assert.match(html, /旧盒/);
  assert.match(html, /（已归档）/);
  const hidden = context.core.locationOptions('选择位置', { activeOnly: true, selected: 'active' });
  assert.doesNotMatch(hidden, /value="arch"/);
  const deleted = context.core.locationOptions('选择位置', { activeOnly: true, selected: 'gone' });
  assert.match(deleted, /原位置已删除/);
});

test('数量与状态文案区分精度与身份', () => {
  const { context } = boot();
  assert.equal(context.core.quantityText({ precision: 'unknown', quantity: null, unit: '块' }), '数量未知 · 块');
  assert.equal(context.core.quantityText({ precision: 'estimate', quantity: 20, unit: '个' }), '约 20 个');
  assert.equal(context.core.quantityText({ precision: 'exact', quantity: 3, unit: '件' }), '3 件');
  assert.equal(context.core.stateText({ identity: 'pending', condition: 'usable' }), '待确认');
  assert.equal(context.core.stateText({ identity: 'confirmed', condition: 'broken' }), '损坏');
});

test('api 成功返回 JSON 并附带客户端标记', async () => {
  let seen = null;
  const { context } = boot({
    fetchImpl: async (path, init) => {
      seen = { path, init };
      return { ok: true, status: 200, headers: { get: () => null }, json: async () => ({ id: 'x' }) };
    },
  });
  const data = await context.core.api('/api/items', { method: 'POST', body: { a: 1 } });
  assert.deepEqual(data, { id: 'x' });
  assert.equal(seen.path, '/api/items');
  assert.equal(seen.init.headers['X-Inventory-Client'], 'web');
  assert.equal(seen.init.headers['Content-Type'], 'application/json');
  assert.equal(seen.init.body, JSON.stringify({ a: 1 }));
});

test('api 失败抛出带 status/code/batch_id 的错误并使用后端中文消息', async () => {
  const { context } = boot({
    fetchImpl: async () => ({
      ok: false, status: 409, headers: { get: () => null },
      json: async () => ({ error: '同一批次说明不同', code: 'batch_notes_conflict', batch_id: 'b1' }),
    }),
  });
  await assert.rejects(
    context.core.api('/api/batches', { method: 'POST', body: {} }),
    (error) => error.message === '同一批次说明不同' && error.status === 409 && error.code === 'batch_notes_conflict' && error.batch_id === 'b1',
  );
});

test('api 遇到 401 广播 unauthorized 且保留错误', async () => {
  const { context } = boot({
    fetchImpl: async () => ({ ok: false, status: 401, headers: { get: () => null }, json: async () => ({ error: '请先输入访问口令' }) }),
  });
  let notified = false;
  context.core.on('unauthorized', () => { notified = true; });
  await assert.rejects(context.core.api('/api/items'), (error) => error.status === 401);
  assert.equal(notified, true);
});

test('网络失败标记 serverReachable=false 并广播', async () => {
  const { context } = boot({ fetchImpl: async () => { throw new TypeError('failed to fetch'); } });
  let offline = null;
  context.core.on('network', (detail) => { offline = detail; });
  await assert.rejects(context.core.api('/api/items'), /连接中断/);
  assert.equal(offline.reachable, false);
  assert.equal(offline.offline, true);
});
