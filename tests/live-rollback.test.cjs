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

test('a denied microphone still opens the camera without sound', async () => {
 const page = harness(20);
 const calls = [];
 page.context.navigator = {mediaDevices: {getUserMedia(constraints) {
  calls.push(constraints.audio === true);
  if (constraints.audio) return Promise.reject(new Error('denied'));
  return Promise.resolve({id: 'video-only'});
 }}};
 const opened = await page.context.requestLiveCamera();
 assert.deepEqual(calls, [true, true, false]);
 assert.equal(opened.silent, true);
 assert.equal(opened.stream.id, 'video-only');
});

test('removeLivePhoto puts the still back when the draft save fails', async () => {
 const page = harness(20);
 const hint = {name: '笔', model_visible: false, missing_evidence: '', action: '正面', degraded: ''};
 await page.context.rememberLiveStill(hint);
 await page.context.rememberLiveStill({...hint, action: '背面'});
 assert.deepEqual(names(page.saved.at(-1)), ['still-0-live.jpg', 'still-1-live.jpg']);
 page.fail();
 await page.context.removeLivePhoto('1', 0);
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
 assert.equal(page.context.liveSessionState().shots, 1);
});

test('a failed draft save refunds the auto-capture quota and a retry can use it', async () => {
 const page = harness(20);
 const hint = {name: '牙膏', model_visible: false, missing_evidence: '背面', action: '翻到背面', seen: '正面品牌', capture_suggested: false, degraded: '', same_item: true};
 page.fail();
 await page.context.applyLiveHint(hint, false);
 const failed = page.context.liveSessionState();
 assert.equal(failed.shots, 0);
 assert.equal(failed.pending, false);
 assert.match(String(page.status()), /disk full/);
 await page.context.applyLiveHint(hint, true);
 const saved = page.context.liveSessionState();
 assert.equal(saved.shots, 1);
 assert.equal(saved.pending, false);
 assert.equal(saved.name, '牙膏');
 assert.equal(page.saved.at(-1).length, 1);
});

test('reopening the live view resets memory and the capture quota together', async () => {
 const page = harness(20);
 const hint = {name: '牙膏', seen: '正面品牌', model_visible: false, missing_evidence: '', action: '', capture_suggested: true, degraded: '', same_item: true};
 await page.context.applyLiveHint(hint, false);
 assert.equal(page.context.liveSessionState().shots, 1);
 page.context.resetLiveViewState();
 const reset = page.context.liveSessionState();
 assert.equal(reset.shots, 0);
 assert.equal(reset.pending, false);
 assert.equal(reset.name, '');
 assert.equal(reset.itemSeq, 2);
 assert.equal(reset.falseStreak, 0);
});

function liveFrame(name, seen, same) {
 return {name, seen, model_visible: false, missing_evidence: '背面', action: '翻到背面', capture_suggested: false, degraded: '', same_item: same};
}

test('one false frame does not rewrite the current item or take a shot', async () => {
 const page = harness(20);
 await page.context.applyLiveHint(liveFrame('牙膏', '正面品牌', true), false);
 await page.context.applyLiveHint(liveFrame('电动牙刷', '刷头', false), true);
 const pending = page.context.liveSessionState();
 assert.equal(pending.itemSeq, 1);
 assert.equal(pending.falseStreak, 1);
 assert.equal(pending.name, '牙膏');
 assert.equal(pending.memorySeen.join('、'), '正面品牌');
 assert.equal(pending.shots, 1);
 assert.equal(pending.pending, false);
 assert.equal(page.context.liveGroupKeys().join(','), '1');
 assert.equal(page.context.liveItemRecord().labels, '牙膏');
 assert.equal(page.context.liveItemRecord().notes.includes('电动牙刷'), false);
 assert.equal(page.context.liveItemRecord().notes.includes('刷头'), false);
 assert.match(page.context.liveItemRecord().context, /名称：牙膏/);
 assert.equal(page.context.liveItemRecord().context.includes('电动牙刷'), false);
 assert.match(page.context.$('live-overlay').textContent, /电动牙刷/);
 await page.context.applyLiveHint(liveFrame('牙膏', '背面规格', true), true);
 const back = page.context.liveSessionState();
 assert.equal(back.itemSeq, 1);
 assert.equal(back.falseStreak, 0);
 assert.equal(back.name, '牙膏');
 assert.equal(back.memorySeen.join('、'), '正面品牌、背面规格');
 assert.equal(back.shots, 2);
 assert.equal(page.context.liveGroupKeys().join(','), '1');
});

