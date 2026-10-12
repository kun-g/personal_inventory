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

test('type fields do not inherit the computer template', () => {
  const context = vm.createContext({document: {getElementById: () => null}});
  vm.runInContext(fs.readFileSync('static/attributes.js', 'utf8'), context);
  const schema = {
    parameters: {serial_number: {label: '序列号', mask: true}},
    legacy_parameters: {processor: {label: '处理器'}},
    types: {
      鼠标: {parameters: {connection: {label: '连接方式', choices: ['有线', '2.4G', '蓝牙']}}},
      显示器: {parameters: {size: {label: '尺寸'}, resolution: {label: '分辨率'}}},
    },
  };
  assert.deepEqual(Object.keys(context.fieldsFor(schema, '鼠标', {})), ['serial_number', 'connection']);
  assert.deepEqual(Object.keys(context.fieldsFor(schema, '', {})), ['serial_number']);
  assert.deepEqual(Object.keys(context.fieldsFor(schema, '', {parameters: {processor: {value: 'M1'}}})), ['serial_number', 'processor']);
  assert.ok(!Object.keys(context.fieldsFor(schema, '显示器', {})).includes('processor'));
});
