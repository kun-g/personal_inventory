const {test} = require('node:test');
const assert = require('node:assert/strict');
const live = require('../static/live-logic.js');

const hint = {name: '读写器', model_visible: true, missing_evidence: '铭牌', action: '翻过来拍铭牌', capture_suggested: true};

test('overlay marks a visible model and keeps the action', () => {
 assert.equal(live.overlayText(hint), '读写器 ✓ · 铭牌 · 翻过来拍铭牌');
 assert.equal(live.overlayText({...hint, model_visible: false}), '读写器 · 铭牌 · 翻过来拍铭牌');
 assert.equal(live.overlayText({name: '', model_visible: false, missing_evidence: '', action: ''}), '还没看清');
 assert.equal(live.overlayText({degraded: 'timeout', action: '这一帧超时了，已跳过'}), '这一帧超时了，已跳过');
});

test('speech stays off until enabled and does not repeat the same sentence', () => {
 const sentence = live.speechText(hint);
 assert.equal(live.speechText({...hint, degraded: 'timeout', action: '这一帧超时了，已跳过'}), '');
 assert.equal(live.shouldSpeak(false, '', sentence), false);
 assert.equal(live.shouldSpeak(true, '', ''), false);
 assert.equal(live.shouldSpeak(true, '', sentence), true);
 assert.equal(live.shouldSpeak(true, sentence, sentence), false);
 assert.equal(live.shouldSpeak(true, sentence, sentence + ' · 再拍一张标签'), true);
 let previous = '';
 const spoken = [];
 for (const next of [sentence, sentence + ' · 侧面', sentence]) {
  if (live.shouldSpeak(true, previous, next)) spoken.push(next);
  previous = next;
 }
 assert.deepEqual(spoken, [sentence, sentence + ' · 侧面', sentence]);
 assert.equal(live.shouldSpeak(true, sentence, sentence + ' · 侧面', true), false);
 assert.match(live.SPEECH_HELD, /语音播报/);
});

test('the same item name stays in one group and a blank name does not collide with a real one', () => {
 assert.equal(live.groupKey(hint), '读写器');
 assert.equal(live.groupKey({name: '  '}), '未命名');
 assert.equal(live.hintKey(hint), live.hintKey({...hint, capture_suggested: false, possible_matches: [{id: 'x'}]}));
 assert.notEqual(live.hintKey(hint), live.hintKey({...hint, action: '拍一下标签'}));
});

test('auto capture follows the item, and a full batch refuses another still', () => {
 const changed = {...hint, action: '拍一下标签', missing_evidence: '侧面'};
 assert.equal(live.autoCaptureKey(hint), live.autoCaptureKey(changed));
 assert.notEqual(live.hintKey(hint), live.hintKey(changed));
 assert.notEqual(live.autoCaptureKey(hint), live.autoCaptureKey({...hint, name: '转接板'}));
 const limit = Number(require('node:fs').readFileSync('static/batches.js', 'utf8').match(/const BATCH_PHOTO_LIMIT = (\d+)/)[1]);
 assert.equal(live.canTakeStill(limit - 1, limit), true);
 assert.equal(live.canTakeStill(limit, limit), false);
 assert.match(live.FULL_BATCH, /结束/);
 assert.match(live.FULL_BATCH, /删除/);
});

