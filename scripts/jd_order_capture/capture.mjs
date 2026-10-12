/** Run through the built-in computer-use REPL with its bound iPhone app.
 * No mouse/keyboard injection, browser cookies, account API, or inventory writes.
 */
import * as fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import { createHash } from 'node:crypto';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';

const execute = promisify(execFile);
const here = path.dirname(fileURLToPath(import.meta.url));
const compact = text => text.replace(/\s+/g, '');
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const pngSignature = Buffer.from('89504e470d0a1a0a', 'hex');

async function exists(filename) {
  try { await fs.access(filename); return true; }
  catch (error) { if (error.code === 'ENOENT') return false; throw error; }
}

async function durableWrite(filename, data, flag = 'wx') {
  const file = await fs.open(filename, flag, 0o600);
  try { await file.writeFile(data); await file.sync(); }
  finally { await file.close(); }
}

async function atomicJson(filename, value) {
  const temporary = `${filename}.tmp`;
  await durableWrite(temporary, JSON.stringify(value, null, 2) + '\n', 'w');
  await fs.rename(temporary, filename);
}

export async function prepareOCR() {
  const source = path.join(here, 'ocr.swift');
  const digest = hash(await fs.readFile(source)).slice(0, 16);
  const directory = path.join(os.tmpdir(), `inventory-jd-ocr-${digest}`);
  await fs.mkdir(directory, { recursive: true, mode: 0o700 });
  const binary = path.join(directory, 'ocr');
  if (!await exists(binary)) {
    const temporary = `${binary}.${Date.now()}`;
    await execute('/usr/bin/swiftc', ['-O', source, '-o', temporary], { timeout: 120_000 });
    await fs.rename(temporary, binary);
  }
  return async filename => {
    const result = await execute(binary, [filename], { timeout: 20_000, maxBuffer: 4 * 1024 * 1024 });
    return JSON.parse(result.stdout);
  };
}

export function inspectPage(ocr) {
  const { width, height, lines } = ocr;
  if (!(width > 0 && height > 0) || !Array.isArray(lines)) throw new Error('Invalid OCR result');
  const text = compact(lines.map(line => line.text).join('\n'));
  if (/连接中断|连接暂停|无法连接.*镜像|另一台设备.*镜像|iPhone正在使用|iPhone已在使用|连接已结束|解锁.*iPhone/i.test(text)) {
    return { kind: 'disconnected' };
  }
  if (/安全验证|滑块验证|请完成验证|验证码|请先登录|登录京东|允许粘贴|允许这样做|确定删除订单/.test(text)) return { kind: 'needs_user' };
  // Vision may read the magnifier icon as a leading "Q".
  const search = lines.find(line => /^.{0,2}搜索我?的?订单$/u.test(compact(line.text)) && line.box[1] < height * .2);
  const all = lines.find(line => compact(line.text) === '全部' && line.box[1] < height * .25);
  const activeFilter = lines.some(line => /^(待付款|待收货|待使用|已完成|待评价|已取消)$/.test(compact(line.text))
    && line.box[1] > height * .2 && line.box[1] < height * .27 && line.redRatio > .04);
  if (!search || !all || all.redRatio < .04 || activeFilter) return { kind: 'unexpected_page' };
  const body = lines.filter(line => line.box[1] > height * .26 && line.box[1] < height * .97);
  // Include positions so consecutive orders with identical names are not collapsed.
  const fingerprint = hash(JSON.stringify(body.map(line => [compact(line.text), Math.round(line.box[1] / 8)])));
  const expand = body.find(line => /^展开更多订单[⌄∨vV﹀↓]*$/.test(compact(line.text)) && line.confidence >= .9);
  const end = body.find(line => /^(没有更多订单了?|暂无更多订单|已显示全部订单)[。.!！]?$/.test(compact(line.text)));
  const orderControl = body.some(line => /^(再次购买|查看发票|退款\/售后|删除订单|申请退款|修改订单|我要催单|评价晒单|追加评价|钱款去向|卖了换钱|旧机回收|服务助手|补充保障)$/.test(compact(line.text)));
  if (!orderControl && !expand && !end) {
    return { kind: body.some(line => /到手价|暂无更多推荐|PLUS95折|补贴价|先享后付/.test(compact(line.text)))
      ? 'recommendations_review_needed' : 'unexpected_page' };
  }
  const layout = body.filter(line => line.box[1] < height * .85
      && line.box[0] + line.box[2] > width * .26 && compact(line.text).length > 1)
    .map(line => [compact(line.text), line.box[1] / height]);
  return { kind: 'orders', fingerprint, layout, expand, end, width, height };
}

