'use strict';
// Digital holdings page: totals, charges ahead, risks, every holding, detail editing and quick create.
// Rules live on the server (inventory/digital); this file only shows them and sends writes.
const DL = DigitalLogic;
let digitalData = null, digitalRequest = 0, digitalEntryRequest = 0, digitalDetail = null, digitalRevealed = null, digitalBusy = false;
// Bumped when a detail opens or closes, so a late answer cannot land on another holding.
let digitalSession = 0;
// Each reveal request gets a number; hiding, reopening or re-rendering after a write voids it.
let digitalRevealRequest = 0, digitalRevealing = false;
function resetDigitalReveal() {
 digitalRevealRequest++;
 digitalRevealing = false;
 digitalRevealed = null;
}
const digitalOperations = new Map();

// The same request retried after a dropped connection reuses its operation id, so it is applied once.
function digitalOperation(scope, body) {
 const key = JSON.stringify(body), last = digitalOperations.get(scope);
 if (last?.key === key) return last.id;
 const id = uid();
 digitalOperations.set(scope, {key, id});
 return id;
}
// Call sites keep literal paths and methods so tests/contract can check them against OpenAPI.
async function digitalWrite(scope, body, send) {
 const operation_id = digitalOperation(scope, body);
 try {
  const result = await send({...body, operation_id});
  digitalOperations.delete(scope);
  return result;
 } catch (error) {
  if (error.status) digitalOperations.delete(scope);  // A definite answer: the next attempt is a new operation.
  throw error;
 }
}
const digitalHolding = id => api(`/api/digital/holdings/${encodeURIComponent(id)}`);
const digitalOptions = (table, selected, allowed = Object.keys(table)) =>
 allowed.map(code => `<option value="${escapeHTML(code)}"${code === selected ? ' selected' : ''}>${escapeHTML(table[code])}</option>`).join('');

async function loadDigital() {
 const request = ++digitalRequest, entry = ++digitalEntryRequest;
 if (!digitalData) $('digital-status').textContent = '正在读取…';
 try {
  const [summary, upcoming, risks, list] = await Promise.all([api('/api/digital/summary'), api('/api/digital/upcoming'),
   api('/api/digital/risks'), api('/api/digital/holdings')]);
  if (request !== digitalRequest) return;
  digitalData = {summary, upcoming, risks, holdings:list.holdings};
  $('digital-status').textContent = '';
  renderDigital();
  if (entry === digitalEntryRequest) renderDigitalEntry(summary, risks);
 } catch (error) {
  if (request === digitalRequest) $('digital-status').textContent = error.message;
 }
}

// The entry card on the inventory page: monthly total and risk count, refreshed whenever that page opens.
// loadDigital counts as a card request too, so whichever request started last fills the card.
async function loadDigitalEntry() {
 const request = ++digitalEntryRequest;
 try {
  const [summary, risks] = await Promise.all([api('/api/digital/summary'), api('/api/digital/risks')]);
  if (request === digitalEntryRequest) renderDigitalEntry(summary, risks);
 } catch { /* The card still opens the page; its numbers wait for the next visit. */ }
}
function renderDigitalEntry(summary, risks) {
 const base = summary.base_currency, count = risks.items.length;
 $('digital-entry-total').textContent = `每月 ${DL.money(summary.monthly_total, base, base)}`;
 $('digital-entry-risks').textContent = count ? `${count} 条风险` : '暂无风险';
 $('digital-entry-risks').dataset.state = count ? 'warn' : '';
 $('digital-entry-meta').textContent = ` · ${summary.counts.active} 条在扣`;
}

