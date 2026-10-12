/** Order-detail walker. UI is supplied by the built-in computer-use session. */
import * as fs from 'node:fs/promises';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { prepareOCR, inspectPage, sameViewport } from './capture.mjs';

const compact = s => String(s).replace(/\s+/g, '');
const digest = b => createHash('sha256').update(b).digest('hex');
const center = line => [line.box[0] + line.box[2] / 2, line.box[1] + line.box[3] / 2];
const statusLabel = /^(完成|已完成|已取消|取消|商品出库|正在出库|等待收货|等待付款|待付款|待收货|已收货|订单关闭|交易关闭|配送中)$/;
async function exists(p) { try { await fs.access(p); return true; } catch (e) { if (e.code === 'ENOENT') return false; throw e; } }
async function save(p, value, flags = 'wx') {
  const f = await fs.open(p, flags, 0o600);
  try { await f.writeFile(value); await f.sync(); } finally { await f.close(); }
}
async function json(p, value) { await save(p + '.tmp', JSON.stringify(value, null, 2) + '\n', 'w'); await fs.rename(p + '.tmp', p); }

export function detailPage(ocr) {
  const list = inspectPage(ocr);
  if (['disconnected', 'needs_user'].includes(list.kind)) return { kind: list.kind };
  if (ocr.lines.some(l => compact(l.text) === '金额明细')) return { kind: 'payment' };
  if (list.kind === 'orders' || list.kind === 'recommendations_review_needed') return { ...list, kind: list.kind === 'orders' ? 'list' : list.kind };
  const lines = ocr.lines;
  const top = lines.filter(l => l.box[1] < ocr.height * .19).map(l => compact(l.text));
  if (top.includes('交易快照')) return { kind: 'snapshot' };
  if (top.includes('京东延保订单')) return { kind: 'detail' };
  const text = compact(lines.map(l => l.text).join(' '));
  if (top.some(t => t === '订单详情' || statusLabel.test(t) || /^.{0,2}(完成|商品出库|已取消|正在出库)$/u.test(t))
      && /订单编号|全部订单信息|数量|实付款/.test(text)) return { kind: 'detail' };
  if (top.includes('订单详情')) return { kind: 'detail' };
  return { kind: 'unknown' };
}

export function listCandidates(ocr, cursorY = 0) {
  return ocr.lines.filter(l => statusLabel.test(compact(l.text)) && l.confidence >= .3
    && l.box[0] > ocr.width * .7 && l.box[1] > Math.max(ocr.height * .26, cursorY + 15)
    && l.box[1] < ocr.height * .91).sort((a, b) => a.box[1] - b.box[1]);
}

export function orderPurpose(ocr) {
  // Match the dedicated entitlement page, not advertising in a phone order.
  const header = ocr.lines.some(l => compact(l.text) === '京东延保订单' && l.box[1] < ocr.height * .2);
  const title = compact(ocr.lines.filter(l => l.box[0] < ocr.width * .75
    && l.box[1] > ocr.height * .20 && l.box[1] < ocr.height * .28).map(l => l.text).join(' '));
  const body = compact(ocr.lines.map(l => l.text).join(' '));
  if (header && /回购补贴/.test(title) && /补贴奖励/.test(body)) {
    return { kind: 'nonphysical', subtype: 'buyback_subsidy_entitlement', reason: '回购补贴权益，没有新增实物' };
  }
  return { kind: 'needs_review' };
}

export function snapshotReady(ocr) {
  // During the push transition the header is visible but the new page is blank,
  // sometimes with a narrow strip of text from the previous page at the edge.
  return ocr.lines.filter(l => l.box[1] > ocr.height * .18 && l.box[1] < ocr.height * .95
    && l.box[0] > ocr.width * .035 && l.box[2] > ocr.width * .2
    && compact(l.text).length >= 4).length >= 2;
}

