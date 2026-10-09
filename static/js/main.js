// Boot, router, global state, photo status watcher.

import { h, clear, debounce } from './util.js';
import { api, onOfflineChange } from './api.js';
import { toast } from './components.js';
import { renderLogin } from './view-login.js';
import { renderCollect, refreshDraftIndicator, collectPreselectLocation } from './view-collect.js';
import { renderReview, refreshReviewBadge } from './view-review.js';
import { renderInventory, openItemSheetById, setInventoryLocation } from './view-inventory.js';
import { renderLocations } from './view-locations.js';

/* ---------- global state ---------- */
export const state = {
  session: null,
  locations: [],
  items: [],
  batches: [],
  showcases: new Map(),
  categories: [],
  bootLocation: null, // ?location=<id>
};

export async function loadLocations() {
  state.locations = await api.get('/api/locations');
  return state.locations;
}
export async function loadItems() {
  state.items = await api.get('/api/items');
  return state.items;
}
export async function loadBatches() {
  state.batches = await api.get('/api/batches');
  return state.batches;
}
export async function loadShowcases() {
  const rows = await api.get('/api/items/showcases');
  state.showcases = new Map(rows.map(r => [r.item_id, r]));
  return state.showcases;
}
export async function loadCategories() {
  if (!state.categories.length) state.categories = await api.get('/api/categories');
  return state.categories;
}

/* ---------- location helpers ---------- */
export function locationById(id) { return state.locations.find(l => l.id === id) || null; }
export function locationPath(id) {
  const parts = [];
  let cur = locationById(id);
  let guard = 0;
  while (cur && guard++ < 20) {
    parts.unshift(cur.name);
    cur = cur.parent_id ? locationById(cur.parent_id) : null;
  }
  return parts.length ? parts.join(' / ') : '位置已删除';
}
export function locationDescendants(id) {
  const out = new Set([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const loc of state.locations) {
      if (loc.parent_id && out.has(loc.parent_id) && !out.has(loc.id)) { out.add(loc.id); grew = true; }
    }
  }
  return out;
}
export function unlocatedLocation() { return state.locations.find(l => l.system_type === 'unlocated') || null; }

/* ---------- category datalist ---------- */
let datalistEl = null;
export function categoryDatalist() {
  if (!datalistEl) {
    datalistEl = h('datalist', { id: 'category-options' });
    document.body.append(datalistEl);
  }
  clear(datalistEl);
  for (const parent of state.categories) {
    if (!parent.children || !parent.children.length) {
      datalistEl.append(h('option', { value: parent.name }));
    }
    for (const child of parent.children || []) {
      datalistEl.append(h('option', { value: `${parent.name}/${child}` }));
    }
  }
  return 'category-options';
}

/* ---------- photo preview watcher ---------- */
const watched = new Map(); // photo id -> Set<HTMLImageElement>
let watchTimer = null;

export function watchPhoto(id, img) {
  if (!id) return;
  if (!watched.has(id)) watched.set(id, new Set());
  watched.get(id).add(img);
  scheduleWatch();
}

async function pollPhotoStatus() {
  watchTimer = null;
  if (!watched.size) return;
  let rows;
  try { rows = await api.get('/api/photos/status'); } catch { scheduleWatch(6000); return; }
  const byId = new Map(rows.map(r => [r.id, r]));
  for (const [id, imgs] of watched) {
    const row = byId.get(id);
    if (!row || row.status === 'ready') {
      for (const img of imgs) { img.src = `/photos/${id}?ready=${Date.now()}`; img.dataset.pending = ''; }
      watched.delete(id);
    } else if (row.status === 'failed') {
      for (const img of imgs) img.dataset.failed = '1';
    }
  }
  if (watched.size) scheduleWatch();
}
function scheduleWatch(delay = 2500) {
  if (!watchTimer && watched.size) watchTimer = setTimeout(pollPhotoStatus, delay);
}

/* ---------- network status ---------- */
const netEl = () => document.getElementById('net-status');
function setOnline(online) {
  const el = netEl();
  if (!el) return;
  el.textContent = online ? '在线' : '离线';
  el.classList.toggle('off', !online);
}
window.addEventListener('online', () => setOnline(true));
window.addEventListener('offline', () => setOnline(false));
onOfflineChange(off => setOnline(!off));

/* ---------- router ---------- */
const views = {
  collect: { el: () => document.getElementById('collect-view'), render: renderCollect },
  review: { el: () => document.getElementById('review-view'), render: renderReview },
  inventory: { el: () => document.getElementById('inventory-view'), render: renderInventory },
  locations: { el: () => document.getElementById('locations-view'), render: renderLocations },
};
let currentView = null;

export function navigate(name, { replace = false } = {}) {
  const hash = `#/${name}`;
  if (location.hash === hash) { showView(name); return; }
  if (replace) location.replace(hash);
  else location.hash = hash;
}

async function showView(name) {
  if (!views[name]) name = 'inventory';
  currentView = name;
  for (const [key, view] of Object.entries(views)) view.el().classList.toggle('hidden', key !== name);
  for (const btn of document.querySelectorAll('#tabbar button')) btn.classList.toggle('active', btn.dataset.view === name);
  await views[name].render(views[name].el());
}

window.addEventListener('hashchange', () => {
  const name = location.hash.replace(/^#\//, '') || 'inventory';
  showView(name);
});

/* ---------- boot ---------- */
async function bootApp() {
  document.getElementById('login-view').classList.add('hidden');
  document.getElementById('app').classList.remove('hidden');
  if (state.session.no_auth) document.getElementById('noauth-badge').classList.remove('hidden');
  setOnline(navigator.onLine);
  refreshDraftIndicator();

  const params = new URLSearchParams(location.search);
  const bootLoc = params.get('location');
  if (bootLoc) state.bootLocation = bootLoc;

  await Promise.all([loadLocations(), loadCategories()]);
  if (state.bootLocation && locationById(state.bootLocation)) {
    setInventoryLocation(state.bootLocation);
  }
  loadItems().catch(() => toast('库存读取失败', 'err'));
  loadBatches().then(() => refreshReviewBadge()).catch(() => {});
  loadShowcases().catch(() => {});

  for (const btn of document.querySelectorAll('#tabbar button')) {
    btn.addEventListener('click', () => navigate(btn.dataset.view));
  }
  const initial = location.hash.replace(/^#\//, '') || (state.bootLocation ? 'inventory' : 'inventory');
  navigate(views[initial] ? initial : 'inventory', { replace: true });
}

async function boot() {
  try {
    state.session = await api.get('/api/session');
  } catch {
    toast('无法连接服务', 'err');
    setTimeout(boot, 3000);
    return;
  }
  if (state.session.authenticated) { bootApp(); return; }
  renderLogin(() => bootApp());
}

window.addEventListener('inventory:unauthorized', () => {
  // Session expired mid-use: show login without losing local drafts.
  renderLogin(() => bootApp());
});

boot();