// Ignore a few pixels of iOS overscroll bounce and OCR box jitter; a real 200px
// scroll still changes these positions. Compare text AND location, not names alone.
export function sameViewport(previous, current) {
  if (!previous?.length || !current?.length) return false;
  const offsets = [];
  for (const [text, y] of current) {
    const matches = previous.filter(row => row[0] === text);
    if (matches.length) offsets.push(Math.min(...matches.map(row => Math.abs(row[1] - y))));
  }
  if (offsets.length < Math.min(5, current.length) || offsets.length / Math.max(previous.length, current.length) < .7) return false;
  offsets.sort((a, b) => a - b);
  return offsets[Math.floor(offsets.length * .75)] < .018;
}

/** Bounded batch, so the agent can inspect progress and respond to the user.
 * Reinvoke with the same outputDir to continue. Each screenshot is durable BEFORE any action.
 * A STOP file is checked before every UI input. No automatic reconnect or login clicks.
 */
export async function captureBatch({ app, outputDir, maxScreens = 10, maxTotalScreens = 3000,
  rewind = false, direction = 'down', recognize, progress = () => {}, signal }) {
  if (!app || !path.isAbsolute(outputDir)) throw new Error('Pass a bound cua app and an absolute outputDir');
  if (!Number.isInteger(maxScreens) || maxScreens < 1 || maxScreens > 100) throw new Error('maxScreens must be 1–100');
  if (!Number.isInteger(maxTotalScreens) || maxTotalScreens < 1) throw new Error('Invalid maxTotalScreens');
  if (!['up', 'down'].includes(direction)) throw new Error('direction must be up or down');
  await fs.mkdir(outputDir, { recursive: true, mode: 0o700 });
  const lock = path.join(outputDir, '.capture.lock');
  const handle = await fs.open(lock, 'wx', 0o600).catch(error => {
    if (error.code === 'EEXIST') throw new Error('Capture lock exists: another batch may be running. Do not run concurrently.');
    throw error;
  });
  await handle.writeFile(JSON.stringify({ started: new Date().toISOString() }));
  const manifestPath = path.join(outputDir, 'manifest.json');
  let manifest;
  try {
    recognize ||= await prepareOCR();
    manifest = await exists(manifestPath) ? JSON.parse(await fs.readFile(manifestPath, 'utf8')) : {
      version: 1, scope: 'JD all-orders visible list; not individual order details',
      phase: rewind ? 'rewind' : 'capture', direction, startedAt: new Date().toISOString(),
      topVerified: false, reachedVisibleEnd: false, allAccountHistoryVerified: false,
      orderScreens: 0, nextIndex: 1, sameCount: 0, entries: [],
    };
    if (manifest.version !== 1) throw new Error('Unsupported manifest version');
    delete manifest.error;
    // An interrupted write can leave an unindexed PNG. Preserve it; never overwrite it.
    const saved = (await fs.readdir(outputDir)).map(name => /^screen-(\d+)\.(png|jpg)$/.exec(name)).filter(Boolean);
    manifest.nextIndex = Math.max(manifest.nextIndex, ...saved.map(match => Number(match[1]) + 1));
    if (manifest.reachedVisibleEnd) return manifest;
    const stopped = async () => signal?.aborted || await exists(path.join(outputDir, 'STOP'));
    const finish = async status => {
      manifest.status = status;
      manifest.updatedAt = new Date().toISOString();
      await atomicJson(manifestPath, manifest);
      return manifest;
    };
    for (let count = 0; count < maxScreens; count++) {
      if (await stopped()) return await finish('stop_requested');
      if (manifest.orderScreens >= maxTotalScreens) return await finish('screen_limit');
      await app.getAXState({ emit: false });
      const bytes = Buffer.from(await app.getScreenshot({ emit: false }));
      const extension = bytes.subarray(0, 8).equals(pngSignature) ? 'png'
        : bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff ? 'jpg' : null;
      if (!extension || bytes.length < 32) throw new Error('Screenshot is not a PNG or JPEG');
      const basename = `screen-${String(manifest.nextIndex++).padStart(6, '0')}`;
      const pngPath = path.join(outputDir, `${basename}.${extension}`);
      await durableWrite(pngPath, bytes);
      if (hash(await fs.readFile(pngPath)) !== hash(bytes)) throw new Error('Screenshot readback mismatch');
      const entry = { file: `${basename}.${extension}`, capturedAt: new Date().toISOString(), phase: manifest.phase,
        sha256: hash(bytes), kind: 'pending_ocr', action: null };
      manifest.entries.push(entry);
      await atomicJson(manifestPath, manifest);
      const ocr = await recognize(pngPath);
      await atomicJson(path.join(outputDir, `${basename}.ocr.json`), ocr);
      const page = inspectPage(ocr);
      entry.kind = page.kind;
      if (page.kind !== 'orders') return await finish(page.kind);
      if (manifest.phase === 'capture') manifest.orderScreens++;
      const same = page.fingerprint === manifest.lastFingerprint || sameViewport(manifest.lastLayout, page.layout);
      manifest.sameCount = same ? manifest.sameCount + 1 : 0;
      manifest.lastFingerprint = page.fingerprint;
      manifest.lastLayout = page.layout;
      progress({ file: entry.file, phase: manifest.phase, orderScreens: manifest.orderScreens });
      if (manifest.phase === 'rewind' && manifest.sameCount >= 2) {
        manifest.topVerified = true;
        manifest.phase = 'capture';
        manifest.sameCount = 0;
        manifest.lastFingerprint = null;
        manifest.lastLayout = null;
        await finish('top_reached');
        continue;
      }
      if (manifest.phase === 'rewind' && manifest.entries.filter(row => row.phase === 'rewind').length >= 200) {
        return await finish('rewind_limit');
      }
      if (manifest.phase === 'capture' && (manifest.direction || 'down') === 'down' && page.end) {
        manifest.reachedVisibleEnd = true;
        entry.endText = page.end.text;
        return await finish('visible_list_end');
      }
      if (manifest.phase === 'capture' && manifest.sameCount >= 3) return await finish('stalled_review_needed');
      if (count + 1 === maxScreens || manifest.orderScreens >= maxTotalScreens) {
        return await finish(manifest.orderScreens >= maxTotalScreens ? 'screen_limit' : 'batch_limit');
      }
      // Only the whitelisted, just-observed expand control may be clicked.
      const action = manifest.phase === 'capture' && (manifest.direction || 'down') === 'down' && page.expand
        ? { type: 'expand', at: [page.expand.box[0] + page.expand.box[2] / 2, page.expand.box[1] + page.expand.box[3] / 2] }
        : { type: 'scroll', direction: manifest.phase === 'rewind' ? 'up' : (manifest.direction || 'down'),
          at: [Math.round(page.width * .60), Math.round(page.height * .72)] };
      entry.action = { ...action, state: 'planned' };
      await finish('capturing');
      if (await stopped()) return await finish('stop_requested');
      if (action.type === 'expand') {
        // OCR can take time. Recheck the target immediately before a coordinate click.
        await app.getAXState({ emit: false });
        const verifyBytes = Buffer.from(await app.getScreenshot({ emit: false }));
        const verifyPath = path.join(outputDir, `${basename}.verify.image`);
        await durableWrite(verifyPath, verifyBytes);
        const verifyOCR = await recognize(verifyPath);
        await atomicJson(path.join(outputDir, `${basename}.verify.ocr.json`), verifyOCR);
        const current = inspectPage(verifyOCR);
        if (current.kind !== 'orders' || !current.expand || current.fingerprint !== page.fingerprint) {
          return await finish('page_changed_before_click');
        }
        if (await stopped()) return await finish('stop_requested');
        await app.click(action.at);
      } else await app.scroll(action.at, action.direction, 1);
      entry.action.state = 'sent_unverified';
      // Every input is followed by a fresh observation on the next iteration.
      await atomicJson(manifestPath, manifest);
    }
    return await finish('batch_limit');
  } catch (error) {
    if (manifest) {
      manifest.status = 'error';
      manifest.error = String(error.message || error);
      await atomicJson(manifestPath, manifest).catch(() => {});
    }
    throw error;
  } finally {
    await handle.close();
    await fs.unlink(lock);
  }
}