function renderDigital() {
 const {summary, upcoming, risks, holdings} = digitalData;
 const base = summary.base_currency, today = summary.as_of, cny = value => DL.money(value, base, base);
 $('digital-currencies').innerHTML = Object.keys(summary.rates).map(code => `<option value="${escapeHTML(code)}">`).join('');
 const card = (label, value, note, extra = '') => `<div class="digital-total${extra}"><span>${escapeHTML(label)}</span><strong>${escapeHTML(value)}</strong><small>${escapeHTML(note)}</small></div>`;
 $('digital-totals').innerHTML =
  card('每月合计', cny(summary.monthly_total), `${summary.counts.active} 条在扣`, ' digital-total-main') +
  card('个人在用', cny(summary.by_used_by.personal), '每月') +
  card('公司在用', cny(summary.by_used_by.company), '每月') +
  card('待报销', cny(summary.reimbursable.monthly_total), `${summary.reimbursable.holdings.length} 条公司在用、个人付`) +
  card('AI 占比', DL.share(summary.ai_subtotal, summary.monthly_total), `AI ${cny(summary.ai_subtotal)} / 月`) +
  `<p class="digital-approx"><span class="digital-tag">粗算</span>${escapeHTML(summary.note.replace(/^粗算[：:]\s*/, ''))}` +
  (summary.unpriced.length ? `另有 ${summary.unpriced.length} 条在扣但金额未知或没有汇率，未计入。` : '') + '</p>';

 $('digital-upcoming-title').textContent = `未来 ${upcoming.days} 天要扣`;
 $('digital-upcoming-total').textContent = upcoming.charges.length ? `约 ${cny(upcoming.base_total)}` : '';
 $('digital-upcoming').innerHTML = (upcoming.charges.map(row => {
  const equivalent = row.currency !== base && row.base_amount ? `<small>≈ ${escapeHTML(cny(row.base_amount))}</small>` : '';
  return `<button type="button" class="digital-line" data-digital="${escapeHTML(row.holding.id)}"><span class="digital-date"><b>${escapeHTML(DL.shortDate(row.date, today))}</b><small>${escapeHTML(DL.relativeDays(row.date, today))}</small></span><span class="digital-line-main"><strong>${escapeHTML(row.holding.name)}</strong><small>${escapeHTML([DL.cycleText(row.holding), row.channel].filter(Boolean).join(' · '))}</small></span><span class="digital-line-amount">${escapeHTML(DL.money(row.amount, row.currency, base))}${equivalent}${row.inferred ? '<span class="digital-inferred">推算</span>' : ''}</span></button>`;
 }).join('') || `<p class="digital-empty">${upcoming.days} 天内没有要扣的钱</p>`) + digitalUndated(upcoming, base);

 $('digital-risks-count').textContent = risks.items.length ? `${risks.items.length} 条` : '';
 $('digital-risks').innerHTML = risks.items.map(row => {
  const accounts = row.bound_accounts?.length ? `<small class="digital-accounts">待换绑：${escapeHTML(row.bound_accounts.join('、'))}</small>` : '';
  return `<button type="button" class="digital-risk" data-digital="${escapeHTML(row.holding.id)}" data-risk="${escapeHTML(row.type)}"><span class="digital-risk-label">${escapeHTML(row.label)}</span><strong>${escapeHTML(row.holding.name)}</strong><small>${escapeHTML(row.reason)}</small>${accounts}</button>`;
 }).join('') || '<p class="digital-empty">暂时没有风险</p>';

 const monthlyBase = Object.fromEntries(summary.holdings.map(row => [row.id, row.monthly_base]));
 $('digital-all-count').textContent = `${holdings.length} 条`;
 $('digital-groups').innerHTML = DL.grouped(holdings).map(section => {
  const subtotal = Number(summary.by_group[section.group]) > 0 ? `${cny(summary.by_group[section.group])} / 月` : '';
  return `<section class="digital-group" aria-label="${escapeHTML(section.label)}"><h3>${escapeHTML(section.label)}<span>${escapeHTML(subtotal)}</span></h3>${section.holdings.map(h => digitalRow(h, base, today, monthlyBase[h.id])).join('')}</section>`;
 }).join('') || '<p class="digital-empty">还没有记录。点「新建」记下第一条。</p>';
 document.querySelectorAll('#view-digital [data-digital]').forEach(button => button.onclick = () => openDigital(button.dataset.digital));
 document.querySelectorAll('#view-digital [data-digital-date]').forEach(button =>
  button.onclick = () => openDigital(button.dataset.digitalDate, 'next_charge_on'));
}

// Active holdings without a charge day never show up ahead; say how many and lead to each one's date.
function digitalUndated(upcoming, base) {
 const rows = upcoming.undated;
 if (!rows.length) return '';
 const cny = value => DL.money(value, base, base);
 const total = Number(upcoming.undated_monthly_total) > 0 ? `，每月约 ${cny(upcoming.undated_monthly_total)} 没算进来` : '';
 return `<details class="digital-undated"><summary>另有 ${rows.length} 条在扣的条目不知道扣费日${escapeHTML(total)}</summary>${rows.map(row => {
  const monthly = row.monthly_amount !== null ? `${DL.money(row.monthly_amount, row.currency, base)} / 月` : '金额未知';
  const equivalent = row.currency !== base && row.monthly_base ? ` ≈ ${cny(row.monthly_base)}` : '';
  return `<button type="button" class="digital-undated-line" data-digital-date="${escapeHTML(row.id)}"><span class="digital-line-main"><strong>${escapeHTML(row.name)}</strong><small>${escapeHTML(`${DL.cycleText(row)} · ${monthly}${equivalent}`)}</small></span><span class="digital-undated-action">补扣费日</span></button>`;
 }).join('')}</details>`;
}

