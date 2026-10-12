const {test} = require('node:test');
const assert = require('node:assert/strict');
const recorder = require('../static/live-recorder.js');

test('slice mode defaults to timeslice concat and tests can select either mode', () => {
 assert.equal(recorder.SLICE_MODE, 'A');
 assert.equal(recorder.configuredMode(new URLSearchParams('')), 'A');
 assert.equal(recorder.configuredMode(new URLSearchParams('liveSlice=B')), 'B');
 assert.equal(recorder.configuredMode(new URLSearchParams('liveSlice=nope')), 'A');
 assert.equal(recorder.configuredSliceMs(new URLSearchParams('')), recorder.SLICE_MS);
 assert.equal(recorder.configuredSliceMs(new URLSearchParams('liveSliceMs=700')), 700);
});

test('recording status tells the user what is still on this phone', () => {
 assert.equal(recorder.recordStatus({recording: true, pending: 0}), '录制中');
 assert.equal(recorder.recordStatus({recording: true, pending: 2}), '录制中 · 待上传 2 段');
 assert.equal(recorder.recordStatus({recording: false, pending: 3}), '待上传 3 段');
 assert.equal(recorder.recordStatus({uploaded: 4}), '已上传');
 assert.equal(recorder.recordStatus({serverStatus: 'ready'}), '已上传');
 assert.equal(recorder.recordStatus({ending: true, pending: 2}), '还有 2 段没传完（已上传 0/2），请不要关闭页面');
 assert.equal(recorder.recordStatus({ending: true, pending: 2, uploaded: 3}), '还有 2 段没传完（已上传 3/5），请不要关闭页面');
 assert.equal(recorder.recordStatus({recording: true, pending: 6}), '录制中 · 待上传 6 段');
 assert.equal(recorder.recordStatus({recording: true, pending: 7, sliceMs: 5000}), '上传落后 35 秒，建议连 Wi-Fi');
 assert.equal(recorder.backlogSeconds(6, 5000), 30);
 assert.equal(recorder.recordStatus({serverStatus: 'concat_failed'}), '拼接失败，片段已保留');
 assert.equal(recorder.recordStatus({failed: true}), '录像未开始，拍照不受影响');
 assert.equal(recorder.recordStatus({recording: true, pending: 0, silent: true}), '没有录到声音。录制中');
 assert.equal(recorder.recordStatus({silent: true}), '没有录到声音');
});

test('sequence numbers continue after a refresh and do not reuse a stored segment', () => {
 const first = recorder.takeSequence({nextSequence: 1});
 const second = recorder.takeSequence(first.session);
 assert.deepEqual([first.sequence, second.sequence], [1, 2]);
 const plan = recorder.resumePlan([{sequence: 2}, {sequence: 1}], 1);
 assert.deepEqual(plan.upload, [1, 2]);
 assert.equal(plan.nextSequence, 3);
 assert.equal(recorder.resumePlan([], 4).nextSequence, 4);
});

test('a segment larger than one request stays local and is not a silent hole', () => {
 assert.equal(recorder.segmentTooLarge(recorder.MAX_SEGMENT_BYTES), false);
 assert.equal(recorder.segmentTooLarge(recorder.MAX_SEGMENT_BYTES + 1), true);
 assert.deepEqual(recorder.chunkPlan(recorder.MAX_SEGMENT_BYTES, 'A'), {parts: 1, oversized: false});
 assert.deepEqual(recorder.chunkPlan(recorder.MAX_SEGMENT_BYTES + 1, 'A'), {parts: 2, oversized: false});
 assert.deepEqual(recorder.chunkPlan(recorder.MAX_SEGMENT_BYTES * 2 + 1, 'B'), {parts: 1, oversized: true});
 assert.match(recorder.recordStatus({oversized: true, pending: 1}), /已留在本机/);
 assert.match(recorder.recordStatus({oversized: true}), /成片不会生成/);
});

test('opening the camera again settles the old session and starts a new one', () => {
 assert.deepEqual(recorder.handoff({id: 'old', ended: false, nextSequence: 4}), {previousId: 'old', startNew: true});
 assert.deepEqual(recorder.handoff({id: 'old', ended: true}), {previousId: '', startNew: true});
 assert.deepEqual(recorder.handoff(null), {previousId: '', startNew: true});
 assert.ok(recorder.END_TIMEOUT_MS > 180000);
 const open = recorder.pendingSessions([
  {id: 'sess-1', ended: false, nextSequence: 3},
  {id: 'sess-2', ended: false, nextSequence: 2},
  {id: 'sess-1', ended: false, nextSequence: 3},
  {id: 'sess-3', ended: true},
  null,
 ]);
 assert.deepEqual(open.map(item => item.id), ['sess-1', 'sess-2']);
});

test('missing sequence numbers stay missing until those bytes arrive', () => {
 assert.deepEqual(recorder.missingSequences([1, 3], 3), [2]);
 assert.deepEqual(recorder.missingSequences([1, 2], 2), []);
});

test('mime selection prefers a complete mp4 and still has a webm fallback', () => {
 assert.equal(recorder.pickMime(type => type === 'video/webm'), 'video/webm');
 assert.equal(recorder.pickMime(type => type.startsWith('video/mp4')), 'video/mp4');
 assert.equal(recorder.pickMime(type => type.includes('opus'), true), 'video/webm;codecs=vp9,opus');
 assert.equal(recorder.BITS_PER_SECOND, 1000000);
 assert.equal(recorder.BACKLOG_SEGMENTS, 6);
});

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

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

