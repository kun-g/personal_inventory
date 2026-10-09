const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function fixture(apiOverride) {
  let time = 0, calls = 0, timerId = 0;
  const timers = new Map();
  const element = open => ({open, innerHTML: '', listeners: {},
    addEventListener(event, callback) { this.listeners[event] = callback; },
    querySelectorAll() { return []; }});
  const elements = {'completion-panel': element(false), 'detail-dialog': element(true), 'completion-result': element()};
  const context = vm.createContext({
    $: id => elements[id], editItem: {id: 'item'}, escapeHTML: value => value,
    Date: {now: () => time},
    setTimeout: (fn, ms) => { timers.set(++timerId, {fn, at: time + ms}); return timerId; },
    clearTimeout: id => timers.delete(id),
    api: async () => { calls++; return apiOverride ? apiOverride() : {
      evaluation: {status: 'queued', photos_assessed: false}, suggestions: []}; },
  });
  vm.runInContext(fs.readFileSync('static/completion.js', 'utf8'), context);
  return {elements, context, timers, calls: () => calls,
    async toggle(open) {
      elements['completion-panel'].open = open;
      await elements['completion-panel'].listeners.toggle();
    },
    async advance(ms) {
      time += ms;
      for (const [id, timer] of [...timers]) if (timer.at <= time) {
        timers.delete(id);
        await timer.fn();
      }
    }};
}

test('collapsed completion panel does not read or poll; reopening reads fresh state', async () => {
  const f = fixture();
  await f.context.loadCompletion('item');
  assert.equal(f.calls(), 0);
  await f.toggle(true);
  assert.equal(f.calls(), 1);
  await f.advance(2000);
  assert.equal(f.calls(), 2);
  await f.toggle(false);
  await f.advance(10000);
  assert.equal(f.calls(), 2);
  assert.equal(f.timers.size, 0);
  await f.toggle(true);
  assert.equal(f.calls(), 3);
  f.elements['detail-dialog'].open = false;
  f.elements['detail-dialog'].listeners.close();
  await f.advance(2000);
  assert.equal(f.calls(), 3);
});

test('pending completion polling stops at its limit and tells the user how to refresh', async () => {
  const f = fixture();
  await f.toggle(true);
  for (let n = 0; n < 150; n++) await f.advance(2000);
  assert.ok(f.calls() > 1 && f.calls() <= 90);
  assert.equal(f.timers.size, 0);
  assert.match(f.elements['completion-result'].innerHTML, /已暂停自动刷新/);
  await f.toggle(false);
  await f.toggle(true);
  assert.equal(f.timers.size, 1);
});

test('a delayed response past the time limit does not schedule another poll', async () => {
  let resolve;
  const f = fixture(() => new Promise(r => { resolve = r; }));
  const loading = f.toggle(true);
  await f.advance(180000);
  resolve({evaluation: {status: 'running'}, suggestions: []});
  await loading;
  assert.equal(f.timers.size, 0);
  assert.match(f.elements['completion-result'].innerHTML, /已暂停自动刷新/);
});

test('response arriving after collapse cannot restart polling or replace the panel', async () => {
  let resolve;
  const f = fixture(() => new Promise(r => { resolve = r; }));
  const loading = f.toggle(true);
  await f.toggle(false);
  resolve({evaluation: {status: 'queued'}, suggestions: []});
  await loading;
  assert.equal(f.timers.size, 0);
  assert.equal(f.elements['completion-result'].innerHTML, '');
});
