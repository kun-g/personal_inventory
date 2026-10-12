'use strict';
// Short client facts for the local timeline. Offline events stay on this device
// until the next successful report. Bodies, photos and secrets are not accepted.
function createClientLog(options) {
 const maxEvents = 40;
 const maxText = 180;
 const maxBatch = 20;
 const delay = Number.isInteger(options.delay) ? options.delay : 1000;
 const keep = new Set(['live.capture', 'live.finish_click', 'live.next', 'live.switch', 'live.error']);
 let queue = [];
 let timer = null;
 let tail = Promise.resolve(0);
 const storage = options.storage;
 const post = options.post;
 const online = options.online || (() => true);
 const now = options.now || (() => new Date().toISOString());
 const storageKey = 'inventory.clientLog.v1';

 function clip(value, limit) {
  const text = typeof value === 'string' ? value : '';
  return text.length > limit ? text.slice(0, limit) : text;
 }
 function persist() {
  if (!storage) return;
  try { storage.setItem(storageKey, JSON.stringify(queue)); }
  catch { /* Private mode can refuse storage; the in-memory queue still reports. */ }
 }
 function restore() {
  if (!storage) return;
  try {
   const parsed = JSON.parse(storage.getItem(storageKey) || '[]');
   if (Array.isArray(parsed)) queue = parsed.slice(-maxEvents);
  } catch { queue = []; }
 }
 function trim() {
  while (queue.length > maxEvents) {
   const index = queue.findIndex(item => !keep.has(item.kind));
   if (index >= 0) queue.splice(index, 1);
   else queue.shift();
  }
 }
 function record(kind, fields) {
  const source = fields && typeof fields === 'object' ? fields : {};
  const event = {
   time: now(),
   kind: clip(String(kind || ''), 40),
   recording_id: clip(source.recording_id || '', 80),
   batch_id: clip(source.batch_id || '', 80),
   message: clip(source.message || '', maxText),
   name: clip(source.name || '', 80),
   status: clip(source.status || '', 80),
  };
  if (Number.isInteger(source.pending) && source.pending >= 0 && source.pending <= 10000) event.pending = source.pending;
  if (JSON.stringify(event).length > 800) return false;
  queue.push(event);
  trim();
  persist();
  if (online()) schedule();
  return true;
 }
 function schedule() {
  if (delay <= 0) { void flush(); return; }
  if (timer) return;
  timer = setTimeout(() => { timer = null; void flush(); }, delay);
 }
 async function send() {
  if (!queue.length || !online()) return 0;
  const batch = queue.slice(0, maxBatch);
  try {
   const data = await post({events: batch});
   const taken = Math.max(0, Math.min(batch.length, ((data && data.accepted) || 0) + ((data && data.dropped) || 0)));
   if (!taken) return 0;
   queue = queue.slice(taken);
   persist();
   if (queue.length && online()) return taken + await send();
   return taken;
  } catch (error) {
   const status = error && error.status;
   if (status >= 400 && status < 500) {
    queue = queue.slice(batch.length);
    persist();
    if (queue.length && online()) return batch.length + await send();
    return batch.length;
   }
   return 0;
  }
 }
 function flush() {
  if (timer) { clearTimeout(timer); timer = null; }
  const run = tail.then(send, send);
  tail = run.then(() => 0, () => 0);
  return run;
 }
 function install(target) {
  const root = target || (typeof document !== 'undefined' ? document : null);
  const net = (target && target.defaultView) || (typeof window !== 'undefined' ? window : null);
  if (root && root.addEventListener) {
   root.addEventListener('visibilitychange', () => {
    record(root.hidden ? 'page.hidden' : 'page.visible', {});
    void flush();
   });
  }
  if (net && net.addEventListener) net.addEventListener('online', () => { void flush(); });
 }
 restore();
 return {record, flush, install, pending: () => queue.slice(), limits: {maxEvents, maxText, maxBatch}};
}

if (typeof window !== 'undefined') {
 window.ClientLog = createClientLog({
  storage: window.localStorage,
  online: () => navigator.onLine !== false,
  post: body => (typeof api === 'function'
   ? api('/api/client-events', {method: 'POST', body, background: true, timeout: 8000})
   : Promise.reject(new Error('offline'))),
 });
 window.ClientLog.install();
}
if (typeof module !== 'undefined') module.exports = {createClientLog};
