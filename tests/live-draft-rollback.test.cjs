const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

function harness() {
 const data = new Map();
 let id = 0, fails = 0, shots = 0, context;
 const elements = new Map();
 const element = () => {
  const classes = new Set();
  return {
   value: '', textContent: '', disabled: false, innerHTML: '',
   classList: {
    contains: name => classes.has(name),
    toggle(name, on) { if (on ?? !classes.has(name)) classes.add(name); else classes.delete(name); },
    add: name => classes.add(name),
    remove: name => classes.delete(name),
   },
  };
 };
 const $ = elementId => {
  if (!elements.has(elementId)) elements.set(elementId, element());
  return elements.get(elementId);
 };
 function boot(restored) {
  context = vm.createContext({
   ArrayBuffer, Uint8Array, Blob, File, Error, Set, Promise, console, setTimeout, clearTimeout, URLSearchParams,
   location: {search: ''},
   window: {addEventListener() {}},
   document: {querySelectorAll: () => []},
   URL: {createObjectURL: () => 'blob:live', revokeObjectURL() {}},
   uid: () => String(++id),
   $,
   escapeHTML: value => String(value ?? ''),
   photoBlob: () => new Blob(['x']),
   store: async (name, mode, fn) => {
    const staged = new Map(data);
    const result = fn({
     get: key => ({result: data.has(key) ? structuredClone(data.get(key)) : undefined}),
     put: (value, key) => { staged.set(key, structuredClone(value)); return {}; },
     delete: key => staged.delete(key),
    });
    if (fails) { fails--; throw new Error('disk full'); }
    if (mode === 'readwrite') { data.clear(); for (const entry of staged) data.set(...entry); }
    return result?.result;
   },
  });
  vm.runInContext(fs.readFileSync('static/photos.js', 'utf8'), context);
  vm.runInContext(fs.readFileSync('static/batches.js', 'utf8'), context);
  vm.runInContext(`renderBatchPhotos=()=>{};locationOptions=()=>"";${restored ? '' : 'batchRestored=true;'}`, context);
  vm.runInContext(fs.readFileSync('static/live-logic.js', 'utf8'), context);
  vm.runInContext(fs.readFileSync('static/live.js', 'utf8'), context);
  context.grabLiveFrame = async () => new Blob(['jpeg'], {type: 'image/jpeg'});
  context.snapshotBatchPhoto = async () => ({name: 'still-' + (++shots), type: 'image/jpeg', bytes: new Uint8Array([shots]).buffer});
 }
 boot(false);
 const run = source => vm.runInContext(source, context);
 const lists = () => JSON.parse(run(`JSON.stringify({
  ui: livePhotos().map(photo => photo.name),
  memory: batchUpload.photos.map(photo => photo.name),
  groups: liveGroups.map(group => group.key),
  location: batchUpload.location_id
 })`));
 return {
  get context() { return context; },
  reload() { boot(true); },
  run, lists,
  manifest: () => (data.get('batch-upload')?.photos || []).map(photo => photo.name),
  draftPhotos() {
   return (data.get('batch-upload')?.photos || []).map(photo => ({
    name: photo.name,
    key: photo.draftKey,
    byte: new Uint8Array(data.get(photo.draftKey).bytes)[0],
   }));
  },
  fail(times = 1) { fails += times; },
  status: () => $('live-status').textContent,
 };
}

const hint = {name: '笔', model_visible: false, missing_evidence: '', action: '正面', degraded: ''};

test('a failed delete keeps the still in the draft, the memory list, and the groups', async () => {
 const page = harness();
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 await page.context.rememberLiveStill({...hint, action: '背面'});
 assert.deepEqual(page.lists().ui, ['still-1', 'still-2']);
 assert.deepEqual(page.manifest(), ['still-1', 'still-2']);
 page.fail();
 await page.context.removeLivePhoto('笔', 0);
 assert.match(String(page.status()), /disk full/);
 const after = page.lists();
 assert.deepEqual(after.ui, ['still-1', 'still-2']);
 assert.deepEqual(after.memory, ['still-1', 'still-2']);
 assert.equal(after.location, 'box');
 assert.deepEqual(page.manifest(), ['still-1', 'still-2']);
 await page.run(`finishLiveBatch({note:'边拍边录', locationId:'box'}).catch(()=>{})`);
 assert.deepEqual(page.manifest(), ['still-1', 'still-2']);
 assert.deepEqual(page.lists().memory, ['still-1', 'still-2']);
});