class FakeRecorder {
 constructor() { FakeRecorder.last = this; this.state = 'inactive'; }
 static isTypeSupported() { return true; }
 start() { this.state = 'recording'; }
 stop() { this.state = 'inactive'; if (this.onstop) this.onstop(); }
}

function heldTimers() {
 const queued = [];
 return {
  setTimeout(fn) { queued.push(fn); return queued.length; },
  clearTimeout(id) { if (id) queued[id - 1] = null; },
 };
}

function loadRecorder(indexedDB, extras) {
 const context = vm.createContext(Object.assign({
  indexedDB, console, Blob, FormData, URLSearchParams, crypto, window: {}, MediaRecorder: FakeRecorder,
 }, extras));
 const source = fs.readFileSync(path.join(__dirname, '../static/live-recorder.js'), 'utf8');
 vm.runInContext(source + '\nglobalThis.LiveRecorder = LiveRecorder;\n', context);
 return context.LiveRecorder;
}

async function flush() {
 for (let step = 0; step < 20; step += 1) await new Promise(resolve => setImmediate(resolve));
}

test('an offline reopen keeps every unfinished session until each one uploads and ends', async () => {
 const indexedDB = memoryIndexedDb();
 const calls = [];
 let online = false;
 async function api(requestPath, options) {
  calls.push({path: String(requestPath), body: options && options.body, online});
  if (!online) throw new Error('offline');
  if (String(requestPath).endsWith('/end')) return {status: 'ready', missing: []};
  return {status: 'recording'};
 }
 const ids = ['11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222'];
 let nextId = 0;
 const timers = heldTimers();
 const first = loadRecorder(indexedDB, {
  api, uid() { return ids[nextId++]; }, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
 });
 async function recordChunks(count) {
  await first.start({});
  for (let index = 0; index < count; index += 1) {
   FakeRecorder.last.ondataavailable({data: new Blob([Uint8Array.from([index + 1, 2, 3, 4])])});
  }
  await first.pause();
 }
 await recordChunks(2);
 await recordChunks(1);
 await flush();
 assert.deepEqual([...indexedDB.stores.segments.keys()].sort(), [ids[0] + ':1', ids[0] + ':2', ids[1] + ':1']);
 online = true;
 const second = loadRecorder(indexedDB, {
  api, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
 });
 await second.resume();
 const ends = calls.filter(call => call.online && call.path.endsWith('/end'));
 assert.equal(ends.length, 2);
 const counts = Object.fromEntries(ends.map(call => [call.path.split('/')[4], call.body.segment_count]));
 assert.equal(counts[ids[0]], 2);
 assert.equal(counts[ids[1]], 1);
 assert.deepEqual([...indexedDB.stores.segments.keys()], []);
 assert.deepEqual([...indexedDB.stores.meta.keys()].filter(key => String(key).startsWith('session:')), []);
});

test('a recorder that rejects audio drops the track and remembers the silence', async () => {
 const indexedDB = memoryIndexedDb();
 let attempts = 0;
 class ChoosyRecorder {
  constructor(stream) {
   attempts += 1;
   this.state = 'inactive';
   if (stream && typeof stream.getAudioTracks === 'function' && stream.getAudioTracks().length) {
    throw new Error('audio mime unsupported');
   }
  }
  static isTypeSupported() { return true; }
  start() { this.state = 'recording'; }
  stop() { this.state = 'inactive'; if (this.onstop) this.onstop(); }
 }
 const live = loadRecorder(indexedDB, {
  MediaRecorder: ChoosyRecorder, setTimeout, clearTimeout,
  uid() { return '33333333-3333-4333-8333-333333333333'; },
  async api() { return {status: 'recording'}; },
 });
 const statuses = [];
 live.bindStatus(state => statuses.push(live.recordStatus(state)));
 const track = {stop() { track.stopped = true; }};
 const tracks = [track];
 const stream = {
  getAudioTracks() { return tracks.slice(); },
  removeTrack(value) {
   const index = tracks.indexOf(value);
   if (index >= 0) tracks.splice(index, 1);
  },
 };
 await live.start(stream, {silent: false});
 await flush();
 assert.equal(attempts, 2);
 assert.equal(track.stopped, true);
 assert.equal(statuses.at(-1), '没有录到声音。录制中');
 assert.equal(indexedDB.stores.meta.get('active').silent, true);
});

