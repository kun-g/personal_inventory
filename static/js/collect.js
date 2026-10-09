// 收集: pick a location, shoot or pick photos, submit. Bytes live in IndexedDB from the moment of selection.
import { api, uploadPhoto, ApiError } from './api.js';
import { kvGet, kvSet, kvDel, blobGet, blobSet, blobDel, readFileBytes, toBlob } from './db.js';
import { emit } from './bus.js';
import { state, loadBatches } from './data.js';
import { h, icon, replace, toast, autogrow } from './ui.js';
import { emptyDraft, touchDraft, batchBody, uuid, MAX_BATCH_PHOTOS, NOTE_LIMIT } from './logic.js';
import { locationButton } from './pickers.js';

const DRAFT_KEY = 'collect-draft';
const ORPHAN_KEY = 'collect-orphan-note';

const s = {
  draft: null,
  loaded: false,
  loadError: null,
  reading: null,      // {done, total}
  upload: null,       // {done, total, fraction, current}
  error: null,
  orphan: null,
  urls: new Map(),    // photo key -> object URL
};

let root, go;
let saveChain = Promise.resolve();

export function hasPendingDraft() {
  return !!s.draft?.photos.length;
}

function persist() {
  const snapshot = JSON.parse(JSON.stringify(s.draft));
  saveChain = saveChain.then(() => kvSet(DRAFT_KEY, snapshot)).catch(() => toast('本机草稿保存失败', { kind: 'error' }));
  emit('draft', snapshot);
  return saveChain;
}

function change(mutator) {
  s.draft = touchDraft(s.draft);
  mutator(s.draft);
  s.error = null;
  persist();
  render();
}

export async function loadDraft() {
  try {
    const draft = await kvGet(DRAFT_KEY);
    s.draft = draft || emptyDraft();
    if (!s.draft.location_id) s.draft.location_id = await kvGet('last-location') || null;
    s.orphan = await kvGet(ORPHAN_KEY) || null;
    s.loadError = null;
    s.loaded = true;
  } catch (e) {
    s.loadError = '本机草稿读取失败';
    s.draft ||= emptyDraft();
  }
  emit('draft', s.draft);
}

export function presetLocation(id) {
  if (!s.draft || s.upload) return;
  if (s.draft.location_id !== id) change(d => { d.location_id = id; });
}

function thumbURL(photo) {
  if (s.urls.has(photo.key)) return s.urls.get(photo.key);
  const p = blobGet(photo.key).then(rec => {
    if (!rec) throw new Error('missing');
    const url = URL.createObjectURL(toBlob(rec));
    s.urls.set(photo.key, url);
    return url;
  });
  s.urls.set(photo.key, p);
  return p;
}

async function addFiles(input) {
  const files = [...input.files];
  input.value = '';
  if (!files.length || s.reading || s.upload || s.loadError) return;
  const room = MAX_BATCH_PHOTOS - s.draft.photos.length;
  if (files.length > room) toast(room ? `每批最多 ${MAX_BATCH_PHOTOS} 张，只加入前 ${room} 张` : `每批最多 ${MAX_BATCH_PHOTOS} 张`, { kind: 'warn' });
  const take = files.slice(0, Math.max(0, room));
  if (!take.length) return;
  s.reading = { done: 0, total: take.length };
  render();
  for (const file of take) {
    try {
      const rec = await readFileBytes(file);
      const key = `photo:${uuid()}`;
      await blobSet(key, rec);
      s.draft = touchDraft(s.draft);
      s.draft.photos.push({ key, name: rec.name, size: rec.bytes.byteLength, uploaded: null });
      await persist();
    } catch (e) {
      toast(e.message || '有一张照片读取失败', { kind: 'error' });
    }
    s.reading.done += 1;
    render();
  }
  s.reading = null;
  render();
}

async function removePhoto(key) {
  if (s.upload) return;
  const url = s.urls.get(key);
  if (typeof url === 'string') URL.revokeObjectURL(url);
  s.urls.delete(key);
  change(d => { d.photos = d.photos.filter(p => p.key !== key); });
  blobDel(key).catch(() => {});
}

let currentUpload = null;