test('each new item is captured once without capture_suggested, and the same item stops at three', () => {
 const frame = (name, seen) => ({name, seen, model_visible: false, missing_evidence: '背面', action: '翻到背面', capture_suggested: false, degraded: ''});
 const first = live.planAutoCapture(live.emptyCapture(1), frame('牙膏', '正面品牌'));
 assert.equal(first.capture, true);
 assert.equal(first.session.pending, true);
 assert.equal(first.committed.shots, 1);
 const held = live.planAutoCapture(first.session, frame('高露洁', '背面规格'));
 assert.equal(held.capture, false);
 const repeat = live.planAutoCapture(first.committed, frame('高露洁', '正面品牌'));
 assert.equal(repeat.capture, false);
 assert.equal(repeat.session.shots, 1);
 assert.equal(repeat.session.itemId, 1);
 const back = live.planAutoCapture(repeat.session, frame('牙膏', '背面规格'));
 assert.equal(back.capture, true);
 const side = live.planAutoCapture(back.committed, frame('高露洁', '侧面日期'));
 assert.equal(side.capture, true);
 assert.equal(side.committed.shots, 3);
 const extra = live.planAutoCapture(side.committed, frame('牙膏', '底部批号'));
 assert.equal(extra.capture, false);
 assert.equal(extra.session.shots, 3);
 const otherName = live.planAutoCapture(extra.session, frame('牙刷', '刷毛'));
 assert.equal(otherName.capture, false);
 assert.equal(otherName.session.itemId, 1);
 const nextItem = live.planAutoCapture(live.emptyCapture(2), frame('牙刷', '刷毛'));
 assert.equal(nextItem.capture, true);
 assert.equal(nextItem.committed.itemId, 2);
 assert.equal(nextItem.committed.shots, 1);
 const unnamed = live.planAutoCapture(live.emptyCapture(3), {...frame('', ''), missing_evidence: '', action: ''});
 assert.equal(unnamed.capture, false);
 const skipped = live.planAutoCapture(nextItem.committed, {name: '杯子', degraded: 'timeout', action: '这一帧超时了，已跳过', capture_suggested: false});
 assert.equal(skipped.capture, false);
 assert.equal(skipped.session.itemId, 2);
 assert.equal(live.captureFeedback(2, 4), '已抓拍 · 第 2 件 · 共 4 张');
 assert.equal(live.captureSummary(2, 4), '当前 2 件 · 4 张');
 assert.equal(live.AUTO_SHOT_LIMIT, 3);
});

test('recognition copy is not shown for a degraded live hint', () => {
 const truncated = '识别结果超过单次输出上限，已被截断。原照片已保留，请减少一次识别的照片或物品数量后重试，也可手动填写。';
 assert.equal(live.overlayText({degraded: 'unavailable', action: truncated}), '这一帧已跳过');
 assert.equal(live.speechText({degraded: 'unavailable', action: truncated}), '');
 assert.equal(live.overlayText({degraded: 'unavailable', action: '这一帧的提示被截断了，已跳过'}), '这一帧的提示被截断了，已跳过');
 assert.doesNotMatch(live.overlayText({degraded: 'timeout', action: '这一帧超时了，已跳过'}), /原照片已保留/);
});

test('a failed delete puts the still back in its original place', () => {
 const groups = [
  {key: '甲', label: '甲', photos: [{id: 'a1'}]},
  {key: '乙', label: '乙', photos: [{id: 'b1'}, {id: 'b2'}]},
 ];
 const middle = live.dropPhoto(groups, '乙', 0);
 assert.deepEqual(middle.groups.map(group => group.photos.map(photo => photo.id)), [['a1'], ['b2']]);
 assert.deepEqual(live.restorePhoto(middle.groups, middle).map(group => group.photos.map(photo => photo.id)), [['a1'], ['b1', 'b2']]);
 const only = live.dropPhoto(groups, '甲', 0);
 assert.equal(only.groups.find(group => group.key === '甲'), undefined);
 const restored = live.restorePhoto(only.groups, only);
 assert.equal(restored[0].key, '甲');
 assert.deepEqual(restored[0].photos.map(photo => photo.id), ['a1']);
 assert.equal(restored[1].key, '乙');
});

test('a hint that returns after the camera stops is ignored', () => {
 assert.equal(live.acceptHint(1, 1, false, true), true);
 assert.equal(live.acceptHint(1, 2, false, true), false);
 assert.equal(live.acceptHint(1, 1, true, true), false);
 assert.equal(live.acceptHint(1, 1, false, false), false);
});

test('enough evidence tells the user the item can be swapped', () => {
 const enough = {name: '牙膏', model_visible: false, missing_evidence: '', action: '', capture_suggested: true};
 assert.equal(live.overlayText(enough), '牙膏 · ✓ 信息够了，可以换下一件');
 assert.equal(live.overlayText({...enough, name: ''}), '✓ 信息够了，可以换下一件');
 assert.equal(live.overlayText({...enough, capture_suggested: false}), '牙膏');
});

