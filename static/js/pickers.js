// Location picker and the "new location" form, reused by collect, review, item and locations views.
import { api } from './api.js';
import { state, loadLocations } from './data.js';
import { h, icon, openSheet, replace, toast, field, busy } from './ui.js';
import { locationTree, locationPath, isCarry, isUnlocated, uuid, suggestCode } from './logic.js';

export function locationGlyph(loc) {
  if (isCarry(loc)) return icon('carry', 'loc-glyph carry');
  if (isUnlocated(loc)) return icon('question', 'loc-glyph unlocated');
  return h('span.code', loc.code);
}

export function locationLabel(id) {
  const loc = state.index.get(id);
  if (!loc) return '选择位置';
  return loc.name;
}

export function openLocationPicker({ value, onPick, title = '存放位置', includeArchived = false }) {
  const search = h('input', { type: 'search', placeholder: '搜索位置名称或编号', autocomplete: 'off', enterkeyhint: 'search' });
  const list = h('div.picker-list', { role: 'listbox' });
  const render = () => {
    const q = search.value.trim().toLowerCase();
    const rows = locationTree(state.locations, { archived: includeArchived });
    const items = rows.filter(r => !q || `${r.loc.name} ${r.loc.code} ${locationPath(state.index, r.loc.id)}`.toLowerCase().includes(q));
    replace(list, items.map(({ loc, depth }) => h('button.picker-row', {
      type: 'button', role: 'option', 'aria-selected': String(loc.id === value), dataset: { id: loc.id, code: loc.code },
      class: loc.id === value ? 'selected' : '',
      on: { click: () => { onPick(loc.id); sheet.close(); } },
    },
    h('span.indent', { style: { width: `${q ? 0 : depth * 16}px` } }),
    locationGlyph(loc),
    h('span.picker-name', loc.name, q && depth ? h('small', locationPath(state.index, loc.parent_id)) : null),
    loc.id === value ? icon('check', 'picker-check') : null)));
    if (!items.length) list.append(h('p.empty-line', '没有匹配的位置'));
  };
  search.addEventListener('input', render);
  const add = h('button.btn.ghost.wide', { type: 'button', on: { click: () => openNewLocation({ parentId: state.index.get(value)?.is_system ? null : value, onCreated: id => { onPick(id); sheet.close(); } }) } }, icon('plus'), '新建位置');
  const sheet = openSheet({ title, body: [h('div.picker-search', search), list], footer: add, className: 'picker' });
  render();
  return sheet;
}

export function openNewLocation({ parentId = null, onCreated }) {
  const id = uuid();
  let parent = parentId;
  const parentBtn = h('button.select-btn', { type: 'button' });
  const showParent = () => replace(parentBtn, h('span.select-text', parent ? locationPath(state.index, parent) : '无（顶层）'), icon('down'));
  parentBtn.onclick = () => openLocationPicker({ value: parent, title: '上级位置', onPick: v => { parent = state.index.get(v)?.is_system ? null : v; code.value = code.dataset.auto === '1' ? suggestCode(state.locations, parent) : code.value; showParent(); } });
  showParent();
  const name = h('input', { type: 'text', maxlength: '80', required: true, placeholder: '例如 A盒', autocomplete: 'off', name: 'location-name' });
  const code = h('input.mono', { type: 'text', maxlength: '30', required: true, autocapitalize: 'characters', autocomplete: 'off', name: 'location-code', value: suggestCode(state.locations, parent), dataset: { auto: '1' } });
  code.addEventListener('input', () => { code.dataset.auto = '0'; });
  const error = h('p.form-error');
  const save = h('button.btn.primary.wide', { type: 'submit' }, '创建');
  const form = h('form.stack', field('上级', parentBtn), field('名称', name), field('短编号', code), error);
  const submit = busy(save, async () => {
    error.textContent = '';
    if (!name.value.trim() || !code.value.trim()) { error.textContent = '请填写名称和短编号'; return; }
    try {
      await api('/api/locations', { method: 'POST', body: { id, name: name.value.trim(), code: code.value.trim().toUpperCase(), parent_id: parent } });
      await loadLocations();
      toast(`已创建 ${name.value.trim()}`, { kind: 'ok' });
      sheet.close();
      onCreated?.(id);
    } catch (e) { error.textContent = e.message; }
  });
  form.addEventListener('submit', e => { e.preventDefault(); submit(); });
  save.addEventListener('click', e => { e.preventDefault(); submit(); });
  const sheet = openSheet({ title: '新建位置', body: form, footer: save, className: 'compact' });
  setTimeout(() => name.focus(), 250);
  return sheet;
}

export function locationButton(getValue, onPick, { placeholder = '选择位置', includeArchived = false } = {}) {
  const btn = h('button.select-btn.loc-select', { type: 'button' });
  const render = () => {
    const v = getValue();
    const loc = state.index.get(v);
    replace(btn, loc ? locationGlyph(loc) : icon('pin'),
      h('span.select-text', loc ? h('b', loc.name) : h('span.muted', placeholder), loc?.parent_id ? h('small', locationPath(state.index, loc.parent_id)) : null,
        loc?.archived ? h('small.warn-text', '已归档') : null),
      icon('down'));
  };
  btn.onclick = () => openLocationPicker({ value: getValue(), includeArchived, onPick: v => { onPick(v); render(); } });
  btn.refresh = render;
  render();
  return btn;
}