test('backfill status and capture alignment stay explicit', () => {
 assert.equal(recorder.backfillStatus({status: 'queued'}), '录像整理排队中');
 assert.equal(recorder.backfillStatus({status: 'retrying'}), '录像整理排队中');
 assert.equal(recorder.backfillStatus({status: 'running'}), '录像整理处理中');
 assert.equal(recorder.backfillStatus({status: 'ready', found: 2}), '录像整理完成，补出 2 件');
 assert.equal(recorder.backfillStatus({status: 'failed', error: '超时'}), '录像整理失败：超时');
 assert.equal(recorder.backfillStatus({}), '');
 assert.equal(recorder.captureOffset('not-a-date', 0), null);
 assert.equal(recorder.captureOffset('2026-10-12T00:00:00.000Z', Date.parse('2026-10-12T00:00:01.234Z')), 1.23);
 assert.equal(recorder.captureOffset('2026-10-12T00:00:01.000Z', Date.parse('2026-10-12T00:00:00.000Z')), 0);
 assert.deepEqual(recorder.captureRecords([
  {id: 'a.jpg', liveOffset: 1.2, liveItem: 2, liveLabel: '杯子', liveRecording: 'rec-1'},
  {id: 'old.jpg', liveOffset: 3, liveItem: 1, liveLabel: '旧录像', liveRecording: 'rec-0'},
  {liveOffset: 0, liveLabel: '没有编号', liveRecording: 'rec-1'},
  {id: 'b.jpg', liveLabel: '没有时间', liveRecording: 'rec-1'},
 ], 'rec-1'), [{photo_id: 'a.jpg', offset_seconds: 1.2, item_index: 2, label: '杯子'}]);
 assert.deepEqual(recorder.captureRecords([
  {id: 'a.jpg', liveOffset: 1, liveRecording: 'rec-1'},
 ], ''), []);
 assert.deepEqual(recorder.captureRecords([
  {id: 'same.jpg', liveOffset: 1.1, liveItem: 1, liveLabel: '螺丝', liveRecording: 'rec-1'},
  {id: 'same.jpg', liveOffset: 1.4, liveItem: 1, liveLabel: '螺丝', liveRecording: 'rec-1'},
 ], 'rec-1'), [{photo_id: 'same.jpg', offset_seconds: 1.1, item_index: 1, label: '螺丝'}]);
});

test('a reopened page links a batch with the capture saved when the photo was taken', async () => {
 const indexedDB = memoryIndexedDb();
 const calls = [];
 async function api(requestPath, options) {
  calls.push({path: String(requestPath), body: options && options.body});
  if (String(requestPath).includes('/batch')) return {status: 'recording', batch_id: 'batch-1', backfill: {status: ''}};
  return {status: 'recording'};
 }
 const first = loadRecorder(indexedDB, {api});
 await first.rememberCapture({sessionId: 'rec-1', draftKey: 'draft-1', offset: 4.5, itemIndex: 2, label: 'Ola Friend'});
 await first.notePendingLink('rec-1', 'batch-1');
 assert.equal(await first.resumeLinks(), true);
 assert.equal(calls.some(call => call.path.includes('/batch')), false);
 await first.rememberCapture({
  sessionId: 'rec-1', draftKey: 'draft-1', offset: 4.5, itemIndex: 2, label: 'Ola Friend', photoId: 'photo-1', batchId: 'batch-1',
 });
 const second = loadRecorder(indexedDB, {api});
 assert.equal(await second.resumeLinks(), false);
 const link = calls.find(call => call.path.includes('/batch'));
 assert.equal(link.body.batch_id, 'batch-1');
 assert.deepEqual(JSON.parse(JSON.stringify(link.body.captures)), [{photo_id: 'photo-1', offset_seconds: 4.5, item_index: 2, label: 'Ola Friend'}]);
});

test('resume keeps each recording on its own capture times', async () => {
 const indexedDB = memoryIndexedDb();
 const calls = [];
 async function api(requestPath, options) {
  calls.push({path: String(requestPath), body: options && options.body});
  return {status: 'recording'};
 }
 const live = loadRecorder(indexedDB, {api, setTimeout, clearTimeout});
 await live.notePendingLink('OLD', 'BATCH');
 await live.rememberCapture({
  sessionId: 'OLD', draftKey: 'dA', offset: 300, itemIndex: 1, label: '旧杯子', photoId: 'pA', batchId: 'BATCH',
 });
 await live.notePendingLink('NEW', 'BATCH');
 await live.rememberCapture({
  sessionId: 'NEW', draftKey: 'dB', offset: 4, itemIndex: 2, label: '新杯子', photoId: 'pB', batchId: 'BATCH',
 });
 assert.equal(await live.resumeLinks(), false);
 const links = calls.filter(call => String(call.path).endsWith('/batch')).map(call => ({
  recording: call.path.split('/')[4],
  captures: JSON.parse(JSON.stringify(call.body.captures)),
 }));
 assert.deepEqual(links, [
  {recording: 'OLD', captures: [{photo_id: 'pA', offset_seconds: 300, item_index: 1, label: '旧杯子'}]},
  {recording: 'NEW', captures: [{photo_id: 'pB', offset_seconds: 4, item_index: 2, label: '新杯子'}]},
 ]);
});

test('a missing batch waits instead of retrying the link', async () => {
 const indexedDB = memoryIndexedDb();
 const calls = [];
 async function api() {
  calls.push('batch');
  throw Object.assign(new Error('批次不存在'), {status: 404, code: 'not_found'});
 }
 const live = loadRecorder(indexedDB, {api, setTimeout, clearTimeout});
 await live.notePendingLink('rec-1', 'batch-missing');
 await live.rememberCapture({
  sessionId: 'rec-1', draftKey: 'd', offset: 1, itemIndex: 1, label: '杯子', photoId: 'p', batchId: 'batch-missing',
 });
 assert.equal(await live.resumeLinks(), false);
 assert.equal(calls.length, 1);
 assert.equal([...indexedDB.stores.meta.values()].some(row => row.kind === 'link'), false);
 assert.equal(await live.resumeLinks(), false);
 assert.equal(calls.length, 1);
 const refreshed = loadRecorder(indexedDB, {api, setTimeout, clearTimeout});
 assert.equal(await refreshed.resumeLinks(), false);
 assert.equal(calls.length, 1);
 live.noteBatchReady('batch-missing');
 assert.equal(await live.resumeLinks(), false);
 assert.equal(calls.length, 1);
});

