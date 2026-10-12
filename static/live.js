'use strict';
const LIVE_SAMPLE_MS = (() => {
 const value = Number(new URLSearchParams(location.search).get('liveSample'));
 return value >= 200 && value <= 10000 ? value : 3000;
})();
let liveToken = 0, liveTimer = 0, liveHinting = false, liveGroups = [], liveURLs = [], livePendingStills = 0, liveStillEpoch = 0;
let liveClosing = false, liveDraftQueue = Promise.resolve();
let liveLastSpoken = '', liveHint = {name: '', model_visible: false, missing_evidence: '', action: '', seen: ''};
let liveItemSeq = 1, liveFalseStreak = 0, liveCaptureTicket = 0;
let liveMemory = LiveLogic.emptyMemory(), liveMemoryEpoch = 0, liveCapture = LiveLogic.emptyCapture(1), liveFlashTimer = 0;
const liveVideo = () => $('live-video');

function liveLog(kind, fields) {
 try {
  if (typeof ClientLog === 'undefined') return;
  const recording = typeof LiveRecorder !== 'undefined' && LiveRecorder.currentId ? LiveRecorder.currentId() : '';
  ClientLog.record(kind, Object.assign({recording_id: recording}, fields || {}));
 } catch { /* A log failure must not leave the finish button disabled. */ }
}

function livePhotos() { return liveGroups.flatMap(group => group.photos); }
function liveStillRoom() { return LiveLogic.canTakeStill(livePhotos().length + livePendingStills, BATCH_PHOTO_LIMIT); }
const LIVE_NEED_LOCATION = '这一批已经满了，请选择存放位置，选好后会自动继续拍';
function liveFullMessage() {
 if (!$('live-location').value && livePhotos().length >= BATCH_PHOTO_LIMIT) return LIVE_NEED_LOCATION;
 return LiveLogic.FULL_BATCH;
}
function showLiveRotateRetry(visible) {
 const button = $('live-rotate-retry');
 if (button) button.classList.toggle('hidden', !visible);
}
function liveDraftKey(photo) {
 if (!photo.draftKey) photo.draftKey = 'batch-photo:' + uid();
 return photo.draftKey;
}
function enqueueLiveDraft(task) {
 const run = liveDraftQueue.then(task, task);
 liveDraftQueue = run.then(() => {}, () => {});
 return run;
}
async function settleLiveDraft() {
 liveStillEpoch++;
 liveClosing = true;
 await liveDraftQueue;
}
function releaseLiveDraft() { liveClosing = false; }
function liveForeignDraft() { return batchUpload.photos.some(photo => photo.source !== 'live'); }

function requestLiveCamera() {
 const ideal = {facingMode: {ideal: 'environment'}, width: {ideal: 1280}, height: {ideal: 720}};
 const withSound = stream => ({stream, silent: false});
 const withoutSound = stream => ({stream, silent: true});
 // The first call stays in the click turn. Later attempts only run if that one fails.
 return navigator.mediaDevices.getUserMedia({video: ideal, audio: true}).then(withSound)
  .catch(() => navigator.mediaDevices.getUserMedia({video: true, audio: true}).then(withSound))
  .catch(() => navigator.mediaDevices.getUserMedia({video: ideal, audio: false}).then(withoutSound))
  .catch(() => navigator.mediaDevices.getUserMedia({video: true, audio: false}).then(withoutSound));
}

function fillLiveLocation() {
 const selected = $('live-location').value || batchUpload.location_id || $('batch-location').value || '';
 $('live-location').innerHTML = locationOptions('选择存放位置', {activeOnly: true, selected});
 if (selected) $('live-location').value = selected;
 enhanceLocationSelect('live-location');
}

function renderLiveGroups() {
 liveURLs.forEach(url => URL.revokeObjectURL(url));
 liveURLs = [];
 $('live-groups').innerHTML = liveGroups.map(group => `<section class="live-group"><h3>${escapeHTML(group.label || group.key)}</h3><div class="live-film">${group.photos.map((photo, index) => {
  const src = URL.createObjectURL(photoBlob(photo));
  liveURLs.push(src);
  return `<figure><img src="${src}" alt="${escapeHTML(group.label || '抓拍')}"><button type="button" data-live-group="${escapeHTML(group.key)}" data-live-index="${index}" aria-label="删除这张抓拍">×</button></figure>`;
 }).join('')}</div></section>`).join('');
 document.querySelectorAll('[data-live-index]').forEach(button => button.onclick = () => removeLivePhoto(button.dataset.liveGroup, Number(button.dataset.liveIndex)));
 $('live-shutter').disabled = !liveStillRoom();
 updateLiveCount();
}

