// 待整理: compact checklist across batches; one candidate expands inline at a time.
import { api } from './api.js';
import { kvGet, kvSet, kvDel } from './db.js';
import { emit, on } from './bus.js';
import { state, loadBatches, loadItems, loadLocations, photoImg, categoryList } from './data.js';
import { h, icon, replace, toast, pushLayer, dismissLayer, lightbox, autogrow, busy } from './ui.js';
import {
  BATCH_BUSY, reviewRows, linkedRows, feedbackFor, busyFeedback, reconcileBatch, candidatePayload, mergeCandidates,
  splitCandidate, formatQuantity, validateQuantity, uuid, CONDITIONS, locationPath, relativeTime, linkedToInventory,
} from './logic.js';
import { locationButton } from './pickers.js';
import { photoURL } from './api.js';

const local = new Map();     // batchId -> {base, candidates, dirty}
const loadedLocal = new Set();
const saveTimers = new Map();
const inflight = new Set();
const feedbackOps = new Map(); // key -> operation id, reused when retrying the same opinion
let tab = 'todo';
let expanded = null;          // {batchId, id, layer, composer}
let focusBatch = null;
let root, go, openItem;

const key = id => `batch-review:${id}`;

export function candidatesFor(batch) {
  return local.get(batch.id)?.candidates || batch.candidates;
}

export function pendingCount() {
  return reviewRows(state.batches, candidatesFor).length + state.batches.filter(b => b.status !== 'ready').length;
}

// Load local drafts once per batch, then reconcile with the server copy.
export async function syncLocal() {
  for (const b of state.batches) {
    if (!loadedLocal.has(b.id)) {
      loadedLocal.add(b.id);
      try { const saved = await kvGet(key(b.id)); if (saved) local.set(b.id, saved); } catch { /* ignore */ }
    }
    if (b.status !== 'ready') continue;
    const before = local.get(b.id);
    const next = reconcileBatch(before, b);
    if (next.replaced) toast('批次已在别处更新，已载入最新内容', { kind: 'warn' });
    delete next.replaced;
    local.set(b.id, next);
    if (next !== before) kvSet(key(b.id), next).catch(() => {});
  }
  emit('review-count');
}

function batchById(id) { return state.batches.find(b => b.id === id); }

function edit(batchId, mutate, { immediate = false } = {}) {
  const l = local.get(batchId);
  l.candidates = mutate(l.candidates.map(c => ({ ...c })));
  l.dirty = true;
  l.edits = (l.edits || 0) + 1;
  kvSet(key(batchId), l).catch(() => toast('本机保存失败', { kind: 'error' }));
  clearTimeout(saveTimers.get(batchId));
  saveTimers.set(batchId, setTimeout(() => flush(batchId).catch(() => {}), immediate ? 0 : 1500));
  emit('review-count');
}

function invalidRows(candidates) {
  return candidates.filter(c => !c.saved && (validateQuantity(c) || !c.location_id || !c.photos.length));
}

// Push local edits to the server. Invalid rows stay local until fixed.
export async function flush(batchId) {
  clearTimeout(saveTimers.get(batchId));
  const l = local.get(batchId);
  const b = batchById(batchId);
  if (!l?.dirty || !b || b.status !== 'ready' || busyFeedback(b)) return;
  if (invalidRows(l.candidates).length) return;
  const edits = l.edits;
  try {
    const res = await api(`/api/batches/${batchId}`, { method: 'PUT', body: { version: l.base, candidates: candidatePayload(l.candidates) } });
    replaceBatch(res);
    l.base = res.version;
    if (l.edits === edits) { l.dirty = false; l.candidates = res.candidates; }
    kvSet(key(batchId), l).catch(() => {});
  } catch (e) {
    if (e.status === 409) {
      const fresh = await api(`/api/batches/${batchId}`).catch(() => null);
      if (fresh) { replaceBatch(fresh); local.set(batchId, { base: fresh.version, candidates: fresh.candidates, dirty: false }); kvSet(key(batchId), local.get(batchId)); toast(e.message || '批次已更新，已载入最新内容', { kind: 'warn' }); render(); }
    }
    throw e;
  }
}

