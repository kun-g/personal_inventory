'use strict';
/* 有物 · 共享运行时
 * 数据层与无样式工具：API、IndexedDB、状态、位置/物品派生文案、路由与弹层骨架、通知。
 * 视觉与布局由 views/ 与 css/ 负责，本文件不写任何内联样式或视觉决策。
 *
 * 依赖（在 core.js 之前加载）：
 *   static/js/photos.js  snapshotPhoto / photoBytes / photoBlob / snapshotBatchPhoto / samePhotoBytes
 *   static/js/upload.js  uploadPhotoWithProgress
 */

const $ = (id) => document.getElementById(id);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const escapeHTML = (value) =>
  String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const uid = () => {
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 15) | 64;
  b[8] = (b[8] & 63) | 128;
  const h = [...b].map((x) => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
};

/* ---------- 事件总线 ---------- */
const listeners = new Map();
function on(event, handler) {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event).add(handler);
  return () => listeners.get(event)?.delete(handler);
}
function emit(event, detail) {
  for (const handler of listeners.get(event) || []) {
    try { handler(detail); } catch (error) { console.error(error); }
  }
}

/* ---------- IndexedDB ---------- */
let db = null;
function openDB() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('you-wu-inventory', 1);
    request.onupgradeneeded = () => {
      const result = request.result;
      if (!result.objectStoreNames.contains('draft')) result.createObjectStore('draft');
    };
    request.onsuccess = () => { db = request.result; resolve(db); };
    request.onerror = () => reject(request.error);
  });
}
function store(name, mode, action) {
  return new Promise((resolve, reject) => {
    if (!db) { reject(new Error('本机存储尚未就绪，请稍后重试')); return; }
    const tx = db.transaction(name, mode);
    let request;
    try { request = action(tx.objectStore(name)); } catch (error) { reject(error); return; }
    tx.oncomplete = () => resolve(request?.result);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error || new Error('本地保存失败'));
  });
}
/* ---------- 网络与 API ---------- */
let serverReachable = true;
let unauthorizedNotified = false;
function setServerReachable(value) {
  const next = !!value;
  if (next === serverReachable) return;
  serverReachable = next;
  emit('network', { reachable: next, offline: !navigator.onLine || !next });
}

async function api(path, options = {}) {
  const headers = { 'X-Inventory-Client': 'web', ...(options.headers || {}) };
  const init = { ...options, headers };
  if (options.body && !(options.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }
  if (options.timeout !== 0 && !init.signal) init.signal = AbortSignal.timeout(options.timeout || 60000);
  let response;
  try {
    response = await fetch(path, init);
    setServerReachable(true);
  } catch (error) {
    setServerReachable(false);
    throw new Error(navigator.onLine ? '连接中断，记录仍保留在本机，请重试' : '当前网络不可用，记录仍保留在本机');
  }
  let data = null;
  try { data = await response.json(); } catch { data = null; }
  if (!response.ok) {
    const message = data?.error || `请求失败（${response.status}）`;
    const error = Object.assign(new Error(message), {
      status: response.status,
      code: data?.code,
      batch_id: data?.batch_id,
      replayed: response.headers.get('X-Inventory-Replayed') === 'true',
    });
    if (response.status === 401 && path !== '/api/login') {
      unauthorizedNotified = true;
      emit('unauthorized');
    }
    throw error;
  }
  return data;
}

/* ---------- 通知（视觉由 css 决定，这里只写语义） ---------- */
let toastTimer = null;
function toast(message, kind = 'info') {
  const node = $('toast');
  if (!node) { console.log('[toast]', message); return; }
  node.textContent = message;
  node.dataset.kind = kind;
  node.classList.remove('hidden');
  emit('toast', { message, kind });
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.classList.add('hidden'), 5200);
}

/* ---------- 全局状态 ---------- */
const state = {
  session: null,
  locations: [],
  items: [],
  batches: [],
  showcases: {},
};

async function refresh() {
  const [locations, items] = await Promise.all([api('/api/locations'), api('/api/items')]);
  state.locations = locations;
  state.items = items;
  emit('items', items);
  emit('locations', locations);
  loadShowcases();
  return state;
}

