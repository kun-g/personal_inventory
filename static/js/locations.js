// 位置: tree with counts, inline management and batch label printing.
import { api } from './api.js';
import { on } from './bus.js';
import { state, loadLocations } from './data.js';
import { h, icon, replace, toast, openSheet, field, busy } from './ui.js';
import { locationTree, totalCounts, locationPath, uuid, isCarry, isUnlocated } from './logic.js';
import { openNewLocation, openLocationPicker, locationGlyph } from './pickers.js';

const s = { archived: false, printing: false, picked: new Set() };
let root, go;

function row({ loc, depth }, totals) {
  const sys = loc.is_system;
  const checked = s.picked.has(loc.id);
  const main = h('button.loc-main', { type: 'button', dataset: { code: loc.code }, on: { click: () => (s.printing ? toggle(loc.id) : go('inventory', { location: loc.id })) } },
    h('span.indent', { style: { width: `${depth * 18}px` } }),
    s.printing ? h('span.check', { role: 'checkbox', 'aria-checked': String(checked) }, icon('check')) : null,
    locationGlyph(loc),
    h('span.loc-name', loc.name, loc.archived ? h('small.warn-text', ' 已归档') : null, sys ? null : h('small.mono.muted', loc.code)),
    h('span.loc-count', String(totals.get(loc.id) || 0)));
  return h('li.loc-row', { class: [sys ? 'system' : '', loc.archived ? 'archived' : '', checked ? 'checked' : ''].join(' '), dataset: { id: loc.id } },
    main,
    s.printing ? null : h('button.icon-btn', { type: 'button', 'aria-label': `管理 ${loc.name}`, on: { click: () => manage(loc.id) } }, icon('more')));
}

function toggle(id) {
  if (s.picked.has(id)) s.picked.delete(id); else s.picked.add(id);
  render();
}

export function printLabels(ids) {
  const host = document.getElementById('print-root');
  replace(host, ids.map(id => {
    const loc = state.index.get(id);
    return h('div.label', h('img', { src: `/api/locations/${id}/qr`, alt: '' }), h('div.label-text', h('b', loc.code), h('span', loc.name), loc.parent_id ? h('small', locationPath(state.index, loc.parent_id)) : null));
  }));
  const imgs = [...host.querySelectorAll('img')];
  Promise.all(imgs.map(img => (img.complete ? null : new Promise(r => { img.onload = img.onerror = r; })))).then(() => window.print());
}

