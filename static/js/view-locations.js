// Locations view: tree, manage sheet (rename/edit/archive/delete/QR/print), create.

import { h, clear, uuid } from './util.js';
import { api, ApiError } from './api.js';
import { toast, toastError, openSheet, closeSheet } from './components.js';
import { state, loadLocations, locationById, locationPath } from './main.js';

let els = null;

export async function renderLocations(root) {
  clear(root);
  try { await loadLocations(); } catch (err) { toastError(err); }
  const list = h('div', { id: 'locations-list' });
  const create = h('button', { id: 'location-create', class: 'btn primary', type: 'button', onclick: () => openLocationSheet(null) }, '＋ 新建位置');
  els = { root, list };
  root.append(
    h('div', { class: 'view-head' }, h('h1', {}, '位置'), h('div', { class: 'spacer' }), create),
    list);
  renderTree();
}

function renderTree() {
  if (!els) return;
  clear(els.list);
  const byParent = new Map();
  for (const loc of state.locations) {
    const key = loc.parent_id || '';
    if (!byParent.has(key)) byParent.set(key, []);
    byParent.get(key).push(loc);
  }
  const walk = (parentId, depth) => {
    for (const loc of byParent.get(parentId) || []) {
      const row = h('button', { class: 'location-row', type: 'button', dataset: { locationId: loc.id }, onclick: () => openLocationSheet(loc.id) },
        h('span', { class: 'code' }, loc.code),
        h('span', { class: 'lname' }, loc.name,
          loc.archived ? h('span', { class: 'tag warn' }, '已归档') : null),
        h('span', { class: 'count' }, `${loc.count || 0} 件`),
        h('span', { class: 'chev' }, '›'));
      row.style.paddingLeft = `${12 + depth * 20}px`;
      els.list.append(row);
      walk(loc.id, depth + 1);
    }
  };
  walk('', 0);
  if (!state.locations.length) els.list.append(h('div', { class: 'empty' }, h('p', {}, '还没有位置')));
}

/* ---------- manage / create sheet ---------- */
function openLocationSheet(locId) {
  const loc = locId ? locationById(locId) : null;
  const isSystem = !!(loc && loc.is_system);
  const parentOptions = h('select', { id: 'loc-parent' });
  parentOptions.append(h('option', { value: '' }, '（顶层）'));
  for (const cand of state.locations) {
    if (loc && (cand.id === loc.id)) continue;
    parentOptions.append(h('option', { value: cand.id, selected: loc && loc.parent_id === cand.id }, locationPath(cand.id)));
  }
  const name = h('input', { id: 'loc-name', type: 'text', maxlength: '80', value: loc ? loc.name : '', placeholder: '例如：元件盒 B' });
  const code = h('input', { id: 'loc-code', type: 'text', maxlength: '30', value: loc ? loc.code : '', placeholder: '例如：B03', disabled: isSystem });
  const status = h('p', { class: 'small muted', role: 'status' });

  const save = h('button', { id: 'loc-save', class: 'btn primary full', type: 'button' }, loc ? '保存位置' : '创建位置');
  save.addEventListener('click', async () => {
    const nameVal = name.value.trim();
    const codeVal = code.value.trim();
    if (!nameVal) { toast('请填写位置名称', 'err'); return; }
    save.disabled = true;
    try {
      if (!loc) {
        if (!codeVal) { toast('请填写短编号', 'err'); save.disabled = false; return; }
        await api.post('/api/locations', { id: uuid(), name: nameVal, code: codeVal, parent_id: parentOptions.value || null });
        toast('位置已创建', 'ok');
      } else {
        const changes = {};
        const reasons = [];
        if (nameVal !== loc.name) { changes.name = nameVal; reasons.push('修改名称'); }
        if (!isSystem && codeVal.toUpperCase() !== loc.code) {
          if (!codeVal) { toast('短编号不能为空', 'err'); save.disabled = false; return; }
          changes.code = codeVal; reasons.push('修改短编号');
        }
        const parentVal = parentOptions.value || null;
        if (parentVal !== (loc.parent_id || null)) { changes.parent_id = parentVal; reasons.push('移动位置'); }
        if (!Object.keys(changes).length) { closeSheet('loc-sheet'); save.disabled = false; return; }
        await api.put(`/api/locations/${loc.id}`, {
          operation_id: uuid(), version: loc.version, reason: reasons.join('、'), ...changes,
        });
        toast('已保存', 'ok');
      }
      await loadLocations();
      closeSheet('loc-sheet');
      renderTree();
    } catch (err) {
      status.textContent = err.message;
      if (err instanceof ApiError && err.conflict) { toast('位置已被修改，请重新打开', 'err'); closeSheet('loc-sheet'); renderLocations(els.root); }
    } finally {
      save.disabled = false;
    }
  });

  const body = [
    h('label', { class: 'field' }, h('span', {}, '名称'), name),
    h('label', { class: 'field' }, h('span', {}, isSystem ? '短编号（系统位置不可改）' : '短编号'), code),
    h('label', { class: 'field' }, h('span', {}, '上级位置'), parentOptions),
    status,
  ];

  if (loc) {
    /* QR label */
    const qr = h('img', { id: 'loc-qr', src: `/api/locations/${loc.id}/qr`, alt: `${loc.name} 二维码` });
    const printBtn = h('button', { id: 'loc-print', class: 'btn sm', type: 'button', onclick: () => printLabel(loc) }, '打印标签');
    body.push(h('div', { class: 'qr-box card' }, qr, h('span', { class: 'code' }, loc.code), h('span', { class: 'muted' }, loc.name), printBtn));
    if (!isSystem) {
      const archiveBtn = h('button', { id: 'loc-archive', class: 'btn sm', type: 'button', onclick: async () => {
        try {
          await api.post(`/api/locations/${loc.id}/archive`, {
            operation_id: uuid(), version: loc.version, archived: !loc.archived,
            reason: loc.archived ? '取消归档' : '归档位置',
          });
          toast(loc.archived ? '已取消归档' : '已归档', 'ok');
          await loadLocations();
          closeSheet('loc-sheet');
          renderTree();
        } catch (err) { toastError(err); }
      } }, loc.archived ? '取消归档' : '归档位置');
      const deleteBtn = h('button', { id: 'loc-delete', class: 'btn sm danger', type: 'button', onclick: async () => {
        try {
          await api.del(`/api/locations/${loc.id}`, { operation_id: uuid(), version: loc.version, reason: '删除空位置' });
          toast('已删除', 'ok');
          await loadLocations();
          closeSheet('loc-sheet');
          renderTree();
        } catch (err) {
          if (err instanceof ApiError && err.code === 'location_not_empty') {
            toast('位置不为空，建议改用归档', 'err');
          } else toastError(err);
        }
      } }, '删除空位置');
      body.push(h('div', { class: 'link-row' }, archiveBtn, deleteBtn));
    }
  }

  openSheet('loc-sheet', { title: loc ? `${loc.code} · ${loc.name}` : '新建位置', body, foot: [save] });
}

function printLabel(loc) {
  let area = document.querySelector('.print-label');
  if (area) area.remove();
  area = h('div', { class: 'print-label' },
    h('div', { class: 'one' },
      h('img', { src: `/api/locations/${loc.id}/qr`, alt: '' }),
      h('span', { class: 'code' }, loc.code),
      h('span', { class: 'name' }, loc.name)));
  document.body.append(area);
  const img = area.querySelector('img');
  img.onload = () => setTimeout(() => window.print(), 50);
  if (img.complete) setTimeout(() => window.print(), 50);
}
