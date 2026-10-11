const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

function harness(limit) {
 const elements = new Map();
 const element = () => ({
  value: 'loc', textContent: '', disabled: false, innerHTML: '',
  classList: {contains() { return false; }, add() {}, remove() {}, toggle() {}},
 });
 const $ = id => {
  if (!elements.has(id)) elements.set(id, element());
  return elements.get(id);
 };
 const saved = [];
 let failNext = false, seq = 0;
 const context = vm.createContext({
  console, setTimeout, clearTimeout, Blob, File, Promise, URLSearchParams,
  uid: () => 'k' + (++seq),
  location: {search: ''},
  window: {addEventListener() {}},
  document: {querySelectorAll: () => []},
  URL: {createObjectURL: () => 'blob:live', revokeObjectURL() {}},
  $, escapeHTML: value => String(value ?? ''), photoBlob: () => new Blob(['x']),
  snapshotBatchPhoto: async file => ({name: `still-${saved.length}-${file.name}`, type: 'image/jpeg', bytes: new ArrayBuffer(1)}),
  stageLivePhotos: async photos => {
   if (failNext) { failNext = false; throw new Error('disk full'); }
   saved.push(photos.map(photo => photo.name));
  },
  batchUpload: {photos: []},
 });
 vm.runInContext(`const BATCH_PHOTO_LIMIT = ${Number(limit)};`, context);
 vm.runInContext(fs.readFileSync('static/live-logic.js', 'utf8'), context);
 vm.runInContext(fs.readFileSync('static/live.js', 'utf8'), context);
 context.grabLiveFrame = async () => new Blob(['jpeg'], {type: 'image/jpeg'});
 return {
  context, saved,
  fail() { failNext = true; },
  status: () => $('live-status').textContent,
 };
}

async function flush() {
 for (let step = 0; step < 8; step++) await new Promise(resolve => setTimeout(resolve, 0));
}

function names(photos) {
 return JSON.parse(JSON.stringify(photos));
}

test('removeLivePhoto puts the still back when the draft save fails', async () => {
 const page = harness(20);
 const hint = {name: '笔', model_visible: false, missing_evidence: '', action: '正面', degraded: ''};
 await page.context.rememberLiveStill(hint);
 await page.context.rememberLiveStill({...hint, action: '背面'});
 assert.deepEqual(names(page.saved.at(-1)), ['still-0-live.jpg', 'still-1-live.jpg']);
 page.fail();
 await page.context.removeLivePhoto('笔', 0);
 assert.match(String(page.status()), /disk full/);
 await page.context.$('live-location').onchange();
 assert.deepEqual(names(page.saved.at(-1)), ['still-0-live.jpg', 'still-1-live.jpg']);
});

test('two stills started together cannot pass the batch limit', async () => {
 const page = harness(2);
 const hint = {name: '笔', model_visible: false, missing_evidence: '', action: '正面', degraded: '', capture_suggested: false};
 await page.context.rememberLiveStill(hint);
 await Promise.all([
  page.context.rememberLiveStill({...hint, name: '夹子'}),
  page.context.rememberLiveStill({...hint, name: '新的'}),
 ]);
 assert.equal(page.saved.at(-1).length, 2);
 assert.equal(page.saved.length, 2);
});

test('a still that has not come back from the camera holds its slot', async () => {
 const page = harness(1);
 const waiting = [];
 page.context.grabLiveFrame = () => new Promise(resolve => waiting.push(resolve));
 const hint = {name: '笔', model_visible: false, missing_evidence: '', action: '正面', degraded: '', capture_suggested: false};
 const first = page.context.rememberLiveStill(hint);
 const second = page.context.rememberLiveStill({...hint, name: '夹子'});
 assert.equal(waiting.length, 1);
 waiting[0](new Blob(['jpeg'], {type: 'image/jpeg'}));
 await first;
 await second;
 assert.equal(page.saved.length, 1);
 assert.equal(page.saved[0].length, 1);
});

test('manual and auto stills stop at the batch limit, and wording does not recapture', async () => {
 const page = harness(2);
 const hint = {name: '笔', model_visible: false, missing_evidence: '', action: '正面', degraded: '', capture_suggested: true};
 page.context.showLiveHint(hint);
 await flush();
 page.context.showLiveHint({...hint, action: '侧面'});
 await flush();
 assert.equal(page.saved.at(-1).length, 1);
 await page.context.rememberLiveStill({...hint, name: '夹子', capture_suggested: false});
 assert.equal(page.saved.at(-1).length, 2);
 await page.context.rememberLiveStill({...hint, name: '新的', capture_suggested: false});
 assert.equal(page.saved.length, 2);
 assert.match(page.status(), /结束/);
 assert.match(page.status(), /删除/);
 page.context.showLiveHint({...hint, name: '第三件', action: '拍标签'});
 await flush();
 assert.equal(page.saved.at(-1).length, 2);
});
