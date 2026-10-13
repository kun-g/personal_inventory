const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const logic = require('../static/digital-logic.js');

const holding = (fields = {}) => ({
 id:'h1', name:'示例 AI 助手 Plus', kind:'subscription', group:'ai', amount:'20.00', currency:'USD', cycle:'monthly',
 cycle_years:null, quantity:1, last_charged_on:'2026-10-01', next_charge_on:null, channel:'卡尾号 0000',
 used_by:'personal', paid_by:'personal', status:'active', ends_on:null, impact:'rejoin', notes:'', evidence:[],
 item_id:null, phone:null, next_charge_inferred_on:'2026-11-01', next_charge_is_inferred:true,
 cycle_anchor_on:'2026-10-01', version:3, ...fields,
});
// What readDigitalForm produces for an untouched form: strings from inputs, the saved next charge only.
const formOf = (h, fields = {}) => ({
 name:h.name, kind:h.kind, group:h.group, amount:h.amount ?? '', currency:h.currency, cycle:h.cycle,
 cycle_years:String(h.cycle_years ?? 2), quantity:String(h.quantity), last_charged_on:h.last_charged_on || '',
 next_charge_on:h.next_charge_on || '', status:h.status, ends_on:h.ends_on || '', used_by:h.used_by,
 paid_by:h.paid_by, impact:h.impact, channel:h.channel, item_id:h.item_id || '', notes:h.notes,
 evidence:h.evidence.map(row => ({file:row.file, email_date:row.email_date || '', sender:row.sender})),
 number:'', carrier:h.phone?.carrier || '', purpose:h.phone?.purpose || '', payment:h.phone?.payment || 'auto',
 last_topup_on:h.phone?.last_topup_on || '', bound_accounts:(h.phone?.bound_accounts || []).join('\n'),
 hasPhone:!!h.phone, ...fields,
});

