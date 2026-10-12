'use strict';
// Slice mode is a constant so the iPhone spike can switch without a redesign.
// A: MediaRecorder timeslice chunks are concatenated head to tail.
// B: each slice is a stop/start short video, concatenated with ffmpeg.
const LiveRecorder = (() => {
 const SLICE_MODE = 'A';
 const SLICE_MS = 5000;
 const BITS_PER_SECOND = 2000000;
 const MAX_SEGMENT_BYTES = 10 * 1024 * 1024;
 const END_TIMEOUT_MS = 360000;
 const DB_NAME = 'you-wu-live-recordings';

 function pageParams() {
  if (typeof location === 'undefined' || !location || !location.search) return new URLSearchParams();
  return new URLSearchParams(location.search);
 }
 function configuredMode(params) {
  const value = params && typeof params.get === 'function' ? params.get('liveSlice') : '';
  return value === 'A' || value === 'B' ? value : SLICE_MODE;
 }
 function configuredSliceMs(params) {
  const value = Number(params && typeof params.get === 'function' ? params.get('liveSliceMs') : '');
  return value >= 200 && value <= 30000 ? value : SLICE_MS;
 }
 function recordStatus(state) {
  const pending = state && state.pending || 0;
  if (state && state.oversized) return '有片段超过 10 MB，已留在本机，成片不会生成，拍照不受影响';
  if (state && state.ending && pending > 0) return '还有 ' + pending + ' 段没传完，请不要关闭页面';
  if (state && state.serverStatus === 'concat_failed') return '拼接失败，片段已保留';
  if (state && state.serverStatus === 'awaiting_segments') return '等待补传 ' + ((state.missing && state.missing.length) || pending) + ' 段';
  if (state && state.recording && pending > 0) return '录制中 · 待上传 ' + pending + ' 段';
  if (state && state.recording) return '录制中';
  if (pending > 0) return '待上传 ' + pending + ' 段';
  if (state && (state.uploaded > 0 || state.serverStatus === 'ready')) return '已上传';
  if (state && state.failed) return '录像未开始，拍照不受影响';
  return '';
 }
 function takeSequence(session) {
  const sequence = Math.max(1, Number(session && session.nextSequence) || 1);
  return {sequence, session: Object.assign({}, session, {nextSequence: sequence + 1})};
 }
 function resumePlan(segments, nextSequence) {
  const upload = (segments || []).map(segment => segment.sequence).filter(sequence => sequence > 0).sort((a, b) => a - b);
  const highest = upload.length ? upload[upload.length - 1] : 0;
  return {upload, nextSequence: Math.max(Number(nextSequence) || 1, highest + 1)};
 }
 function segmentTooLarge(bytes) {
  return Number(bytes) > MAX_SEGMENT_BYTES;
 }
 function handoff(saved) {
  if (saved && saved.id && saved.ended !== true) return {previousId: saved.id, startNew: true};
  return {previousId: '', startNew: true};
 }
 function chunkPlan(byteLength, mode) {
  const size = Number(byteLength) || 0;
  if (size <= MAX_SEGMENT_BYTES) return {parts: 1, oversized: false};
  if (mode === 'A') return {parts: Math.ceil(size / MAX_SEGMENT_BYTES), oversized: false};
  return {parts: 1, oversized: true};
 }
 function pickMime(isTypeSupported) {
  const types = ['video/mp4', 'video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm'];
  const supported = types.find(type => !isTypeSupported || isTypeSupported(type) === true);
  return supported || '';
 }
 function missingSequences(received, total) {
  const have = new Set(received || []);
  const missing = [];
  const count = Number(total) || 0;
  for (let sequence = 1; sequence <= count; sequence += 1) if (!have.has(sequence)) missing.push(sequence);
  return missing;
 }

 let session = null;
 let recorder = null;
 let writes = Promise.resolve();
 let uploads = Promise.resolve();
 let retryTimer = 0;
 let epoch = 0;
 let finishFlight = null;
 let onStatus = () => {};

 function emit() {
  const pending = session && session.pending || 0;
  try { onStatus(Object.assign({pending}, session || {})); }
  catch { /* Status rendering must not stop the camera. */ }
 }
 function fail(error) {
  if (!session) session = {};
  session.failed = true;
  session.recording = false;
  session.detail = error && error.message || '';
  emit();
 }
 function bindStatus(listener) { onStatus = typeof listener === 'function' ? listener : () => {}; }

 function openDb() {
  return new Promise((resolve, reject) => {
   if (typeof indexedDB === 'undefined') { reject(new Error('没有本地存储')); return; }
   const request = indexedDB.open(DB_NAME, 1);
   request.onupgradeneeded = () => {
    const db = request.result;
    if (!db.objectStoreNames.contains('meta')) db.createObjectStore('meta');
    if (!db.objectStoreNames.contains('segments')) db.createObjectStore('segments');
   };
   request.onsuccess = () => resolve(request.result);
   request.onerror = () => reject(request.error || new Error('本地存储打开失败'));
  });
 }
 function transact(store, mode, action) {
  return openDb().then(db => new Promise((resolve, reject) => {
   const tx = db.transaction(store, mode);
   let request;
   try { request = action(tx.objectStore(store)); }
   catch (error) { reject(error); return; }
   tx.oncomplete = () => resolve(request && request.result);
   tx.onerror = () => reject(tx.error || new Error('本地存储失败'));
   tx.onabort = () => reject(tx.error || new Error('本地存储失败'));
  }));
 }
 function saveSession(value) {
  return transact('meta', 'readwrite', store => store.put(value, 'active'));
 }
 function loadSession() {
  return transact('meta', 'readonly', store => store.get('active'));
 }
 function saveSegment(record) {
  return transact('segments', 'readwrite', store => store.put(record, record.sessionId + ':' + record.sequence));
 }
 function deleteSegment(sessionId, sequence) {
  return transact('segments', 'readwrite', store => store.delete(sessionId + ':' + sequence));
 }
 function listSegments(sessionId) {
  return transact('segments', 'readonly', store => store.getAll()).then(rows => (rows || []).filter(row => row && row.sessionId === sessionId));
 }
 function pendingCount() {
  if (!session) return Promise.resolve(0);
  return listSegments(session.id).then(rows => rows.length);
 }

 function remember(next) {
  session = next;
  if (typeof window !== 'undefined') window.__liveRecordingId = next && next.id || '';
  return saveSession({
   id: next.id, mode: next.mode, startedAt: next.startedAt, nextSequence: next.nextSequence,
   ending: next.ending === true, ended: next.ended === true, oversized: next.oversized === true,
  }).catch(error => fail(error));
 }
 function track(task) {
  const run = writes.then(task, task);
  writes = run.then(() => {}, () => {});
  return run;
 }
 function enqueueUpload(task) {
  const run = uploads.then(task, task);
  uploads = run.then(() => {}, () => {});
  return run;
 }

 async function acceptBlob(blob, mime) {
  if (!session || !blob || !blob.size) return;
  const type = blob.type || mime || 'video/webm';
  const plan = chunkPlan(blob.size, session.mode);
  if (plan.oversized) {
   const taken = takeSequence(session);
   session = Object.assign({}, session, taken.session, {oversized: true, pending: (session.pending || 0) + 1});
   await saveSegment({sessionId: session.id, sequence: taken.sequence, blob, type, bytes: blob.size, oversized: true});
   await remember(session);
   emit();
   return;
  }
  const parts = plan.parts === 1 ? [blob] : sliceBlob(blob, MAX_SEGMENT_BYTES);
  for (const part of parts) {
   const taken = takeSequence(session);
   session = Object.assign({}, session, taken.session, {pending: (session.pending || 0) + 1});
   await saveSegment({sessionId: session.id, sequence: taken.sequence, blob: part, type, bytes: part.size, oversized: false});
   await remember(session);
   emit();
   enqueueUpload(() => uploadOne(taken.sequence));
  }
 }
 function sliceBlob(blob, max) {
  const parts = [];
  for (let offset = 0; offset < blob.size; offset += max) parts.push(blob.slice(offset, Math.min(blob.size, offset + max)));
  return parts;
 }
 function beginRecorder(stream) {
  if (typeof MediaRecorder === 'undefined') { fail(new Error('浏览器不能录像')); return; }
  const mime = pickMime(type => MediaRecorder.isTypeSupported(type));
  let rec;
  try {
   rec = new MediaRecorder(stream, mime ? {mimeType: mime, videoBitsPerSecond: BITS_PER_SECOND} : {videoBitsPerSecond: BITS_PER_SECOND});
  } catch (error) { fail(error); return; }
  recorder = rec;
  session.stream = stream;
  rec.ondataavailable = event => {
   track(() => acceptBlob(event.data, mime)).catch(error => fail(error));
  };
  rec.onerror = () => fail(new Error('录像中断'));
  try {
   if (session.mode === 'A') rec.start(session.sliceMs);
   else {
    rec.start();
    session.rotateTimer = setTimeout(() => rotate(), session.sliceMs);
   }
  } catch (error) { fail(error); }
 }
 function rotate() {
  const rec = recorder;
  if (!session || !session.recording || !rec || rec.state !== 'recording') return;
  rec.onstop = () => { if (session && session.recording) beginRecorder(session.stream); };
  try { rec.stop(); }
  catch (error) { fail(error); }
 }
 function stopRecorder() {
  const rec = recorder;
  clearTimeout(session && session.rotateTimer);
  if (!rec || rec.state !== 'recording') return Promise.resolve();
  return new Promise(resolve => {
   rec.onstop = () => resolve();
   try { rec.stop(); }
   catch { resolve(); }
  }).then(() => writes);
 }

 async function uploadOne(sequence) {
  if (!session) return;
  const rows = await listSegments(session.id);
  const record = rows.find(row => row.sequence === sequence);
  if (!record || record.oversized) return;
  await uploadOwned(session, record);
  session.uploaded = (session.uploaded || 0) + 1;
  session.pending = Math.max(0, (session.pending || 1) - 1);
  emit();
 }
 async function uploadOwned(owner, record) {
  await api('/api/live/recordings', {method: 'POST', body: {id: owner.id, slice_mode: owner.mode, started_at: owner.startedAt}, background: true});
  const type = record.type || 'video/webm';
  const extension = type.indexOf('mp4') >= 0 ? 'mp4' : 'webm';
  const form = new FormData();
  form.append('sequence', String(record.sequence));
  form.append('segment', new Blob([record.blob], {type}), 'segment.' + extension);
  const data = await api('/api/live/recordings/' + owner.id + '/segments', {method: 'POST', body: form, background: true});
  await deleteSegment(owner.id, record.sequence);
  if (session && session.id === owner.id) session.serverStatus = data.status;
 }
 async function closeRecorded(owner) {
  if (!owner || !owner.id || owner.ended === true) return;
  const rows = await listSegments(owner.id);
  for (const row of rows.slice().sort((left, right) => left.sequence - right.sequence)) {
   if (!row.oversized) await uploadOwned(owner, row);
  }
  const oversized = owner.oversized === true || rows.some(row => row.oversized);
  const highest = rows.reduce((max, row) => Math.max(max, Number(row.sequence) || 0), 0);
  const total = Math.max(highest, (Number(owner.nextSequence) || 1) - 1);
  if (total >= 1) {
   await api('/api/live/recordings/' + owner.id + '/end', {method: 'POST', body: {segment_count: total, incomplete: oversized}, timeout: END_TIMEOUT_MS, background: true});
  }
  const current = await loadSession().catch(() => null);
  if (!current || current.id !== owner.id) return;
  await saveSession({
   id: current.id, mode: current.mode || owner.mode, startedAt: current.startedAt || owner.startedAt,
   nextSequence: current.nextSequence || owner.nextSequence, ending: true, ended: true, oversized,
  });
  if (session && session.id === owner.id) {
   session.ended = true;
   session.oversized = oversized;
   session.serverStatus = oversized ? 'concat_failed' : session.serverStatus;
   emit();
  }
 }
 async function uploadPending() {
  if (!session) return;
  const plan = resumePlan(await listSegments(session.id), session.nextSequence);
  session.nextSequence = plan.nextSequence;
  session.pending = plan.upload.length;
  emit();
  for (const sequence of plan.upload) await enqueueUpload(() => uploadOne(sequence));
  await uploads;
 }

 async function start(stream) {
  try {
   epoch += 1;
   await stopRecorder();
   const saved = await loadSession().catch(() => null);
   const previous = handoff(saved);
   const params = pageParams();
   const next = {
    id: (typeof uid === 'function' ? uid() : crypto.randomUUID()),
    mode: configuredMode(params),
    startedAt: new Date().toISOString(),
    nextSequence: 1,
    ending: false,
    ended: false,
    oversized: false,
    sliceMs: configuredSliceMs(params),
    recording: true,
    failed: false,
    pending: 0,
    uploaded: 0,
   };
   await remember(next);
   session.recording = true;
   emit();
   beginRecorder(stream);
   if (previous.previousId && saved && saved.id === previous.previousId && saved.id !== next.id) {
    void closeRecorded(saved).catch(error => { if (session) session.detail = error.message; emit(); });
   }
  } catch (error) { fail(error); }
 }
 function pause() {
  if (!session) return Promise.resolve();
  session.recording = false;
  emit();
  return stopRecorder().catch(error => fail(error));
 }
 function scheduleRetry() {
  clearTimeout(retryTimer);
  retryTimer = setTimeout(() => { finish().catch(error => fail(error)); }, 3000);
 }
 function finish() {
  if (finishFlight) return finishFlight;
  finishFlight = runFinish().finally(() => { finishFlight = null; });
  return finishFlight;
 }
 async function runFinish() {
  try {
   if (!session) {
    const saved = await loadSession().catch(() => null);
    if (!saved || !saved.id) return 0;
    session = Object.assign({pending: 0, uploaded: 0, recording: false}, saved);
   }
   session.ending = true;
   session.recording = false;
   await remember(session);
   await stopRecorder();
   await uploadPending();
   const rows = await listSegments(session.id);
   const pendingRows = rows.filter(row => !row.oversized);
   session.oversized = session.oversized === true || rows.some(row => row.oversized);
   session.pending = pendingRows.length;
   if (pendingRows.length) {
    emit();
    scheduleRetry();
    return pendingRows.length;
   }
   const total = session.nextSequence - 1;
   if (total < 1) {
    session.ended = true;
    await remember(session);
    emit();
    return 0;
   }
   const result = await api('/api/live/recordings/' + session.id + '/end', {method: 'POST', body: {segment_count: total, incomplete: session.oversized === true}, timeout: END_TIMEOUT_MS, background: true});
   session.serverStatus = result.status;
   session.missing = result.missing || [];
   session.ended = result.status === 'ready' || result.status === 'concat_failed';
   if (session.ended) clearTimeout(retryTimer);
   else scheduleRetry();
   await remember(session);
   emit();
   return session.ended ? 0 : (result.missing || []).length;
  } catch (error) {
   if (session) session.detail = error.message;
   emit();
   scheduleRetry();
   return session && session.pending || 1;
  }
 }
 async function linkBatch(batchId) {
  if (!batchId || !session || !session.id) return null;
  try { return await api('/api/live/recordings/' + session.id + '/batch', {method: 'POST', body: {batch_id: batchId}, background: true}); }
  catch (error) { if (session) session.detail = error.message; emit(); return null; }
 }
 function resume() {
  const seen = epoch;
  loadSession().then(saved => {
   if (!saved || !saved.id || saved.ended === true) return null;
   if (seen !== epoch) {
    if (session && saved.id !== session.id) return closeRecorded(saved);
    return null;
   }
   session = Object.assign({pending: 0, uploaded: 0, recording: false, oversized: saved.oversized === true, sliceMs: configuredSliceMs(pageParams())}, saved);
   if (typeof window !== 'undefined') window.__liveRecordingId = saved.id;
   return closeRecorded(saved);
  }).catch(error => fail(error));
 }

 return {
  SLICE_MODE, SLICE_MS, BITS_PER_SECOND, MAX_SEGMENT_BYTES, END_TIMEOUT_MS, configuredMode, configuredSliceMs,
  recordStatus, takeSequence, resumePlan, segmentTooLarge, handoff, chunkPlan, pickMime, missingSequences,
  bindStatus, start, pause, finish, linkBatch, resume, pendingCount,
 };
})();
if (typeof module !== 'undefined') module.exports = LiveRecorder;