function digitalRow(h, base, today, monthlyBase) {
 const monthly = h.monthly_amount !== null ? `${DL.money(h.monthly_amount, h.currency, base)} / 月` : (h.monthly_note || '金额未知');
 const equivalent = h.currency !== base && monthlyBase ? `<small>≈ ${escapeHTML(DL.money(monthlyBase, base, base))}</small>` : '';
 const next = DL.nextCharge(h);
 const when = h.status === 'cancelled' && h.ends_on ? `用到 ${DL.shortDate(h.ends_on, today)}`
  : next.date ? `下次 ${DL.shortDate(next.date, today)}` : '下次 —';
 const sub = [h.labels.kind, DL.cycleText(h), DL.phoneText(h.phone)].filter(Boolean).join(' · ');
 return `<button type="button" class="digital-row" data-digital="${escapeHTML(h.id)}"><strong class="digital-row-name">${escapeHTML(h.name)}</strong><span class="digital-row-money">${escapeHTML(monthly)}${equivalent}</span><small class="digital-row-sub">${escapeHTML(sub)}</small><span class="digital-row-meta"><span class="digital-status" data-status="${escapeHTML(h.status)}">${escapeHTML(h.labels.status)}</span><small>${escapeHTML(when)}${next.inferred && h.status !== 'cancelled' ? '<span class="digital-inferred">推算</span>' : ''}</small></span></button>`;
}

// focus names an edit form field to go straight to, e.g. the charge day a holding is missing.
async function openDigital(id, focus = '') {
 const session = ++digitalSession;
 try {
  const holding = await digitalHolding(id);
  if (session !== digitalSession) return;
  digitalDetail = holding; resetDigitalReveal();
  $('digital-detail-status').textContent = '';
  renderDigitalDetail();
  if (!$('digital-dialog').open) $('digital-dialog').showModal();
  const input = focus && $('digital-edit-form').elements[focus];
  if (input) { input.scrollIntoView({block:'center'}); input.focus({preventScroll:true}); }
 } catch (error) { toast(error.message); }
}

function renderDigitalDetail() {
 const h = digitalDetail, today = digitalData?.summary.as_of, base = digitalData?.summary.base_currency || 'CNY';
 const next = DL.nextCharge(h);
 $('digital-detail-title').textContent = h.name;
 const fact = (label, value) => `<div><dt>${escapeHTML(label)}</dt><dd>${value}</dd></div>`;
 const amount = h.amount !== null ? `${DL.money(h.amount, h.currency, base)} · ${DL.cycleText(h)}` : `金额未知 · ${DL.cycleText(h)}`;
 const monthly = h.monthly_amount !== null ? `${DL.money(h.monthly_amount, h.currency, base)} / 月` : (h.monthly_note || '—');
 const phone = !h.phone ? '' : h.phone.number === null ? '<div class="digital-phone digital-phone-missing"><span>号码待补：在下面「完整号码」里填上</span></div>'
  : `<div class="digital-phone"><span id="digital-number" class="serial-display">${escapeHTML(digitalRevealed || h.phone.number)}</span><button id="digital-reveal" class="secondary" type="button">${digitalRevealed || digitalRevealing ? '隐藏号码' : '显示号码'}</button></div>`;
 const canCancel = ['active', 'failed'].includes(h.status);
 $('digital-detail-top').innerHTML = `<div class="digital-detail-head"><p class="digital-detail-money"><b>${escapeHTML(monthly)}</b><span class="digital-status" data-status="${escapeHTML(h.status)}">${escapeHTML(h.labels.status)}</span></p><dl class="digital-facts">` +
  fact('每期', escapeHTML(amount)) +
  fact('下次扣费', `${escapeHTML(next.date || '—')}${next.inferred ? '<span class="digital-inferred">推算</span>' : ''}`) +
  fact('锚定日', `${escapeHTML(h.cycle_anchor_on || '—')} <small>只读</small>`) +
  (h.ends_on ? fact(h.status === 'cancelled' ? '能用到' : '到期日', escapeHTML(h.ends_on)) : '') +
  fact('谁在用 / 谁付', escapeHTML(`${h.labels.used_by} / ${h.labels.paid_by}`) + (h.reimbursable ? '<span class="digital-tag">待报销</span>' : '')) +
  fact('断了会怎样', escapeHTML(h.labels.impact)) +
  (h.item ? fact('关联实物', escapeHTML(h.item.name)) : '') +
  `</dl>${phone}</div>` +
  `<div class="digital-actions">${canCancel ? '<button id="digital-cancel-open" class="secondary" type="button">取消订阅</button>' : ''}<button id="digital-charge-open" class="secondary" type="button">记一笔扣费</button></div>` +
  `<form id="digital-cancel-form" class="digital-inline hidden"><label>能用到哪天<input id="digital-cancel-until" type="date" required value="${escapeHTML(DL.cancelUntil(h, today || ''))}"></label><p class="small muted">只改状态，记录和扣费历史都保留。</p><div class="digital-inline-actions"><button class="text-button" type="button" data-close-inline>不取消</button><button class="primary" type="submit">确认取消</button></div></form>` +
  `<form id="digital-charge-form" class="digital-inline hidden"><div class="form-grid digital-charge-grid"><label>扣费日<input id="digital-charge-date" type="date" required value="${escapeHTML(today || '')}"></label><label>金额<input id="digital-charge-amount" inputmode="decimal" required value="${escapeHTML(h.amount ?? '')}"></label><label>币种<input id="digital-charge-currency" maxlength="3" list="digital-currencies" value="${escapeHTML(h.currency)}"></label></div><label>来源 <span class="optional">可选</span><input id="digital-charge-source" maxlength="200" placeholder="例如：收据文件名"></label><div class="digital-inline-actions"><button class="text-button" type="button" data-close-inline>收起</button><button class="primary" type="submit">记下这笔</button></div></form>` +
  digitalRebind(h);
 $('digital-edit-wrap').innerHTML = digitalEditForm(h, next);
 // The full number only ever goes into the live value, never into an HTML attribute.
 if (digitalRevealed) $('digital-edit-form').elements.number.value = digitalRevealed;
 $('digital-detail-bottom').innerHTML = digitalCharges(h);
 bindDigitalDetail();
}