function manage(id) {
  const loc = state.index.get(id);
  const sys = !!loc.is_system;
  const name = h('input', { type: 'text', value: loc.name, maxlength: '80', 'aria-label': '名称' });
  const code = h('input.mono', { type: 'text', value: loc.code, maxlength: '30', disabled: sys, autocapitalize: 'characters', 'aria-label': '短编号' });
  let parent = loc.parent_id;
  const parentBtn = h('button.select-btn', { type: 'button', disabled: sys });
  const showParent = () => replace(parentBtn, h('span.select-text', parent ? locationPath(state.index, parent) : '无（顶层）'), icon('down'));
  parentBtn.onclick = () => openLocationPicker({ value: parent, title: '上级位置', onPick: v => { parent = state.index.get(v)?.is_system || v === id ? null : v; showParent(); } });
  showParent();
  const error = h('p.form-error');
  const ops = new Map();
  const opFor = sig => { if (!ops.has(sig)) ops.set(sig, uuid()); return ops.get(sig); };

  const save = h('button.btn.primary.wide', { type: 'button' }, '保存');
  save.onclick = busy(save, async () => {
    error.textContent = '';
    const changes = {};
    const parts = [];
    if (name.value.trim() !== loc.name) { changes.name = name.value.trim(); parts.push('改名'); }
    if (!sys && code.value.trim().toUpperCase() !== loc.code) { changes.code = code.value.trim().toUpperCase(); parts.push('改短编号'); }
    if (!sys && (parent || null) !== (loc.parent_id || null)) { changes.parent_id = parent || null; parts.push('移动层级'); }
    if (!parts.length) { sheet.close(); return; }
    const body = { ...changes, version: loc.version, reason: parts.join('、') };
    try {
      await api(`/api/locations/${id}`, { method: 'PUT', body: { ...body, operation_id: opFor(JSON.stringify(body)) } });
      await loadLocations();
      toast('已保存', { kind: 'ok' });
      sheet.close();
    } catch (e) { error.textContent = e.message; if (e.status === 409) loadLocations(); }
  });

  const archive = sys ? null : h('button.btn.ghost', { type: 'button' }, icon('archive'), loc.archived ? '取消归档' : '归档');
  if (archive) archive.onclick = busy(archive, async () => {
    const body = { archived: !loc.archived, version: loc.version, reason: loc.archived ? '取消归档' : '归档' };
    try { await api(`/api/locations/${id}/archive`, { method: 'POST', body: { ...body, operation_id: opFor(JSON.stringify(body)) } }); await loadLocations(); toast(body.reason + '完成', { kind: 'ok' }); sheet.close(); } catch (e) { error.textContent = e.message; }
  });
  const del = sys ? null : h('button.btn.ghost.danger', { type: 'button' }, icon('trash'), '删除');
  if (del) del.onclick = busy(del, async () => {
    if (del.dataset.armed !== '1') { del.dataset.armed = '1'; del.lastChild.textContent = '再点一次删除'; return; }
    const body = { version: loc.version, reason: '删除空位置' };
    try { await api(`/api/locations/${id}`, { method: 'DELETE', body: { ...body, operation_id: opFor(JSON.stringify(body)) } }); await loadLocations(); toast(`已删除 ${loc.name}`, { kind: 'ok' }); sheet.close(); }
    catch (e) {
      const c = e.body?.counts;
      error.textContent = c ? `${e.message}（物品 ${c.items}、子位置 ${c.children}、批次 ${c.batches}）` : e.message;
      del.dataset.armed = '0'; del.lastChild.textContent = '删除';
    }
  });

  const label = h('div.label-preview', h('img', { src: `/api/locations/${id}/qr`, alt: `${loc.name} 二维码` }), h('div', h('b.mono', loc.code), h('span', loc.name)));
  const body = h('div.stack',
    label,
    h('div.actions.two', h('button.btn', { type: 'button', on: { click: () => printLabels([id]) } }, icon('print'), '打印标签'),
      h('button.btn', { type: 'button', on: { click: () => { sheet.close(); setTimeout(() => go('inventory', { location: id }), 50); } } }, icon('grid'), '查看物品')),
    field('名称', name), field('短编号', code), field('上级', parentBtn),
    error,
    h('div.actions.wrap',
      h('button.btn.ghost', { type: 'button', on: { click: () => openNewLocation({ parentId: sys ? null : id }) } }, icon('plus'), '新建子位置'),
      archive, del));
  const sheet = openSheet({ title: loc.name, body, footer: save, className: 'compact' });
}

export function render() {
  if (!root) return;
  const rows = locationTree(state.locations, { archived: s.archived });
  const totals = totalCounts(state.locations);
  const hasArchived = state.locations.some(l => l.archived);
  const system = rows.filter(r => isCarry(r.loc) || isUnlocated(r.loc));
  const rest = rows.filter(r => !system.includes(r));
  const toolbar = h('div.loc-toolbar',
    h('button.btn.small#location-new', { type: 'button', on: { click: () => openNewLocation({}) } }, icon('plus'), '新建'),
    h('button.btn.small.ghost', { type: 'button', 'aria-pressed': String(s.printing), on: { click: () => { s.printing = !s.printing; s.picked.clear(); render(); } } }, icon('print'), s.printing ? '取消' : '打印标签'),
    hasArchived ? h('button.btn.small.ghost', { type: 'button', 'aria-pressed': String(s.archived), on: { click: () => { s.archived = !s.archived; render(); } } }, s.archived ? '隐藏归档' : '显示归档') : null);
  replace(root, toolbar,
    h('ul.loc-list.system', system.map(r => row({ ...r, depth: 0 }, totals))),
    rest.length ? h('ul.loc-list', rest.map(r => row(r, totals))) : h('div.empty', icon('tree', 'empty-icon'), h('p', '还没有位置'), h('button.btn', { type: 'button', on: { click: () => openNewLocation({}) } }, icon('plus'), '新建位置')));
  const bar = document.getElementById('bulk-bar');
  if (s.printing) {
    const go = h('button.btn.primary', { type: 'button', disabled: !s.picked.size, on: { click: () => printLabels([...s.picked]) } }, icon('print'), `打印 ${s.picked.size} 张`);
    replace(bar, h('span.bulk-n', s.picked.size ? `已选 ${s.picked.size}` : '点选位置'), h('span.spacer'), go);
    bar.hidden = false;
    document.body.classList.add('has-bulk');
  }
}

export function hide() {
  if (s.printing) { s.printing = false; s.picked.clear(); }
  document.getElementById('bulk-bar').hidden = true;
  document.body.classList.remove('has-bulk');
}

export function mount(el, navigate) {
  root = el;
  go = navigate;
  on('locations', render);
}
