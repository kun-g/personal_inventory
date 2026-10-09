// Item sheet: full edit with photo management (upload on add, commit on save),
// auto-generated reason, 409-safe, AI recognition suggestion, history, organize-into-batch.

import { h, clear, uuid, fmtQuantity, fmtTime, PRECISION_LABELS, CONDITION_LABELS, IDENTITY_LABELS, isBlank } from './util.js';
import { api, uploadPhoto, ApiError } from './api.js';
import { toast, toastError, openSheet, closeSheet, getSheet, segmented, zoomPhoto, photoThumb } from './components.js';
import { state, locationPath, categoryDatalist, loadCategories, loadItems, loadShowcases, loadBatches, watchPhoto, navigate } from './main.js';

let current = null; // { item, form, added:[{draftKey,id,name,status,progress}], removed:Set, reasonTouched, recogPhotos }

export async function openItemSheet(itemId) {
  await Promise.all([loadCategories().catch(() => {}), loadItems().catch(() => {})]);
  const found = state.items.find(i => i.id === itemId);
  if (!found) { toast('物品不存在', 'err'); return; }
  current = { item: JSON.parse(JSON.stringify(found)), added: [], removed: new Set(), recogPhotos: [...found.photos], recogTimer: null, uploadToken: 0 };
  const item = current.item;

  /* --- photos --- */
  const photosEl = h('div', { id: 'item-photos', class: 'photo-grid' });
  const camera = h('input', { id: 'item-add-camera', type: 'file', accept: 'image/*', capture: 'environment', class: 'hidden' });
  const album = h('input', { id: 'item-add-album', type: 'file', accept: 'image/jpeg,image/png,image/webp,image/heic,image/heif', multiple: true, class: 'hidden' });
  const photoStatus = h('p', { class: 'small muted', role: 'status' });

  function renderPhotos() {
    clear(photosEl);
    const remaining = current.item.photos.filter(pid => !current.removed.has(pid));
    for (const pid of remaining) {
      const img = h('img', { src: `/photos/${pid}`, alt: item.name });
      watchPhoto(pid, img);
      const ph = h('div', { class: 'ph' }, img,
        h('button', { class: 'remove', type: 'button', 'aria-label': '删除照片', onclick: () => { current.removed.add(pid); renderPhotos(); } }, '✕'));
      ph.addEventListener('click', e => { if (e.target.tagName === 'IMG') zoomPhoto(e.target.src); });
      photosEl.append(ph);
    }
    for (const add of current.added) {
      const ph = h('div', { class: 'ph' });
      if (add.id) ph.append(h('img', { src: `/photos/${add.id}`, alt: add.name }));
      ph.append(h('span', { class: `state ${add.status === 'failed' ? 'err' : ''}` },
        add.status === 'uploading' ? `上传中 ${Math.round((add.progress || 0) * 100)}%` : add.status === 'failed' ? '上传失败' : '新增'));
      ph.append(h('button', { class: 'remove', type: 'button', 'aria-label': '移除新照片', onclick: () => { current.added = current.added.filter(a => a !== add); renderPhotos(); } }, '✕'));
      photosEl.append(ph);
    }
    const total = remaining.length + current.added.filter(a => a.id).length;
    photoStatus.textContent = `${total}/8 张 · 增删随保存生效`;
  }
  renderPhotos();

  async function addPhotos(files) {
    for (const file of [...(files || [])]) {
      const total = current.item.photos.filter(pid => !current.removed.has(pid)).length + current.added.length;
      if (total >= 8) { toast('每条记录最多 8 张', 'err'); break; }
      const add = { name: file.name || '照片', status: 'uploading', progress: 0, id: null };
      current.added.push(add);
      renderPhotos();
      try {
        const bytes = await file.arrayBuffer();
        const result = await uploadPhoto(bytes, file.type || 'image/jpeg', file.name, ratio => { add.progress = ratio; renderPhotos(); });
        add.id = result.id;
        add.status = 'saved';
      } catch (err) {
        add.status = 'failed';
        toastError(err);
      }
      renderPhotos();
    }
  }
  camera.addEventListener('change', () => { addPhotos(camera.files); camera.value = ''; });
  album.addEventListener('change', () => { addPhotos(album.files); album.value = ''; });

  /* --- fields --- */
  const name = h('input', { id: 'item-name', type: 'text', maxlength: '150', value: item.name || '' });
  const location = h('select', { id: 'item-location' });
  for (const loc of state.locations) {
    if (loc.archived && loc.id !== item.location_id) continue;
    location.append(h('option', { value: loc.id, selected: loc.id === item.location_id }, locationPath(loc.id) + (loc.archived ? '（已归档）' : '')));
  }
  const quantity = h('input', { id: 'item-quantity', type: 'number', min: '0', step: 'any', inputmode: 'decimal', value: item.quantity ?? '' });
  const unit = h('input', { id: 'item-unit', type: 'text', maxlength: '20', value: item.unit || '件' });
  const category = h('input', { id: 'item-category', type: 'text', maxlength: '80', value: item.category || '', list: categoryDatalist() });
  const model = h('input', { id: 'item-model', type: 'text', maxlength: '150', value: item.model || '' });
  const condition = h('select', { id: 'item-condition' },
    Object.entries(CONDITION_LABELS).map(([v, l]) => h('option', { value: v, selected: v === item.condition }, l)));
  const identity = h('select', { id: 'item-identity' },
    Object.entries(IDENTITY_LABELS).map(([v, l]) => h('option', { value: v, selected: v === item.identity }, l)));
  const notes = h('textarea', { id: 'item-notes', maxlength: '5000', value: item.notes || '' });
  const reason = h('input', { id: 'item-reason', type: 'text', maxlength: '200', placeholder: '补充修改原因（可选）' });

  const syncQty = value => {
    quantity.disabled = value === 'unknown';
    if (value === 'unknown') quantity.value = '';
    else if (quantity.value === '' && item.quantity != null) quantity.value = item.quantity;
  };
  const precisionSeg = segmented(Object.entries(PRECISION_LABELS), item.precision, 'itemPrecision', syncQty);
  precisionSeg.querySelectorAll('button').forEach(btn => btn.setAttribute('data-item-precision', btn.dataset.itemPrecision));
  syncQty(item.precision);

  function currentPrecision() { return precisionSeg.querySelector('button.on')?.dataset.itemPrecision || item.precision; }

  function readForm() {
    const precision = currentPrecision();
    return {
      name: name.value, location_id: location.value, category: category.value, model: model.value,
      condition: condition.value, identity: identity.value, notes: notes.value, unit: unit.value,
      precision, quantity: precision === 'unknown' ? null : (quantity.value === '' ? null : Number(quantity.value)),
      photos: [...item.photos.filter(pid => !current.removed.has(pid)), ...current.added.filter(a => a.id).map(a => a.id)],
    };
  }

  function autoReason(form) {
    const labels = [];
    if (form.name !== item.name) labels.push('名称');
    if (form.location_id !== item.location_id) labels.push('移动位置');
    if (form.category !== item.category) labels.push('分类');
    if (form.model !== item.model) labels.push('型号');
    if (form.condition !== item.condition) labels.push('实物状态');
    if (form.identity !== item.identity) labels.push('身份确认');
    if (form.notes !== item.notes) labels.push('备注');
    if (form.precision !== item.precision || form.quantity !== item.quantity || form.unit !== item.unit) labels.push('数量');
    const before = [...item.photos].join(',');
    const after = form.photos.join(',');
    if (before !== after) labels.push('照片');
    const base = labels.length ? `修改${labels.join('、')}` : '核对保存';
    const extra = reason.value.trim();
    return extra ? `${base}；${extra}` : base;
  }

  /* --- recognition --- */
  const recogResult = h('div', { id: 'item-recognition-result', role: 'status' });
  const recogApply = h('button', { id: 'item-recognition-apply', class: 'btn soft sm hidden', type: 'button' }, '填入表单');
  const recognize = h('button', { id: 'item-recognize', class: 'btn sm', type: 'button' }, '识别照片');
  let recogCandidate = null;

  function photosChangedSinceRecog() {
    const form = readForm();
    return form.photos.join(',') !== current.recogPhotos.join(',');
  }

  async function pollRecognition() {
    try {
      const job = await api.get(`/api/items/${item.id}/recognition`);
      renderRecognition(job);
      if (job && (job.status === 'queued' || job.status === 'running')) {
        current.recogTimer = setTimeout(pollRecognition, 2000);
      }
    } catch { current.recogTimer = setTimeout(pollRecognition, 4000); }
  }

  function renderRecognition(job) {
    clear(recogResult);
    recogApply.classList.add('hidden');
    if (!job) { recogResult.append(h('p', { class: 'small muted' }, '还没有识别建议')); return; }
    if (job.status === 'queued' || job.status === 'running') {
      recogResult.append(h('p', { class: 'small muted' }, job.status === 'queued' ? '排队中…' : '识别中…'));
      return;
    }
    if (job.status === 'failed') {
      recogResult.append(h('p', { class: 'small', style: '' }, h('span', { class: 'tag err' }, '识别失败'), ' ', job.error || ''));
      return;
    }
    const c = job.candidate;
    if (!c) { recogResult.append(h('p', { class: 'small muted' }, '没有形成建议')); return; }
    recogCandidate = c;
    recogResult.append(h('dl', {},
      h('dt', {}, '名称'), h('dd', {}, c.name || '—'),
      h('dt', {}, '分类'), h('dd', {}, c.category || '—'),
      h('dt', {}, '型号'), h('dd', {}, c.model || '—'),
      h('dt', {}, '证据'), h('dd', {}, c.evidence || '—'),
      h('dt', {}, '用途'), h('dd', {}, c.uses || '—'),
      h('dt', {}, '不确定'), h('dd', {}, c.uncertainty || '—'),
      h('dt', {}, '置信度'), h('dd', {}, c.confidence || '—')));
    if (!photosChangedSinceRecog()) recogApply.classList.remove('hidden');
  }

  recogApply.addEventListener('click', () => {
    if (!recogCandidate || photosChangedSinceRecog()) return;
    name.value = recogCandidate.name || name.value;
    category.value = recogCandidate.category || category.value;
    model.value = recogCandidate.model || model.value;
    toast('已填入表单，核对后保存', 'ok');
  });
  recognize.addEventListener('click', async () => {
    recognize.disabled = true;
    try {
      await api.post(`/api/items/${item.id}/recognition`);
      current.recogPhotos = readForm().photos;
      clearTimeout(current.recogTimer);
      pollRecognition();
    } catch (err) { toastError(err); }
    finally { recognize.disabled = false; }
  });
  api.get(`/api/items/${item.id}/recognition`).then(job => {
    renderRecognition(job);
    if (job && (job.status === 'queued' || job.status === 'running')) pollRecognition();
  }).catch(() => {});

  /* --- history --- */
  const historyBox = h('div', { id: 'item-history' });
  let historyLoaded = false;
  const historyToggle = h('button', { class: 'chip', type: 'button', onclick: async () => {
    if (historyLoaded) { historyBox.classList.toggle('hidden'); return; }
    historyLoaded = true;
    try {
      const rows = await api.get(`/api/items/${item.id}/history`);
      clear(historyBox);
      historyBox.append(h('div', { class: 'history-list' }, rows.map(row => h('div', { class: 'history-item' },
        h('div', { class: 'why' }, row.reason || '—'),
        h('div', { class: 'when' }, fmtTime(row.created_at))))));
      historyBox.classList.remove('hidden');
    } catch (err) { toastError(err); }
  } }, '变更历史');
  historyBox.classList.add('hidden');

  /* --- organize photos into a batch --- */
  const organize = h('button', { id: 'item-organize', class: 'btn sm', type: 'button', onclick: async () => {
    if (!item.photos.length) { toast('没有照片可整理', 'err'); return; }
    try {
      await api.post('/api/batches', { id: uuid(), photos: item.photos, location_id: item.location_id, source_item_id: item.id });
      toast('已创建整理批次', 'ok');
      loadBatches().catch(() => {});
      closeSheet('item-sheet');
      navigate('review');
    } catch (err) { toastError(err); }
  } }, '整理照片中的物品');

  /* --- save / close --- */
  const conflictBar = h('div', { class: 'conflict-box hidden' });
  const save = h('button', { id: 'item-save', class: 'btn primary', type: 'button' }, '保存修改');
  const close = h('button', { id: 'item-close', class: 'btn ghost', type: 'button', onclick: () => closeSheet('item-sheet') }, '关闭');

  save.addEventListener('click', async () => {
    const form = readForm();
    if (form.precision !== 'unknown' && (form.quantity === null || Number.isNaN(form.quantity))) {
      toast('请填写数量，或把精度改为未知', 'err'); return;
    }
    if (isBlank(form.unit)) { toast('请填写单位', 'err'); return; }
    if (current.added.some(a => a.status === 'uploading')) { toast('照片仍在上传中', 'err'); return; }
    if (current.added.some(a => a.status === 'failed')) { toast('有照片上传失败，请移除或重试', 'err'); return; }
    save.disabled = true;
    try {
      const { data: updated } = await api.put(`/api/items/${item.id}`, {
        id: item.id, operation_id: uuid(), version: item.version, reason: autoReason(form), ...form,
      });
      toast('已保存', 'ok');
      await loadItems().catch(() => {});
      loadShowcases().catch(() => {});
      closeSheet('item-sheet');
    } catch (err) {
      if (err instanceof ApiError && err.conflict) {
        clear(conflictBar);
        conflictBar.classList.remove('hidden');
        conflictBar.append(
          h('p', {}, err.message || '记录已被修改，当前编辑内容已保留'),
          h('button', { class: 'btn primary sm', type: 'button', onclick: () => { closeSheet('item-sheet'); openItemSheet(item.id); } }, '重新打开'));
        conflictBar.scrollIntoView({ behavior: 'smooth' });
      } else {
        toastError(err);
      }
    } finally {
      save.disabled = false;
    }
  });

  openSheet('item-sheet', {
    title: item.name || '物品详情',
    body: [
      conflictBar,
      photosEl,
      h('div', { class: 'collect-actions' },
        h('label', { class: 'btn sm' }, '补拍照片', camera),
        h('label', { class: 'btn sm' }, '从相册添加', album)),
      photoStatus,
      h('label', { class: 'field' }, h('span', {}, '名称'), name),
      h('label', { class: 'field' }, h('span', {}, '存放位置'), location),
      h('div', { class: 'qty-row' },
        h('label', { class: 'field' }, h('span', {}, '数量精度'), precisionSeg),
        h('label', { class: 'field' }, h('span', {}, '数量'), quantity),
        h('label', { class: 'field' }, h('span', {}, '单位'), unit)),
      h('div', { class: 'two-row' },
        h('label', { class: 'field' }, h('span', {}, '分类'), category),
        h('label', { class: 'field' }, h('span', {}, '型号'), model)),
      h('div', { class: 'two-row' },
        h('label', { class: 'field' }, h('span', {}, '实物状态'), condition),
        h('label', { class: 'field' }, h('span', {}, '身份确认'), identity)),
      h('label', { class: 'field' }, h('span', {}, '备注'), notes),
      h('label', { class: 'field' }, h('span', {}, '修改原因'), reason),
      h('div', { class: 'recog-panel' },
        h('h3', {}, 'AI 识别建议'),
        recogResult,
        h('div', { class: 'quick-row' }, recognize, recogApply)),
      h('div', { class: 'quick-row' }, organize, historyToggle),
      historyBox,
    ],
    foot: [close, save],
    onClose: () => { clearTimeout(current?.recogTimer); current = null; },
  });
}
