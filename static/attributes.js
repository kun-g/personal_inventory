'use strict';

function maskSerial(value) {
  const text = value == null ? '' : String(value);
  if (text.length <= 4) return text;
  return '•'.repeat(text.length - 4) + text.slice(-4);
}
globalThis.maskSerial = maskSerial;

let attributeView = null;
let attributeSchemas = null;
let pendingCandidateAttributes = null;

function attributeMasks(schemas) {
  const keys = new Set();
  for (const schema of Object.values((schemas || {}).schemas || {})) {
    for (const [key, spec] of Object.entries(schema.parameters || {})) {
      if (spec && spec.mask) keys.add(key);
    }
  }
  return keys;
}
globalThis.attributeMasks = attributeMasks;

function attributeFacts(document) {
  if (!document) return [];
  const masked = attributeMasks(attributeSchemas);
  const bits = [];
  for (const cap of document.capabilities || []) if (cap && cap.value) bits.push(String(cap.value));
  for (const [key, fact] of Object.entries(document.parameters || {})) {
    if (!fact || fact.value == null || fact.value === '') continue;
    bits.push(masked.has(key) ? maskSerial(fact.value) : String(fact.value));
  }
  return bits;
}

function attributePreview(document) {
  const bits = attributeFacts(document);
  return bits.length ? `<p>属性候选：${bits.map(escapeHTML).join(' · ')}</p>` : '';
}

function attributeCandidateLine(document) {
  const bits = attributeFacts(document);
  return bits.length ? `<p class="small muted">属性候选：${bits.map(escapeHTML).join(' · ')}</p>` : '';
}

async function loadAttributes(id) {
  const box = $('attribute-result');
  if (!box) return;
  pendingCandidateAttributes = null;
  attributeView = null;
  box.textContent = '正在读取属性…';
  const button = $('save-attributes');
  if (button) button.disabled = true;
  try {
    if (!attributeSchemas) attributeSchemas = await api('/api/attribute-schemas');
    const view = await api('/api/items/' + id + '/attributes?reveal=1');
    if (editItem?.id !== id || !$('detail-dialog').open) return;
    attributeView = view;
    renderAttributes();
  } catch (e) {
    if (editItem?.id === id) box.textContent = e.message;
  }
}

function renderAttributes() {
  const box = $('attribute-result');
  const button = $('save-attributes');
  const view = attributeView;
  if (!box || !view) return;
  const schema = view.has_schema ? attributeSchemas?.schemas?.[view.category] : null;
  if (!schema) {
    box.textContent = '这个分类还没有属性模式，属性先写在备注里。';
    if (button) button.classList.add('hidden');
    return;
  }
  if (button) {
    button.classList.remove('hidden');
    button.disabled = false;
  }
  const previous = view.document || {capabilities: [], parameters: {}};
  const fields = Object.entries(schema.parameters).map(([key, spec]) => {
    const value = previous.parameters?.[key]?.value || '';
    if (spec.mask) {
      return `<label>${escapeHTML(spec.label)}<span class="serial-display" data-serial-display="${escapeHTML(key)}">${escapeHTML(maskSerial(value))}</span><button type="button" class="text-button" data-reveal-serial="${escapeHTML(key)}">显示</button><input data-attribute-key="${escapeHTML(key)}" value="${escapeHTML(value)}" maxlength="120" class="hidden"></label>`;
    }
    return `<label>${escapeHTML(spec.label)}<input data-attribute-key="${escapeHTML(key)}" value="${escapeHTML(value)}" maxlength="120"></label>`;
  }).join('');
  const caps = (schema.capabilities || []).map(name => {
    const checked = (previous.capabilities || []).some(fact => fact.value === name) ? ' checked' : '';
    return `<label class="check-line"><input type="checkbox" data-capability="${escapeHTML(name)}"${checked}> ${escapeHTML(name)}</label>`;
  }).join('');
  box.innerHTML = fields + caps;
  applyCandidateAttributes();
}