test('a failed still does not stay in the draft or the memory list', async () => {
 const page = harness();
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 page.fail();
 await page.context.rememberLiveStill({...hint, name: '夹子', action: '侧面'});
 assert.match(String(page.status()), /disk full/);
 const after = page.lists();
 assert.deepEqual(after.ui, ['still-1']);
 assert.deepEqual(after.memory, ['still-1']);
 assert.deepEqual(page.manifest(), ['still-1']);
 await page.run(`finishLiveBatch({note:'边拍边录', locationId:'box'}).catch(()=>{})`);
 assert.deepEqual(page.manifest(), ['still-1']);
 assert.deepEqual(page.lists().memory, ['still-1']);
 assert.deepEqual(page.lists().ui, ['still-1']);
});

test('an oversized list is refused before the draft is saved or any photo is uploaded', async () => {
 const page = harness();
 let uploads = 0, posts = 0;
 page.context.uploadPhotoWithProgress = () => {
  uploads++;
  return {promise: Promise.resolve({id: 'uploaded'})};
 };
 page.context.photoBytes = async photo => photo.bytes;
 page.context.api = async () => { posts++; return {id: 'batch', photos: []}; };
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 await assert.rejects(page.run(`(async () => {
  const extra = [];
  for (let i = 0; i < BATCH_PHOTO_LIMIT + 1; i++) extra.push({name: 'p' + i, source: 'live', bytes: new Uint8Array([1]).buffer});
  await stageLivePhotos(extra, 'box');
 })()`), /最多保留/);
 assert.deepEqual(page.lists().memory, ['still-1']);
 assert.deepEqual(page.manifest(), ['still-1']);
 await page.run(`
  batchUpload.photos = [];
  for (let i = 0; i < BATCH_PHOTO_LIMIT + 1; i++) batchUpload.photos.push({name: 'p' + i, source: 'live', bytes: new Uint8Array([1]).buffer});
 `);
 page.context.$('batch-location').value = 'box';
 await page.run('submitBatchUpload()');
 assert.equal(uploads, 0);
 assert.equal(posts, 0);
 assert.match(page.context.$('batch-upload-status').textContent, /最多保留/);
 assert.deepEqual(page.manifest(), ['still-1']);
});

function assertAligned(page, names, groups) {
 const lists = page.lists();
 assert.deepEqual(lists.ui, names);
 assert.deepEqual(lists.memory, names);
 assert.deepEqual(page.manifest(), names);
 if (groups) assert.deepEqual(lists.groups, groups);
}

async function overlap(page, hints, fails) {
 const waiting = [];
 page.context.grabLiveFrame = () => new Promise(resolve => waiting.push(resolve));
 const pending = hints.map(item => page.context.rememberLiveStill(item));
 assert.equal(waiting.length, hints.length);
 if (fails) page.fail(fails);
 for (const release of waiting) release(new Blob(['jpeg'], {type: 'image/jpeg'}));
 await Promise.all(pending);
}

function watchSubmit(page) {
 const uploaded = [];
 page.context.FormData = class { append() {} };
 page.context.photoBytes = async photo => { uploaded.push(photo.name); return photo.bytes; };
 page.context.uploadPhotoWithProgress = () => ({promise: Promise.resolve({id: 'server-' + uploaded.length})});
 page.context.api = async (_path, options) => ({id: 'batch', photos: options.body.photos.slice()});
 page.context.loadBatchList = async () => {};
 page.context.switchView = () => {};
 return uploaded;
}

test('an earlier overlapping save failure keeps the later still', async () => {
 const page = harness();
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 await overlap(page, [
  {...hint, name: '夹子', action: '侧面'},
  {...hint, name: '新的', action: '正面'},
 ], 1);
 assertAligned(page, ['still-1', 'still-3'], ['笔', '新的']);
 const uploaded = watchSubmit(page);
 await page.run(`finishLiveBatch({note:'边拍边录', locationId:'box'})`);
 assert.deepEqual(uploaded, ['still-1', 'still-3']);
});

test('two overlapping saves that both fail leave the earlier still only', async () => {
 const page = harness();
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 await overlap(page, [
  {...hint, name: '夹子', action: '侧面'},
  {...hint, name: '新的', action: '正面'},
 ], 2);
 assertAligned(page, ['still-1'], ['笔']);
 const uploaded = watchSubmit(page);
 await page.run(`finishLiveBatch({note:'边拍边录', locationId:'box'})`);
 assert.deepEqual(uploaded, ['still-1']);
});