test('releasing a failed batch clears its capture tags and keeps a finished link', async () => {
 const indexedDB = memoryIndexedDb();
 const live = loadRecorder(indexedDB, {api: async () => ({})});
 await live.notePendingLink('rec', 'BATCH');
 await live.rememberCapture({sessionId: 'rec', draftKey: 'dA', offset: 3, itemIndex: 1, label: '杯子', photoId: 'pA', batchId: 'BATCH'});
 await live.rememberCapture({sessionId: 'rec', draftKey: 'dB', offset: 4, itemIndex: 1, label: '杯子', batchId: 'BATCH'});
 await live.rememberCapture({sessionId: 'rec', draftKey: 'dC', offset: 1, itemIndex: 1, label: '别的', photoId: 'pC', batchId: 'OTHER'});
 await live.releaseFailedBatch('rec', 'BATCH');
 const rows = [...indexedDB.stores.meta.values()];
 assert.equal(rows.some(row => row.kind === 'link' && row.batchId === 'BATCH'), false);
 const cleared = rows.filter(row => row.kind === 'capture' && (row.draftKey === 'dA' || row.draftKey === 'dB'));
 assert.deepEqual(cleared.map(row => row.batchId), ['', '']);
 assert.equal(cleared.find(row => row.draftKey === 'dA').photoId, 'pA');
 assert.equal(cleared.find(row => row.draftKey === 'dA').offset, 3);
 assert.equal(rows.find(row => row.draftKey === 'dC').batchId, 'OTHER');
 await live.notePendingLink('rec', 'KEPT');
 await live.rememberCapture({sessionId: 'rec', draftKey: 'dK', offset: 2, itemIndex: 1, label: '留下', photoId: 'pK', batchId: 'KEPT'});
 await live.markLinkDone('rec', 'KEPT');
 await live.releaseFailedBatch('rec', 'KEPT');
 const kept = [...indexedDB.stores.meta.values()];
 assert.equal(kept.some(row => row.kind === 'link' && row.batchId === 'KEPT'), false);
 assert.equal(kept.some(row => row.draftKey === 'dK'), false);
});

test('segment retries wait instead of posting a batch that is not saved', async () => {
 const indexedDB = memoryIndexedDb();
 const calls = [];
 async function api(requestPath) {
  const path = String(requestPath);
  calls.push(path);
  if (path.endsWith('/segments')) throw new Error('segment failed');
  if (path.endsWith('/batch')) throw Object.assign(new Error('批次不存在'), {status: 404, code: 'not_found'});
  return {status: 'recording'};
 }
 const queued = [];
 const timers = {
  setTimeout(fn) { queued.push(fn); return queued.length; },
  clearTimeout(id) { if (id) queued[id - 1] = null; },
 };
 const live = loadRecorder(indexedDB, {
  api, timers, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
  uid() { return '44444444-4444-4444-8444-444444444444'; },
 });
 await live.start({});
 FakeRecorder.last.ondataavailable({data: new Blob([Uint8Array.from([1, 2, 3, 4])])});
 await flush();
 const sessionId = live.currentId();
 live.holdBatchUntilSaved('BATCH');
 await live.notePendingLink(sessionId, 'BATCH');
 await live.rememberCapture({
  sessionId, draftKey: 'dA', offset: 1, itemIndex: 1, label: '杯子', photoId: 'pA', batchId: 'BATCH',
 });
 await live.armFinish();
 await flush();
 const batchPosts = () => calls.filter(path => path.endsWith('/batch')).length;
 assert.equal(batchPosts(), 0);
 async function fireNext() {
  const index = queued.findIndex(fn => typeof fn === 'function');
  assert.notEqual(index, -1);
  const fn = queued[index];
  queued[index] = null;
  fn();
  await flush();
 }
 for (let step = 0; step < 3; step += 1) await fireNext();
 assert.equal(batchPosts(), 0);
 assert.ok(calls.filter(path => path.endsWith('/segments')).length >= 3);
 live.noteBatchReady('BATCH');
 assert.equal(await live.resumeLinks(), false);
 assert.equal(batchPosts(), 1);
 assert.equal([...indexedDB.stores.meta.values()].some(row => row && row.kind === 'link'), false);
 for (let step = 0; step < 3; step += 1) await fireNext();
 assert.equal(batchPosts(), 1);
});

test('forgetting a pending link does not bring back a finished one', async () => {
 const indexedDB = memoryIndexedDb();
 const live = loadRecorder(indexedDB, {api: async () => ({})});
 await live.notePendingLink('rec', 'batch');
 await live.forgetPendingLink('rec', 'batch');
 assert.equal([...indexedDB.stores.meta.values()].some(row => row.kind === 'link'), false);
 await live.notePendingLink('rec', 'kept');
 await live.markLinkDone('rec', 'kept');
 await live.forgetPendingLink('rec', 'kept');
 assert.equal([...indexedDB.stores.meta.values()].some(row => row && row.batchId === 'kept'), false);
});

