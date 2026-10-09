// Pure helpers shared by the views. No DOM access, so node --test can import them directly.

export const uuid = () => {
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
  const h = [...b].map(x => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
};

export const CONDITIONS = { untested: '待测试', usable: '可用', broken: '损坏', disposed: '已处理', incoming: '待发货' };
export const PRECISIONS = { exact: '精确', estimate: '约', unknown: '未知' };
export const MAX_ITEM_PHOTOS = 8;
export const MAX_BATCH_PHOTOS = 20;
export const NOTE_LIMIT = 1000;

const num = q => String(Number(q)).replace(/\.0+$/, '');

export function formatQuantity(x) {
  if (x.precision === 'unknown' || x.quantity === null || x.quantity === undefined) return '数量未知';
  return `${x.precision === 'estimate' ? '约 ' : ''}${num(x.quantity)} ${x.unit || '件'}`;
}

export const isCarry = loc => loc?.system_type === 'carry';
export const isUnlocated = loc => loc?.system_type === 'unlocated';

export function locationIndex(locations) {
  return new Map(locations.map(l => [l.id, l]));
}

export function locationPath(index, id) {
  const parts = [];
  const seen = new Set();
  let cur = index.get(id);
  while (cur && !seen.has(cur.id)) { seen.add(cur.id); parts.unshift(cur.name); cur = index.get(cur.parent_id); }
  return parts.join(' / ');
}

export function descendants(locations, id) {
  const out = new Set([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const l of locations) if (l.parent_id && out.has(l.parent_id) && !out.has(l.id)) { out.add(l.id); grew = true; }
  }
  return out;
}

// Depth-first order: system locations first, then user locations by creation order.
export function locationTree(locations, { archived = false } = {}) {
  const visible = locations.filter(l => archived || !l.archived);
  const ids = new Set(visible.map(l => l.id));
  const kids = new Map();
  for (const l of visible) {
    const parent = l.parent_id && ids.has(l.parent_id) ? l.parent_id : null;
    if (!kids.has(parent)) kids.set(parent, []);
    kids.get(parent).push(l);
  }
  const rank = l => (isCarry(l) ? 0 : isUnlocated(l) ? 1 : 2);
  for (const list of kids.values()) list.sort((a, b) => rank(a) - rank(b) || String(a.created_at).localeCompare(String(b.created_at)) || a.code.localeCompare(b.code));
  const out = [];
  const walk = (parent, depth) => {
    for (const l of kids.get(parent) || []) {
      out.push({ loc: l, depth, hasChildren: kids.has(l.id) });
      walk(l.id, depth + 1);
    }
  };
  walk(null, 0);
  return out;
}

// Count items per location including descendants.
export function totalCounts(locations) {
  const totals = new Map(locations.map(l => [l.id, l.count || 0]));
  const index = locationIndex(locations);
  for (const l of locations) {
    let p = index.get(l.parent_id);
    const seen = new Set([l.id]);
    while (p && !seen.has(p.id)) { seen.add(p.id); totals.set(p.id, totals.get(p.id) + (l.count || 0)); p = index.get(p.parent_id); }
  }
  return totals;
}

export function suggestCode(locations, parentId) {
  const parent = locations.find(l => l.id === parentId);
  const prefix = parent && !parent.is_system ? parent.code.replace(/[^A-Z0-9]/gi, '').slice(-3).toUpperCase() : 'L';
  const used = new Set(locations.map(l => l.code));
  for (let i = 1; i < 1000; i++) {
    const code = `${prefix}${String(i).padStart(2, '0')}`;
    if (!used.has(code)) return code;
  }
  return '';
}

export function searchText(item, index) {
  return [item.name, item.model, item.category, item.notes, locationPath(index, item.location_id)].join('\n').toLowerCase();
}

export function filterItems(items, { query = '', status = 'all', locationIds = null, index }) {
  const tokens = query.toLowerCase().split(/\s+/).filter(Boolean);
  return items.filter(item => {
    if (locationIds && !locationIds.has(item.location_id)) return false;
    if (status === 'pending' && item.identity !== 'pending') return false;
    if (status === 'usable' && item.condition !== 'usable') return false;
    if (status === 'unlocated' && !isUnlocated(index.get(item.location_id))) return false;
    if (status === 'all' && item.condition === 'disposed' && !tokens.length) return false;
    if (!tokens.length) return true;
    const text = searchText(item, index);
    return tokens.every(t => text.includes(t));
  });
}

const FIELD_LABELS = {
  name: '名称', location_id: '位置', quantity: '数量', precision: '数量', unit: '单位', category: '分类',
  model: '型号', condition: '状态', identity: '身份', notes: '备注', photos: '照片',
};

export function changedFields(before, after) {
  return Object.keys(FIELD_LABELS).filter(k => JSON.stringify(before[k] ?? null) !== JSON.stringify(after[k] ?? null));
}

export function autoReason(before, after) {
  const fields = changedFields(before, after);
  const parts = [];
  for (const k of fields) {
    let label;
    if (k === 'location_id') label = '移动位置';
    else if (k === 'identity') label = after.identity === 'confirmed' ? '确认身份' : '身份改为待确认';
    else if (k === 'condition') label = `状态改为${CONDITIONS[after.condition] || after.condition}`;
    else if (k === 'photos') {
      const added = after.photos.filter(p => !before.photos.includes(p)).length;
      const removed = before.photos.filter(p => !after.photos.includes(p)).length;
      label = added && removed ? '更换照片' : added ? `补充 ${added} 张照片` : removed ? `删除 ${removed} 张照片` : '调整照片顺序';
    } else label = `修改${FIELD_LABELS[k]}`;
    if (!parts.includes(label)) parts.push(label);
  }
  return parts.join('、') || '保存';
}

// Re-apply the user's edits on top of a newer server copy after a 409.
export function rebase(base, mine, latest) {
  const out = { ...latest };
  for (const k of changedFields(base, mine)) out[k] = mine[k];
  return out;
}

export const EDIT_FIELDS = ['name', 'location_id', 'quantity', 'precision', 'unit', 'category', 'model', 'condition', 'identity', 'notes', 'photos'];

export function validateQuantity(x) {
  if (x.precision === 'unknown') return null;
  if (x.quantity === null || x.quantity === '' || x.quantity === undefined || !(Number(x.quantity) >= 0)) return '请填写数量';
  if (!String(x.unit || '').trim()) return '请填写单位';
  return null;
}

export function normalizeFields(x) {
  const out = { ...x };
  if (out.precision === 'unknown') out.quantity = null;
  else if (out.quantity !== null && out.quantity !== '') out.quantity = Number(out.quantity);
  out.unit = String(out.unit || '').trim() || '件';
  return out;
}

// ---------- review queue ----------

export const BATCH_BUSY = new Set(['queued', 'running', 'retrying']);

export function linkedToInventory(candidate, batch) {
  const links = batch.existing_links || {};
  return candidate.photos.length > 0 && candidate.photos.every(p => links[p]);
}

export function feedbackFor(batch, candidateId) {
  const jobs = (batch.feedback || []).filter(j => j.candidate_ids.includes(candidateId) && j.status !== 'superseded');
  return jobs[jobs.length - 1] || null;
}

export function busyFeedback(batch) {
  return (batch.feedback || []).some(j => j.status === 'queued' || j.status === 'running');
}

// Rows waiting for review across batches, newest batch first.
export function reviewRows(batches, candidatesFor) {
  const rows = [];
  for (const b of batches) {
    if (b.status !== 'ready') continue;
    for (const c of candidatesFor(b)) {
      if (c.saved || linkedToInventory(c, b)) continue;
      rows.push({ batch: b, candidate: c });
    }
  }
  return rows;
}

export function linkedRows(batches) {
  const rows = [];
  const seen = new Set();
  for (const b of batches) {
    for (const [photo, items] of Object.entries(b.existing_links || {})) {
      for (const it of items) {
        const key = `${photo}:${it.id}`;
        if (seen.has(key)) continue;
        seen.add(key);
        rows.push({ batch: b, photo, item: it });
      }
    }
  }
  return rows;
}

export function mergeCandidates(rows, id) {
  const photos = [...new Set(rows.flatMap(r => r.photos))];
  if (photos.length > MAX_ITEM_PHOTOS) throw new Error(`合并后照片超过 ${MAX_ITEM_PHOTOS} 张`);
  const first = rows[0];
  const notes = [...new Set(rows.map(r => r.notes).filter(Boolean))].join('\n');
  return {
    ...first, id, photos, notes, quantity: null, precision: 'unknown',
    name: first.name, selected: false, saved: false, feedback_history: [],
  };
}

export function splitCandidate(row, id) {
  return { ...row, id, name: '', model: '', quantity: null, precision: 'unknown', unit: '件', notes: '', selected: false, saved: false, feedback_history: [] };
}

// Keep local edits unless the server moved on; server wins on newer versions.
export function reconcileBatch(local, server) {
  if (!local || local.base !== server.version && !local.dirty) return { base: server.version, candidates: server.candidates, dirty: false, replaced: false };
  if (local.base === server.version) {
    const saved = new Set(server.candidates.filter(c => c.saved).map(c => c.id));
    return { ...local, candidates: local.candidates.map(c => (saved.has(c.id) ? { ...c, saved: true, selected: false } : c)) };
  }
  return { base: server.version, candidates: server.candidates, dirty: false, replaced: true };
}

export function candidatePayload(candidates) {
  return candidates.map(c => {
    const out = {};
    for (const k of ['id', 'name', 'location_id', 'quantity', 'precision', 'unit', 'category', 'model', 'condition', 'identity', 'notes', 'photos', 'selected']) out[k] = c[k];
    return normalizeFields(out);
  });
}

// ---------- collect draft ----------

export function emptyDraft() {
  return { id: uuid(), batchId: uuid(), location_id: null, note: '', photos: [], conflict: null };
}

// Changing what would be submitted needs a new batch id; retries of unchanged content keep it.
export function touchDraft(draft) {
  return { ...draft, batchId: uuid(), conflict: null };
}

export function draftReady(draft) {
  return draft.photos.length > 0 && draft.photos.length <= MAX_BATCH_PHOTOS && !!draft.location_id && draft.photos.every(p => p.bytes !== false);
}

export function batchBody(draft) {
  const body = { id: draft.batchId, photos: [...new Set(draft.photos.map(p => p.uploaded))], location_id: draft.location_id };
  if (draft.note) body.note = draft.note;
  return body;
}

export function categoryOptions(table) {
  const out = [];
  for (const c of table) {
    if (!c.children.length) out.push(c.name);
    for (const child of c.children) out.push(`${c.name}/${child}`);
  }
  return out;
}

export function backgroundFor(category, darkSet, warmSet) {
  const top = String(category || '').split('/')[0];
  return darkSet.has(top) ? 'dark' : warmSet.has(top) ? 'warm' : 'studio';
}

export function relativeTime(iso, now = Date.now()) {
  const t = Date.parse(iso);
  if (!t) return '';
  const s = Math.round((now - t) / 1000);
  if (s < 60) return '刚刚';
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  const d = new Date(t);
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}
