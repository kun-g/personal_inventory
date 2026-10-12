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
  const absorb = parameters => {
    for (const [key, spec] of Object.entries(parameters || {})) {
      if (spec && spec.mask) keys.add(key);
    }
  };
  for (const schema of Object.values((schemas || {}).schemas || {})) {
    absorb(schema.parameters);
    absorb(schema.legacy_parameters);
    for (const type of Object.values(schema.types || {})) absorb(type.parameters);
  }
  return keys;
}
globalThis.attributeMasks = attributeMasks;

function fieldsFor(schema, itemType, document) {
  const shared = {...(schema?.parameters || {})};
  if (!schema) return shared;
  if (!itemType) {
    const filled = {};
    for (const [key, spec] of Object.entries(schema.legacy_parameters || {})) {
      if (document?.parameters?.[key]?.value) filled[key] = spec;
    }
    return {...shared, ...filled};
  }
  const type = schema.types?.[itemType];
  if (!type || type.inherit) return shared;
  return {...shared, ...(type.parameters || {})};
}
globalThis.fieldsFor = fieldsFor;

function schemaParameterKeys(schema) {
  const keys = new Set(Object.keys(schema?.parameters || {}));
  for (const key of Object.keys(schema?.legacy_parameters || {})) keys.add(key);
  for (const type of Object.values(schema?.types || {})) {
    for (const key of Object.keys(type?.parameters || {})) keys.add(key);
  }
  return keys;
}

function exclusiveTypeKeys(schema, itemType) {
  const spec = schema?.types?.[itemType];
  if (!spec || spec.custom || spec.inherit) return new Set();
  const shared = new Set(Object.keys(schema.parameters || {}));
  return new Set(Object.keys(spec.parameters || {}).filter(key => !shared.has(key)));
}

function typeAllowsCustom(schema, itemType) {
  if (!schema) return true;
  const type = schema.types?.[itemType];
  return !!(type && type.custom);
}