export function flushAll() {
  for (const [id, l] of local) if (l.dirty) flush(id).catch(() => {});
}

function replaceBatch(batch) {
  const i = state.batches.findIndex(b => b.id === batch.id);
  if (i >= 0) state.batches[i] = batch; else state.batches.unshift(batch);
}

async function commit(batchId, ids) {
  if (inflight.has(batchId)) return;
  const l = local.get(batchId);
  const remember = new Map(l.candidates.map(c => [c.id, c.selected]));
  const candidates = l.candidates.map(c => ({ ...c, selected: !c.saved && ids.includes(c.id) }));
  const bad = invalidRows(candidates);
  if (bad.length) {
    const target = bad[0];
    toast(`「${target.name || '未命名'}」${validateQuantity(target) || '缺少位置'}`, { kind: 'warn' });
    if (!expanded || expanded.id !== target.id) expand(batchId, target.id);
    return;
  }
  const body = { version: l.base, candidates: candidatePayload(candidates) };
  const pendingKey = `batch-commit:${batchId}`;
  const pending = await kvGet(pendingKey).catch(() => null);
  const operation_id = pending && JSON.stringify(pending.body.candidates) === JSON.stringify(body.candidates) ? pending.operation_id : uuid();
  const sent = pending?.operation_id === operation_id ? pending.body : body;
  await kvSet(pendingKey, { operation_id, body: sent }).catch(() => {});
  inflight.add(batchId);
  render();
  try {
    const res = await api(`/api/batches/${batchId}/commit`, { method: 'POST', body: { ...sent, operation_id } });
    await kvDel(pendingKey).catch(() => {});
    replaceBatch(res);
    // Keep the user's other checkmarks: the commit body only selected the rows being stored.
    const next = { base: res.version, dirty: false, candidates: res.candidates.map(c => (c.saved ? c : { ...c, selected: !!remember.get(c.id) && !ids.includes(c.id) })) };
    next.dirty = next.candidates.some(c => c.selected);
    local.set(batchId, next);
    kvSet(key(batchId), next).catch(() => {});
    if (next.dirty) flush(batchId).catch(() => {});
    const n = res.candidates.filter(c => ids.includes(c.id) && c.saved).length;
    toast(`已入库 ${n} 件`, { kind: 'ok', action: n === 1 ? { label: '查看', run: () => openItem(ids[0]) } : undefined });
    loadItems().catch(() => {});
    loadLocations().catch(() => {});
  } catch (e) {
    if (e.status && e.status !== 0) await kvDel(pendingKey).catch(() => {});
    if (e.status === 409) await loadBatches().then(syncLocal).catch(() => {});
    toast(e.message, { kind: 'error' });
    throw e;
  } finally {
    inflight.delete(batchId);
    emit('review-count');
    render();
  }
}

async function sendFeedback(batchId, ids, opinion) {
  await flush(batchId);
  const opKey = `${batchId}|${ids.join(',')}|${opinion}`;
  if (!feedbackOps.has(opKey)) feedbackOps.set(opKey, uuid());
  const l = local.get(batchId);
  const res = await api(`/api/batches/${batchId}/feedback`, { method: 'POST', body: { version: l.base, candidate_ids: ids, opinion, operation_id: feedbackOps.get(opKey) } });
  feedbackOps.delete(opKey);
  replaceBatch(res);
  local.set(batchId, { base: res.version, candidates: res.candidates, dirty: false });
  kvSet(key(batchId), local.get(batchId)).catch(() => {});
  emit('batches-busy');
}

async function manual(batchId) {
  const res = await api(`/api/batches/${batchId}/manual`, { method: 'POST', body: {} });
  replaceBatch(res);
  await syncLocal();
  render();
}

async function retryBatch(batchId) {
  const res = await api(`/api/batches/${batchId}/retry`, { method: 'POST', body: {} });
  replaceBatch(res);
  emit('batches-busy');
  render();
}