async function submit() {
  if (s.upload || s.reading) return;
  const d = s.draft;
  if (!d.location_id) { s.error = '先选择存放位置'; render(); return; }
  if (!d.photos.length) return;
  s.error = null;
  const pending = d.photos.filter(p => !p.uploaded);
  s.upload = { done: d.photos.length - pending.length, total: d.photos.length, fraction: 0, stage: 'photos' };
  render();
  try {
    for (const photo of pending) {
      const rec = await blobGet(photo.key);
      if (!rec?.bytes?.byteLength) throw new ApiError('本机照片丢失，请移除后重新选择', 0);
      currentUpload = uploadPhoto(toBlob(rec), rec.name, f => { s.upload.fraction = f; renderProgress(); });
      const res = await currentUpload;
      currentUpload = null;
      photo.uploaded = res.id;
      await persist();
      s.upload.done += 1;
      s.upload.fraction = 0;
      renderProgress();
    }
    s.upload.stage = 'batch';
    renderProgress();
    const body = batchBody(d);
    try {
      await api('/api/batches', { method: 'POST', body });
    } catch (e) {
      if (e.status === 409 && e.body?.code === 'batch_notes_conflict') {
        d.conflict = { batch_id: e.body.batch_id, message: e.message, batchId: d.batchId };
        await persist();
        throw e;
      }
      throw e;
    }
    await kvSet('last-location', d.location_id);
    const keys = d.photos.map(p => p.key);
    for (const key of keys) { const u = s.urls.get(key); if (typeof u === 'string') URL.revokeObjectURL(u); s.urls.delete(key); }
    s.draft = { ...emptyDraft(), location_id: d.location_id };
    s.upload = null;
    await persist();
    keys.forEach(k => blobDel(k).catch(() => {}));
    toast(`已提交 ${keys.length} 张，后台整理中`, { kind: 'ok' });
    loadBatches().catch(() => {});
    go('review');
  } catch (e) {
    currentUpload = null;
    s.upload = null;
    s.error = e.status === -1 || e.body?.code === 'batch_notes_conflict' ? null : e.message;
    render();
  }
}

async function openOriginal() {
  const conflict = s.draft.conflict;
  // A stale click after the draft changed must do nothing.
  if (!conflict || conflict.batchId !== s.draft.batchId) return;
  let batch;
  try { batch = await api(`/api/batches/${conflict.batch_id}`); } catch (e) { toast(e.message, { kind: 'error' }); return; }
  if (s.draft.conflict !== conflict) return;
  const saved = new Set(batch.photos);
  const removed = s.draft.photos.filter(p => p.uploaded && saved.has(p.uploaded));
  if (s.draft.note && s.draft.note !== batch.note) {
    s.orphan = { text: s.draft.note, at: new Date().toISOString() };
    await kvSet(ORPHAN_KEY, s.orphan);
  }
  change(d => {
    d.id = uuid();
    d.note = '';
    d.photos = d.photos.filter(p => !removed.includes(p));
  });
  removed.forEach(p => blobDel(p.key).catch(() => {}));
  go('review', { focusBatch: batch.id });
}

async function clearOrphan() {
  s.orphan = null;
  await kvDel(ORPHAN_KEY).catch(() => {});
  render();
}

// ---------- rendering ----------
let progressEl;

function renderProgress() {
  if (!progressEl || !s.upload) return;
  const { done, total, fraction, stage } = s.upload;
  const pct = Math.round(((done + fraction) / total) * 100);
  progressEl.querySelector('.bar i').style.width = `${pct}%`;
  progressEl.querySelector('.progress-text').textContent = stage === 'batch' ? '创建整理批次…' : `上传 ${Math.min(done + 1, total)} / ${total}`;
  root?.querySelectorAll('.thumb').forEach((el, i) => {
    el.classList.toggle('up-done', !!s.draft.photos[i]?.uploaded);
    el.classList.toggle('up-now', i === done && stage === 'photos');
  });
}

function fileInput(kind) {
  const input = h('input.file-input', { type: 'file', accept: 'image/*', 'aria-label': kind === 'camera' ? '拍照' : '从相册选择' });
  if (kind === 'camera') input.setAttribute('capture', 'environment'); else input.multiple = true;
  input.addEventListener('change', () => addFiles(input));
  input.disabled = !!(s.reading || s.upload || s.loadError);
  return input;
}