test('start and onerror with an audio track fall back to silence', async () => {
 const indexedDB = memoryIndexedDb();
 class StartFails {
  constructor(stream) {
   this.stream = stream;
   this.state = 'inactive';
   StartFails.made += 1;
  }
  static isTypeSupported() { return true; }
  start() {
   if (this.stream.getAudioTracks().length) throw new Error('start failed');
   this.state = 'recording';
   StartFails.last = this;
  }
  stop() { this.state = 'inactive'; if (this.onstop) this.onstop(); }
 }
 StartFails.made = 0;
 const started = loadRecorder(indexedDB, {
  MediaRecorder: StartFails, setTimeout, clearTimeout,
  uid() { return '55555555-5555-4555-8555-555555555555'; },
  async api() { return {status: 'recording'}; },
 });
 const track = {stop() { track.stopped = true; }};
 const tracks = [track];
 const stream = {
  getAudioTracks() { return tracks.slice(); },
  removeTrack(value) { const index = tracks.indexOf(value); if (index >= 0) tracks.splice(index, 1); },
 };
 await started.start(stream, {silent: false});
 await flush();
 assert.equal(StartFails.made, 2);
 assert.equal(track.stopped, true);
 assert.equal(indexedDB.stores.meta.get('active').silent, true);

 class ErrorFails {
  constructor(stream) {
   this.stream = stream;
   this.state = 'inactive';
   ErrorFails.made += 1;
   ErrorFails.last = this;
  }
  static isTypeSupported() { return true; }
  start() {
   this.state = 'recording';
   if (this.stream.getAudioTracks().length) queueMicrotask(() => { if (this.onerror) this.onerror(); });
  }
  stop() { this.state = 'inactive'; if (this.onstop) this.onstop(); }
 }
 ErrorFails.made = 0;
 const indexedDB2 = memoryIndexedDb();
 const erred = loadRecorder(indexedDB2, {
  MediaRecorder: ErrorFails, setTimeout, clearTimeout,
  uid() { return '66666666-6666-4666-8666-666666666666'; },
  async api() { return {status: 'recording'}; },
 });
 const track2 = {stop() { track2.stopped = true; }};
 const tracks2 = [track2];
 const stream2 = {
  getAudioTracks() { return tracks2.slice(); },
  removeTrack(value) { const index = tracks2.indexOf(value); if (index >= 0) tracks2.splice(index, 1); },
 };
 await erred.start(stream2, {silent: false});
 await flush();
 assert.equal(ErrorFails.made, 2);
 assert.equal(track2.stopped, true);
 assert.equal(indexedDB2.stores.meta.get('active').silent, true);
});

test('a deleted recording and a hole that is not on this phone both stop', async () => {
 assert.equal(recorder.recordingGone(Object.assign(new Error('这段录像已经删除'), {code: 'invalid_state', status: 409})), true);
 assert.equal(recorder.recordingGone(null, {status: 'deleted'}), true);
 assert.equal(recorder.recordingGone(Object.assign(new Error('批次不存在'), {status: 404, code: 'not_found'})), false);
 assert.deepEqual(recorder.unrecoverableMissing([2], [1]), [2]);
 assert.deepEqual(recorder.unrecoverableMissing([1], [1]), []);
 const indexedDB = memoryIndexedDb();
 const calls = [];
 async function api(requestPath) {
  calls.push(String(requestPath));
  if (String(requestPath).endsWith('/end')) throw Object.assign(new Error('这段录像已经删除'), {code: 'invalid_state', status: 409});
  return {status: 'recording'};
 }
 const timers = heldTimers();
 const live = loadRecorder(indexedDB, {
  api, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
  uid() { return '77777777-7777-4777-8777-777777777777'; },
 });
 await live.start({});
 FakeRecorder.last.ondataavailable({data: new Blob([Uint8Array.from([1, 2, 3])])});
 await flush();
 await live.armFinish();
 await flush();
 assert.equal(calls.filter(path => path.endsWith('/end')).length, 1);
 assert.deepEqual([...indexedDB.stores.segments.keys()], []);
 assert.match(recorder.recordStatus({terminal: true, detail: '这段录像已在服务器删除，本机残留已清理'}), /已在服务器删除/);
 const again = loadRecorder(indexedDB, {
  api(requestPath) {
   calls.push('again:' + requestPath);
   return Promise.resolve({status: 'awaiting_segments', missing: [2]});
  },
  setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
  uid() { return '88888888-8888-4888-8888-888888888888'; },
 });
 await again.start({});
 FakeRecorder.last.ondataavailable({data: new Blob([Uint8Array.from([9])])});
 await flush();
 await again.armFinish();
 await flush();
 assert.ok(calls.some(path => String(path).includes('again:') && String(path).endsWith('/end')));
 assert.match(recorder.recordStatus({terminal: true, detail: '服务器缺了本机没有的片段，已停止重试'}), /本机没有的片段/);
 assert.deepEqual([...indexedDB.stores.segments.keys()], []);
});

