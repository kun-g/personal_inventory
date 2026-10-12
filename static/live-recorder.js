'use strict';
// Slice mode is a constant so the iPhone spike can switch without a redesign.
// A: MediaRecorder timeslice chunks are concatenated head to tail.
// B: each slice is a stop/start short video, concatenated with ffmpeg.
const LiveRecorder = (() => {
 const SLICE_MODE = 'A';
 const SLICE_MS = 5000;
 const BITS_PER_SECOND = 1000000;
 const BACKLOG_SEGMENTS = 6;
 const MAX_SEGMENT_BYTES = 10 * 1024 * 1024;
 const END_TIMEOUT_MS = 360000;
 const FINISH_RETRY_LIMIT = 6;
 const DB_NAME = 'you-wu-live-recordings';
 // These two sentences are the server's invalid_state messages. AcceptSegment
 // uses the first for both ready and deleted, with no separate details field.
 const CLOSED_RECORDING = '这次录像已经结束，不能再接收片段';
 const DELETED_RECORDING = '这段录像已经删除';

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
 function backlogSeconds(pending, sliceMs) {
  const slice = Number(sliceMs) > 0 ? Number(sliceMs) : SLICE_MS;
  return Math.max(0, Math.round((Number(pending) || 0) * slice / 1000));
 }
 function finishRetryDelay(attempt) {
  const step = Math.max(1, Math.min(FINISH_RETRY_LIMIT, Number(attempt) || 1));
  return Math.min(30000, 3000 * (2 ** (step - 1)));
 }
 function unrecoverableMissing(missing, localSequences) {
  const have = new Set((localSequences || []).map(sequence => Number(sequence)));
  return (missing || []).filter(sequence => Number.isInteger(sequence) && !have.has(sequence));
 }
 function recordingMessage(error) {
  return String(error && (error.message || error.error) || '');
 }
 function recordingGone(error, result) {
  if (result && result.status === 'deleted') return true;
  if (!error) return false;
  const message = recordingMessage(error);
  if (error.code === 'invalid_state' && (message === CLOSED_RECORDING || message === DELETED_RECORDING)) return true;
  if ((error.status === 404 || error.code === 'not_found') && message.includes('录像')) return true;
  return false;
 }
 function recordStatus(state) {
  const pending = state && state.pending || 0;
  const uploaded = Number(state && state.uploaded) || 0;
  let text = '';
  if (state && state.terminal) text = state.detail || '录像已停止，不再重试';
  else if (state && state.oversizedExports && state.oversizedExports.length) text = '有片段超过 10 MB，已从本机库取出，可导出后离开，成片不会生成，拍照不受影响';
  else if (state && state.oversized) text = '有片段超过 10 MB，已留在本机，成片不会生成，拍照不受影响';
  else if (state && state.ending && pending > 0) text = '还有 ' + pending + ' 段没传完（已上传 ' + uploaded + '/' + (uploaded + pending) + '），请不要关闭页面';
  else if (state && state.serverStatus === 'concat_failed') text = '拼接失败，片段已保留';
  else if (state && state.serverStatus === 'awaiting_segments') text = '等待补传 ' + ((state.missing && state.missing.length) || pending) + ' 段';
  else if (state && state.recording && pending > BACKLOG_SEGMENTS) text = '上传落后 ' + backlogSeconds(pending, state && state.sliceMs) + ' 秒，建议连 Wi-Fi';
  else if (state && state.recording && pending > 0) text = '录制中 · 待上传 ' + pending + ' 段';
  else if (state && state.recording) text = '录制中';
  else if (pending > 0) text = '待上传 ' + pending + ' 段';
  else if (state && (state.uploaded > 0 || state.serverStatus === 'ready')) text = '已上传';
  else if (state && state.failed) text = '录像未开始，拍照不受影响';
  if (state && state.linkNotice) text = text ? state.linkNotice + '。' + text : state.linkNotice;
  if (state && state.silent) text = text ? '没有录到声音。' + text : '没有录到声音';
  if (state && state.heldOversized && state.heldOversized.length) {
   const note = '有较早的超限片段留在本机，请导出或丢弃';
   text = text ? note + '。' + text : note;
  }
  return text;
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
 function pendingSessions(rows) {
  const byId = new Map();
  for (const row of rows || []) {
   if (!row || typeof row !== 'object' || !row.id || row.ended === true) continue;
   byId.set(row.id, row);
  }
  return [...byId.values()];
 }
 function chunkPlan(byteLength, mode) {
  const size = Number(byteLength) || 0;
  if (size <= MAX_SEGMENT_BYTES) return {parts: 1, oversized: false};
  if (mode === 'A') return {parts: Math.ceil(size / MAX_SEGMENT_BYTES), oversized: false};
  return {parts: 1, oversized: true};
 }
 function pickMime(isTypeSupported, withAudio) {
  const types = ['video/mp4'];
  if (withAudio) types.push('video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus');
  types.push('video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm');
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
 let recorderEpoch = 0;
 let writes = Promise.resolve();
 let uploads = Promise.resolve();
 let retryTimer = 0;
 let finishTries = 0;
 let retryQueued = false;
 let epoch = 0;
 let finishFlight = null;
 let closing = new Map();
 let onStatus = () => {};
 let heldOversized = [];

 let loggedRecord = '';
 function emit() {
  const pending = session && session.pending || 0;
  try { onStatus(Object.assign({pending}, session || {}, {heldOversized})); }
  catch { /* Status rendering must not stop the camera. */ }
  try {
   if (typeof ClientLog === 'undefined') return;
   const status = recordStatus(Object.assign({pending}, session || {}));
   const key = (session && session.id || '') + '|' + status + '|' + pending;
   if (key === loggedRecord) return;
   loggedRecord = key;
   ClientLog.record('live.record_state', {
    recording_id: session && session.id || '',
    status,
    pending,
   });
  } catch { /* A log failure must not stop the recording. */ }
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
 function keyRange(prefix) {
  const lower = prefix;
  const upper = prefix + '\uffff';
  if (typeof IDBKeyRange !== 'undefined') return IDBKeyRange.bound(lower, upper);
  return {lower, upper};
 }
 function listMeta(prefix) {
  return transact('meta', 'readonly', store => store.getAll(keyRange(prefix))).then(rows => rows || []);
 }
 function deleteMeta(key) {
  return transact('meta', 'readwrite', store => store.delete(key));
 }
 function metaRecord(value) {
  return {
   id: value.id, mode: value.mode, startedAt: value.startedAt, nextSequence: value.nextSequence,
   ending: value.ending === true, ended: value.ended === true, oversized: value.oversized === true,
   silent: value.silent === true, terminal: value.terminal === true,
   detail: typeof value.detail === 'string' ? value.detail : '',
  };
 }
 function saveSession(value, options) {
  const record = metaRecord(value);
  const current = !options || options.current !== false;
  return transact('meta', 'readwrite', store => {
   if (record.ended) store.delete('session:' + record.id);
   else store.put(record, 'session:' + record.id);
   if (current) store.put(record, 'active');
  });
 }
 function loadSession() {
  return transact('meta', 'readonly', store => store.get('active'));
 }
 function listSessions() {
  return transact('meta', 'readonly', store => store.getAll()).then(rows => pendingSessions(rows));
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
   silent: next.silent === true, terminal: next.terminal === true, detail: next.detail || '',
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
 function dropAudio(stream) {
  if (!stream || typeof stream.getAudioTracks !== 'function') return false;
  const tracks = stream.getAudioTracks();
  if (!tracks.length) return false;
  tracks.forEach(track => {
   track.stop();
   try { stream.removeTrack(track); } catch { /* The track is already stopped. */ }
  });
  return true;
 }
 function beginRecorder(stream) {
  if (typeof MediaRecorder === 'undefined') { fail(new Error('浏览器不能录像')); return; }
  if (!session) return;
  const audible = !!(stream && typeof stream.getAudioTracks === 'function' && stream.getAudioTracks().length);
  let mime = pickMime(type => MediaRecorder.isTypeSupported(type), audible);
  const optionsFor = chosen => (chosen ? {mimeType: chosen, videoBitsPerSecond: BITS_PER_SECOND} : {videoBitsPerSecond: BITS_PER_SECOND});
  let rec;
  try {
   rec = new MediaRecorder(stream, optionsFor(mime));
  } catch (error) {
   if (!(audible && dropAudio(stream))) { fail(error); return; }
   session.silent = true;
   beginRecorder(stream);
   return;
  }
  const epoch = ++recorderEpoch;
  recorder = rec;
  session.stream = stream;
  rec.ondataavailable = event => {
   // stop() and onerror can still emit the failed recorder's header after fallback.
   if (epoch !== recorderEpoch) return;
   track(() => acceptBlob(event.data, mime)).catch(error => fail(error));
  };
  // start() and onerror can fail only after the constructor accepted the audio track.
  // Fall back once, before any chunk is numbered, and drop this recorder's later bytes.
  const fallback = () => {
   if (session.silent || (Number(session.nextSequence) || 1) > 1 || (session.pending || 0) > 0) return false;
   if (!dropAudio(stream)) return false;
   session.silent = true;
   recorderEpoch += 1;
   try { if (rec.state === 'recording') rec.stop(); } catch { /* The failed recorder never started. */ }
   beginRecorder(stream);
   void remember(session);
   emit();
   return true;
  };
  rec.onerror = () => {
   if (!fallback()) fail(new Error('录像中断'));
  };
  try {
   if (session.mode === 'A') rec.start(session.sliceMs);
   else {
    rec.start();
    session.rotateTimer = setTimeout(() => rotate(), session.sliceMs);
   }
  } catch (error) {
   if (!fallback()) fail(error);
  }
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
 function ensureRecording(owner) {
  if (!owner || !owner.id) return Promise.resolve(null);
  return api('/api/live/recordings', {
   method: 'POST', body: {id: owner.id, slice_mode: owner.mode || 'A', started_at: owner.startedAt || ''}, background: true,
  });
 }
 async function uploadOwned(owner, record) {
  await ensureRecording(owner);
  const type = record.type || 'video/webm';
  const extension = type.indexOf('mp4') >= 0 ? 'mp4' : 'webm';
  const form = new FormData();
  form.append('sequence', String(record.sequence));
  form.append('segment', new Blob([record.blob], {type}), 'segment.' + extension);
  const data = await api('/api/live/recordings/' + owner.id + '/segments', {method: 'POST', body: form, background: true});
  await deleteSegment(owner.id, record.sequence);
  if (session && session.id === owner.id) session.serverStatus = data.status;
 }
 function closeRecorded(owner) {
  if (!owner || !owner.id || owner.ended === true) return Promise.resolve();
  const existing = closing.get(owner.id);
  if (existing) return existing;
  const run = enqueueUpload(() => finishOwned(owner)).finally(() => closing.delete(owner.id));
  closing.set(owner.id, run);
  return run;
 }
 async function deleteMetaRows(rows, keyFor) {
  for (const row of rows || []) {
   const key = keyFor(row);
   if (key) await deleteMeta(key);
  }
 }
 async function dropLink(sessionId, batchId) {
  if (!sessionId || !batchId) return;
  await deleteMeta(linkKey(sessionId, batchId));
  const captures = await listMeta('capture:' + sessionId + ':');
  const assigned = captures.filter(row => row && row.batchId === batchId);
  const source = assigned.length ? assigned : captures.filter(row => row && !row.batchId);
  await deleteMetaRows(source, row => captureKey(row.sessionId, row.draftKey));
 }
 async function releaseSessionMeta(sessionId) {
  if (!sessionId) return;
  const links = await listMeta('link:' + sessionId + ':');
  if (links.some(row => row && row.linked !== true)) return;
  const captures = await listMeta('capture:' + sessionId + ':');
  await deleteMetaRows(captures, row => captureKey(row.sessionId, row.draftKey));
  await deleteMetaRows(links, row => linkKey(row.sessionId, row.batchId));
 }
 async function discardSessionMeta(sessionId) {
  if (!sessionId) return;
  const links = await listMeta('link:' + sessionId + ':');
  const captures = await listMeta('capture:' + sessionId + ':');
  await deleteMetaRows(captures, row => captureKey(row.sessionId, row.draftKey));
  await deleteMetaRows(links, row => linkKey(row.sessionId, row.batchId));
 }
 function oversizedFiles(rows) {
  return (rows || []).filter(row => row && row.oversized).map(row => ({
   sequence: row.sequence, blob: row.blob, type: row.type || 'video/webm', bytes: row.bytes,
  }));
 }
 function oversizedKey(sessionId) {
  return 'oversized:' + sessionId;
 }
 async function noteOversized(sessionId, rows) {
  if (!sessionId) return;
  const files = oversizedFiles(rows);
  if (!files.length) {
   await deleteMeta(oversizedKey(sessionId));
   return;
  }
  await transact('meta', 'readwrite', store => store.put({
   kind: 'oversized', sessionId, sequences: files.map(file => file.sequence),
  }, oversizedKey(sessionId)));
 }
 async function listHeldOversized() {
  const marks = await listMeta('oversized:');
  const groups = [];
  for (const mark of marks) {
   if (!mark || mark.kind !== 'oversized' || !mark.sessionId) continue;
   const files = oversizedFiles(await listSegments(mark.sessionId));
   if (!files.length) {
    await deleteMeta(oversizedKey(mark.sessionId));
    continue;
   }
   groups.push({sessionId: mark.sessionId, files});
  }
  return groups;
 }
 async function refreshHeld() {
  try { heldOversized = await listHeldOversized(); }
  catch { heldOversized = []; }
  emit();
 }
 async function discardRecording(owner, message) {
  const rows = await listSegments(owner.id);
  const files = oversizedFiles(rows);
  for (const row of rows) {
   if (row && row.oversized) continue;
   await deleteSegment(owner.id, row.sequence);
  }
  await noteOversized(owner.id, rows);
  await discardSessionMeta(owner.id);
  const current = session && session.id === owner.id;
  await saveSession({
   id: owner.id, mode: owner.mode, startedAt: owner.startedAt, nextSequence: owner.nextSequence,
   ending: true, ended: true, oversized: files.length > 0 || owner.oversized === true,
   silent: owner.silent === true, terminal: true, detail: message,
  }, {current});
  if (current) {
   session.ended = true;
   session.terminal = true;
   session.pending = files.length;
   session.recording = false;
   session.detail = message;
   session.oversized = files.length > 0 || session.oversized === true;
   session.oversizedExports = files;
   session.serverStatus = 'deleted';
   clearTimeout(retryTimer);
   retryQueued = false;
  }
  await refreshHeld();
 }
 async function retainRemainder(owner, rows, result, message) {
  const files = oversizedFiles(rows);
  const current = session && session.id === owner.id;
  await saveSession({
   id: owner.id, mode: owner.mode, startedAt: owner.startedAt, nextSequence: owner.nextSequence,
   ending: true, ended: true, oversized: files.length > 0 || owner.oversized === true,
   silent: owner.silent === true, terminal: true, detail: message,
  }, {current});
  if (current) {
   session.ended = true;
   session.terminal = true;
   session.pending = rows.length;
   session.recording = false;
   session.detail = message;
   session.oversized = files.length > 0 || owner.oversized === true;
   session.oversizedExports = files;
   session.serverStatus = result && result.status || session.serverStatus;
   session.missing = result && result.missing || [];
   clearTimeout(retryTimer);
   retryQueued = false;
  }
  await noteOversized(owner.id, rows);
  await refreshHeld();
 }
 async function releaseOversized(sessionId) {
  const id = sessionId || (session && session.id) || '';
  if (!id) return;
  const rows = await listSegments(id);
  for (const row of rows) if (row && row.oversized) await deleteSegment(id, row.sequence);
  await deleteMeta(oversizedKey(id));
  if (session && session.id === id) session.oversizedExports = [];
  await refreshHeld();
 }
 async function finishOwned(owner) {
  try {
   await completeOwned(owner);
  } catch (error) {
   if (!recordingGone(error)) throw error;
   const message = recordingMessage(error) === DELETED_RECORDING
    ? '这段录像已在服务器删除，本机残留已清理'
    : '这次录像已经结束，本机残留已清理';
   await discardRecording(owner, message);
  }
 }
 async function completeOwned(owner) {
  const rows = (await listSegments(owner.id)).slice().sort((left, right) => left.sequence - right.sequence);
  const pendingRows = rows.filter(row => !row.oversized);
  if (session && session.id === owner.id) {
   session.ending = true;
   session.pending = pendingRows.length;
   if (pendingRows.length) emit();
  }
  for (const row of pendingRows) {
   await uploadOwned(owner, row);
   if (session && session.id === owner.id) {
    session.uploaded = (session.uploaded || 0) + 1;
    session.pending = Math.max(0, (session.pending || 1) - 1);
    emit();
   }
  }
  const refreshed = await listSegments(owner.id);
  const oversized = owner.oversized === true || refreshed.some(row => row.oversized);
  const highest = refreshed.reduce((max, row) => Math.max(max, Number(row.sequence) || 0), 0);
  const total = Math.max(highest, (Number(owner.nextSequence) || 1) - 1);
  let result = null;
  if (total >= 1) {
   result = await api('/api/live/recordings/' + owner.id + '/end', {method: 'POST', body: {segment_count: total, incomplete: oversized}, timeout: END_TIMEOUT_MS, background: true});
   if (recordingGone(null, result)) {
    await discardRecording(owner, '这段录像已在服务器删除，本机残留已清理');
    return;
   }
   const holes = unrecoverableMissing(result && result.missing, refreshed.map(row => row.sequence));
   if (holes.length) {
    if (refreshed.length) {
     await retainRemainder(owner, refreshed, result, '服务器缺了本机没有的片段，已停止重试');
     return;
    }
    await discardRecording(owner, '服务器缺了本机没有的片段，已停止重试');
    return;
   }
   const terminal = result && (result.status === 'ready' || result.status === 'concat_failed');
   if (session && session.id === owner.id) {
    session.serverStatus = result && result.status;
    session.missing = result && result.missing || [];
   }
   if (!terminal) throw new Error('片段还没齐');
  }
  const files = oversizedFiles(refreshed);
  const current = session && session.id === owner.id;
  await saveSession({
   id: owner.id, mode: owner.mode, startedAt: owner.startedAt, nextSequence: owner.nextSequence,
   ending: true, ended: true, oversized, terminal: false, detail: '',
  }, {current});
  if (current) {
   session.ended = true;
   session.terminal = false;
   session.detail = '';
   session.oversized = oversized;
   session.oversizedExports = files;
   session.pending = 0;
   session.serverStatus = oversized ? 'concat_failed' : (result && result.status) || session.serverStatus;
   emit();
  }
  for (const row of refreshed) if (row && row.oversized) await deleteSegment(owner.id, row.sequence);
  await deleteMeta(oversizedKey(owner.id));
  await refreshHeld();
 }
 async function settleOpen() {
  const open = await listSessions();
  const keep = session && session.recording && session.ending !== true ? session.id : '';
  let failure = null;
  for (const item of open) {
   if (item.id === keep) continue;
   try { await closeRecorded(item); }
   catch (error) { failure = error; }
  }
  if (failure) throw failure;
 }
 async function start(stream, options) {
  try {
   epoch += 1;
   await stopRecorder();
   const saved = await loadSession().catch(() => null);
   if (saved && saved.id && saved.ended !== true) await saveSession(saved, {current: false});
   const params = pageParams();
   const next = {
    id: (typeof uid === 'function' ? uid() : crypto.randomUUID()),
    mode: configuredMode(params),
    startedAt: new Date().toISOString(),
    nextSequence: 1,
    ending: false,
    ended: false,
    oversized: false,
    silent: !!(options && options.silent),
    sliceMs: configuredSliceMs(params),
    recording: true,
    failed: false,
    pending: 0,
    uploaded: 0,
   };
   await remember(next);
   session.recording = true;
   await refreshHeld();
   void ensureRecording(session).catch(() => {});
   const askedForSound = !next.silent;
   beginRecorder(stream);
   if (session && session.silent && askedForSound) {
    void remember(session);
    emit();
   }
   void resumeLinks().catch(error => {
    if (session) session.detail = error && error.message || '';
    emit();
   });
   void settleOpen().then(() => resumeLinks()).catch(error => {
    if (session) session.detail = error && error.message || '';
    emit();
    scheduleRetry();
   });
  } catch (error) { fail(error); }
 }
 function pause() {
  if (!session) return Promise.resolve();
  session.recording = false;
  emit();
  return stopRecorder().catch(error => fail(error));
 }
 const linkHold = new Map();
 function holdBatchUntilSaved(batchId) {
  if (batchId) linkHold.set(batchId, 'awaiting');
 }
 function noteBatchReady(batchId) {
  if (batchId) linkHold.delete(batchId);
 }
 function scheduleRetry() {
  if (session && (session.terminal || session.ended)) return;
  clearTimeout(retryTimer);
  retryTimer = setTimeout(() => {
   if (session && (session.terminal || session.ended)) return;
   const job = session && session.recording && session.ending !== true ? settleOpen() : finish();
   Promise.resolve(job).then(async () => {
    if (session && (session.terminal || session.ended)) return;
    if (await resumeLinks()) scheduleRetry();
   }, async error => {
    if (session && (session.terminal || session.ended)) return;
    if (session) session.detail = error && error.message || '';
    emit();
    await resumeLinks().catch(() => {});
    if (session && (session.terminal || session.ended)) return;
    scheduleRetry();
   });
  }, 3000);
 }
 function scheduleFinishRetry() {
  finishTries += 1;
  if (finishTries > FINISH_RETRY_LIMIT) {
   retryQueued = false;
   if (session && !session.terminal) {
    session.terminal = true;
    session.detail = '结束重试已达到上限，请再次点击结束';
    emit();
   }
   return;
  }
  clearTimeout(retryTimer);
  retryQueued = true;
  retryTimer = setTimeout(() => {
   retryQueued = false;
   Promise.resolve(finish()).then(async () => {
    if (session && (session.terminal || session.ended)) return;
    const again = await resumeLinks().catch(() => false);
    if (again) scheduleFinishRetry();
   });
  }, finishRetryDelay(finishTries));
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
    if (saved && saved.id && saved.ended !== true) {
     session = Object.assign({pending: 0, uploaded: 0, recording: false, oversized: saved.oversized === true}, saved);
    }
   }
   if (session && session.id && session.ended !== true) {
    session.ending = true;
    session.recording = false;
    await remember(session);
    await stopRecorder();
   }
   await settleOpen();
   if (session && (session.ended || session.terminal)) {
    finishTries = 0;
    retryQueued = false;
    clearTimeout(retryTimer);
   }
   emit();
   return session && session.ended !== true ? (session.pending || 1) : 0;
  } catch (error) {
   if (session) session.detail = error.message;
   emit();
   if (!(session && session.terminal)) scheduleFinishRetry();
   return session && session.pending || 1;
  }
 }
 function currentId() {
  return session && session.id || '';
 }
 function audible() {
  return !!(session && session.recording && session.silent !== true && session.failed !== true);
 }
 function currentStartedAt() {
  return session && session.startedAt || '';
 }
 function captureOffset(startedAt, atMs) {
  const start = Date.parse(startedAt);
  if (!Number.isFinite(start) || !Number.isFinite(atMs)) return null;
  return Math.max(0, Math.round((atMs - start) / 10) / 100);
 }
 function captureRecords(photos, recordingId) {
  if (!Array.isArray(photos) || !recordingId) return [];
  const seen = new Set();
  const records = [];
  for (const photo of photos) {
   if (!photo || !photo.id || photo.liveRecording !== recordingId || typeof photo.liveOffset !== 'number' || photo.liveOffset < 0) continue;
   if (seen.has(photo.id)) continue;
   seen.add(photo.id);
   records.push({
    photo_id: photo.id,
    offset_seconds: photo.liveOffset,
    item_index: Number.isInteger(photo.liveItem) && photo.liveItem > 0 ? photo.liveItem : 1,
    label: typeof photo.liveLabel === 'string' ? photo.liveLabel : '',
   });
  }
  return records;
 }
 function backfillStatus(backfill) {
  const status = backfill && backfill.status || '';
  if (status === 'queued' || status === 'retrying') return '录像整理排队中';
  if (status === 'running') return '录像整理处理中';
  if (status === 'ready') return '录像整理完成，补出 ' + (Number(backfill.found) || 0) + ' 件';
  if (status === 'failed') return backfill.error ? '录像整理失败：' + backfill.error : '录像整理失败';
  return '';
 }
 function captureKey(sessionId, draftKey) {
  return 'capture:' + sessionId + ':' + draftKey;
 }
 function linkKey(sessionId, batchId) {
  return 'link:' + sessionId + ':' + batchId;
 }
 async function rememberCapture(record) {
  if (!record || !record.sessionId || !record.draftKey) return;
  const key = captureKey(record.sessionId, record.draftKey);
  const existing = await transact('meta', 'readonly', store => store.get(key));
  const next = {
   kind: 'capture',
   sessionId: record.sessionId,
   draftKey: record.draftKey,
   offset: record.offset != null ? record.offset : existing && existing.offset,
   itemIndex: record.itemIndex != null ? record.itemIndex : existing && existing.itemIndex,
   label: record.label != null ? record.label : (existing && existing.label) || '',
   photoId: record.photoId || (existing && existing.photoId) || '',
   batchId: record.batchId || (existing && existing.batchId) || '',
  };
  await transact('meta', 'readwrite', store => store.put(next, key));
 }
 async function notePendingLink(sessionId, batchId) {
  if (!sessionId || !batchId) return;
  const key = linkKey(sessionId, batchId);
  const existing = await transact('meta', 'readonly', store => store.get(key));
  if (existing && existing.linked === true) return;
  await transact('meta', 'readwrite', store => store.put({kind: 'link', sessionId, batchId, linked: false}, key));
 }
 async function forgetPendingLink(sessionId, batchId) {
  if (!sessionId || !batchId) return;
  const key = linkKey(sessionId, batchId);
  const existing = await transact('meta', 'readonly', store => store.get(key));
  if (!existing || existing.linked === true) return;
  await transact('meta', 'readwrite', store => store.delete(key));
 }
 async function releaseFailedBatch(sessionId, batchId) {
  if (!sessionId || !batchId) return;
  const existing = await transact('meta', 'readonly', store => store.get(linkKey(sessionId, batchId)));
  // A finished link row is already gone. Leave captures that belong to a later attempt alone.
  if (!existing || existing.linked === true) return;
  await forgetPendingLink(sessionId, batchId);
  const rows = await listMeta('capture:' + sessionId + ':');
  for (const row of rows) {
   if (!row || row.batchId !== batchId) continue;
   await transact('meta', 'readwrite', store => store.put(Object.assign({}, row, {batchId: ''}), captureKey(row.sessionId, row.draftKey)));
  }
 }
 async function markLinkDone(sessionId, batchId) {
  if (!sessionId || !batchId) return;
  await dropLink(sessionId, batchId);
 }
 async function resumeLinks() {
  const pending = (await listMeta('link:')).filter(row => row && row.kind === 'link' && row.linked !== true && row.sessionId && row.batchId);
  let remaining = false;
  let waiting = false;
  let abandoned = false;
  for (const link of pending) {
   if (linkHold.get(link.batchId)) { waiting = true; continue; }
   const captures = await listMeta('capture:' + link.sessionId + ':');
   const assigned = captures.filter(row => row && row.batchId === link.batchId);
   const source = assigned.length ? assigned : captures.filter(row => row && !row.batchId);
   if (source.some(row => !row.photoId)) { remaining = true; continue; }
   const owner = await transact('meta', 'readonly', store => store.get('session:' + link.sessionId));
   const ready = source.filter(row => row.photoId && typeof row.offset === 'number' && row.offset >= 0);
   const seenPhotos = new Set();
   const payload = [];
   for (const row of ready) {
    if (seenPhotos.has(row.photoId)) continue;
    seenPhotos.add(row.photoId);
    payload.push({
     photo_id: row.photoId,
     offset_seconds: row.offset,
     item_index: Number.isInteger(row.itemIndex) && row.itemIndex > 0 ? row.itemIndex : 1,
     label: typeof row.label === 'string' ? row.label : '',
    });
   }
   try {
    if (owner && owner.startedAt) await ensureRecording(owner);
    const body = {batch_id: link.batchId};
    if (payload.length) body.captures = payload;
    await api('/api/live/recordings/' + link.sessionId + '/batch', {method: 'POST', body, background: true});
    await markLinkDone(link.sessionId, link.batchId);
   } catch (error) {
    if (error && (error.status === 404 || error.code === 'not_found')) {
     await dropLink(link.sessionId, link.batchId);
     abandoned = true;
     if (session && session.id === link.sessionId) {
      session.linkNotice = '批次已经不在，不再重试关联';
      emit();
     }
     continue;
    }
    remaining = true;
    if (session && session.id === link.sessionId) session.detail = error && error.message || '';
    emit();
   }
  }
  if (pending.length && !remaining && !waiting && !abandoned && typeof window !== 'undefined' && typeof window.clearLiveLinkFailure === 'function') {
   window.clearLiveLinkFailure();
  }
  return remaining;
 }
 async function linkBatch(batchId, captures, recordingId) {
  const id = recordingId || (session && session.id) || '';
  if (!batchId || !id) return null;
  const body = {batch_id: batchId};
  if (Array.isArray(captures) && captures.length) body.captures = captures;
  try {
   if (session && session.id === id) await ensureRecording(session);
   return await api('/api/live/recordings/' + id + '/batch', {method: 'POST', body, background: true});
  }
  catch (error) { if (session && session.id === id) session.detail = error.message; emit(); return null; }
 }
 async function armFinish() {
  finishTries = 0;
  retryQueued = false;
  clearTimeout(retryTimer);
  if (session && session.id && session.ended !== true) {
   session.terminal = false;
   session.detail = '';
   session.ending = true;
   session.recording = false;
   await remember(session);
   await stopRecorder();
   emit();
  }
  void finish();
 }
 function resume() {
  const seen = epoch;
  return loadSession().then(async saved => {
   if (seen !== epoch) return settleOpen();
   if (saved && saved.id && (!session || session.id === saved.id)) {
    const leftover = saved.ended === true ? await listSegments(saved.id) : [];
    const files = oversizedFiles(leftover);
    if (saved.ended !== true || leftover.length) {
     session = Object.assign({
      pending: leftover.length, uploaded: 0, recording: false, oversized: saved.oversized === true,
      sliceMs: configuredSliceMs(pageParams()),
      terminal: saved.terminal === true,
      detail: saved.detail || '',
      oversizedExports: files,
     }, saved);
     if (typeof window !== 'undefined') window.__liveRecordingId = saved.id;
     if (leftover.length) emit();
    }
   }
   await resumeLinks();
   const settled = await settleOpen();
   if (session && session.id && (session.ended === true || session.terminal === true)) await releaseSessionMeta(session.id);
   await refreshHeld();
   return settled;
  }).catch(error => {
   if (session) session.detail = error && error.message || '';
   emit();
   scheduleRetry();
  });
 }

 return {
  SLICE_MODE, SLICE_MS, BITS_PER_SECOND, BACKLOG_SEGMENTS, MAX_SEGMENT_BYTES, END_TIMEOUT_MS, FINISH_RETRY_LIMIT, CLOSED_RECORDING, DELETED_RECORDING, configuredMode, configuredSliceMs,
  recordStatus, backlogSeconds, finishRetryDelay, unrecoverableMissing, recordingGone, takeSequence, resumePlan, segmentTooLarge, handoff, pendingSessions, chunkPlan, pickMime, missingSequences,
  bindStatus, start, pause, armFinish, finish, linkBatch, resume, pendingCount, listHeldOversized, releaseOversized, discardOversized: releaseOversized,
  rememberCapture, notePendingLink, forgetPendingLink, releaseFailedBatch, holdBatchUntilSaved, noteBatchReady, markLinkDone, resumeLinks, settleSessionMeta: releaseSessionMeta,
  currentId, audible, currentStartedAt, captureOffset, captureRecords, backfillStatus,
 };
})();
if (typeof module !== 'undefined') module.exports = LiveRecorder;