test('two consecutive false frames open a second item and keep the first', async () => {
 const page = harness(20);
 await page.context.applyLiveHint(liveFrame('笔', '笔身', true), false);
 await page.context.applyLiveHint(liveFrame('笔记本', '封面', false), true);
 assert.equal(page.context.liveSessionState().itemSeq, 1);
 assert.equal(page.context.liveSessionState().name, '笔');
 assert.match(page.context.liveItemRecord().context, /名称：笔/);
 assert.equal(page.context.liveItemRecord().context.includes('笔记本'), false);
 await page.context.applyLiveHint(liveFrame('笔记本', '封底', false), true);
 const next = page.context.liveSessionState();
 assert.equal(next.itemSeq, 2);
 assert.equal(next.falseStreak, 0);
 assert.equal(next.name, '笔记本');
 assert.equal(next.shots, 1);
 assert.equal(next.memorySeen.join('、'), '封底');
 assert.equal(page.context.liveGroupKeys().join(','), '1,2');
 assert.equal(page.context.liveItemRecord().labels, '笔,笔记本');
 const notes = page.context.liveItemRecord().notes.split('|');
 assert.match(notes[0], /^笔 /);
 assert.equal(notes[0].includes('笔记本'), false);
 assert.match(notes[1], /^笔记本 /);
});

test('a later name does not replace the name stamped on an earlier photo', async () => {
 const page = harness(20);
 await page.context.applyLiveHint(liveFrame('磁吸无线充移动电源', '正面', true), false);
 await page.context.applyLiveHint(liveFrame('Ola Friend', '耳机', true), true);
 const notes = page.context.liveItemRecord().notes.split('|');
 assert.match(notes[0], /磁吸无线充移动电源/);
 assert.equal(notes[0].includes('Ola Friend'), false);
 assert.match(notes[1], /Ola Friend/);
 assert.equal(notes[1].includes('磁吸无线充移动电源'), false);
});

test('false then true then false does not switch items', async () => {
 const page = harness(20);
 await page.context.applyLiveHint(liveFrame('牙膏', '正面品牌', true), false);
 await page.context.applyLiveHint(liveFrame('牙刷', '刷毛', false), true);
 await page.context.applyLiveHint(liveFrame('牙膏', '正面品牌', true), true);
 await page.context.applyLiveHint(liveFrame('笔记本', '封面', false), true);
 const state = page.context.liveSessionState();
 assert.equal(state.itemSeq, 1);
 assert.equal(state.falseStreak, 1);
 assert.equal(state.name, '牙膏');
 assert.equal(state.shots, 1);
 assert.equal(page.context.liveGroupKeys().join(','), '1');
 assert.equal(page.context.liveItemRecord().labels, '牙膏');
});

test('capture count uses groups that have photos', async () => {
 const page = harness(20);
 await page.context.applyLiveHint(liveFrame('笔', '笔身', true), false);
 page.context.resetLiveItem();
 page.context.resetLiveItem();
 await page.context.applyLiveHint(liveFrame('夹子', '正面', true), false);
 assert.equal(page.context.liveSessionState().itemSeq, 3);
 assert.equal(page.context.liveGroupKeys().join(','), '1,3');
 assert.match(page.status(), /第 2 件/);
 assert.match(page.status(), /共 2 张/);
 assert.equal(page.status().includes('第 3 件'), false);
 assert.equal(page.context.$('live-count').textContent, '当前 2 件 · 2 张');
});