function renderLiveMatches(matches) {
 $('live-matches').innerHTML = (matches || []).slice(0, 3).map(match => `<div class="live-match">${match.thumbnail ? `<img src="${escapeHTML(match.thumbnail)}" alt="">` : ''}<span><b>${escapeHTML(match.name)}</b><small>${escapeHTML(match.location || '')}</small></span></div>`).join('');
}

async function removeLivePhoto(key, index) {
 if (liveClosing) return;
 const group = liveGroups.find(item => item.key === key);
 const photo = group && group.photos[index];
 if (!photo) return;
 const draftKey = liveDraftKey(photo);
 await enqueueLiveDraft(async () => {
  const current = liveGroups.find(item => item.key === key);
  const photoIndex = current ? current.photos.findIndex(item => item.draftKey === draftKey) : -1;
  if (photoIndex < 0) return;
  const drop = LiveLogic.dropPhoto(liveGroups, key, photoIndex);
  try {
   await stageLivePhotos(drop.groups.flatMap(item => item.photos), $('live-location').value);
   liveGroups = drop.groups;
  } catch (error) {
   if (!batchUpload.photos.some(item => item.draftKey === draftKey)) {
    const photos = batchUpload.photos.slice();
    const at = livePhotos().findIndex(item => item.draftKey === draftKey);
    photos.splice(at < 0 ? photos.length : at, 0, photo);
    batchUpload.photos = photos;
   }
   $('live-status').textContent = error.message;
  }
  renderLiveGroups();
  if (livePhotos().length < BATCH_PHOTO_LIMIT) showLiveRotateRetry(false);
 });
}

function grabLiveFrame(maxEdge, quality) {
 const video = liveVideo();
 const width = video.videoWidth, height = video.videoHeight;
 if (!width || !height) return Promise.resolve(null);
 const scale = maxEdge ? Math.min(1, maxEdge / Math.max(width, height)) : 1;
 const canvas = $('live-canvas');
 canvas.width = Math.max(1, Math.round(width * scale));
 canvas.height = Math.max(1, Math.round(height * scale));
 canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
 return new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', quality));
}

async function rememberLiveStill(hint, shot) {
 let settled = false;
 const settle = commit => {
  if (settled) return;
  settled = true;
  if (commit) { if (shot && shot.commit) shot.commit(); }
  else if (shot && shot.rollback) shot.rollback();
 };
 if (liveClosing) { settle(false); return; }
 if (!liveStillRoom()) {
  if (!liveRotating) $('live-status').textContent = liveFullMessage();
  $('live-shutter').disabled = true;
  settle(false);
  return;
 }
 livePendingStills++;
 const epoch = liveStillEpoch;
 $('live-shutter').disabled = !liveStillRoom();
 try {
  const blob = await grabLiveFrame(null, 0.92);
  if (!blob || liveClosing || epoch !== liveStillEpoch) { settle(false); return; }
  const photo = await snapshotBatchPhoto(new File([blob], 'live.jpg', {type: 'image/jpeg'}));
  if (liveClosing || epoch !== liveStillEpoch) { settle(false); return; }
  photo.source = 'live';
  const itemId = shot && shot.itemId != null ? shot.itemId : liveItemSeq;
  const hinted = hint && typeof hint.name === 'string' ? hint.name : '';
  const label = shot && shot.label != null ? shot.label : (hinted || liveMemory.name || '');
  const note = shot && shot.note != null ? shot.note : LiveLogic.itemNote(label, liveMemory.seen);
  photo.liveGroup = String(itemId);
  photo.liveLabel = label;
  photo.liveNote = note;
  photo.liveItem = Number(itemId) || liveItemSeq;
  if (typeof LiveRecorder !== 'undefined' && LiveRecorder.currentId) photo.liveRecording = LiveRecorder.currentId();
  if (typeof LiveRecorder !== 'undefined' && LiveRecorder.captureOffset) {
   const offset = LiveRecorder.captureOffset(LiveRecorder.currentStartedAt(), Date.now());
   if (offset != null) photo.liveOffset = offset;
  }
  liveDraftKey(photo);
  let saved = false;
  await enqueueLiveDraft(async () => {
   if (!LiveLogic.canTakeStill(livePhotos().length, BATCH_PHOTO_LIMIT)) {
    $('live-status').textContent = liveFullMessage();
    $('live-shutter').disabled = true;
    return;
   }
   try { await stageLivePhotos(livePhotos().concat([photo]), $('live-location').value); }
   catch (error) {
    batchUpload.photos = batchUpload.photos.filter(item => item.draftKey !== photo.draftKey);
    $('live-status').textContent = error.message;
    return;
   }
   let group = liveGroups.find(item => item.key === photo.liveGroup);
   if (!group) liveGroups.push(group = {key: photo.liveGroup, label: photo.liveLabel || photo.liveGroup, photos: []});
   else if (photo.liveLabel) group.label = LiveLogic.preferName(group.label, photo.liveLabel);
   group.photos.push(photo);
   if (typeof LiveRecorder !== 'undefined' && LiveRecorder.rememberCapture && photo.liveRecording) {
    await LiveRecorder.rememberCapture({
     sessionId: photo.liveRecording, draftKey: photo.draftKey, offset: photo.liveOffset,
     itemIndex: photo.liveItem, label: photo.liveLabel,
    });
   }
   saved = true;
   renderLiveGroups();
   liveLog('live.capture', {name: label});
   const itemNumber = liveGroups.findIndex(item => item.key === photo.liveGroup) + 1;
   const feedback = LiveLogic.captureFeedback(itemNumber, livePhotos().length);
   $('live-status').textContent = feedback;
   flashLiveCapture(feedback);
   updateLiveCount();
  });
  if (saved && livePhotos().length >= BATCH_PHOTO_LIMIT) await rotateLiveBatch();
  settle(saved);
 } catch (error) {
  settle(false);
  const status = $('live-status');
  if (status) status.textContent = error && error.message || '这一张没有拍下';
 } finally {
  livePendingStills--;
  $('live-shutter').disabled = !liveStillRoom();
 }
}