function digitalRebind(h) {
 if (!h.phone || h.status !== 'reclaimed') return '';
 const accounts = h.phone.bound_accounts;
 if (!accounts.length) return '<section class="digital-rebind"><h3>换绑待办</h3><p class="small muted">绑定账号都已换绑，风险清单不再提醒。</p></section>';
 return `<section class="digital-rebind"><h3>换绑待办 <span class="optional">勾掉已经换绑的账号</span></h3>${accounts.map((account, index) =>
  `<label class="digital-check"><input type="checkbox" data-rebind="${index}"><span>${escapeHTML(account)}</span></label>`).join('')}<button id="digital-rebind-save" class="primary full" type="button" disabled>保存已换绑</button></section>`;
}

function digitalEditForm(h, next) {
 const C = DL.CHOICES, phone = h.phone;
 const value = v => escapeHTML(v ?? '');
 const itemOptions = [`<option value="">不关联</option>`, ...items.map(item => `<option value="${escapeHTML(item.id)}"${item.id === h.item_id ? ' selected' : ''}>${escapeHTML(item.name)}</option>`)];
 if (h.item_id && !items.some(item => item.id === h.item_id)) itemOptions.push(`<option value="${escapeHTML(h.item_id)}" selected>${escapeHTML(h.item?.name || h.item_id)}</option>`);
 // Same rule as the server's undated list: active, fixed cycle, no date at all, not a manual top-up phone.
 const undated = !next.date && !h.cycle_anchor_on && h.status === 'active' && h.phone?.payment !== 'manual' &&
  ['monthly', 'quarterly', 'yearly', 'multi_year'].includes(h.cycle);
 const inferred = undated ? '还不知道扣费日：填最近扣费日或下次扣费日，以后按周期推算。'
  : next.inferred ? `留空时按周期推算，目前推算为 ${next.date}；推算值不会写回。` : '留空时按周期推算；推算值不会写回。';
 const evidence = h.evidence.map(digitalEvidenceRow).join('');
 return `<form id="digital-edit-form" class="digital-form" novalidate><h3>全部字段</h3>
<label>名称<input name="name" maxlength="120" required value="${value(h.name)}"></label>
<div class="form-grid two"><label>类型<select name="kind">${digitalOptions(C.kind, h.kind)}</select></label><label>分组<select name="group">${digitalOptions(C.group, h.group)}</select></label></div>
<div class="form-grid two"><label>每期金额<input name="amount" inputmode="decimal" placeholder="未知" value="${value(h.amount)}"></label><label>币种<input name="currency" maxlength="3" list="digital-currencies" value="${value(h.currency)}"></label></div>
<div class="form-grid two"><label>周期<select name="cycle">${digitalOptions(DL.CYCLE_TEXT, h.cycle)}</select></label><label>数量<input name="quantity" type="number" min="1" step="1" inputmode="numeric" value="${value(h.quantity)}"></label></div>
<label data-digital-years class="${h.cycle === 'multi_year' ? '' : 'hidden'}">几年一付<input name="cycle_years" type="number" min="2" max="20" step="1" value="${value(h.cycle_years ?? 2)}"></label>
<div class="form-grid two"><label>最近扣费日<input name="last_charged_on" type="date" value="${value(h.last_charged_on)}"></label><label>下次扣费日<input name="next_charge_on" type="date" value="${value(h.next_charge_on)}"></label></div>
<p class="small muted digital-hint">${escapeHTML(inferred)}锚定日 ${escapeHTML(h.cycle_anchor_on || '—')}，只读。</p>
<div class="form-grid two"><label>状态<select name="status">${digitalOptions(C.status, h.status, DL.statusOptions(h.kind))}</select></label><label>截止 / 到期日<input name="ends_on" type="date" value="${value(h.ends_on)}"></label></div>
<div class="form-grid two"><label>谁在用<select name="used_by">${digitalOptions(C.used_by, h.used_by)}</select></label><label>谁付钱<select name="paid_by">${digitalOptions(C.paid_by, h.paid_by)}</select></label></div>
<div class="form-grid two"><label>断了会怎样<select name="impact">${digitalOptions(C.impact, h.impact)}</select></label><label>扣费渠道<input name="channel" maxlength="60" placeholder="卡尾号、Apple、支付宝…" value="${value(h.channel)}"></label></div>
<label>关联实物<select name="item_id">${itemOptions.join('')}</select></label>
<fieldset data-digital-phone class="digital-fieldset${h.kind === 'phone' ? '' : ' hidden'}"><legend>号码</legend>
<label>完整号码<input name="number" inputmode="tel" autocomplete="off" placeholder="${escapeHTML(phone?.number ? phone.number + '（不改就留空）' : '+86 开头的国际格式，可以以后补')}"></label>
<div class="form-grid two"><label>运营商<input name="carrier" maxlength="40" value="${value(phone?.carrier)}"></label><label>用途<input name="purpose" maxlength="120" value="${value(phone?.purpose)}"></label></div>
<div class="form-grid two"><label>缴费方式<select name="payment">${digitalOptions(C.payment, phone?.payment || 'auto')}</select></label><label>最近充值日<input name="last_topup_on" type="date" value="${value(phone?.last_topup_on)}"></label></div>
<label>绑定账号 <span class="optional">一行一个</span><textarea name="bound_accounts" maxlength="3100">${value((phone?.bound_accounts || []).join('\n'))}</textarea></label></fieldset>
<label>备注<textarea name="notes" maxlength="2000">${value(h.notes)}</textarea></label>
<fieldset class="digital-fieldset"><legend>证据 <span class="optional">来源文件、邮件日期、发件人</span></legend><div id="digital-evidence">${evidence}</div><button id="digital-evidence-add" class="text-button" type="button">＋ 添加一条证据</button></fieldset>
<div id="digital-conflict" class="panel soft hidden"><p>这条记录已被其他操作更新。可以载入最新版本，并保留这次修改后再保存。</p><button id="digital-rebase" class="secondary" type="button">载入最新并保留我的修改</button></div>
<div class="digital-save-bar"><p id="digital-edit-status" role="status" aria-live="polite">没有改动</p><button id="digital-save" class="primary" type="submit">保存</button></div>
</form>`;
}

