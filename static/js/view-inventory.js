// Inventory view: search + filters + showcase cards; ?location= banner mode.

import { h, clear, fmtQuantity, IDENTITY_LABELS } from './util.js';
import { api } from './api.js';
import { toast, toastError, openLocationPicker } from './components.js';
import { state, loadItems, loadShowcases, locationById, locationPath, locationDescendants, unlocatedLocation, watchPhoto, navigate } from './main.js';
import { openItemSheet } from './view-item.js';

const filter = { q: '', location: '', state: '' };
let els = null;

export function setInventoryLocation(id) { filter.location = id; }

export async function renderInventory(root) {
  clear(root);
  const search = h('input', { id: 'search-input', type: 'search', placeholder: '搜索名称、型号、分类、备注或位置', value: filter.q, 'aria-label': '搜索物品' });
  const locChip = h('button', { id: 'filter-location', class: `chip ${filter.location ? 'on' : ''}`, type: 'button' });
  const count = h('span', { id: 'inventory-count', class: 'count' });
  const grid = h('div', { id: 'inventory-grid' });
  const banner = h('div', { id: 'location-banner', class: 'hidden' });
  const stateRow = h('div', { class: 'filter-row', id: 'filter-state' },
    stateChip('', '全部状态'), stateChip('pending', '待确认'), stateChip('usable', '可用'), stateChip('unlocated', '未定位'));

  function stateChip(value, label) {
    return h('button', { class: `chip ${filter.state === value ? 'on' : ''}`, type: 'button', dataset: { state: value }, onclick: () => { filter.state = value; renderInventory(root); } }, label);
  }

  renderLocChip();
  search.addEventListener('input', () => { filter.q = search.value; renderGrid(); });
  search.addEventListener('search', () => { filter.q = search.value; renderGrid(); });
  locChip.addEventListener('click', () => openLocationPicker({
    locations: () => state.locations,
    path: locationPath,
    allowCreate: false,
    currentId: filter.location || null,
    onPicked: id => { filter.location = id; renderInventory(root); },
  }));

  els = { root, grid, count, banner, locChip };
  root.append(
    h('div', { class: 'view-head' }, h('h1', {}, '库存'), h('div', { class: 'spacer' }), count),
    h('div', { class: 'search-row' }, search),
    h('div', { class: 'filter-row' }, locChip, ...stateRow.children),
    banner,
    grid);

  try {
    await Promise.all([loadItems(), loadShowcases().catch(() => null)]);
  } catch (err) { toastError(err); }
  renderBanner();
  renderGrid();
}

function renderLocChip() {
  if (!els) return;
  clear(els.locChip);
  els.locChip.append(filter.location ? locationPath(filter.location) : '全部位置');
  els.locChip.classList.toggle('on', !!filter.location);
}

function renderBanner() {
  if (!els) return;
  clear(els.banner);
  if (!filter.location || !locationById(filter.location)) { els.banner.classList.add('hidden'); return; }
  els.banner.classList.remove('hidden');
  els.banner.append(
    h('span', {}, locationPath(filter.location)),
    h('span', { class: 'spacer' }),
    h('button', { id: 'location-collect', class: 'btn soft sm', type: 'button', onclick: async () => {
      const { collectPreselectLocation } = await import('./view-collect.js');
      collectPreselectLocation(filter.location);
      navigate('collect');
    } }, '在此收集'),
    h('button', { class: 'btn ghost sm', type: 'button', 'aria-label': '清除位置筛选', onclick: () => { filter.location = ''; renderInventory(els.root); } }, '✕'));
}

function matches(item) {
  if (filter.location) {
    const ids = locationDescendants(filter.location);
    if (!ids.has(item.location_id)) return false;
  }
  if (filter.state) {
    if (filter.state === 'pending' && item.identity !== 'pending') return false;
    if (filter.state === 'usable' && item.condition !== 'usable') return false;
    if (filter.state === 'unlocated') {
      const unloc = unlocatedLocation();
      if (!unloc || item.location_id !== unloc.id) return false;
    }
  }
  const q = filter.q.trim().toLowerCase();
  if (!q) return true;
  const locName = locationPath(item.location_id).toLowerCase();
  const hay = [item.name, item.model, item.category, item.notes, locName].filter(Boolean).join('\n').toLowerCase();
  return hay.includes(q);
}

function renderGrid() {
  if (!els) return;
  clear(els.grid);
  const items = state.items.filter(matches);
  els.count.textContent = `${items.length} 件`;
  if (!items.length) {
    els.grid.append(h('div', { class: 'empty' }, h('span', { class: 'glyph' }, '⌕'), h('p', {}, filter.q || filter.location || filter.state ? '没有符合条件的物品' : '还没有物品，去收集第一件吧')));
    return;
  }
  for (const item of items) els.grid.append(itemCard(item));
}

function itemCard(item) {
  const sc = state.showcases.get(item.id);
  const pic = h('span', { class: `pic bg-${(sc && sc.background) || 'studio'}` });
  if (sc && sc.url) {
    pic.append(h('img', { src: sc.url, alt: item.name, loading: 'lazy', class: sc.resolved_kind === 'cutout' ? 'cutout' : '' }));
    if (sc.label && sc.label !== '实拍') pic.append(h('span', { class: 'kind' }, sc.label));
  } else if (item.photos && item.photos.length) {
    const img = h('img', { src: `/photos/${item.photos[0]}`, alt: item.name, loading: 'lazy' });
    pic.append(img);
    watchPhoto(item.photos[0], img);
  } else {
    pic.append(h('span', { class: 'initial', 'aria-hidden': 'true' }, (item.name || '物').trim().slice(0, 1)));
  }
  const card = h('button', { class: 'item-card', type: 'button', dataset: { itemId: item.id } },
    pic,
    h('span', { class: 'body' },
      h('span', { class: 'name' }, item.name || '待识别物品'),
      h('span', { class: 'loc' }, locationPath(item.location_id)),
      h('span', { class: 'foot' },
        h('span', { class: 'qty' }, fmtQuantity(item)),
        h('span', { class: 'spacer' }),
        item.identity === 'pending' ? h('span', { class: 'tag warn' }, '待确认') : null)));
  card.addEventListener('click', () => openItemSheet(item.id));
  return card;
}

export function openItemSheetById(itemId) {
  openItemSheet(itemId);
}