// ---------- expansion (history-backed so the back gesture collapses it) ----------
function expand(batchId, id) {
  if (expanded?.id === id) return;
  if (expanded) { const prev = expanded; expanded = null; dismissLayer(prev.layer); }
  const entry = { batchId, id, composer: false };
  entry.layer = pushLayer(() => { if (expanded === entry) { expanded = null; flush(batchId).catch(() => {}); render(); } });
  expanded = entry;
  render();
  requestAnimationFrame(() => root.querySelector(`[data-cid="${id}"]`)?.scrollIntoView({ block: 'start', behavior: 'smooth' }));
}

function collapse() { if (expanded) dismissLayer(expanded.layer); }

function nextAfter(batchId, id) {
  const rows = reviewRows(state.batches, candidatesFor);
  const i = rows.findIndex(r => r.candidate.id === id);
  return rows.slice(i + 1).find(r => !feedbackFor(r.batch, r.candidate.id) || !['queued', 'running'].includes(feedbackFor(r.batch, r.candidate.id).status));
}

// ---------- rendering ----------
function thumb(c, cls = '') {
  return h(`div.ph${cls ? '.' + cls : ''}`, c.photos[0] ? photoImg(c.photos[0]) : icon('image'));
}

function qtyText(c) {
  return formatQuantity(c);
}

function processingCard(b) {
  const failed = b.status === 'failed';
  const loc = state.index.get(b.location_id);
  const pct = Math.round((b.progress / b.photos.length) * 100);
  return h('div.proc-card', { dataset: { batch: b.id }, class: failed ? 'failed' : '' },
    h('div.proc-strip', b.photos.slice(0, 4).map(p => h('div.ph', photoImg(p)))),
    h('div.proc-main',
      h('div.proc-title', failed ? h('b.err-text', '整理失败') : h('b', b.status === 'queued' ? '排队中' : '整理中'),
        h('span.muted', ` ${b.progress}/${b.photos.length} 张 · ${loc?.name || ''}`)),
      failed ? h('p.small.err-text', b.error || '') : h('div.bar', h('i', { style: { width: `${Math.max(pct, 4)}%` } })),
      h('div.proc-actions',
        failed ? h('button.btn.small', { type: 'button', on: { click: e => busy(e.currentTarget, () => retryBatch(b.id).catch(err => toast(err.message, { kind: 'error' })))() } }, icon('refresh'), '重试') : null,
        h('button.btn.small.ghost', { type: 'button', dataset: { manual: b.id }, on: { click: e => busy(e.currentTarget, () => manual(b.id).catch(err => toast(err.message, { kind: 'error' })))() } }, '手动整理'))));
}

function rowStatus(b, c) {
  const job = feedbackFor(b, c.id);
  if (job && (job.status === 'queued' || job.status === 'running')) return { busy: true, el: h('span.badge.busy', h('span.spinner.sm'), '重新整理中') };
  if (job && job.status === 'failed') return { failed: job, el: h('span.badge.err', '重新整理失败') };
  if (validateQuantity(c)) return { el: h('span.badge.warn', '缺数量') };
  return { el: null };
}

function candidateRow(b, c) {
  const st = rowStatus(b, c);
  const isOpen = expanded?.id === c.id;
  const checkbox = h('button.check', { type: 'button', role: 'checkbox', 'aria-checked': String(!!c.selected), 'aria-label': `勾选 ${c.name}`, disabled: !!st.busy,
    on: { click: () => { edit(b.id, cs => cs.map(x => (x.id === c.id ? { ...x, selected: !x.selected } : x))); render(true); } } }, icon('check'));
  const meta = [c.category?.split('/').pop(), qtyText(c)].filter(Boolean).join(' · ');
  const loc = c.location_id !== b.location_id ? state.index.get(c.location_id)?.name : null;
  const head = h('div.row-main', { role: 'button', tabindex: '0', on: { click: () => (st.busy ? null : isOpen ? collapse() : expand(b.id, c.id)) } },
    thumb(c, 'row-thumb'),
    h('div.row-text', h('b.row-name', c.name || '未命名'), h('span.row-meta', meta, loc ? h('span', ` · ${loc}`) : null)),
    st.el || (isOpen ? null : icon('right', 'chev')));
  const row = h('li.cand', { class: [isOpen ? 'open' : '', c.selected ? 'checked' : '', st.busy ? 'busy' : ''].join(' '), dataset: { cid: c.id } }, h('div.row', checkbox, head));
  if (st.failed) {
    row.append(h('div.row-fail', h('span', st.failed.error || '重新整理失败'),
      h('button.btn.small', { type: 'button', on: { click: e => busy(e.currentTarget, () => sendFeedback(b.id, st.failed.candidate_ids.filter(id => candidatesFor(b).some(x => x.id === id && !x.saved)), st.failed.opinion).then(render).catch(err => toast(err.message, { kind: 'error' })))() } }, '重试')));
  }
  if (isOpen) row.append(editor(b, c));
  return row;
}

