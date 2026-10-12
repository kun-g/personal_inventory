const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const modulePromise = import('../scripts/jd_order_capture/capture.mjs');
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aFQAAAABJRU5ErkJggg==', 'base64');

function page(text = '商品 A', options = {}) {
  const line = (text, y, redRatio = 0) => ({ text, confidence: 1, box: [80, y, 150, 30], redRatio });
  return { width: 692, height: 1522, lines: [line('搜索我的订单', 180), line('全部', 270, .2),
    line(text, 600), line('再次购买', 900), ...(options.lines || [])] };
}

async function fixture(t, pages) {
  const outputDir = await fs.mkdtemp(path.join(os.tmpdir(), 'jd-capture-test-'));
  t.after(() => fs.rm(outputDir, { recursive: true, force: true }));
  const actions = [];
  let current = 0;
  const app = {
    getAXState: async () => 'app', getScreenshot: async () => png,
    scroll: async (at, direction) => {
      const manifest = JSON.parse(await fs.readFile(path.join(outputDir, 'manifest.json'), 'utf8'));
      const entry = manifest.entries.at(-1);
      assert.ok((await fs.readFile(path.join(outputDir, entry.file))).equals(png));
      assert.equal(entry.action.state, 'planned');
      actions.push({ type: 'scroll', at, direction });
      current++;
    },
    click: async at => { actions.push({ type: 'click', at }); current++; },
  };
  return { outputDir, app, actions, recognize: async () => pages[Math.min(current, pages.length - 1)] };
}

test('screenshots and manifest are durable before scrolling; fresh batches resume without overwrites', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page('物品一'), page('物品二'), page('物品三')]);
  const first = await captureBatch({ ...f, maxScreens: 2 });
  const original = await fs.readFile(path.join(f.outputDir, first.entries[0].file));
  assert.equal(first.status, 'batch_limit');
  assert.equal(f.actions.length, 1);
  const resumed = await captureBatch({ ...f, maxScreens: 2 });
  assert.equal(resumed.entries.length, 4);
  assert.equal(new Set(resumed.entries.map(row => row.file)).size, 4);
  assert.ok((await fs.readFile(path.join(f.outputDir, first.entries[0].file))).equals(original));
  assert.equal(resumed.allAccountHistoryVerified, false);
});

test('connection loss is preserved as a diagnostic and stops immediately without clicking Retry', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page('物品'), page('无法连接 iPhone 镜像 另一台设备在进行其他 iPhone 镜像会话')]);
  const result = await captureBatch({ ...f, maxScreens: 8 });
  assert.equal(result.status, 'disconnected');
  assert.equal(result.orderScreens, 1);
  assert.equal(result.entries.length, 2);
  assert.equal(f.actions.length, 1);
  assert.equal(result.reachedVisibleEnd, false);
});

test('stalled list is never reported as all historical orders collected', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page()]);
  const result = await captureBatch({ ...f, maxScreens: 10 });
  assert.equal(result.status, 'stalled_review_needed');
  assert.equal(result.reachedVisibleEnd, false);
  assert.equal(result.allAccountHistoryVerified, false);
  assert.equal(f.actions.length, 3);
});

test('only explicit order end marker stops as visible list end, not recommendation exhaustion', async t => {
  const { captureBatch, inspectPage } = await modulePromise;
  assert.equal(inspectPage(page('没有更多了')).end, undefined);
  const f = await fixture(t, [page('没有更多订单了')]);
  const result = await captureBatch({ ...f, maxScreens: 8 });
  assert.equal(result.status, 'visible_list_end');
  assert.equal(result.reachedVisibleEnd, true);
  assert.equal(result.allAccountHistoryVerified, false);
  assert.equal(f.actions.length, 0);
});

test('exact whitelisted expand label is clicked; dangerous and vague controls never are', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page('展开更多订单'), page('删除订单')]);
  await captureBatch({ ...f, maxScreens: 3 });
  assert.equal(f.actions[0].type, 'click');
  assert.equal(f.actions[1].type, 'scroll');
  const low = page('展开更多订单');
  low.lines.find(line => line.text === '展开更多订单').confidence = .5;
  const { inspectPage } = await modulePromise;
  assert.equal(inspectPage(low).expand, undefined);
});

test('wrong page, active filter, captcha and deselected All stop before input', async t => {
  const { captureBatch, inspectPage } = await modulePromise;
  const wrong = page();
  wrong.lines.shift();
  assert.equal(inspectPage(wrong).kind, 'unexpected_page');
  const deselected = page();
  deselected.lines[1].redRatio = 0;
  assert.equal(inspectPage(deselected).kind, 'unexpected_page');
  const filtered = page('物品', { lines: [{ text: '已完成', box: [100, 345, 100, 40], redRatio: .3 }] });
  assert.equal(inspectPage(filtered).kind, 'unexpected_page');
  const f = await fixture(t, [page('请完成安全验证')]);
  const result = await captureBatch({ ...f, maxScreens: 8 });
  assert.equal(result.status, 'needs_user');
  assert.equal(f.actions.length, 0);
});