function liveAudible() {
 return typeof LiveRecorder !== 'undefined' && typeof LiveRecorder.audible === 'function' && LiveRecorder.audible() === true;
}
function showSpeechHeld() {
 const box = $('live-speech');
 if (box) box.checked = false;
 const note = $('live-speech-note');
 if (!note) return;
 note.textContent = LiveLogic.SPEECH_HELD;
 if (note.classList) note.classList.remove('hidden');
}
function showLiveHint(hint, capture) {
 liveHint = hint;
 $('live-overlay').textContent = LiveLogic.overlayText(hint);
 renderLiveMatches(hint.possible_matches);
 const audible = liveAudible();
 if (audible && $('live-speech').checked) showSpeechHeld();
 const spoken = LiveLogic.speechText(hint);
 if (LiveLogic.shouldSpeak($('live-speech').checked, liveLastSpoken, spoken, audible) && window.speechSynthesis) {
  liveLastSpoken = spoken;
  speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(spoken);
  utterance.lang = 'zh-CN';
  speechSynthesis.speak(utterance);
 }
 if (capture === false) { updateLiveCount(); return; }
 const plan = LiveLogic.planAutoCapture(liveCapture, hint);
 updateLiveCount();
 if (!plan.capture) { liveCapture = plan.session; return; }
 if (!liveStillRoom()) {
  if (!liveRotating) $('live-status').textContent = liveFullMessage();
  $('live-shutter').disabled = true;
  return;
 }
 const previous = liveCapture;
 const ticket = ++liveCaptureTicket;
 liveCapture = plan.session;
 const label = (hint && hint.name) || liveMemory.name || '';
 const note = LiveLogic.itemNote(label, liveMemory.seen);
 return rememberLiveStill(hint, {
  itemId: liveItemSeq,
  label,
  note,
  commit() { if (ticket === liveCaptureTicket) liveCapture = plan.committed; },
  rollback() { if (ticket === liveCaptureTicket) liveCapture = previous; },
 });
}

function updateLiveCount() {
 const node = $('live-count');
 if (node) node.textContent = LiveLogic.captureSummary(liveGroups.length, livePhotos().length);
}

function flashLiveCapture(feedback) {
 const node = $('live-flash');
 if (!node) return;
 node.textContent = feedback;
 node.classList.remove('show');
 void node.offsetWidth;
 node.classList.add('show');
 clearTimeout(liveFlashTimer);
 liveFlashTimer = setTimeout(() => node.classList.remove('show'), 700);
 try { if (navigator.vibrate) navigator.vibrate(40); } catch (error) {}
}

function scheduleLiveSample(delay = LIVE_SAMPLE_MS) {
 clearTimeout(liveTimer);
 liveTimer = setTimeout(sampleLiveFrame, delay);
}

