// Boot, login, tab routing, global status (network / unsent draft / no-auth) and background polling.
import { api, isOnline } from './api.js';
import { on } from './bus.js';
import { state, loadLocations, loadItems, loadBatches, loadCategories } from './data.js';
import { h, icon, replace, toast, dropAllLayers } from './ui.js';
import { BATCH_BUSY, busyFeedback } from './logic.js';
import * as collect from './collect.js';
import * as review from './review.js';
import * as inventory from './inventory.js';
import * as locations from './locations.js';
import { openItem as openItemSheet } from './item.js';

const VIEWS = {
  collect: { title: '收集', icon: 'camera' },
  review: { title: '待整理', icon: 'inbox' },
  inventory: { title: '库存', icon: 'grid' },
  locations: { title: '位置', icon: 'tree' },
};
let current = null;
let booted = false;

const $ = id => document.getElementById(id);

function openItem(id) { openItemSheet(id, { go: navigate }); }

export function navigate(view, opts = {}) {
  if (!VIEWS[view]) view = 'collect';
  dropAllLayers();
  if (current === 'review' && view !== 'review') review.hide();
  if (current === 'locations' && view !== 'locations') locations.hide();
  current = view;
  for (const name of Object.keys(VIEWS)) $(`view-${name}`).hidden = name !== view;
  $('view-login').hidden = true;
  document.querySelector('.tabbar').hidden = false;
  for (const b of document.querySelectorAll('.tabbar button')) b.setAttribute('aria-current', String(b.dataset.view === view));
  $('title').textContent = VIEWS[view].title;
  document.title = `${VIEWS[view].title} · 有物`;
  const url = view === 'inventory' && opts.location ? `/?location=${encodeURIComponent(opts.location)}` : view === 'collect' ? '/' : `/?view=${view}`;
  history.replaceState({ view, layer: 0 }, '', url);
  if (view === 'collect') { if (opts.location) collect.presetLocation(opts.location); collect.render(); }
  if (view === 'review') { review.show({ focus: opts.focusBatch }); loadBatches().then(review.syncLocal).then(() => review.render()).catch(() => {}); }
  if (view === 'inventory') { if ('location' in opts) inventory.setLocation(opts.location || null); else inventory.renderResults(); }
  if (view === 'locations') locations.render();
  window.scrollTo(0, 0);
  renderStatus();
}

function renderStatus() {
  const chips = [];
  if (!isOnline()) chips.push(h('span.status-chip.offline#net-status', icon('offline', 'xs'), '离线'));
  if (current !== 'collect' && collect.hasPendingDraft()) chips.push(h('button.status-chip.draft#draft-status', { type: 'button', on: { click: () => navigate('collect') } }, icon('upload', 'xs'), '草稿未提交'));
  if (state.session?.no_auth) chips.push(h('span.status-chip.noauth', '免口令'));
  replace($('status'), chips);
  const n = review.pendingCount();
  const badge = document.querySelector('[data-view="review"] .badge-n');
  badge.textContent = n > 99 ? '99+' : String(n);
  badge.hidden = !n;
}

// Poll batches while anything is processing; slow heartbeat otherwise.
let pollTimer;
function schedulePoll() {
  clearTimeout(pollTimer);
  const active = state.batches.some(b => BATCH_BUSY.has(b.status) || busyFeedback(b));
  pollTimer = setTimeout(async () => {
    if (document.visibilityState === 'visible') {
      try { await loadBatches(); await review.syncLocal(); if (current === 'review') review.render(); } catch { /* offline */ }
    }
    schedulePoll();
  }, active ? 2500 : 20000);
}

function loginView(message) {
  const pw = h('input#password', { type: 'password', autocomplete: 'current-password', placeholder: '访问口令', 'aria-label': '访问口令', enterkeyhint: 'go' });
  const err = h('p.form-error#login-error', message || '');
  const btn = h('button.btn.primary.wide', { type: 'submit' }, '进入');
  const form = h('form.login-card#login-form', h('div.logo', '有物'), pw, err, btn);
  form.addEventListener('submit', async e => {
    e.preventDefault();
    btn.disabled = true;
    err.textContent = '';
    try {
      await api('/api/login', { method: 'POST', body: { password: pw.value } });
      await start();
    } catch (ex) {
      err.textContent = ex.status === 429 ? `${ex.message}` : ex.message;
      pw.select();
    } finally { btn.disabled = false; }
  });
  for (const name of Object.keys(VIEWS)) $(`view-${name}`).hidden = true;
  document.querySelector('.tabbar').hidden = true;
  $('title').textContent = '';
  replace($('view-login'), form);
  $('view-login').hidden = false;
  setTimeout(() => pw.focus(), 100);
}

async function start() {
  state.session = await api('/api/session');
  if (!state.session.authenticated) { loginView(); return; }
  await Promise.all([loadLocations(), collect.loadDraft()]);
  if (!booted) {
    booted = true;
    collect.mount($('view-collect'), navigate);
    review.mount($('view-review'), navigate, openItem);
    inventory.mount($('view-inventory'), navigate, openItem);
    locations.mount($('view-locations'), navigate);
    on('batches', () => { renderStatus(); schedulePoll(); });
    on('batches-busy', () => { renderStatus(); schedulePoll(); });
    on('review-count', renderStatus);
    on('draft', renderStatus);
    on('network', online => { renderStatus(); if (online) { collect.render(); review.flushAll(); } });
    on('unauthorized', () => { if (!$('view-login').hidden) return; loginView('登录已过期，请重新输入口令'); });
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') review.flushAll();
      else loadBatches().then(review.syncLocal).then(() => current === 'review' && review.render()).catch(() => {});
    });
    addEventListener('pagehide', () => review.flushAll());
  }
  loadCategories();
  const params = new URLSearchParams(location.search);
  const loc = params.get('location');
  const view = loc ? 'inventory' : params.get('view') || 'collect';
  await Promise.all([loadItems().catch(e => toast(e.message, { kind: 'error' })), loadBatches().then(review.syncLocal).catch(() => {})]);
  if (loc && !state.index.has(loc)) toast('二维码对应的位置不存在', { kind: 'warn' });
  navigate(view, loc && state.index.has(loc) ? { location: loc } : {});
  schedulePoll();
}

function shell() {
  const tabs = Object.entries(VIEWS).map(([name, v]) => h('button', { type: 'button', dataset: { view: name }, on: { click: () => navigate(name) } },
    h('span.tab-icon', icon(v.icon), name === 'review' ? h('span.badge-n', { hidden: true }) : null), h('span.tab-label', v.title)));
  document.querySelector('.tabbar').replaceChildren(...tabs);
}

shell();
start().catch(e => {
  replace($('view-login'), h('div.login-card', h('div.logo', '有物'), h('p.form-error', e.message), h('button.btn.wide', { type: 'button', on: { click: () => location.reload() } }, '重试')));
  $('view-login').hidden = false;
});