export function render() {
  if (!root || !s.draft) return;
  const d = s.draft;
  const locked = !!(s.reading || s.upload);
  const locBtn = locationButton(() => s.draft.location_id, id => { change(dr => { dr.location_id = id; }); kvSet('last-location', id).catch(() => {}); }, { placeholder: '选择存放位置' });
  locBtn.disabled = locked;
  locBtn.id = 'collect-location';

  const count = d.photos.length;
  const camera = h('label.add-tile.primary', { class: locked || s.loadError ? 'disabled' : '' }, fileInput('camera'), icon('camera'), h('span', '拍照'));
  const album = h('label.add-tile', { class: locked || s.loadError ? 'disabled' : '' }, fileInput('album'), icon('image'), h('span', '相册'));

  const thumbs = d.photos.map((p, i) => {
    const img = h('img', { alt: `第 ${i + 1} 张` });
    const url = thumbURL(p);
    if (typeof url === 'string') img.src = url; else url.then(u => { img.src = u; }).catch(() => img.closest('.thumb')?.classList.add('lost'));
    return h('div.thumb', { class: p.uploaded ? 'up-done' : '', dataset: { key: p.key } }, img,
      h('span.thumb-n', String(i + 1)),
      h('span.thumb-state', icon('check')),
      h('button.thumb-x', { type: 'button', 'aria-label': `移除第 ${i + 1} 张`, disabled: locked, on: { click: () => removePhoto(p.key) } }, icon('x')));
  });

  const grid = h('div.photo-grid#collect-photos', { class: count ? '' : 'is-empty' }, count ? [...thumbs, camera, album] : [camera, album]);
  if (s.reading) grid.append(h('div.thumb.reading', h('span.spinner'), h('small', `${s.reading.done}/${s.reading.total}`)));

  const note = autogrow(h('textarea#collect-note', { rows: 1, maxlength: String(NOTE_LIMIT), placeholder: '说明（可选）：如 买 ESP32 送的杜邦线，大概 40 根', disabled: locked, value: d.note, enterkeyhint: 'done' }));
  note.addEventListener('input', () => { s.draft = touchDraft(s.draft); s.draft.note = note.value; persist(); conflictBox?.remove(); });

  let conflictBox = null;
  if (d.conflict && d.conflict.batchId === d.batchId) {
    conflictBox = h('div.banner.warn#collect-conflict', h('span', d.conflict.message),
      h('button.btn.small#collect-open-original', { type: 'button', on: { click: openOriginal } }, '打开原批次'));
  }

  const orphan = s.orphan ? h('div.orphan#collect-orphan',
    h('div.orphan-head', h('b', '未提交的说明'), h('button.link', { type: 'button', on: { click: clearOrphan } }, '清除')),
    h('textarea', { readOnly: true, value: s.orphan.text, rows: 3, on: { focus: e => e.target.select() } }),
    h('button.btn.small', { type: 'button', on: { click: () => navigator.clipboard?.writeText(s.orphan.text).then(() => toast('已复制', { kind: 'ok' }), () => toast('请长按文字复制')) } }, '复制')) : null;

  const loadErr = s.loadError ? h('div.banner.error', h('span', s.loadError), h('button.btn.small', { type: 'button', on: { click: async () => { await loadDraft(); render(); } } }, '重试')) : null;

  const uploaded = d.photos.filter(p => p.uploaded).length;
  const button = h('button.btn.primary.wide#collect-submit', { type: 'button', disabled: !count || locked || !!s.loadError, on: { click: submit } },
    s.error && count ? `重试${uploaded ? `（已传 ${uploaded}/${count}）` : ''}` : count ? `开始整理 · ${count} 张` : '开始整理');
  progressEl = s.upload ? h('div.upload-progress', h('div.bar', h('i')), h('div.progress-row', h('span.progress-text'),
    h('button.link', { type: 'button', on: { click: () => currentUpload?.abort() } }, '停止'))) : null;

  replace(root,
    h('div.collect-top', locBtn),
    loadErr, conflictBox,
    grid,
    h('div.note-wrap', note),
    orphan,
    h('div.submit-dock', s.error ? h('p.form-error#collect-error', s.error) : null, progressEl || button));
  renderProgress();
}

export function mount(el, navigate) {
  root = el;
  go = navigate;
  render();
}