function editor(b, c) {
  const set = patch => edit(b.id, cs => cs.map(x => (x.id === c.id ? { ...x, ...patch } : x)));
  const photos = h('div.photo-strip', c.photos.map((p, i) => h('button.ph', { type: 'button', 'aria-label': `查看照片 ${i + 1}`, on: { click: () => lightbox(c.photos.map(x => photoURL(x)), i) } }, photoImg(p))));
  const name = h('input.name-input', { type: 'text', value: c.name, maxlength: '150', 'aria-label': '名称', placeholder: '名称' });
  name.addEventListener('input', () => set({ name: name.value }));

  const qty = quantityEditor(c, set);
  const loc = locationButton(() => local.get(b.id).candidates.find(x => x.id === c.id)?.location_id, v => { set({ location_id: v }); }, { includeArchived: false });
  const category = h('input', { type: 'text', value: c.category, list: categoryList(), maxlength: '80', placeholder: '分类' });
  category.addEventListener('input', () => set({ category: category.value }));
  const model = h('input', { type: 'text', value: c.model, maxlength: '150', placeholder: '型号' });
  model.addEventListener('input', () => set({ model: model.value }));
  const condition = h('select', { 'aria-label': '实物状态' }, Object.entries(CONDITIONS).map(([v, t]) => h('option', { value: v, selected: c.condition === v }, t)));
  condition.addEventListener('change', () => set({ condition: condition.value }));
  const notes = autogrow(h('textarea', { rows: 2, value: c.notes, maxlength: '5000', placeholder: '备注' }));
  notes.addEventListener('input', () => set({ notes: notes.value }));

  const others = candidatesFor(b).filter(x => x.selected && x.id !== c.id && !x.saved);
  let actions;
  if (expanded?.composer) {
    const opinion = autogrow(h('textarea.opinion', { rows: 2, maxlength: '2000', placeholder: '哪里不对？如：这两条是同一块板子的正反面' }));
    const send = h('button.btn.primary', { type: 'button' }, '重新整理');
    send.onclick = busy(send, async () => {
      if (!opinion.value.trim()) { opinion.focus(); return; }
      try {
        await sendFeedback(b.id, [c.id, ...others.map(x => x.id)], opinion.value.trim());
        toast('已提交，后台重新整理', { kind: 'ok' });
        collapse();
      } catch (e) { toast(e.message, { kind: 'error' }); }
    });
    actions = h('div.composer', opinion,
      others.length ? h('p.small.muted', `连同已勾选的 ${others.length} 条一起`) : null,
      h('div.actions', h('button.btn.ghost', { type: 'button', on: { click: () => { expanded.composer = false; render(); } } }, '取消'), send));
    setTimeout(() => opinion.focus(), 50);
  } else {
    const confirm = h('button.btn.primary#review-confirm', { type: 'button', disabled: inflight.has(b.id) }, icon('check'), '确认入库');
    confirm.onclick = busy(confirm, async () => {
      const next = nextAfter(b.id, c.id);
      try { await commit(b.id, [c.id]); } catch { return; }
      collapse();
      if (next) setTimeout(() => expand(next.batch.id, next.candidate.id), 60);
    });
    actions = h('div.actions.three',
      h('button.btn.ghost', { type: 'button', on: { click: collapse } }, '关闭'),
      h('button.btn', { type: 'button', on: { click: () => { expanded.composer = true; render(); } } }, '识别有误'),
      confirm);
  }

  return h('div.editor', photos,
    name,
    qty,
    h('label.mini', h('span', '位置'), loc),
    h('label.mini', h('span', '分类'), category),
    h('div.grid2', h('label.mini', h('span', '型号'), model), h('label.mini', h('span', '状态'), condition)),
    h('label.mini', h('span', '备注'), notes),
    h('div.tools',
      h('button.link', { type: 'button', on: { click: () => { const id = uuid(); edit(b.id, cs => { const i = cs.findIndex(x => x.id === c.id); cs.splice(i + 1, 0, splitCandidate(c, id)); return cs; }); toast('已拆出一条，共用照片'); render(); } } }, icon('split'), '拆出一条'),
      h('button.link.danger', { type: 'button', on: { click: () => { collapse(); edit(b.id, cs => cs.filter(x => x.id !== c.id), { immediate: true }); toast('已删除这条候选'); render(); } } }, icon('trash'), '删除')),
    actions);
}

