'use strict';
// 隐私与内容约束：不得出现旧的「本机模型」表述；收集/核对必须披露云端处理。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('前端不含已被否定的「本机模型」识别表述', () => {
  for (const entry of fs.readdirSync('static', { recursive: true, withFileTypes: true })) {
    if (!entry.isFile() || !/\.(html|js|css)$/.test(entry.name)) continue;
    const file = path.join(entry.parentPath, entry.name);
    assert.doesNotMatch(fs.readFileSync(file, 'utf8'), /本机模型|Mac 本机识别|在这台 Mac 上识别/, file);
  }
});

test('收集页披露照片与说明会发送到云端识别', () => {
  const collect = fs.readFileSync('static/js/views/collect.js', 'utf8');
  assert.match(collect, /照片预览与整批说明会发送到云端模型识别/);
  assert.match(collect, /id="collect-note"/);
});

test('核对页的重新整理披露发送意见与所选建议到云端', () => {
  const review = fs.readFileSync('static/js/views/review.js', 'utf8');
  assert.match(review, /修改意见与所选建议会发送到云端模型/);
});