export function readFields(ocr) {
  const { lines, width } = ocr;
  const row = (label, cleanSeparator = false) => {
    const at = lines.find(l => compact(l.text).startsWith(label));
    if (!at) return '';
    return lines.filter(l => Math.abs(l.box[1] - at.box[1]) < Math.max(16, at.box[3] * .65))
      .sort((a, b) => a.box[0] - b.box[0]).map(l => {
        if (!cleanSeparator || !l.symbols) return l.text;
        // Vision sometimes reads the pale separator before Copy as an extra 1.
        // Remove it only when the recognized glyph has no dark ink like real digits.
        const symbols = l.symbols;
        return symbols.filter((s, i) => !(s.text === '1' && s.darkRatio < .02
          && /^\d{12,22}$/.test(compact(symbols.slice(0, i).map(x => x.text).join('')))
          && /^(复制)?$/.test(compact(symbols.slice(i + 1).map(x => x.text).join('')))))
          .map(s => s.text).join('');
      }).join(' ');
  };
  const number = row('订单编号', true).replace(/\s+/g, '').match(/\d{12,22}/)?.[0];
  const placedAt = row('下单时间').match(/20\d\d[-/.]\d\d[-/.]\d\d\s+\d\d:\d\d(?::\d\d)?/)?.[0];
  const paidAt = row('支付时间').match(/20\d\d[-/.]\d\d[-/.]\d\d\s+\d\d:\d\d(?::\d\d)?/)?.[0];
  const totalRow = row('实付款') || row('实付') || row('应付款') || row('订单金额');
  const money = compact(totalRow).replace(/,/g, '');
  // A discount often appears before the total on the same row. Only read a
  // value attached to the amount label; the first currency value is not total.
  const total = money.match(/(合计|实付款|实付|应付款|订单金额)[：:]?[¥￥Y](\d+(?:\.\d+)?)/);
  const amount = total?.[2];
  const pageReduction = money.match(/共减[：:]?[¥￥Y](\d+(?:\.\d+)?)/)?.[1];
  const quantities = lines.filter(l => /数量\s*[×xX]/.test(l.text)).map(l => l.text);
  const titleLines = lines.filter(l => l.box[0] > width * .24 && l.box[0] < width * .5 && /…|\.\.\./.test(l.text));
  return { ...(number && { number }), ...(placedAt && { placedAt }), ...(paidAt && { paidAt }),
    ...(amount !== undefined && { amount, amountLabel: total[1] }),
    ...(pageReduction !== undefined && { pageReduction }), quantities, truncatedTitle: titleLines.length > 0 };
}

// Recover the shift of content after one scroll; pinned header text is excluded.
// Ambiguous/no-overlap observations stop instead of skipping unknown orders.
export function listShift(before, after) {
  const offsets = [];
  const body = o => o.lines.filter(l => l.box[1] > o.height * .26 && l.box[1] < o.height * .91 && compact(l.text).length >= 4);
  const a = body(before), b = body(after);
  for (const line of b) {
    const matches = a.filter(old => compact(old.text) === compact(line.text));
    if (matches.length === 1) offsets.push(line.box[1] - matches[0].box[1]);
  }
  const clusters = offsets.map(x => offsets.filter(y => Math.abs(x - y) < 20)).sort((a, b) => b.length - a.length);
  if (!clusters[0] || clusters[0].length < 2) return null;
  const values = clusters[0].sort((a, b) => a - b);
  const dy = values[Math.floor(values.length / 2)];
  if (dy > 25 || dy < -after.height * .48) return null;
  return dy;
}

const label = (ocr, regex) => ocr.lines.find(l => regex.test(compact(l.text)) && l.confidence >= .3
  && l.box[1] > ocr.height * .18 && l.box[1] < ocr.height * .88);
const layout = o => o.lines.filter(l => l.box[1] > o.height * .26 && l.box[1] < o.height * .85)
  .map(l => [compact(l.text), l.box[1] / o.height]);
const metadataComplete = o => Boolean(o.fields.number && o.fields.placedAt && o.fields.amount !== undefined);

