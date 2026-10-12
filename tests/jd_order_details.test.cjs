const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const modulePromise = import('../scripts/jd_order_capture/details.mjs');
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aFQAAAABJRU5ErkJggg==', 'base64');
const line = (text, x, y, extra = {}) => ({ text, box: [x, y, 100, 25], confidence: 1, redRatio: 0, ...extra });
const page = lines => ({ width: 692, height: 1522, lines });
const list = () => page([line('搜索我的订单', 100, 190), line('全部', 44, 280, { redRatio: .2 }),
  line('示例店', 50, 425), line('完成', 605, 425, { confidence: .5 }), line('示例物品', 200, 520),
  line('¥9.50', 560, 520), line('共1件', 580, 565), line('再次购买', 550, 700)]);
const detail = expanded => page([line('♥ 完成', 300, 190), line('示例店', 50, 280), line('示例物品…', 205, 340),
  line('数量 x1', 205, 380), line('实付款', 40, 570), line('合计¥9.50', 540, 570),
  line('订单编号', 40, 620), line('1234567890123456 | 复制', 330, 620),
  ...(expanded ? [line('下单时间', 40, 800), line('2026-10-01 12:30:00', 350, 800),
    line('支付时间', 40, 750), line('2026-10-01 12:31:00', 350, 750), line('交易快照', 40, 690), line('收起 ^', 310, 1000)]
    : [line('全部订单信息～', 260, 750)])]);
const snapshot = () => page([line('交易快照', 280, 190), line('示例物品完整名称', 40, 930, {box: [40,930,500,25]}),
  line('当前页面为订单快照', 40, 1100, {box: [40,1100,500,25]}), line('已选：蓝色，标准版', 40, 1250)]);
const payment = () => page([line('金额明细', 280, 380), line('商品总价', 44, 450),
  line('¥9.50', 550, 450), line('运费',44,510), line('¥0',550,510), line('合计¥9.50', 500,1300), line('确定',300,1390)]);

async function fixture(t, pages) {
  const outputDir = await fs.mkdtemp(path.join(os.tmpdir(), 'jd-details-test-'));
  t.after(() => fs.rm(outputDir, { recursive: true, force: true }));
  let position = 0;
  const actions = [];
  const app = {
    getAXState: async () => 'app', getScreenshot: async () => png,
    click: async at => {
      const state = JSON.parse(await fs.readFile(path.join(outputDir, 'details.json'), 'utf8'));
      const image = state.images.at(-1);
      assert.ok((await fs.readFile(path.join(outputDir, image.file))).equals(png));
      assert.equal(state.lastAction.state, 'planned');
      actions.push({ type: 'click', at });
      const onSheet = pages[Math.min(position, pages.length - 1)].lines.some(l => l.text === '金额明细');
      if (!(onSheet && at[0] < 100)) position++;
    },
    scroll: async (at, direction) => { actions.push({ type: 'scroll', at, direction }); },
  };
  return { app, outputDir, actions, recognize: async () => pages[Math.min(position, pages.length - 1)] };
}

test('captures expanded details, payment breakdown and snapshot before returning to the verified list', async t => {
  const { captureDetailsBatch, buildDetailsIndex } = await modulePromise;
  const f = await fixture(t, [list(), detail(false), detail(true), payment(), detail(true), snapshot(), detail(true), list()]);
  const state = await captureDetailsBatch({ ...f, maxSteps: 10 });
  const order = state.orders[0];
  assert.equal(order.status, 'detail_and_snapshot_saved');
  assert.equal(order.fields.number, '1234567890123456');
  assert.equal(order.fields.placedAt, '2026-10-01 12:30:00');
  assert.equal(order.fields.amount, '9.50');
  assert.equal(order.fields.paidAt, '2026-10-01 12:31:00');
  assert.equal(order.metadataExpandedCaptured, true);
  assert.equal(order.snapshotImages.length, 1);
  assert.equal(order.paymentImages.length, 1);
  assert.equal(order.paymentCaptured, true);
  assert.equal(state.allHistoryComplete, false);
  assert.equal(f.actions.filter(a => a.type === 'click').length, 8);
  assert.equal((await buildDetailsIndex(f.outputDir)).orders, 1);
});

test('a connection interruption preserves progress and sends no reconnect clicks', async t => {
  const { captureDetailsBatch } = await modulePromise;
  const f = await fixture(t, [list(), page([line('连接暂停', 250, 600)])]);
  const state = await captureDetailsBatch({ ...f, maxSteps: 10 });
  assert.equal(state.status, 'disconnected');
  assert.equal(f.actions.length, 1);
  assert.equal(state.images.length, 2);
  assert.equal(state.orders[0].status, 'opening');
});

test('a page change during pre-click verification prevents the click', async t => {
  const { captureDetailsBatch } = await modulePromise;
  const f = await fixture(t, [list()]);
  let reads = 0;
  f.recognize = async () => ++reads === 1 ? list() : page([line('确定删除订单', 200, 500)]);
  await assert.rejects(captureDetailsBatch({ ...f, maxSteps: 2 }), /no click sent/);
  assert.equal(f.actions.length, 0);
});

