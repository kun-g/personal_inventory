'use strict';
/* 有物 · 收集视图（§7.2）
 * 照片字节自持（IndexedDB 单独键），清单键 'batch-upload'；
 * 提交幂等（批次 id 复用草稿 UUID）；409 冲突可打开原批次。
 * 依赖 core.js / photos.js / upload.js 的全局原语，全部状态闭包在 IIFE 内，
 * 不向全局作用域泄漏名字，避免与其它视图文件冲突。
 */
(() => {

const COLLECT_MAX_PHOTOS = 20;

let draft = { id: uid(), photos: [], location_id: '', note: '', recovered_note: '' };
let busy = false;
let restored = false;
let restorePending = null;
let storedKeys = new Set();
let localChain = Promise.resolve();
let conflict = null;
let objectURLs = [];

/* 本视图内的元素访问 */
const el = (id) => $('collect-' + id);

function setStatus(text) {
  const node = $('collect-status');
  if (node) node.textContent = text;
}

function showRetry() { $('collect-retry-draft')?.classList.remove('hidden'); }
function hideRetry() { $('collect-retry-draft')?.classList.add('hidden'); }

function controls() {
  const disabled = busy || !restored;
  for (const id of ['location', 'new-location', 'camera', 'files', 'note', 'clear', 'start', 'open-original', 'recovered-clear']) {
    const node = el(id);
    if (node) node.disabled = disabled;
  }
}

/* ---------- 草稿持久化（清单 + 每张照片单独键） ---------- */
function persist() {
  if (!restored) return Promise.reject(new Error('照片草稿尚未恢复，请先重试读取；原草稿仍保留'));
  for (const p of draft.photos) if (!p.draftKey) p.draftKey = 'batch-photo:' + uid();
  const copy = { ...draft, photos: draft.photos.map((p) => ({ ...p })) };
  localChain = localChain.catch(() => {}).then(async () => {
    const keep = new Set(copy.photos.map((p) => p.draftKey));
    await store('draft', 'readwrite', (s) => {
      for (const p of copy.photos) if (!storedKeys.has(p.draftKey)) s.put(p, p.draftKey);
      for (const key of storedKeys) if (!keep.has(key)) s.delete(key);
      return s.put({ ...copy, photos: copy.photos.map(({ bytes, blob, ...metadata }) => metadata) }, 'batch-upload');
    });
    storedKeys = keep;
  });
  return localChain;
}

async function restore() {
  if (restored) return;
  if (restorePending) return restorePending;
  restorePending = (async () => {
    const saved = await store('draft', 'readonly', (s) => s.get('batch-upload'));
    if (saved) {
      const keys = new Set();
      saved.photos = await Promise.all(saved.photos.map(async (p) => {
        if (!p.draftKey || p.bytes || p.blob) return p; // 早期内联草稿在下次保存时迁移
        const body = await store('draft', 'readonly', (s) => s.get(p.draftKey));
        if (!body) throw new Error('照片草稿读取失败，请重试；原草稿仍保留');
        keys.add(p.draftKey);
        return { ...body, ...p };
      }));
      storedKeys = keys;
      draft = { note: '', ...saved };
    }
    restored = true;
  })();
  try { await restorePending; } finally { restorePending = null; }
}

/* ---------- 冲突提示 ---------- */
function renderConflict() {
  const box = $('collect-conflict');
  if (!box) return;
  const show = !!conflict;
  box.classList.toggle('hidden', !show);
  if (show) {
    $('collect-conflict-text').textContent = conflict.message;
    $('collect-open-original').classList.remove('hidden');
  } else {
    $('collect-open-original').classList.add('hidden');
  }
}
function clearConflict() { conflict = null; renderConflict(); }

/* ---------- 渲染 ---------- */
function renderRecoveredNote() {
  const box = $('collect-recovered');
  if (!box) return;
  const ta = $('collect-recovered-note');
  if (ta) ta.value = draft.recovered_note || '';
  box.classList.toggle('hidden', !draft.recovered_note);
}

function renderPhotos() {
  const wrap = el('photos');
  if (!wrap) return;
  objectURLs.forEach((u) => URL.revokeObjectURL(u));
  objectURLs = [];
  wrap.innerHTML = draft.photos.map((p, n) => {
    const src = p.id ? '/photos/' + p.id : URL.createObjectURL(photoBlob(p));
    if (!p.id) objectURLs.push(src);
    return `<div class="collect-thumb">
      <img src="${escapeHTML(src)}" alt="照片 ${n + 1}" loading="lazy" decoding="async">
      <button type="button" class="collect-thumb-remove" data-remove="${n}" aria-label="移除照片 ${n + 1}">×</button>
    </div>`;
  }).join('');
  el('photos').classList.toggle('hidden', !draft.photos.length);
  el('empty').classList.toggle('hidden', draft.photos.length > 0);
  el('clear').classList.toggle('hidden', !draft.photos.length);
  el('count').textContent = draft.photos.length ? `已选 ${draft.photos.length} / ${COLLECT_MAX_PHOTOS} 张` : '';
  wrap.querySelectorAll('[data-remove]').forEach((button) => {
    button.addEventListener('click', async () => {
      if (busy || !restored) return;
      clearConflict();
      draft.photos.splice(Number(button.dataset.remove), 1);
      renderPhotos();
      try { await persist(); } catch { setStatus('移除未保存，请重试。'); }
    });
  });
}

function syncNote() {
  const ta = el('note');
  if (ta) ta.value = draft.note || '';
  updateNoteCount();
}
function updateNoteCount() {
  const c = el('note-count');
  if (!c) return;
  c.textContent = draft.note.length ? `${draft.note.length} / 1000` : '';
}

/* ---------- 照片选择 ---------- */
function validatePhoto(file) {
  if (file.size > 20 * 1024 * 1024) throw new Error('单张照片需小于 20 MB');
  const ok = ['image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/heif'].includes(file.type) || /\.hei[cf]$/i.test(file.name);
  if (!ok) throw new Error('请选择 JPEG、PNG、WebP 或 HEIC 照片');
}

async function addPhotos(event) {
  if (busy || !restored) return;
  const files = [...event.target.files];
  if (!files.length) return;
  busy = true;
  controls();
  let duplicates = 0;
  try {
    for (const file of files) validatePhoto(file);
    for (let n = 0; n < files.length; n++) {
      setStatus(`已接收选择，正在准备第 ${n + 1} / ${files.length} 张照片…`);
      // 每次大块读取前让出事件循环，保证移动 Safari 能绘制状态
      await new Promise((resolve) => setTimeout(resolve, 0));
      const photo = await snapshotBatchPhoto(files[n]);
      if (draft.photos.some((p) => samePhotoBytes(p, photo))) { duplicates += 1; continue; }
      if (draft.photos.length >= COLLECT_MAX_PHOTOS) throw new Error(`每批最多 ${COLLECT_MAX_PHOTOS} 张照片，请先保存这一批`);
      clearConflict();
      draft.photos.push(photo);
      try { await persist(); } catch (error) {
        draft.photos.pop();
        throw new Error('本机存储不足或不可用。前面已保存的照片仍保留，请先上传这一批');
      }
    }
    event.target.value = '';
    renderPhotos();
    if (duplicates) setStatus(`已跳过 ${duplicates} 张重复照片，共保留 ${draft.photos.length} 张。`);
    else setStatus(`已选 ${draft.photos.length} / ${COLLECT_MAX_PHOTOS} 张，草稿保留在本机。`);
  } catch (error) {
    renderPhotos();
    setStatus(error.message);
  } finally {
    busy = false;
    controls();
  }
}

/* ---------- 位置与说明 ---------- */
function onLocationChange() {
  if (!restored) return;
  clearConflict();
  draft.location_id = el('location').value;
  persist().catch(() => setStatus('位置草稿保存失败，请保持页面打开后重试。'));
}

function onNoteInput() {
  if (!restored) return;
  clearConflict();
  draft.note = el('note').value;
  updateNoteCount();
  persist().catch(() => setStatus('说明草稿保存失败，请保持页面打开后重试。'));
}

/* ---------- 清空 / 重试 ---------- */
async function onClear() {
  if (busy || !restored) return;
  clearConflict();
  busy = true;
  controls();
  const previous = draft.photos;
  try {
    draft.photos = [];
    el('camera').value = '';
    el('files').value = '';
    await persist();
    renderPhotos();
  } catch {
    draft.photos = previous;
    renderPhotos();
    setStatus('清空未完成，原照片已保留，请重试。');
  } finally {
    busy = false;
    controls();
  }
}

async function onRetry() {
  if (busy) return;
  if (!restored) { await initDraft(); return; }
  try {
    await persist();
    hideRetry();
    setStatus('草稿已保存在本机。');
  } catch {
    showRetry();
    setStatus('草稿保存失败，请保持页面打开后重试。');
  }
}

/* ---------- 新建位置（弹层） ---------- */
function openNewLocation() {
  if (busy || !restored) return;
  openSheet({
    key: 'collect-new-location',
    render(container) {
      container.innerHTML = `<div class="sheet">
        <div class="sheet__grabber"></div>
        <div class="sheet__head">
          <h2 class="sheet__title">新建位置</h2>
          <button id="new-location-close" type="button" class="btn btn--ghost btn--sm">关闭</button>
        </div>
        <form id="new-location-form" class="sheet__body" novalidate>
          <div class="field">
            <label class="field-label" for="new-location-name">名称</label>
            <input id="new-location-name" class="input" maxlength="80" required placeholder="例如：电子元件盒 A">
          </div>
          <div class="field">
            <label class="field-label" for="new-location-code">短编号</label>
            <input id="new-location-code" class="input" maxlength="30" required placeholder="A 或 A01">
          </div>
          <div class="field">
            <label class="field-label" for="new-location-parent">上级位置</label>
            <select id="new-location-parent" class="select"></select>
          </div>
          <p id="new-location-error" class="field-error hidden"></p>
          <button type="submit" class="btn btn--primary btn--block">创建位置</button>
        </form>
      </div>`;
      fillLocationSelector('new-location-parent', '顶层位置', '', true);
      $('new-location-close').addEventListener('click', closeSheet);
      $('new-location-form').addEventListener('submit', createLocation);
      setTimeout(() => $('new-location-name')?.focus({ preventScroll: true }), 80);
    },
    onClose() {},
  });
}

async function createLocation(event) {
  event.preventDefault();
  const name = $('new-location-name').value.trim();
  const code = $('new-location-code').value.trim();
  const errBox = $('new-location-error');
  if (!name || !code) {
    errBox.textContent = '请填写名称和短编号';
    errBox.classList.remove('hidden');
    return;
  }
  const submit = event.submitter;
  if (submit) submit.disabled = true;
  errBox.classList.add('hidden');
  try {
    const loc = await api('/api/locations', { method: 'POST', body: { id: uid(), name, code, parent_id: $('new-location-parent').value || null } });
    try { await refreshLocations(); } catch { /* 位置已建，刷新失败不阻断 */ }
    closeSheet();
    draft.location_id = loc.id;
    fillLocationSelector('collect-location', '选择统一位置', loc.id, true);
    persist().catch(() => setStatus('位置草稿保存失败，请保持页面打开后重试。'));
    toast('位置已创建，可以开始收集', 'success');
  } catch (error) {
    errBox.textContent = error.message;
    errBox.classList.remove('hidden');
    if (submit) submit.disabled = false;
  }
}

/* ---------- 提交 ---------- */
async function submit() {
  if (busy || !restored) return;
  clearConflict();
  if (!draft.photos.length || !el('location').value) {
    setStatus('请先选择照片和统一存放位置');
    return;
  }
  busy = true;
  controls();
  let submitted = false;
  try {
    draft.location_id = el('location').value;
    await persist();
    for (let i = 0; i < draft.photos.length; i++) {
      const p = draft.photos[i];
      if (p.id) continue;
      const prefix = `照片 ${i + 1} / ${draft.photos.length}`;
      setStatus(prefix + ' 正在上传…');
      let bytes;
      try {
        bytes = await photoBytes(p);
      } catch {
        const error = new Error(`第 ${i + 1} 张照片的本机缓存已失效，请移除后重新选择`);
        error.reselectPhoto = true;
        throw error;
      }
      const form = new FormData();
      form.append('photo', new Blob([bytes], { type: p.type }), p.name || 'photo');
      const transfer = uploadPhotoWithProgress(form, (progress) => {
        setStatus(prefix + (progress.phase === 'processing'
          ? ' 已发送，等待原文件保存'
          : progress.total ? ` 上传 ${Math.floor(progress.sent / progress.total * 100)}%` : ' 正在发送…'));
      });
      p.id = (await transfer.promise).id;
      await persist();
    }
    const batch = await api('/api/batches', { method: 'POST', body: {
      id: draft.id,
      location_id: draft.location_id,
      photos: [...new Set(draft.photos.map((p) => p.id))],
      note: draft.note,
    } });
    submitted = true;
    clearConflict();
    await resetDraft(batch.photos);
    refresh().catch(() => {});
    if (typeof refreshBadge === 'function') refreshBadge();
    setStatus('照片已保存，后台整理中。可以继续收集下一批。');
    await switchView('review');
  } catch (error) {
    if (error.status === 409 && error.code === 'batch_notes_conflict' && error.batch_id) {
      conflict = { batch_id: error.batch_id, message: error.message };
      renderConflict();
      setStatus(error.message);
    } else if (submitted) {
      setStatus('批次已保存；本机草稿清理未完成，请保持页面打开后重试。');
      showRetry();
    } else {
      setStatus(error.message + (error.reselectPhoto ? '。其他照片和位置已保留。' : '。草稿已保留，可再次点击重试。'));
    }
  } finally {
    busy = false;
    controls();
  }
}

/* 移除已保存进原批次的照片，其余照片与未提交说明保留 */
async function resetDraft(savedPhotos, recoveredNote = '') {
  if (!Array.isArray(savedPhotos)) throw new Error('无法确认原批次照片，草稿仍保留');
  const photos = draft.photos.filter((p) => !p.id || !savedPhotos.includes(p.id));
  const recovered = [draft.recovered_note, recoveredNote].filter(Boolean).join('\n\n');
  draft = { id: uid(), photos, location_id: draft.location_id, note: '', recovered_note: recovered };
  syncNote();
  renderPhotos();
  renderRecoveredNote();
  await persist();
}

/* 409 冲突：打开原批次，仅移除已在该批次保存的照片 */
async function openOriginal() {
  if (busy || !restored || !conflict) return;
  busy = true;
  controls();
  const batchId = conflict.batch_id;
  try {
    const original = await api('/api/batches/' + batchId);
    await resetDraft(original.photos, draft.note);
    clearConflict();
    await switchView('review', { batch: batchId });
  } catch (error) {
    setStatus('打开原批次未完成：' + error.message + '。保留的说明仍可在收集页复制。');
    showRetry();
  } finally {
    busy = false;
    controls();
  }
}

function onClearRecovered() {
  if (busy || !restored) return;
  draft.recovered_note = '';
  renderRecoveredNote();
  persist().catch(() => setStatus('清除未保存，请重试。'));
}

/* ---------- 视图生命周期 ---------- */
const TEMPLATE = `
<section class="collect">
  <header class="view-head">
    <h1>收集</h1>
    <p class="view-sub">拍下来，稍后一起整理入库。</p>
  </header>

  <div class="card card--pad">
    <div class="field-row">
      <div class="field grow-2">
        <label class="field-label" for="collect-location">存放位置</label>
        <select id="collect-location" class="select" aria-label="存放位置"></select>
      </div>
      <button id="collect-new-location" type="button" class="btn btn--secondary">＋ 新建位置</button>
    </div>
  </div>

  <div class="card card--pad">
    <div class="collect-photo-actions">
      <label class="btn btn--primary">拍照
        <input id="collect-camera" type="file" accept="image/*" capture="environment" hidden>
      </label>
      <label class="btn btn--secondary">从相册选择
        <input id="collect-files" type="file" accept="image/jpeg,image/png,image/webp,image/heic,image/heif" multiple hidden>
      </label>
    </div>
    <p id="collect-count" class="collect-count small muted"></p>
    <div id="collect-photos" class="collect-photos hidden"></div>
    <div id="collect-empty" class="empty">
      <span class="empty-icon" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8.5h2.6L8 6.5h8l1.4 2H20a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1Z"/><circle cx="12" cy="13" r="3"/></svg>
      </span>
      <p class="empty-title">拍下第一件物品</p>
      <p class="empty-hint">一件的多个角度、或多件物品，都可一次选入。</p>
    </div>
    <button id="collect-clear" type="button" class="btn btn--ghost btn--sm hidden">清空本次选择</button>
  </div>

  <div class="card card--pad">
    <label class="field-label" for="collect-note">整批说明 <span class="faint">可选</span></label>
    <textarea id="collect-note" class="textarea" maxlength="1000" placeholder="例如：这袋是买 ESP32 时送的杜邦线，大概 40 根"></textarea>
    <div class="collect-note-meta"><span id="collect-note-count" class="tiny faint"></span></div>
    <p class="field-hint">照片预览与整批说明会发送到云端模型识别，生成待整理建议。</p>
  </div>

  <div id="collect-conflict" class="conflict-box hidden">
    <p id="collect-conflict-text" class="conflict-text"></p>
    <button id="collect-open-original" type="button" class="btn btn--secondary btn--sm">打开原批次</button>
  </div>

  <div id="collect-recovered" class="recovered-box hidden">
    <label class="field-label">未提交的说明（可复制到原批次备注）</label>
    <textarea id="collect-recovered-note" class="textarea" readonly></textarea>
    <button id="collect-recovered-clear" type="button" class="btn btn--ghost btn--sm">已复制，清除保留文字</button>
  </div>

  <p id="collect-status" class="collect-status" role="status" aria-live="polite"></p>
  <button id="collect-retry-draft" type="button" class="btn btn--secondary btn--block hidden">重试</button>
  <button id="collect-start" type="button" class="btn btn--primary btn--block">保存照片并开始整理</button>
</section>`;

function bind() {
  el('new-location').addEventListener('click', openNewLocation);
  el('camera').addEventListener('change', addPhotos);
  el('files').addEventListener('change', addPhotos);
  el('location').addEventListener('change', onLocationChange);
  el('note').addEventListener('input', onNoteInput);
  el('clear').addEventListener('click', onClear);
  el('start').addEventListener('click', submit);
  el('retry-draft').addEventListener('click', onRetry);
  el('open-original').addEventListener('click', openOriginal);
  el('recovered-clear').addEventListener('click', onClearRecovered);
}

async function initDraft(params = {}) {
  controls();
  try {
    await restore();
    if (params.location && state.locations.some((l) => l.id === params.location)) {
      draft.location_id = params.location;
    }
    // 先按已恢复的草稿选中位置，再拉取位置列表后回填，避免恢复与刷新竞态导致选中丢失。
    fillLocationSelector('collect-location', '选择统一位置', draft.location_id, true);
    refreshLocations()
      .then(() => fillLocationSelector('collect-location', '选择统一位置', draft.location_id, true))
      .catch(() => {});
    syncNote();
    renderPhotos();
    renderRecoveredNote();
    renderConflict();
    hideRetry();
    setStatus(draft.photos.length ? `已选 ${draft.photos.length} / ${COLLECT_MAX_PHOTOS} 张，草稿保留在本机。` : '');
  } catch (error) {
    setStatus(error.message);
    showRetry();
  } finally {
    controls();
  }
}

registerView('collect', {
  async mount(root, params) {
    root.innerHTML = TEMPLATE;
    bind();
    setStatus('正在恢复本机草稿…');
    await initDraft(params);
  },
  unmount() {
    objectURLs.forEach((u) => URL.revokeObjectURL(u));
    objectURLs = [];
  },
  focus(params) {
    if (params?.location && state.locations.some((l) => l.id === params.location)) {
      draft.location_id = params.location;
      fillLocationSelector('collect-location', '选择统一位置', params.location, true);
      persist().catch(() => {});
    }
  },
});

})();
