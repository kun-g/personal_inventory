'use strict';

let bookLookup = null;
let bookRequest = 0;
let bookApplyRetry = null;

function resetBookLookup() {
  bookRequest++;
  bookLookup = null;
  bookApplyRetry = null;
  $('book-panel').classList.toggle('hidden', editItem?.category !== '书籍与资料/书籍');
  $('book-controls').classList.add('hidden');
  $('book-isbn').value = '';
  $('book-result').textContent = '';
  $('book-query').disabled = false;
}

async function lookupBook() {
  if (!editItem || $('edit-category').value !== '书籍与资料/书籍') {
    toast('请先保存书籍分类，再查询');
    return;
  }
  if (editPhotosDirty) {
    toast('请先保存照片变更，再查询');
    return;
  }
  const itemId = editItem.id;
  const request = ++bookRequest;
  bookLookup = null;
  bookApplyRetry = null;
  $('book-query').disabled = true;
  $('book-result').textContent = '正在查书；书目未收录时会识别已保存的照片…';
  try {
    const result = await api('/api/items/' + itemId + '/book-lookup', {
      method: 'POST', body: {isbn: $('book-isbn').value},
    });
    if (request !== bookRequest || editItem?.id !== itemId || !$('detail-dialog').open) return;
    bookLookup = result;
    renderBookLookup();
  } catch (error) {
    if (request === bookRequest) $('book-result').textContent = error.message;
  } finally {
    if (request === bookRequest) $('book-query').disabled = false;
  }
}

function renderBookLookup() {
  const schema = attributeSchemas?.schemas?.['书籍与资料/书籍'];
  const attempts = bookLookup.attempts.map(attempt =>
    `<p class="small muted">${escapeHTML(attempt.provider)}：${escapeHTML(InventoryModel.error(attempt, attempt.message))}</p>`).join('');
  const cards = bookLookup.candidates.map((candidate, index) => {
    const facts = Object.entries(candidate.document.parameters).map(([key, fact]) => {
      const previous = bookLookup.current_parameters?.[key];
      const conflict = (candidate.conflicts || []).includes(key);
      const sourceLabel = value => value.source === 'user' || value.confidence === 'confirmed' ? '已确认' :
        value.source === 'datasheet' ? '书目资料 · 待核对' : value.source === 'photo' ? '照片原文 · 待核对' : '输入号码 · 待核对';
      const old = previous ? `<p class="small muted">现有：${escapeHTML(previous.value)}（${escapeHTML(sourceLabel(previous))}，来源 ${escapeHTML(previous.source)}）</p>` : '';
      const label = conflict ? '覆盖已确认的' : '';
      return `<div${conflict ? ' data-book-conflict="' + escapeHTML(key) + '"' : ''}>${old}<label class="check-line"><input type="checkbox" data-book-field="${escapeHTML(key)}"${conflict ? '' : ' checked'}> ${label}${escapeHTML(schema?.parameters?.[key]?.label || key)}：${escapeHTML(fact.value)} <span class="small muted">${escapeHTML(sourceLabel(fact))}</span></label>${conflict ? '<p class="small">候选与已确认的值冲突，勾选才会覆盖。</p>' : ''}</div>`;
    }).join('');
    const source = candidate.source_url ? `<a href="${escapeHTML(candidate.source_url)}" target="_blank" rel="noopener noreferrer">查看书目来源</a>` : '';
    const cover = candidate.cover_url ? `<a href="${escapeHTML(candidate.cover_url)}" target="_blank" rel="noopener noreferrer">查看参考封面（非实拍）</a>` : '';
    return `<div class="panel soft" data-book-candidate="${index}"><h4>${escapeHTML(candidate.provider)}</h4>${facts}${source} ${cover}<p class="small muted">${candidate.warnings.map(escapeHTML).join('；')}</p><button type="button" class="secondary" data-book-apply="${index}">确认并写入所选属性</button></div>`;
  }).join('');
  $('book-result').innerHTML = `<p>${escapeHTML(bookLookup.message)}</p>${attempts}${cards}<p id="book-save-status" role="status"></p>`;
}

async function applyBookCandidate(index) {
  if (!bookLookup || !editItem) return;
  const request = bookRequest;
  const itemId = editItem.id;
  const card = $('book-result').querySelector(`[data-book-candidate="${index}"]`);
  const fields = [...card.querySelectorAll('[data-book-field]:checked')].map(input => input.dataset.bookField);
  const overwrite_fields = fields.filter(key => (bookLookup.candidates[index].conflicts || []).includes(key));
  const payload = {lookup_id: bookLookup.id, candidate_index: index, fields, overwrite_fields,
    reason: '书籍条码补全：ISBN ' + bookLookup.isbn};
  const signature = JSON.stringify(payload);
  if (bookApplyRetry?.signature !== signature) bookApplyRetry = {signature, operation_id: uid()};
  const buttons = [...$('book-result').querySelectorAll('[data-book-apply]')];
  buttons.forEach(button => { button.disabled = true; });
  $('book-save-status').textContent = '正在保存…';
  try {
    await api('/api/items/' + itemId + '/book-lookup/apply', {
      method: 'POST', body: {...payload, operation_id: bookApplyRetry.operation_id},
    });
    if (request !== bookRequest || editItem?.id !== itemId || !$('detail-dialog').open) return;
    bookLookup = null;
    $('book-result').textContent = '书籍属性已保存';
    await loadAttributes(itemId);
  } catch (error) {
    if (request === bookRequest) {
      $('book-save-status').textContent = error.message;
      buttons.forEach(button => { button.disabled = false; });
    }
  }
}

$('book-toggle').addEventListener('click', () => {
  $('book-controls').classList.toggle('hidden');
  if (!$('book-controls').classList.contains('hidden')) {
    $('book-isbn').value ||= attributeView?.document?.parameters?.isbn?.value || '';
    $('book-isbn').focus();
  }
});
$('book-query').addEventListener('click', lookupBook);
$('book-result').addEventListener('click', event => {
  const button = event.target.closest('[data-book-apply]');
  if (button) applyBookCandidate(Number(button.dataset.bookApply));
});
