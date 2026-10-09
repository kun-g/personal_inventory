'use strict';
/* 有物 · 库存浏览 + 物品详情/编辑
 * 依赖 core.js：api / on / emit / toast / switchView / registerView / openSheet /
 *   closeSheet / refresh / refreshItems / state / location / pathName / isUnlocated /
 *   locationOptions / fillLocationSelector / quantityText / conditionText / itemPhoto /
 *   loadCategorySuggestions / uid / escapeHTML / $ / $$
 * 依赖 photos.js：snapshotPhoto / photoBytes / photoBlob
 * 依赖 upload.js：uploadPhotoWithProgress
 *
 * 对外契约：全局函数 openItemDetail(id)，供待整理视图打开已入库物品的详情与编辑。
 */

(() => {

/* ---------- 图标（空态用，纯标记，非内联脚本） ---------- */
const ICON_SEARCH = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>';
const ICON_BOX = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 20 7.5v9L12 21l-8-4.5v-9L12 3Z"/><path d="M12 3v9"/><path d="M4 7.5 12 12l8-4.5"/><path d="M12 21v-9"/></svg>';

const STATUS_OPTIONS = [
  ['', '全部'],
  ['pending', '待确认'],
  ['usable', '可用'],
  ['unlocated', '未定位'],
];

const CONDITION_LABEL = { untested: '待测试', usable: '可用', broken: '损坏', disposed: '已处理', incoming: '待发货' };
const IDENTITY_LABEL = { pending: '待确认', confirmed: '已确认' };

/* ---------- 视图状态 ---------- */
const inventory = {
  root: null,
  query: '',
  status: '',
  locationFilter: '',
  scopeLocationId: null,
  off: [],
};

/* ============================================================
   列表
   ============================================================ */

function timeOf(item) {
  const t = Date.parse(item.created_at);
  return Number.isNaN(t) ? 0 : t;
}

function isWithin(locId, rootId) {
  let cur = locId;
  const seen = new Set();
  while (cur && !seen.has(cur)) {
    if (cur === rootId) return true;
    seen.add(cur);
    const l = findLocation(cur);
    if (!l) break;
    cur = l.parent_id;
  }
  return false;
}

function filteredItems() {
  const q = inventory.query.trim().toLowerCase();
  const scope = inventory.scopeLocationId;
  const locFilter = inventory.locationFilter;
  const status = inventory.status;

  const items = state.items.slice().sort((a, b) => timeOf(b) - timeOf(a));

  return items.filter((item) => {
    if (scope && !isWithin(item.location_id, scope)) return false;
    if (locFilter && item.location_id !== locFilter) return false;
    if (status === 'pending' && item.identity !== 'pending') return false;
    if (status === 'usable' && !(item.condition === 'usable' && item.identity === 'confirmed')) return false;
    if (status === 'unlocated' && !isUnlocated(item.location_id)) return false;
    if (q) {
      const hay = [
        item.name, item.model, item.category, item.notes,
        pathName(item.location_id),
        findLocation(item.location_id)?.code || '',
      ].join(' ').toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function stateBadge(item) {
  if (item.identity === 'pending') return '<span class="badge badge--amber">待确认</span>';
  const cls = { usable: 'badge--accent', broken: 'badge--danger', incoming: 'badge--info', disposed: 'badge--neutral', untested: 'badge--neutral' }[item.condition] || 'badge--neutral';
  return `<span class="badge ${cls}">${escapeHTML(conditionText(item))}</span>`;
}

function cardHTML(item) {
  return `<button type="button" class="inv-card" data-testid="item-card" data-item-card="${escapeHTML(item.id)}">
    <div class="inv-card__photo">${itemPhoto(item, 'photo inv-photo')}</div>
    <div class="inv-card__body">
      <h3 class="inv-card__name">${escapeHTML(item.name || '未命名物品')}</h3>
      <p class="inv-card__loc muted">${escapeHTML(pathName(item.location_id))}</p>
      <div class="inv-card__foot">
        <span class="inv-card__qty">${escapeHTML(quantityText(item))}</span>
        ${stateBadge(item)}
      </div>
    </div>
  </button>`;
}

function emptyHTML() {
  const filtered = inventory.query || inventory.status || inventory.locationFilter || inventory.scopeLocationId;
  if (filtered) {
    return `<div class="empty">
      <div class="empty-icon" aria-hidden="true">${ICON_SEARCH}</div>
      <p class="empty-title">没有匹配的物品</p>
      <p class="empty-hint">试试其他关键词，或清除筛选。</p>
    </div>`;
  }
  return `<div class="empty">
    <div class="empty-icon" aria-hidden="true">${ICON_BOX}</div>
    <p class="empty-title">库存还是空的</p>
    <p class="empty-hint">从「收集」拍下第一件物品开始。</p>
  </div>`;
}

function updateCount(total) {
  const el = inventory.root?.querySelector('#inv-count');
  if (el) el.textContent = `共 ${state.items.length} 件 · 显示 ${total} 件`;
}

function refreshLocationSelect() {
  const sel = inventory.root?.querySelector('#inv-location-filter');
  if (!sel) return;
  const prev = inventory.locationFilter;
  sel.innerHTML = locationOptions('全部位置', { activeOnly: false, selected: prev });
  sel.value = prev || '';
}

function updateScopePath() {
  const el = inventory.root?.querySelector('#inv-scope-path');
  if (el) el.textContent = pathName(inventory.scopeLocationId);
}

function renderList() {
  const list = inventory.root?.querySelector('#inv-list');
  if (!list) return;

  if (!state.locations.length) {
    list.innerHTML = '<div class="loading"><span class="spinner"></span>正在加载库存…</div>';
    return;
  }

  const items = filteredItems();
  updateCount(items.length);
  if (!items.length) {
    list.innerHTML = emptyHTML();
    return;
  }
  list.innerHTML = items.map(cardHTML).join('');
  for (const card of list.querySelectorAll('[data-item-card]')) {
    card.addEventListener('click', () => openItemDetail(card.dataset.itemCard));
  }
}

function scopeBannerHTML() {
  return `<div class="inv-scope card card--pad">
    <span class="badge badge--info">扫码进入</span>
    <p class="inv-scope__path display" id="inv-scope-path"></p>
    <div class="inv-scope__actions">
      <button type="button" class="btn btn--primary" id="inv-scope-collect">从这里收集</button>
      <button type="button" class="btn btn--ghost" id="inv-scope-clear">查看全部库存</button>
    </div>
  </div>`;
}

function renderFrame() {
  const root = inventory.root;
  if (!root) return;
  const scope = inventory.scopeLocationId;

  root.innerHTML = `
    <div class="view-head inv-head">
      <h1>库存</h1>
      <p class="view-sub" id="inv-count"></p>
    </div>
    ${scope ? scopeBannerHTML() : ''}
    <div class="inv-controls">
      <div class="inv-search">
        <input id="inv-search" data-testid="inventory-search" class="input" type="search" placeholder="搜索名称、型号、分类、备注、位置" inputmode="search" enterkeyhint="search" autocomplete="off" value="${escapeHTML(inventory.query)}">
      </div>
      <div class="inv-filters">
        ${scope ? '' : '<select id="inv-location-filter" data-testid="inventory-location-filter" class="select" aria-label="按位置筛选"></select>'}
        <div class="inv-status" role="group" aria-label="状态筛选">
          ${STATUS_OPTIONS.map(([v, label]) => `<button type="button" class="inv-status__btn ${inventory.status === v ? 'is-active' : ''}" data-status="${escapeHTML(v)}" ${v ? `data-testid="inventory-status-${escapeHTML(v)}"` : ''}>${label}</button>`).join('')}
        </div>
      </div>
    </div>
    <div id="inv-list" class="inv-list"></div>`;

  const search = root.querySelector('#inv-search');
  search?.addEventListener('input', () => { inventory.query = search.value; renderList(); });

  for (const btn of root.querySelectorAll('[data-status]')) {
    btn.addEventListener('click', () => {
      inventory.status = btn.dataset.status;
      for (const b of root.querySelectorAll('[data-status]')) b.classList.toggle('is-active', b === btn);
      renderList();
    });
  }

  const locSel = root.querySelector('#inv-location-filter');
  locSel?.addEventListener('change', () => { inventory.locationFilter = locSel.value; renderList(); });

  root.querySelector('#inv-scope-collect')?.addEventListener('click', () => switchView('collect', { location: inventory.scopeLocationId }));
  root.querySelector('#inv-scope-clear')?.addEventListener('click', () => { inventory.scopeLocationId = null; renderFrame(); });

  refreshLocationSelect();
  updateScopePath();
  renderList();
}

/* ---------- 事件订阅 ---------- */
function subscribe() {
  inventory.off.push(on('items', () => { refreshLocationSelect(); renderList(); }));
  inventory.off.push(on('locations', () => { refreshLocationSelect(); updateScopePath(); renderList(); }));
  inventory.off.push(on('showcases', () => renderList()));
}
function unsubscribe() {
  for (const off of inventory.off) off();
  inventory.off = [];
}

/* ============================================================
   物品详情与编辑
   ============================================================ */

let openDetailId = null;

function createDetail(item) {
  const d = {
    id: item.id,
    active: true,
    base: null,
    fields: {},
    photos: [],
    photosDirty: false,
    reasonExtra: '',
    history: null,
    historyError: null,
    recognition: null,
    recognitionApplied: false,
    recognitionTimer: null,
    objectURLs: [],
    lightboxEl: null,
    activeUpload: null,
    uploadCancelled: false,
    saving: false,
    operationId: null,
    lastSignature: null,
    root: null,
  };
  setDetailBase(d, item);
  return d;
}

function setDetailBase(d, item) {
  d.base = structuredClone(item);
  d.fields = {
    name: item.name ?? '',
    model: item.model ?? '',
    category: item.category ?? '',
    location_id: item.location_id ?? '',
    precision: item.precision ?? 'unknown',
    quantity: item.quantity ?? null,
    unit: item.unit ?? '',
    condition: item.condition ?? 'untested',
    identity: item.identity ?? 'pending',
    notes: item.notes ?? '',
  };
  d.photos = (item.photos || []).map((id) => ({ id }));
  d.photosDirty = false;
  d.reasonExtra = '';
  d.recognitionApplied = false;
  d.recognition = null;
  d.history = null;
  d.historyError = null;
  d.operationId = null;
  d.lastSignature = null;
}

function sheetHTML(d) {
  const hasPhotos = d.base.photos.length > 0;
  return `
  <div class="sheet inv-detail">
    <div class="sheet__grabber"></div>
    <div class="sheet__head">
      <button type="button" class="btn btn--ghost btn--icon" data-close aria-label="关闭">✕</button>
      <h2 class="sheet__title">物品详情</h2>
    </div>
    <div class="sheet__body">
      <section class="inv-detail__section">
        <div class="inv-detail__photos" id="item-photos"></div>
        <div class="inv-detail__photo-meta"><span class="muted small" id="item-photo-count"></span></div>
        <div id="item-upload-status" class="inv-upload hidden" role="status" aria-live="polite">
          <div class="inv-upload__row">
            <span class="spinner"></span>
            <span id="item-upload-label" class="small">正在上传…</span>
            <button type="button" id="item-upload-stop" class="btn btn--ghost btn--sm">停止</button>
          </div>
          <progress id="item-upload-bar" class="inv-upload__bar" max="100" value="0"></progress>
        </div>
      </section>

      <form id="item-detail-form" data-testid="item-detail-form" novalidate>
        <div class="field">
          <label class="field-label" for="item-name">名称</label>
          <input id="item-name" data-testid="item-name" class="input" type="text" maxlength="150" autocomplete="off">
        </div>
        <div class="field">
          <label class="field-label" for="item-location">存放位置</label>
          <select id="item-location" data-testid="item-location" class="select"></select>
        </div>
        <div class="field-row">
          <div class="field">
            <label class="field-label" for="item-model">型号</label>
            <input id="item-model" class="input" type="text" maxlength="150" autocomplete="off">
          </div>
          <div class="field">
            <label class="field-label" for="item-category">分类</label>
            <input id="item-category" class="input" type="text" maxlength="80" list="item-categories" autocomplete="off">
          </div>
        </div>
        <datalist id="item-categories"></datalist>
        <div class="field-row">
          <div class="field">
            <label class="field-label" for="item-precision">精度</label>
            <select id="item-precision" data-testid="item-precision" class="select">
              <option value="exact">精确</option>
              <option value="estimate">估计</option>
              <option value="unknown">未知</option>
            </select>
          </div>
          <div class="field">
            <label class="field-label" for="item-quantity">数量</label>
            <input id="item-quantity" data-testid="item-quantity" class="input" type="number" min="0" step="any" inputmode="decimal">
          </div>
          <div class="field">
            <label class="field-label" for="item-unit">单位</label>
            <input id="item-unit" class="input" type="text" maxlength="20" autocomplete="off">
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label class="field-label" for="item-condition">实物状态</label>
            <select id="item-condition" class="select">
              ${Object.entries(CONDITION_LABEL).map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}
            </select>
          </div>
          <div class="field">
            <label class="field-label" for="item-identity">身份</label>
            <select id="item-identity" class="select">
              ${Object.entries(IDENTITY_LABEL).map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}
            </select>
          </div>
        </div>
        <div class="field">
          <label class="field-label" for="item-notes">备注</label>
          <textarea id="item-notes" class="textarea" maxlength="5000" rows="3"></textarea>
        </div>
        <div class="field">
          <label class="field-label" for="item-reason">修改原因补充 <span class="muted small">（可选）</span></label>
          <input id="item-reason" class="input" type="text" maxlength="500" placeholder="例如：补拍了正面丝印">
        </div>
      </form>

      <section class="inv-detail__section" id="item-recognition"></section>

      <section class="inv-detail__section">
        <div class="inv-detail__section-head"><h3>变更历史</h3></div>
        <div id="item-history"></div>
      </section>
    </div>
    <div class="inv-detail__foot">
      ${hasPhotos ? '<button type="button" id="item-organize" class="btn btn--secondary btn--block">整理照片中的物品</button>' : ''}
      <button type="submit" id="item-save" data-testid="item-save" class="btn btn--primary btn--block" form="item-detail-form">保存修改</button>
      <button type="button" id="item-reload" class="btn btn--secondary btn--block hidden">重新打开最新版本</button>
      <p id="item-save-status" class="inv-detail__status muted small" role="status" aria-live="polite"></p>
    </div>
  </div>`;
}

function populateFields(d) {
  const root = d.root;
  const set = (id, v) => { const el = root.querySelector('#' + id); if (el) el.value = v ?? ''; };
  set('item-name', d.fields.name);
  set('item-model', d.fields.model);
  set('item-category', d.fields.category);
  set('item-precision', d.fields.precision);
  set('item-unit', d.fields.unit);
  set('item-condition', d.fields.condition);
  set('item-identity', d.fields.identity);
  set('item-notes', d.fields.notes);
  set('item-reason', d.reasonExtra);
  fillLocationSelector('item-location', '选择存放位置', d.fields.location_id);
  const q = root.querySelector('#item-quantity');
  if (q) {
    q.value = d.fields.precision === 'unknown' ? '' : (d.fields.quantity ?? '');
    q.disabled = d.fields.precision === 'unknown';
  }
}

function renderDetail(d) {
  const root = d.root;
  root.innerHTML = sheetHTML(d);
  populateFields(d);
  loadCategorySuggestions(['item-categories']);
  renderPhotos(d);
  renderRecognition(d);
  bindDetail(d);
  loadHistory(d);
  loadRecognition(d);
}

function bindDetail(d) {
  const root = d.root;

  root.querySelector('[data-close]')?.addEventListener('click', () => closeSheet());

  const precision = root.querySelector('#item-precision');
  const quantity = root.querySelector('#item-quantity');
  precision?.addEventListener('change', () => {
    const unknown = precision.value === 'unknown';
    quantity.disabled = unknown;
    if (unknown) quantity.value = '';
    d.fields.precision = precision.value;
  });
  quantity?.addEventListener('input', () => { d.fields.quantity = quantity.value === '' ? null : Number(quantity.value); });

  const fieldMap = [
    ['item-name', 'name'], ['item-model', 'model'], ['item-category', 'category'],
    ['item-unit', 'unit'], ['item-notes', 'notes'], ['item-location', 'location_id'],
    ['item-condition', 'condition'], ['item-identity', 'identity'],
  ];
  for (const [id, key] of fieldMap) {
    const el = root.querySelector('#' + id);
    if (!el) continue;
    el.addEventListener('input', () => { d.fields[key] = el.value; });
    el.addEventListener('change', () => { d.fields[key] = el.value; });
  }
  const reasonEl = root.querySelector('#item-reason');
  reasonEl?.addEventListener('input', () => { d.reasonExtra = reasonEl.value; });

  const form = root.querySelector('#item-detail-form');
  form?.addEventListener('submit', (e) => { e.preventDefault(); save(d); });

  root.querySelector('#item-organize')?.addEventListener('click', () => organizePhotos(d));
  root.querySelector('#item-reload')?.addEventListener('click', () => reloadDetail(d));
  root.querySelector('#item-upload-stop')?.addEventListener('click', () => { d.uploadCancelled = true; d.activeUpload?.cancel(); });
}

/* ---------- 照片 ---------- */
function validateNewPhotos(files, existing) {
  if (existing + files.length > 8) throw new Error('每条记录最多 8 张照片');
  for (const f of files) {
    if (f.size > 20 * 1024 * 1024) throw new Error('单张照片需小于 20 MB');
    if (!(['image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/heif'].includes(f.type) || /\.hei[cf]$/i.test(f.name))) {
      throw new Error('请选择 JPEG、PNG、WebP 或 HEIC 照片');
    }
  }
}

function photoDisplaySrc(d, p) {
  if (p.id) return '/photos/' + p.id;
  const url = URL.createObjectURL(photoBlob(p));
  d.objectURLs.push(url);
  return url;
}

function revokeObjectURLs(d) {
  for (const u of d.objectURLs) URL.revokeObjectURL(u);
  d.objectURLs = [];
}

function renderPhotos(d) {
  const grid = d.root?.querySelector('#item-photos');
  if (!grid) return;
  revokeObjectURLs(d);

  const tiles = d.photos.map((p, i) => {
    const src = photoDisplaySrc(d, p);
    return `<div class="inv-photo-tile">
      <button type="button" class="inv-photo-tile__view" data-photo-view="${i}" aria-label="查看照片 ${i + 1}">
        <img src="${escapeHTML(src)}" alt="物品照片 ${i + 1}" loading="lazy" decoding="async">
      </button>
      <button type="button" class="inv-photo-tile__del" data-photo-del="${i}" aria-label="删除照片 ${i + 1}">×</button>
    </div>`;
  });

  const canAdd = d.photos.length < 8;
  const addTiles = canAdd ? `
    <label class="inv-photo-tile inv-photo-tile--add">
      <span class="inv-photo-tile__add-label">补拍</span>
      <input type="file" accept="image/*" capture="environment" data-photo-camera hidden>
    </label>
    <label class="inv-photo-tile inv-photo-tile--add">
      <span class="inv-photo-tile__add-label">相册</span>
      <input type="file" accept="image/*" multiple data-photo-album hidden>
    </label>` : '';

  grid.innerHTML = tiles.join('') + addTiles;

  const count = d.root.querySelector('#item-photo-count');
  if (count) count.textContent = `${d.photos.length} / 8 张`;

  grid.querySelectorAll('[data-photo-view]').forEach((b) => b.addEventListener('click', () => showLightbox(d, Number(b.dataset.photoView))));
  grid.querySelectorAll('[data-photo-del]').forEach((b) => b.addEventListener('click', () => {
    d.photos.splice(Number(b.dataset.photoDel), 1);
    d.photosDirty = true;
    d.recognitionApplied = false;
    renderPhotos(d);
    renderRecognition(d);
  }));
  grid.querySelector('[data-photo-camera]')?.addEventListener('change', (e) => addPhotos(d, e));
  grid.querySelector('[data-photo-album]')?.addEventListener('change', (e) => addPhotos(d, e));
}

async function addPhotos(d, event) {
  const input = event.target;
  const files = [...input.files];
  if (!files.length) return;
  try {
    validateNewPhotos(files, d.photos.length);
    for (const f of files) {
      const snap = await snapshotPhoto(f);
      d.photos.push(snap);
    }
    d.photosDirty = true;
    d.recognitionApplied = false;
    renderPhotos(d);
    renderRecognition(d);
  } catch (e) {
    toast(e.message);
  } finally {
    input.value = '';
  }
}

/* ---------- 照片放大 ---------- */
function showLightbox(d, index) {
  closeLightbox(d);
  const photos = d.photos;
  if (!photos.length) return;
  let idx = index % photos.length;

  const overlay = document.createElement('div');
  overlay.className = 'inv-lightbox';
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.innerHTML = `
    <button type="button" class="inv-lightbox__close" aria-label="关闭">×</button>
    <div class="inv-lightbox__stage"><img alt="物品照片"></div>
    ${photos.length > 1 ? '<button type="button" class="inv-lightbox__prev" data-lightbox-prev aria-label="上一张">‹</button><button type="button" class="inv-lightbox__next" data-lightbox-next aria-label="下一张">›</button>' : ''}`;
  document.body.appendChild(overlay);
  d.lightboxEl = overlay;

  const update = () => {
    const img = overlay.querySelector('.inv-lightbox__stage img');
    const old = img.src;
    img.src = photoDisplaySrc(d, photos[idx]);
    if (old && old.startsWith('blob:')) URL.revokeObjectURL(old);
    img.alt = '物品照片 ' + (idx + 1);
  };
  update();

  overlay.querySelector('.inv-lightbox__close').addEventListener('click', () => closeLightbox(d));
  overlay.addEventListener('click', (e) => { if (e.target === overlay || e.target === overlay.querySelector('.inv-lightbox__stage')) closeLightbox(d); });
  overlay.querySelector('[data-lightbox-prev]')?.addEventListener('click', () => { idx = (idx - 1 + photos.length) % photos.length; update(); });
  overlay.querySelector('[data-lightbox-next]')?.addEventListener('click', () => { idx = (idx + 1) % photos.length; update(); });

  const onKey = (e) => {
    if (e.key === 'Escape') closeLightbox(d);
    else if (e.key === 'ArrowLeft') { idx = (idx - 1 + photos.length) % photos.length; update(); }
    else if (e.key === 'ArrowRight') { idx = (idx + 1) % photos.length; update(); }
  };
  overlay.__onKey = onKey;
  document.addEventListener('keydown', onKey);
}

function closeLightbox(d) {
  if (!d.lightboxEl) return;
  const el = d.lightboxEl;
  document.removeEventListener('keydown', el.__onKey);
  el.remove();
  d.lightboxEl = null;
}

/* ---------- 保存 ---------- */
function readForm(d) {
  const root = d.root;
  const get = (id) => root.querySelector('#' + id);
  d.fields.name = get('item-name').value.trim();
  d.fields.model = get('item-model').value.trim();
  d.fields.category = get('item-category').value.trim();
  d.fields.location_id = get('item-location').value;
  d.fields.precision = get('item-precision').value;
  d.fields.unit = get('item-unit').value.trim();
  d.fields.condition = get('item-condition').value;
  d.fields.identity = get('item-identity').value;
  d.fields.notes = get('item-notes').value;
  d.reasonExtra = get('item-reason').value;
  const qRaw = get('item-quantity').value;
  d.fields.quantity = (d.fields.precision === 'unknown' || qRaw === '') ? null : Number(qRaw);
}

function validateForm(d) {
  if (!d.fields.name) return '请填写名称';
  if (!d.fields.location_id) return '请选择存放位置';
  if (d.fields.precision !== 'unknown') {
    const q = d.fields.quantity;
    if (q == null || Number.isNaN(q) || q < 0) return '请填写数量，或选择数量未知';
  }
  return null;
}

function num(v) { return v == null ? null : Number(v); }

function buildReason(base, f, photosChanged) {
  const b = base || {};
  const parts = [];
  if ((f.name ?? '') !== (b.name ?? '')) parts.push('修改名称');
  if ((f.model ?? '') !== (b.model ?? '')) parts.push('修改型号');
  if ((f.category ?? '') !== (b.category ?? '')) parts.push('修改分类');
  if (f.location_id !== b.location_id) parts.push('移动位置');
  if ((f.precision ?? '') !== (b.precision ?? '') || num(f.quantity) !== num(b.quantity) || (f.unit ?? '') !== (b.unit ?? '')) parts.push('修改数量');
  if ((f.condition ?? '') !== (b.condition ?? '')) parts.push('修改实物状态');
  if ((f.identity ?? '') !== (b.identity ?? '')) parts.push('确认身份');
  if ((f.notes ?? '') !== (b.notes ?? '')) parts.push('修改备注');
  if (photosChanged) parts.push('补充或删除照片');
  return parts.join('、');
}

function setSaveStatus(d, msg, kind) {
  const el = d.root?.querySelector('#item-save-status');
  if (!el) return;
  el.textContent = msg || '';
  const saveBtn = d.root?.querySelector('#item-save');
  if (saveBtn) {
    if (kind === 'busy') { saveBtn.disabled = true; saveBtn.textContent = '正在保存…'; }
    else { saveBtn.disabled = d.saving; saveBtn.textContent = '保存修改'; }
  }
}

function lockForm(d, busy) {
  for (const el of d.root.querySelectorAll('input, select, textarea, button')) {
    if (el.id === 'item-upload-stop') continue;
    if (busy) { el.dataset.wasDisabled = el.disabled ? '1' : '0'; el.disabled = true; }
    else { el.disabled = el.dataset.wasDisabled === '1'; delete el.dataset.wasDisabled; }
  }
}

function showUpload(d, visible, label) {
  const el = d.root?.querySelector('#item-upload-status');
  if (!el) return;
  el.classList.toggle('hidden', !visible);
  if (label) {
    const lab = d.root?.querySelector('#item-upload-label');
    if (lab) lab.textContent = label;
  }
}
function setUploadLabel(d, text) { const el = d.root?.querySelector('#item-upload-label'); if (el) el.textContent = text; }
function setUploadBar(d, value) { const bar = d.root?.querySelector('#item-upload-bar'); if (bar) bar.value = value; }

async function uploadNewPhotos(d) {
  const ids = [];
  const pendingCount = d.photos.filter((p) => !p.id).length;
  let done = 0;
  for (const p of d.photos) {
    if (p.id) { ids.push(p.id); continue; }
    done += 1;
    const label = `照片 ${done} / ${pendingCount}`;
    showUpload(d, true, `${label}：正在上传…`);
    setUploadBar(d, 0);
    const bytes = await photoBytes(p);
    const form = new FormData();
    form.append('photo', new Blob([bytes], { type: p.type || 'application/octet-stream' }), p.name || 'photo');
    const transfer = uploadPhotoWithProgress(form, (prog) => {
      if (prog.phase === 'processing') { setUploadBar(d, 100); setUploadLabel(d, `${label}：已发送，等待保存确认…`); }
      else if (prog.total) { setUploadBar(d, prog.sent / prog.total * 100); setUploadLabel(d, `${label}：${Math.floor(prog.sent / prog.total * 100)}%`); }
      else setUploadLabel(d, `${label}：已发送 ${(prog.sent / 1048576).toFixed(1)} MB`);
    });
    d.activeUpload = transfer;
    try {
      const res = await transfer.promise;
      p.id = res.id;
    } finally {
      d.activeUpload = null;
    }
    ids.push(p.id);
  }
  showUpload(d, false);
  return ids;
}

async function save(d) {
  if (d.saving) return;
  readForm(d);
  const err = validateForm(d);
  if (err) { setSaveStatus(d, err); toast(err); return; }

  d.saving = true;
  d.uploadCancelled = false;
  lockForm(d, true);
  setSaveStatus(d, '正在上传照片…', 'busy');

  try {
    const photos = await uploadNewPhotos(d);
    const auto = buildReason(d.base, d.fields, d.photosDirty) || '编辑物品信息';
    const extra = d.reasonExtra.trim();
    const reason = extra ? `${extra}；${auto}` : auto;

    const partial = {
      id: d.id,
      version: d.base.version,
      name: d.fields.name,
      location_id: d.fields.location_id,
      model: d.fields.model,
      category: d.fields.category,
      precision: d.fields.precision,
      quantity: d.fields.quantity,
      unit: d.fields.unit,
      condition: d.fields.condition,
      identity: d.fields.identity,
      notes: d.fields.notes,
      photos,
      reason,
    };
    const signature = JSON.stringify(partial);
    if (d.lastSignature !== signature) { d.operationId = uid(); d.lastSignature = signature; }
    partial.operation_id = d.operationId;

    setSaveStatus(d, '正在保存…', 'busy');
    await api('/api/items/' + d.id, { method: 'PUT', body: partial });

    toast('修改已保存');
    try { await refreshItems(); } catch { /* 保存已落盘，刷新失败不阻塞 */ }
    closeSheet();
  } catch (e) {
    d.saving = false;
    lockForm(d, false);
    if (e.status === 409) {
      setSaveStatus(d, e.message + '（你的修改仍保留，请重新打开以获取最新版本）');
      d.root.querySelector('#item-reload')?.classList.remove('hidden');
    } else if (d.uploadCancelled) {
      setSaveStatus(d, '已停止上传，照片已保留，可继续重试');
    } else {
      setSaveStatus(d, e.message + '（修改仍保留，可重试）');
    }
  }
}

/* ---------- 整理照片中的物品 ---------- */
async function organizePhotos(d) {
  if (!d.base.photos.length) return;
  if (d.photosDirty) { toast('照片有未保存的改动，请先保存'); return; }
  const btn = d.root.querySelector('#item-organize');
  if (btn) btn.disabled = true;
  try {
    await api('/api/batches', { method: 'POST', body: { id: uid(), photos: d.base.photos, location_id: d.base.location_id, source_item_id: d.id } });
    closeSheet();
    switchView('review');
  } catch (e) {
    toast(e.message);
    if (btn) btn.disabled = false;
  }
}

/* ---------- 变更历史 ---------- */
function formatTime(ts) {
  const dt = new Date(ts);
  if (isNaN(dt)) return '';
  return dt.toLocaleString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function summarizeChange(before, after) {
  const parts = [];
  if (before && (num(before.quantity) !== num(after.quantity) || before.precision !== after.precision || (before.unit ?? '') !== (after.unit ?? ''))) {
    parts.push(`数量 ${quantityText(before)} → ${quantityText(after)}`);
  }
  if (before && before.location_id !== after.location_id) {
    parts.push(`位置 ${pathName(before.location_id)} → ${pathName(after.location_id)}`);
  }
  return parts.join('，');
}

function renderHistory(d) {
  const el = d.root?.querySelector('#item-history');
  if (!el) return;
  if (d.historyError) { el.innerHTML = `<div class="error-box">${escapeHTML(d.historyError)}</div>`; return; }
  if (!d.history) { el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中</div>'; return; }
  if (!d.history.length) { el.innerHTML = '<p class="muted small">暂无变更记录</p>'; return; }
  el.innerHTML = d.history.map((h) => {
    const after = h.after_json ? JSON.parse(h.after_json) : null;
    const before = h.before_json ? JSON.parse(h.before_json) : null;
    const summary = summarizeChange(before, after);
    return `<div class="inv-history__entry">
      <p class="inv-history__reason">${escapeHTML(h.reason || '修改')}</p>
      <p class="inv-history__meta muted small">${escapeHTML(formatTime(h.created_at))}${summary ? ' · ' + escapeHTML(summary) : ''}</p>
    </div>`;
  }).join('');
}

async function loadHistory(d) {
  try {
    const rows = await api('/api/items/' + d.id + '/history');
    if (!d.active) return;
    d.history = rows;
    renderHistory(d);
  } catch (e) {
    if (!d.active) return;
    d.historyError = e.message;
    renderHistory(d);
  }
}

/* ---------- AI 识别 ---------- */
function confidenceText(c) { return { low: '低', medium: '中', high: '高' }[c] || (c || '—'); }

function renderRecognition(d) {
  const el = d.root?.querySelector('#item-recognition');
  if (!el) return;
  const job = d.recognition;
  const noPhotos = d.base.photos.length === 0;

  if (!job) {
    el.innerHTML = `<div class="inv-detail__section-head"><h3>AI 识别</h3></div>
      <p class="muted small">尚未识别，可触发云端识别名称、分类与型号。</p>
      <button type="button" class="btn btn--secondary btn--sm" data-recognize ${noPhotos ? 'disabled' : ''}>识别照片</button>`;
  } else if (job.error) {
    el.innerHTML = `<div class="inv-detail__section-head"><h3>AI 识别</h3></div>
      <div class="error-box">${escapeHTML(job.error)}</div>
      <button type="button" class="btn btn--secondary btn--sm" data-recognize ${noPhotos ? 'disabled' : ''}>重试识别</button>`;
  } else if (['queued', 'running'].includes(job.status)) {
    el.innerHTML = `<div class="inv-detail__section-head"><h3>AI 识别</h3></div>
      <div class="loading"><span class="spinner"></span>${job.status === 'queued' ? '等待云端识别…' : '正在识别照片…'}</div>`;
  } else if (job.status === 'failed') {
    el.innerHTML = `<div class="inv-detail__section-head"><h3>AI 识别</h3></div>
      <div class="error-box">${escapeHTML(job.error || '识别失败')}</div>
      <button type="button" class="btn btn--secondary btn--sm" data-recognize ${noPhotos ? 'disabled' : ''}>重新识别</button>`;
  } else if (job.status === 'ready') {
    const c = job.candidate || {};
    const stale = d.photosDirty || job.version !== d.base.version || d.recognitionApplied;
    el.innerHTML = `<div class="inv-detail__section-head"><h3>AI 识别</h3><span class="badge badge--accent">有建议</span></div>
      <div class="inv-recognition">
        <p class="inv-recognition__name">${escapeHTML(c.name || '未命名')} <span class="badge badge--neutral">${escapeHTML(c.category || '未分类')}</span></p>
        <dl>
          <div><dt>型号</dt><dd>${escapeHTML(c.model || '—')}</dd></div>
          <div><dt>依据</dt><dd>${escapeHTML(c.evidence || '—')}</dd></div>
          <div><dt>可能用途</dt><dd>${escapeHTML(c.uses || '—')}</dd></div>
          <div><dt>需核对</dt><dd>${escapeHTML(c.uncertainty || '—')}</dd></div>
          <div><dt>置信度</dt><dd>${escapeHTML(confidenceText(c.confidence))}</dd></div>
        </dl>
        ${stale ? '<p class="muted small">照片或物品已变更，请重新识别后再填入。</p>' : ''}
        <div class="inv-recognition__actions">
          <button type="button" class="btn btn--primary btn--sm" data-apply ${stale ? 'disabled' : ''}>填入表单</button>
          <button type="button" class="btn btn--ghost btn--sm" data-recognize>重新识别</button>
        </div>
      </div>`;
  }

  el.querySelector('[data-recognize]')?.addEventListener('click', () => triggerRecognition(d));
  el.querySelector('[data-apply]')?.addEventListener('click', () => applyRecognition(d));
}

async function triggerRecognition(d) {
  try {
    await api('/api/items/' + d.id + '/recognition', { method: 'POST' });
    await loadRecognition(d);
  } catch (e) {
    if (!d.active) return;
    d.recognition = { error: e.message };
    renderRecognition(d);
  }
}

function applyRecognition(d) {
  const job = d.recognition;
  if (!job || job.status !== 'ready') return;
  if (d.photosDirty || job.version !== d.base.version) return;
  const c = job.candidate || {};
  if (c.name) { d.fields.name = c.name; const el = d.root.querySelector('#item-name'); if (el) el.value = c.name; }
  if (c.model) { d.fields.model = c.model; const el = d.root.querySelector('#item-model'); if (el) el.value = c.model; }
  if (c.category) { d.fields.category = c.category; const el = d.root.querySelector('#item-category'); if (el) el.value = c.category; }
  const note = ['AI 识别待核对', c.evidence ? '依据：' + c.evidence : '', c.uses ? '可能用途：' + c.uses : '', c.uncertainty ? '需核对：' + c.uncertainty : ''].filter(Boolean).join('\n');
  const notesEl = d.root.querySelector('#item-notes');
  if (note && notesEl && !notesEl.value.includes('AI 识别待核对')) {
    notesEl.value = [notesEl.value, note].filter(Boolean).join('\n').trim();
    d.fields.notes = notesEl.value;
  }
  d.recognitionApplied = true;
  renderRecognition(d);
  toast('已填入表单，请核对后保存');
}

async function loadRecognition(d) {
  clearTimeout(d.recognitionTimer);
  try {
    const job = await api('/api/items/' + d.id + '/recognition');
    if (!d.active) return;
    d.recognition = job;
    renderRecognition(d);
    if (job && ['queued', 'running'].includes(job.status)) {
      d.recognitionTimer = setTimeout(() => loadRecognition(d), 3000);
    }
  } catch (e) {
    if (!d.active) return;
    d.recognition = { error: e.message };
    renderRecognition(d);
  }
}

/* ---------- 冲突后重新打开 ---------- */
async function reloadDetail(d) {
  const btn = d.root.querySelector('#item-reload');
  if (btn) btn.disabled = true;
  try {
    await refreshItems();
    const fresh = state.items.find((i) => i.id === d.id);
    if (!fresh) { toast('该物品已不存在'); closeSheet(); return; }
    setDetailBase(d, fresh);
    renderDetail(d);
  } catch (e) {
    toast(e.message);
    if (btn) btn.disabled = false;
  }
}

function dispose(d) {
  d.active = false;
  clearTimeout(d.recognitionTimer);
  closeLightbox(d);
  revokeObjectURLs(d);
  if (d.activeUpload) { d.activeUpload.cancel(); d.activeUpload = null; }
}

/* ---------- 对外契约：打开物品详情 ---------- */
async function openItemDetail(id) {
  if (!id || openDetailId === id) return;
  let item = state.items.find((i) => i.id === id);
  if (!item) {
    try { await refreshItems(); } catch { /* 离线时仍尝试用缓存 */ }
    item = state.items.find((i) => i.id === id);
  }
  if (!item) { toast('该物品已不存在或尚未入库'); return; }

  openDetailId = id;
  const d = createDetail(item);
  openSheet({
    key: 'item:' + id,
    render: (root) => { d.root = root; renderDetail(d); },
    onClose: () => { openDetailId = null; dispose(d); },
  });
}
window.openItemDetail = openItemDetail;

/* ============================================================
   视图注册
   ============================================================ */
registerView('inventory', {
  async mount(root, params) {
    inventory.root = root;
    inventory.scopeLocationId = params?.location || null;
    inventory.query = '';
    inventory.status = '';
    inventory.locationFilter = '';
    unsubscribe();
    subscribe();
    renderFrame();
    if (!state.locations.length) {
      try { await refresh(); } catch (e) {
        const list = root.querySelector('#inv-list');
        if (list) list.innerHTML = `<div class="error-box">${escapeHTML(e.message || '加载失败')}</div>`;
      }
    }
  },
  unmount() {
    unsubscribe();
    inventory.root = null;
  },
  focus(params) {
    if (params?.location) inventory.scopeLocationId = params.location;
    renderFrame();
  },
});

})();
