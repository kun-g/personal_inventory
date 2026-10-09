'use strict';
/* 有物 · 位置管理视图
 * 树形层级、新建/编辑/归档/删除、版本冲突保护、二维码标签打印。
 * 依赖 core.js 提供的 api / state / location / pathName / itemsAt /
 * refreshLocations / openSheet / closeSheet / switchView / registerView / emit /
 * setServerReachable / toast / $ / escapeHTML / uid。
 */

(() => {

/* ============================================================
   数据与工具
   ============================================================ */
const locationById = (id) => state.locations.find((l) => l.id === id);
const isSystem = (l) => !!(l.is_system || l.system_type);

function countOf(l) {
  const n = typeof l.count === 'number' ? l.count : itemsAt(l.id).length;
  return `${n} 件`;
}

function sortNodes(list) {
  return [...list].sort((a, b) =>
    (a.code || '').localeCompare(b.code || '', undefined, { numeric: true, sensitivity: 'base' }));
}

/* 某位置自身 + 全部子孙（用于上级选择器排除，避免成环） */
function subtree(id) {
  const out = new Set([id]);
  let changed = true;
  while (changed) {
    changed = false;
    for (const l of state.locations) {
      if (l.parent_id && out.has(l.parent_id) && !out.has(l.id)) {
        out.add(l.id);
        changed = true;
      }
    }
  }
  return out;
}

/* 上级位置下拉选项；排除 subtree 中的位置，归档位置仅保留当前已选者 */
function parentOptions(selectedId, exclude) {
  const excludeSet = exclude || new Set();
  let html = '<option value="">顶层位置</option>';
  for (const l of sortNodes(state.locations)) {
    if (excludeSet.has(l.id)) continue;
    if (l.archived && l.id !== selectedId) continue;
    html += `<option value="${escapeHTML(l.id)}">${escapeHTML(l.code + ' · ' + pathName(l.id) + (l.archived ? '（已归档）' : ''))}</option>`;
  }
  if (selectedId && !state.locations.some((l) => l.id === selectedId)) {
    html += `<option value="${escapeHTML(selectedId)}">原上级已删除，请改选</option>`;
  }
  return html;
}

/* 位置写操作：保留后端错误里的 counts / version / code 等字段，
 * 以便删除失败提示关联内容、版本冲突时提示重新打开。 */
async function writeLocation(path, options) {
  const headers = { 'X-Inventory-Client': 'web' };
  const init = { ...options, headers, signal: AbortSignal.timeout(60000) };
  if (options.body) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, init);
    setServerReachable(true);
  } catch (error) {
    setServerReachable(false);
    throw new Error(navigator.onLine ? '连接中断，请重试' : '当前网络不可用，请重试');
  }
  let data = null;
  try { data = await response.json(); } catch { /* 非 JSON */ }
  if (!response.ok) {
    const error = Object.assign(new Error(data?.error || `请求失败（${response.status}）`), {
      status: response.status,
      code: data?.code,
      counts: data?.counts,
      reasons: data?.reasons,
      version: data?.version,
    });
    if (response.status === 401) emit('unauthorized');
    throw error;
  }
  return data;
}

/* 操作编号：相同请求复用，内容/版本变化后换新（幂等重试不重复写入） */
const editSession = { id: null, version: null, initial: {}, opId: null, opSignature: null };

function mutateLocation(id, method, suffix, payload) {
  const signature = JSON.stringify([id, method, suffix, payload]);
  if (signature !== editSession.opSignature) {
    editSession.opId = uid();
    editSession.opSignature = signature;
  }
  return writeLocation(`/api/locations/${id}${suffix}`, { method, body: { ...payload, operation_id: editSession.opId } });
}

function editReason(changes) {
  const parts = [];
  if (changes.name !== undefined) parts.push('名称');
  if (changes.code !== undefined) parts.push('短编号');
  if (changes.parent_id !== undefined) parts.push('上级位置');
  return '修改位置' + parts.join('、');
}

async function latestVersion(id) {
  try {
    await refreshLocations();
  } catch { /* 保持现有版本 */ }
  const fresh = locationById(id);
  return fresh ? fresh.version : editSession.version;
}