export function quantityEditor(x, set) {
  const wrap = h('div.qty');
  const draw = v => {
    const precision = h('div.seg.seg-sm', { role: 'radiogroup', 'aria-label': '数量精度' },
      Object.entries({ exact: '精确', estimate: '约', unknown: '未知' }).map(([p, t]) => h('button', { type: 'button', role: 'radio', 'aria-checked': String(v.precision === p), dataset: { value: p },
        on: { click: () => { const patch = { precision: p }; if (p === 'unknown') patch.quantity = null; else if (v.quantity === null || v.quantity === undefined) patch.quantity = ''; apply(patch); } } }, t)));
    const n = h('input.qty-n', { type: 'number', inputmode: 'decimal', min: '0', step: 'any', 'aria-label': '数量', value: v.quantity ?? '', disabled: v.precision === 'unknown', placeholder: v.precision === 'unknown' ? '—' : '数量' });
    n.addEventListener('input', () => apply({ quantity: n.value === '' ? '' : Number(n.value) }, false));
    const unit = h('input.qty-unit', { type: 'text', 'aria-label': '单位', value: v.unit || '件', maxlength: '20' });
    unit.addEventListener('input', () => apply({ unit: unit.value }, false));
    const one = h('button.chip', { type: 'button', on: { click: () => apply({ precision: 'exact', quantity: 1, unit: '件' }) } }, '1 件');
    replace(wrap, precision, h('div.qty-row', n, unit, one));
    if (v.precision !== 'unknown' && (v.quantity === '' || v.quantity === null)) n.classList.add('invalid');
  };
  let cur = { precision: x.precision, quantity: x.quantity, unit: x.unit };
  const apply = (patch, redraw = true) => { cur = { ...cur, ...patch }; set(patch); if (redraw) draw(cur); else wrap.querySelector('.qty-n')?.classList.toggle('invalid', cur.precision !== 'unknown' && (cur.quantity === '' || cur.quantity === null)); };
  draw(cur);
  return wrap;
}

function batchHeader(b, rows) {
  const loc = state.index.get(b.location_id);
  const all = rows.every(r => r.candidate.selected);
  return h('div.batch-head', { dataset: { batch: b.id }, class: focusBatch === b.id ? 'focus' : '' },
    h('span', h('b', loc ? loc.name : '未知位置'), h('span.muted', ` · ${relativeTime(b.created_at)}`), b.note ? h('span.muted', ` · ${b.note.slice(0, 18)}${b.note.length > 18 ? '…' : ''}`) : null),
    h('button.link', { type: 'button', on: { click: () => { const ids = new Set(rows.filter(r => !rowStatus(b, r.candidate).busy).map(r => r.candidate.id)); edit(b.id, cs => cs.map(c => (ids.has(c.id) ? { ...c, selected: !all } : c))); render(); } } }, all ? '取消全选' : '全选'));
}

