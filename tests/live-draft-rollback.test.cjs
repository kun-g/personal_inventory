const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

function harness() {
 const data = new Map();
 let id = 0, fail = false, shots = 0;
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
 const context = vm.createContext({
  ArrayBuffer, Uint8Array, Blob, File, Error, Set, Promise, console, setTimeout, URLSearchParams,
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
   if (fail) { fail = false; throw new Error('disk full'); }
   if (mode === 'readwrite') { data.clear(); for (const entry of staged) data.set(...entry); }
   return result?.result;
  },
 });
 vm.runInContext(fs.readFileSync('static/photos.js', 'utf8'), context);
 vm.runInContext(fs.readFileSync('static/batches.js', 'utf8'), context);
 vm.runInContext('batchRestored=true;renderBatchPhotos=()=>{};locationOptions=()=>"";', context);
 vm.runInContext(fs.readFileSync('static/live-logic.js', 'utf8'), context);
 vm.runInContext(fs.readFileSync('static/live.js', 'utf8'), context);
 context.grabLiveFrame = async () => new Blob(['jpeg'], {type: 'image/jpeg'});
 context.snapshotBatchPhoto = async () => ({name: 'still-' + (++shots), type: 'image/jpeg', bytes: new Uint8Array([shots]).buffer});
 const run = source => vm.runInContext(source, context);
 const lists = () => JSON.parse(run(`JSON.stringify({
  ui: livePhotos().map(photo => photo.name),
  memory: batchUpload.photos.map(photo => photo.name),
  location: batchUpload.location_id
 })`));
 return {
  context, run, lists,
  manifest: () => (data.get('batch-upload')?.photos || []).map(photo => photo.name),
  fail() { fail = true; },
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
