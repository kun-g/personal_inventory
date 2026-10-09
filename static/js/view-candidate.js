// Candidate sheet: review one candidate. Three primary actions per spec:
// 关闭 / 识别有误重新整理 / 确认入库, plus 拆分 / 删除. Edits autosave to the review draft.

import { h, clear, uuid, fmtQuantity, PRECISION_LABELS, CONDITION_LABELS } from './util.js';
import { api, ApiError } from './api.js';
import { toast, toastError, openSheet, closeSheet, segmented, zoomPhoto } from './components.js';
import { state, locationPath, categoryDatalist, loadCategories, watchPhoto } from './main.js';
import { getBatchDraft, markDraftDirty, syncBatch, refreshReviewBadge } from './view-review.js';

function locationSelect(id, currentId) {
  const select = h('select', { id });
  for (const loc of state.locations.filter(l => !l.archived)) {
    select.append(h('option', { value: loc.id, selected: loc.id === currentId }, locationPath(loc.id)));
  }
  return select;
}

function fillLocationSelect(select, currentId) {
  clear(select);
  for (const loc of state.locations.filter(l => !l.archived)) {
    select.append(h('option', { value: loc.id, selected: loc.id === currentId }, locationPath(loc.id)));
  }
}

export async function openCandidateSheet(batchId, candidateId, { onChange } = {}) {
  await loadCategories().catch(() => {});
  const batch = state.batches.find(b => b.id === batchId);
  if (!batch) { toast('批次不存在', 'err'); return; }
  const draft = getBatchDraft(batch);
  const cand = draft.candidates.find(c => c.id === candidateId);
  if (!cand) { toast('候选不存在或已入库', 'err'); return; }

  /* --- photos --- */
  const photos = h('div', { id: 'cand-photos', class: 'carousel' });
  for (const pid of cand.photos || []) {
    const img = h('img', { src: `/photos/${pid}`, alt: cand.name || '候选照片' });
    watchPhoto(pid, img);
    photos.append(h('div', { class: 'ph' }, img, h('button', { class: 'remove hidden', type: 'button' }, '')));
  }
  photos.addEventListener('click', e => {
    const img = e.target.closest('img');
    if (img) zoomPhoto(img.src);
  });

  /* --- fields --- */
  const name = h('input', { id: 'cand-name', type: 'text', maxlength: '150', value: cand.name || '', placeholder: '名称' });
  const location = locationSelect('cand-location', cand.location_id);
  const quantity = h('input', { id: 'cand-quantity', type: 'number', min: '0', step: 'any', inputmode: 'decimal', value: cand.quantity ?? '', placeholder: '未知' });
  const unit = h('input', { id: 'cand-unit', type: 'text', maxlength: '20', value: cand.unit || '件' });
  const category = h('input', { id: 'cand-category', type: 'text', maxlength: '80', value: cand.category || '', list: categoryDatalist(), placeholder: '一级/二级' });
  const model = h('input', { id: 'cand-model', type: 'text', maxlength: '150', value: cand.model || '' });
  const condition = h('select', { id: 'cand-condition' },
    Object.entries(CONDITION_LABELS).map(([v, l]) => h('option', { value: v, selected: v === (cand.condition || 'untested') }, l)));
  const notes = h('textarea', { id: 'cand-notes', maxlength: '5000', value: cand.notes || '' });

  const syncQuantityState = value => {
    quantity.disabled = value === 'unknown';
    if (value === 'unknown') quantity.value = '';
    else if (quantity.value === '' && cand.quantity != null) quantity.value = cand.quantity;
  };
  const precisionSeg = segmented(Object.entries(PRECISION_LABELS), cand.precision || 'unknown', 'candPrecision', value => {
    cand.precision = value;
    if (value === 'unknown') cand.quantity = null;
    syncQuantityState(value);
    dirty();
  });
  precisionSeg.querySelectorAll('button').forEach(btn => {
    btn.setAttribute('data-cand-precision', btn.dataset.candPrecision);
  });
  syncQuantityState(cand.precision || 'unknown');

  const oneChip = h('button', { id: 'cand-one', class: 'chip', type: 'button', onclick: () => {
    precisionSeg.querySelector('[data-cand-precision="exact"]').click();
    quantity.value = '1';
    unit.value = unit.value || '件';
    readFields();
    dirty();
  } }, '就是 1 件');

  function readFields() {
    cand.name = name.value;
    cand.location_id = location.value;
    cand.category = category.value;
    cand.model = model.value;
    cand.condition = condition.value;
    cand.notes = notes.value;
    cand.unit = unit.value;
    if (cand.precision !== 'unknown') {
      const parsed = quantity.value === '' ? null : Number(quantity.value);
      cand.quantity = parsed;
    } else {
      cand.quantity = null;
    }
  }

  const dirty = () => { readFields(); markDraftDirty(batchId); onChange && onChange(); };
  for (const el of [name, location, category, model, condition, notes, unit]) el.addEventListener('change', dirty);
  quantity.addEventListener('change', dirty);

  /* --- feedback history --- */
  const historyBox = h('div', {});
  for (const entry of cand.feedback_history || []) {
    historyBox.append(h('div', { class: 'feedback-note' },
      h('div', { class: 'q' }, `修改意见：${entry.opinion || ''}`),
      entry.before && entry.before.length ? h('div', {}, `原建议：${entry.before.join('、')}`) : null));
  }

  /* --- feedback form (hidden until requested) --- */
  const opinion = h('textarea', { id: 'cand-opinion', maxlength: '2000', placeholder: '一句话说明哪里不对，例如：这两条是同一块板子的正反面' });
  const feedbackSubmit = h('button', { id: 'cand-feedback-submit', class: 'btn primary full', type: 'button' }, '提交修改意见并重新整理');
  const feedbackForm = h('div', { class: 'hidden' },
    h('label', { class: 'field' }, h('span', {}, '修改意见'), opinion), feedbackSubmit);
  feedbackSubmit.addEventListener('click', async () => {
    const text = opinion.value.trim();
    if (!text) { toast('请填写修改意见', 'err'); return; }
    feedbackSubmit.disabled = true;
    try {
      await syncBatch(batchId); // make sure server has latest draft before feedback
      const freshDraft = getBatchDraft(state.batches.find(b => b.id === batchId));
      await api.post(`/api/batches/${batchId}/feedback`, {
        operation_id: uuid(), version: freshDraft.version, candidate_ids: [candidateId], opinion: text,
      });
      toast('修改意见已保存，后台重新整理', 'ok');
      closeSheet('candidate-sheet');
      onChange && onChange();
    } catch (err) {
      toastError(err);
      if (err instanceof ApiError && err.conflict) closeSheet('candidate-sheet');
    } finally {
      feedbackSubmit.disabled = false;
    }
  });

  /* --- secondary actions --- */
  const split = h('button', { id: 'cand-split', type: 'button', onclick: async () => {
    const copy = JSON.parse(JSON.stringify(cand));
    copy.id = uuid();
    copy.selected = false;
    copy.saved = false;
    copy.feedback_history = cand.feedback_history || [];
    draft.candidates.push(copy);
    markDraftDirty(batchId);
    await syncBatch(batchId);
    toast('已拆分出一条，共享原照片', 'ok');
    closeSheet('candidate-sheet');
    onChange && onChange();
  } }, '拆分一条');
  const del = h('button', { id: 'cand-delete', class: 'danger', type: 'button', onclick: async () => {
    if (cand.saved) { toast('已入库的候选不能删除', 'err'); return; }
    draft.candidates = draft.candidates.filter(c => c.id !== candidateId);
    markDraftDirty(batchId);
    await syncBatch(batchId);
    toast('已删除该候选', 'ok');
    closeSheet('candidate-sheet');
    onChange && onChange();
  } }, '删除此条');

  /* --- primary actions --- */
  const close = h('button', { id: 'cand-close', class: 'btn', type: 'button', onclick: () => closeSheet('candidate-sheet') }, '关闭');
  const feedback = h('button', { id: 'cand-feedback', class: 'btn', type: 'button', onclick: () => {
    feedbackForm.classList.toggle('hidden');
    if (!feedbackForm.classList.contains('hidden')) opinion.focus();
  } }, '识别有误');
  const commit = h('button', { id: 'cand-commit', class: 'btn primary', type: 'button' }, '确认入库');
  commit.addEventListener('click', async () => {
    readFields();
    if (cand.precision !== 'unknown' && (cand.quantity === null || Number.isNaN(cand.quantity))) {
      toast('请填写数量，或把精度改为未知', 'err');
      return;
    }
    if (!cand.unit || !cand.unit.trim()) { toast('请填写单位', 'err'); return; }
    commit.disabled = true;
    try {
      for (const c of draft.candidates) c.selected = c.id === candidateId;
      console.log('[dbg] posting commit', batchId, draft.candidates.length);
      const { data: updated } = await api.post(`/api/batches/${batchId}/commit`, {
        operation_id: uuid(), version: draft.version, candidates: draft.candidates,
      });
      console.log('[dbg] commit ok');
      const { kv } = await import('./db.js');
      await kv.del(`batch-review:${batchId}`).catch(() => {});
      const idx = state.batches.findIndex(b => b.id === batchId);
      if (idx >= 0) state.batches[idx] = updated;
      refreshReviewBadge();
      toast('已入库', 'ok');
      closeSheet('candidate-sheet');
      onChange && onChange();
    } catch (err) {
      toastError(err);
      if (err instanceof ApiError && err.conflict) { closeSheet('candidate-sheet'); onChange && onChange(); }
    } finally {
      commit.disabled = false;
    }
  });

  openSheet('candidate-sheet', {
    title: '核对',
    body: [
      photos,
      h('div', { class: 'form-section' },
        h('label', { class: 'field' }, h('span', {}, '名称'), name),
        h('label', { class: 'field' }, h('span', {}, '存放位置'), location),
        h('div', { class: 'qty-row' },
          h('label', { class: 'field' }, h('span', {}, '数量精度'), precisionSeg),
          h('label', { class: 'field' }, h('span', {}, '数量'), quantity),
          h('label', { class: 'field' }, h('span', {}, '单位'), unit)),
        h('div', { class: 'quick-row' }, oneChip),
        h('div', { class: 'two-row' },
          h('label', { class: 'field' }, h('span', {}, '分类'), category),
          h('label', { class: 'field' }, h('span', {}, '型号'), model)),
        h('label', { class: 'field' }, h('span', {}, '实物状态'), condition),
        h('label', { class: 'field' }, h('span', {}, '备注'), notes)),
      historyBox,
      feedbackForm,
      h('div', { class: 'link-row' }, split, del),
    ],
    foot: [close, feedback, commit],
    onClose: () => { readFields(); markDraftDirty(batchId); onChange && onChange(); },
  });
}

export function deleteUnsavedCandidate() { /* handled in-sheet; exported for symmetry */ }