test('two overlapping stills in one group roll back the failed one by identity', async () => {
 const page = harness();
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 await overlap(page, [
  {...hint, action: '背面'},
  {...hint, action: '侧面'},
 ], 1);
 assertAligned(page, ['still-1', 'still-3'], ['笔']);
 const uploaded = watchSubmit(page);
 await page.run(`finishLiveBatch({note:'边拍边录', locationId:'box'})`);
 assert.deepEqual(uploaded, ['still-1', 'still-3']);
});

test('a failed delete does not drop a still that was already waiting', async () => {
 const page = harness();
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 await page.context.rememberLiveStill({...hint, action: '背面'});
 const waiting = [];
 page.context.grabLiveFrame = () => new Promise(resolve => waiting.push(resolve));
 const pendingStill = page.context.rememberLiveStill({...hint, name: '夹子', action: '侧面'});
 assert.equal(waiting.length, 1);
 page.fail();
 const pendingDelete = page.context.removeLivePhoto('笔', 0);
 waiting[0](new Blob(['jpeg'], {type: 'image/jpeg'}));
 await pendingDelete;
 await pendingStill;
 assertAligned(page, ['still-1', 'still-2', 'still-3'], ['笔', '夹子']);
});

test('a still that returns after the camera stops is not written', async () => {
 const page = harness();
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 const waiting = [];
 page.context.grabLiveFrame = () => new Promise(resolve => waiting.push(resolve));
 const pending = page.context.rememberLiveStill({...hint, name: '夹子'});
 assert.equal(waiting.length, 1);
 page.context.stopLiveCapture();
 waiting[0](new Blob(['jpeg'], {type: 'image/jpeg'}));
 await pending;
 assertAligned(page, ['still-1'], ['笔']);
});

test('a still that returns after finish does not enter the next draft', async () => {
 const page = harness();
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 const waiting = [];
 page.context.grabLiveFrame = () => new Promise(resolve => waiting.push(resolve));
 const pending = page.context.rememberLiveStill({...hint, name: '夹子'});
 assert.equal(waiting.length, 1);
 const uploaded = watchSubmit(page);
 await page.run(`finishLiveBatch({note:'边拍边录', locationId:'box'})`);
 assert.deepEqual(uploaded, ['still-1']);
 waiting[0](new Blob(['jpeg'], {type: 'image/jpeg'}));
 await pending;
 assert.deepEqual(page.lists().ui, ['still-1']);
 assert.deepEqual(page.lists().memory, []);
 assert.deepEqual(page.manifest(), []);
});

test('a reloaded page keeps restored stills when a new one is captured, deleted, or rolled back', async () => {
 const page = harness();
 page.context.$('live-location').value = 'box';
 await page.context.rememberLiveStill(hint);
 await page.context.rememberLiveStill({...hint, action: '背面'});
 assertAligned(page, ['still-1', 'still-2'], ['笔']);

 page.reload();
 await page.context.restoreLiveGroups();
 page.context.$('live-location').value = 'box';
 assertAligned(page, ['still-1', 'still-2'], ['笔']);

 await page.context.rememberLiveStill({...hint, name: '夹子', action: '侧面'});
 assertAligned(page, ['still-1', 'still-2', 'still-3'], ['笔', '夹子']);
 const captured = page.draftPhotos();
 assert.equal(new Set(captured.map(photo => photo.key)).size, captured.length);
 assert.equal(captured.find(photo => photo.name === 'still-1').byte, 1);
 assert.equal(captured.find(photo => photo.name === 'still-3').byte, 3);

 await page.context.removeLivePhoto('笔', 0);
 assertAligned(page, ['still-2', 'still-3'], ['笔', '夹子']);

 page.fail();
 await page.context.rememberLiveStill({...hint, name: '新的'});
 assert.match(String(page.status()), /disk full/);
 assertAligned(page, ['still-2', 'still-3'], ['笔', '夹子']);
 const kept = page.draftPhotos();
 assert.equal(new Set(kept.map(photo => photo.key)).size, kept.length);
 assert.equal(kept.find(photo => photo.name === 'still-2').byte, 2);
 assert.equal(kept.find(photo => photo.name === 'still-3').byte, 3);
});
