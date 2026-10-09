// Review view: compact queue grouped by batch, multi-select commit/merge, linked tab,
// local draft autosave (IndexedDB `batch-review:<id>` + debounced PUT with version).

import { h, clear, uuid, fmtQuantity, debounce } from './util.js';
import { kv } from './db.js';
import { api, ApiError } from './api.js';
import { toast, toastError } from './components.js';
import { state, loadBatches, loadItems, loadShowcases, locationById, locationPath, watchPhoto, navigate } from './main.js';
import { openCandidateSheet, deleteUnsavedCandidate } from './view-candidate.js';

let els = null;
let tab = 'pending'; // pending | linked
const selected = new Map(); // batchId -> Set<candidateId>
const localDrafts = new Map(); // batchId -> { candidates, version, dirty }
const saving = new Map();

export function refreshReviewBadge() {
  const badge = document.getElementById('tab-review-badge');
  if (!badge) return;
  const count = state.batches.reduce((n, b) => n + (b.candidates || []).filter(c => !c.saved).length, 0);
  badge.textContent = count || '';
  badge.classList.toggle('hidden', !count);
}

export function getBatchDraft(batch) {
  const existing = localDrafts.get(batch.id);
  const serverIds = (batch.candidates || []).map(c => c.id).join(',');
  const localIds = existing ? existing.candidates.map(c => c.id).join(',') : null;
  // Adopt the server snapshot unless the user has unsynced local edits for this exact version.
  if (!existing || (!existing.dirty && (existing.version !== batch.version || localIds !== serverIds))) {
    localDrafts.set(batch.id, { candidates: JSON.parse(JSON.stringify(batch.candidates || [])), version: batch.version, dirty: false });
  }
  return localDrafts.get(batch.id);
}

export async function restoreReviewDrafts() {
  for (const batch of state.batches) {
    const saved = await kv.get(`batch-review:${batch.id}`).catch(() => null);
    if (saved && saved.version === batch.version && Array.isArray(saved.candidates)) {
      localDrafts.set(batch.id, { candidates: saved.candidates, version: batch.version, dirty: true });
    }
  }
}

export function markDraftDirty(batchId, { sync = true } = {}) {
  const draft = localDrafts.get(batchId);
  if (!draft) return;
  draft.dirty = true;
  kv.set(`batch-review:${batchId}`, { version: draft.version, candidates: draft.candidates }).catch(() => {});
  if (sync) syncBatchDebounced(batchId);
}

const syncers = new Map();
function syncBatchDebounced(batchId) {
  if (!syncers.has(batchId)) syncers.set(batchId, debounce(() => syncBatch(batchId), 1500));
  syncers.get(batchId)();
}

export async function syncBatch(batchId) {
  const draft = localDrafts.get(batchId);
  if (!draft || !draft.dirty || saving.get(batchId)) return;
  saving.set(batchId, true);
  try {
    const { data: updated } = await api.put(`/api/batches/${batchId}`, { version: draft.version, candidates: draft.candidates });
    draft.version = updated.version;
    draft.dirty = false;
    draft.candidates = JSON.parse(JSON.stringify(updated.candidates));
    await kv.del(`batch-review:${batchId}`).catch(() => {});
    replaceBatch(updated);
  } catch (err) {
    if (err instanceof ApiError && err.conflict) {
      // Server version wins; keep a copy of local state in IndexedDB for reference.
      toast('批次已在别处更新，以服务器为准', 'err');
      await refreshBatch(batchId);
    } else {
      toastError(err);
    }
  } finally {
    saving.set(batchId, false);
  }
}

function replaceBatch(updated) {
  const idx = state.batches.findIndex(b => b.id === updated.id);
  if (idx >= 0) state.batches[idx] = updated;
  localDrafts.set(updated.id, { candidates: JSON.parse(JSON.stringify(updated.candidates || [])), version: updated.version, dirty: false });
  refreshReviewBadge();
  if (els) renderList();
}