function liveFrameCurrent(token) {
 const video = liveVideo();
 return LiveLogic.acceptHint(token, liveToken, $('view-live').classList.contains('hidden'), !!(video && video.srcObject));
}

async function sampleLiveFrame() {
 if (liveFinishNotice) return;
 const token = liveToken;
 const video = liveVideo();
 if (!liveFrameCurrent(token)) return;
 if (!liveHinting && video.videoWidth) {
  liveHinting = true;
  try {
   const blob = await grabLiveFrame(480, 0.7);
   if (blob && liveFrameCurrent(token)) {
    const epoch = liveMemoryEpoch;
    const form = new FormData();
    form.append('frame', blob, 'frame.jpg');
    const context = LiveLogic.contextText(liveMemory);
    if (context) form.append('context', context);
    const recordingId = typeof LiveRecorder !== 'undefined' && LiveRecorder.currentId ? LiveRecorder.currentId() : '';
    if (recordingId) form.append('recording_id', recordingId);
    const hint = await api('/api/live/hints', {method: 'POST', body: form, timeout: 10000, background: true});
    if (!liveFinishNotice && liveFrameCurrent(token) && epoch === liveMemoryEpoch) applyLiveHint(hint, !!context);
   }
  } catch (error) {
   if (!liveFinishNotice && liveFrameCurrent(token)) $('live-status').textContent = error.message || '这一帧已跳过';
   liveLog('live.error', {message: error && error.message || ''});
  } finally { liveHinting = false; }
 }
 if (!liveFinishNotice && liveFrameCurrent(token)) scheduleLiveSample();
}