test('STOP prevents even observations and a lock blocks concurrent runs', async t => {
  const { captureDetailsBatch } = await modulePromise;
  const f = await fixture(t, [list()]);
  await fs.writeFile(path.join(f.outputDir, 'STOP'), 'stop');
  f.app.getAXState = async () => { throw new Error('must not observe'); };
  assert.equal((await captureDetailsBatch(f)).status, 'stop_requested');
  await fs.writeFile(path.join(f.outputDir, '.details.lock'), 'busy');
  await assert.rejects(captureDetailsBatch(f), /EEXIST/);
});

test('only observed status labels become order targets; cursor preserves identical adjacent orders', async () => {
  const { listCandidates, detailPage, readFields } = await modulePromise;
  const p = list(); p.lines.push(line('完成', 605, 1100), line('删除订单', 550, 1300));
  assert.deepEqual(listCandidates(p).map(l => l.box[1]), [425, 1100]);
  assert.deepEqual(listCandidates(p, 425).map(l => l.box[1]), [1100]);
  const warranty = page([line('京东延保订单', 260, 190), line('订单编号', 40, 600), line('123456789012', 400, 600),
    line('下单时间', 40, 700), line('2026.09.16 19:10:54', 380, 700), line('实付¥0.00', 530, 350)]);
  assert.equal(detailPage(warranty).kind, 'detail');
  assert.equal(readFields(warranty).placedAt, '2026.09.16 19:10:54');
  assert.equal(readFields(warranty).amount, '0.00');
});

test('pale separator misread as 1 is removed, but a real final digit 1 is retained', async () => {
  const { readFields } = await modulePromise;
  const number = line('12345678901234561复制', 330, 620);
  number.symbols = [...number.text].map((text, i) => ({ text, darkRatio: i === 16 ? 0 : .2 }));
  assert.equal(readFields(page([line('订单编号', 40, 620), number])).number, '1234567890123456');
  number.symbols[16].darkRatio = .15;
  assert.equal(readFields(page([line('订单编号', 40, 620), number])).number, '12345678901234561');
});

test('scroll shifts must retain text overlap and stay within the capture viewport', async () => {
  const { listShift } = await modulePromise;
  const before = page([line('物品名称甲乙丙', 200, 900), line('物品规格甲乙丙', 200, 1000), line('店铺名称甲乙丙', 40, 1100)]);
  const after = page(before.lines.map(l => ({ ...l, box: [l.box[0], l.box[1] - 400, ...l.box.slice(2)] })));
  assert.equal(listShift(before, after), -400);
  assert.equal(listShift(before, before), 0);
  assert.equal(listShift(before, page([line('完全不同的页面', 40, 600)])), null);
});

test('discount and total on the same row stay separate, including a zero total', async () => {
  const { readFields } = await modulePromise;
  const parsed = readFields(page([line('实付款', 44, 570), line('共减¥123.4 合计¥0>', 370, 570)]));
  assert.equal(parsed.amount, '0');
  assert.equal(parsed.amountLabel, '合计');
  assert.equal(parsed.pageReduction, '123.4');
  assert.equal(readFields(page([line('实付款', 44, 570), line('共减¥123.4', 370, 570)])).amount, undefined);
  assert.equal(readFields(page([line('实付¥1,299.00', 44, 570)])).amount, '1299.00');
});

test('a loading transaction snapshot never triggers a scroll that clips the product image', async t => {
  const { snapshotReady, captureDetailsBatch } = await modulePromise;
  const loading = page([line('交易快照',280,190), line('旧页面文字',11,500,{box:[11,500,20,100]})]);
  assert.equal(snapshotReady(loading), false);
  assert.equal(snapshotReady(snapshot()), true);
  const f = await fixture(t, [list(), detail(false), detail(true), payment(), detail(true), loading]);
  const state = await captureDetailsBatch({ ...f, maxSteps: 20 });
  assert.equal(state.status, 'snapshot_loading_review_needed');
  assert.equal(state.orders[0].snapshotImages.length, 0);
  assert.equal(f.actions.filter(a => a.type === 'scroll').length, 0);
});

test('subsidy entitlement saves metadata without opening a product snapshot', async t => {
  const { orderPurpose, captureDetailsBatch } = await modulePromise;
  const entitlement = page([line('京东延保订单', 260, 190), line('示例手机回购补贴', 44, 338),
    line('补贴奖励', 44, 630), line('实付¥0.00', 530, 350), line('订单编号', 44, 840),
    line('123456789012', 400, 840), line('下单时间', 44, 940), line('2026-10-01 12:30:00', 400, 940),
    line('收起～', 300, 1000), line('交易快照', 44, 680)]);
  assert.equal(orderPurpose(entitlement).kind, 'nonphysical');
  const f = await fixture(t, [list(), entitlement, list()]);
  const state = await captureDetailsBatch({ ...f, maxSteps: 3 });
  assert.equal(state.orders[0].status, 'nonphysical_record_saved');
  assert.equal(state.orders[0].snapshotImages.length, 0);
  assert.equal(f.actions.filter(a => a.type === 'click').length, 2);
  const ordinaryPhone = detail(true);
  ordinaryPhone.lines.push(line('示例手机回购补贴', 44, 338), line('补贴奖励', 44, 630));
  assert.equal(orderPurpose(ordinaryPhone).kind, 'needs_review');
});
