// Collect view: pick location -> add photos (bytes into IndexedDB first) -> optional note
// -> upload each photo (XHR byte progress) -> create batch idempotently -> go to review.
// Draft manifest: kv['batch-upload'] = { id, photos: [{draftKey,name,type,status,id}], location_id, note, conflict_batch_id }
// Photo bytes: blobs[draftKey] = { bytes, type, name }

import { h, clear, uuid, sha256Hex } from './util.js';
import { kv, blobs, blobUrl } from './db.js';
import { api, uploadPhoto, ApiError } from './api.js';
import { toast, toastError, openLocationPicker, photoThumb } from './components.js';
import { state, locationPath, locationById, navigate, loadBatches } from './main.js';

const DRAFT_KEY = 'batch-upload';
let draft = null;          // in-memory manifest
let restored = false;
let submitting = false;
let els = null;

/* ---------- draft persistence ---------- */
async function persist() {
  await kv.set(DRAFT_KEY, JSON.parse(JSON.stringify({ ...draft, photos: draft.photos.map(p => ({ ...p })) })));
  refreshDraftIndicator();
}

export async function refreshDraftIndicator() {
  const el = document.getElementById('draft-indicator');
  if (!el) return;
  const manifest = await kv.get(DRAFT_KEY).catch(() => null);
  const pending = manifest && manifest.photos && manifest.photos.some(p => p.status !== 'saved');
  el.classList.toggle('hidden', !pending);
}

async function restore() {
  restored = true;
  const manifest = await kv.get(DRAFT_KEY).catch(() => null);
  if (manifest && manifest.photos) {
    // Verify photo bodies before allowing edits; a missing body must not clobber the manifest.
    for (const photo of manifest.photos) {
      const body = await blobs.get(photo.draftKey).catch(() => null);
      if (!body || !body.bytes) throw new Error('照片草稿读取失败');
    }
    draft = { id: manifest.id || uuid(), photos: manifest.photos, location_id: manifest.location_id || null, note: manifest.note || '', conflict_batch_id: manifest.conflict_batch_id || null };
  } else {
    draft = { id: uuid(), photos: [], location_id: null, note: '', conflict_batch_id: null };
  }
  if (!draft.location_id) draft.location_id = rememberLocation();
}

function rememberLocation() {
  try { return localStorage.getItem('collect-location') || null; } catch { return null; }
}
function saveRememberedLocation(id) {
  try { if (id) localStorage.setItem('collect-location', id); } catch { /* ignore */ }
}

export function collectPreselectLocation(id) {
  if (draft) { draft.location_id = id; persist(); renderLocationChip(); }
  else saveRememberedLocation(id);
}

/* ---------- render ---------- */
export async function renderCollect(root) {
  if (!restored) {
    try { await restore(); }
    catch (err) { renderDraftBroken(root); return; }
  }
  clear(root);
  const chip = h('button', { id: 'collect-location', type: 'button' });
  const camera = h('input', { id: 'collect-camera-input', type: 'file', accept: 'image/*', capture: 'environment', class: 'hidden' });
  const album = h('input', { id: 'collect-album-input', type: 'file', accept: 'image/jpeg,image/png,image/webp,image/heic,image/heif', multiple: true, class: 'hidden' });
  const strip = h('div', { id: 'collect-photos', class: 'photo-strip' });
  const note = h('textarea', { id: 'collect-note', maxlength: '1000', placeholder: '例如「买 ESP32 送的杜邦线，大概 40 根」', value: draft.note });
  const progress = h('div', { id: 'collect-progress', role: 'status' });
  const submit = h('button', { id: 'collect-submit', class: 'btn primary full', type: 'button' }, '保存照片并开始整理');
  const conflictBox = h('div', { class: 'conflict-box hidden' });

  els = { chip, strip, note, progress, submit, conflictBox };

  renderLocationChip();
  renderStrip();
  renderConflict();
  updateSubmitState();

  chip.addEventListener('click', () => openLocationPicker({
    locations: () => state.locations,
    path: locationPath,
    currentId: draft.location_id,
    onPicked: id => { draft.location_id = id; saveRememberedLocation(id); persist(); renderLocationChip(); updateSubmitState(); },
  }));

  camera.addEventListener('change', () => { addFiles(camera.files); camera.value = ''; });
  album.addEventListener('change', () => { addFiles(album.files); album.value = ''; });
  note.addEventListener('input', () => { draft.note = note.value; persist(); });
  submit.addEventListener('click', () => submitBatch());

  root.append(
    h('div', { class: 'view-head' }, h('h1', {}, '收集'), h('span', { class: 'count', id: 'collect-count' })),
    chip,
    h('div', { class: 'collect-actions' },
      h('label', { class: 'btn primary' }, h('span', {}, '拍照'), h('span', { class: 'small' }, '一件多角度、多件混拍都行'), camera),
      h('label', { class: 'btn' }, h('span', {}, '相册'), h('span', { class: 'small' }, '一次最多 20 张'), album)),
    strip,
    h('label', { class: 'field' }, h('span', {}, '整批说明'), note),
    conflictBox,
    progress,
    submit);
  renderCount();
}

