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

function element(attrs, children = []) {
  const node = {
    ...attrs,
    children,
    value: attrs.value || '',
    checked: !!attrs.checked,
    getAttribute: name => attrs[name] ?? null,
    hasAttribute: name => Object.prototype.hasOwnProperty.call(attrs, name),
  };
  node.querySelector = selector => match(node.children, selector)[0] || null;
  node.querySelectorAll = selector => match(node.children, selector);
  return node;
}

function match(children, selector) {
  const found = [];
  for (const child of children) {
    if (selector === '.attribute-review' && child.className === 'attribute-review') found.push(child);
    if (selector === '.custom-parameter' && child.className === 'custom-parameter') found.push(child);
    if (selector === '[data-custom-key]' && child['data-custom-key'] !== undefined) found.push(child);
    if (selector === '[data-custom-value]' && child['data-custom-value'] !== undefined) found.push(child);
    if (selector === '[data-attribute-key]' && child['data-attribute-key'] !== undefined) found.push(child);
    if (selector === '[data-adopt-parameter]' && child['data-adopt-parameter']) found.push(child);
    if (selector === '[data-adopt-exclusive]' && child['data-adopt-exclusive'] !== undefined) found.push(child);
    if (selector === '[data-adopt-capability]' && child['data-adopt-capability']) found.push(child);
    if (selector === '[data-adopt-type]' && child['data-adopt-type'] !== undefined) found.push(child);
    if (selector === '#review-attribute-type' && child.id === 'review-attribute-type') found.push(child);
    if (selector === '#attribute-type' && child.id === 'attribute-type') found.push(child);
    const retained = selector.match(/^\[data-retained-key="(.+)"\]$/);
    if (retained && child['data-retained-key'] === retained[1]) found.push(child);
    const adoptValue = selector.match(/^\[data-adopt-value="(.+)"\]$/);
    if (adoptValue && child['data-adopt-value'] === adoptValue[1]) found.push(child);
    if (child.children) found.push(...match(child.children, selector));
  }
  return found;
}

test('switching away from a custom type keeps its parameters for the retained area', () => {
  const type = element({id: 'attribute-type', value: '显示器'});
  const custom = element({className: 'custom-parameter'}, [
    element({'data-custom-key': '', value: '端口数'}),
    element({'data-custom-value': '', value: '4'}),
  ]);
  const box = element({id: 'attribute-result'}, [type, custom]);
  const context = vm.createContext({
    document: {getElementById: id => id === 'attribute-result' ? box : null},
    $: id => id === 'attribute-result' ? box : null,
    CSS: {escape: value => value},
  });
  vm.runInContext(fs.readFileSync('static/attributes.js', 'utf8'), context);
  context.bindAttributeState({
    category: '电脑与配件/外设',
    document: {capabilities: [], item_type: '扩展坞', parameters: {端口数: {value: '4', source: 'user', confidence: 'confirmed', evidence: ''}}},
  }, {schemas: {'电脑与配件/外设': {
    parameters: {serial_number: {label: '序列号'}},
    types: {
      扩展坞: {custom: true, parameters: {}},
      显示器: {parameters: {size: {label: '尺寸'}}},
    },
  }}});
  const document = context.attributeDocumentFromForm();
  assert.equal(document.item_type, '显示器');
  assert.equal(document.parameters['端口数'].value, '4');
});

test('item type is submitted only when its adoption box is checked', () => {
  const serial = element({'data-adopt-parameter': 'serial_number', checked: true});
  const serialValue = element({'data-adopt-value': 'serial_number', value: 'ABC12345'});
  const typeBox = element({'data-adopt-type': '', checked: false});
  const type = element({id: 'review-attribute-type', value: '鼠标'});
  const review = element({className: 'attribute-review'}, [serial, serialValue, typeBox, type]);
  const form = element({id: 'review-form'}, [review]);
  const context = vm.createContext({
    document: {getElementById: id => id === 'review-form' ? form : null},
    CSS: {escape: value => value},
  });
  vm.runInContext(fs.readFileSync('static/attributes.js', 'utf8'), context);
  const candidate = {attributes: {item_type: '鼠标', parameters: {serial_number: {value: 'ABC12345'}}}};
  context.captureAttributeSelection(candidate);
  assert.equal(candidate.attribute_selection.item_type, undefined);
  assert.equal(candidate.attribute_selection.parameters.serial_number, 'ABC12345');
  assert.equal(candidate.attribute_selection.capabilities.length, 0);
  typeBox.checked = true;
  context.captureAttributeSelection(candidate);
  assert.equal(candidate.attribute_selection.item_type, '鼠标');
});