function downloadOversized(files) {
 let saved = false;
 for (const file of files || []) {
  if (!file || !file.blob || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') continue;
  const url = URL.createObjectURL(file.blob);
  const link = document.createElement('a');
  link.href = url;
  const extension = String(file.type || '').includes('mp4') ? 'mp4' : 'webm';
  link.download = 'live-segment-' + file.sequence + '.' + extension;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  saved = true;
 }
 return saved;
}
function offerHeldOversized(groups) {
 if (typeof document === 'undefined' || typeof document.getElementById !== 'function' || typeof document.createElement !== 'function') return;
 let box = document.getElementById('live-held-oversized');
 const files = [];
 for (const group of groups || []) {
  for (const file of group && group.files || []) files.push(Object.assign({sessionId: group.sessionId}, file));
 }
 if (!files.length) {
  if (box) box.remove();
  return;
 }
 if (!box) {
  box = document.createElement('div');
  box.id = 'live-held-oversized';
  const status = $('live-record-status');
  if (status && status.parentNode) status.parentNode.insertBefore(box, status.nextSibling);
  else if (document.body) document.body.appendChild(box);
 }
 box.replaceChildren();
 const ids = [...new Set(files.map(file => file.sessionId).filter(Boolean))];
 const exportButton = document.createElement('button');
 exportButton.type = 'button';
 exportButton.className = 'secondary';
 exportButton.id = 'live-export-held';
 exportButton.textContent = '导出较早的超限片段';
 exportButton.onclick = () => {
  if (!downloadOversized(files)) return;
  for (const id of ids) void LiveRecorder.releaseOversized(id);
 };
 const discardButton = document.createElement('button');
 discardButton.type = 'button';
 discardButton.className = 'secondary';
 discardButton.id = 'live-discard-held';
 discardButton.textContent = '丢弃较早的超限片段';
 discardButton.onclick = () => {
  for (const id of ids) void LiveRecorder.discardOversized(id);
 };
 box.append(exportButton, discardButton);
}
function offerOversizedExports(files) {
 if (typeof document === 'undefined' || typeof document.getElementById !== 'function' || typeof document.createElement !== 'function') return;
 let button = document.getElementById('live-export-oversized');
 if (!files || !files.length) {
  if (button && button.classList) button.classList.add('hidden');
  return;
 }
 if (!button) {
  button = document.createElement('button');
  button.id = 'live-export-oversized';
  button.type = 'button';
  button.className = 'secondary';
  button.textContent = '导出超限片段';
  const status = $('live-record-status');
  if (status && status.parentNode) status.parentNode.insertBefore(button, status.nextSibling);
 }
 if (button.classList) button.classList.remove('hidden');
  button.onclick = () => {
  if (!downloadOversized(files)) return;
  if (typeof LiveRecorder.releaseOversized === 'function') void LiveRecorder.releaseOversized();
 };
}
function renderRecordStatus(state) {
 if (typeof LiveRecorder === 'undefined') return;
 const text = LiveRecorder.recordStatus(state || {});
 const node = $('live-record-status');
 if (node) node.textContent = text;
 const held = state && state.heldOversized || [];
 const currentHeld = !!(state && held.some(group => group.sessionId === state.id));
 offerOversizedExports(currentHeld ? [] : state && state.oversizedExports);
 offerHeldOversized(held);
 const backfill = $('live-backfill');
 if (backfill && state && state.ending && (state.pending || 0) > 0) backfill.textContent = text;
 if (state && state.ended && state.id && !(state.pending > 0)) pollLiveBackfill(state.id);
}
function releaseLiveStream() {
 const video = liveVideo();
 const stream = video && video.srcObject;
 if (stream) stream.getTracks().forEach(track => track.stop());
 if (video) video.srcObject = null;
}

function stopLiveCapture() {
 liveToken++;
 liveStillEpoch++;
 clearTimeout(liveTimer);
 liveTimer = 0;
 if (typeof LiveRecorder !== 'undefined') LiveRecorder.pause();
 releaseLiveStream();
}

async function restoreLiveGroups() {
 await restoreBatchUpload();
 liveGroups = [];
 for (const photo of batchUpload.photos) {
  if (photo.source !== 'live') continue;
  let group = liveGroups.find(item => item.key === photo.liveGroup);
  if (!group) liveGroups.push(group = {key: photo.liveGroup, label: photo.liveLabel || photo.liveGroup, photos: []});
  group.photos.push(photo);
 }
 renderLiveGroups();
}

function beginItem(seq) {
 liveCaptureTicket++;
 liveItemSeq = seq;
 liveMemory = LiveLogic.emptyMemory();
 liveCapture = LiveLogic.emptyCapture(seq);
 liveFalseStreak = 0;
}

function resetLiveViewState() {
 const nextId = liveGroups.reduce((max, group) => Math.max(max, Number(group.key) || 0), 0) + 1;
 beginItem(nextId);
}

function liveGroupKeys() {
 return liveGroups.map(group => group.key);
}

function liveItemRecord() {
 const state = liveSessionState();
 state.context = LiveLogic.contextText(liveMemory);
 state.labels = liveGroups.map(group => group.label).join(',');
 state.notes = liveGroups.flatMap(group => group.photos.map(photo => photo.liveNote)).join('|');
 return state;
}

function liveSessionState() {
 return {
  itemSeq: liveItemSeq,
  shots: liveCapture.shots,
  pending: liveCapture.pending === true,
  seen: liveCapture.seen.slice(),
  name: liveMemory.name,
  memorySeen: liveMemory.seen.slice(),
  retakeStreak: liveMemory.retakeStreak,
  falseStreak: liveFalseStreak,
 };
}

function syncLiveItemLabel() {
 const group = liveGroups.find(item => item.key === String(liveItemSeq));
 if (!group) return;
 const label = liveMemory.name || '';
 if (label) group.label = LiveLogic.preferName(group.label, label);
 renderLiveGroups();
}

function applyLiveHint(hint, hadContext) {
 const decision = LiveLogic.noteSameItem(liveFalseStreak, hint, hadContext === true);
 if (decision.switchItem) {
  liveLog('live.switch', {name: hint && hint.name || ''});
  beginItem(liveItemSeq + 1);
  const applied = LiveLogic.absorbMemory(liveMemory, hint);
  liveMemory = applied.memory;
  syncLiveItemLabel();
  return showLiveHint(applied.hint);
 }
 liveFalseStreak = decision.falseStreak;
 // One false frame is not a switch yet. Show it, and keep the current item's memory for the next request.
 if (liveFalseStreak > 0) return showLiveHint(hint, false);
 const applied = LiveLogic.absorbMemory(liveMemory, hint);
 liveMemory = applied.memory;
 syncLiveItemLabel();
 return showLiveHint(applied.hint);
}

function resetLiveItem() {
 liveLog('live.next', {});
 liveMemoryEpoch++;
 beginItem(liveItemSeq + 1);
 liveHint = {name: '', model_visible: false, missing_evidence: '', action: '', seen: '', same_item: false};
 $('live-overlay').textContent = '下一件：把物品拿到画面中央';
}

let liveFinishNotice = false;
function setLiveFinishNotice(value) {
 liveFinishNotice = value === true;
 if (typeof window !== 'undefined') window.__liveFinishNotice = liveFinishNotice;
}
setLiveFinishNotice(false);

async function openLiveCapture() {
 setLiveFinishNotice(false);
 liveMemoryEpoch++;
 const current = ++liveToken;
 clearTimeout(liveTimer);
 releaseLiveStream();
 const params = new URLSearchParams(location.search);
 if (params.get('liveSpeech') === '1') $('live-speech').checked = true;
 $('live-status').textContent = '正在打开摄像头…';
 // Start the permission request in the click turn. iOS drops it after an await.
 const streamPromise = requestLiveCamera();
 await restoreLiveGroups();
 resetLiveViewState();
 fillLiveLocation();
 if (liveForeignDraft()) $('live-status').textContent = '收集页还有未提交的照片。边拍边录不会覆盖它们；请先保存或清空。';
 let opened;
 try { opened = await streamPromise; }
 catch { if (current === liveToken) $('live-status').textContent = '无法打开摄像头。请允许使用摄像头后重试。'; return; }
 const stream = opened.stream;
 if (current !== liveToken || $('view-live').classList.contains('hidden')) {
  stream.getTracks().forEach(track => track.stop());
  return;
 }
 const video = liveVideo();
 video.srcObject = stream;
 await video.play().catch(() => {});
 if (!$('live-status').textContent.startsWith('收集页')) $('live-status').textContent = '把物品拿到画面中央。认出一件就会自动抓一张，看到另一面再补一张。';
 if (opened.silent && !$('live-status').textContent.includes('没有录到声音')) $('live-status').textContent = '没有录到声音。' + $('live-status').textContent;
 // Keep prompts off while the microphone is open. The server has no field for "this interval is the app speaking",
 // and this client cannot change that contract. A silent recording can still speak.
 if (!opened.silent && $('live-speech') && $('live-speech').checked) showSpeechHeld();
 scheduleLiveSample(Math.min(LIVE_SAMPLE_MS, 400));
 if (typeof LiveRecorder !== 'undefined') LiveRecorder.start(stream, {silent: opened.silent});
}

$('open-live').onclick = () => switchView('live');
$('live-shutter').onclick = () => Promise.resolve(rememberLiveStill(liveHint)).catch(error => {
 const status = $('live-status');
 if (status) status.textContent = error && error.message || '这一张没有拍下';
});
$('live-next').onclick = () => resetLiveItem();
$('live-close').onclick = () => switchView('collect');
$('live-location').onchange = async () => {
 if (liveClosing || !livePhotos().length || liveForeignDraft()) return;
 const locationId = $('live-location').value;
 try { await enqueueLiveDraft(() => stageLivePhotos(livePhotos(), locationId)); }
 catch (error) { $('live-status').textContent = error.message; return; }
 if (livePhotos().length >= BATCH_PHOTO_LIMIT) await rotateLiveBatch();
};
let liveRotating = false;
async function noteLivePhotoId(photo) {
 if (!photo || !photo.id || typeof LiveRecorder === 'undefined' || !LiveRecorder.rememberCapture) return;
 const sessionId = photo.liveRecording || LiveRecorder.currentId();
 if (!sessionId || !photo.draftKey) return;
 await LiveRecorder.rememberCapture({
  sessionId, draftKey: photo.draftKey, offset: photo.liveOffset, itemIndex: photo.liveItem,
  label: photo.liveLabel, photoId: photo.id,
 });
}
function clearLiveLinkFailure() {
 const status = $('live-status');
 if (status && String(status.textContent).includes('录像关联未完成')) status.textContent = '录像已关联';
 const backfill = $('live-backfill');
 if (backfill && String(backfill.textContent).includes('录像关联未完成')) backfill.textContent = '';
}
if (typeof window !== 'undefined') window.clearLiveLinkFailure = clearLiveLinkFailure;
function showLiveFlowMessage(message) {
 const status = $('live-status');
 if (status) status.textContent = message;
 const backfill = $('live-backfill');
 if (backfill) backfill.textContent = message;
}
function recordingGroups(photos) {
 const fallback = typeof LiveRecorder !== 'undefined' && LiveRecorder.currentId ? LiveRecorder.currentId() : '';
 const grouped = new Map();
 for (const photo of photos) {
  const sessionId = (photo && photo.liveRecording) || fallback;
  if (!sessionId) continue;
  if (!grouped.has(sessionId)) grouped.set(sessionId, []);
  grouped.get(sessionId).push(photo);
 }
 return [...grouped.entries()];
}
function dropSubmittedLivePhotos(photos) {
 const done = new Set(photos.map(photo => photo && photo.draftKey).filter(Boolean));
 liveGroups = liveGroups.map(group => ({
  key: group.key, label: group.label, photos: group.photos.filter(photo => !done.has(photo.draftKey)),
 })).filter(group => group.photos.length);
}
async function stagePendingLinks(groups, batchId) {
 if (typeof LiveRecorder === 'undefined' || !batchId) return;
 for (const [sessionId, group] of groups) {
  if (LiveRecorder.notePendingLink) await LiveRecorder.notePendingLink(sessionId, batchId);
  if (LiveRecorder.rememberCapture) {
   for (const photo of group) {
    if (!photo.draftKey) continue;
    await LiveRecorder.rememberCapture({
     sessionId, draftKey: photo.draftKey, offset: photo.liveOffset,
     itemIndex: photo.liveItem, label: photo.liveLabel, photoId: photo.id, batchId,
    });
   }
  }
 }
}
async function releaseBatch(groups, batchId) {
 if (typeof LiveRecorder === 'undefined' || !batchId) return;
 for (const [sessionId] of groups) {
  if (LiveRecorder.releaseFailedBatch) await LiveRecorder.releaseFailedBatch(sessionId, batchId);
  else if (LiveRecorder.forgetPendingLink) await LiveRecorder.forgetPendingLink(sessionId, batchId);
 }
 if (LiveRecorder.noteBatchReady) LiveRecorder.noteBatchReady(batchId);
}
async function abandonFailedBatch(groups, batchId) {
 await releaseBatch(groups, batchId);
}
async function commitLiveBatch(photos, options) {
 const stay = !!(options && options.stay);
 const locationId = $('live-location').value;
 const groups = recordingGroups(photos);
 const noteGroups = liveGroups.map(group => ({
  key: group.key, label: group.label, photos: group.photos.filter(photo => photos.includes(photo)),
 })).filter(group => group.photos.length);
 const note = typeof LiveLogic !== 'undefined' ? LiveLogic.batchText(noteGroups).note : undefined;
 const batchId = batchUpload.id;
 if (typeof LiveRecorder !== 'undefined' && LiveRecorder.holdBatchUntilSaved) LiveRecorder.holdBatchUntilSaved(batchId);
 await stagePendingLinks(groups, batchId);
 let saved;
 try { saved = await finishLiveBatch({locationId, stay, note}); }
 catch (error) {
  await abandonFailedBatch(groups, batchId);
  throw error;
 }
 if (!saved || !saved.id) {
  await abandonFailedBatch(groups, batchId);
  throw new Error('这一批没有保存，草稿已保留，请重试');
 }
 const savedId = saved.id;
 if (savedId !== batchId) {
  await releaseBatch(groups, batchId);
  await stagePendingLinks(groups, savedId);
 }
 if (typeof LiveRecorder !== 'undefined' && LiveRecorder.noteBatchReady) LiveRecorder.noteBatchReady(savedId);
 dropSubmittedLivePhotos(photos);
 renderLiveGroups();
 updateLiveCount();
 if (!groups.length || typeof LiveRecorder === 'undefined' || !LiveRecorder.linkBatch) return savedId;
 let failed = false;
 for (const [sessionId, group] of groups) {
  const captures = LiveRecorder.captureRecords ? LiveRecorder.captureRecords(group, sessionId) : [];
  const linked = await LiveRecorder.linkBatch(savedId, captures, sessionId);
  if (!linked) { failed = true; continue; }
  if (LiveRecorder.markLinkDone) await LiveRecorder.markLinkDone(sessionId, savedId);
 }
 if (LiveRecorder.settleSessionMeta) {
  for (const [sessionId] of groups) await LiveRecorder.settleSessionMeta(sessionId);
 }
 if (failed) throw new Error('录像关联未完成，刷新页面后会继续');
 return savedId;
}
let liveRotateTask = null;
let liveFinishing = false;
async function rotateLiveBatch() {
 if (liveRotating || liveClosing || liveFinishNotice) return liveRotateTask;
 if (livePhotos().length < BATCH_PHOTO_LIMIT || liveForeignDraft()) return;
 if (!$('live-location').value) {
  $('live-status').textContent = LIVE_NEED_LOCATION;
  return;
 }
 if (typeof finishLiveBatch !== 'function') return;
 liveRotating = true;
 showLiveRotateRetry(false);
 const finish = $('live-finish');
 if (finish) finish.disabled = true;
 const photos = livePhotos().slice();
 const run = (async () => {
  $('live-status').textContent = '这一批已满，正在提交并继续拍摄…';
  await commitLiveBatch(photos, {stay: true});
  dropSubmittedLivePhotos(photos);
  renderLiveGroups();
  updateLiveCount();
  $('live-status').textContent = '已开始新的一批，可以继续拍';
 })();
 liveRotateTask = run;
 try {
  await run;
 } catch (error) {
  const message = error && error.message || '这一批提交未完成，请保持页面打开后重试';
  $('live-status').textContent = message;
  showLiveRotateRetry(!message.includes('录像关联未完成'));
 } finally {
  liveRotating = false;
  liveRotateTask = null;
  if (finish && !liveFinishNotice && !liveFinishing) finish.disabled = false;
  $('live-shutter').disabled = !liveStillRoom();
 }
}
let liveBackfillTimer = 0;
async function pollLiveBackfill(recordingId) {
 clearTimeout(liveBackfillTimer);
 const node = $('live-backfill');
 const retry = $('live-backfill-retry');
 if (!node || !recordingId || typeof LiveRecorder === 'undefined') return;
 try {
  const recording = await api('/api/live/recordings/' + recordingId);
  const backfill = recording.backfill || {};
  node.textContent = LiveRecorder.backfillStatus(backfill);
  if (retry) {
   const failed = backfill.status === 'failed';
   retry.classList.toggle('hidden', !failed);
   retry.disabled = false;
   retry.onclick = async () => {
    retry.disabled = true;
    try {
     await api('/api/live/recordings/' + recordingId + '/backfill', {method: 'POST', body: {}});
     pollLiveBackfill(recordingId);
    } catch (error) {
     node.textContent = error.message;
     retry.disabled = false;
    }
   };
  }
  if (backfill.status === 'queued' || backfill.status === 'running' || backfill.status === 'retrying') {
   liveBackfillTimer = setTimeout(() => pollLiveBackfill(recordingId), 3000);
  }
 } catch (error) {
  node.textContent = error.message;
 }
}
$('live-rotate-retry').onclick = () => rotateLiveBatch();
$('live-finish').onclick = async () => {
 const button = $('live-finish');
 button.disabled = true;
 liveFinishing = true;
 try {
  liveLog('live.finish_click', {});
  if (liveRotateTask) {
   try { await liveRotateTask; }
   catch { /* The rotate path already explained a save failure. */ }
  }
  const photos = livePhotos().slice();
  const pendingStill = livePendingStills > 0;
  if ((photos.length || pendingStill) && !$('live-location').value) {
   showLiveFlowMessage('请先选择存放位置');
   return;
  }
  if ((photos.length || pendingStill) && liveForeignDraft()) {
   showLiveFlowMessage('收集页还有未提交的照片，请先保存或清空后再结束边拍边录');
   return;
  }
  setLiveFinishNotice(true);
  clearTimeout(liveTimer);
  if (typeof LiveRecorder !== 'undefined' && LiveRecorder.armFinish) await LiveRecorder.armFinish();
  if (photos.length) await commitLiveBatch(photos, {stay: false});
  else if (typeof LiveRecorder !== 'undefined' && LiveRecorder.resumeLinks) {
   await LiveRecorder.resumeLinks();
   if (LiveRecorder.settleSessionMeta && LiveRecorder.currentId) await LiveRecorder.settleSessionMeta(LiveRecorder.currentId());
  }
  const recordingId = typeof LiveRecorder !== 'undefined' ? LiveRecorder.currentId() : '';
  if (recordingId && typeof LiveRecorder.pendingCount === 'function' && await LiveRecorder.pendingCount() === 0) pollLiveBackfill(recordingId);
  if ($('view-batch').classList.contains('hidden')) $('live-status').textContent = $('batch-upload-status').textContent;
 } catch (error) {
  setLiveFinishNotice(false);
  showLiveFlowMessage(error.message);
  liveLog('live.error', {message: error && error.message || ''});
  scheduleLiveSample();
 } finally { liveFinishing = false; button.disabled = false; }
};
if (typeof LiveRecorder !== 'undefined') LiveRecorder.bindStatus(renderRecordStatus);
if (typeof LiveRecorder !== 'undefined') LiveRecorder.resume();
function onLiveVisibility() {
 if (typeof document === 'undefined') return;
 const liveOpen = $('view-live') && !$('view-live').classList.contains('hidden');
 if (!liveOpen) return;
 if (document.hidden === true || document.visibilityState === 'hidden') {
  stopLiveCapture();
  return;
 }
 return openLiveCapture();
}
if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
 document.addEventListener('visibilitychange', onLiveVisibility);
}
window.addEventListener('pagehide', stopLiveCapture);