test('choice tables match inventory/digital/rules.py', () => {
 const rules = fs.readFileSync(path.join(__dirname, '../inventory/digital/rules.py'), 'utf8');
 const table = name => {
  const body = rules.match(new RegExp(`^${name} = \\{([\\s\\S]*?)\\}`, 'm'))[1];
  return Object.fromEntries([...body.matchAll(/'(\w+)': '([^']+)'/g)].map(m => [m[1], m[2]]));
 };
 for (const [key, name] of Object.entries({kind:'KINDS', group:'GROUPS', cycle:'CYCLES', status:'STATUSES',
  impact:'IMPACTS', used_by:'USERS', paid_by:'PAYERS', payment:'PAYMENTS'})) {
  assert.deepEqual(logic.CHOICES[key], table(name), name);
 }
 assert.deepEqual(Object.keys(logic.CYCLE_TEXT), Object.keys(table('CYCLES')));
});

test('an untouched form has no changes and never writes the inferred date back', () => {
 const h = holding();
 const plan = logic.planSave(h, formOf(h));
 assert.deepEqual(plan, {changes:{}, status:null, statusFirst:false});
 const edited = logic.planSave(h, formOf(h, {notes:'新备注', amount:'20'}));
 assert.deepEqual(edited.changes, {notes:'新备注'});
 assert.equal('next_charge_on' in edited.changes, false);
 for (const key of ['cycle_anchor_on', 'next_charge_inferred_on', 'next_charge_is_inferred', 'status'])
  assert.equal(key in edited.changes, false, key);
});

test('a saved next charge date can be set and cleared', () => {
 const h = holding({next_charge_on:'2026-11-03', next_charge_is_inferred:false, next_charge_inferred_on:null});
 assert.deepEqual(logic.planSave(h, formOf(h, {next_charge_on:''})).changes, {next_charge_on:null});
 assert.deepEqual(logic.planSave(h, formOf(h, {next_charge_on:'2026-11-05'})).changes, {next_charge_on:'2026-11-05'});
});

test('the shown next charge is labelled inferred only when the server inferred it', () => {
 assert.deepEqual(logic.nextCharge(holding()), {date:'2026-11-01', inferred:true});
 assert.deepEqual(logic.nextCharge(holding({next_charge_is_inferred:false, next_charge_on:'2026-11-03'})),
  {date:'2026-11-03', inferred:false});
 assert.deepEqual(logic.nextCharge(holding({next_charge_is_inferred:false, next_charge_inferred_on:null})),
  {date:null, inferred:false});
});

test('status changes go to the status endpoint with ends_on, in an order the server accepts', () => {
 const h = holding();
 const cancel = logic.planSave(h, formOf(h, {status:'cancelled', ends_on:'2026-10-31'}));
 assert.deepEqual(cancel, {changes:{}, status:{status:'cancelled', ends_on:'2026-10-31'}, statusFirst:true});
 assert.equal(logic.validate(logic.planSave(h, formOf(h, {status:'cancelled'})), formOf(h, {status:'cancelled'})),
  '已取消要写明能用到哪天');
 const resumed = holding({status:'cancelled', ends_on:'2026-10-31'});
 assert.deepEqual(logic.planSave(resumed, formOf(resumed, {status:'active'})).status, {status:'active'});
 const phone = holding({kind:'phone', phone:{number:'••••••••••0005', carrier:'电信', purpose:'', payment:'manual',
  last_topup_on:null, bound_accounts:[]}});
 const reclaim = logic.planSave(phone, formOf(phone, {status:'reclaimed', carrier:'联通'}));
 assert.equal(reclaim.statusFirst, false);
 assert.deepEqual(reclaim.changes, {phone:{carrier:'联通'}});
 assert.deepEqual(logic.statusOptions('subscription'), ['active', 'cancelled', 'failed', 'stopped']);
 assert.equal(logic.statusOptions('phone').length, 7);
});

test('a masked number is never sent; a revealed one only when it changed', () => {
 const h = holding({kind:'phone', phone:{number:'••••••••••0001', carrier:'电信', purpose:'主力号', payment:'auto',
  last_topup_on:null, bound_accounts:['支付宝']}});
 assert.deepEqual(logic.planSave(h, formOf(h)).changes, {});
 const revealed = '+8610000000001';
 assert.deepEqual(logic.planSave(h, formOf(h, {number:revealed}), {revealedNumber:revealed}).changes, {});
 assert.deepEqual(logic.planSave(h, formOf(h, {number:'+86 100 0000 0002'}), {revealedNumber:revealed}).changes,
  {phone:{number:'+86 100 0000 0002'}});
 assert.deepEqual(logic.planSave(h, formOf(h, {bound_accounts:'支付宝\n 示例银行 App \n'})).changes,
  {phone:{bound_accounts:['支付宝', '示例银行 App']}});
 assert.deepEqual(logic.planSave(h, formOf(h, {kind:'subscription'})).changes, {kind:'subscription', phone:null});
});

test('cycle years follow the cycle; evidence compares after trimming blanks', () => {
 const h = holding({cycle:'multi_year', cycle_years:2});
 assert.deepEqual(logic.planSave(h, formOf(h, {cycle:'yearly'})).changes, {cycle:'yearly', cycle_years:null});
 const m = holding();
 assert.deepEqual(logic.planSave(m, formOf(m, {cycle:'multi_year', cycle_years:'3'})).changes,
  {cycle:'multi_year', cycle_years:3});
 const e = holding({evidence:[{file:'receipts/a.eml', email_date:'2026-10-01', sender:''}]});
 assert.deepEqual(logic.planSave(e, formOf(e, {evidence:[...formOf(e).evidence, {file:' ', email_date:'', sender:''}]})).changes, {});
 assert.deepEqual(logic.planSave(e, formOf(e, {evidence:[]})).changes, {evidence:[]});
});

test('reasons, money, dates and grouping for display', () => {
 const h = holding();
 const plan = logic.planSave(h, formOf(h, {name:'新名称', status:'cancelled', ends_on:'2026-10-31'}));
 assert.equal(logic.reasonFor(plan), '修改名称；状态改为已取消，用到 2026-10-31');
 assert.equal(logic.rebindReason(['支付宝', '示例银行 App']), '已换绑：支付宝、示例银行 App');
 assert.equal(logic.money('1234.5', 'CNY'), '¥1,234.50');
 assert.equal(logic.money('20', 'USD'), 'USD 20.00');
 assert.equal(logic.money(null, 'CNY'), '—');
 assert.equal(logic.share('142.00', '445.25'), '32%');
 assert.equal(logic.share('0', '0.00'), '—');
 assert.equal(logic.shortDate('2026-11-01', '2026-10-13'), '11-01');
 assert.equal(logic.shortDate('2027-03-01', '2026-10-13'), '2027-03-01');
 assert.equal(logic.relativeDays('2026-10-23', '2026-10-13'), '10 天后');
 assert.equal(logic.relativeDays('2026-10-13', '2026-10-13'), '今天');
 assert.equal(logic.cancelUntil(holding(), '2026-10-13'), '2026-11-01');
 assert.equal(logic.cancelUntil(holding({next_charge_is_inferred:false, next_charge_inferred_on:null}), '2026-10-13'), '2026-10-13');
 assert.equal(logic.cycleText(holding({cycle:'multi_year', cycle_years:2})), '2 年一付');
 const groups = logic.grouped([holding({id:'b', name:'B', status:'cancelled'}), holding({id:'a', name:'A'}),
  holding({id:'c', name:'C', group:'design'})]);
 assert.deepEqual(groups.map(g => [g.group, g.holdings.map(h => h.id)]), [['ai', ['a', 'b']], ['design', ['c']]]);
});

test('a reload after a conflict keeps only the inputs the user changed', () => {
 const h = holding({cycle:'monthly'});
 assert.deepEqual(logic.touched(logic.planSave(h, formOf(h, {channel:'卡尾号 1111'}))), ['channel']);
 assert.deepEqual(logic.touched(logic.planSave(h, formOf(h, {cycle:'multi_year', cycle_years:'3', status:'cancelled', ends_on:'2026-10-31'}))),
  ['cycle', 'cycle_years', 'status', 'ends_on']);
 const phone = holding({kind:'phone', phone:{number:'••••••••••0001', carrier:'电信', purpose:'', payment:'auto',
  last_topup_on:null, bound_accounts:[]}});
 assert.deepEqual(logic.touched(logic.planSave(phone, formOf(phone, {carrier:'联通', number:'+86 100 0000 0002'}))),
  ['carrier', 'number']);
 // Resuming leaves ends_on alone, so a reload after a partial save does not bring the old date back.
 const resumed = holding({status:'cancelled', ends_on:'2026-10-31'});
 assert.deepEqual(logic.touched(logic.planSave(resumed, formOf(resumed, {status:'active', notes:'x'}))), ['notes', 'status']);
});

test('quick create: a phone line may leave out its number, amount and cycle (sent as monthly)', () => {
 const blankPhone = logic.createBody({name:' 示例备用线路 ', kind:'phone', group:'other', amount:'', currency:'', cycle:'',
  cycle_years:'2', next_charge_on:'', number:' ', carrier:' 移动 ', payment:'manual', last_topup_on:''});
 assert.deepEqual(blankPhone, {name:'示例备用线路', kind:'phone', group:'other', amount:null, currency:'CNY',
  next_charge_on:null, reason:'新建数字家当', cycle:'monthly', phone:{carrier:'移动', payment:'manual', last_topup_on:null}});
 assert.equal(logic.validateCreate(blankPhone), '');
 const filled = logic.createBody({name:'示例主力号', kind:'phone', cycle:'quarterly', amount:'59', number:'+86 100 0000 0006',
  carrier:'电信', payment:'auto', last_topup_on:'2026-10-01'});
 assert.equal(filled.cycle, 'quarterly');
 assert.deepEqual(filled.phone, {carrier:'电信', payment:'auto', last_topup_on:'2026-10-01', number:'+86 100 0000 0006'});
 // Other kinds never carry phone fields and must give a cycle.
 const subscription = logic.createBody({name:'示例笔记应用', kind:'subscription', cycle:'multi_year', cycle_years:'3',
  amount:'12', currency:'usd', number:'+86 100 0000 0006', carrier:'电信'});
 assert.equal('phone' in subscription, false);
 assert.deepEqual([subscription.cycle, subscription.cycle_years, subscription.currency], ['multi_year', 3, 'USD']);
 assert.equal(logic.validateCreate(logic.createBody({name:'示例', kind:'domain', cycle:''})), '请选择周期');
 assert.equal(logic.validateCreate(logic.createBody({name:' ', kind:'phone'})), '请填写名称');
 assert.deepEqual(Object.keys(logic.NEW_TITLE), Object.keys(logic.CHOICES.kind));
});

test('a line without a number says so, saves without one and takes a typed number later', () => {
 const line = holding({kind:'phone', amount:null, phone:{number:null, number_masked:false, number_tail:null, carrier:'',
  purpose:'', payment:'auto', last_topup_on:null, bound_accounts:[]}});
 assert.equal(logic.phoneText(line.phone), '号码待补');
 assert.equal(logic.phoneText({number:'••••••••••0001', number_tail:'0001'}), '尾号 0001');
 assert.equal(logic.phoneText(null), '');
 assert.deepEqual(logic.planSave(line, formOf(line)).changes, {});
 assert.deepEqual(logic.planSave(line, formOf(line, {number:'+86 100 0000 0006'})).changes,
  {phone:{number:'+86 100 0000 0006'}});
 // Turning a subscription into a phone no longer needs a number.
 const h = holding();
 const form = formOf(h, {kind:'phone', carrier:'电信'});
 const plan = logic.planSave(h, form);
 assert.equal(logic.validate(plan, form), '');
 assert.deepEqual(plan.changes, {kind:'phone', phone:{carrier:'电信', purpose:'', payment:'auto', last_topup_on:null, bound_accounts:[]}});
});