function attributeFacts(document) {
  if (!document) return [];
  const masked = attributeMasks(attributeSchemas);
  const bits = [];
  if (document.item_type) bits.unshift(String(document.item_type));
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

function parameterField(key, spec, value) {
  if (spec.mask) {
    return `<label>${escapeHTML(spec.label)}<span class="serial-display" data-serial-display="${escapeHTML(key)}">${escapeHTML(maskSerial(value))}</span><button type="button" class="text-button" data-reveal-serial="${escapeHTML(key)}">显示</button><input data-attribute-key="${escapeHTML(key)}" value="${escapeHTML(value)}" maxlength="120" class="hidden"></label>`;
  }
  if (spec.choices && spec.choices.length) {
    const options = ['<option value="">未填</option>'].concat(spec.choices.map(choice =>
      `<option value="${escapeHTML(choice)}"${choice === value ? ' selected' : ''}>${escapeHTML(choice)}</option>`));
    return `<label>${escapeHTML(spec.label)}<select data-attribute-key="${escapeHTML(key)}">${options.join('')}</select></label>`;
  }
  return `<label>${escapeHTML(spec.label)}<input data-attribute-key="${escapeHTML(key)}" value="${escapeHTML(value)}" maxlength="120"></label>`;
}

function renderAttributes() {
  const box = $('attribute-result');
  const button = $('save-attributes');
  const view = attributeView;
  if (!box || !view) return;
  const schema = attributeSchemas?.schemas?.[view.category] || null;
  if (button) {
    button.classList.remove('hidden');
    button.disabled = false;
  }
  if (!schema) {
    renderCustomAttributes(view.document || {capabilities: [], parameters: {}});
    return;
  }
  const previous = view.document || {capabilities: [], parameters: {}};
  const itemType = previous.item_type || '';
  const specs = fieldsFor(schema, itemType, previous);
  const typeNames = Object.keys(schema.types || {});
  const typeField = typeNames.length ? `<label>物品类型<select id="attribute-type"><option value="">未选择</option>${typeNames.map(name => `<option value="${escapeHTML(name)}"${name === itemType ? ' selected' : ''}>${escapeHTML(name)}</option>`).join('')}</select></label>` : '';
  const fields = Object.entries(specs).map(([key, spec]) => parameterField(key, spec, previous.parameters?.[key]?.value || '')).join('');
  const caps = (schema.capabilities || []).map(name => {
    const checked = (previous.capabilities || []).some(fact => fact.value === name) ? ' checked' : '';
    return `<label class="check-line"><input type="checkbox" data-capability="${escapeHTML(name)}"${checked}> ${escapeHTML(name)}</label>`;
  }).join('');
  const retainedKeys = Object.keys(previous.parameters || {}).filter(key => !specs[key] && (
    !typeAllowsCustom(schema, itemType) || schemaParameterKeys(schema).has(key)));
  const extras = retainedKeys.length ? `<div class="attribute-retained"><p class="small">这些参数不属于当前类型，保存时会原样保留；移除后才不再保留。</p>${retainedKeys.map(key => `<label>${escapeHTML(key)}<input data-retained-key="${escapeHTML(key)}" value="${escapeHTML(previous.parameters[key]?.value || '')}" maxlength="120" readonly></label>`).join('')}<button type="button" class="text-button" id="drop-retained-attributes">移除这些参数</button></div>` : '';
  const customReserved = {...specs};
  if (typeAllowsCustom(schema, itemType)) {
    for (const key of schemaParameterKeys(schema)) customReserved[key] = customReserved[key] || {};
  }
  const custom = typeAllowsCustom(schema, itemType) ? customRows(previous, customReserved) : '';
  box.innerHTML = typeField + fields + custom + caps + extras;
  applyCandidateAttributes();
}

function customRows(document, reserved) {
  const rows = Object.entries(document.parameters || {}).filter(([key]) => !reserved[key]).map(([key, fact]) =>
    `<div class="custom-parameter"><input data-custom-key value="${escapeHTML(key)}" maxlength="32" aria-label="参数名"><input data-custom-value value="${escapeHTML(fact?.value || '')}" maxlength="120" aria-label="参数值"><button type="button" class="text-button" data-remove-custom>移除</button></div>`).join('');
  return `${rows}<button type="button" class="text-button" id="add-custom-parameter">添加参数</button>`;
}

function renderCustomAttributes(document) {
  const box = $('attribute-result');
  const previous = document || {capabilities: [], parameters: {}};
  box.innerHTML = `<p class="small">这个分类没有固定规格。已核对的参数可以记在这里，不必只写在备注里。</p><label>物品类型<input id="attribute-type" maxlength="32" value="${escapeHTML(previous.item_type || '')}"></label>${customRows(previous, {})}`;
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
  const schema = attributeSchemas?.schemas?.[attributeView.category] || null;
  const previous = attributeView.document || {capabilities: [], parameters: {}};
  const box = $('attribute-result');
  const itemType = (box.querySelector('#attribute-type')?.value || '').trim();
  if (!schema) return customDocument(previous, itemType, {});
  const specs = fieldsFor(schema, itemType, previous);
  const parameters = {};
  for (const key of Object.keys(specs)) {
    const input = box.querySelector(`[data-attribute-key="${CSS.escape(key)}"]`);
    const value = (input?.value || '').trim();
    if (!value) continue;
    const old = previous.parameters?.[key];
    parameters[key] = old && old.value === value ? old : {value, source: 'user', confidence: 'confirmed', evidence: ''};
  }
  for (const input of box.querySelectorAll('[data-attribute-key]')) {
    const key = input.getAttribute('data-attribute-key');
    if (!key || parameters[key] || specs[key]) continue;
    const value = input.value.trim();
    if (!value) continue;
    const old = previous.parameters?.[key];
    parameters[key] = old && old.value === value ? old : {value, source: 'user', confidence: 'confirmed', evidence: ''};
  }
  for (const input of box.querySelectorAll('[data-retained-key]')) {
    const key = input.getAttribute('data-retained-key');
    if (!key || parameters[key]) continue;
    const old = previous.parameters?.[key];
    if (!old || !old.value) continue;
    parameters[key] = old;
  }
  Object.assign(parameters, customParameters(previous, specs));
  const capabilities = [];
  for (const name of schema.capabilities || []) {
    const input = box.querySelector(`[data-capability="${CSS.escape(name)}"]`);
    if (!input?.checked) continue;
    const old = (previous.capabilities || []).find(fact => fact.value === name);
    capabilities.push(old || {value: name, source: 'user', confidence: 'confirmed', evidence: ''});
  }
  const document = {capabilities, parameters};
  if (itemType) document.item_type = itemType;
  return document;
}

function customParameters(previous, reserved) {
  const parameters = {};
  const box = $('attribute-result');
  for (const row of box.querySelectorAll('.custom-parameter')) {
    const key = row.querySelector('[data-custom-key]')?.value.trim() || '';
    const value = row.querySelector('[data-custom-value]')?.value.trim() || '';
    if (!key || !value || reserved[key]) continue;
    const old = previous.parameters?.[key];
    parameters[key] = old && old.value === value ? old : {value, source: 'user', confidence: 'confirmed', evidence: ''};
  }
  return parameters;
}

function customDocument(previous, itemType, reserved) {
  const document = {capabilities: [], parameters: customParameters(previous, reserved)};
  if (itemType) document.item_type = itemType;
  return document;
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
    if (button) button.disabled = false;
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
    if (reveal) {
      const key = reveal.getAttribute('data-reveal-serial');
      const input = box.querySelector(`[data-attribute-key="${CSS.escape(key)}"]`);
      const display = box.querySelector(`[data-serial-display="${CSS.escape(key)}"]`);
      if (input) input.classList.remove('hidden');
      if (display) display.classList.add('hidden');
      reveal.classList.add('hidden');
      return;
    }
    if (event.target.id === 'add-custom-parameter') {
      const row = document.createElement('div');
      row.className = 'custom-parameter';
      row.innerHTML = '<input data-custom-key maxlength="32" aria-label="参数名" placeholder="参数名"><input data-custom-value maxlength="120" aria-label="参数值" placeholder="参数值"><button type="button" class="text-button" data-remove-custom>移除</button>';
      event.target.before(row);
      return;
    }
    if (event.target.closest && event.target.closest('[data-remove-custom]')) {
      event.target.closest('.custom-parameter')?.remove();
      return;
    }
    if (event.target.id === 'drop-retained-attributes') {
      box.querySelectorAll('[data-retained-key]').forEach(input => input.closest('label')?.remove());
      event.target.closest('.attribute-retained')?.remove();
    }
  });
  box.addEventListener('change', event => {
    if (event.target.id !== 'attribute-type' || !attributeView?.has_schema) return;
    attributeView.document = attributeDocumentFromForm();
    renderAttributes();
  });
}