function renderDraftBroken(root) {
  clear(root);
  const retry = h('button', { id: 'collect-retry-draft', class: 'btn full', type: 'button', onclick: async () => {
    restored = false;
    try { await restore(); renderCollect(root); toast('草稿已恢复', 'ok'); }
    catch { toast('草稿读取失败，请重试', 'err'); renderDraftBroken(root); }
  } }, '重试读取草稿');
  root.append(
    h('div', { class: 'view-head' }, h('h1', {}, '收集')),
    h('div', { class: 'empty' },
      h('span', { class: 'glyph' }, '⚠'),
      h('p', {}, '照片草稿读取失败，已禁止写入以免覆盖'),
      retry));
}

function renderLocationChip() {
  if (!els) return;
  clear(els.chip);
  const name = draft.location_id ? locationPath(draft.location_id) : '选择存放位置';
  els.chip.append(
    h('span', { class: 'path' }, name),
    h('span', { class: 'chev' }, '›'));
  els.chip.classList.toggle('unset', !draft.location_id);
}

function renderCount() {
  const el = document.getElementById('collect-count');
  if (el) el.textContent = draft.photos.length ? `${draft.photos.length} 张` : '';
}

function renderStrip() {
  if (!els) return;
  clear(els.strip);
  for (const photo of draft.photos) {
    els.strip.append(thumbFor(photo));
  }
  renderCount();
}

function thumbFor(photo) {
  let src = photo._url;
  if (!src) {
    src = photo.status === 'saved' && photo.id ? `/photos/${photo.id}` : null;
  }
  const el = h('div', { class: 'ph', dataset: { draftKey: photo.draftKey } }, h('span', { class: 'state' }, '…'));
  if (photo.status === 'saved' && photo.id) {
    el.append(h('img', { src: `/photos/${photo.id}`, alt: photo.name || '照片' }), h('span', { class: 'state' }, '已保存'));
  } else {
    blobs.get(photo.draftKey).then(body => {
      const url = body && blobUrl(body);
      if (url && el.isConnected) {
        el.querySelector('img')?.remove();
        el.prepend(h('img', { src: url, alt: photo.name || '照片' }));
      }
    }).catch(() => {});
    const stateText = photo.status === 'uploading' ? `上传中 ${Math.round((photo.progress || 0) * 100)}%` : photo.status === 'failed' ? '失败，待重试' : '本机';
    el.append(h('span', { class: `state ${photo.status === 'failed' ? 'err' : ''}` }, stateText));
  }
  el.append(h('button', { class: 'remove', type: 'button', 'aria-label': '移除', onclick: () => removePhoto(photo) }, '✕'));
  return el;
}

async function removePhoto(photo) {
  draft.photos = draft.photos.filter(p => p.draftKey !== photo.draftKey);
  await blobs.del(photo.draftKey).catch(() => {});
  await persist();
  renderStrip();
  updateSubmitState();
}

function updateSubmitState() {
  if (!els) return;
  els.submit.disabled = submitting || !draft.photos.length || !draft.location_id || draft.photos.length > 20;
  els.submit.textContent = submitting ? '正在保存…' : draft.photos.some(p => p.status === 'failed') ? '重试上传并开始整理' : '保存照片并开始整理';
}

/* ---------- photo intake ---------- */
async function addFiles(fileList) {
  const files = [...(fileList || [])];
  if (!files.length) return;
  if (draft.photos.length + files.length > 20) { toast('一批最多 20 张，已超出', 'err'); return; }
  const progressText = files.length > 1 ? `读取中 0/${files.length}` : '读取中…';
  els.progress.textContent = progressText;
  els.submit.disabled = true;
  let added = 0;
  for (const [index, file] of files.entries()) {
    try {
      const bytes = await file.arrayBuffer();
      if (!bytes.byteLength) { toast(`「${file.name}」读取为空，已跳过`, 'err'); continue; }
      const hash = await sha256Hex(bytes);
      if (draft.photos.some(p => p.hash === hash)) continue; // duplicate bytes
      const draftKey = `photo-${uuid()}`;
      await blobs.set(draftKey, { bytes, type: file.type || 'image/jpeg', name: file.name || 'photo' });
      draft.photos.push({ draftKey, hash, name: file.name || '照片', type: file.type || 'image/jpeg', status: 'local', id: null, progress: 0 });
      added += 1;
      await persist();
      renderStrip();
      els.progress.textContent = files.length > 1 ? `读取中 ${index + 1}/${files.length}` : '';
    } catch (err) {
      toast(`「${file.name}」读取失败`, 'err');
    }
  }
  els.progress.textContent = '';
  updateSubmitState();
  if (added) toast(`已加入 ${added} 张，草稿已保存`, 'ok');
}

