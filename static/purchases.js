'use strict';
// Item detail purchase facts. Amounts come from the API display text, so unknown stays unknown.

function purchaseMoney(amount) {
  if (!amount) return '';
  const reason = !amount.known && amount.unknown_reason ? `（${amount.unknown_reason}）` : '';
  const currency = amount.known && amount.currency ? ' ' + amount.currency : '';
  const source = amount.source === 'manual' ? ' · 人工' : amount.source === 'agent' ? ' · 代理' : amount.source === 'order' ? ' · 订单' : '';
  return `<p class="${amount.known ? '' : 'purchase-unknown'}">${escapeHTML(amount.label)} · ${escapeHTML(amount.scope)}：${escapeHTML(amount.text)}${escapeHTML(currency)}${escapeHTML(source)}${escapeHTML(reason)}</p>`;
}

function purchaseFacts(record) {
  const display = record.display || {};
  const fields = display.fields || {};
  const marked = key => {
    const slot = fields[key];
    if (!slot || slot.value == null || slot.value === '') return '';
    const tag = slot.source === 'manual' ? '人工' : slot.source === 'agent' ? '代理' : '';
    return tag ? `${slot.value}（${tag}）` : String(slot.value);
  };
  const bits = ['platform', 'shop', 'order_number', 'purchased_at', 'line_label', 'sku'].map(marked).filter(Boolean);
  const amounts = Object.values(display.amounts || {}).map(purchaseMoney).join('');
  const payments = (display.payments || []).map(row => purchaseMoney({...row, label: row.label})).join('');
  const note = display.cost_note ? `<p class="purchase-note">${escapeHTML(display.cost_note)}</p>` : '';
  return `<p>${escapeHTML(bits.join(' · ') || '未填写平台或订单号')}</p>${amounts}${payments}${note}`;
}

