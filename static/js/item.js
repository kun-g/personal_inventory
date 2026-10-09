// 物品详情: everything editable in place; save sends an auto-generated reason, 409 keeps the form.
import { api, uploadPhoto, photoURL } from './api.js';
import { blobSet, blobGet, blobDel, readFileBytes, toBlob } from './db.js';
import { state, loadItems, loadLocations, photoImg, categoryList, retryPreview, previewFailed } from './data.js';
import { h, icon, replace, toast, openSheet, lightbox, autogrow, busy, segmented } from './ui.js';
import { CONDITIONS, EDIT_FIELDS, MAX_ITEM_PHOTOS, autoReason, changedFields, rebase, normalizeFields, validateQuantity, uuid, relativeTime, locationPath } from './logic.js';
import { quantityEditor } from './review.js';
import { locationButton } from './pickers.js';
import { media } from './inventory.js';

const pick = item => Object.fromEntries(EDIT_FIELDS.map(k => [k, Array.isArray(item[k]) ? [...item[k]] : item[k]]));

export function openItem(id, { go } = {}) {
  const item = state.items.find(i => i.id === id);
  if (!item) { toast('物品不存在或已被移除', { kind: 'error' }); return; }
  let base = item;                   // server copy the form is based on
  let form = pick(item);             // user's working copy
  let adds = [];                     // {key, uploaded, progress, error, upload}
  let conflict = null;
  let pendingOp = null;
  let job = null;
  let jobTimer = null;
  const splitBatchId = uuid();

  const dirty = () => changedFields(pick(base), normalizeFields(form)).length > 0 || adds.some(a => !a.removed);
  const sheet = openSheet({ title: item.name, body: h('div'), className: 'item-sheet', onClose: () => { clearTimeout(jobTimer); adds.forEach(a => { a.upload?.abort(); blobDel(a.key).catch(() => {}); }); } });

  const reason = h('input.reason', { type: 'text', maxlength: '200', placeholder: '', 'aria-label': '修改说明（可选）' });
  const save = h('button.btn.primary#item-save', { type: 'button' }, '保存');
  const footer = h('div.save-bar', reason, save);

  function refreshFooter() {
    const d = dirty();
    const uploading = adds.filter(a => !a.removed && !a.uploaded).length;
    save.disabled = !d || !!conflict;
    save.textContent = uploading ? `上传中 ${adds.filter(a => !a.removed && a.uploaded).length}/${adds.filter(a => !a.removed).length}` : '保存';
    reason.placeholder = d ? autoReason(pick(base), { ...normalizeFields(form), photos: currentPhotos() }) : '没有改动';
    footer.classList.toggle('dirty', d);
  }

  const currentPhotos = () => [...form.photos, ...adds.filter(a => !a.removed && a.uploaded).map(a => a.uploaded)];
  const totalPhotos = () => form.photos.length + adds.filter(a => !a.removed).length;

  async function startUpload(a) {
    a.error = null;
    const rec = await blobGet(a.key);
    a.upload = uploadPhoto(toBlob(rec), rec.name, f => { a.progress = f; const el = sheet.body.querySelector(`[data-add="${a.key}"] .bar i`); if (el) el.style.width = `${Math.round(f * 100)}%`; });
    try { a.uploaded = (await a.upload).id; } catch (e) { a.error = e.status === -1 ? '已停止' : e.message; }
    a.upload = null;
    drawPhotos();
    refreshFooter();
  }

  async function addFiles(input) {
    const files = [...input.files];
    input.value = '';
    const room = MAX_ITEM_PHOTOS - totalPhotos();
    if (files.length > room) toast(`每件最多 ${MAX_ITEM_PHOTOS} 张`, { kind: 'warn' });
    for (const file of files.slice(0, Math.max(room, 0))) {
      try {
        const rec = await readFileBytes(file);
        const a = { key: `edit:${uuid()}`, uploaded: null, progress: 0 };
        await blobSet(a.key, rec);
        a.url = URL.createObjectURL(toBlob(rec));
        adds.push(a);
        drawPhotos();
        startUpload(a);
      } catch (e) { toast(e.message, { kind: 'error' }); }
    }
    refreshFooter();
  }

  const photosEl = h('div.photo-grid.small');
  function drawPhotos() {
    const all = form.photos.map((p, i) => h('div.thumb', { class: previewFailed(p) ? 'ph ph-failed' : 'ph' },
      h('button.thumb-open', { type: 'button', 'aria-label': `查看照片 ${i + 1}`, on: { click: () => lightbox(form.photos.map(x => photoURL(x)), i) } }, photoImg(p)),
      h('button.thumb-x', { type: 'button', 'aria-label': `删除照片 ${i + 1}`, on: { click: () => { form.photos = form.photos.filter(x => x !== p); drawPhotos(); refreshFooter(); } } }, icon('x')),
      h('button.thumb-retry', { type: 'button', 'aria-label': '重新生成预览', on: { click: () => retryPreview(p).catch(e => toast(e.message, { kind: 'error' })) } }, icon('refresh'))));
    for (const a of adds.filter(x => !x.removed)) {
      all.push(h('div.thumb.new', { dataset: { add: a.key }, class: a.uploaded ? 'up-done' : a.error ? 'up-fail' : 'up-now' },
        h('img', { src: a.url, alt: '' }),
        a.uploaded ? h('span.thumb-state', icon('check')) : a.error
          ? h('button.thumb-fail', { type: 'button', on: { click: () => { drawPhotos(); startUpload(a); drawPhotos(); } } }, icon('refresh'), h('small', a.error))
          : h('div.thumb-progress', h('div.bar', h('i', { style: { width: `${Math.round(a.progress * 100)}%` } })), h('button.link.small', { type: 'button', on: { click: () => a.upload?.abort() } }, '停止')),
        h('button.thumb-x', { type: 'button', 'aria-label': '移除新照片', on: { click: () => { a.upload?.abort(); a.removed = true; blobDel(a.key).catch(() => {}); drawPhotos(); refreshFooter(); } } }, icon('x'))));
    }
    if (totalPhotos() < MAX_ITEM_PHOTOS) {
      const cam = h('input.file-input', { type: 'file', accept: 'image/*', capture: 'environment', 'aria-label': '补拍' });
      const alb = h('input.file-input', { type: 'file', accept: 'image/*', multiple: true, 'aria-label': '从相册添加' });
      cam.onchange = () => addFiles(cam);
      alb.onchange = () => addFiles(alb);
      all.push(h('label.add-tile', cam, icon('camera'), h('span', '补拍')), h('label.add-tile', alb, icon('image'), h('span', '相册')));
    }
    replace(photosEl, all);
  }

  // ---------- AI recognition ----------
  const aiEl = h('div.ai');
  async function pollJob() {
    clearTimeout(jobTimer);
    try { job = await api(`/api/items/${id}/recognition`); } catch { /* keep last */ }
    drawAI();
    if (job && (job.status === 'queued' || job.status === 'running') && sheet.sheet.isConnected) jobTimer = setTimeout(pollJob, 2500);
  }
  function drawAI() {
    const start = h('button.btn.small#item-recognize', { type: 'button' }, icon('spark'), job ? '重新识别' : 'AI 识别');
    start.onclick = busy(start, async () => {
      try { job = await api(`/api/items/${id}/recognition`, { method: 'POST', body: {} }); drawAI(); pollJob(); } catch (e) { toast(e.message, { kind: 'error' }); }
    });
    const busyJob = job && (job.status === 'queued' || job.status === 'running');
    const head = h('div.ai-head', h('b', icon('spark', 'xs'), 'AI 建议'),
      busyJob ? h('span.badge.busy', h('span.spinner.sm'), job.status === 'queued' ? '排队中' : '识别中') : job?.status === 'failed' ? h('span.badge.err', '失败') : null,
      busyJob ? null : start);
    if (!job || !job.candidate || job.status !== 'ready') {
      replace(aiEl, head, job?.status === 'failed' ? h('p.small.err-text', job.error || '识别失败') : null);
      return;
    }
    const c = job.candidate;
    const jobPhotos = job.version === base.version ? base.photos : snapshots?.get(job.version)?.photos;
    if (job.version !== base.version && !snapshots) loadSnapshots().then(drawAI);
    const stale = !jobPhotos || changedFields({ photos: jobPhotos }, { photos: currentPhotos() }).length > 0;
    const fill = h('button.btn.small', { type: 'button', disabled: stale, on: { click: () => {
      form.name = c.name || form.name; form.category = c.category || form.category; form.model = c.model || form.model;
      drawForm(); refreshFooter(); toast('已填入，确认后保存');
    } } }, stale ? '照片或记录已变更' : '填入表单');
    const conf = { high: '高', medium: '中', low: '低' }[c.confidence] || c.confidence;
    replace(aiEl, head,
      h('dl.ai-dl',
        h('dt', '名称'), h('dd', c.name),
        h('dt', '分类'), h('dd', c.category || '—'),
        h('dt', '型号'), h('dd', c.model || '—'),
        h('dt', '置信度'), h('dd', conf)),
      c.evidence ? h('p.ai-p', h('b', '依据 '), c.evidence) : null,
      c.uses ? h('p.ai-p', h('b', '用途 '), c.uses) : null,
      c.uncertainty ? h('p.ai-p', h('b', '不确定 '), c.uncertainty) : null,
      fill);
  }

  // Recognition jobs record the item version; history snapshots tell us which photos that version had.
  let snapshots = null;
  let historyRows = null;
  const loadHistory = () => (historyRows ||= api(`/api/items/${id}/history`).catch(e => { historyRows = null; throw e; }));
  const loadSnapshots = () => loadHistory().then(rows => {
    snapshots = new Map(rows.map(r => JSON.parse(r.after_json)).map(a => [a.version, a]));
  }).catch(() => { snapshots = new Map(); });

  // ---------- history ----------
  const historyEl = h('details.history', h('summary', icon('history', 'xs'), '变更记录'));
  historyEl.addEventListener('toggle', async () => {
    if (!historyEl.open || historyEl.dataset.loaded) return;
    historyEl.dataset.loaded = '1';
    try {
      const rows = await loadHistory();
      historyEl.append(h('ol.history-list', rows.map(r => {
        const before = r.before_json ? JSON.parse(r.before_json) : null;
        const after = JSON.parse(r.after_json);
        const fields = before ? changedFields(before, after) : [];
        return h('li', h('div.history-top', h('b', r.reason), h('span.muted', relativeTime(r.created_at))),
          fields.length ? h('div.history-diff', fields.filter(k => k !== 'precision' || !fields.includes('quantity')).map(k => h('span', diffText(k, before, after)))) : null);
      })));
    } catch (e) { historyEl.append(h('p.err-text', e.message)); }
  });

  // ---------- form ----------
  const formEl = h('div.item-form');
  function drawForm() {
    const name = h('input.name-input#item-name', { type: 'text', value: form.name, maxlength: '150', 'aria-label': '名称' });
    name.oninput = () => { form.name = name.value; refreshFooter(); };
    const identity = segmented({ pending: '待确认', confirmed: '已确认' }, form.identity, v => { form.identity = v; refreshFooter(); }, { name: '身份', small: true });
    const condition = h('select#item-condition', { 'aria-label': '实物状态' }, Object.entries(CONDITIONS).map(([v, t]) => h('option', { value: v, selected: form.condition === v }, t)));
    condition.onchange = () => { form.condition = condition.value; refreshFooter(); };
    const qty = quantityEditor(form, patch => { Object.assign(form, patch); refreshFooter(); });
    const loc = locationButton(() => form.location_id, v => { form.location_id = v; refreshFooter(); }, { includeArchived: true });
    const category = h('input', { type: 'text', value: form.category, list: categoryList(), maxlength: '80', placeholder: '分类' });
    category.oninput = () => { form.category = category.value; refreshFooter(); };
    const model = h('input', { type: 'text', value: form.model, maxlength: '150', placeholder: '型号' });
    model.oninput = () => { form.model = model.value; refreshFooter(); };
    const notes = autogrow(h('textarea', { rows: 2, value: form.notes, maxlength: '5000', placeholder: '备注' }));
    notes.oninput = () => { form.notes = notes.value; refreshFooter(); };
    replace(formEl,
      name,
      h('div.status-row', identity, condition),
      h('label.mini', h('span', '数量'), qty),
      h('label.mini', h('span', '位置'), loc),
      h('div.grid2', h('label.mini', h('span', '分类'), category), h('label.mini', h('span', '型号'), model)),
      h('label.mini', h('span', '备注'), notes));
  }

  const conflictEl = h('div');
  function drawConflict() {
    if (!conflict) { replace(conflictEl); return; }
    const reload = h('button.btn.small#item-rebase', { type: 'button' }, '载入最新并保留我的修改');
    reload.onclick = busy(reload, async () => {
      await loadItems();
      const latest = state.items.find(i => i.id === id);
      if (!latest) { toast('物品已不存在', { kind: 'error' }); return; }
      form = pick(rebase(pick(base), normalizeFields(form), pick(latest)));
      base = latest;
      conflict = null;
      drawAll();
      toast('已载入最新版本，你的修改仍在，确认后保存');
    });
    replace(conflictEl, h('div.banner.warn#item-conflict', h('span', conflict), reload));
  }

  async function doSave() {
    const fields = normalizeFields({ ...form, photos: currentPhotos() });
    const q = validateQuantity(fields);
    if (q) { toast(q, { kind: 'warn' }); return; }
    if (adds.some(a => !a.removed && !a.uploaded)) {
      const failed = adds.filter(a => !a.removed && a.error);
      if (failed.length) failed.forEach(startUpload);
      toast('照片还在上传，完成后再保存', { kind: 'warn' });
      return;
    }
    const why = reason.value.trim() ? `${autoReason(pick(base), fields)}：${reason.value.trim()}` : autoReason(pick(base), fields);
    const body = { ...fields, id, version: base.version, reason: why.slice(0, 250) };
    const sig = JSON.stringify(body);
    if (pendingOp?.sig !== sig) pendingOp = { sig, op: uuid() };
    try {
      const saved = await api(`/api/items/${id}`, { method: 'PUT', body: { ...body, operation_id: pendingOp.op } });
      pendingOp = null;
      base = saved;
      form = pick(saved);
      historyRows = null;
      snapshots = null;
      adds.forEach(a => blobDel(a.key).catch(() => {}));
      adds = [];
      reason.value = '';
      const i = state.items.findIndex(x => x.id === id);
      if (i >= 0) state.items[i] = saved;
      loadItems().catch(() => {});
      loadLocations().catch(() => {});
      sheet.setTitle(saved.name);
      drawAll();
      toast('已保存', { kind: 'ok' });
    } catch (e) {
      if (e.status === 409) { conflict = e.message; drawConflict(); refreshFooter(); sheet.body.scrollTo({ top: 0, behavior: 'smooth' }); }
      else toast(e.message, { kind: 'error' });
    }
  }
  save.onclick = busy(save, doSave);
  reason.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); save.click(); } });

  const split = h('button.btn.ghost.wide', { type: 'button' }, icon('split'), '整理照片中的物品');
  split.onclick = busy(split, async () => {
    if (!base.photos.length) { toast('先添加照片', { kind: 'warn' }); return; }
    try {
      await api('/api/batches', { method: 'POST', body: { id: splitBatchId, photos: base.photos, location_id: base.location_id, source_item_id: id } });
      toast('已创建整理批次，原记录保留', { kind: 'ok' });
      sheet.close();
      go?.('review');
    } catch (e) { toast(e.message, { kind: 'error' }); }
  });

  function drawAll() {
    drawConflict();
    drawForm();
    drawPhotos();
    drawAI();
    refreshFooter();
    const loc = state.index.get(base.location_id);
    replace(sheet.body,
      conflictEl,
      h('button.hero', { type: 'button', 'aria-label': '查看照片', on: { click: () => base.photos.length && lightbox(base.photos.map(x => photoURL(x)), 0) } }, media(base, { large: true }),
        loc ? h('span.hero-loc', icon('pin', 'xs'), locationPath(state.index, loc.id)) : null),
      formEl,
      h('section.block', h('h3', `照片 ${totalPhotos()}/${MAX_ITEM_PHOTOS}`), photosEl),
      h('section.block', aiEl),
      h('section.block', split),
      historyEl,
      h('p.meta-line', `登记于 ${relativeTime(base.created_at)} · 版本 ${base.version}`));
  }

  sheet.setFooter(footer);
  drawAll();
  pollJob();
}

function diffText(k, before, after) {
  const label = { name: '名称', location_id: '位置', quantity: '数量', precision: '数量', unit: '单位', category: '分类', model: '型号', condition: '状态', identity: '身份', notes: '备注', photos: '照片' }[k];
  const fmt = v => {
    if (k === 'location_id') return state.index.get(v)?.name || '已删除位置';
    if (k === 'condition') return CONDITIONS[v] || v;
    if (k === 'identity') return v === 'confirmed' ? '已确认' : '待确认';
    if (k === 'photos') return `${v.length} 张`;
    if (k === 'quantity' || k === 'precision') return v === null ? '未知' : String(v);
    if (k === 'notes') return v ? `${String(v).slice(0, 12)}…` : '空';
    return v || '空';
  };
  if (k === 'quantity' || k === 'precision') {
    const q = x => (x.precision === 'unknown' ? '未知' : `${x.precision === 'estimate' ? '约' : ''}${x.quantity}`);
    return `数量 ${q(before)} → ${q(after)}`;
  }
  return `${label} ${fmt(before[k])} → ${fmt(after[k])}`;
}
