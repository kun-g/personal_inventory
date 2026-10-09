// Shared server state with small loaders; views subscribe through the bus.
import { api, photoURL } from './api.js';
import { emit } from './bus.js';
import { locationIndex, categoryOptions } from './logic.js';

export const state = {
  session: null,
  locations: [],
  index: new Map(),
  items: [],
  showcases: new Map(),
  batches: [],
  categories: [],
  categoryOptions: [],
};

export async function loadLocations() {
  state.locations = await api('/api/locations');
  state.index = locationIndex(state.locations);
  emit('locations');
  return state.locations;
}

export async function loadItems() {
  const [items, showcases] = await Promise.all([api('/api/items'), api('/api/items/showcases').catch(() => [])]);
  state.items = items;
  state.showcases = new Map(showcases.map(s => [s.item_id, s]));
  emit('items');
  return items;
}

export async function loadBatches() {
  state.batches = await api('/api/batches');
  emit('batches');
  return state.batches;
}

let categoriesLoading;
export function loadCategories() {
  if (state.categories.length) return Promise.resolve(state.categories);
  categoriesLoading ||= api('/api/categories').then(table => {
    state.categories = table;
    state.categoryOptions = categoryOptions(table);
    emit('categories');
    return table;
  }).catch(() => { categoriesLoading = null; return []; });
  return categoriesLoading;
}

// Category datalist shared by every category input on the page.
export function categoryList() {
  let list = document.getElementById('category-options');
  if (!list) { list = document.createElement('datalist'); list.id = 'category-options'; document.body.append(list); }
  const fill = () => list.replaceChildren(...state.categoryOptions.map(v => Object.assign(document.createElement('option'), { value: v })));
  if (state.categoryOptions.length) fill(); else loadCategories().then(fill);
  return 'category-options';
}

// ---------- preview readiness: swap placeholders once /api/photos/status says ready ----------
const watched = new Map(); // photoId -> Set<img>
let pollTimer = null;

export function photoImg(id, { variant, alt = '', className = '' } = {}) {
  const img = document.createElement('img');
  img.alt = alt;
  img.loading = 'lazy';
  img.decoding = 'async';
  if (className) img.className = className;
  img.src = photoURL(id, variant);
  img.dataset.photo = id;
  if (variant) img.dataset.variant = variant;
  watch(id, img);
  return img;
}

const known = new Map(); // photoId -> status
function watch(id, img) {
  const status = known.get(id);
  if (status === 'ready') return;
  if (!watched.has(id)) watched.set(id, new Set());
  watched.get(id).add(img);
  schedule(status ? 2500 : 300);
}

function schedule(delay) {
  if (pollTimer) return;
  pollTimer = setTimeout(poll, delay);
}

async function poll() {
  pollTimer = null;
  for (const [id, imgs] of watched) for (const img of imgs) if (!img.isConnected) imgs.delete(img);
  for (const [id, imgs] of watched) if (!imgs.size) watched.delete(id);
  if (!watched.size) return;
  const before = new Map([...watched.keys()].map(id => [id, known.get(id)]));
  try {
    const rows = await api('/api/photos/status');
    for (const r of rows) known.set(r.id, r.status);
  } catch { /* offline: try later */ }
  for (const [id, imgs] of watched) {
    const status = known.get(id);
    if (status === 'ready') {
      if (before.get(id) !== undefined) for (const img of imgs) { img.src = `${photoURL(id, img.dataset.variant)}?r=${Date.now()}`; img.closest('.ph')?.classList.remove('ph-failed'); }
      watched.delete(id);
    } else if (status === 'failed') {
      for (const img of imgs) img.closest('.ph')?.classList.add('ph-failed');
    }
  }
  if (watched.size) schedule(2500);
}

export async function retryPreview(id) {
  await api(`/api/photos/${id}/retry`, { method: 'POST', body: {} });
  known.set(id, 'queued');
  schedule(1500);
}

export function previewFailed(id) { return known.get(id) === 'failed'; }