export async function captureDetailsBatch({ app, outputDir, maxSteps = 40, maxDurationMs = 45000, recognize }) {
  if (!app || !path.isAbsolute(outputDir)) throw new Error('A bound cua app and absolute outputDir are required');
  if (!Number.isInteger(maxSteps) || maxSteps < 1 || maxSteps > 100) throw new Error('maxSteps must be 1–100');
  if (!(maxDurationMs > 0 && maxDurationMs <= 55000)) throw new Error('maxDurationMs must be at most 55000');
  await fs.mkdir(outputDir, { recursive: true, mode: 0o700 });
  const lock = path.join(outputDir, '.details.lock');
  const handle = await fs.open(lock, 'wx', 0o600);
  const manifestPath = path.join(outputDir, 'details.json');
  let state;
  try {
    recognize ||= await prepareOCR();
    state = await exists(manifestPath) ? JSON.parse(await fs.readFile(manifestPath, 'utf8')) : {
      version: 1, scope: 'Individual JD order details with expanded metadata and available transaction snapshots',
      phase: 'list', cursorY: 0, nextImage: 1, orders: [], images: [], allHistoryComplete: false,
    };
    if (state.version !== 1) throw new Error('Unsupported details manifest version');
    const orphanNumbers = (await fs.readdir(outputDir)).map(n => /^detail-(\d+)\.(jpg|png)$/.exec(n)).filter(Boolean).map(m => +m[1]);
    state.nextImage = Math.max(state.nextImage, ...orphanNumbers.map(n => n + 1));
    delete state.error;
    const finish = async status => { state.status = status; state.updatedAt = new Date().toISOString(); await json(manifestPath, state); return state; };
    const stopped = () => exists(path.join(outputDir, 'STOP'));
    const started = Date.now();
    const active = () => state.orders.find(o => o.attempt === state.activeAttempt);
    let observedOCR, observedKind, observedFile, phaseBeforeAction;
    const action = async (type, at, description) => {
      if (await stopped()) return false;
      if (type === 'click') {
        await app.getAXState({ emit: false });
        const checkBytes = Buffer.from(await app.getScreenshot({ emit: false }));
        const checkFile = path.join(outputDir, observedFile + '.verify.image');
        await save(checkFile, checkBytes);
        const check = await recognize(checkFile);
        await json(checkFile + '.ocr.json', check);
        if (detailPage(check).kind !== observedKind || !sameViewport(layout(observedOCR), layout(check))) {
          state.phase = phaseBeforeAction;
          throw new Error('Page moved before navigation; no click sent. Inspect before resuming.');
        }
      }
      state.lastAction = { type, at, description, state: 'planned' };
      await finish('running');
      if (await stopped()) return false;
      if (type === 'click') await app.click(at);
      else {
        await app.scroll(at, type, 1);
        // The JD list currently ignores isolated wheel events after returning
        // from details. A pair works; the following overlap check bounds travel.
        if (observedKind === 'list') {
          if (await stopped()) return false;
          await app.scroll(at, type, 1);
        }
      }
      state.lastAction.state = 'sent_unverified';
      await json(manifestPath, state);
      return true;
    };
    for (let step = 0; step < maxSteps && Date.now() - started < maxDurationMs; step++) {
      if (await stopped()) return await finish('stop_requested');
      await app.getAXState({ emit: false });
      const bytes = Buffer.from(await app.getScreenshot({ emit: false }));
      const ext = bytes[0] === 255 && bytes[1] === 216 ? 'jpg' : bytes.subarray(0, 8).toString('hex') === '89504e470d0a1a0a' ? 'png' : null;
      if (!ext || bytes.length < 32) throw new Error('Invalid screenshot');
      const file = `detail-${String(state.nextImage++).padStart(6, '0')}.${ext}`;
      const full = path.join(outputDir, file);
      await save(full, bytes);
      if (digest(await fs.readFile(full)) !== digest(bytes)) throw new Error('Screenshot readback mismatch');
      const image = { file, sha256: digest(bytes), at: new Date().toISOString(), phase: state.phase, attempt: state.activeAttempt || null };
      state.images.push(image);
      await json(manifestPath, state);
      const ocr = await recognize(full);
      await json(full.replace(/\.(jpg|png)$/, '.ocr.json'), ocr);
      const page = detailPage(ocr);
      observedOCR = ocr; observedKind = page.kind; observedFile = file; phaseBeforeAction = state.phase;
      image.kind = page.kind;
      if (['disconnected', 'needs_user'].includes(page.kind)) return await finish(page.kind);
      if (page.kind === 'unknown') {
        state.unknownCount = (state.unknownCount || 0) + 1;
        if (state.unknownCount >= 8) return await finish('unexpected_page');
        continue; // Observe loading/animation again; never click through an unknown view.
      }
      state.unknownCount = 0;
      const back = [Math.round(ocr.width * .075), Math.round(ocr.height * .137)];
      const scrollAt = [Math.round(ocr.width * .60), Math.round(ocr.height * .72)];

      if (['list', 'after_scroll', 'return_list'].includes(state.phase)) {
        if (page.kind === 'detail' && state.phase === 'return_list') continue;
        if (page.kind === 'recommendations_review_needed') return await finish('visible_boundary_review_needed');
        if (page.kind !== 'list') return await finish('unexpected_page');
        if (state.phase === 'return_list') {
          if (!sameViewport(layout(state.listBeforeOpen), layout(ocr))) {
            state.returnRetries = (state.returnRetries || 0) + 1;
            if (state.returnRetries >= 4) return await finish('list_position_changed');
            continue;
          }
          state.returnRetries = 0;
          state.cursorY = state.openedY;
          state.activeAttempt = null;
          state.phase = 'list';
        } else if (state.phase === 'after_scroll') {
          const dy = listShift(state.listBeforeScroll, ocr);
          if (dy === null) return await finish('list_overlap_lost');
          state.stalled = Math.abs(dy) < 25 ? (state.stalled || 0) + 1 : 0;
          if (state.stalled >= 3) return await finish('list_stalled');
          state.cursorY = Math.max(0, state.cursorY + dy);
          state.phase = 'list';
        }
        const candidate = listCandidates(ocr, state.cursorY)[0];
        if (candidate) {
          const order = { attempt: state.orders.length + 1, listStatus: candidate.text, status: 'opening', fields: {},
            quantityLines: [], detailImages: [], snapshotImages: [], paymentImages: [], sourceListImage: file, warnings: [] };
          state.orders.push(order); state.activeAttempt = order.attempt;
          state.listBeforeOpen = ocr; state.openedY = candidate.box[1];
          state.phase = 'detail'; state.detailSteps = 0;
          if (!await action('click', center(candidate), 'Open order via its observed status label')) return await finish('stop_requested');
        } else {
          const expand = label(ocr, /^展开更多订单[⌄∨vV﹀↓]*$/);
          state.listBeforeScroll = ocr; state.phase = 'after_scroll';
          if (!await action(expand ? 'click' : 'down', expand ? center(expand) : scrollAt, expand ? 'Expand older orders' : 'Advance list with overlap')) return await finish('stop_requested');
        }
      } else if (state.phase === 'detail') {
        if (page.kind === 'list') {
          state.openRetries = (state.openRetries || 0) + 1;
          if (state.openRetries >= 5) return await finish('order_did_not_open');
          continue;
        }
        if (page.kind !== 'detail') return await finish('unexpected_page');
        state.openRetries = 0;
        const order = active();
        order.status = 'capturing'; order.detailImages.push(file);
        const fields = readFields(ocr);
        if (fields.number && order.fields.number && order.fields.number !== fields.number) return await finish('order_identity_changed');
        for (const k of ['number', 'placedAt', 'paidAt', 'amount', 'amountLabel', 'pageReduction']) if (fields[k] !== undefined) order.fields[k] = fields[k];
        if (orderPurpose(ocr).kind === 'nonphysical') order.purpose = orderPurpose(ocr);
        const previous = order.fields.number && state.orders.find(o => o !== order && o.fields.number === order.fields.number && o.status.endsWith('_saved'));
        if (previous) {
          order.status = 'duplicate_skipped'; order.duplicateOf = previous.attempt;
          state.phase = 'return_list';
          if (!await action('click', back, 'Return from already captured order')) return await finish('stop_requested');
          continue;
        }
        order.quantityLines = [...new Set([...order.quantityLines, ...fields.quantities])];
        order.truncatedTitle ||= fields.truncatedTitle;
        if (++state.detailSteps > 30) return await finish('detail_limit_review_needed');
        const expand = label(ocr, /^全部订单信息[⌄∨vV﹀↓～~]*$/);
        if (expand) {
          if (!await action('click', center(expand), 'Expand all order information')) return await finish('stop_requested');
          continue;
        }
        const footer = label(ocr, /^(收起[⌃∧^～~]*|快速解决问题|安心保障)$/);
        if (metadataComplete(order) && footer) order.metadataExpandedCaptured = true;
        if (order.metadataExpandedCaptured && order.purpose?.kind === 'nonphysical') {
          order.status = 'nonphysical_record_saved'; state.phase = 'return_list';
          if (!await action('click', back, 'Return after recording nonphysical entitlement metadata')) return await finish('stop_requested');
          continue;
        }
        const paymentLink = label(ocr, /^实付款$/);
        if (order.metadataExpandedCaptured && !order.paymentCaptured) {
          if (!paymentLink) return await finish('payment_entry_review_needed');
          state.phase = 'payment'; state.paymentLoading = 0; state.paymentPointerCleared = false;
          if (!await action('click', [ocr.width * .82, center(paymentLink)[1]], 'Read amount breakdown including gift-card payment')) return await finish('stop_requested');
          continue;
        }
        const snapshot = label(ocr, /^交易快照$/);
        if (order.metadataExpandedCaptured && snapshot) {
          state.phase = 'snapshot'; state.snapshotSteps = 0; state.snapshotLoading = 0;
          if (!await action('click', [ocr.width * .65, center(snapshot)[1]], 'View historical transaction snapshot')) return await finish('stop_requested');
        } else if (order.metadataExpandedCaptured) {
          order.warnings.push('未见可用交易快照，商品全名和规格仍需核对。');
          order.status = 'detail_saved';
          state.phase = 'return_list';
          if (!await action('click', back, 'Return to order list')) return await finish('stop_requested');
        } else {
          if (sameViewport(state.lastDetailLayout, layout(ocr))) state.detailStalled = (state.detailStalled || 0) + 1;
          else state.detailStalled = 0;
          state.lastDetailLayout = layout(ocr);
          if (state.detailStalled >= 3) return await finish('detail_stalled');
          if (!await action('down', scrollAt, 'Capture lower order information')) return await finish('stop_requested');
        }
      } else if (state.phase === 'payment') {
        const complete = page.kind === 'payment' && ocr.lines.some(l => compact(l.text) === '商品总价')
          && ocr.lines.some(l => compact(l.text) === '确定') && ocr.lines.some(l => /合计[¥￥Y]/.test(compact(l.text)));
        if (!complete) {
          state.paymentLoading = (state.paymentLoading || 0) + 1;
          if (state.paymentLoading >= 8) return await finish('payment_loading_review_needed');
          continue;
        }
        const heading = ocr.lines.find(l => compact(l.text) === '金额明细');
        if (!state.paymentPointerCleared) {
          state.paymentPointerCleared = true;
          // The mirrored pointer may cover a price after the sheet opens.
          // Its observed header has empty space to the left of the centered title.
          if (!await action('click', [ocr.width * .08, center(heading)[1]], 'Park pointer in blank payment header')) return await finish('stop_requested');
          continue;
        }
        const order = active(); (order.paymentImages ||= []).push(file); order.paymentCaptured = true;
        state.phase = 'return_payment';
        if (!await action('click', [ocr.width * .919, center(heading)[1]], 'Close read-only amount breakdown')) return await finish('stop_requested');
      } else if (state.phase === 'return_payment') {
        if (page.kind === 'payment') continue;
        if (page.kind !== 'detail') return await finish('unexpected_page');
        state.phase = 'detail';
      } else if (state.phase === 'snapshot') {
        if (page.kind === 'detail') continue;
        if (page.kind !== 'snapshot') return await finish('unexpected_snapshot_page');
        if (!snapshotReady(ocr)) {
          state.snapshotLoading = (state.snapshotLoading || 0) + 1;
          if (state.snapshotLoading >= 8) return await finish('snapshot_loading_review_needed');
          continue; // Preserve the top of the product photo; never scroll loading pages.
        }
        state.snapshotLoading = 0;
        const order = active(); order.snapshotImages.push(file);
        const text = compact(ocr.lines.map(l => l.text).join(' '));
        if (/已选[：:]/.test(text) || ++state.snapshotSteps >= 6) {
          if (!/已选[：:]/.test(text)) order.warnings.push('交易快照未识别出“已选”规格，请核对截图。');
          order.status = 'detail_and_snapshot_saved';
          state.phase = 'return_detail';
          if (!await action('click', back, 'Return from snapshot to order detail')) return await finish('stop_requested');
        } else if (!await action('down', scrollAt, 'Capture snapshot name and selected specification')) return await finish('stop_requested');
      } else if (state.phase === 'return_detail') {
        if (page.kind === 'snapshot') continue;
        if (page.kind !== 'detail') return await finish('unexpected_page');
        state.phase = 'return_list';
        if (!await action('click', back, 'Return from detail to list')) return await finish('stop_requested');
      } else return await finish('unknown_phase');
      await json(manifestPath, state);
    }
    return await finish('batch_limit');
  } catch (error) {
    if (state) { state.status = 'error'; state.error = String(error.message || error); await json(manifestPath, state).catch(() => {}); }
    throw error;
  } finally { await handle.close(); await fs.unlink(lock); }
}