bindAttributeEditor();

function attributeReviewBlock(candidate) {
  const document = candidate?.attributes;
  if (!document) return '';
  const facts = Object.entries(document.parameters || {}).filter(([, fact]) => fact && fact.value);
  const capabilities = (document.capabilities || []).filter(fact => fact && fact.value);
  if (!facts.length && !capabilities.length && !document.item_type) return '';
  const schema = attributeSchemas?.schemas?.[candidate.category];
  const typeNames = Object.keys(schema?.types || {});
  const selected = candidate.attribute_selection || {};
  const adopted = selected.parameters || {};
  const type = Object.prototype.hasOwnProperty.call(selected, 'item_type') ? selected.item_type : (document.item_type || '');
  const typeBox = typeNames.length ? `<label class="check-line"><input type="checkbox" data-adopt-type ${selected.item_type ? 'checked' : ''}> 采用物品类型</label><label>物品类型<select id="review-attribute-type">${['<option value="">未选择</option>'].concat(typeNames.map(name => `<option value="${escapeHTML(name)}"${name === type ? ' selected' : ''}>${escapeHTML(name)}</option>`)).join('')}</select></label>` : '';
  const exclusive = exclusiveTypeKeys(schema, type);
  const rows = facts.map(([key, fact]) => {
    const spec = schema ? (fieldsFor(schema, type, document)[key] || schema.legacy_parameters?.[key]) : null;
    const label = spec?.label || key;
    const checked = Object.prototype.hasOwnProperty.call(adopted, key) ? ' checked' : '';
    const onlyThisType = exclusive.has(key) ? ' data-adopt-exclusive' : '';
    return `<label class="check-line"><input type="checkbox" data-adopt-parameter="${escapeHTML(key)}"${onlyThisType}${checked}> 采用${escapeHTML(label)}</label><input data-adopt-value="${escapeHTML(key)}" value="${escapeHTML(adopted[key] ?? fact.value)}" maxlength="120">`;
  }).join('');
  const caps = capabilities.map(fact => {
    const checked = (selected.capabilities || []).includes(fact.value) ? ' checked' : '';
    return `<label class="check-line"><input type="checkbox" data-adopt-capability="${escapeHTML(fact.value)}"${checked}> 采用${escapeHTML(fact.value)}</label>`;
  }).join('');
  return `<fieldset class="attribute-review"><legend>属性</legend><p class="small">勾选后才随入库保存。未勾选的推断仍留在这条候选上。</p>${typeBox}${rows}${caps}</fieldset>`;
}