function digitalEvidenceRow(row = {}) {
 const value = v => escapeHTML(v ?? '');
 return `<div class="digital-evidence-row"><label>来源文件<input data-evidence="file" maxlength="300" value="${value(row.file)}"></label><label>邮件日期<input data-evidence="email_date" type="date" value="${value(row.email_date)}"></label><label>发件人<input data-evidence="sender" maxlength="200" value="${value(row.sender)}"></label><button class="text-button" type="button" data-evidence-remove>删除</button></div>`;
}

function digitalCharges(h) {
 const base = digitalData?.summary.base_currency || 'CNY';
 const months = h.monthly_charges.map(month => `<li><span>${escapeHTML(month.month)}</span><span>${escapeHTML(Object.entries(month.totals).map(([code, total]) => DL.money(total, code, base)).join(' + '))}</span><small>${month.count} 笔</small></li>`).join('');
 const rows = h.charges.map(charge => `<li><span>${escapeHTML(charge.charged_on)}</span><span>${escapeHTML(DL.money(charge.amount, charge.currency, base))}</span><small>${escapeHTML(charge.source || '')}</small></li>`).join('');
 return `<details class="digital-charges"${h.charges.length ? ' open' : ''}><summary>扣费记录（${h.charges.length}）</summary>${h.charges.length ? `<h4>按月合计</h4><ul>${months}</ul><h4>每一笔</h4><ul>${rows}</ul>` : '<p class="small muted">还没有扣费记录。</p>'}</details>`;
}

function readDigitalForm() {
 const form = $('digital-edit-form'), data = {};
 for (const element of form.elements) if (element.name) data[element.name] = element.value;
 data.evidence = [...form.querySelectorAll('.digital-evidence-row')].map(row =>
  Object.fromEntries([...row.querySelectorAll('[data-evidence]')].map(input => [input.dataset.evidence, input.value])));
 data.hasPhone = !!digitalDetail.phone;
 return data;
}
const digitalPlan = () => DL.planSave(digitalDetail, readDigitalForm(), {revealedNumber:digitalRevealed});
function digitalDirty() {
 if (!$('digital-edit-form')) return false;
 const plan = digitalPlan();
 return Object.keys(plan.changes).length > 0 || !!plan.status;
}
function setDigitalEditStatus(message, state = '') {
 const status = $('digital-edit-status');
 if (!status) return;
 status.textContent = message;
 status.dataset.state = state;
}
function refreshDigitalEditStatus() {
 // Phone-only statuses follow the kind select, so a phone turned into a subscription is not rejected.
 const select = $('digital-edit-form').elements.status, allowed = DL.statusOptions(select.form.elements.kind.value);
 if ([...select.options].map(option => option.value).join() !== allowed.join()) {
  const current = select.value;
  select.innerHTML = digitalOptions(DL.CHOICES.status, allowed.includes(current) ? current : 'active', allowed);
 }
 const form = readDigitalForm();
 $('digital-edit-form').querySelector('[data-digital-years]').classList.toggle('hidden', form.cycle !== 'multi_year');
 $('digital-edit-form').querySelector('[data-digital-phone]').classList.toggle('hidden', form.kind !== 'phone');
 const plan = DL.planSave(digitalDetail, form, {revealedNumber:digitalRevealed});
 const count = Object.keys(plan.changes).length + (plan.status ? 1 : 0);
 setDigitalEditStatus(count ? `改了 ${count} 项，未保存` : '没有改动');
}