async function refreshLocations() {
  state.locations = await api('/api/locations');
  emit('locations', state.locations);
  return state.locations;
}
async function refreshItems() {
  state.items = await api('/api/items');
  emit('items', state.items);
  loadShowcases();
  return state.items;
}
async function refreshBatches() {
  state.batches = await api('/api/batches');
  emit('batches', state.batches);
  return state.batches;
}

/* ---------- 展示图（#18 抠图 + 分类背景） ---------- */
let showcasePollBusy = false;
async function loadShowcases() {
  if (showcasePollBusy) return;
  showcasePollBusy = true;
  try {
    const rows = await api('/api/items/showcases', { timeout: 5000 });
    const next = Object.fromEntries(rows.map((row) => [row.item_id, row]));
    if (JSON.stringify(next) !== JSON.stringify(state.showcases)) {
      state.showcases = next;
      emit('showcases', next);
    }
  } catch { /* 可选装饰，不影响库存 */ }
  finally { showcasePollBusy = false; }
}

/* ---------- 派生文案 ---------- */
/* 注意：不能命名为 location，会与浏览器全局 window.location 冲突导致整个脚本失效。 */
function findLocation(id) { return state.locations.find((l) => l.id === id); }
function pathName(id) {
  const parts = [];
  const seen = new Set();
  let current = findLocation(id);
  while (current && !seen.has(current.id)) {
    seen.add(current.id);
    parts.unshift(current.name);
    current = findLocation(current.parent_id);
  }
  return parts.join(' / ') || '未定位';
}
function isCarry(id) { return findLocation(id)?.system_type === 'carry'; }
function isUnlocated(id) { return findLocation(id)?.system_type === 'unlocated'; }

function locationOptions(emptyLabel, { activeOnly = false, selected = '' } = {}) {
  const options = [];
  if (emptyLabel) options.push(`<option value="">${escapeHTML(emptyLabel)}</option>`);
  for (const l of state.locations) {
    if (activeOnly && l.archived && l.id !== selected) continue;
    options.push(`<option value="${l.id}">${escapeHTML(l.code + ' · ' + pathName(l.id) + (l.archived ? '（已归档）' : ''))}</option>`);
  }
  if (selected && !state.locations.some((l) => l.id === selected)) {
    options.push(`<option value="${escapeHTML(selected)}">原位置已删除，请改选位置</option>`);
  }
  return options.join('');
}
function fillLocationSelector(id, label, selected, activeOnly = true) {
  const node = $(id);
  if (!node) return;
  node.innerHTML = locationOptions(label, { activeOnly, selected });
  node.value = selected || '';
}

function quantityText(item) {
  if (item.precision === 'unknown' || item.quantity == null) return `数量未知${item.unit ? ' · ' + item.unit : ''}`;
  return `${item.precision === 'estimate' ? '约 ' : ''}${item.quantity}${item.unit ? ' ' + item.unit : ''}`;
}
const CONDITION_TEXT = { untested: '待测试', usable: '可用', broken: '损坏', disposed: '已处理', incoming: '待发货' };
function conditionText(item) { return CONDITION_TEXT[item.condition] || '待测试'; }
function stateText(item) { return item.identity === 'pending' ? '待确认' : conditionText(item); }

/* 卡片/缩略图：优先透明抠图 + 分类背景；未就绪回退实拍预览。 */
function itemPhoto(item, cls = 'photo') {
  const choice = state.showcases[item.id];
  const isCutout = choice?.resolved_kind === 'cutout';
  const url = choice?.url || (item.photos?.length ? '/photos/' + item.photos[0] : null);
  const alt = escapeHTML(item.name || '物品照片');
  if (!url) return `<div class="${cls} photo-empty-slot" aria-hidden="true"></div>`;
  if (isCutout) {
    return `<div class="${cls} photo-cutout" data-bg="${escapeHTML(choice.background || 'neutral')}">` +
      `<img src="${escapeHTML(url)}" alt="${alt}" loading="lazy" decoding="async"></div>`;
  }
  const label = ['reference', 'generated'].includes(choice?.resolved_kind)
    ? `<span class="showcase-tag">${escapeHTML(choice.label || '')}</span>` : '';
  return `<div class="${cls} photo-preview-img"><img src="${escapeHTML(url)}" alt="${alt}" loading="lazy" decoding="async">${label}</div>`;
}