test('switching to a custom type keeps stored schema fields in the retained area', () => {
  const type = element({id: 'attribute-type', value: '扩展坞'});
  const connection = element({'data-attribute-key': 'connection', value: '有线'});
  const box = element({id: 'attribute-result'}, [type, connection]);
  const schema = {
    parameters: {serial_number: {label: '序列号'}},
    legacy_parameters: {processor: {label: '处理器'}},
    types: {
      鼠标: {parameters: {connection: {label: '连接方式'}}},
      扩展坞: {custom: true, parameters: {}},
    },
  };
  const context = vm.createContext({
    document: {getElementById: id => id === 'attribute-result' ? box : null},
    $: id => id === 'attribute-result' ? box : null,
    CSS: {escape: value => value},
    escapeHTML: value => value,
  });
  vm.runInContext(fs.readFileSync('static/attributes.js', 'utf8'), context);
  const stored = {value: '有线', source: 'user', confidence: 'confirmed', evidence: ''};
  context.bindAttributeState({
    category: '电脑与配件/外设',
    has_schema: true,
    document: {capabilities: [], item_type: '鼠标', parameters: {connection: stored}},
  }, {schemas: {'电脑与配件/外设': schema}});
  const document = context.attributeDocumentFromForm();
  assert.equal(document.item_type, '扩展坞');
  assert.equal(document.parameters.connection.value, '有线');
  assert.equal(document.parameters.connection.source, 'user');
  context.bindAttributeState({
    category: '电脑与配件/外设', has_schema: true, document,
  }, {schemas: {'电脑与配件/外设': schema}});
  context.renderAttributes();
  assert.match(box.innerHTML, /data-retained-key="connection"/);
  assert.equal(box.innerHTML.includes('data-custom-key'), false);
  assert.match(box.innerHTML, /readonly/);
});

test('checking a type-only parameter adopts the item type, and clearing the type clears it', () => {
  const serial = element({'data-adopt-parameter': 'serial_number', checked: true});
  const serialValue = element({'data-adopt-value': 'serial_number', value: 'ABC12345'});
  const layout = element({'data-adopt-parameter': 'layout', 'data-adopt-exclusive': '', checked: false});
  const layoutValue = element({'data-adopt-value': 'layout', value: '87键'});
  const typeBox = element({'data-adopt-type': '', checked: false});
  const type = element({id: 'review-attribute-type', value: '键盘'});
  const review = element({className: 'attribute-review'}, [serial, serialValue, layout, layoutValue, typeBox, type]);
  const form = element({id: 'review-form'}, [review]);
  const context = vm.createContext({
    document: {getElementById: id => id === 'review-form' ? form : null},
    CSS: {escape: value => value},
  });
  vm.runInContext(fs.readFileSync('static/attributes.js', 'utf8'), context);
  layout.checked = true;
  context.applyAttributeAdoptionChange(review, layout);
  assert.equal(typeBox.checked, true);
  const candidate = {attributes: {item_type: '键盘', parameters: {}}};
  context.captureAttributeSelection(candidate);
  assert.equal(candidate.attribute_selection.item_type, '键盘');
  assert.equal(candidate.attribute_selection.parameters.layout, '87键');
  assert.equal(candidate.attribute_selection.parameters.serial_number, 'ABC12345');
  typeBox.checked = false;
  context.applyAttributeAdoptionChange(review, typeBox);
  assert.equal(layout.checked, false);
  assert.equal(serial.checked, true);
  context.captureAttributeSelection(candidate);
  assert.equal(candidate.attribute_selection.item_type, undefined);
  assert.equal(candidate.attribute_selection.parameters.layout, undefined);
  assert.equal(candidate.attribute_selection.parameters.serial_number, 'ABC12345');
});
