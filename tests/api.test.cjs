const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');

function setup(fetch) {
 const context = vm.createContext({fetch, Headers, FormData, AbortSignal});
 vm.runInContext(fs.readFileSync('static/model-errors.js', 'utf8'), context);
 vm.runInContext(fs.readFileSync('static/api.js', 'utf8'), context);
 const api = vm.runInContext('api', context), connections = [];
 let logins = 0;
 api.configure({onConnection:value => connections.push(value), onUnauthorized:() => logins++});
 return {api, context, connections, logins:() => logins};
}
const json = (data, status = 200) => new Response(JSON.stringify(data), {status});

test('JSON and FormData preserve caller options and operation IDs without implicit retries', async () => {
 const calls = [];
 const {api} = setup(async (...args) => {calls.push(args); return json({ok:true});});
 const options = {method:'PUT', body:{operation_id:'same-id', version:3}, headers:{'X-Extra':'value'}};
 await api('/api/items/id', options);
 await api('/api/items/id', options);
 assert.deepEqual(options.body, {operation_id:'same-id', version:3});
 assert.equal(calls.length, 2);
 for (const [,sent] of calls) {
  assert.equal(sent.headers.get('X-Inventory-Client'), 'web');
  assert.equal(sent.headers.get('Content-Type'), 'application/json');
  assert.equal(sent.headers.get('X-Extra'), 'value');
  assert.equal(sent.body, JSON.stringify(options.body));
 }
 const body = new FormData(); body.append('photo', new Blob(['photo']), 'photo.jpg');
 await api('/api/photos', {method:'POST', body});
 assert.equal(calls[2][1].body, body);
 assert.equal(calls[2][1].headers.has('Content-Type'), false);
});

test('structured errors preserve server text, retry, details and legacy conflict fields', async () => {
 const envelope = {error:'说明不同', code:'batch_notes_conflict', retry:'refresh', details:{batch_id:'original'}, batch_id:'original', version:2};
 const {api} = setup(async () => json(envelope, 409));
 await assert.rejects(api('/api/batches', {method:'POST', body:{id:'draft'}}), error => {
  for (const [key,value] of Object.entries(envelope)) assert.deepEqual(error[key], value);
  assert.equal(error.message, '说明不同'); assert.equal(error.status, 409);
  assert.equal(error.retryHint, '请打开原批次核对'); return true;
 });
});

test('retry hints branch on code, model messages use the existing metadata mapping', async () => {
 const {api, context} = setup(async () => json({error:'old message', code:'model_unavailable', retry:'wait', details:{reason:'http_503'}}, 503));
 vm.runInContext("InventoryModel.configure({errors:{http:'模型暂不可用（{status}）'}})", context);
 await assert.rejects(api('/api/items/id/recognition'), /模型暂不可用（503）/);
 assert.equal(api.retryHint({code:'rate_limited', retry:'same'}), '请求过于频繁，请稍后重试');
 assert.equal(api.retryHint({code:'future_error', retry:'refresh'}), '请刷新后核对再重试');
 assert.equal(api.retryHint({code:'invalid', retry:'never'}), '');
});

test('all 401s return to login before parsing, including background requests; login errors stay local', async () => {
 const s = setup(async () => new Response('not json', {status:401}));
 await assert.rejects(s.api('/api/items', {background:true}), error => error.status === 401);
 assert.equal(s.logins(), 1); assert.deepEqual(s.connections, []);
 await assert.rejects(s.api('/api/login', {method:'POST', body:{password:'wrong'}}));
 assert.equal(s.logins(), 1);
});

test('app suspends every open dialog before login without discard handlers, then restores it', async () => {
 const s = setup(async () => new Response('not json', {status:401}));
 const events = [], pendingCloses = [];
 const dialogs = [0, 1].map(id => ({open:true,
  addEventListener(type,listener,options) {
   assert.equal(type,'close');assert.ok(options.capture && options.once);
   this.suspendClose=listener;
  },
  close() {
   this.open=false;events.push(id);
   const listener=this.suspendClose;delete this.suspendClose;
   pendingCloses.push(()=>{
    let stopped=false;listener?.({stopImmediatePropagation:()=>stopped=true});
    if(!stopped)events.push('discard');
   });
  },
  showModal(){this.open=true;events.push('resume '+id);},
 }));
 Object.assign(s.context, {crypto:webcrypto, document:{querySelectorAll:selector => {
  assert.equal(selector, 'dialog[open]'); return dialogs.filter(dialog => dialog.open);
 },getElementById:()=>({classList:{add(){},remove(){}}})}, showLogin:() => {
  assert.ok(dialogs.every(dialog => !dialog.open)); events.push('login');
 }});
 // Execute the real app hook without its startup or DOM event wiring.
 vm.runInContext(fs.readFileSync('static/app.js', 'utf8').split('async function refresh()')[0], s.context);
 await assert.rejects(s.api('/api/items', {background:true}));
 assert.deepEqual(events, [0, 1, 'login']);
 await assert.rejects(s.api('/api/items', {background:true}));
 assert.deepEqual(events, [0, 1, 'login', 'login']);
 await assert.rejects(s.api('/api/login', {method:'POST', background:true, body:{password:'wrong'}}));
 assert.deepEqual(events, [0, 1, 'login', 'login']);
 s.context.fetch=async()=>json([]);
 vm.runInContext('network=()=>{};renderItems=()=>{}',s.context);
 assert.equal(s.context.resumeDialogsAfterLogin(),true);
 assert.deepEqual(events.slice(-2),['resume 0','resume 1']);
 // A delayed suspension close must not discard state after successful login.
 pendingCloses.splice(0).forEach(close=>close());
 assert.ok(!events.includes('discard'));
 assert.equal(s.context.resumeDialogsAfterLogin(),false);
 dialogs[0].close();pendingCloses.splice(0).forEach(close=>close());
 assert.equal(events.at(-1),'discard');
 await new Promise(resolve=>setImmediate(resolve));
});

