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