export async function buildIndex(outputDir) {
  const manifest = JSON.parse(await fs.readFile(path.join(outputDir, 'manifest.json'), 'utf8'));
  const escape = value => String(value).replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
  const cards = [];
  for (const entry of manifest.entries.filter(row => row.kind === 'orders' && row.phase === 'capture')) {
    if (!/^screen-\d+\.(jpg|png)$/.test(entry.file)) throw new Error('Unexpected screenshot filename');
    const ocrName = entry.file.replace(/\.(jpg|png)$/, '.ocr.json');
    const ocr = JSON.parse(await fs.readFile(path.join(outputDir, ocrName), 'utf8'));
    const text = ocr.lines.filter(line => line.box[1] > ocr.height * .26).map(line => line.text).join('\n');
    cards.push(`<article><a href="${entry.file}"><img loading="lazy" src="${entry.file}" alt="${entry.file}"></a><p>${escape(entry.file)}</p><details><summary>本地 OCR 原文</summary><pre>${escape(text)}</pre></details></article>`);
  }
  const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>京东订单截图</title>
<style>body{font:16px system-ui;margin:24px;background:#f5f5f5;color:#222}main{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:20px}article{background:white;padding:12px;border-radius:12px}img{width:100%;height:auto}pre{white-space:pre-wrap;overflow-wrap:anywhere}p{line-height:1.6}</style>
<h1>京东订单截图</h1><p>已保存 ${cards.length} 屏订单列表；含重叠画面，不代表订单数量。状态：${escape(manifest.status)}。${manifest.reachedVisibleEnd ? '已见列表末端提示。' : '尚未确认列表末端。'} 商品名可能截断，多商品订单仍需补采详情。OCR 未经人工校对，未写入库存。</p>${manifest.coverageNote ? `<p>${escape(manifest.coverageNote)}</p>` : ''}<main>${cards.join('\n')}</main></html>`;
  await durableWrite(path.join(outputDir, 'index.html.tmp'), html, 'w');
  await fs.rename(path.join(outputDir, 'index.html.tmp'), path.join(outputDir, 'index.html'));
  return { path: path.join(outputDir, 'index.html'), screenshots: cards.length };
}

// Read-only progress reporting, or a cooperative stop, from an ordinary terminal.
if (typeof process !== 'undefined' && process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [command, output] = process.argv.slice(2);
  if (!['status', 'stop', 'index'].includes(command) || !output) {
    console.error('Usage: node capture.mjs <status|stop|index> <output directory>\nCapture itself runs inside the built-in computer-use REPL.');
    process.exitCode = 2;
  } else if (command === 'stop') {
    await durableWrite(path.join(path.resolve(output), 'STOP'), 'Stop requested\n', 'w');
  } else if (command === 'index') {
    console.log(JSON.stringify(await buildIndex(path.resolve(output)), null, 2));
  } else {
    const { entries, ...summary } = JSON.parse(await fs.readFile(path.join(path.resolve(output), 'manifest.json'), 'utf8'));
    console.log(JSON.stringify({ ...summary, savedScreens: entries.length, lastScreen: entries.at(-1)?.file }, null, 2));
  }
}