function renderPurchases(view) {
  const host = $('purchase-result');
  if (!host) return;
  const active = view.records.filter(row => row.active);
  const records = active.map(row => `<div class="purchase-card">${purchaseFacts(row)}<div class="purchase-actions"><button type="button" data-purchase-edit="${escapeHTML(row.id)}">修改</button>${(view.history || []).filter(entry => entry.entity_id === row.id).slice(0, 1).map(entry => `<button type="button" data-purchase-revert="${escapeHTML(row.id)}" data-history="${entry.id}">撤销最近一次</button>`).join('')}</div></div>`).join('') || '<p class="purchase-note">还没有购买记录。可以人工补录，或从下面的候选确认。</p>';
  const links = view.links.map(row => `<div class="purchase-card"><p>${escapeHTML(row.status_label)} · ${escapeHTML(row.line_id)}${row.source_note ? ' · ' + escapeHTML(row.source_note) : ''}</p><p class="purchase-note">${escapeHTML(row.reason)}</p><div class="purchase-actions">${row.status === 'confirmed' ? `<button type="button" data-unlink="${escapeHTML(row.line_id)}" data-version="${row.version}">解绑</button>` : ''}${row.status !== 'rejected' ? `<button type="button" data-reject="${escapeHTML(row.line_id)}" data-version="${row.version}">否定</button>` : ''}</div></div>`).join('');
  const suggestions = view.suggestions.map(row => `<div class="purchase-card"><p>候选 · ${escapeHTML(row.reference_id)}</p><p class="purchase-note">${escapeHTML((row.reasons || []).join('；'))}</p><div class="purchase-actions"><button type="button" data-confirm="${escapeHTML(row.reference_id)}">确认</button><button type="button" data-reject-new="${escapeHTML(row.reference_id)}">否定</button></div></div>`).join('');
  const split = view.split_origin ? `<p class="purchase-note">${escapeHTML(view.split_origin.note)}</p>` : '';
  host.innerHTML = `${split}${records}<h3>关联</h3>${links || '<p class="purchase-note">没有已保存的关联。</p>'}${suggestions ? '<h3>候选</h3>' + suggestions : ''}<div class="purchase-form"><h3>人工补录</h3><label>平台<input id="purchase-platform" maxlength="40" placeholder="例如 jd"></label><label>店铺<input id="purchase-shop" maxlength="150"></label><label>订单号<input id="purchase-order" maxlength="100"></label><label>购买日期<input id="purchase-date" maxlength="40" placeholder="例如 2026-01-02"></label><label>商品条目<input id="purchase-label" maxlength="300"></label><label>SKU<input id="purchase-sku" maxlength="150"></label><label>币种<input id="purchase-currency" maxlength="12" placeholder="CNY"></label><label>订单金额<input id="purchase-order-amount" inputmode="decimal" placeholder="未知"></label><label>商品条目金额<input id="purchase-line-amount" inputmode="decimal" placeholder="未知"></label><label>优惠<input id="purchase-discount" inputmode="decimal" placeholder="未知"></label><label>实际支付<input id="purchase-paid" inputmode="decimal" placeholder="未知"></label><label>E卡<input id="purchase-card" inputmode="decimal" placeholder="未知"></label><label>现金<input id="purchase-cash" inputmode="decimal" placeholder="未知"></label><label>金额未知的原因<input id="purchase-note" maxlength="500"></label><label>修改原因<input id="purchase-reason" maxlength="250" placeholder="补录没有订单的旧物品"></label><div class="purchase-actions"><button type="button" id="purchase-save">保存补录</button></div><p id="purchase-status" class="purchase-note"></p></div>`;
  host.querySelectorAll('[data-confirm]').forEach(button => button.onclick = () => decidePurchase(button.dataset.confirm, 'confirm', 0, 'match'));
  host.querySelectorAll('[data-reject-new]').forEach(button => button.onclick = () => decidePurchase(button.dataset.rejectNew, 'reject', 0, 'match'));
  host.querySelectorAll('[data-reject]').forEach(button => button.onclick = () => decidePurchase(button.dataset.reject, 'reject', Number(button.dataset.version), 'manual'));
  host.querySelectorAll('[data-unlink]').forEach(button => button.onclick = () => decidePurchase(button.dataset.unlink, 'unlink', Number(button.dataset.version), 'manual'));
  host.dataset.editing = '';
  host.dataset.original = '';
  host.querySelectorAll('[data-purchase-edit]').forEach(button => button.onclick = () => {
    const row = active.find(record => record.id === button.dataset.purchaseEdit);
    host.dataset.editing = button.dataset.purchaseEdit;
    host.dataset.original = JSON.stringify(purchaseSnapshot(row));
    fillPurchaseForm(row);
    $('purchase-save').textContent = '保存修改';
    $('purchase-status').textContent = '正在修改已有记录。只保存改过的项；清空已有金额会记为未知。';
  });
  host.querySelectorAll('[data-purchase-revert]').forEach(button => button.onclick = () => revertPurchase(button.dataset.purchaseRevert, Number(button.dataset.history)));
  $('purchase-save').onclick = savePurchase;
}

async function loadPurchases(id) {
  const host = $('purchase-result');
  if (!host) return;
  host.dataset.itemId = id;
  host.textContent = '加载中';
  try {
    renderPurchases(await api('/api/items/' + id + '/purchases'));
  } catch (error) {
    host.textContent = error.message;
  }
}

function purchaseItemId() {
  return $('purchase-result')?.dataset.itemId || $('edit-id').value;
}

function purchaseText(record, key) {
  const slot = record?.display?.fields?.[key];
  return slot && slot.value != null ? String(slot.value) : '';
}

function purchaseAmount(record, key) {
  const slot = record?.display?.amounts?.[key];
  return slot && slot.known && slot.value != null ? String(slot.value) : '';
}

function purchasePayment(record, method) {
  const row = (record?.display?.payments || []).find(item => item.method === method);
  return row && row.known && row.value != null ? String(row.value) : '';
}

function purchaseSnapshot(record) {
  const values = {};
  for (const key of ['platform', 'shop', 'order_number', 'purchased_at', 'line_label', 'sku', 'currency']) values[key] = purchaseText(record, key);
  for (const key of ['order_amount', 'line_amount', 'discount', 'actual_payment']) values[key] = purchaseAmount(record, key);
  values.e_card = purchasePayment(record, 'e_card');
  values.cash = purchasePayment(record, 'cash');
  values.cost_note = record?.display?.cost_note || '';
  return values;
}