test('memory keeps one item when the name grows or switches aliases', () => {
 const front = {name: '牙膏', model_visible: false, missing_evidence: '背面规格', action: '翻到背面', seen: '正面品牌', capture_suggested: false, degraded: ''};
 const first = live.absorbMemory(live.emptyMemory(), front);
 assert.equal(first.memory.name, '牙膏');
 assert.deepEqual(first.memory.seen, ['正面品牌']);
 assert.equal(first.memory.retakeStreak, 1);
 assert.match(live.contextText(first.memory), /连续补拍：1/);
 assert.match(live.contextText(first.memory), /名称：牙膏/);
 assert.match(live.contextText(first.memory), /品牌：已看到/);
 assert.match(live.contextText(first.memory), /已看到：正面品牌/);
 const longer = live.absorbMemory(first.memory, {...front, name: '云南白药牙膏', seen: '背面规格', missing_evidence: '', action: '', capture_suggested: true});
 assert.equal(longer.memory.name, '云南白药牙膏');
 assert.deepEqual(longer.memory.seen, ['正面品牌', '背面规格']);
 assert.equal(longer.memory.retakeStreak, 0);
 assert.match(live.contextText(longer.memory), /规格：已看到/);
 const shorter = live.absorbMemory(longer.memory, {...front, name: '牙膏', seen: ''});
 assert.equal(shorter.memory.name, '云南白药牙膏');
 assert.deepEqual(shorter.memory.seen, ['正面品牌', '背面规格']);
 const other = live.absorbMemory(longer.memory, {name: '牙刷', model_visible: true, missing_evidence: '刷毛', action: '拍刷毛', seen: '刷柄', capture_suggested: false, degraded: ''});
 assert.equal(other.memory.name, '云南白药牙膏');
 assert.deepEqual(other.memory.seen, ['正面品牌', '背面规格', '刷柄']);
 assert.equal(other.memory.modelVisible, true);
 assert.equal(other.memory.retakeStreak, 1);
 assert.match(live.contextText(other.memory), /型号：已看清/);
 assert.match(live.contextText(other.memory), /牙膏/);
 const skipped = live.absorbMemory(other.memory, {degraded: 'timeout', name: '杯子', action: '这一帧超时了，已跳过', seen: '杯身'});
 assert.equal(skipped.memory.name, '云南白药牙膏');
 assert.equal(skipped.memory.retakeStreak, 1);
 assert.equal(live.contextText(live.emptyMemory()), '');
});

test('three consecutive retake hints fall back instead of asking again', () => {
 const hint = {name: '牙膏', model_visible: false, missing_evidence: '背面', action: '翻到背面', seen: '', capture_suggested: false, degraded: ''};
 let memory = live.emptyMemory();
 for (let count = 1; count <= 3; count += 1) {
  const step = live.absorbMemory(memory, hint);
  memory = step.memory;
  assert.equal(step.hint.action, '翻到背面');
  assert.equal(memory.retakeStreak, count);
 }
 const stopped = live.absorbMemory(memory, hint);
 assert.equal(stopped.hint.action, live.FALLBACK_ACTION);
 assert.equal(stopped.hint.missing_evidence, '');
 assert.equal(stopped.hint.capture_suggested, true);
 assert.equal(stopped.memory.retakeStreak, 3);
 assert.match(live.overlayText(stopped.hint), /够用了，可以换下一件，信息不全的回头补/);
});

test('alias names stay on one item so the retake fallback still trips', () => {
 const names = ['牙膏', '高露洁'];
 let memory = live.emptyMemory();
 for (let count = 0; count < 3; count += 1) {
  const step = live.absorbMemory(memory, {name: names[count % 2], model_visible: false, missing_evidence: '背面', action: '翻到背面', seen: '', capture_suggested: false, degraded: ''});
  memory = step.memory;
  assert.equal(step.hint.action, '翻到背面');
 }
 assert.equal(memory.name, '高露洁');
 assert.equal(memory.retakeStreak, 3);
 const stopped = live.absorbMemory(memory, {name: '牙膏', model_visible: false, missing_evidence: '背面', action: '翻到背面', seen: '', capture_suggested: false, degraded: ''});
 assert.equal(stopped.hint.action, live.FALLBACK_ACTION);
 assert.equal(stopped.memory.name, '高露洁');
 assert.equal(stopped.memory.retakeStreak, 3);
});

test('same_item false switches only after two consecutive frames that had context', () => {
 const hint = (same, degraded) => ({same_item: same, degraded: degraded || ''});
 assert.deepEqual(live.noteSameItem(0, hint(false), false), {falseStreak: 0, switchItem: false});
 assert.deepEqual(live.noteSameItem(1, hint(false), false), {falseStreak: 0, switchItem: false});
 assert.deepEqual(live.noteSameItem(0, hint(false), true), {falseStreak: 1, switchItem: false});
 assert.deepEqual(live.noteSameItem(1, hint(false), true), {falseStreak: 0, switchItem: true});
 assert.deepEqual(live.noteSameItem(1, hint(true), true), {falseStreak: 0, switchItem: false});
 assert.deepEqual(live.noteSameItem(1, hint(false, 'timeout'), true), {falseStreak: 0, switchItem: false});
 assert.deepEqual(live.noteSameItem(1, {same_item: 'false'}, true), {falseStreak: 0, switchItem: false});
});