test('cooperative STOP file prevents all UI reads and inputs', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page()]);
  await fs.writeFile(path.join(f.outputDir, 'STOP'), 'stop');
  f.app.getAXState = async () => { throw new Error('must not observe'); };
  const result = await captureBatch({ ...f, maxScreens: 4 });
  assert.equal(result.status, 'stop_requested');
  assert.equal(f.actions.length, 0);
});

test('orphaned PNG survives recovery and the next screenshot gets a new number', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page()]);
  await fs.writeFile(path.join(f.outputDir, 'screen-000012.png'), 'orphan');
  const result = await captureBatch({ ...f, maxScreens: 1 });
  assert.equal(result.entries[0].file, 'screen-000013.png');
  assert.equal(await fs.readFile(path.join(f.outputDir, 'screen-000012.png'), 'utf8'), 'orphan');
});

test('OCR/storage failure does not advance the phone and leaves already captured PNG', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page()]);
  f.recognize = async () => { throw new Error('OCR failed'); };
  await assert.rejects(captureBatch({ ...f, maxScreens: 4 }), /OCR failed/);
  const result = JSON.parse(await fs.readFile(path.join(f.outputDir, 'manifest.json'), 'utf8'));
  assert.equal(result.status, 'error');
  assert.equal(result.entries[0].kind, 'pending_ocr');
  assert.equal(f.actions.length, 0);
  assert.ok((await fs.readFile(path.join(f.outputDir, result.entries[0].file))).equals(png));
});

test('same-output lock prevents concurrent controllers', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page()]);
  await fs.writeFile(path.join(f.outputDir, '.capture.lock'), 'locked');
  await assert.rejects(captureBatch({ ...f }), /another batch/);
  assert.equal(f.actions.length, 0);
});

test('JPEG screenshots keep the correct extension', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page()]);
  f.app.getScreenshot = async () => Buffer.concat([Buffer.from([255, 216, 255]), Buffer.alloc(40)]);
  const result = await captureBatch({ ...f, maxScreens: 1 });
  assert.match(result.entries[0].file, /\.jpg$/);
});

test('failed manifest write prevents scrolling and keeps screenshot bytes', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page()]);
  await fs.mkdir(path.join(f.outputDir, 'manifest.json.tmp'));
  await assert.rejects(captureBatch({ ...f, maxScreens: 3 }));
  assert.equal(f.actions.length, 0);
  assert.ok((await fs.readFile(path.join(f.outputDir, 'screen-000001.png'))).equals(png));
});

test('fresh pre-click observation must still contain the same expand control', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page('展开更多订单')]);
  let reads = 0;
  f.recognize = async () => ++reads === 1 ? page('展开更多订单') : page('确定删除订单');
  const result = await captureBatch({ ...f, maxScreens: 3 });
  assert.equal(result.status, 'page_changed_before_click');
  assert.equal(f.actions.length, 0);
});

test('small OCR/bounce changes do not look like movement; a real scroll does', async () => {
  const { sameViewport, inspectPage } = await modulePromise;
  const before = Array.from({ length: 10 }, (_, i) => [`商品字段${i}`, .3 + i * .04]);
  const bounce = before.map(([text, y]) => [text, y + .004]);
  bounce[9][0] = '一个识别差异';
  assert.equal(sameViewport(before, bounce), true);
  assert.equal(sameViewport(before, before.map(([text, y]) => [text, y - .13])), false);
  const icon = page();
  icon.lines[0].text = '• 搜索我订单';
  assert.equal(inspectPage(icon).kind, 'orders');
  assert.equal(inspectPage(page('连接暂停')).kind, 'disconnected');
  assert.equal(inspectPage(page('不允许粘贴')).kind, 'needs_user');
});

test('recommendation feed under the same pinned order header is not an order list', async t => {
  const { inspectPage, captureBatch } = await modulePromise;
  const recommendation = page('PLUS 到手价');
  recommendation.lines = recommendation.lines.filter(line => line.text !== '再次购买');
  assert.equal(inspectPage(recommendation).kind, 'recommendations_review_needed');
  const f = await fixture(t, [recommendation]);
  const result = await captureBatch({ ...f });
  assert.equal(result.orderScreens, 0);
  assert.equal(result.reachedVisibleEnd, false);
  assert.equal(f.actions.length, 0);
});

test('reverse capture persists its direction across batches and does not expand old-order controls', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page('展开更多订单'), page('第二屏'), page('第三屏')]);
  await captureBatch({ ...f, direction: 'up', maxScreens: 2 });
  const resumed = await captureBatch({ ...f, maxScreens: 2 });
  assert.equal(resumed.direction, 'up');
  assert.deepEqual(f.actions.map(action => [action.type, action.direction]), [
    ['scroll', 'up'], ['scroll', 'up'],
  ]);
});

test('reverse capture can leave a visible bottom marker to collect earlier screens', async t => {
  const { captureBatch } = await modulePromise;
  const f = await fixture(t, [page('没有更多订单了'), page('较新的订单')]);
  const result = await captureBatch({ ...f, direction: 'up', maxScreens: 2 });
  assert.equal(result.reachedVisibleEnd, false);
  assert.equal(result.status, 'batch_limit');
  assert.equal(f.actions[0].direction, 'up');
});
