const {test} = require('node:test');
const assert = require('node:assert/strict');
const model = require('../static/model-errors.js');
const messages = require('../inventory/models/messages.json');

for (const reason of ['not_configured', 'timeout', 'network', 'truncated', 'invalid_response', 'unparseable']) {
 test(`model failure selects unchanged message by code/reason: ${reason}`, () => {
  model.configure({name: 'fixture-model', errors: messages});
  assert.equal(model.name(), 'fixture-model');
  assert.equal(model.error({error_code: 'model_unavailable', details: {reason}, error: 'untrusted fallback'}), messages[reason]);
 });
}
test('HTTP and feedback failures preserve status wording and recovery suffix', () => {
 model.configure({errors: messages});
 const job = {error_code: 'model_unavailable', details: {reason: 'http_429', feedback: true}};
 assert.equal(model.error(job), messages.http.replace('{status}', '429') + '原建议与修改意见已保留，可重试或手动修改。');
});
test('legacy tasks, unknown codes and unavailable metadata use the saved message', () => {
 model.configure({errors: messages});
 assert.equal(model.error({error: '旧错误'}), '旧错误');
 assert.equal(model.error({error_code: 'unknown', error: '旧错误'}), '旧错误');
 model.configure({});
 assert.equal(model.error({error_code: 'model_unavailable', details: {reason: 'network'}, error: '已保存的文案'}), '已保存的文案');
});
test('preview and book failures retain their contextual wording', () => {
 model.configure({errors: messages});
 assert.equal(model.error({error_code: 'not_ready', details: {reason: 'preview'}}), messages.preview);
 for (const reason of ['unparseable', 'invalid_output']) {
  assert.equal(model.error({error_code: 'model_unavailable', details: {reason, context: 'book'}}), messages.book_invalid_output);
 }
});