test('mode B keeps an oversized slice only long enough to export it', async () => {
 const indexedDB = memoryIndexedDb();
 const reloaded = loadRecorder(indexedDB, {
  location: {search: '?liveSlice=B'},
  setTimeout, clearTimeout,
  uid() { return '99999999-9999-4999-8999-999999999999'; },
  async api(requestPath) {
   if (String(requestPath).endsWith('/end')) return {status: 'concat_failed', missing: []};
   return {status: 'recording'};
  },
 });
 const blob = new Blob([new Uint8Array(reloaded.MAX_SEGMENT_BYTES + 8)]);
 const seen = [];
 reloaded.bindStatus(state => seen.push(state));
 await reloaded.start({}, {silent: true});
 FakeRecorder.last.ondataavailable({data: blob});
 await flush();
 assert.equal([...indexedDB.stores.segments.keys()].length, 1);
 await reloaded.armFinish();
 await flush();
 assert.deepEqual([...indexedDB.stores.segments.keys()], []);
 const exported = seen.find(state => state && state.oversizedExports && state.oversizedExports.length);
 assert.ok(exported);
 assert.equal(exported.oversizedExports[0].bytes > reloaded.MAX_SEGMENT_BYTES, true);
 assert.match(reloaded.recordStatus(exported), /可导出后离开/);
});

test('finish retries back off and then stop', () => {
 assert.equal(recorder.FINISH_RETRY_LIMIT, 6);
 assert.equal(recorder.finishRetryDelay(1), 3000);
 assert.equal(recorder.finishRetryDelay(2), 6000);
 assert.equal(recorder.finishRetryDelay(3), 12000);
 assert.ok(recorder.finishRetryDelay(8) <= 30000);
});

test('a missing sequence keeps an oversized slice that is still on this phone', async () => {
 const indexedDB = memoryIndexedDb();
 const live = loadRecorder(indexedDB, {
  location: {search: '?liveSlice=B'},
  setTimeout, clearTimeout,
  uid() { return '12121212-1212-4212-8212-121212121212'; },
  async api(requestPath) {
   if (String(requestPath).endsWith('/end')) return {status: 'awaiting_segments', missing: [1]};
   return {status: 'recording'};
  },
 });
 const seen = [];
 live.bindStatus(state => seen.push(state));
 await live.start({}, {silent: true});
 FakeRecorder.last.ondataavailable({data: new Blob([Uint8Array.from([1, 2, 3, 4])])});
 await flush();
 FakeRecorder.last.ondataavailable({data: new Blob([new Uint8Array(live.MAX_SEGMENT_BYTES + 4)])});
 await flush();
 await live.armFinish();
 await flush();
 const keys = [...indexedDB.stores.segments.keys()];
 assert.equal(keys.length, 1);
 assert.equal(indexedDB.stores.segments.get(keys[0]).oversized, true);
 const stopped = seen.at(-1);
 assert.equal(stopped.terminal, true);
 assert.match(live.recordStatus(stopped), /本机没有的片段/);
 assert.equal(stopped.oversizedExports.length, 1);
 const reloaded = loadRecorder(indexedDB, {
  location: {search: '?liveSlice=B'},
  setTimeout, clearTimeout,
  async api() { throw new Error('refresh must not upload the leftover slice'); },
 });
 const restored = [];
 reloaded.bindStatus(state => restored.push(state));
 await reloaded.resume();
 await flush();
 assert.equal([...indexedDB.stores.segments.keys()].length, 1);
 assert.equal(restored.some(state => state && state.oversizedExports && state.oversizedExports.length === 1), true);
});

test('a later recording can still export an oversized slice from the previous one', async () => {
 const indexedDB = memoryIndexedDb();
 const ids = ['16161616-1616-4616-8616-161616161616', '17171717-1717-4717-8717-171717171717'];
 let nextId = 0;
 const timers = heldTimers();
 const live = loadRecorder(indexedDB, {
  location: {search: '?liveSlice=B'},
  setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
  uid() { return ids[nextId++]; },
  async api(requestPath) {
   if (String(requestPath).endsWith('/end')) return {status: 'awaiting_segments', missing: [1]};
   return {status: 'recording'};
  },
 });
 const seen = [];
 live.bindStatus(state => seen.push(state));
 await live.start({}, {silent: true});
 FakeRecorder.last.ondataavailable({data: new Blob([Uint8Array.from([1, 2, 3, 4])])});
 await flush();
 FakeRecorder.last.ondataavailable({data: new Blob([new Uint8Array(live.MAX_SEGMENT_BYTES + 4)])});
 await flush();
 await live.armFinish();
 await flush();
 await live.start({}, {silent: true});
 await flush();
 assert.equal(live.currentId(), ids[1]);
 assert.equal(indexedDB.stores.meta.get('active').id, ids[1]);
 const listed = await live.listHeldOversized();
 assert.equal(listed.length, 1);
 assert.equal(listed[0].sessionId, ids[0]);
 assert.equal(listed[0].files[0].bytes > live.MAX_SEGMENT_BYTES, true);
 const bytes = new Uint8Array(await listed[0].files[0].blob.arrayBuffer());
 assert.ok(bytes.byteLength > live.MAX_SEGMENT_BYTES);
 assert.match(live.recordStatus(seen.at(-1)), /导出或丢弃/);
 assert.equal([...indexedDB.stores.segments.keys()].some(key => String(key).startsWith(ids[0])), true);
 await live.releaseOversized(ids[0]);
 assert.equal((await live.listHeldOversized()).length, 0);
 assert.equal([...indexedDB.stores.meta.keys()].some(key => String(key).startsWith('oversized:')), false);
 const more = ['18181818-1818-4818-8818-181818181818', '19191919-1919-4919-8919-191919191919'];
 let moreId = 0;
 const again = loadRecorder(indexedDB, {
  location: {search: '?liveSlice=B'},
  setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
  uid() { return more[moreId++]; },
  async api(requestPath) {
   if (String(requestPath).endsWith('/end')) return {status: 'awaiting_segments', missing: [1]};
   return {status: 'recording'};
  },
 });
 await again.start({}, {silent: true});
 FakeRecorder.last.ondataavailable({data: new Blob([Uint8Array.from([1, 2, 3, 4])])});
 await flush();
 FakeRecorder.last.ondataavailable({data: new Blob([new Uint8Array(again.MAX_SEGMENT_BYTES + 2)])});
 await flush();
 await again.armFinish();
 await flush();
 await again.start({}, {silent: true});
 await flush();
 const held = await again.listHeldOversized();
 assert.equal(held.length, 1);
 await again.discardOversized(held[0].sessionId);
 assert.equal((await again.listHeldOversized()).length, 0);
 assert.equal([...indexedDB.stores.segments.keys()].some(key => String(key).includes('18181818')), false);
});

