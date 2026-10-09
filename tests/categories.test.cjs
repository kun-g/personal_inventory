'use strict';
// 覆盖 core.js 的分类建议加载：请求共享、结果缓存、新挂载的 datalist 才回填。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const { webcrypto } = require('node:crypto');

const source = fs.readFileSync('static/js/core.js', 'utf8');

function boot(fetchImpl) {
  const elements = {};
  const context = vm.createContext({
    console,
    FormData: class {},
    crypto: webcrypto,
    AbortSignal: { timeout: () => undefined },
    navigator: { onLine: true },
    window: { addEventListener() {}, scrollTo() {} },
    history: { state: null, pushState() {}, back() {} },
    document: {
      getElementById: (id) => elements[id],
      createElement: () => ({ value: '' }),
      querySelectorAll: () => [],
    },
    setTimeout,
    clearTimeout,
    fetch: fetchImpl,
  });
  vm.runInContext(source, context);
  const mount = (id) => (elements[id] = {
    options: [], fills: 0,
    replaceChildren(...options) { this.options = options; this.fills += 1; },
  });
  return { context, elements, mount };
}

const success = () => Promise.resolve({
  ok: true, status: 200, headers: { get: () => null },
  json: async () => [{ name: '数码设备', children: ['音频', '可穿戴'] }, { name: '配饰', children: [] }],
});

test('分类请求共享同一个在途 Promise，结果缓存并只回填未填过的 datalist', async () => {
  let calls = 0, resolve;
  const { context, elements, mount } = boot(() => { calls += 1; return new Promise((r) => { resolve = r; }); });
  mount('edit-categories');
  const first = context.loadCategorySuggestions();
  const second = context.loadCategorySuggestions();
  assert.equal(calls, 1);
  resolve(await success());
  await Promise.all([first, second]);
  assert.equal(elements['edit-categories'].fills, 1);
  const firstOptions = elements['edit-categories'].options;
  mount('review-categories');
  await context.loadCategorySuggestions();
  assert.equal(calls, 1);
  assert.deepEqual(elements['review-categories'].options.map((o) => o.value), ['数码设备', '数码设备/音频', '数码设备/可穿戴', '配饰']);
  await context.loadCategorySuggestions();
  assert.equal(elements['edit-categories'].options, firstOptions);
  assert.equal(elements['edit-categories'].fills, 1);
  assert.equal(elements['review-categories'].fills, 1);
  // 重新创建的元素需要重新回填，但不会再请求服务器。
  mount('review-categories');
  await context.loadCategorySuggestions();
  assert.equal(calls, 1);
  assert.equal(elements['review-categories'].options.length, 4);
});

test('分类失败标记请求失败，恢复后允许重试并回填', async () => {
  let calls = 0;
  const { context, elements, mount } = boot(() => (++calls === 1
    ? Promise.reject(new Error('offline'))
    : success()));
  mount('edit-categories');
  await context.loadCategorySuggestions();
  assert.equal(vm.runInContext('serverReachable', context), false);
  assert.equal(elements['edit-categories'].options.length, 0);
  await context.loadCategorySuggestions();
  assert.equal(calls, 2);
  assert.equal(vm.runInContext('serverReachable', context), true);
  assert.equal(elements['edit-categories'].options.length, 4);
});