function applyCandidateAttributes() {
  const pending = pendingCandidateAttributes;
  const box = $('attribute-result');
  if (!pending || !box || !attributeView?.has_schema) return;
  for (const [key, fact] of Object.entries(pending.parameters || {})) {
    const input = box.querySelector(`[data-attribute-key="${CSS.escape(key)}"]`);
    if (!input || !fact || !fact.value) continue;
    input.value = fact.value;
    const display = box.querySelector(`[data-serial-display="${CSS.escape(key)}"]`);
    if (display && !display.classList.contains('hidden')) display.textContent = maskSerial(fact.value);
  }
  for (const fact of pending.capabilities || []) {
    const input = box.querySelector(`[data-capability="${CSS.escape(fact.value)}"]`);
    if (input) input.checked = true;
  }
}

function fillCandidateAttributes(document) {
  pendingCandidateAttributes = document || null;
  applyCandidateAttributes();
}

function attributeDocumentFromForm() {
  const schema = attributeSchemas.schemas[attributeView.category];
  const previous = attributeView.document || {capabilities: [], parameters: {}};
  const box = $('attribute-result');
  const parameters = {};
  for (const key of Object.keys(schema.parameters)) {
    const input = box.querySelector(`[data-attribute-key="${CSS.escape(key)}"]`);
    const value = (input?.value || '').trim();
    if (!value) continue;
    const old = previous.parameters?.[key];
    parameters[key] = old && old.value === value ? old : {value, source: 'user', confidence: 'confirmed', evidence: ''};
  }
  const capabilities = [];
  for (const name of schema.capabilities || []) {
    const input = box.querySelector(`[data-capability="${CSS.escape(name)}"]`);
    if (!input?.checked) continue;
    const old = (previous.capabilities || []).find(fact => fact.value === name);
    capabilities.push(old || {value: name, source: 'user', confidence: 'confirmed', evidence: ''});
  }
  return {capabilities, parameters};
}

async function saveAttributes() {
  if (!attributeView || !editItem) return;
  if ($('edit-category').value !== attributeView.category) {
    toast('分类已改，请先保存物品，再保存属性');
    return;
  }
  const reason = $('edit-reason').value.trim();
  if (!reason) {
    toast('请填写修改原因');
    $('edit-reason').focus();
    return;
  }
  const button = $('save-attributes');
  if (button) button.disabled = true;
  try {
    await api('/api/items/' + editItem.id + '/attributes', {method: 'PUT', body: {
      operation_id: uid(), version: attributeView.version, reason, document: attributeDocumentFromForm(),
    }});
    attributeView = await api('/api/items/' + editItem.id + '/attributes?reveal=1');
    pendingCandidateAttributes = null;
    renderAttributes();
    if (typeof loadCompletion === 'function') loadCompletion(editItem.id);
    toast('属性已保存');
  } catch (e) {
    toast(e.message);
  } finally {
    if (button && attributeView?.has_schema) button.disabled = false;
  }
}

function bindAttributeEditor() {
  const button = document.getElementById('save-attributes');
  if (!button) return;
  button.addEventListener('click', () => { saveAttributes(); });
  const box = document.getElementById('attribute-result');
  if (!box) return;
  box.addEventListener('click', event => {
    const reveal = event.target.closest && event.target.closest('[data-reveal-serial]');
    if (!reveal) return;
    const key = reveal.getAttribute('data-reveal-serial');
    const input = box.querySelector(`[data-attribute-key="${CSS.escape(key)}"]`);
    const display = box.querySelector(`[data-serial-display="${CSS.escape(key)}"]`);
    if (input) input.classList.remove('hidden');
    if (display) display.classList.add('hidden');
    reveal.classList.add('hidden');
  });
}

bindAttributeEditor();
if (typeof api === 'function' && !attributeSchemas) {
  api('/api/attribute-schemas').then(schemas => { attributeSchemas = schemas; }).catch(() => {});
}