function applyAttributeAdoptionChange(box, target) {
  const typeBox = box?.querySelector('[data-adopt-type]');
  if (!typeBox || !target || !target.hasAttribute) return;
  if (target.hasAttribute('data-adopt-parameter') && target.hasAttribute('data-adopt-exclusive') && target.checked) {
    typeBox.checked = true;
  }
  if (target.hasAttribute('data-adopt-type') && !target.checked) {
    for (const input of box.querySelectorAll('[data-adopt-exclusive]')) input.checked = false;
  }
}

function captureAttributeSelection(candidate) {
  const box = document.getElementById('review-form');
  if (!candidate || !box || !box.querySelector('.attribute-review')) return;
  const parameters = {};
  let adopted = false;
  for (const input of box.querySelectorAll('[data-adopt-parameter]')) {
    if (!input.checked) continue;
    const key = input.getAttribute('data-adopt-parameter');
    const value = box.querySelector(`[data-adopt-value="${CSS.escape(key)}"]`)?.value.trim() || '';
    if (!value) continue;
    parameters[key] = value;
    adopted = true;
  }
  const capabilities = [];
  for (const input of box.querySelectorAll('[data-adopt-capability]')) {
    if (!input.checked) continue;
    capabilities.push(input.getAttribute('data-adopt-capability'));
    adopted = true;
  }
  const adoptType = box.querySelector('[data-adopt-type]')?.checked;
  const itemType = (box.querySelector('#review-attribute-type')?.value || '').trim();
  if (!adoptType && !adopted) {
    delete candidate.attribute_selection;
    return;
  }
  const selection = {parameters, capabilities};
  if (adoptType) selection.item_type = itemType;
  if (!selection.item_type && !Object.keys(parameters).length && !capabilities.length) delete candidate.attribute_selection;
  else candidate.attribute_selection = selection;
}

globalThis.attributeDocumentFromForm = attributeDocumentFromForm;
globalThis.captureAttributeSelection = captureAttributeSelection;
globalThis.applyAttributeAdoptionChange = applyAttributeAdoptionChange;
globalThis.bindAttributeState = (view, schemas) => {
  attributeView = view;
  attributeSchemas = schemas;
};

if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('change', event => {
    const box = event.target && event.target.closest && event.target.closest('.attribute-review');
    if (!box) return;
    applyAttributeAdoptionChange(box, event.target);
  }, true);
}

if (typeof api === 'function' && !attributeSchemas) {
  api('/api/attribute-schemas').then(schemas => { attributeSchemas = schemas; }).catch(() => {});
}