/* ============================================================
   树形渲染
   ============================================================ */
function rowHTML(l) {
  const system = isSystem(l);
  const archived = !!l.archived;
  const sysTag = system
    ? `<span class="badge badge--info loc-sys">${l.system_type === 'carry' ? '随身' : '系统'}</span>`
    : '';
  const archivedTag = archived ? '<span class="badge badge--amber loc-archived">已归档</span>' : '';
  return `
    <div class="loc-row">
      <button type="button" class="loc-browse" data-browse="${escapeHTML(l.id)}" aria-label="查看位置 ${escapeHTML(l.name)} 的物品">
        <span class="loc-code">${escapeHTML(l.code)}</span>
        <span class="loc-name">${escapeHTML(l.name)}${sysTag}${archivedTag}</span>
        <span class="loc-count">${escapeHTML(countOf(l))}</span>
      </button>
      <div class="loc-actions">
        <button type="button" class="loc-action loc-action--accent" data-label="${escapeHTML(l.id)}" aria-label="生成 ${escapeHTML(l.code)} 的二维码标签">二维码</button>
        <button type="button" class="loc-action" data-manage="${escapeHTML(l.id)}" aria-label="管理位置 ${escapeHTML(l.name)}">管理</button>
      </div>
    </div>`;
}

function treeHTML() {
  const children = new Map();
  for (const l of state.locations) {
    const pid = l.parent_id || null;
    if (!children.has(pid)) children.set(pid, []);
    children.get(pid).push(l);
  }
  const roots = state.locations.filter((l) => !l.parent_id || !locationById(l.parent_id));
  const renderNode = (node, depth) => {
    const kids = sortNodes(children.get(node.id) || []);
    const kidsHTML = kids.length
      ? `<ul class="loc-children">${kids.map((k) => renderNode(k, depth + 1)).join('')}</ul>`
      : '';
    return `<li class="loc-node" data-depth="${depth}">${rowHTML(node)}${kidsHTML}</li>`;
  };
  return `<ul class="loc-root">${sortNodes(roots).map((r) => renderNode(r, 0)).join('')}</ul>`;
}

function emptyHTML() {
  return `
    <div class="empty">
      <div class="empty-icon" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M12 21s-6.5-5.3-6.5-10A6.5 6.5 0 0 1 12 4.5 6.5 6.5 0 0 1 18.5 11c0 4.7-6.5 10-6.5 10Z"/><circle cx="12" cy="11" r="2.4"/></svg>
      </div>
      <p class="empty-title">还没有位置</p>
      <p class="empty-hint">新建第一个位置，给物品安个家。</p>
    </div>`;
}

function loadingHTML() {
  return '<div class="loading"><span class="spinner" aria-hidden="true"></span>正在加载位置…</div>';
}

function errorHTML(message) {
  return `
    <div class="error-box">
      <span>${escapeHTML(message)}</span>
      <button type="button" class="btn btn--secondary btn--sm" data-loc-retry>重试</button>
    </div>`;
}

/* ============================================================
   视图主体
   ============================================================ */
let viewRoot = null;
let listEl = null;
let summaryEl = null;

function renderList() {
  if (!listEl) return;
  listEl.innerHTML = state.locations.length ? treeHTML() : emptyHTML();
  if (summaryEl) summaryEl.textContent = `${state.locations.length} 个位置`;
}

function onRootClick(event) {
  const browse = event.target.closest('[data-browse]');
  if (browse) { switchView('inventory', { location: browse.dataset.browse }); return; }
  const manage = event.target.closest('[data-manage]');
  if (manage) { openEditor(manage.dataset.manage); return; }
  const label = event.target.closest('[data-label]');
  if (label) { openPrintSheet(label.dataset.label); return; }
  if (event.target.closest('[data-new-location]')) { openCreateSheet(); return; }
  if (event.target.closest('[data-print-labels]')) { openPrintSheet(null); return; }
  if (event.target.closest('[data-loc-retry]')) { loadLocations(); return; }
}