function fillPurchaseForm(record) {
  const values = purchaseSnapshot(record);
  const ids = {platform: 'purchase-platform', shop: 'purchase-shop', order_number: 'purchase-order', purchased_at: 'purchase-date', line_label: 'purchase-label', sku: 'purchase-sku', currency: 'purchase-currency', order_amount: 'purchase-order-amount', line_amount: 'purchase-line-amount', discount: 'purchase-discount', actual_payment: 'purchase-paid', e_card: 'purchase-card', cash: 'purchase-cash', cost_note: 'purchase-note'};
  for (const [key, id] of Object.entries(ids)) $(id).value = values[key];
}

function currentPurchaseSnapshot() {
  const read = id => $(id).value.trim();
  return {platform: read('purchase-platform'), shop: read('purchase-shop'), order_number: read('purchase-order'), purchased_at: read('purchase-date'), line_label: read('purchase-label'), sku: read('purchase-sku'), currency: read('purchase-currency'), order_amount: read('purchase-order-amount'), line_amount: read('purchase-line-amount'), discount: read('purchase-discount'), actual_payment: read('purchase-paid'), e_card: read('purchase-card'), cash: read('purchase-cash'), cost_note: read('purchase-note')};
}

function purchaseChanges(current, original) {
  const changes = {};
  for (const key of ['platform', 'shop', 'order_number', 'purchased_at', 'line_label', 'sku', 'currency', 'order_amount', 'line_amount', 'discount', 'actual_payment', 'cost_note']) {
    if (!original || current[key] !== original[key]) changes[key] = current[key] === '' ? null : current[key];
  }
  if (!original) {
    for (const key of Object.keys(changes)) if (changes[key] === null) delete changes[key];
  }
  if (!original || current.e_card !== original.e_card || current.cash !== original.cash) {
    if (current.e_card !== '' || current.cash !== '') {
      changes.payments = [];
      if (current.e_card !== '') changes.payments.push({method: 'e_card', label: 'E卡', value: current.e_card});
      if (current.cash !== '') changes.payments.push({method: 'cash', label: '现金', value: current.cash});
    } else if (original) changes.payments = [];
  }
  return changes;
}

async function savePurchase() {
  const status = $('purchase-status');
  const editing = $('purchase-result').dataset.editing;
  const original = editing && $('purchase-result').dataset.original ? JSON.parse($('purchase-result').dataset.original) : null;
  const changes = purchaseChanges(currentPurchaseSnapshot(), original);
  const reason = $('purchase-reason').value.trim();
  if (!reason) { status.textContent = '请填写修改原因'; return; }
  if (!Object.keys(changes).length) { status.textContent = editing ? '没有需要保存的修改' : '请至少填写一项购买信息'; return; }
  status.textContent = '正在保存…';
  try {
    if (editing) {
      const current = await api('/api/items/' + purchaseItemId() + '/purchases');
      const row = current.records.find(record => record.id === editing);
      if (!row) throw new Error('购买记录不存在');
      await api('/api/items/' + purchaseItemId() + '/purchases/' + editing, {method: 'PUT', body: {version: row.version, changes, reason, operation_id: uid()}});
    } else {
      await api('/api/items/' + purchaseItemId() + '/purchases', {method: 'POST', body: {version: 0, changes, reason, operation_id: uid()}});
    }
    toast('购买信息已保存');
    await loadPurchases(purchaseItemId());
  } catch (error) {
    status.textContent = error.message;
  }
}

async function decidePurchase(lineId, action, version, source) {
  const reason = action === 'confirm' ? '确认订单商品关联' : action === 'reject' ? '否定订单商品关联' : '解绑订单商品关联';
  try {
    await api('/api/items/' + purchaseItemId() + '/purchase-links', {method: 'POST', body: {line_id: lineId, action, version, reason, source, operation_id: uid()}});
    toast('关联已更新');
    await loadPurchases(purchaseItemId());
  } catch (error) {
    toast(error.message);
  }
}

async function revertPurchase(purchaseId, historyId) {
  const view = await api('/api/items/' + purchaseItemId() + '/purchases');
  const row = view.records.find(record => record.id === purchaseId);
  if (!row) return toast('购买记录不存在');
  try {
    await api('/api/items/' + purchaseItemId() + '/purchases/' + purchaseId + '/revert', {method: 'POST', body: {version: row.version, history_id: historyId, reason: '撤销购买信息修改', operation_id: uid()}});
    toast('已撤销');
    await loadPurchases(purchaseItemId());
  } catch (error) {
    toast(error.message);
  }
}