export async function buildDetailsIndex(outputDir) {
  const state = JSON.parse(await fs.readFile(path.join(outputDir, 'details.json'), 'utf8'));
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const orders = state.orders.filter(o => o.detailImages.length && !o.duplicateOf);
  const cards = [];
  for (const o of orders) {
    // Recompute derived fields so old captures do not keep earlier OCR bugs.
    delete o.fields.amount; delete o.fields.amountLabel; delete o.fields.discount; delete o.fields.pageReduction;
    const meaningful = [];
    const seen = new Set();
    for (const file of o.detailImages) {
      if (!/^detail-\d+\.(jpg|png)$/.test(file)) throw new Error('Unexpected image filename');
      const ocr = JSON.parse(await fs.readFile(path.join(outputDir, file.replace(/\.(jpg|png)$/, '.ocr.json')), 'utf8'));
      const fields = readFields(ocr);
      if (fields.amount !== undefined) { o.fields.amount = fields.amount; o.fields.amountLabel = fields.amountLabel; }
      if (fields.pageReduction !== undefined) o.fields.pageReduction = fields.pageReduction;
      const text = compact(ocr.lines.filter(l => l.box[1] > ocr.height * .18).map(l => l.text).join(' '));
      if (/订单编号|全部订单信息|下单时间|数量[x×X：:]|实付款/.test(text) && !seen.has(text)) { meaningful.push(file); seen.add(text); }
    }
    o.displayDetailImages = meaningful; // Raw screenshots remain available in the manifest.
    const status = { detail_and_snapshot_saved: '详情与交易快照已保存', detail_saved: '详情已保存', capturing: '采集中', opening: '待采集' }[o.status] || '待核对';
    const warnings = o.warnings.map(w => w.startsWith('No visible') ? '未见可用交易快照，商品全名和规格仍需核对。' : w.startsWith('Snapshot selection') ? '交易快照未识别出“已选”规格，请核对截图。' : w);
    cards.push(`<section><h2>订单 ${esc(o.fields.number || '待识别')} · ${esc(o.listStatus)}</h2><p>下单 ${esc(o.fields.placedAt || '待补采')} · 页面${esc(o.fields.amountLabel || '金额')} ¥${esc(o.fields.amount ?? '待补采')}（不是已分摊的物品成本） · ${status}</p><p>${warnings.map(esc).join('；')}</p><div class="shots">${[...meaningful, ...o.snapshotImages].map(f => `<a href="${esc(f)}"><img loading="lazy" src="${esc(f)}" alt="订单详情 ${esc(f)}"></a>`).join('')}</div></section>`);
  }
  const runStatus = state.status === 'batch_limit' ? '分批采集中' : state.status === 'list_stalled' ? '列表未响应滚动，已保留进度' : '已暂停，待检查页面';
  const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>京东订单详情</title><style>body{font:16px system-ui;max-width:1500px;margin:30px auto;padding:0 20px;background:#f5f5f5;color:#222}section{background:white;padding:20px;border-radius:12px;margin:20px 0}.shots{display:flex;gap:14px;overflow:auto}.shots a{flex:0 0 320px}img{width:100%}p{line-height:1.6}</style><h1>京东订单详情</h1><p>已打开 ${orders.length} 单，按订单展示详情与可用交易快照。${runStatus}。尚未完成全部历史订单；文字与金额来自 OCR，须核对截图，未写入库存。</p>${cards.join('\n')}</html>`;
  await save(path.join(outputDir, 'index.html.tmp'), html, 'w'); await fs.rename(path.join(outputDir, 'index.html.tmp'), path.join(outputDir, 'index.html'));
  await json(path.join(outputDir, 'orders.json'), orders.map(o => ({ ...o, screenshotsAreEvidence: true, inventoryImported: false })));
  return { orders: orders.length, path: path.join(outputDir, 'index.html') };
}