async function loadLocations() {
  if (!listEl) return;
  listEl.innerHTML = loadingHTML();
  try {
    await refreshLocations();
    renderList();
  } catch (error) {
    listEl.innerHTML = errorHTML(error.message);
  }
}

registerView('locations', {
  async mount(root) {
    viewRoot = root;
    root.addEventListener('click', onRootClick);
    root.innerHTML = `
      <header class="view-head loc-head">
        <div class="loc-head__titles">
          <h1>位置</h1>
          <p class="view-sub" data-loc-summary></p>
        </div>
        <div class="loc-head__actions">
          <button type="button" class="btn btn--secondary btn--sm" data-print-labels>打印标签</button>
          <button type="button" class="btn btn--primary btn--sm" data-new-location>新建位置</button>
        </div>
      </header>
      <div class="loc-list" data-loc-list></div>`;
    listEl = root.querySelector('[data-loc-list]');
    summaryEl = root.querySelector('[data-loc-summary]');
    renderList();
    await loadLocations();
  },
  async focus() {
    await loadLocations();
  },
  unmount() {
    if (viewRoot) viewRoot.removeEventListener('click', onRootClick);
    viewRoot = null;
    listEl = null;
    summaryEl = null;
  },
});

/* ============================================================
   新建位置
   ============================================================ */
function openCreateSheet() {
  openSheet({
    key: 'loc-create',
    render(root) {
      root.innerHTML = `
        <div class="sheet" role="dialog" aria-modal="true" aria-label="新建位置">
          <div class="sheet__grabber" aria-hidden="true"></div>
          <div class="sheet__head">
            <h2 class="sheet__title">新建位置</h2>
            <button type="button" class="btn btn--ghost btn--icon" data-loc-close aria-label="关闭">×</button>
          </div>
          <form class="sheet__body" novalidate>
            <div class="field">
              <label class="field-label" for="location-name">名称</label>
              <input class="input" id="location-name" name="name" maxlength="80" placeholder="例如：A盒" autocomplete="off">
            </div>
            <div class="field">
              <label class="field-label" for="location-code">短编号</label>
              <input class="input" id="location-code" name="code" maxlength="30" placeholder="例如：A03" autocomplete="off" autocapitalize="characters">
            </div>
            <div class="field">
              <label class="field-label" for="location-parent">上级位置</label>
              <select class="select" id="location-parent" name="parent_id">${parentOptions('')}</select>
            </div>
            <p class="loc-status hidden" data-loc-status role="alert" aria-live="polite"></p>
            <button type="submit" id="location-create-submit" class="btn btn--primary btn--block">创建位置</button>
          </form>
        </div>`;

      const form = root.querySelector('form');
      const nameEl = root.querySelector('#location-name');
      const codeEl = root.querySelector('#location-code');
      const parentEl = root.querySelector('#location-parent');
      const statusEl = root.querySelector('[data-loc-status]');
      const submitEl = root.querySelector('#location-create-submit');

      root.querySelector('[data-loc-close]').addEventListener('click', closeSheet);

      form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const name = nameEl.value.trim();
        const code = codeEl.value.trim().toUpperCase();
        const parentId = parentEl.value || null;
        statusEl.classList.add('hidden');
        if (!name || !code) {
          statusEl.textContent = '请填写名称和短编号';
          statusEl.dataset.kind = 'error';
          statusEl.classList.remove('hidden');
          return;
        }
        submitEl.disabled = true;
        statusEl.textContent = '正在创建…';
        statusEl.dataset.kind = 'busy';
        statusEl.classList.remove('hidden');
        try {
          await writeLocation('/api/locations', { method: 'POST', body: { id: uid(), name, code, parent_id: parentId } });
          closeSheet();
          await loadLocations();
          toast('位置已创建');
        } catch (error) {
          statusEl.textContent = error.message;
          statusEl.dataset.kind = 'error';
          statusEl.classList.remove('hidden');
        } finally {
          submitEl.disabled = false;
        }
      });

      nameEl.focus();
    },
  });
}

/* ============================================================
   编辑 / 管理位置
   ============================================================ */
