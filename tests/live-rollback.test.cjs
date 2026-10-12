const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

function harness(limit) {
 const elements = new Map();
 const element = () => ({
  value: 'loc', textContent: '', disabled: false, innerHTML: '', checked: false,
  classList: {contains() { return false; }, add() {}, remove() {}, toggle() {}},
  play() { return Promise.resolve(); },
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
  document: {
   hidden: false,
   visibilityState: 'visible',
   _listeners: [],
   querySelectorAll: () => [],
   addEventListener(type, fn) { this._listeners.push({type, fn}); },
   getElementById(id) { return $(id); },
   createElement() { return element(); },
   body: {appendChild() {}, removeChild() {}},
  },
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

function liveHint(name) {
 return {name, model_visible: false, missing_evidence: '', action: '正面', degraded: '', capture_suggested: false};
}

function recorderDouble(calls, linkResult) {
 return {
  currentId: () => 'NEW',
  notePendingLink: async (sessionId, batchId) => { calls.push(['note', sessionId, batchId]); },
  forgetPendingLink: async (sessionId, batchId) => { calls.push(['forget', sessionId, batchId]); },
  releaseFailedBatch: async (sessionId, batchId) => { calls.push(['release', sessionId, batchId]); },
  holdBatchUntilSaved(batchId) { calls.push(['hold', batchId]); },
  noteBatchReady(batchId) { calls.push(['ready', batchId]); },
  rememberCapture: async record => { calls.push(['capture', record.sessionId, record.draftKey, record.offset, record.photoId]); },
  captureRecords(photos, sessionId) {
   return photos.filter(photo => photo.liveRecording === sessionId).map(photo => ({
    photo_id: photo.id, offset_seconds: photo.liveOffset,
   }));
  },
  linkBatch: async (batchId, captures, sessionId) => {
   calls.push(['link', sessionId, batchId, JSON.parse(JSON.stringify(captures))]);
   return linkResult;
  },
  markLinkDone: async (sessionId, batchId) => { calls.push(['done', sessionId, batchId]); },
  armFinish: async () => { calls.push(['arm']); },
  resumeLinks: async () => { calls.push(['resume']); },
  pendingCount: async () => 1,
 };
}

function classList() {
 const names = new Set();
 return {
  contains: name => names.has(name),
  add: name => names.add(name),
  remove: name => names.delete(name),
  toggle(name, force) {
   const on = force === undefined ? !names.has(name) : !!force;
   if (on) names.add(name);
   else names.delete(name);
   return on;
  },
 };
}

test('commit links every recording with the capture time from that recording', async () => {
 const page = harness(20);
 const calls = [];
 const oldPhoto = {id: 'pA', draftKey: 'dA', liveRecording: 'OLD', liveOffset: 300, liveItem: 1, liveLabel: '旧杯子', source: 'live'};
 const newPhoto = {id: 'pB', draftKey: 'dB', liveRecording: 'NEW', liveOffset: 4, liveItem: 2, liveLabel: '新杯子', source: 'live'};
 page.context.liveGroups = [{key: '1', label: '旧杯子', photos: [oldPhoto, newPhoto]}];
 page.context.batchUpload.id = 'BATCH';
 page.context.finishLiveBatch = async () => ({id: 'BATCH'});
 page.context.LiveRecorder = recorderDouble(calls, {ok: true});
 await page.context.commitLiveBatch([oldPhoto, newPhoto], {stay: true});
 assert.deepEqual(calls, [
  ['hold', 'BATCH'],
  ['note', 'OLD', 'BATCH'],
  ['capture', 'OLD', 'dA', 300, 'pA'],
  ['note', 'NEW', 'BATCH'],
  ['capture', 'NEW', 'dB', 4, 'pB'],
  ['ready', 'BATCH'],
  ['link', 'OLD', 'BATCH', [{photo_id: 'pA', offset_seconds: 300}]],
  ['done', 'OLD', 'BATCH'],
  ['link', 'NEW', 'BATCH', [{photo_id: 'pB', offset_seconds: 4}]],
  ['done', 'NEW', 'BATCH'],
 ]);
});

test('a failed batch save is not reported as a recording link failure', async () => {
 const page = harness(20);
 const calls = [];
 await page.context.rememberLiveStill(liveHint('杯子'));
 const photo = page.context.livePhotos()[0];
 photo.liveRecording = 'OLD';
 photo.liveOffset = 3;
 photo.id = 'pA';
 page.context.batchUpload.id = 'BATCH';
 page.context.finishLiveBatch = async () => { throw new Error('第 1 张照片上传失败。草稿已保留，可再次点击重试。'); };
 page.context.LiveRecorder = recorderDouble(calls, null);
 await assert.rejects(() => page.context.commitLiveBatch([photo], {stay: true}), error => {
  assert.match(error.message, /草稿已保留/);
  assert.equal(error.message.includes('录像关联'), false);
  return true;
 });
 assert.deepEqual(calls, [
  ['hold', 'BATCH'],
  ['note', 'OLD', 'BATCH'],
  ['capture', 'OLD', photo.draftKey, 3, 'pA'],
  ['release', 'OLD', 'BATCH'],
  ['ready', 'BATCH'],
 ]);
 assert.equal(page.context.batchUpload.id, 'BATCH');
 assert.equal(page.context.livePhotos().length, 1);
});

test('a saved batch still resumes the link when the association itself fails', async () => {
 const page = harness(20);
 const calls = [];
 await page.context.rememberLiveStill(liveHint('旧杯子'));
 await page.context.rememberLiveStill(liveHint('新杯子'));
 const [oldPhoto, newPhoto] = page.context.livePhotos();
 oldPhoto.liveRecording = 'OLD';
 oldPhoto.liveOffset = 300;
 oldPhoto.id = 'pA';
 newPhoto.liveRecording = 'NEW';
 newPhoto.liveOffset = 4;
 newPhoto.id = 'pB';
 page.context.batchUpload.id = 'BATCH';
 page.context.finishLiveBatch = async () => ({id: 'BATCH'});
 page.context.LiveRecorder = recorderDouble(calls, null);
 await assert.rejects(() => page.context.commitLiveBatch([oldPhoto, newPhoto], {stay: true}), /刷新页面后会继续/);
 assert.deepEqual(calls.filter(call => call[0] === 'note'), [['note', 'OLD', 'BATCH'], ['note', 'NEW', 'BATCH']]);
 assert.deepEqual(calls.filter(call => call[0] === 'capture').map(call => [call[1], call[3], call[4]]), [
  ['OLD', 300, 'pA'],
  ['NEW', 4, 'pB'],
 ]);
 assert.equal(calls.some(call => call[0] === 'done'), false);
 assert.equal(page.context.livePhotos().length, 0);
});

test('a full batch without a location keeps asking for one until it is chosen', async () => {
 const page = harness(1);
 page.context.$('live-location').value = '';
 const hint = liveHint('笔');
 await page.context.rememberLiveStill(hint);
 assert.match(page.status(), /存放位置/);
 assert.equal(page.status().includes('结束'), false);
 page.context.showLiveHint({...hint, name: '另一件', capture_suggested: true});
 await flush();
 assert.match(page.status(), /存放位置/);
 assert.equal(page.status().includes('删除'), false);
 let saved = 0;
 page.context.finishLiveBatch = async () => { saved += 1; return {id: 'BATCH'}; };
 page.context.$('live-location').value = 'loc';
 await page.context.$('live-location').onchange();
 assert.equal(saved, 1);
 assert.match(page.status(), /可以继续拍/);
});

test('a failed rotate offers retry and ending waits until that save finishes', async () => {
 const page = harness(1);
 const retry = page.context.$('live-rotate-retry');
 retry.classList = classList();
 page.context.finishLiveBatch = async () => { throw new Error('照片上传失败。草稿已保留，可再次点击重试。'); };
 await page.context.rememberLiveStill(liveHint('笔'));
 assert.match(page.status(), /草稿已保留/);
 assert.equal(page.status().includes('录像关联'), false);
 assert.equal(retry.classList.contains('hidden'), false);
 let saved = 0;
 page.context.finishLiveBatch = async () => { saved += 1; return {id: 'BATCH'}; };
 await retry.onclick();
 assert.equal(saved, 1);
 assert.equal(retry.classList.contains('hidden'), true);

 const later = harness(1);
 const calls = [];
 let release;
 later.context.LiveRecorder = recorderDouble(calls, {ok: true});
 later.context.finishLiveBatch = () => new Promise(resolve => { release = () => resolve({id: 'BATCH'}); });
 const still = later.context.rememberLiveStill(liveHint('杯子'));
 await flush();
 assert.equal(typeof release, 'function');
 assert.equal(calls.includes('arm') || calls.some(call => call[0] === 'arm'), false);
 const ending = later.context.$('live-finish').onclick();
 await flush();
 assert.equal(calls.some(call => call[0] === 'arm'), false);
 release();
 await still;
 await ending;
 assert.equal(calls.some(call => call[0] === 'arm'), true);
});

test('deleting photos below a full batch hides the rotate retry', async () => {
 const page = harness(1);
 const retry = page.context.$('live-rotate-retry');
 retry.classList = classList();
 page.context.finishLiveBatch = async () => { throw new Error('照片上传失败。草稿已保留，可再次点击重试。'); };
 await page.context.rememberLiveStill(liveHint('笔'));
 assert.equal(retry.classList.contains('hidden'), false);
 await page.context.removeLivePhoto('1', 0);
 assert.equal(page.context.livePhotos().length, 0);
 assert.equal(retry.classList.contains('hidden'), true);
});

function memoryIndexedDb() {
 const stores = {meta: new Map(), segments: new Map()};
 function clone(value) {
  if (value === undefined) return undefined;
  return structuredClone(value);
 }
 function inRange(key, range) {
  if (range == null) return true;
  const text = String(key);
  const lower = range.lower == null ? '' : String(range.lower);
  const upper = range.upper == null ? '\uffff\uffff' : String(range.upper);
  return text >= lower && text <= upper;
 }
 function transaction(storeName) {
  const store = stores[storeName];
  const tx = {};
  tx.objectStore = () => ({
   put(value, key) { store.set(key, clone(value)); return {}; },
   delete(key) { store.delete(key); return {}; },
   get(key) { return {result: clone(store.get(key))}; },
   getAll(range) {
    const rows = [];
    for (const [key, value] of store.entries()) if (inRange(key, range)) rows.push(clone(value));
    return {result: rows};
   },
  });
  queueMicrotask(() => { if (typeof tx.oncomplete === 'function') tx.oncomplete(); });
  return tx;
 }
 return {
  stores,
  open() {
   const request = {result: {transaction}};
   queueMicrotask(() => { if (typeof request.onsuccess === 'function') request.onsuccess(); });
   return request;
  },
 };
}

test('a tab killed after the server saves still links that recording on refresh', async () => {
 const page = harness(20);
 await page.context.rememberLiveStill(liveHint('杯子'));
 const photo = page.context.livePhotos()[0];
 photo.liveRecording = 'OLD';
 photo.liveOffset = 300;
 photo.id = 'pA';
 page.context.batchUpload.id = 'BATCH';
 const indexedDB = memoryIndexedDb();
 const calls = [];
 page.context.indexedDB = indexedDB;
 page.context.crypto = crypto;
 page.context.FormData = class { append() {} };
 page.context.api = async (requestPath, options) => {
  calls.push({path: String(requestPath), body: options && options.body});
  if (String(requestPath).endsWith('/batch')) return {status: 'ready', batch_id: 'BATCH'};
  return {status: 'recording'};
 };
 vm.runInContext(fs.readFileSync('static/live-recorder.js', 'utf8') + '\nglobalThis.LiveRecorder = LiveRecorder;\n', page.context);
 let serverSaved = false;
 page.context.finishLiveBatch = () => {
  serverSaved = true;
  return new Promise(() => {});
 };
 const hanging = page.context.commitLiveBatch([photo], {stay: true});
 hanging.catch(() => {});
 await flush();
 assert.equal(serverSaved, true);
 const links = [...indexedDB.stores.meta.values()].filter(row => row && row.kind === 'link');
 assert.equal(links.length, 1);
 assert.equal(links[0].sessionId, 'OLD');
 assert.equal(links[0].batchId, 'BATCH');
 assert.equal(links[0].linked, false);
 const captures = [...indexedDB.stores.meta.values()].filter(row => row && row.kind === 'capture' && row.batchId === 'BATCH');
 assert.equal(captures.length, 1);
 assert.equal(captures[0].photoId, 'pA');
 assert.equal(captures[0].offset, 300);

 page.context.$('live-status').textContent = '录像关联未完成，刷新页面后会继续';
 page.context.$('live-backfill').textContent = '录像关联未完成，刷新页面后会继续';
 const revived = vm.createContext({
  indexedDB, console, Blob, FormData: page.context.FormData, URLSearchParams, crypto,
  window: page.context.window, setTimeout, clearTimeout, api: page.context.api,
 });
 vm.runInContext(fs.readFileSync('static/live-recorder.js', 'utf8') + '\nglobalThis.LiveRecorder = LiveRecorder;\n', revived);
 assert.equal(await revived.LiveRecorder.resumeLinks(), false);
 const link = calls.find(call => String(call.path).endsWith('/batch'));
 assert.equal(link.body.batch_id, 'BATCH');
 assert.equal(link.body.captures[0].photo_id, 'pA');
 assert.equal(link.body.captures[0].offset_seconds, 300);
 assert.equal([...indexedDB.stores.meta.values()].some(row => row && row.kind === 'link'), false);
 assert.equal(page.status(), '录像已关联');
 assert.equal(page.context.$('live-backfill').textContent, '');
});

function attachRecorder(page, indexedDB, calls) {
 page.context.indexedDB = indexedDB;
 page.context.crypto = crypto;
 page.context.FormData = class { append() {} };
 page.context.api = async (requestPath, options) => {
  calls.push({path: String(requestPath), body: options && options.body});
  if (String(requestPath).endsWith('/batch')) return {status: 'ready', batch_id: options && options.body && options.body.batch_id};
  return {status: 'recording'};
 };
 vm.runInContext(fs.readFileSync('static/live-recorder.js', 'utf8') + '\nglobalThis.LiveRecorder = LiveRecorder;\n', page.context);
}

function revivedRecorder(indexedDB, api) {
 const revived = vm.createContext({
  indexedDB, console, Blob, FormData: class { append() {} }, URLSearchParams, crypto,
  window: {}, setTimeout, clearTimeout, api,
 });
 vm.runInContext(fs.readFileSync('static/live-recorder.js', 'utf8') + '\nglobalThis.LiveRecorder = LiveRecorder;\n', revived);
 return revived.LiveRecorder;
}

test('a failed save clears the old batch tag so the next save can still link', async () => {
 const page = harness(20);
 const kept = {id: 'pA', draftKey: 'dA', liveRecording: 'OLD', liveOffset: 300, liveItem: 1, liveLabel: '杯子', source: 'live'};
 const dropped = {draftKey: 'dB', liveRecording: 'OLD', liveOffset: 4, liveItem: 1, liveLabel: '杯子', source: 'live'};
 page.context.liveGroups = [{key: '1', label: '杯子', photos: [kept, dropped]}];
 page.context.batchUpload.id = 'BATCH';
 const indexedDB = memoryIndexedDb();
 const calls = [];
 attachRecorder(page, indexedDB, calls);
 page.context.finishLiveBatch = async () => { throw new Error('第 1 张照片上传失败。草稿已保留，可再次点击重试。'); };
 await assert.rejects(() => page.context.commitLiveBatch([kept, dropped], {stay: true}), /草稿已保留/);
 const afterFailure = [...indexedDB.stores.meta.values()];
 assert.equal(afterFailure.some(row => row && row.kind === 'link'), false);
 assert.equal(afterFailure.filter(row => row && row.kind === 'capture' && row.batchId).length, 0);
 assert.equal(page.context.batchUpload.id, 'BATCH');
 const nextId = 'BATCH';

 page.context.liveGroups = [{key: '1', label: '杯子', photos: [kept]}];
 let serverSaved = false;
 page.context.finishLiveBatch = () => {
  serverSaved = true;
  return new Promise(() => {});
 };
 const hanging = page.context.commitLiveBatch([kept], {stay: true});
 hanging.catch(() => {});
 await flush();
 assert.equal(serverSaved, true);
 const links = [...indexedDB.stores.meta.values()].filter(row => row && row.kind === 'link');
 assert.equal(links.length, 1);
 assert.equal(links[0].batchId, nextId);
 const revived = revivedRecorder(indexedDB, page.context.api);
 assert.equal(await revived.resumeLinks(), false);
 const link = calls.find(call => String(call.path).endsWith('/batch'));
 assert.equal(link.body.batch_id, nextId);
 assert.equal(link.body.captures.length, 1);
 assert.equal(link.body.captures[0].photo_id, 'pA');
 assert.equal([...indexedDB.stores.meta.values()].some(row => row && row.kind === 'link'), false);
});

test('a deleted photo that already uploaded is not sent with the next batch', async () => {
 const page = harness(20);
 const kept = {id: 'pA', draftKey: 'dA', liveRecording: 'OLD', liveOffset: 300, liveItem: 1, liveLabel: '杯子', source: 'live'};
 const gone = {id: 'pGone', draftKey: 'dB', liveRecording: 'OLD', liveOffset: 4, liveItem: 1, liveLabel: '杯子', source: 'live'};
 page.context.liveGroups = [{key: '1', label: '杯子', photos: [kept, gone]}];
 page.context.batchUpload.id = 'BATCH';
 const indexedDB = memoryIndexedDb();
 const calls = [];
 attachRecorder(page, indexedDB, calls);
 page.context.finishLiveBatch = async () => { throw new Error('这一批没有保存。草稿已保留，可再次点击重试。'); };
 await assert.rejects(() => page.context.commitLiveBatch([kept, gone], {stay: true}), /草稿已保留/);
 page.context.liveGroups = [{key: '1', label: '杯子', photos: [kept]}];
 const nextId = page.context.batchUpload.id;
 let serverSaved = false;
 page.context.finishLiveBatch = () => {
  serverSaved = true;
  return new Promise(() => {});
 };
 const hanging = page.context.commitLiveBatch([kept], {stay: true});
 hanging.catch(() => {});
 await flush();
 assert.equal(serverSaved, true);
 const revived = revivedRecorder(indexedDB, page.context.api);
 assert.equal(await revived.resumeLinks(), false);
 const link = calls.find(call => String(call.path).endsWith('/batch'));
 assert.equal(link.body.batch_id, nextId);
 assert.equal(link.body.captures.length, 1);
 assert.equal(link.body.captures[0].photo_id, 'pA');
 assert.equal([...indexedDB.stores.meta.values()].some(row => row && row.kind === 'link' && row.batchId === nextId), false);
});

test('finish without a location keeps an in-flight still', async () => {
 const page = harness(20);
 await page.context.rememberLiveStill(liveHint('笔'));
 page.context.$('live-location').value = '';
 const waiting = [];
 page.context.grabLiveFrame = () => new Promise(resolve => waiting.push(resolve));
 const still = page.context.rememberLiveStill({...liveHint('笔'), name: '夹子'});
 let armed = false;
 page.context.LiveRecorder = {armFinish: async () => { armed = true; }, currentId: () => ''};
 const ending = page.context.$('live-finish').onclick();
 await flush();
 await ending;
 assert.equal(armed, false);
 assert.match(page.status(), /存放位置/);
 assert.equal(page.context.window.__liveFinishNotice, false);
 waiting[0](new Blob(['jpeg'], {type: 'image/jpeg'}));
 await still;
 assert.equal(page.context.livePhotos().length, 2);
 assert.equal(page.context.$('live-finish').disabled, false);
});

test('a failed finish clears the pause and resumes sampling', async () => {
 const page = harness(20);
 await page.context.rememberLiveStill(liveHint('笔'));
 const scheduled = [];
 page.context.scheduleLiveSample = delay => { scheduled.push(delay); };
 page.context.finishLiveBatch = async () => { throw new Error('保存失败'); };
 page.context.LiveRecorder = {armFinish: async () => {}, currentId: () => '', pendingCount: async () => 0};
 await page.context.$('live-finish').onclick();
 assert.equal(page.context.window.__liveFinishNotice, false);
 assert.ok(scheduled.length >= 1);
 assert.match(page.status(), /保存失败/);
 assert.equal(page.context.$('live-finish').disabled, false);
});

test('a shutter failure is shown and does not reject the click', async () => {
 const page = harness(20);
 page.context.snapshotBatchPhoto = async () => { throw new Error('预览失败'); };
 await page.context.$('live-shutter').onclick();
 assert.match(page.status(), /预览失败/);
 assert.equal(page.context.livePhotos().length, 0);
});

test('a thrown client log still re-enables finish', async () => {
 const page = harness(20);
 await page.context.rememberLiveStill(liveHint('笔'));
 page.context.ClientLog = {record() { throw new Error('log down'); }};
 page.context.finishLiveBatch = async () => ({id: 'BATCH'});
 page.context.LiveRecorder = {armFinish: async () => {}, currentId: () => '', pendingCount: async () => 1};
 const button = page.context.$('live-finish');
 await button.onclick();
 assert.equal(button.disabled, false);
});

test('hiding the page stops the camera and showing it opens the camera again', async () => {
 const page = harness(20);
 const video = page.context.$('live-video');
 const track = {stop() { track.stopped = true; }};
 video.srcObject = {getTracks: () => [track]};
 page.context.locationOptions = () => '';
 page.context.enhanceLocationSelect = () => {};
 page.context.restoreBatchUpload = async () => {};
 page.context.navigator = {mediaDevices: {getUserMedia: async () => ({getTracks() { return []; }, getAudioTracks() { return []; }})}};
 page.context.scheduleLiveSample = () => {};
 page.context.LiveRecorder = {
  start() { page.context.started = true; },
  pause() { page.context.paused = true; },
  bindStatus() {},
  resume() {},
  currentId() { return ''; },
 };
 const handler = page.context.document._listeners.find(item => item.type === 'visibilitychange');
 assert.ok(handler);
 page.context.document.hidden = true;
 page.context.document.visibilityState = 'hidden';
 handler.fn();
 assert.equal(video.srcObject, null);
 assert.equal(track.stopped, true);
 assert.equal(page.context.paused, true);
 page.context.document.hidden = false;
 page.context.document.visibilityState = 'visible';
 const opening = handler.fn();
 await opening;
 await flush();
 assert.equal(page.context.started, true);
 assert.ok(video.srcObject);
});

test('an open microphone suppresses the spoken hint', () => {
 const page = harness(20);
 const spoken = [];
 page.context.window.speechSynthesis = {cancel() {}, speak() { spoken.push(1); }};
 page.context.$('live-speech').checked = true;
 page.context.LiveRecorder = {audible: () => true};
 page.context.showLiveHint({name: '笔', model_visible: false, missing_evidence: '', action: '正面', degraded: '', capture_suggested: false}, false);
 assert.equal(page.context.$('live-speech').checked, false);
 assert.match(page.context.$('live-speech-note').textContent, /语音播报/);
 assert.equal(spoken.length, 0);
});