test('a closed upload stops even when a batch link is still pending', async () => {
 const source = fs.readFileSync(path.join(__dirname, '../inventory/live/recordings.py'), 'utf8');
 assert.ok(source.includes(recorder.CLOSED_RECORDING));
 assert.ok(source.includes(recorder.DELETED_RECORDING));
 const closed = Object.assign(new Error(recorder.CLOSED_RECORDING), {
  code: 'invalid_state', retry: 'never', status: 409, details: {},
 });
 assert.equal(recorder.recordingGone(closed), true);
 assert.equal(recorder.recordingGone(Object.assign(new Error('这一段的内容和已收到的不同'), {
  code: 'invalid_state', retry: 'never', status: 409,
 })), false);
 const indexedDB = memoryIndexedDb();
 const calls = [];
 const queued = [];
 const timers = {
  setTimeout(fn) { queued.push(fn); return queued.length; },
  clearTimeout(id) { if (id) queued[id - 1] = null; },
 };
 const live = loadRecorder(indexedDB, {
  api(requestPath) {
   const request = String(requestPath);
   calls.push(request);
   if (request.endsWith('/segments')) throw closed;
   if (request.endsWith('/batch')) throw Object.assign(new Error(recorder.DELETED_RECORDING), {code: 'invalid_state', status: 409});
   if (request.endsWith('/end')) throw new Error('end should not run');
   return Promise.resolve({status: 'recording'});
  },
  setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
  uid() { return '13131313-1313-4313-8313-131313131313'; },
 });
 const seen = [];
 live.bindStatus(state => seen.push(state));
 await live.start({});
 FakeRecorder.last.ondataavailable({data: new Blob([Uint8Array.from([1, 2, 3, 4])])});
 await flush();
 const sessionId = live.currentId();
 await live.notePendingLink(sessionId, 'batch-closed');
 await live.rememberCapture({
  sessionId, draftKey: 'd', offset: 1, itemIndex: 1, label: '杯子', photoId: 'p', batchId: 'batch-closed',
 });
 await live.armFinish();
 await flush();
 const posts = () => calls.filter(request => request.endsWith('/segments')).length;
 const posted = posts();
 assert.ok(posted >= 1);
 assert.equal(calls.some(request => request.endsWith('/end')), false);
 assert.equal([...indexedDB.stores.segments.keys()].length, 0);
 assert.equal([...indexedDB.stores.meta.values()].some(row => row && row.kind === 'link'), false);
 assert.equal(seen.at(-1).terminal, true);
 assert.match(live.recordStatus(seen.at(-1)), /已经结束/);
 for (const fn of queued) if (typeof fn === 'function') fn();
 await flush();
 assert.equal(posts(), posted);
 assert.equal(calls.filter(request => request.endsWith('/batch')).length, 0);
});

