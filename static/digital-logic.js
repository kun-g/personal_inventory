'use strict';
// Pure rules for the digital holdings page, shared with Node tests.
// Choice tables mirror inventory/digital/rules.py; the server still validates every write.
const DigitalLogic = (() => {
 const CHOICES = {
  kind: {subscription:'订阅', domain:'域名', server:'服务器', phone:'号码', other:'其他'},
  group: {ai:'AI', design:'设计', dev_cloud:'开发与云', tools_storage:'工具与存储', media_reading:'影音阅读', other:'其他'},
  cycle: {monthly:'月', quarterly:'季', yearly:'年', multi_year:'N 年', usage:'按量', one_time:'一次性'},
  status: {active:'在扣', cancelled:'已取消', failed:'扣款失败', stopped:'已停', arrears:'欠费', suspended:'停机', reclaimed:'已回收'},
  impact: {rejoin:'随时可重订', data_loss:'会丢数据', taken_back:'会被收走', irreplaceable:'断了买不回'},
  used_by: {personal:'个人', company:'公司'},
  paid_by: {personal:'个人', company:'公司', unknown:'未知'},
  payment: {auto:'自动扣费', manual:'手动充值'},
 };
 const CYCLE_TEXT = {monthly:'月付', quarterly:'季付', yearly:'年付', multi_year:'多年付', usage:'按量', one_time:'一次性'};
 const PHONE_STATUSES = ['arrears', 'suspended', 'reclaimed'];
 const FIELD_LABELS = {
  name:'名称', kind:'类型', group:'分组', amount:'金额', currency:'币种', cycle:'周期', cycle_years:'年数',
  quantity:'数量', last_charged_on:'最近扣费日', next_charge_on:'下次扣费日', channel:'扣费渠道',
  used_by:'谁在用', paid_by:'谁付钱', ends_on:'截止日', impact:'断了会怎样', notes:'备注', evidence:'证据',
  item_id:'关联实物', phone:'号码信息',
 };
 // Only fields the update endpoint accepts. Status, the anchor and inferred dates are never sent.
 const EDITABLE = ['name', 'kind', 'group', 'amount', 'currency', 'cycle', 'cycle_years', 'quantity',
  'last_charged_on', 'next_charge_on', 'channel', 'used_by', 'paid_by', 'ends_on', 'impact', 'notes',
  'evidence', 'item_id'];
 const PHONE_EDITABLE = ['carrier', 'purpose', 'payment', 'last_topup_on', 'bound_accounts'];
 const NEW_TITLE = {subscription:'新建订阅', domain:'新建域名', server:'新建服务器', phone:'新建号码', other:'新建条目'};

 const blank = value => value === undefined || value === null || String(value).trim() === '';
 const orNull = value => blank(value) ? null : String(value).trim();

 function amountText(value) {
  if (blank(value)) return '—';
  const number = Number(value);
  if (!Number.isFinite(number)) return String(value);
  return number.toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:4});
 }
 function money(value, currency, base = 'CNY') {
  if (blank(value)) return '—';
  return currency === base && base === 'CNY' ? `¥${amountText(value)}` : `${currency} ${amountText(value)}`;
 }
 // The shown next charge: the inferred date only when the server says it was inferred.
 function nextCharge(holding) {
  if (holding.next_charge_is_inferred) return {date: holding.next_charge_inferred_on, inferred: true};
  return {date: holding.next_charge_on || null, inferred: false};
 }
 function daysBetween(fromISO, toISO) {
  return Math.round((Date.parse(toISO + 'T00:00:00Z') - Date.parse(fromISO + 'T00:00:00Z')) / 86400000);
 }
 function shortDate(iso, todayISO) {
  if (!iso) return '—';
  return todayISO && iso.slice(0, 4) === todayISO.slice(0, 4) ? iso.slice(5) : iso;
 }
 function relativeDays(iso, todayISO) {
  if (!iso || !todayISO) return '';
  const days = daysBetween(todayISO, iso);
  return days === 0 ? '今天' : days === 1 ? '明天' : days > 0 ? `${days} 天后` : `已过 ${-days} 天`;
 }
 function share(part, total) {
  const whole = Number(total);
  if (!(whole > 0)) return '—';
  return `${Math.round(Number(part) / whole * 100)}%`;
 }
 // Groups in the domain's fixed order; active rows first inside each group.
 function grouped(holdings) {
  return Object.entries(CHOICES.group).map(([group, label]) => ({
   group, label,
   holdings: holdings.filter(h => h.group === group).sort((a, b) =>
    (a.status !== 'active') - (b.status !== 'active') || a.name.localeCompare(b.name, 'zh-CN')),
  })).filter(section => section.holdings.length);
 }
 function statusOptions(kind) {
  return Object.keys(CHOICES.status).filter(code => kind === 'phone' || !PHONE_STATUSES.includes(code));
 }
 // Default "能用到哪天" when cancelling: the next charge date the page shows, else today.
 function cancelUntil(holding, todayISO) {
  return holding.ends_on || nextCharge(holding).date || todayISO;
 }
 function sameAmount(a, b) {
  if (blank(a) || blank(b)) return blank(a) && blank(b);
  return Number(a) === Number(b);
 }
 function cleanEvidence(rows) {
  return (rows || []).map(row => ({file: String(row.file || '').trim(), email_date: orNull(row.email_date),
   sender: String(row.sender || '').trim()})).filter(row => row.file || row.email_date || row.sender);
 }
 function cleanAccounts(value) {
  const rows = Array.isArray(value) ? value : String(value || '').split('\n');
  return rows.map(row => String(row).trim()).filter(Boolean);
 }
 function normalize(form) {
  const cycle = form.cycle;
  return {
   name: String(form.name || '').trim(), kind: form.kind, group: form.group,
   amount: orNull(form.amount), currency: String(form.currency || '').trim().toUpperCase(), cycle,
   cycle_years: cycle === 'multi_year' && !blank(form.cycle_years) ? Number(form.cycle_years) : null,
   quantity: blank(form.quantity) ? 1 : Number(form.quantity),
   last_charged_on: orNull(form.last_charged_on), next_charge_on: orNull(form.next_charge_on),
   channel: String(form.channel || '').trim(), used_by: form.used_by, paid_by: form.paid_by,
   ends_on: orNull(form.ends_on), impact: form.impact, notes: String(form.notes || '').trim(),
   evidence: cleanEvidence(form.evidence), item_id: orNull(form.item_id),
  };
 }
 function differs(key, before, after) {
  if (key === 'amount') return !sameAmount(before, after);
  if (key === 'evidence') return JSON.stringify(cleanEvidence(before)) !== JSON.stringify(after);
  if (key === 'notes' || key === 'channel' || key === 'name') return String(before || '').trim() !== after;
  return (before ?? null) !== (after ?? null);
 }
 function phoneChanges(original, form, revealedNumber) {
  const before = original.phone;
  const after = {carrier: String(form.carrier || '').trim(), purpose: String(form.purpose || '').trim(),
   payment: form.payment || 'auto', last_topup_on: orNull(form.last_topup_on),
   bound_accounts: cleanAccounts(form.bound_accounts)};
  const number = String(form.number || '').trim();
  if (!before) return number ? {number, ...after} : {...after};
  const changes = {};
  for (const key of PHONE_EDITABLE) {
   const old = key === 'bound_accounts' ? JSON.stringify(before[key] || []) : before[key] ?? (key === 'last_topup_on' ? null : '');
   const now = key === 'bound_accounts' ? JSON.stringify(after[key]) : after[key];
   if (old !== now) changes[key] = after[key];
  }
  // A masked number is never echoed back; only a number the user typed is sent.
  if (number && number !== (revealedNumber || '')) changes.number = number;
  return Object.keys(changes).length ? changes : null;
 }
 /**
  * Split an edit form into the update payload and an optional status change.
  * next_charge_on comes from the saved value only, so an inferred date is never written back.
  */
 function planSave(original, form, {revealedNumber = null} = {}) {
  const after = normalize(form);
  const status = form.status || original.status;
  const statusChanged = status !== original.status;
  const changes = {};
  for (const key of EDITABLE) {
   if (key === 'ends_on' && statusChanged) continue;
   if (differs(key, original[key], after[key])) changes[key] = after[key];
  }
  if (after.kind === 'phone') {
   const phone = phoneChanges(original, form, revealedNumber);
   if (phone) changes.phone = phone;
  } else if (original.phone) {
   changes.phone = null;
  }
  let statusChange = null;
  if (statusChanged) {
   statusChange = {status};
   if (status === 'cancelled' || after.ends_on !== (original.ends_on ?? null)) statusChange.ends_on = after.ends_on;
  }
  return {changes, status: statusChange,
   // Phone-only statuses need the kind saved first; leaving one needs the status changed first.
   statusFirst: !!statusChange && !PHONE_STATUSES.includes(status)};
 }
 function validate(plan, form) {
  if (plan.status?.status === 'cancelled' && !plan.status.ends_on) return '已取消要写明能用到哪天';
  if (normalize(form).name === '') return '请填写名称';
  return '';
 }
 /**
  * Quick create body. A phone line may leave out its number, amount and cycle; a line without
  * a cycle is sent as monthly, the usual phone plan. Other kinds always carry a cycle.
  */
 function createBody(form) {
  const kind = form.kind || 'subscription';
  const body = {name: String(form.name || '').trim(), kind, group: form.group || 'other', amount: orNull(form.amount),
   currency: String(form.currency || '').trim().toUpperCase() || 'CNY', next_charge_on: orNull(form.next_charge_on),
   reason: '新建数字家当'};
  if (!blank(form.cycle)) body.cycle = form.cycle;
  else if (kind === 'phone') body.cycle = 'monthly';
  if (form.cycle === 'multi_year') body.cycle_years = Number(form.cycle_years);
  if (kind === 'phone') {
   const phone = {carrier: String(form.carrier || '').trim(), payment: form.payment || 'auto',
    last_topup_on: orNull(form.last_topup_on)};
   const number = String(form.number || '').trim();
   if (number) phone.number = number;
   body.phone = phone;
  }
  return body;
 }
 function validateCreate(body) {
  if (!body.name) return '请填写名称';
  if (body.kind !== 'phone' && !body.cycle) return '请选择周期';
  return '';
 }
 // The tail shown in lists; a line recorded before its number says so.
 function phoneText(phone) {
  if (!phone) return '';
  return phone.number_tail ? `尾号 ${phone.number_tail}` : '号码待补';
 }
 function reasonFor(plan) {
  const parts = [];
  const fields = Object.keys(plan.changes).map(key => FIELD_LABELS[key] || key);
  if (fields.length) parts.push('修改' + fields.join('、'));
  if (plan.status) parts.push(`状态改为${CHOICES.status[plan.status.status]}` +
   (plan.status.ends_on ? `，用到 ${plan.status.ends_on}` : ''));
  return parts.join('；').slice(0, 250);
 }
 // The form inputs behind a plan, so a reload can keep exactly what the user changed.
 function touched(plan) {
  const keys = Object.keys(plan.changes).filter(key => key !== 'phone');
  if (plan.changes.phone) keys.push(...Object.keys(plan.changes.phone));
  if (plan.status) keys.push('status');
  // A status change without a new date leaves ends_on to the server (cancelled → active clears it).
  if (plan.status && 'ends_on' in plan.status) keys.push('ends_on');
  if (keys.includes('cycle')) keys.push('cycle_years');
  return [...new Set(keys)];
 }
 function rebindReason(done) {
  return ('已换绑：' + done.join('、')).slice(0, 250);
 }
 function cycleText(holding) {
  return holding.cycle === 'multi_year' && holding.cycle_years ? `${holding.cycle_years} 年一付` : CYCLE_TEXT[holding.cycle] || holding.cycle;
 }
 return {CHOICES, CYCLE_TEXT, PHONE_STATUSES, FIELD_LABELS, NEW_TITLE, cycleText, EDITABLE, money, amountText, nextCharge,
  shortDate, relativeDays, daysBetween, share, grouped, statusOptions, cancelUntil, cleanEvidence, cleanAccounts, planSave,
  validate, createBody, validateCreate, phoneText, reasonFor, rebindReason, touched};
})();
if (typeof module !== 'undefined') module.exports = DigitalLogic;