function bindDigitalDetail() {
 const top = $('digital-detail-top');
 top.querySelectorAll('[data-close-inline]').forEach(button => button.onclick = () => button.closest('form').classList.add('hidden'));
 const toggle = id => { for (const form of ['digital-cancel-form', 'digital-charge-form']) $(form).classList.toggle('hidden', form !== id || !$(form).classList.contains('hidden')); };
 if ($('digital-cancel-open')) $('digital-cancel-open').onclick = () => toggle('digital-cancel-form');
 $('digital-charge-open').onclick = () => toggle('digital-charge-form');
 $('digital-cancel-form').onsubmit = cancelDigital;
 $('digital-charge-form').onsubmit = recordDigitalCharge;
 if ($('digital-reveal')) $('digital-reveal').onclick = toggleDigitalNumber;
 top.querySelectorAll('[data-rebind]').forEach(box => box.onchange = () => {
  $('digital-rebind-save').disabled = !top.querySelector('[data-rebind]:checked');
 });
 if ($('digital-rebind-save')) $('digital-rebind-save').onclick = saveDigitalRebind;
 const form = $('digital-edit-form');
 form.addEventListener('input', refreshDigitalEditStatus);
 form.addEventListener('change', refreshDigitalEditStatus);
 form.onsubmit = saveDigitalEdit;
 form.addEventListener('click', event => {
  const remove = event.target.closest('[data-evidence-remove]');
  if (remove) { remove.closest('.digital-evidence-row').remove(); refreshDigitalEditStatus(); }
 });
 $('digital-evidence-add').onclick = () => { $('digital-evidence').insertAdjacentHTML('beforeend', digitalEvidenceRow()); };
 $('digital-rebase').onclick = rebaseDigital;
}

// Quick actions re-render the form, so they wait until edits in the form are saved.
function digitalBlocked() {
 if (digitalBusy) return true;
 if (digitalDirty()) { $('digital-detail-status').textContent = '下面的表单还有未保存的修改，先保存再做这一步。'; return true; }
 return false;
}
async function afterDigitalWrite(message) {
 toast(message);
 resetDigitalReveal();
 const fresh = await digitalHolding(digitalDetail.id);
 digitalDetail = fresh;
 renderDigitalDetail();
 $('digital-detail-status').textContent = '';
 loadDigital();
}
async function runDigital(button, action) {
 if (digitalBlocked()) return;
 digitalBusy = true;
 if (button) button.disabled = true;
 try { await action(); }
 catch (error) {
  let message = error.message;
  if (error.code === 'version_conflict') {
   // The form has no unsaved edits here, so showing the latest version loses nothing.
   try { digitalDetail = await digitalHolding(digitalDetail.id); renderDigitalDetail(); message = '这条记录刚被更新，已载入最新版本，请再操作一次。'; }
   catch { /* Keep the server's message. */ }
  }
  $('digital-detail-status').textContent = message;
 }
 finally { digitalBusy = false; if (button?.isConnected) button.disabled = false; }
}

function cancelDigital(event) {
 event.preventDefault();
 const until = $('digital-cancel-until').value;
 if (!until) { $('digital-detail-status').textContent = '请填写能用到哪天'; return; }
 const h = digitalDetail;
 runDigital(event.submitter, async () => {
  await digitalWrite(`status:${h.id}`, {version:h.version, status:'cancelled', ends_on:until, reason:`取消订阅，用到 ${until}`},
   payload => api(`/api/digital/holdings/${encodeURIComponent(h.id)}/status`, {method:'POST', body:payload}));
  await afterDigitalWrite(`已取消，能用到 ${until}`);
 });
}

function recordDigitalCharge(event) {
 event.preventDefault();
 const h = digitalDetail, body = {charged_on:$('digital-charge-date').value, amount:$('digital-charge-amount').value.trim(),
  currency:$('digital-charge-currency').value.trim().toUpperCase() || h.currency, reason:'记一笔扣费'};
 const source = $('digital-charge-source').value.trim();
 if (source) body.source = source;
 if (!body.charged_on || !body.amount) { $('digital-detail-status').textContent = '请填写扣费日和金额'; return; }
 runDigital(event.submitter, async () => {
  await digitalWrite(`charge:${h.id}`, body,
   payload => api(`/api/digital/holdings/${encodeURIComponent(h.id)}/charges`, {method:'POST', body:payload}));
  await afterDigitalWrite(`已记下 ${body.charged_on} 的扣费`);
 });
}

