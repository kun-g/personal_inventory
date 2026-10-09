const {test}=require('node:test');
const assert=require('node:assert/strict');
const ui=require('../static/ui-logic.js');
test('only nonempty, fully linked unsaved candidates are in stock',()=>{
 const b={existing_links:{a:[{id:'item'}],b:[{id:'other'}],empty:[],invalid:[{}]}};
 assert.equal(ui.inStock(b,{photos:['a','b']}),true);
 for(const photos of [[],['a','c'],['empty'],['invalid']])assert.equal(ui.inStock(b,{photos}),false);
 assert.equal(ui.inStock(b,{photos:['a'],saved:true}),false);
 assert.deepEqual(ui.linkedItems(b,{photos:['a','a','b']}),[{id:'item'},{id:'other'}]);
});
test('badge excludes saved and in-stock candidates, includes partially linked and processing candidates',()=>{
 const b={existing_links:{a:[{id:'item'}]},candidates:[{photos:['a']},{photos:['a','b']},{photos:['b'],saved:true},{photos:['c']}]};
 assert.equal(ui.badgeCount([b,{status:'running',candidates:[{photos:['d']}]},{candidates:[]}]),3);
 assert.equal(ui.badgeCount([]),0);
});
test('location totals count records once in each ancestor, including descendants of archived positions',()=>{
 const locs=[{id:'carry',count:2},{id:'cabinet',count:1},{id:'box',parent_id:'cabinet',count:3},{id:'slot',parent_id:'box',count:4,archived:true},{id:'other',count:6}];
 const totals=ui.totalCounts(locs);
 assert.equal(totals.get('cabinet'),8);assert.equal(totals.get('box'),7);assert.equal(totals.get('slot'),4);assert.equal(totals.get('carry'),2);
 assert.equal(ui.isWithin(locs,'slot','cabinet'),true);assert.equal(ui.isWithin(locs,'other','cabinet'),false);
});
test('legacy cycles and missing parents terminate without duplicate rows or counts',()=>{
 const locs=[{id:'a',parent_id:'b',count:1},{id:'b',parent_id:'a',count:2},{id:'c',parent_id:'missing',count:3}];
 assert.equal(ui.totalCounts(locs).get('a'),3);assert.equal(ui.isWithin(locs,'a','missing'),false);
 assert.equal(ui.locationTree(locs).length,3);
});
test('picker orders carry and unlocated before nested storage locations',()=>{
 const locs=[{id:'box',count:0},{id:'slot',parent_id:'box'},{id:'unlocated',is_system:true,system_type:'unlocated'},{id:'carry',is_system:true,system_type:'carry'}];
 assert.deepEqual(ui.locationTree(locs).map(({loc,depth})=>[loc.id,depth]),[['carry',0],['unlocated',0],['box',0],['slot',1]]);
});
test('quantity lock preserves quantity, precision and unit even for programmatic changes',()=>{
 const row={quantity_locked:true,quantity:null,precision:'unknown',unit:'袋'};
 assert.deepEqual(ui.quantityState(row),{locked:true,disabled:true});
 assert.deepEqual(ui.withQuantity(row,{quantity:99,precision:'exact',unit:'件'}),{quantity:null,precision:'unknown',unit:'袋'});
 assert.equal(ui.quantityState({precision:'unknown'}).disabled,true);
 assert.equal(ui.quantityState({precision:'exact'}).disabled,false);
 assert.deepEqual(ui.withQuantity({}, {quantity:99,precision:'unknown',unit:'件'}),{quantity:null,precision:'unknown',unit:'件'});
});
