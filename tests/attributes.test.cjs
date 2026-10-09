const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('vm');

test('serial numbers show the last four characters until revealed', () => {
  const context = vm.createContext({document: {getElementById: () => null}});
  vm.runInContext(fs.readFileSync('static/attributes.js', 'utf8'), context);
  assert.equal(context.maskSerial('ABCDEFGH1234'), '•'.repeat(8) + '1234');
  assert.equal(context.maskSerial('1234'), '1234');
  assert.equal(context.maskSerial('12345'), '•2345');
  assert.equal(context.maskSerial(''), '');
  const masks = context.attributeMasks({schemas: {
    phone: {parameters: {serial_number: {mask: true}, color: {mask: false}}},
    book: {parameters: {isbn: {mask: false}}},
  }});
  assert.equal(masks.has('serial_number'), true);
  assert.equal(masks.has('isbn'), false);
  assert.equal(masks.has('color'), false);
});