/* ---------- 分类建议 ---------- */
let categoryPromise = null;
let categoryCache = null;
async function loadCategories() {
  if (categoryCache) return categoryCache;
  if (!categoryPromise) {
    categoryPromise = api('/api/categories')
      .then((categories) => {
        categoryCache = categories.flatMap((c) => [c.name, ...c.children.map((child) => c.name + '/' + child)]);
        return categoryCache;
      })
      .catch(() => { categoryPromise = null; return null; });
  }
  return categoryPromise;
}
/* 把建议填入页面中的 <datalist>；允许同一元素只填一次。 */
const populatedLists = new WeakSet();
async function loadCategorySuggestions(ids = ['edit-categories', 'review-categories']) {
  const nodes = ids.map((id) => $(id)).filter((node) => node && !populatedLists.has(node));
  if (!nodes.length) return;
  const values = await loadCategories();
  if (!values) return;
  for (const node of nodes) {
    if (populatedLists.has(node)) continue; // 并发调用时，等待期间可能已被另一次填好
    node.replaceChildren(...values.map((value) => { const option = document.createElement('option'); option.value = value; return option; }));
    populatedLists.add(node);
  }
}

/* ---------- 位置物品计数 ---------- */
function itemsAt(locationId) { return state.items.filter((item) => item.location_id === locationId); }

/* ---------- 视图路由 ---------- */
const views = new Map();
let activeView = null;
function registerView(name, definition) { views.set(name, definition); }

async function switchView(name, params = {}) {
  if (!views.has(name)) { console.warn('未知视图', name); return; }
  if (activeView === name && !params.force) {
    views.get(name)?.focus?.(params);
    return;
  }
  const previous = views.get(activeView);
  try { previous?.unmount?.(); } catch (error) { console.error(error); }
  const root = $('view-root');
  root.dataset.view = name;
  root.innerHTML = '';
  activeView = name;
  for (const button of $$('nav [data-view]')) button.classList.toggle('active', button.dataset.view === name);
  window.scrollTo({ top: 0 });
  emit('view', { name, params });
  await views.get(name).mount(root, params);
}
function currentView() { return activeView; }

/* ---------- 弹层（支持浏览器返回手势关闭） ---------- */
const sheetStack = [];
function sheetRoot() { return $('sheet-root'); }
function sheetDepth() { return history.state?.sheetDepth || 0; }
function paintSheet() {
  const root = sheetRoot();
  if (!root) return;
  const top = sheetStack[sheetStack.length - 1];
  root.innerHTML = '';
  root.classList.toggle('hidden', !top);
  document.body.classList.toggle('sheet-open', !!top);
  if (top) top.render(root);
  emit('sheet', { open: !!top, key: top?.key });
}
function openSheet(definition) {
  sheetStack.push(definition);
  history.pushState({ sheetDepth: sheetStack.length }, '');
  paintSheet();
  return definition;
}
function popSheet() {
  const entry = sheetStack.pop();
  try { entry?.onClose?.(); } catch (error) { console.error(error); }
  paintSheet();
}
function closeSheet() {
  if (!sheetStack.length) return;
  if (sheetDepth() > 0) history.back();
  else popSheet();
}
function closeAllSheets() {
  while (sheetStack.length && sheetDepth() > 0) { history.back(); break; }
  sheetStack.length = 0;
  paintSheet();
}
window.addEventListener('popstate', (event) => {
  const desired = event.state?.sheetDepth || 0;
  let guard = 0;
  while (sheetStack.length > desired && guard++ < 20) popSheet();
});

/* ---------- 启动运行时 ---------- */
async function initRuntime() {
  await openDB();
  setServerReachable(true);
  emit('network', { reachable: true, offline: !navigator.onLine });
  window.addEventListener('online', () => { serverReachable = true; emit('network', { reachable: true, offline: false }); });
  window.addEventListener('offline', () => emit('network', { reachable: serverReachable, offline: true }));
}