async function refreshBatch(batchId) {
  const batch = await api.get(`/api/batches/${batchId}`);
  await kv.del(`batch-review:${batchId}`).catch(() => {});
  replaceBatch(batch);
}

/* ---------- render ---------- */
export async function renderReview(root) {
  clear(root);
  try { await loadBatches(); } catch (err) { toastError(err); }
  await restoreReviewDrafts();
  refreshReviewBadge();

  const pendingCount = state.batches.reduce((n, b) => n + (b.candidates || []).filter(c => !c.saved).length, 0);
  const linkedCount = state.batches.reduce((n, b) => n + Object.keys(b.existing_links || {}).length, 0);
  const tabs = h('div', { class: 'review-tabs' },
    h('button', { id: 'review-tab-pending', class: `chip ${tab === 'pending' ? 'on' : ''}`, type: 'button', onclick: () => { tab = 'pending'; renderReview(root); } }, `待核对 ${pendingCount || ''}`),
    h('button', { id: 'review-tab-linked', class: `chip ${tab === 'linked' ? 'on' : ''}`, type: 'button', onclick: () => { tab = 'linked'; renderReview(root); } }, `已关联库存 ${linkedCount || ''}`));
  const list = h('div', { id: 'review-list' });
  const refresh = h('button', { id: 'review-refresh', class: 'btn ghost sm', type: 'button', onclick: () => renderReview(root) }, '刷新');
  const actionbar = h('div', { id: 'review-actionbar', class: 'hidden' });

  els = { root, list, actionbar };
  root.append(
    h('div', { class: 'view-head' }, h('h1', {}, '待整理'), h('div', { class: 'spacer' }), refresh),
    tabs, list, actionbar);
  renderList();
}

function renderList() {
  if (!els) return;
  clear(els.list);
  if (tab === 'linked') { renderLinked(); renderActionbar(); return; }
  const blocks = [];
  for (const batch of state.batches) {
    const draft = getBatchDraft(batch);
    const pending = draft.candidates.filter(c => !c.saved);
    const working = batch.status !== 'ready';
    if (!pending.length && !working && !(batch.feedback || []).some(f => f.status === 'queued' || f.status === 'running')) continue;
    blocks.push(batchBlock(batch, draft, pending));
  }
  if (!blocks.length) {
    els.list.append(h('div', { class: 'empty' }, h('span', { class: 'glyph' }, '✓'), h('p', {}, '都整理完了'), h('button', { class: 'btn soft sm', type: 'button', onclick: () => navigate('collect') }, '去收集')));
  } else {
    els.list.append(...blocks);
  }
  renderActionbar();
}

function batchBlock(batch, draft, pending) {
  const head = h('div', { class: 'batch-head', dataset: { batchId: batch.id } });
  const when = (batch.created_at || '').slice(5, 16).replace('T', ' ');
  const locName = batch.location_id ? (locationById(batch.location_id)?.name || '位置已删除') : '';
  head.append(h('span', {}, `${when} · ${locName} · ${(batch.photos || []).length} 张`), h('span', { class: 'spacer' }));

  const feedbackActive = (batch.feedback || []).find(f => f.status === 'queued' || f.status === 'running');
  const feedbackFailed = (batch.feedback || []).filter(f => f.status === 'failed').slice(-1)[0];
  if (batch.status === 'queued' || batch.status === 'running' || batch.status === 'retrying') {
    head.append(h('span', {}, `整理中 ${batch.progress || 0}/${(batch.photos || []).length}`),
      h('progress', { max: (batch.photos || []).length || 1, value: batch.progress || 0 }),
      h('button', { class: 'btn ghost sm', type: 'button', onclick: async () => {
        try { const { data } = await api.post(`/api/batches/${batch.id}/manual`); replaceBatch(data); toast('已转为手动整理', 'ok'); }
        catch (err) { toastError(err); }
      } }, '转手动'));
    scheduleRefresh();
  } else if (batch.status === 'failed') {
    head.append(h('span', { class: 'tag err' }, '整理失败'),
      h('button', { class: 'btn ghost sm', type: 'button', onclick: async () => {
        try { await api.post(`/api/batches/${batch.id}/retry`); toast('已重新排队', 'ok'); renderReview(els.root); }
        catch (err) { toastError(err); }
      } }, '重试'));
  }
  if (feedbackActive) { head.append(h('span', { class: 'tag warn' }, '重新整理中')); scheduleRefresh(); }
  if (feedbackFailed) head.append(h('span', { class: 'tag err', title: feedbackFailed.error || '' }, '重新整理失败'));

  const rows = pending.map(c => reviewRow(batch, draft, c));
  return h('div', { class: 'batch-block' }, head, ...rows);
}

