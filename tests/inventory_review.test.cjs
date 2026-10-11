const test = require('node:test')
const assert = require('node:assert/strict')
const core = require('../scripts/inventory_review/core.js')
const a = core.blankAnswer({name: '杯'})
const document = answers => ({answers, manual: []})

test('multiple objects in one photo retain stable IDs, colors, all boxes and current highlight', () => {
  const candidates = [
    {review_id: 'A', number: '1', name: '盒', images: [{photo_id: 'shared', boxes: [[.1,.2,.2,.3]]}]},
    {review_id: 'B', number: '2', name: '杯', images: [{photo_id: 'shared', boxes: [[.6,.2,.2,.3],[.5,.5,.1,.1]]}]},
    {review_id: 'C', images: [{photo_id: 'different', boxes: [[0,0,1,1]]}]},
  ]
  const targets = core.targetsFor(candidates, {}, 'shared', 'B')
  assert.equal(targets.length, 3)
  assert.equal(targets.filter(t => t.active).length, 2)
  assert.equal(core.targetsFor(candidates.slice().reverse(), {}, 'shared', 'B').find(t => t.id === 'A').color, targets[0].color)
  assert.equal(core.targetsFor(candidates, {A: {boxes:{shared: []}}}, 'shared', 'B').length, 2)
  assert.deepEqual(core.boxesFor(candidates[2], {boxes: {shared:[[0,0,1,1]]}}, 'shared'), [])
})
test('bad coordinates are not silently clamped into plausible boxes', () => {
  for (const box of [[.8,0,.4,1], [0,0,0,1], [0,0,NaN,1], [0,0,Infinity,1], [true,0,.1,.1], [0,0,1]]) assert.equal(core.validBox(box), false)
  assert.equal(core.validBox([0,0,1,1]), true)
})
test('blank quantity/unit remain blank draft data', () => {
  assert.equal(core.wireAnswer({...a, precision:'exact', quantity:null, unit:''}).quantity, null)
  assert.equal(core.wireAnswer({...a, unit:'袋'}).unit, '袋')
})
test('saving while typing never replaces the newer edit and rebases it to saved revision', () => {
  const submitted = document({A:a})
  const current = document({A:{...a, notes:'保存中继续输入'}})
  const result = core.finishSave(current, submitted, {...submitted, revision:2})
  assert.equal(result.answers.A.notes, '保存中继续输入')
  assert.equal(result.revision, 2)
  assert.equal(result.dirty, true)
  assert.deepEqual(result.base.answers, submitted.answers)
  assert.equal(core.finishSave(submitted, submitted, {...submitted, revision:2}).dirty, false)
})
test('stale local drafts merge remote additions and independent edits; overlapping fields require choice', () => {
  const base = document({A:a})
  const local = document({A:{...a, notes:'本机备注', name:'本机名字'}})
  const remote = document({A:{...a, name:'服务器名字', unit:'件'}, B:{...a,name:'另一人补充'}})
  const result = core.mergeDrafts(base, local, remote)
  assert.equal(result.answers.A.notes, '本机备注')
  assert.equal(result.answers.A.unit, '件')
  assert.equal(result.answers.B.name, '另一人补充')
  assert.deepEqual(result.conflicts, [{id:'A',field:'name',local:'本机名字',remote:'服务器名字'}])
  assert.equal(core.sameAnswer(a, {...a, choice_label:'无关标签'}), true)
  assert.equal(core.sameAnswer(a, {...a, boxes:{shared:[]}}), false)
})
test('manual split annotations and deletion conflicts survive merging', () => {
  const row = {...a,id:'m-1',parent_review_id:'A',region:'补充'}
  const base = {answers:{},manual:[row]}
  const result = core.mergeDrafts(base, {answers:{},manual:[]}, {answers:{},manual:[{...row,notes:'新备注'}]})
  assert.equal(result.manual[0].notes, '新备注')
  assert.equal(result.conflicts[0].field, '*')
})

test('invalid box text typed during a save still leaves a recoverable dirty draft', () => {
  const submitted = {...document({A:a}),boxInputs:{},mergeConflicts:[]}
  const current = {...submitted,boxInputs:{A:{photo:'unfinished'}}}
  assert.equal(core.finishSave(current, submitted, {...document({A:a}), revision:2}).dirty, true)
})

test('settling a merged draft requires the saved changes, but allows unrelated edits and response labels', () => {
  const before = document({A:a, B:a})
  const merged = document({A:{...a,notes:'恢复的备注'}, B:a})
  assert.equal(core.mergedChangesIncluded(before, merged, before), false)
  assert.equal(core.mergedChangesIncluded(before, merged, document({A:{...a,notes:'覆盖备注'}, B:a})), false)
  assert.equal(core.mergedChangesIncluded(before, merged, document({A:{...a,notes:'恢复的备注',choice_label:'服务端标签'}, B:{...a,unit:'个'}})), true)
  const manual = {...a,id:'m-1',parent_review_id:'A',region:'桌面'}
  const added = {...merged,manual:[manual]}
  assert.equal(core.mergedChangesIncluded(merged, added, merged), false)
  assert.equal(core.mergedChangesIncluded(merged, added, added), true)
  assert.equal(core.mergedChangesIncluded(added, merged, added), false)
  assert.equal(core.mergedChangesIncluded(added, merged, merged), true)
})

test('a merge started during an unrelated save remains an unsaved merge', () => {
  const submitted = {...document({A:a}), mergeSession:null}
  const current = {...submitted, mergeSession:{conflict_id:'draft-1', ready:true}}
  assert.equal(core.finishSave(current, submitted, {...submitted,revision:3}).dirty, true)
})