function setStatus(el, text, kind) {
  el.textContent = text;
  el.dataset.kind = kind || '';
  el.classList.toggle('hidden', !text);
}

async function openEditor(id) {
  try { await refreshLocations(); } catch { /* 沿用现有状态 */ }
  const l = locationById(id);
  if (!l) { toast('位置不存在，请刷新列表'); return; }
  const system = isSystem(l);
  editSession.id = id;
  editSession.version = l.version;
  editSession.initial = { name: l.name, code: l.code, parent_id: l.parent_id || null };
  editSession.opId = null;
  editSession.opSignature = null;

  openSheet({
    key: `loc-edit-${id}`,
    render(root) {
      root.innerHTML = `
        <div class="sheet" role="dialog" aria-modal="true" aria-label="管理位置">
          <div class="sheet__grabber" aria-hidden="true"></div>
          <div class="sheet__head">
            <h2 class="sheet__title">管理位置</h2>
            <button type="button" class="btn btn--ghost btn--icon" data-loc-close aria-label="关闭">×</button>
          </div>
          <form class="sheet__body" novalidate>
            <div class="field">
              <label class="field-label" for="location-edit-name">名称</label>
              <input class="input" id="location-edit-name" name="name" maxlength="80" autocomplete="off">
            </div>
            <div class="field">
              <label class="field-label" for="location-edit-code">短编号</label>
              <input class="input" id="location-edit-code" name="code" maxlength="30" autocomplete="off" autocapitalize="characters">
            </div>
            <div class="field">
              <label class="field-label" for="location-edit-parent">上级位置</label>
              <select class="select" id="location-edit-parent" name="parent_id"></select>
            </div>
            <p class="loc-status hidden" id="location-edit-status" role="alert" aria-live="polite"></p>
            <button type="submit" id="location-save" class="btn btn--primary btn--block">保存修改</button>
            <button type="button" class="btn btn--secondary btn--sm hidden" data-loc-reload>重新加载最新内容</button>
            <div class="loc-edit-danger">
              <button type="button" id="location-archive" class="btn btn--secondary btn--sm">归档位置</button>
              <button type="button" id="location-delete" class="btn btn--danger-soft btn--sm">删除空位置</button>
            </div>
          </form>
        </div>`;

      const nameEl = root.querySelector('#location-edit-name');
      const codeEl = root.querySelector('#location-edit-code');
      const parentEl = root.querySelector('#location-edit-parent');
      const statusEl = root.querySelector('#location-edit-status');
      const archiveBtn = root.querySelector('#location-archive');
      const deleteBtn = root.querySelector('#location-delete');
      const reloadBtn = root.querySelector('[data-loc-reload]');

      nameEl.value = l.name;
      codeEl.value = l.code;
      codeEl.disabled = system;
      parentEl.disabled = system;
      parentEl.innerHTML = parentOptions(l.parent_id, subtree(id));
      parentEl.value = l.parent_id || '';

      if (system) {
        archiveBtn.hidden = true;
        deleteBtn.hidden = true;
      } else {
        archiveBtn.textContent = l.archived ? '取消归档' : '归档位置';
        archiveBtn.classList.toggle('btn--danger-soft', !l.archived);
        archiveBtn.classList.toggle('btn--secondary', !!l.archived);
      }

      root.querySelector('[data-loc-close]').addEventListener('click', closeSheet);

      const rebase = async () => {
        try { await refreshLocations(); } catch { /* 忽略 */ }
        const fresh = locationById(id);
        if (!fresh) { toast('位置不存在'); return; }
        editSession.version = fresh.version;
        editSession.initial = { name: fresh.name, code: fresh.code, parent_id: fresh.parent_id || null };
        nameEl.value = fresh.name;
        codeEl.value = fresh.code;
        parentEl.innerHTML = parentOptions(fresh.parent_id, subtree(id));
        parentEl.value = fresh.parent_id || '';
        setStatus(statusEl, '已加载最新内容，请核对后保存', 'ok');
      };

      form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const name = nameEl.value.trim();
        const code = codeEl.value.trim().toUpperCase();
        const parentId = parentEl.value || null;
        if (!name) { setStatus(statusEl, '请填写位置名称', 'error'); return; }
        if (!system && !code) { setStatus(statusEl, '请填写短编号', 'error'); return; }

        const initial = editSession.initial;
        const changes = {};
        if (name !== initial.name) changes.name = name;
        if (!system && code !== initial.code) changes.code = code;
        if (!system && (parentId || null) !== (initial.parent_id || null)) changes.parent_id = parentId;
        if (!Object.keys(changes).length) { closeSheet(); return; }

        const version = await latestVersion(id);
        setStatus(statusEl, '正在保存…', 'busy');
        try {
          await mutateLocation(id, 'PUT', '', { ...changes, version, reason: editReason(changes) });
          closeSheet();
          await loadLocations();
          toast('位置已更新');
        } catch (error) {
          if (error.code === 'location_version_conflict') {
            setStatus(statusEl, '此位置刚刚被其他操作修改，你的填写已保留。请核对后重新保存，或重新加载最新内容。', 'error');
            reloadBtn.classList.remove('hidden');
          } else {
            setStatus(statusEl, error.message, 'error');
          }
        }
      });

      reloadBtn.addEventListener('click', rebase);

      archiveBtn.addEventListener('click', async () => {
        const target = !locationById(id)?.archived;
        const version = await latestVersion(id);
        setStatus(statusEl, '正在保存…', 'busy');
        try {
          await mutateLocation(id, 'POST', '/archive', {
            archived: target, version, reason: target ? '归档位置' : '取消归档位置',
          });
          closeSheet();
          await loadLocations();
          toast(target ? '位置已归档' : '位置已取消归档');
        } catch (error) {
          if (error.code === 'location_version_conflict') {
            setStatus(statusEl, '此位置刚刚被修改，请重新加载后操作', 'error');
            reloadBtn.classList.remove('hidden');
          } else {
            setStatus(statusEl, error.message, 'error');
          }
        }
      });

      let disarmTimer = null;
      const disarm = () => {
        clearTimeout(disarmTimer);
        deleteBtn.dataset.armed = '0';
        deleteBtn.textContent = '删除空位置';
        deleteBtn.classList.remove('btn--danger');
        deleteBtn.classList.add('btn--danger-soft');
      };
      deleteBtn.addEventListener('click', async () => {
        if (deleteBtn.dataset.armed === '1') {
          clearTimeout(disarmTimer);
          const version = await latestVersion(id);
          setStatus(statusEl, '正在删除…', 'busy');
          try {
            await mutateLocation(id, 'DELETE', '', { version, reason: '删除空位置' });
            closeSheet();
            await loadLocations();
            toast('位置已删除');
          } catch (error) {
            if (error.code === 'location_version_conflict') {
              setStatus(statusEl, '此位置刚刚被修改，请重新加载后操作', 'error');
              reloadBtn.classList.remove('hidden');
            } else if (error.code === 'location_not_empty') {
              setStatus(statusEl, buildNotEmptyMessage(error.counts), 'error');
            } else {
              setStatus(statusEl, error.message, 'error');
            }
          }
          disarm();
          return;
        }
        deleteBtn.dataset.armed = '1';
        deleteBtn.textContent = '确认删除？';
        deleteBtn.classList.remove('btn--danger-soft');
        deleteBtn.classList.add('btn--danger');
        disarmTimer = setTimeout(disarm, 4000);
      });
    },
    onClose() {
      editSession.opId = null;
      editSession.opSignature = null;
    },
  });
}