function saveDigitalRebind(event) {
 const h = digitalDetail, boxes = [...$('digital-detail-top').querySelectorAll('[data-rebind]')];
 const done = boxes.filter(box => box.checked).map(box => h.phone.bound_accounts[Number(box.dataset.rebind)]);
 const remaining = boxes.filter(box => !box.checked).map(box => h.phone.bound_accounts[Number(box.dataset.rebind)]);
 if (!done.length) return;
 runDigital(event.currentTarget, async () => {
  await digitalWrite(`edit:${h.id}`, {version:h.version, reason:DL.rebindReason(done), changes:{phone:{bound_accounts:remaining}}},
   payload => api(`/api/digital/holdings/${encodeURIComponent(h.id)}`, {method:'PUT', body:payload}));
  await afterDigitalWrite(`已换绑：${done.join('、')}`);
 });
}

function clearDigitalNumberInput() {
 const input = $('digital-edit-form')?.elements.number;
 if (!input) return '';
 const typed = input.value.trim();
 input.value = '';
 input.removeAttribute('value');
 return typed;
}
function showDigitalNumber() {
 $('digital-number').textContent = digitalRevealed || digitalDetail.phone.number;
 $('digital-reveal').textContent = digitalRevealed || digitalRevealing ? '隐藏号码' : '显示号码';
 refreshDigitalEditStatus();
}
// The button toggles what the user wants: a click while a reveal is on its way hides and cancels it.
async function toggleDigitalNumber() {
 if (digitalRevealed || digitalRevealing) {
  // Hiding also empties the number box, an unsaved new number included, so no full number stays.
  const shown = digitalRevealed, typed = clearDigitalNumberInput();
  resetDigitalReveal();
  $('digital-detail-status').textContent = typed && typed !== shown ? '号码已隐藏，号码框里还没保存的新号码也清空了。' : '';
  showDigitalNumber();
  return;
 }
 const request = ++digitalRevealRequest, id = digitalDetail.id;
 digitalRevealing = true;
 showDigitalNumber();
 let full;
 try { full = await api(`/api/digital/holdings/${encodeURIComponent(id)}?reveal=1`); }
 catch (error) {
  if (request !== digitalRevealRequest) return;
  digitalRevealing = false;
  $('digital-detail-status').textContent = error.message;
  showDigitalNumber();
  return;
 }
 // A later hide, reveal, close or reopen has voided this answer.
 if (request !== digitalRevealRequest || !$('digital-dialog').open || digitalDetail?.id !== id) return;
 digitalRevealing = false;
 digitalRevealed = full.phone && !full.phone.number_masked ? full.phone.number : null;
 const input = $('digital-edit-form')?.elements.number;
 if (input && !input.value.trim() && digitalRevealed) input.value = digitalRevealed;
 showDigitalNumber();
}

async function saveDigitalEdit(event) {
 event.preventDefault();
 if (digitalBusy) return;
 const form = readDigitalForm(), plan = DL.planSave(digitalDetail, form, {revealedNumber:digitalRevealed});
 const problem = DL.validate(plan, form);
 if (problem) { setDigitalEditStatus(problem, 'error'); return; }
 if (!Object.keys(plan.changes).length && !plan.status) { setDigitalEditStatus('没有改动'); return; }
 const id = digitalDetail.id, reason = DL.reasonFor(plan);
 let version = digitalDetail.version, saved = false;
 const update = async () => {
  if (!Object.keys(plan.changes).length) return;
  version = (await digitalWrite(`edit:${id}`, {version, reason, changes:plan.changes},
   payload => api(`/api/digital/holdings/${encodeURIComponent(id)}`, {method:'PUT', body:payload}))).version;
  saved = true;
 };
 const status = async () => {
  if (!plan.status) return;
  version = (await digitalWrite(`status:${id}`, {version, reason, ...plan.status},
   payload => api(`/api/digital/holdings/${encodeURIComponent(id)}/status`, {method:'POST', body:payload}))).version;
  saved = true;
 };
 digitalBusy = true;
 $('digital-save').disabled = true;
 setDigitalEditStatus('正在保存…', 'busy');
 try {
  if (plan.statusFirst) { await status(); await update(); } else { await update(); await status(); }
  await afterDigitalWrite('已保存');
 } catch (error) {
  // Keep what the user typed. After a partial save, diff against the stored record from now on.
  if (saved) await rebaseDigital();
  $('digital-conflict')?.classList.toggle('hidden', error.code !== 'version_conflict');
  setDigitalEditStatus(error.message, 'error');
 } finally {
  digitalBusy = false;
  if ($('digital-save')) $('digital-save').disabled = false;
 }
}

