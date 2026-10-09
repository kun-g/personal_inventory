// Shared UI components: toast, sheet (with back-gesture close), location picker,
// segmented control, photo thumbnails, zoom overlay.

import { h, clear, uuid } from './util.js';
import { api, ApiError } from './api.js';

/* ---------- toast ---------- */
export function toast(message, kind = '') {
  const region = document.getElementById('toast-region');
  const el = h('div', { class: `toast ${kind}`, role: 'status' }, message);
  region.append(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .3s'; setTimeout(() => el.remove(), 320); }, 3400);
  while (region.children.length > 3) region.firstChild.remove();
  return el;
}
export function toastError(err) {
  if (err instanceof ApiError && err.offline) toast('连接中断，操作会保留在本机，恢复后请重试', 'err');
  else toast((err && err.message) || '操作失败', 'err');
}

/* ---------- sheet stack ---------- */
const stack = [];

export function openSheet(id, { title, body, foot, onClose, wide } = {}) {
  const mask = h('div', { class: 'sheet-mask', onclick: () => closeSheet(id) });
  const sheet = h('section', { class: 'sheet', id, role: 'dialog', 'aria-label': title || '' });
  const head = h('div', { class: 'sheet-head' },
    h('h2', {}, title || ''), h('div', { class: 'spacer' }),
    h('button', { class: 'btn ghost sm', type: 'button', 'aria-label': '关闭', onclick: () => closeSheet(id) }, '✕'));
  const bodyEl = h('div', { class: 'sheet-body' }, body || []);
  sheet.append(head, bodyEl);
  if (foot) sheet.append(h('div', { class: 'sheet-foot' }, foot));
  document.body.append(mask, sheet);
  if (wide) sheet.style.maxWidth = '720px';
  requestAnimationFrame(() => { mask.classList.add('open'); sheet.classList.add('open'); });
  const entry = { id, mask, sheet, bodyEl, onClose, closed: false };
  stack.push(entry);
  history.pushState({ sheet: id }, '');
  entry.close = () => closeSheet(id);
  return entry;
}

export function closeSheet(id) {
  const idx = stack.findIndex(e => e.id === id);
  if (idx === -1) return;
  const [entry] = stack.splice(idx, 1);
  dismiss(entry);
  if (history.state && history.state.sheet === id) history.back();
}

function dismiss(entry) {
  if (entry.closed) return;
  entry.closed = true;
  entry.mask.classList.remove('open');
  entry.sheet.classList.remove('open');
  setTimeout(() => { entry.mask.remove(); entry.sheet.remove(); }, 260);
  if (entry.onClose) entry.onClose();
}

export function sheetIsOpen(id) { return stack.some(e => e.id === id); }
export function getSheet(id) { return stack.find(e => e.id === id); }

window.addEventListener('popstate', () => {
  const top = stack[stack.length - 1];
  if (top) dismiss(top);
});

/* ---------- zoom overlay ---------- */
export function zoomPhoto(src) {
  const overlay = h('div', { id: 'zoom-view', role: 'dialog', 'aria-label': '查看照片' },
    h('img', { src, alt: '照片放大' }),
    h('button', { class: 'close', 'aria-label': '关闭', onclick: () => overlay.remove() }, '✕'));
  overlay.addEventListener('click', e => { if (e.target === overlay) overlay.remove(); });
  document.body.append(overlay);
}

/* ---------- segmented ---------- */
export function segmented(options, current, attr, onChange) {
  const el = h('div', { class: 'segmented', role: 'group' });
  const render = value => {
    clear(el);
    for (const [v, label] of options) {
      el.append(h('button', { type: 'button', class: v === value ? 'on' : '', dataset: { [attr]: v }, onclick: () => { render(v); onChange(v); } }, label));
    }
  };
  render(current);
  return el;
}

/* ---------- photo thumbnails ---------- */
export function photoThumb({ src, state, stateKind, onRemove, onTap, progress }) {
  const kids = [h('img', { src, alt: '照片', loading: 'lazy' })];
  if (onRemove) kids.push(h('button', { class: 'remove', type: 'button', 'aria-label': '移除', onclick: e => { e.stopPropagation(); onRemove(); } }, '✕'));
  if (state) kids.push(h('span', { class: `state ${stateKind || ''}` }, state));
  if (progress !== undefined) {
    const bar = h('span', { class: 'bar' });
    bar.style.width = `${Math.round(progress * 100)}%`;
    kids.push(bar);
  }
  const el = h('div', { class: 'ph' }, kids);
  if (onTap) el.addEventListener('click', onTap);
  return el;
}

/* ---------- location picker ---------- */
// deps: { locations(), tree(), path(id), onPicked(id) , refresh() }
export function openLocationPicker({ locations, path, onPicked, allowCreate = true, currentId = null }) {
  const list = h('div', {});
  const active = locations().filter(l => !l.archived);

  function renderList() {
    clear(list);
    const byParent = new Map();
    for (const loc of active) {
      const key = loc.parent_id || '';
      if (!byParent.has(key)) byParent.set(key, []);
      byParent.get(key).push(loc);
    }
    const walk = (parentId, depth) => {
      for (const loc of byParent.get(parentId) || []) {
        const opt = h('button', {
          type: 'button', class: `opt ${loc.id === currentId ? 'on' : ''}`,
          dataset: { locationId: loc.id },
          onclick: () => { onPicked(loc.id); entry.close(); },
        },
          h('span', { class: 'code' }, loc.code),
          h('span', { class: 'nm' }, loc.name),
          loc.system_type === 'carry' ? h('span', { class: 'tag' }, '随身') : null,
          loc.system_type === 'unlocated' ? h('span', { class: 'tag' }, '未定位') : null);
        opt.style.paddingLeft = `${12 + depth * 18}px`;
        list.append(opt);
        walk(loc.id, depth + 1);
      }
    };
    walk('', 0);
  }
  renderList();

  const createBox = h('div', { class: 'hidden' },
    h('label', { class: 'field' }, h('span', {}, '名称'), h('input', { id: 'loc-picker-name', type: 'text', maxlength: '80', placeholder: '例如：元件盒 B' })),
    h('label', { class: 'field' }, h('span', {}, '短编号'), h('input', { id: 'loc-picker-code', type: 'text', maxlength: '30', placeholder: '例如：B' })),
    h('button', { id: 'loc-picker-save', class: 'btn primary full', type: 'button' }, '创建并选用'));

  let parentChoice = null;
  const toggle = h('button', { class: 'btn soft full', type: 'button', onclick: () => {
    parentChoice = null;
    createBox.classList.toggle('hidden');
  } }, '＋ 新建位置到这里');

  const entry = openSheet('loc-picker', {
    title: '选择位置',
    body: [list, allowCreate ? toggle : null, createBox],
  });

  createBox.querySelector('#loc-picker-save').addEventListener('click', async () => {
    const name = createBox.querySelector('#loc-picker-name').value.trim();
    const code = createBox.querySelector('#loc-picker-code').value.trim();
    if (!name || !code) { toast('请填写位置名称和短编号', 'err'); return; }
    try {
      const { data: created } = await api.post('/api/locations', { id: uuid(), name, code, parent_id: parentChoice });
      toast(`已创建 ${created.name}`, 'ok');
      onPicked(created.id);
      entry.close();
    } catch (err) { toastError(err); }
  });
  return entry;
}