function buildNotEmptyMessage(counts) {
  const labels = { items: '物品', children: '子位置', batches: '批次', history: '物品历史', location_history: '位置历史' };
  const parts = Object.entries(counts || {})
    .filter(([, v]) => v)
    .map(([k, v]) => `${labels[k] || k} ${v}`);
  const detail = parts.length ? `（${parts.join('、')}）` : '';
  return `此位置仍有关联内容${detail}，不能删除；建议改用归档。`;
}

/* ============================================================
   二维码标签与打印
   ============================================================ */
function labelHTML(l) {
  if (!l) return '';
  return `
    <div class="loc-label-card">
      <span class="loc-label-card__code">${escapeHTML(l.code)}</span>
      <span class="loc-label-card__name">${escapeHTML(l.name)}</span>
      <img class="loc-label-card__qr" src="/api/locations/${escapeHTML(l.id)}/qr" alt="${escapeHTML(l.code)} ${escapeHTML(l.name)} 二维码">
      <span class="loc-label-card__brand">有物</span>
    </div>`;
}

function ensurePrintRoot() {
  let node = document.getElementById('loc-print-root');
  if (!node) {
    node = document.createElement('div');
    node.id = 'loc-print-root';
    node.className = 'loc-print';
    node.setAttribute('aria-hidden', 'true');
    document.body.appendChild(node);
  }
  return node;
}