test('photo notes keep the item name and seen evidence', () => {
 const enough = {name: '牙膏', model_visible: false, missing_evidence: '', action: '', capture_suggested: true, seen: '背面规格', degraded: ''};
 assert.match(live.overlayText(enough), /信息够了/);
 assert.equal(live.itemNote('牙膏', ['背面规格']), '牙膏 · 已看到：背面规格');
 assert.equal(live.itemNote('牙膏', []).includes('信息够了'), false);
 assert.equal(live.itemNote('牙膏', ['正面品牌']).includes(live.FALLBACK_ACTION), false);
 assert.equal(live.itemNote('', ['正面品牌']), '已看到：正面品牌');
});

test('context drops control characters and keeps the retake count inside the limit', () => {
 const noisy = live.contextText({name: '牙膏\u0000\u202e', seen: ['正面\u0007品牌'], modelVisible: true, retakeStreak: 2});
 assert.equal(noisy.includes('\u0000'), false);
 assert.equal(noisy.includes('\u202e'), false);
 assert.match(noisy, /名称：牙膏/);
 assert.match(noisy, /型号：已看清/);
 assert.match(noisy, /已看到：正面品牌/);
 const bulky = {
  name: '牙膏',
  seen: Array.from({length: 40}, () => '一二三四五六七八九十一二三四五'),
  modelVisible: false,
  retakeStreak: 3,
 };
 const clipped = live.contextText(bulky);
 assert.equal(clipped.length, live.CONTEXT_LIMIT);
 assert.match(clipped, /^连续补拍：3/);
});

test('batch note and photo summaries stay inside the existing batch limits', () => {
 const groups = [{key: '读写器', label: '读写器 ✓', photos: [{liveNote: '读写器 ✓ · 翻过来拍铭牌'}]}];
 const packed = live.batchText(groups);
 assert.match(packed.note, /边拍边录/);
 assert.match(packed.note, /读写器/);
 assert.equal(packed.photos[0].liveNote, '读写器 ✓ · 翻过来拍铭牌');
 assert.ok(packed.note.length <= live.NOTE_LIMIT);
 const bulky = [{
  key: '很多',
  label: '很多',
  photos: Array.from({length: 8}, () => ({liveNote: '说明'.repeat(800)})),
 }];
 const capped = live.batchText(bulky);
 const total = capped.note.length + capped.photos.reduce((sum, photo) => sum + photo.liveNote.length, 0);
 assert.ok(capped.note.length <= live.NOTE_LIMIT);
 assert.ok(capped.photos.every(photo => photo.liveNote.length <= live.NOTE_LIMIT));
 assert.ok(total <= live.NOTES_TOTAL_LIMIT);
});

test('shared limits match the python sources', () => {
 const fs = require('node:fs');
 function assignment(source, name) {
  const match = source.match(new RegExp('(?:const\\s+)?' + name + '\\s*=\\s*([^\\n;]+)'));
  assert.ok(match, name);
  return match[1].replace(/\s+/g, '');
 }
 const pairs = [
  ['static/live-logic.js', 'inventory/batches/service.py', 'NOTE_LIMIT'],
  ['static/live-logic.js', 'inventory/batches/service.py', 'NOTES_TOTAL_LIMIT'],
  ['static/live-logic.js', 'inventory/live/service.py', 'RETAKE_LIMIT'],
  ['static/live-logic.js', 'inventory/live/prompt.py', 'CONTEXT_LIMIT'],
  ['static/batches.js', 'inventory/batches/service.py', 'BATCH_PHOTO_LIMIT'],
  ['static/live-recorder.js', 'inventory/live/recordings.py', 'MAX_SEGMENT_BYTES'],
 ];
 for (const [jsPath, pyPath, name] of pairs) {
  const js = assignment(fs.readFileSync(jsPath, 'utf8'), name);
  const py = assignment(fs.readFileSync(pyPath, 'utf8'), name);
  assert.equal(js, py, name);
 }
});