test('background failures do not change connection state; network failures never replay writes', async () => {
 let calls = 0;
 const s = setup(async () => {calls++; throw new TypeError('offline');});
 await assert.rejects(s.api('/api/categories', {background:true}), /连接中断/);
 assert.deepEqual(s.connections, []);
 await assert.rejects(s.api('/api/items', {method:'POST', body:{operation_id:'keep'}}), /连接中断/);
 assert.deepEqual(s.connections, [false]); assert.equal(calls, 2);
});

test('raw requests preserve Range, binary bytes, conditional 304 and caller cancellation', async () => {
 let sent;
 const s = setup(async (_url, options) => {sent = options; return new Response('abc', {status:206, headers:{'Content-Range':'bytes 0-2/6'}});});
 const controller = new AbortController();
 const response = await s.api.raw('/photos/photo.jpg', {headers:new Headers({Range:'bytes=0-2'}), signal:controller.signal});
 assert.equal(response.status, 206); assert.equal(await response.text(), 'abc');
 assert.equal(response.headers.get('Content-Range'), 'bytes 0-2/6');
 assert.equal(sent.headers.get('Range'), 'bytes=0-2'); assert.equal(sent.signal, controller.signal);
 const cached = setup(async () => new Response(null, {status:304}));
 assert.equal((await cached.api.raw('/photos/photo.jpg')).status, 304);
 assert.equal(await cached.api('/photos/photo.jpg'), null);
});

test('non-JSON failure and malformed success have recoverable messages and HTTP status', async () => {
 for (const status of [502, 200]) {
  const {api} = setup(async () => new Response('<html>proxy</html>', {status}));
  await assert.rejects(api('/api/items'), error => error.status === status &&
   error.message === (status === 502 ? '服务器暂时不可用，请稍后重试' : '服务器返回异常，请重试'));
 }
});

test('a delayed 401 from before successful login cannot expire the new session', async () => {
 let reply;
 const s = setup(path => path === '/api/items' ? new Promise(resolve => reply=resolve) :
  Promise.resolve(json({ok:true})));
 const old = s.api('/api/items', {background:true});
 const rejected = assert.rejects(old, error => error.status === 401);
 await s.api('/api/login', {method:'POST', body:{password:'test'}});
 reply(new Response('expired', {status:401}));
 await rejected;
 assert.equal(s.logins(), 0);
});

test('restoring item dialogs restarts both readers and refreshes only the inventory list', async () => {
 const requests=[], events=[];
 const s=setup(async path=>{requests.push(path);return json([{id:'fresh'}]);});
 const detail={open:false,showModal(){this.open=true;}}, shell={classList:{add(){},remove(){}}};
 Object.assign(s.context,{crypto:webcrypto,editPhotosDirty:false,document:{getElementById:id=>id==='detail-dialog'?detail:shell},
  loadRecognition:id=>events.push('recognition '+id),loadCompletion:id=>events.push('completion '+id),
  rendered:()=>events.push('render')});
 vm.runInContext(fs.readFileSync('static/app.js','utf8').split('async function refresh()')[0],s.context);
 vm.runInContext("editItem={id:'draft',name:'unsaved'}; suspendedDialogs.push($('detail-dialog')); renderItems=rendered; network=()=>{}",s.context);
 assert.equal(s.context.resumeDialogsAfterLogin(),true);
 await new Promise(resolve=>setImmediate(resolve));
 assert.deepEqual(events,['recognition draft','completion draft','render']);
 assert.deepEqual(requests,['/api/items']);
 assert.equal(vm.runInContext('editItem.name',s.context),'unsaved');
 assert.equal(vm.runInContext('items[0].id',s.context),'fresh');
});
