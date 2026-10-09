// 库存: photo-first grid with instant client-side search and filters; QR scans land here scoped to a location.
import { on } from './bus.js';
import { state, photoImg } from './data.js';
import { h, icon, replace } from './ui.js';
import { filterItems, descendants, formatQuantity, locationPath, isCarry, isUnlocated } from './logic.js';
import { openLocationPicker, locationGlyph } from './pickers.js';

const STATUS = { all: '全部', pending: '待确认', usable: '可用', unlocated: '未定位' };
const s = { query: '', status: 'all', location: null };
let root, results, chips, scopeEl, go, openItem;

export function setLocation(id) {
  s.location = id;
  renderScope();
  renderResults();
}

export function media(item, { large = false } = {}) {
  const sc = state.showcases.get(item.id);
  const bg = sc?.background || 'studio';
  const wrap = h(`div.media.bg-${bg}`);
  if (sc?.url && sc.resolved_kind === 'cutout') {
    const img = h('img.cut', { src: sc.url, alt: '', loading: 'lazy', decoding: 'async' });
    img.onerror = () => { if (item.photos[0]) img.replaceWith(photoImg(item.photos[0], { className: 'cover' })); };
    wrap.append(img);
  } else if (sc?.url && sc.resolved_kind !== 'original') {
    wrap.append(h('img.cut', { src: sc.url, alt: '', loading: 'lazy' }));
    if (sc.label) wrap.append(h('span.media-tag', sc.label));
  } else if (item.photos[0]) {
    wrap.append(photoImg(item.photos[0], { className: 'cover' }));
  } else {
    wrap.classList.add('no-photo');
    wrap.append(h('span.initial', [...(item.name || '?')][0]));
  }
  if (large) wrap.classList.add('large');
  return wrap;
}

function card(item) {
  const loc = state.index.get(item.location_id);
  const qty = formatQuantity(item);
  return h('button.card', { type: 'button', dataset: { id: item.id }, on: { click: () => openItem(item.id) } },
    media(item),
    item.identity === 'pending' ? h('span.flag', '待确认') : null,
    item.condition === 'broken' ? h('span.flag.bad', '损坏') : null,
    h('span.card-body',
      h('b.card-name', item.name),
      h('span.card-meta',
        h('span.card-loc', isCarry(loc) ? icon('carry', 'xs') : isUnlocated(loc) ? icon('question', 'xs') : null, loc ? loc.name : '—'),
        h('span.card-qty', { class: item.precision === 'unknown' ? 'unknown' : '' }, qty))));
}

function renderChips() {
  const locChip = s.location
    ? h('button.chip.on', { type: 'button', on: { click: () => setLocation(null) } }, icon('pin', 'xs'), state.index.get(s.location)?.name || '位置', icon('x', 'xs'))
    : h('button.chip', { type: 'button', on: { click: () => openLocationPicker({ value: null, title: '按位置筛选', includeArchived: true, onPick: setLocation }) } }, icon('pin', 'xs'), '位置');
  replace(chips, Object.entries(STATUS).map(([k, t]) => h('button.chip', { type: 'button', class: s.status === k ? 'on' : '', 'aria-pressed': String(s.status === k), on: { click: () => { s.status = k; renderChips(); renderResults(); } } }, t)), locChip);
}

function renderScope() {
  if (!scopeEl) return;
  const loc = state.index.get(s.location);
  if (!loc) { scopeEl.hidden = true; replace(scopeEl); renderChips(); return; }
  scopeEl.hidden = false;
  replace(scopeEl,
    h('div.scope-text', locationGlyph(loc), h('span', loc.parent_id ? h('small', locationPath(state.index, loc.parent_id)) : null, h('b', loc.name))),
    h('button.btn.small', { type: 'button', on: { click: () => go('collect', { location: loc.id }) } }, icon('camera'), '在此收集'),
    h('button.icon-btn', { type: 'button', 'aria-label': '取消位置筛选', on: { click: () => setLocation(null) } }, icon('x')));
  renderChips();
}

export function renderResults() {
  if (!results) return;
  const locationIds = s.location ? descendants(state.locations, s.location) : null;
  const list = filterItems(state.items, { query: s.query, status: s.status, locationIds, index: state.index });
  const count = h('p.result-count', `${list.length} 件`);
  if (!list.length) {
    replace(results, h('div.empty', icon('search', 'empty-icon'), h('p', state.items.length ? '没有匹配的物品' : '库存还是空的'),
      s.location ? h('button.btn', { type: 'button', on: { click: () => go('collect', { location: s.location }) } }, icon('camera'), '在此收集') : null));
    return;
  }
  replace(results, count, h('div.cards', list.slice(0, 400).map(card)));
}

export function mount(el, navigate, itemOpener) {
  root = el;
  go = navigate;
  openItem = itemOpener;
  const search = h('input.search-input#inventory-search', { type: 'search', placeholder: '搜索名称、型号、分类、备注、位置', autocomplete: 'off', enterkeyhint: 'search', 'aria-label': '搜索库存' });
  search.addEventListener('input', () => { s.query = search.value; renderResults(); });
  chips = h('div.chips');
  scopeEl = h('div.scope', { hidden: true });
  results = h('div.results');
  replace(root, h('div.inv-head', h('div.search-box', icon('search'), search), chips), scopeEl, results);
  renderChips();
  on('items', renderResults);
  on('locations', () => { renderScope(); renderResults(); });
}