test('clicking finish after the retry cap starts a new backoff', async () => {
 const indexedDB = memoryIndexedDb();
 let fail = true;
 const queued = [];
 const timers = {
  setTimeout(fn, delay) { queued.push({fn, delay}); return queued.length; },
  clearTimeout(id) { if (id) queued[id - 1] = null; },
 };
 const live = loadRecorder(indexedDB, {
  api(requestPath) {
   const request = String(requestPath);
   if (fail && (request.endsWith('/segments') || request.endsWith('/end'))) throw new Error('网络错误');
   if (request.endsWith('/end')) return Promise.resolve({status: 'ready', missing: []});
   return Promise.resolve({status: 'recording'});
  },
  setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
  uid() { return '14141414-1414-4414-8414-141414141414'; },
 });
 const seen = [];
 live.bindStatus(state => seen.push(state));
 await live.start({}, {silent: true});
 FakeRecorder.last.ondataavailable({data: new Blob([Uint8Array.from([1, 2, 3, 4])])});
 await flush();
 await live.armFinish();
 await flush();
 async function fireNext() {
  const index = queued.findIndex(item => item && typeof item.fn === 'function');
  assert.notEqual(index, -1);
  const item = queued[index];
  queued[index] = null;
  item.fn();
  await flush();
  return item.delay;
 }
 for (let step = 0; step < 8 && !seen.at(-1).terminal; step += 1) await fireNext();
 assert.equal(seen.at(-1).terminal, true);
 assert.match(live.recordStatus(seen.at(-1)), /请再次点击结束/);
 await live.armFinish();
 await flush();
 assert.notEqual(seen.at(-1).terminal, true);
 const restarted = await fireNext();
 assert.equal(restarted, 3000);
 assert.notEqual(seen.at(-1).terminal, true);
 fail = false;
 for (let step = 0; step < 8 && !(seen.at(-1) && seen.at(-1).ended); step += 1) {
  if (!queued.some(item => item && typeof item.fn === 'function')) break;
  await fireNext();
 }
 const done = seen.at(-1);
 assert.equal(done.ended, true);
 assert.notEqual(done.terminal, true);
 assert.match(live.recordStatus(done), /已上传/);
 assert.doesNotMatch(live.recordStatus(done), /请再次点击结束/);
});

test('a failed recorder cannot number a chunk after it falls back to silence', async () => {
 const header = marker => new Blob([Uint8Array.from([0x1a, 0x45, 0xdf, 0xa3, marker])], {type: 'video/webm'});
 class LateRecorder {
  constructor(stream) {
   this.stream = stream;
   this.state = 'inactive';
   LateRecorder.made += 1;
   LateRecorder.last = this;
  }
  static isTypeSupported() { return true; }
  start() {
   this.state = 'recording';
   if (this.stream.getAudioTracks().length) {
    queueMicrotask(() => {
     const deliver = this.ondataavailable;
     if (this.onerror) this.onerror();
     if (deliver) deliver({data: header(1)});
    });
   }
  }
  stop() {
   this.state = 'inactive';
   if (this.ondataavailable) this.ondataavailable({data: header(2)});
   if (this.onstop) this.onstop();
  }
 }
 LateRecorder.made = 0;
 const indexedDB = memoryIndexedDb();
 const live = loadRecorder(indexedDB, {
  MediaRecorder: LateRecorder, setTimeout, clearTimeout,
  uid() { return '15151515-1515-4515-8515-151515151515'; },
  async api(requestPath) {
   if (String(requestPath).endsWith('/segments')) throw new Error('keep the local slice');
   return {status: 'recording'};
  },
 });
 const track = {stop() { track.stopped = true; }};
 const tracks = [track];
 const stream = {
  getAudioTracks() { return tracks.slice(); },
  removeTrack(value) { const index = tracks.indexOf(value); if (index >= 0) tracks.splice(index, 1); },
 };
 await live.start(stream, {silent: false});
 await flush();
 LateRecorder.last.ondataavailable({data: header(9)});
 await flush();
 const rows = [...indexedDB.stores.segments.values()];
 assert.equal(rows.length, 1);
 assert.equal(rows[0].sequence, 1);
 assert.equal(indexedDB.stores.meta.get('active').nextSequence, 2);
 const bytes = new Uint8Array(await rows[0].blob.arrayBuffer());
 assert.deepEqual([...bytes.slice(0, 4)], [0x1a, 0x45, 0xdf, 0xa3]);
 assert.equal(bytes[4], 9);
 assert.equal(LateRecorder.made, 2);
});

test('resume reads link rows without scanning the whole store', async () => {
 const indexedDB = memoryIndexedDb();
 const queries = [];
 const original = indexedDB.open;
 indexedDB.open = () => {
  const request = original();
  const tx = request.result.transaction;
  request.result.transaction = storeName => {
   const transaction = tx(storeName);
   const objectStore = transaction.objectStore;
   transaction.objectStore = () => {
    const store = objectStore();
    const getAll = store.getAll;
    store.getAll = range => { queries.push(range); return getAll(range); };
    return store;
   };
   return transaction;
  };
  return request;
 };
 const live = loadRecorder(indexedDB, {api: async () => ({status: 'recording'}), setTimeout, clearTimeout});
 indexedDB.stores.meta.set('session:rec-1', {id: 'rec-1', startedAt: '2026-10-12T00:00:00.000Z', ended: false});
 indexedDB.stores.meta.set('active', {id: 'rec-1', startedAt: '2026-10-12T00:00:00.000Z', ended: false});
 await live.notePendingLink('rec-1', 'batch-1');
 await live.rememberCapture({
  sessionId: 'rec-1', draftKey: 'd', offset: 1, itemIndex: 1, label: '杯子', photoId: 'p', batchId: 'batch-1',
 });
 queries.length = 0;
 assert.equal(await live.resumeLinks(), false);
 assert.ok(queries.some(range => range && String(range.lower).startsWith('link:')));
 assert.equal(queries.some(range => range == null), false);
 assert.equal([...indexedDB.stores.meta.keys()].some(key => String(key).startsWith('capture:')), false);
 assert.equal([...indexedDB.stores.meta.keys()].some(key => String(key).startsWith('link:')), false);
});