/* ---------- submit ---------- */
async function submitBatch() {
  if (submitting) return;
  if (!draft.location_id) { toast('请先选择存放位置', 'err'); return; }
  if (!draft.photos.length) { toast('请先添加照片', 'err'); return; }
  submitting = true;
  updateSubmitState();
  try {
    await uploadAll();
    const body = { id: draft.id, photos: draft.photos.map(p => p.id), location_id: draft.location_id };
    if (draft.note) body.note = draft.note;
    await createBatch(body);
  } catch (err) {
    if (!(err instanceof ApiError && err.code === 'batch_notes_conflict')) {
      toastError(err);
      els.progress.textContent = '';
    }
  } finally {
    submitting = false;
    updateSubmitState();
  }
}

async function uploadAll() {
  const queue = draft.photos.filter(p => p.status !== 'saved');
  const total = draft.photos.length;
  let done = total - queue.length;
  for (const photo of queue) {
    photo.status = 'uploading';
    photo.progress = 0;
    renderStrip();
    const body = await blobs.get(photo.draftKey);
    if (!body || !body.bytes) throw new ApiError(0, '照片草稿读取失败，请重试');
    try {
      const result = await uploadPhoto(body.bytes, body.type, body.name, ratio => {
        photo.progress = ratio;
        els.progress.textContent = `已上传 ${done} / ${total} 张 · 当前 ${Math.round(ratio * 100)}%`;
      });
      photo.id = result.id;
      photo.status = 'saved';
      photo.progress = 1;
      done += 1;
      els.progress.textContent = `已上传 ${done} / ${total} 张`;
      await persist();
      renderStrip();
    } catch (err) {
      photo.status = 'failed';
      await persist();
      renderStrip();
      throw err;
    }
  }
}

async function createBatch(body) {
  try {
    els.progress.textContent = '创建整理批次…';
    await api.post('/api/batches', body);
    // Success: photos are server-side; local bytes can go.
    for (const photo of draft.photos) await blobs.del(photo.draftKey).catch(() => {});
    await kv.del(DRAFT_KEY);
    draft = { id: uuid(), photos: [], location_id: draft.location_id, note: '', conflict_batch_id: null };
    restored = true;
    refreshDraftIndicator();
    toast('已保存，后台开始整理', 'ok');
    loadBatches().catch(() => {});
    navigate('review');
  } catch (err) {
    if (err instanceof ApiError && err.code === 'batch_notes_conflict' && err.data.batch_id) {
      draft.conflict_batch_id = err.data.batch_id;
      await persist();
      renderConflict();
      els.progress.textContent = '';
      return;
    }
    els.progress.textContent = '';
    throw err;
  }
}

function renderConflict() {
  if (!els) return;
  clear(els.conflictBox);
  if (!draft.conflict_batch_id) {
    els.conflictBox.classList.add('hidden');
    return;
  }
  els.conflictBox.classList.remove('hidden');
  const recovered = h('textarea', { id: 'collect-recovered-note', readonly: true, rows: '2', value: draft.note || '' });
  els.conflictBox.append(
    h('p', {}, '这些照片已提交过且说明不同。可打开原批次继续核对；当前说明保留在下方，可复制。'),
    h('button', { id: 'collect-open-original', class: 'btn primary sm', type: 'button', onclick: openOriginalBatch }, '打开原批次'),
    h('label', { class: 'field small' }, h('span', {}, '未提交的说明'), recovered),
    h('button', { class: 'btn ghost sm', type: 'button', onclick: async () => {
      draft.note = '';
      draft.conflict_batch_id = null;
      if (els) els.note.value = '';
      await persist();
      renderConflict();
    } }, '已复制，清除说明'));
}

async function openOriginalBatch() {
  const batchId = draft.conflict_batch_id;
  if (!batchId) return;
  try {
    const original = await api.get(`/api/batches/${batchId}`);
    const originalPhotos = new Set(original.photos || []);
    const remaining = [];
    for (const photo of draft.photos) {
      if (photo.id && originalPhotos.has(photo.id)) {
        await blobs.del(photo.draftKey).catch(() => {});
      } else {
        remaining.push(photo);
      }
    }
    draft.photos = remaining;
    draft.id = uuid(); // fresh batch id for remaining photos
    draft.conflict_batch_id = null;
    await persist();
    renderStrip();
    renderConflict();
    updateSubmitState();
    await loadBatches().catch(() => {});
    navigate('review');
    toast('已定位原批次', 'ok');
  } catch (err) {
    toastError(err);
  }
}