function bulkBar(rows) {
  const selected = rows.filter(r => r.candidate.selected);
  const bar = document.getElementById('bulk-bar');
  if (!selected.length || tab !== 'todo') { bar.hidden = true; document.body.classList.remove('has-bulk'); return; }
  const batches = [...new Set(selected.map(r => r.batch.id))];
  const canMerge = selected.length > 1 && batches.length === 1;
  const commitBtn = h('button.btn.primary#bulk-commit', { type: 'button', disabled: batches.some(id => inflight.has(id)) }, `入库 ${selected.length} 件`);
  commitBtn.onclick = busy(commitBtn, async () => {
    collapse();
    for (const id of batches) {
      const ids = selected.filter(r => r.batch.id === id).map(r => r.candidate.id);
      try { await commit(id, ids); } catch { break; }
    }
  });
  const merge = h('button.btn#bulk-merge', { type: 'button', disabled: !canMerge, on: { click: () => {
    const id = batches[0];
    try {
      const merged = mergeCandidates(selected.map(r => r.candidate), uuid());
      const ids = new Set(selected.map(r => r.candidate.id));
      collapse();
      edit(id, cs => { const at = cs.findIndex(c => ids.has(c.id)); const rest = cs.filter(c => !ids.has(c.id)); rest.splice(at, 0, merged); return rest; }, { immediate: true });
      toast('已合并为一条，数量待确认');
      render();
    } catch (e) { toast(e.message, { kind: 'warn' }); }
  } } }, icon('merge'), '合并');
  replace(bar, h('span.bulk-n', `已选 ${selected.length}`), h('button.link', { type: 'button', on: { click: () => { for (const id of batches) edit(id, cs => cs.map(c => ({ ...c, selected: false }))); render(); } } }, '清除'), h('span.spacer'), merge, commitBtn);
  bar.hidden = false;
  document.body.classList.add('has-bulk');
}

export function render(force = false) {
  if (!root) return;
  // Never rebuild under the user's cursor; the pending render runs when the editor collapses.
  const active = document.activeElement;
  if (!force && active && root.contains(active) && active.matches('input, textarea, select')) return;
  const rows = reviewRows(state.batches, candidatesFor);
  const links = linkedRows(state.batches);
  const processing = state.batches.filter(b => b.status !== 'ready');
  if (tab === 'linked' && !links.length) tab = 'todo';
  const tabs = links.length ? h('div.seg.tabs', { role: 'tablist' },
    h('button', { type: 'button', role: 'tab', 'aria-selected': String(tab === 'todo'), on: { click: () => { tab = 'todo'; render(); } } }, `待核对 ${rows.length}`),
    h('button', { type: 'button', role: 'tab', 'aria-selected': String(tab === 'linked'), on: { click: () => { tab = 'linked'; collapse(); render(); } } }, `已在库存 ${links.length}`)) : null;

  let body;
  if (tab === 'linked') {
    body = h('ul.list.linked', links.map(r => h('li', h('button.row-main', { type: 'button', on: { click: () => openItem(r.item.id) } },
      h('div.ph.row-thumb', photoImg(r.photo)), h('div.row-text', h('b.row-name', r.item.name), h('span.row-meta', '照片已在库存')), icon('right', 'chev')))));
  } else {
    const groups = new Map();
    for (const r of rows) { if (!groups.has(r.batch.id)) groups.set(r.batch.id, []); groups.get(r.batch.id).push(r); }
    body = h('div.groups', [...groups.values()].map(g => h('section.group', batchHeader(g[0].batch, g), h('ul.list', g.map(r => candidateRow(r.batch, r.candidate))))));
    if (!rows.length && !processing.length) body = h('div.empty', icon('inbox', 'empty-icon'), h('p', '没有待整理的物品'), h('button.btn', { type: 'button', on: { click: () => go('collect') } }, icon('camera'), '去收集'));
  }
  replace(root, tabs, processing.length ? h('div.proc-list', processing.map(processingCard)) : null, body);
  bulkBar(rows);
  if (focusBatch) {
    const el = root.querySelector(`[data-batch="${focusBatch}"]`);
    if (el) { el.scrollIntoView({ block: 'start' }); focusBatch = null; }
  }
}

export function show({ focus } = {}) {
  if (focus) focusBatch = focus;
  render();
}

export function hide() {
  collapse();
  document.getElementById('bulk-bar').hidden = true;
  document.body.classList.remove('has-bulk');
  flushAll();
}

export function mount(el, navigate, itemOpener) {
  root = el;
  go = navigate;
  openItem = itemOpener;
  on('locations', () => { if (!expanded) render(); });
}

export { linkedToInventory };