let refreshTimer = null;
function scheduleRefresh() {
  if (refreshTimer) return;
  refreshTimer = setTimeout(async () => {
    refreshTimer = null;
    if (!els || !els.root.isConnected || els.root.classList.contains('hidden')) return;
    try { await loadBatches(); await restoreReviewDrafts(); renderList(); refreshReviewBadge(); } catch { /* keep quiet */ }
  }, 3000);
}

function reviewRow(batch, draft, cand) {
  const checked = selected.get(batch.id)?.has(cand.id) || cand.selected || false;
  if (cand.selected) {
    if (!selected.has(batch.id)) selected.set(batch.id, new Set());
    selected.get(batch.id).add(cand.id);
  }
  const check = h('input', { type: 'checkbox', class: 'candidate-check', 'aria-label': '选择', checked });
  check.addEventListener('click', e => e.stopPropagation());
  check.addEventListener('change', () => {
    if (!selected.has(batch.id)) selected.set(batch.id, new Set());
    const set = selected.get(batch.id);
    if (check.checked) set.add(cand.id); else set.delete(cand.id);
    cand.selected = check.checked;
    markDraftDirty(batch.id);
    renderActionbar();
  });

  const thumb = h('span', { class: 'thumb' });
  const firstPhoto = (cand.photos || [])[0];
  if (firstPhoto) {
    const img = h('img', { src: `/photos/${firstPhoto}`, alt: cand.name || '候选照片', loading: 'lazy' });
    thumb.append(img);
    watchPhoto(firstPhoto, img);
  }
  const qty = cand.precision === 'unknown' ? '数量未知' : fmtQuantity(cand);
  const cat = cand.category || '未分类';
  const loc = cand.location_id ? (locationById(cand.location_id)?.name || '位置已删除') : locName_fallback(batch);
  const tags = [];
  if (cand.quantity_locked) tags.push(h('span', { class: 'tag warn' }, '数量待核'));
  if ((cand.feedback_history || []).length) tags.push(h('span', { class: 'tag' }, '有反馈'));
  const row = h('button', { class: 'review-row', type: 'button', dataset: { candidateId: cand.id, batchId: batch.id } },
    check, thumb,
    h('span', { class: 'main' },
      h('span', { class: 'name' }, cand.name || '待确认物品'),
      h('span', { class: 'meta' }, `${cat} · ${qty} · ${loc}`),
      tags.length ? h('span', { class: 'tags' }, tags) : null));
  row.addEventListener('click', () => openCandidateSheet(batch.id, cand.id, { onChange: () => { renderList(); } }));
  return row;
}

function locName_fallback(batch) { return batch.location_id ? (locationById(batch.location_id)?.name || '—') : '—'; }

function renderLinked() {
  const rows = [];
  for (const batch of state.batches) {
    for (const [photo, items] of Object.entries(batch.existing_links || {})) {
      for (const item of items) {
        const img = h('img', { src: `/photos/${photo}`, alt: item.name, loading: 'lazy' });
        watchPhoto(photo, img);
        rows.push(h('button', { class: 'review-row', type: 'button', dataset: { existingItem: item.id }, onclick: () => openLinkedItem(item.id) },
          h('span', { class: 'thumb' }, img),
          h('span', { class: 'main' },
            h('span', { class: 'name' }, item.name),
            h('span', { class: 'meta' }, '照片已关联库存，避免重复入库'))));
      }
    }
  }
  if (!rows.length) els.list.append(h('div', { class: 'empty' }, h('span', { class: 'glyph' }, '◎'), h('p', {}, '没有已关联库存的照片')));
  else els.list.append(...rows);
}

