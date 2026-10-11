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
