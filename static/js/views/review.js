'use strict';
/* 有物 · 待整理队列视图
 * 依赖 core.js：api / on / toast / switchView / openSheet / closeSheet / closeAllSheets /
 *   sheetDepth / registerView / state / refreshBatches / refreshItems / refreshLocations /
 *   locationOptions / pathName / quantityText / loadCategorySuggestions / uid / escapeHTML / store
 */

(function () {
  'use strict';

  /* ---------- 视图状态 ---------- */
  let myBatches = [];            // 与本地草稿合并后的批次（编辑以本数组为准）
  let filter = 'pending';        // pending | existing
  let targetBatch = null;        // 需要定位的批次 id
  let pollTimer = null;
  let dirty = new Set();         // 有未落服务器的本地草稿的批次 id
  let flushTimer = null;
  let flushing = false;
  let saving = false;            // 提交/反馈等写操作进行中
  let feedbackNotice = null;     // 最近一次反馈的 operation_id（即 feedback job id）
  let rootEl = null;
  let disposed = false;

  const DRAFT_PREFIX = 'batch-review:';
  const OP_PREFIX = 'review-operation:';
  const CONDITION_OPTIONS = [
    ['untested', '待测试'],
    ['usable', '可用'],
    ['broken', '损坏'],
    ['disposed', '已处理'],
    ['incoming', '待发货'],
  ];

  /* ---------- IndexedDB 草稿 ---------- */
  function readDraft(batchId) {
    return store('draft', 'readonly', (s) => s.get(DRAFT_PREFIX + batchId)).catch(() => null);
  }
  function writeDraft(batch) {
    return store('draft', 'readwrite', (s) =>
      s.put({ version: batch.version, candidates: structuredClone(batch.candidates) }, DRAFT_PREFIX + batch.id));
  }
  function deleteDraft(batchId) {
    return store('draft', 'readwrite', (s) => s.delete(DRAFT_PREFIX + batchId)).catch(() => {});
  }

  /* ---------- 派生 ---------- */
  const activeFeedback = (b) => (b.feedback || []).find((j) => j.status === 'queued' || j.status === 'running');
  const editable = (b) => b.status === 'ready' && !activeFeedback(b);
  const fullyLinked = (b, r) => {
    const photos = r.photos || [];
    const links = b.existing_links || {};
    return photos.length > 0 && photos.every((p) => (links[p] || []).length > 0);
  };
  const pendingCandidates = (b) => (b.candidates || []).filter((r) => !r.saved && !fullyLinked(b, r));
  const selectedEntries = () => myBatches.flatMap((b) =>
    pendingCandidates(b).filter((r) => r.selected && editable(b)).map((r) => ({ b, r })));

  function conditionOptionsHTML(current) {
    return CONDITION_OPTIONS.map(([v, label]) =>
      `<option value="${v}" ${current === v ? 'selected' : ''}>${label}</option>`).join('');
  }

  /* ---------- 数据加载（与本地草稿合并） ---------- */
  async function loadBatches() {
    const rows = await refreshBatches();
    const merged = [];
    for (const b of rows) {
      const local = await readDraft(b.id);
      if (local && local.version === b.version) {
        merged.push({ ...b, candidates: local.candidates });
      } else {
        merged.push(b);
      }
    }
    myBatches = merged;
    detectFeedbackCompletion(merged);
    return merged;
  }

  function detectFeedbackCompletion(batches) {
    if (!feedbackNotice) return;
    const jobs = batches.flatMap((b) => (b.feedback || []).filter((j) => j.id === feedbackNotice));
    const job = jobs[jobs.length - 1];
    if (!job || job.status === 'queued' || job.status === 'running') return;
    feedbackNotice = null;
    if (job.status === 'ready') {
      toast(`重新整理完成，${(job.result || []).length} 条新建议待核对。`, 'success');
    } else if (job.status === 'failed') {
      toast(job.error || '重新整理未完成，原建议和意见已保留。', 'error');
    }
  }

  /* ---------- 草稿落服务器 ---------- */
  function replaceBatch(id, result) {
    const idx = myBatches.findIndex((b) => b.id === id);
    if (idx >= 0) myBatches[idx] = result;
    else myBatches.push(result);
    return result;
  }

  async function reconcileConflict(id, message) {
    try {
      const fresh = await api('/api/batches/' + id);
      replaceBatch(id, fresh);
      await deleteDraft(id);
      toast(message, 'warn');
      render();
      return myBatches.find((b) => b.id === id);
    } catch (err) {
      return myBatches.find((b) => b.id === id);
    }
  }

  async function flushOne(id) {
    const batch = myBatches.find((b) => b.id === id);
    if (!batch) return batch;
    const local = await readDraft(id);
    if (!local) { dirty.delete(id); return batch; }
    if (local.version !== batch.version) {
      dirty.delete(id);
      return await reconcileConflict(id, '服务器上的批次已更新，已按最新内容显示。');
    }
    try {
      const result = await api('/api/batches/' + id, {
        method: 'PUT',
        body: { version: local.version, candidates: local.candidates },
      });
      await deleteDraft(id);
      dirty.delete(id);
      return replaceBatch(id, result);
    } catch (err) {
      if (err.status === 409) {
        dirty.delete(id);
        return await reconcileConflict(id, err.message || '服务器上的批次已更新，已按最新内容显示。');
      }
      throw err;
    }
  }

  function scheduleFlush() {
    if (flushTimer) clearTimeout(flushTimer);
    flushTimer = setTimeout(() => { flushTimer = null; flushServerDrafts(); }, 2000);
  }

  async function flushServerDrafts() {
    if (flushing || disposed) return;
    if (document.hidden || sheetDepth() > 0) return; // 后台或弹层打开时推迟
    flushing = true;
    try {
      for (const id of [...dirty]) {
        if (!dirty.has(id)) continue;
        try {
          await flushOne(id);
        } catch (err) {
          if (!navigator.onLine) continue; // 保留 dirty，稍后重试
          toast('草稿保存失败：' + err.message, 'warn');
        }
      }
    } finally {
      flushing = false;
    }
  }

  /* 离开 / 切后台时尽力落服务器（keepalive，不阻塞页面卸载） */
  async function flushOnLeave() {
    for (const id of [...dirty]) {
      const batch = myBatches.find((b) => b.id === id);
      const local = await readDraft(id).catch(() => null);
      if (!batch || !local || local.version !== batch.version) continue;
      const body = JSON.stringify({ version: local.version, candidates: local.candidates });
      try {
        fetch('/api/batches/' + id, {
          method: 'PUT',
          keepalive: true,
          headers: { 'Content-Type': 'application/json', 'X-Inventory-Client': 'web' },
          body,
        });
      } catch (err) { /* 忽略 */ }
    }
  }

  async function persistLocal(b) {
    try {
      await writeDraft(b);
      dirty.add(b.id);
      scheduleFlush();
    } catch (err) {
      toast('本机草稿保存失败，请保持页面打开。', 'warn');
    }
  }

  /* ---------- 幂等入库 ---------- */
  async function commitBatch(batch, ids) {
    const copy = structuredClone(batch);
    // 「确认入库」只表示这批建议已核对入库，不代表身份已人工确认（§3 身份默认待确认）。
    // 身份确认在物品详情页单独进行。
    for (const c of copy.candidates) {
      c.selected = ids.includes(c.id);
    }
    const payload = { version: copy.version, candidates: copy.candidates };
    const signature = JSON.stringify(payload);
    const opKey = OP_PREFIX + batch.id;
    const old = await store('draft', 'readonly', (s) => s.get(opKey)).catch(() => null);
    let op;
    if (old && old.signature === signature) {
      op = old;
    } else {
      op = { signature, id: uid() };
      await store('draft', 'readwrite', (s) => s.put(op, opKey));
    }
    payload.operation_id = op.id;
    await api('/api/batches/' + batch.id + '/commit', { method: 'POST', body: payload });
    await deleteDraft(batch.id);
    await store('draft', 'readwrite', (s) => s.delete(opKey)).catch(() => {});
    dirty.delete(batch.id);
  }

  function groupByBatch(entries) {
    const map = new Map();
    for (const { b, r } of entries) {
      if (!map.has(b.id)) map.set(b.id, { batch: b, ids: [] });
      map.get(b.id).ids.push(r.id);
    }
    return [...map.values()];
  }

  async function commitSelected() {
    const entries = selectedEntries();
    if (!entries.length || saving) return;
    saving = true;
    renderActions();
    try {
      let done = 0;
      for (const { batch, ids } of groupByBatch(entries)) {
        await commitBatch(batch, ids);
        done += ids.length;
      }
      toast(`${done} 件已入库，其余继续留在待整理。`, 'success');
      await refreshItems();
      await loadBatches();
      render();
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      saving = false;
      renderActions();
    }
  }

  async function mergeSelected() {
    const entries = selectedEntries();
    if (entries.length < 2) return;
    if (new Set(entries.map((e) => e.b.id)).size !== 1) {
      toast('请先选择同一次收集的物品进行合并。', 'warn');
      return;
    }
    const b = entries[0].b;
    const ids = entries.map((e) => e.r.id);
    openFeedbackSheet(b, ids, '这些照片属于同一件实物，请合并为一件；数量保持未知。');
  }

  /* ---------- 渲染：列表 ---------- */
  function emptyHTML(text) {
    return `<div class="empty"><p class="empty-title">暂无内容</p><p class="empty-hint">${escapeHTML(text)}</p></div>`;
  }

  function processingHTML(b) {
    const failed = b.status === 'failed';
    const retrying = b.status === 'retrying';
    const progress = `${b.progress ?? 0} / ${b.photos.length}`;
    const title = failed ? '自动整理失败'
      : retrying ? `正在自动重试（${Math.min(b.attempts || 1, 3)}/3）`
      : b.status === 'queued' ? '照片已保存，排队整理中'
      : '照片已保存，后台整理中';
    const created = b.created_at ? ` · ${new Date(b.created_at).toLocaleString()}` : '';
    return `<div class="review-progress" role="status">
      <div class="review-progress-head">
        <strong>${escapeHTML(title)}</strong>
        <span class="badge badge--neutral">${escapeHTML(progress)} 张</span>
      </div>
      <p class="review-progress-sub">${b.photos.length} 张照片已保存${escapeHTML(created)}</p>
      ${b.error ? `<p class="review-error">${escapeHTML(b.error)}</p>` : ''}
      <div class="review-progress-actions">
        ${failed ? `<button type="button" class="btn btn--secondary btn--sm" data-batch-retry="${escapeHTML(b.id)}">重试识别</button>` : ''}
        <button type="button" class="btn btn--secondary btn--sm" data-manual="${escapeHTML(b.id)}">转为手动整理</button>
      </div>
    </div>`;
  }

  function jobHTML(job) {
    return `<div class="review-job" role="status">
      <span class="review-job-line"><span class="spinner"></span>正在根据修改意见重新整理…</span>
      <p class="review-job-opinion">${escapeHTML(job.opinion)}</p>
    </div>`;
  }

  function failedJobHTML(b, j) {
    return `<div class="review-job review-job--failed" role="alert">
      <strong>重新整理未完成</strong>
      <p class="review-job-opinion">${escapeHTML(j.error || '')}</p>
      <p class="review-job-opinion">你的意见：${escapeHTML(j.opinion)}</p>
      <button type="button" class="btn btn--secondary btn--sm" data-feedback-retry="${escapeHTML(j.id)}" data-batch="${escapeHTML(b.id)}">重试</button>
    </div>`;
  }

  function rowHTML(b, r) {
    const thumb = r.photos && r.photos.length ? '/photos/' + r.photos[0] : null;
    const job = activeFeedback(b);
    const statusLabel = job ? '重新整理中'
      : (r.feedback_history && r.feedback_history.length) ? '新建议待核对'
      : '';
    const badge = job ? 'warn' : 'accent';
    return `<article class="review-row" data-open="${escapeHTML(r.id)}" data-batch="${escapeHTML(b.id)}" role="button" tabindex="0" aria-label="核对 ${escapeHTML(r.name)}">
      <input type="checkbox" class="review-check" data-select="${escapeHTML(r.id)}" data-batch="${escapeHTML(b.id)}" aria-label="选择 ${escapeHTML(r.name)}" ${r.selected ? 'checked' : ''} ${editable(b) ? '' : 'disabled'}>
      <div class="review-thumb">${thumb ? `<img src="${escapeHTML(thumb)}" alt="${escapeHTML(r.name)}" loading="lazy" decoding="async">` : '<span class="review-thumb-empty" aria-hidden="true">◫</span>'}</div>
      <div class="review-info">
        <strong class="review-name">${escapeHTML(r.name)}</strong>
        <span class="review-meta">${escapeHTML(r.category || '待核对')} · ${escapeHTML(quantityText(r))}</span>
        <span class="review-loc">${escapeHTML(pathName(r.location_id))}${r.photos && r.photos.length > 1 ? ` · ${r.photos.length} 张照片` : ''}</span>
      </div>
      ${statusLabel ? `<span class="badge badge--${badge}">${escapeHTML(statusLabel)}</span>` : '<span class="review-chevron" aria-hidden="true">›</span>'}
    </article>`;
  }

  function renderList() {
    if (!rootEl) return;
    const list = rootEl.querySelector('#review-list');
    if (!list) return;

    if (filter === 'existing') {
      const map = new Map();
      for (const b of myBatches) {
        // 只列照片已关联到已有库存的条目（e.id 是物品 id）。
        // 已入库候选的 r.id 是候选 UUID，不是物品 id，混进来会导致点开必失败。
        for (const entries of Object.values(b.existing_links || {})) for (const e of entries) map.set(e.id, e);
      }
      const items = [...map.values()];
      list.innerHTML = items.length
        ? items.map((e) => `<article class="review-row" data-existing-item="${escapeHTML(e.id)}" role="button" tabindex="0" aria-label="打开 ${escapeHTML(e.name)}">
            <div class="review-info">
              <strong class="review-name">${escapeHTML(e.name)}</strong>
              <span class="review-meta muted">照片已关联已有记录</span>
            </div>
            <span class="review-chevron" aria-hidden="true">›</span>
          </article>`).join('')
        : emptyHTML('暂无已关联库存的照片。');
      return;
    }

    let html = '';
    for (const b of myBatches) {
      const rows = pendingCandidates(b);
      const job = activeFeedback(b);
      const failedJobs = (b.feedback || []).filter((j) => j.status === 'failed');
      if (b.status === 'ready' && !rows.length && !job && !failedJobs.length && b.id !== targetBatch) continue;
      html += `<section class="review-batch" data-review-batch="${escapeHTML(b.id)}">`;
      if (b.id === targetBatch) {
        html += `<p class="review-located">已定位批次 · ${b.photos.length} 张照片${b.status === 'ready' && !rows.length ? ' · 已无待核对物品' : ''}</p>`;
      }
      if (b.status !== 'ready') html += processingHTML(b);
      if (job) html += jobHTML(job);
      for (const j of failedJobs) html += failedJobHTML(b, j);
      html += rows.map((r) => rowHTML(b, r)).join('');
      html += '</section>';
    }
    list.innerHTML = html || emptyHTML('没有待整理物品。可以从「收集」拍照添加。');
  }

  function renderSummary() {
    if (!rootEl) return;
    const el = rootEl.querySelector('#review-summary');
    if (!el) return;
    let pending = 0;
    let existing = 0;
    for (const b of myBatches) {
      pending += pendingCandidates(b).length;
      for (const entries of Object.values(b.existing_links || {})) existing += entries.length;
      for (const r of (b.candidates || [])) if (r.saved) existing += 1;
    }
    el.textContent = `${pending} 件待核对 · ${existing} 件已关联库存`;
  }

  function renderActions() {
    if (!rootEl) return;
    const n = selectedEntries().length;
    const selEl = rootEl.querySelector('#review-selected');
    const commitBtn = rootEl.querySelector('#review-commit');
    const mergeBtn = rootEl.querySelector('#review-merge');
    const bar = rootEl.querySelector('#review-actions');
    if (selEl) selEl.textContent = `已选 ${n} 件`;
    if (commitBtn) commitBtn.disabled = !n || saving;
    if (mergeBtn) mergeBtn.disabled = n < 2 || saving;
    if (bar) bar.classList.toggle('hidden', filter !== 'pending' || n === 0);
  }

  function render() {
    renderList();
    renderSummary();
    renderActions();
  }

  function setFilter(f) {
    filter = f;
    for (const t of rootEl.querySelectorAll('[data-review-filter]')) {
      const active = t.dataset.reviewFilter === f;
      t.classList.toggle('active', active);
      t.setAttribute('aria-selected', String(active));
    }
    renderList();
    renderActions();
  }

  /* ---------- 渲染：核对单个候选（弹层） ---------- */
  function feedbackHistoryHTML(c) {
    const h = c.feedback_history || [];
    if (!h.length) return '';
    return h.map((x) => `<div class="review-history">
      <strong>修改意见</strong>
      <p>${escapeHTML(x.opinion)}</p>
      <p class="small muted">原建议：${escapeHTML((x.before || []).join('、'))}</p>
    </div>`).join('');
  }

  function applyFormToCandidate(root, c) {
    const name = root.querySelector('#rf-name').value.trim();
    if (!name) return '请填写名称';
    const precision = root.querySelector('#rf-precision').value;
    const qtyRaw = root.querySelector('#rf-quantity').value;
    const unit = root.querySelector('#rf-unit').value.trim();
    let quantity = null;
    if (precision !== 'unknown') {
      if (qtyRaw === '') return '请填写数量，或选择「未知」';
      quantity = Number(qtyRaw);
      if (!Number.isFinite(quantity) || quantity < 0) return '数量需为不小于 0 的数字';
    }
    c.name = name;
    c.location_id = root.querySelector('#rf-location').value;
    c.model = root.querySelector('#rf-model').value.trim();
    c.category = root.querySelector('#rf-category').value.trim();
    c.precision = precision;
    c.quantity = quantity;
    c.unit = unit || '件';
    c.condition = root.querySelector('#rf-condition').value;
    c.notes = root.querySelector('#rf-notes').value;
    return null;
  }

  function renderDetailSheet(root, batch, candidate) {
    const c = candidate;
    root.innerHTML = `
      <div class="sheet review-sheet" role="dialog" aria-modal="true" aria-label="核对物品">
        <div class="sheet__grabber" aria-hidden="true"></div>
        <div class="sheet__head">
          <button type="button" class="btn btn--ghost btn--icon" data-sheet-close aria-label="关闭">✕</button>
          <h2 class="sheet__title">核对物品</h2>
        </div>
        <div class="sheet__body">
          <div class="review-photos">
            ${c.photos.map((p, i) => `<button type="button" class="review-photo" data-photo-zoom="${escapeHTML(p)}" aria-label="查看第 ${i + 1} 张照片"><img src="/photos/${escapeHTML(p)}" alt="来源照片 ${i + 1}" loading="lazy" decoding="async"></button>`).join('')}
          </div>
          ${feedbackHistoryHTML(c)}
          <form id="review-form" class="review-form" novalidate>
            <div class="field">
              <label class="field-label" for="rf-name">名称</label>
              <input class="input" id="rf-name" maxlength="150" required value="${escapeHTML(c.name || '')}">
            </div>
            <div class="field">
              <label class="field-label" for="rf-location">存放位置</label>
              <select class="select" id="rf-location">${locationOptions(null, { activeOnly: false, selected: c.location_id })}</select>
            </div>
            <div class="field">
              <label class="field-label">数量</label>
              <div class="review-qty">
                <select class="select" id="rf-precision" aria-label="数量精度">
                  <option value="unknown" ${c.precision === 'unknown' ? 'selected' : ''}>未知</option>
                  <option value="exact" ${c.precision === 'exact' ? 'selected' : ''}>精确</option>
                  <option value="estimate" ${c.precision === 'estimate' ? 'selected' : ''}>估计</option>
                </select>
                <input class="input" id="rf-quantity" type="number" min="0" step="any" inputmode="decimal" aria-label="数量" value="${c.quantity ?? ''}" ${c.precision === 'unknown' ? 'disabled' : ''}>
                <input class="input" id="rf-unit" maxlength="20" aria-label="单位" placeholder="件" value="${escapeHTML(c.unit || '')}">
              </div>
              <button type="button" class="btn btn--secondary btn--sm review-set-one" id="rf-set-one">设为 1 件</button>
              <p class="field-error hidden" id="rf-quantity-error"></p>
            </div>
            <div class="field">
              <label class="field-label" for="rf-model">型号</label>
              <input class="input" id="rf-model" maxlength="150" value="${escapeHTML(c.model || '')}">
            </div>
            <div class="field">
              <label class="field-label" for="rf-category">分类</label>
              <input class="input" id="rf-category" maxlength="80" list="review-categories" value="${escapeHTML(c.category || '')}">
              <datalist id="review-categories"></datalist>
            </div>
            <div class="field">
              <label class="field-label" for="rf-condition">实物状态</label>
              <select class="select" id="rf-condition">${conditionOptionsHTML(c.condition)}</select>
            </div>
            <div class="field">
              <label class="field-label" for="rf-notes">备注</label>
              <textarea class="textarea" id="rf-notes" maxlength="5000" rows="3">${escapeHTML(c.notes || '')}</textarea>
            </div>
            <p class="review-status" id="rf-status" role="status" aria-live="polite"></p>
          </form>
        </div>
        <div class="review-sheet-foot">
          <div class="review-sheet-foot-secondary">
            <button type="button" class="btn btn--ghost btn--sm" id="rf-split">拆分为新候选</button>
            <button type="button" class="btn btn--danger-soft btn--sm" id="rf-delete">删除此候选</button>
          </div>
          <div class="review-sheet-foot-main">
            <button type="button" class="btn btn--secondary" id="rf-feedback">识别有误，重新整理</button>
            <button type="button" class="btn btn--primary" id="rf-commit">确认入库</button>
          </div>
        </div>
      </div>`;

    // locationOptions 生成的选项不带 selected 属性，必须显式回显当前位置；
    // 否则「确认入库」会把 location_id 读成空串（后端会以无效编号拒绝）。
    root.querySelector('#rf-location').value = c.location_id || '';
    const form = root.querySelector('#review-form');
    const qty = root.querySelector('#rf-quantity');
    const precision = root.querySelector('#rf-precision');
    const status = root.querySelector('#rf-status');
    const qtyError = root.querySelector('#rf-quantity-error');

    const setQtyDisabled = () => {
      const unknown = precision.value === 'unknown';
      qty.disabled = unknown;
      if (unknown) qty.value = '';
    };

    precision.addEventListener('change', setQtyDisabled);
    root.querySelector('[data-sheet-close]').addEventListener('click', () => closeSheet());
    root.querySelector('#rf-set-one').addEventListener('click', () => {
      precision.value = 'exact';
      setQtyDisabled();
      qty.value = '1';
      const unitEl = root.querySelector('#rf-unit');
      if (!unitEl.value) unitEl.value = '件';
    });

    root.querySelector('#rf-commit').addEventListener('click', async () => {
      status.textContent = '';
      qtyError.classList.add('hidden');
      const err = applyFormToCandidate(root, candidate);
      if (err) {
        qtyError.textContent = err;
        qtyError.classList.remove('hidden');
        return;
      }
      if (saving) return;
      saving = true;
      await persistLocal(batch);
      try {
        await commitBatch(batch, [candidate.id]);
        saving = false;
        closeSheet();
        toast('已入库', 'success');
        await refreshItems();
        await loadBatches();
        render();
      } catch (e) {
        saving = false;
        status.textContent = e.message;
      }
    });

    root.querySelector('#rf-feedback').addEventListener('click', () => {
      if (saving) return;
      openFeedbackSheet(batch, [candidate.id]);
    });

    root.querySelector('#rf-split').addEventListener('click', async () => {
      if (saving) return;
      const newCandidate = {
        ...structuredClone(candidate),
        id: uid(),
        selected: false,
        saved: false,
        identity: 'pending',
        feedback_history: [],
      };
      delete newCandidate.quantity_locked;
      delete newCandidate.quantity_evidence;
      batch.candidates.push(newCandidate);
      await persistLocal(batch);
      render();
      renderDetailSheet(root, batch, newCandidate);
      toast('已拆分出一条新候选，请核对名称与数量。', 'success');
    });

    root.querySelector('#rf-delete').addEventListener('click', async () => {
      if (saving) return;
      if (candidate.saved) {
        toast('已入库条目不能删除', 'warn');
        return;
      }
      batch.candidates = batch.candidates.filter((x) => x.id !== candidate.id);
      await persistLocal(batch);
      closeSheet();
      render();
      toast('已删除该候选，可继续核对其他条目。', 'success');
    });

    for (const btn of root.querySelectorAll('[data-photo-zoom]')) {
      btn.addEventListener('click', () => openPhotoZoom(btn.dataset.photoZoom));
    }

    loadCategorySuggestions(['review-categories']);
  }

  function openPhotoZoom(photoId) {
    openSheet({
      key: 'review-photo-zoom',
      render(root) {
        root.innerHTML = `
          <div class="sheet review-sheet sheet--zoom" role="dialog" aria-modal="true" aria-label="照片预览">
            <div class="sheet__head">
              <button type="button" class="btn btn--ghost btn--icon" data-sheet-close aria-label="关闭">✕</button>
              <h2 class="sheet__title">照片</h2>
            </div>
            <div class="sheet__body">
              <img class="review-zoom-img" src="/photos/${escapeHTML(photoId)}" alt="来源照片大图">
            </div>
          </div>`;
        root.querySelector('[data-sheet-close]').addEventListener('click', () => closeSheet());
      },
    });
  }

  function openFeedbackSheet(batch, ids, opinion = '') {
    const opId = uid();
    openSheet({
      key: 'review-feedback',
      render(root) {
        root.innerHTML = `
          <div class="sheet review-sheet" role="dialog" aria-modal="true" aria-label="让 AI 重新整理">
            <div class="sheet__grabber" aria-hidden="true"></div>
            <div class="sheet__head">
              <button type="button" class="btn btn--ghost btn--icon" data-sheet-close aria-label="关闭">✕</button>
              <h2 class="sheet__title">让 AI 重新整理</h2>
            </div>
            <div class="sheet__body">
              <form id="feedback-form" class="review-form">
                <div class="field">
                  <label class="field-label" for="fb-opinion">修改意见</label>
                  <textarea class="textarea" id="fb-opinion" rows="4" maxlength="2000" required placeholder="例如：这两张是同一件物品的正反面，请合并。">${escapeHTML(opinion)}</textarea>
                </div>
                <p class="field-hint">修改意见与所选建议会发送到云端模型，原照片和意见都会保留。</p>
                <p class="review-status" id="fb-status" role="status" aria-live="polite"></p>
                <button type="submit" class="btn btn--primary btn--block" id="fb-submit">提交意见并重新整理</button>
              </form>
            </div>
          </div>`;

        const form = root.querySelector('#feedback-form');
        const status = root.querySelector('#fb-status');
        const submit = root.querySelector('#fb-submit');
        root.querySelector('[data-sheet-close]').addEventListener('click', () => closeSheet());

        form.addEventListener('submit', async (e) => {
          e.preventDefault();
          const opinionValue = root.querySelector('#fb-opinion').value.trim();
          if (!opinionValue) { status.textContent = '请填写修改意见'; return; }
          if (saving) return;
          saving = true;
          submit.disabled = true;
          status.textContent = '正在保存修改意见…';

          // 先把本地草稿落服务器，保证其他候选的编辑不丢失，再取最新 version
          let current = batch;
          try {
            current = await flushOne(batch.id) || batch;
          } catch (err) {
            status.textContent = err.message;
            submit.disabled = false;
            saving = false;
            return;
          }

          try {
            await api('/api/batches/' + current.id + '/feedback', {
              method: 'POST',
              body: { version: current.version, candidate_ids: ids, opinion: opinionValue, operation_id: opId },
            });
            await deleteDraft(current.id);
            dirty.delete(current.id);
            feedbackNotice = opId;
            saving = false;
            closeAllSheets();
            toast('修改意见已保存，后台正在重新整理。', 'success');
            await loadBatches();
            render();
          } catch (err) {
            status.textContent = err.message;
            submit.disabled = false;
            saving = false;
          }
        });
      },
    });
  }

  /* ---------- 事件（委托） ---------- */
  function onRootClick(e) {
    if (e.target.closest('[data-select]')) return; // 复选框交给 change
    const manual = e.target.closest('[data-manual]');
    if (manual) { turnManual(manual.dataset.manual); return; }
    const retry = e.target.closest('[data-batch-retry]');
    if (retry) { retryBatch(retry.dataset.batchRetry); return; }
    const fr = e.target.closest('[data-feedback-retry]');
    if (fr) {
      const b = myBatches.find((x) => x.id === fr.dataset.batch);
      const j = (b && b.feedback || []).find((x) => x.id === fr.dataset.feedbackRetry);
      if (b && j) openFeedbackSheet(b, j.candidate_ids, j.opinion);
      return;
    }
    const existing = e.target.closest('[data-existing-item]');
    if (existing) { openExistingItem(existing.dataset.existingItem); return; }
    const open = e.target.closest('[data-open]');
    if (open) { openDetail(open.dataset.batch, open.dataset.open); }
  }

  function onRootChange(e) {
    const check = e.target.closest('[data-select]');
    if (!check) return;
    const b = myBatches.find((x) => x.id === check.dataset.batch);
    const r = b && b.candidates.find((x) => x.id === check.dataset.select);
    if (!r) return;
    r.selected = check.checked;
    persistLocal(b);
    renderActions();
  }

  function onRootKeydown(e) {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const row = e.target.closest('[data-open], [data-existing-item]');
    if (!row) return;
    e.preventDefault();
    if (row.hasAttribute('data-open')) openDetail(row.dataset.batch, row.dataset.open);
    else openExistingItem(row.dataset.existingItem);
  }

  function openDetail(batchId, candidateId) {
    const b = myBatches.find((x) => x.id === batchId);
    const r = b && b.candidates.find((x) => x.id === candidateId);
    if (!b || !r) return;
    if (!editable(b)) {
      toast('该组正在后台重新整理，请稍候再核对。', 'warn');
      return;
    }
    openSheet({ key: 'review-detail', render(root) { renderDetailSheet(root, b, r); } });
  }

  async function openExistingItem(id) {
    try {
      await refreshItems();
      if (state.items.some((i) => i.id === id)) {
        if (typeof openItemDetail === 'function') openItemDetail(id);
        else toast('库存视图尚未就绪', 'warn');
      } else {
        toast('该记录已变化，请刷新', 'warn');
        await loadBatches();
        render();
      }
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  async function turnManual(id) {
    try {
      await api('/api/batches/' + id + '/manual', { method: 'POST' });
      toast('已转为手动整理，现在可以核对了。', 'success');
      await loadBatches();
      render();
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  async function retryBatch(id) {
    try {
      await api('/api/batches/' + id + '/retry', { method: 'POST' });
      toast('已重新开始识别。', 'success');
      await loadBatches();
      render();
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  /* ---------- 轮询 ---------- */
  function startPolling() {
    stopPolling();
    pollTimer = setInterval(pollTick, 4000);
  }
  function stopPolling() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }
  async function pollTick() {
    if (disposed || document.hidden || sheetDepth() > 0 || saving) return;
    try {
      await loadBatches();
      render();
    } catch (err) { /* 保持最后状态 */ }
  }

  /* ---------- 视图生命周期 ---------- */
  const SHELL_HTML = `
    <div class="view-head">
      <h1>待整理</h1>
      <p class="view-sub" id="review-summary"></p>
    </div>
    <div class="review-tabs" role="tablist" aria-label="队列筛选">
      <button type="button" class="review-tab active" data-review-filter="pending" role="tab" aria-selected="true">待核对</button>
      <button type="button" class="review-tab" data-review-filter="existing" role="tab" aria-selected="false">已在库存</button>
    </div>
    <div class="review-actions hidden" id="review-actions">
      <span class="review-selected" id="review-selected">已选 0 件</span>
      <button type="button" class="btn btn--primary btn--sm" id="review-commit">确认入库</button>
      <button type="button" class="btn btn--secondary btn--sm" id="review-merge">合并为一件</button>
    </div>
    <div class="review-list" id="review-list"></div>`;

  function scrollToBatch(id) {
    const el = rootEl && rootEl.querySelector(`[data-review-batch="${id}"]`);
    if (el) {
      el.scrollIntoView({ block: 'start' });
      el.classList.add('review-batch--flash');
    }
  }

  function mount(root, params) {
    rootEl = root;
    disposed = false;
    targetBatch = (params && params.batch) || null;
    filter = 'pending';
    root.innerHTML = SHELL_HTML;

    root.addEventListener('click', onRootClick);
    root.addEventListener('change', onRootChange);
    root.addEventListener('keydown', onRootKeydown);
    root.querySelector('#review-commit').addEventListener('click', commitSelected);
    root.querySelector('#review-merge').addEventListener('click', mergeSelected);
    for (const tab of root.querySelectorAll('[data-review-filter]')) {
      tab.addEventListener('click', () => setFilter(tab.dataset.reviewFilter));
    }

    if (!state.locations.length) refreshLocations().catch(() => {});
    startPolling();

    return loadBatches()
      .then(() => {
        render();
        if (targetBatch) scrollToBatch(targetBatch);
      })
      .catch((err) => {
        root.querySelector('#review-list').innerHTML =
          `<div class="error-box">${escapeHTML(err.message || '加载失败，请重试')}</div>`;
      });
  }

  function unmount() {
    disposed = true;
    stopPolling();
    flushOnLeave();
    rootEl = null;
  }

  function focus(params) {
    if (params && params.batch) {
      targetBatch = params.batch;
      if (rootEl) scrollToBatch(targetBatch);
    }
  }

  registerView('review', { mount, unmount, focus });

  /* 离开页面 / 切后台时尽力保存草稿 */
  window.addEventListener('pagehide', () => { if (myBatches.length) flushOnLeave(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden && myBatches.length) flushOnLeave(); });
})();