// Reload the stored record and carry over only the inputs the user changed, so a save
// after a conflict does not revert fields someone else changed in the meantime.
async function rebaseDigital() {
 const session = digitalSession;
 try {
  const typed = readDigitalForm(), keys = DL.touched(DL.planSave(digitalDetail, typed, {revealedNumber:digitalRevealed}));
  const fresh = await digitalHolding(digitalDetail.id);
  if (session !== digitalSession) return;
  digitalDetail = fresh;
  renderDigitalDetail();
  const form = $('digital-edit-form');
  // The kind decides which statuses the select offers, so restore it and refresh the options first.
  if (keys.includes('kind')) { form.elements.kind.value = typed.kind; refreshDigitalEditStatus(); }
  for (const key of keys) {
   if (key === 'kind') continue;
   if (key === 'evidence') $('digital-evidence').innerHTML = typed.evidence.map(digitalEvidenceRow).join('');
   else if (form.elements[key]) form.elements[key].value = typed[key];
  }
  refreshDigitalEditStatus();
 } catch (error) { setDigitalEditStatus(error.message, 'error'); }
}

// The kind decides the title and fields: a phone line shows its number fields, and amount and cycle become optional.
function syncDigitalNew() {
 const kind = $('digital-new-kind').value, phone = kind === 'phone', cycle = $('digital-new-cycle'), current = cycle.value;
 $('digital-new-title').textContent = DL.NEW_TITLE[kind];
 $('digital-new-name').placeholder = phone ? '例如：电信副卡' : '例如：AI 助手 Plus';
 $('digital-new-phone').classList.toggle('hidden', !phone);
 document.querySelectorAll('#digital-new-form [data-new-optional]').forEach(tag => tag.classList.toggle('hidden', !phone));
 cycle.innerHTML = (phone ? '<option value="">不填（按月记）</option>' : '') +
  digitalOptions(DL.CYCLE_TEXT, phone ? (current === 'monthly' ? '' : current) : current || 'monthly');
 $('digital-new-years-label').classList.toggle('hidden', cycle.value !== 'multi_year');
 $('digital-new-hint').textContent = phone ? '号码、金额和周期都可以先不填，以后在详情里补。' : '其他字段保存后在详情里补。';
}
function openDigitalNew() {
 $('digital-new-status').textContent = '';
 syncDigitalNew();
 $('digital-new-dialog').showModal();
 $('digital-new-name').focus();
}
async function createDigital(event) {
 event.preventDefault();
 const value = id => $(id).value;
 const body = DL.createBody({name:value('digital-new-name'), kind:value('digital-new-kind'), group:value('digital-new-group'),
  amount:value('digital-new-amount'), currency:value('digital-new-currency'), cycle:value('digital-new-cycle'),
  cycle_years:value('digital-new-years'), next_charge_on:value('digital-new-next'), number:value('digital-new-number'),
  carrier:value('digital-new-carrier'), payment:value('digital-new-payment'), last_topup_on:value('digital-new-topup')});
 const problem = DL.validateCreate(body);
 if (problem) { $('digital-new-status').textContent = problem; return; }
 const name = body.name, button = event.submitter;
 if (button) button.disabled = true;
 $('digital-new-status').textContent = '正在保存…';
 try {
  await digitalWrite('create', body, payload => api('/api/digital/holdings', {method:'POST', body:payload}));
  $('digital-new-dialog').close();
  $('digital-new-form').reset();
  // reset() returns to the options marked when the sheet was last synced; start over as monthly.
  $('digital-new-cycle').value = 'monthly';
  syncDigitalNew();
  toast(`已新建：${name}`);
  await loadDigital();
 } catch (error) {
  $('digital-new-status').textContent = error.message;
 } finally { if (button) button.disabled = false; }
}

$('digital-new-kind').innerHTML = digitalOptions(DL.CHOICES.kind, 'subscription');
$('digital-new-group').innerHTML = digitalOptions(DL.CHOICES.group, 'other');
$('digital-new-payment').innerHTML = digitalOptions(DL.CHOICES.payment, 'auto');
syncDigitalNew();
$('digital-new-kind').onchange = syncDigitalNew;
$('digital-new-cycle').onchange = () => $('digital-new-years-label').classList.toggle('hidden', $('digital-new-cycle').value !== 'multi_year');
$('open-digital').onclick = () => switchView('digital');
$('close-digital').onclick = () => switchView('find');
$('digital-refresh').onclick = loadDigital;
$('digital-new').onclick = openDigitalNew;
$('digital-new-close').onclick = () => $('digital-new-dialog').close();
// A typed number does not stay behind in a closed sheet.
$('digital-new-dialog').addEventListener('close', () => { $('digital-new-number').value = ''; });
$('digital-new-form').onsubmit = createDigital;
// Nothing from a closed holding stays in the DOM, the full number included.
function clearDigitalDetail() {
 digitalSession++;
 resetDigitalReveal();
 for (const id of ['digital-detail-top', 'digital-edit-wrap', 'digital-detail-bottom']) $(id).innerHTML = '';
 $('digital-detail-status').textContent = '';
}
$('digital-detail-close').onclick = () => {
 if (digitalBusy) return;
 clearDigitalDetail();
 $('digital-dialog').close();
};
$('digital-dialog').addEventListener('cancel', event => { if (digitalBusy) event.preventDefault(); });
// Esc and other closes: the close event arrives as a later task.
$('digital-dialog').addEventListener('close', () => { if ($('digital-detail-top').innerHTML) clearDigitalDetail(); });