function imgReady(img) {
  return new Promise((resolve) => {
    if (img.complete) { resolve(); return; }
    img.addEventListener('load', resolve, { once: true });
    img.addEventListener('error', resolve, { once: true });
  });
}

async function printLabels(ids) {
  if (!ids.length) { toast('请先选择要打印的位置'); return; }
  const printRoot = ensurePrintRoot();
  printRoot.innerHTML = `<div class="loc-print__grid">${ids.map((id) => labelHTML(locationById(id))).join('')}</div>`;
  const imgs = [...printRoot.querySelectorAll('img')];
  await Promise.all(imgs.map(imgReady));
  window.print();
}

function openPrintSheet(initialId) {
  const all = sortNodes(state.locations);
  const selected = new Set(initialId ? [initialId] : []);
  openSheet({
    key: 'loc-print',
    render(root) {
      root.innerHTML = `
        <div class="sheet" role="dialog" aria-modal="true" aria-label="打印标签">
          <div class="sheet__grabber" aria-hidden="true"></div>
          <div class="sheet__head">
            <h2 class="sheet__title">打印标签</h2>
            <button type="button" class="btn btn--ghost btn--icon" data-loc-close aria-label="关闭">×</button>
          </div>
          <div class="sheet__body loc-print-body">
            <div class="loc-print-toolbar">
              <span class="loc-print-count" data-loc-print-count></span>
              <button type="button" class="btn btn--ghost btn--sm" data-loc-select-all>全选</button>
              <button type="button" class="btn btn--ghost btn--sm" data-loc-select-none>清空</button>
            </div>
            <div class="loc-print-list">
              ${all.map((l) => `
                <label class="loc-print-row">
                  <input type="checkbox" data-loc-select="${escapeHTML(l.id)}" ${selected.has(l.id) ? 'checked' : ''}>
                  <span class="loc-code">${escapeHTML(l.code)}</span>
                  <span class="loc-print-name">${escapeHTML(l.name)}</span>
                </label>`).join('') || '<div class="empty-hint">还没有可打印的位置</div>'}
            </div>
          </div>
          <div class="loc-sheet-foot">
            <button type="button" id="location-print" class="btn btn--primary btn--block" data-loc-print>打印所选标签</button>
          </div>
        </div>`;

      const list = root.querySelector('.loc-print-list');
      const countEl = root.querySelector('[data-loc-print-count]');
      const printBtn = root.querySelector('[data-loc-print]');

      const update = () => {
        const n = list.querySelectorAll('input:checked').length;
        countEl.textContent = `已选 ${n} 张`;
        printBtn.textContent = n ? `打印所选标签（${n}）` : '打印所选标签';
      };

      list.addEventListener('change', update);
      root.querySelector('[data-loc-select-all]').addEventListener('click', () => {
        list.querySelectorAll('input').forEach((i) => { i.checked = true; });
        update();
      });
      root.querySelector('[data-loc-select-none]').addEventListener('click', () => {
        list.querySelectorAll('input').forEach((i) => { i.checked = false; });
        update();
      });
      printBtn.addEventListener('click', () => {
        const ids = [...list.querySelectorAll('input:checked')].map((i) => i.dataset.locSelect);
        printLabels(ids).catch((error) => toast(error.message));
      });
      root.querySelector('[data-loc-close]').addEventListener('click', closeSheet);
      update();
    },
  });
}

})();
