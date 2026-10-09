'use strict';
let completionTimer, completionRequest = 0;

async function loadCompletion(id) {
  clearTimeout(completionTimer);
  const request = ++completionRequest;
  const box = $('completion-result');
  try {
    const view = await api('/api/items/' + id + '/completion');
    if (request !== completionRequest || editItem?.id !== id || !$('detail-dialog').open) return;
    const evaluation = view.evaluation;
    const pending = ['queued', 'running'].includes(evaluation.status);
    const status = pending ? '照片已保存，正在重新评估…' : evaluation.status === 'failed' ?
      '照片已保存，暂未完成评估。可在 AI 识别建议里重试。' : !evaluation.photos_assessed ?
      '有些照片尚未评估，下面的拍摄角度可供参考。' : '';
    box.innerHTML = (status ? `<p class="small muted" role="status">${escapeHTML(status)}</p>` : '') +
      (view.suggestions.length ? view.suggestions.map((s, n) =>
        `<button type="button" class="completion-suggestion secondary" data-completion="${n}"><strong>${escapeHTML(s.title)}</strong><span>${escapeHTML(s.tip)}</span></button>`
      ).join('') : '<p class="small muted">暂时没有补全建议。</p>');
    box.querySelectorAll('[data-completion]').forEach(button => {
      button.onclick = () => focusCompletion(view.suggestions[Number(button.dataset.completion)]);
    });
    if (pending) completionTimer = setTimeout(() => loadCompletion(id), 2000);
  } catch (error) {
    if (request === completionRequest && editItem?.id === id) box.textContent = error.message;
  }
}

function focusCompletion(suggestion) {
  if (!$('edit-reason').value) $('edit-reason').value = '按补全建议补充物品信息';
  if (suggestion.kind === 'photo') {
    toast(suggestion.tip + ' 补拍后请保存修改。');
    $('edit-camera-input').click();
    return;
  }
  const target = suggestion.kind === 'attribute' ?
    $('attribute-result').querySelector(`[data-attribute-key="${CSS.escape(suggestion.target.parameter)}"]`) :
    $('edit-' + suggestion.target.field);
  if (target) {
    target.classList.remove('hidden');
    target.scrollIntoView({block: 'center', behavior: 'smooth'});
    target.focus();
  } else toast('表单正在加载，请稍后再试。');
}

$('detail-dialog').addEventListener('close', () => {
  clearTimeout(completionTimer);
  completionRequest++;
});
