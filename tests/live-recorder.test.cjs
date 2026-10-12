const {test} = require('node:test');
const assert = require('node:assert/strict');
const recorder = require('../static/live-recorder.js');

test('slice mode defaults to timeslice concat and tests can select either mode', () => {
 assert.equal(recorder.SLICE_MODE, 'A');
 assert.equal(recorder.configuredMode(new URLSearchParams('')), 'A');
 assert.equal(recorder.configuredMode(new URLSearchParams('liveSlice=B')), 'B');
 assert.equal(recorder.configuredMode(new URLSearchParams('liveSlice=nope')), 'A');
 assert.equal(recorder.configuredSliceMs(new URLSearchParams('')), recorder.SLICE_MS);
 assert.equal(recorder.configuredSliceMs(new URLSearchParams('liveSliceMs=700')), 700);
});

test('recording status tells the user what is still on this phone', () => {
 assert.equal(recorder.recordStatus({recording: true, pending: 0}), '录制中');
 assert.equal(recorder.recordStatus({recording: true, pending: 2}), '录制中 · 待上传 2 段');
 assert.equal(recorder.recordStatus({recording: false, pending: 3}), '待上传 3 段');
 assert.equal(recorder.recordStatus({uploaded: 4}), '已上传');
 assert.equal(recorder.recordStatus({serverStatus: 'ready'}), '已上传');
 assert.equal(recorder.recordStatus({ending: true, pending: 2}), '还有 2 段没传完，请不要关闭页面');
 assert.equal(recorder.recordStatus({serverStatus: 'concat_failed'}), '拼接失败，片段已保留');
 assert.equal(recorder.recordStatus({failed: true}), '录像未开始，拍照不受影响');
});

test('sequence numbers continue after a refresh and do not reuse a stored segment', () => {
 const first = recorder.takeSequence({nextSequence: 1});
 const second = recorder.takeSequence(first.session);
 assert.deepEqual([first.sequence, second.sequence], [1, 2]);
 const plan = recorder.resumePlan([{sequence: 2}, {sequence: 1}], 1);
 assert.deepEqual(plan.upload, [1, 2]);
 assert.equal(plan.nextSequence, 3);
 assert.equal(recorder.resumePlan([], 4).nextSequence, 4);
});

test('a segment larger than one request stays local', () => {
 assert.equal(recorder.segmentTooLarge(recorder.MAX_SEGMENT_BYTES), false);
 assert.equal(recorder.segmentTooLarge(recorder.MAX_SEGMENT_BYTES + 1), true);
 assert.match(recorder.recordStatus({oversized: true, pending: 1}), /10 MB/);
});

test('missing sequence numbers stay missing until those bytes arrive', () => {
 assert.deepEqual(recorder.missingSequences([1, 3], 3), [2]);
 assert.deepEqual(recorder.missingSequences([1, 2], 2), []);
});

test('mime selection prefers a complete mp4 and still has a webm fallback', () => {
 assert.equal(recorder.pickMime(type => type === 'video/webm'), 'video/webm');
 assert.equal(recorder.pickMime(type => type.startsWith('video/mp4')), 'video/mp4');
 assert.equal(recorder.BITS_PER_SECOND, 2000000);
});