async function openLinkedItem(itemId) {
  const { openItemSheetById } = await import('./view-inventory.js');
  openItemSheetById(itemId);
}

/* ---------- multi-select actions ---------- */
function renderActionbar() {
  if (!els) return;
  const bar = els.actionbar;
  clear(bar);
  const picks = [];
  for (const [batchId, set] of selected) {
    const draft = localDrafts.get(batchId);
    if (!draft) { set.clear(); continue; }
    for (const candId of set) {
      const cand = draft.candidates.find(c => c.id === candId && !c.saved);
      if (cand) picks.push({ batchId, cand });
    }
  }
  if (!picks.length) { bar.classList.add('hidden'); return; }
  bar.classList.remove('hidden');
  const batchIds = new Set(picks.map(p => p.batchId));
  bar.append(
    h('span', { class: 'count', id: 'review-selected-count' }, `已选 ${picks.length} 件`),
    h('span', { class: 'spacer' }),
    h('button', { id: 'review-merge', class: 'btn ghost', type: 'button', disabled: picks.length < 2 || batchIds.size > 1, onclick: () => mergeSelected(picks) }, '合并为一条'),
    h('button', { id: 'review-commit', class: 'btn primary', type: 'button', onclick: () => commitSelected(picks) }, '确认入库'));
}

async function mergeSelected(picks) {
  const batchId = picks[0].batchId;
  if (picks.some(p => p.batchId !== batchId)) { toast('只能合并同一批的候选', 'err'); return; }
  const draft = localDrafts.get(batchId);
  const targets = picks.map(p => p.cand);
  if (targets.some(c => c.saved)) { toast('已入库的候选不能合并', 'err'); return; }
  const photos = [...new Set(targets.flatMap(c => c.photos || []))].slice(0, 8);
  const base = targets[0];
  const merged = {
    ...JSON.parse(JSON.stringify(base)),
    id: uuid(),
    name: targets.map(c => c.name).filter(Boolean).sort((a, b) => a.length - b.length)[0] || '待确认物品',
    photos,
    quantity: null,
    precision: 'unknown',
    unit: base.unit || '件',
    selected: false,
    saved: false,
    notes: [...new Set(targets.map(c => c.notes).filter(Boolean))].join('\n'),
  };
  draft.candidates = draft.candidates.filter(c => !targets.some(t => t.id === c.id));
  draft.candidates.push(merged);
  selected.get(batchId)?.clear();
  markDraftDirty(batchId);
  await syncBatch(batchId);
  toast('已合并为一条，数量重置为未知', 'ok');
  renderList();
}

async function commitSelected(picks) {
  const byBatch = new Map();
  for (const pick of picks) {
    if (!byBatch.has(pick.batchId)) byBatch.set(pick.batchId, []);
    byBatch.get(pick.batchId).push(pick.cand.id);
  }
  let committed = 0;
  for (const [batchId, candIds] of byBatch) {
    const draft = localDrafts.get(batchId);
    if (!draft) continue;
    const operationId = uuid(); // one per attempt; retries of THIS click reuse it
    for (const cand of draft.candidates) cand.selected = candIds.includes(cand.id);
    try {
      const { data: updated } = await api.post(`/api/batches/${batchId}/commit`, {
        operation_id: operationId, version: draft.version, candidates: draft.candidates,
      });
      committed += candIds.length;
      selected.get(batchId)?.clear();
      await kv.del(`batch-review:${batchId}`).catch(() => {});
      replaceBatch(updated);
    } catch (err) {
      if (err instanceof ApiError && err.conflict) {
        toast(err.message, 'err');
        await refreshBatch(batchId);
      } else {
        toastError(err);
      }
    }
  }
  if (committed) {
    toast(`${committed} 件已入库`, 'ok');
    loadItems().catch(() => {});
    loadShowcases().catch(() => {});
  }
  refreshReviewBadge();
  renderList();
}
