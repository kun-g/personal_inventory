const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const review=fs.readFileSync('static/review.js','utf8');
const duplicates=fs.readFileSync('static/duplicates.js','utf8');
function queue(batches){
 batches=batches.map(b=>({status:'ready',photos:[],created_at:'2026-10-10',...b}));
 const elements={};
 const context=vm.createContext({reviewBatches:batches,reviewTargetBatch:null,InventoryUI:require('../static/ui-logic.js'),
  $:id=>elements[id]??=( {classList:{toggle(){}},setAttribute(){}} ),document:{querySelectorAll:()=>[]},
  reviewPending:b=>b.candidates.filter(r=>!r.saved),activeFeedback:()=>null,reviewEditable:()=>true,
  linkedCandidate:(b,r)=>!r.saved&&r.photos.every(p=>b.existing_links?.[p]?.length),
  escapeHTML:String,pathName:()=>'',quantityText:()=>'',renderReviewActions(){}});
 vm.runInContext(review.slice(review.indexOf('function processingCard(b){'),review.indexOf('function renderReviewActions(){')),context);
 context.renderReviewList();return elements;
}
const candidate=id=>({id,name:'同一目标',saved:true,merged_into:'target',merge_id:'merge-'+id});
for(const crossBatch of [false,true])test(`each merge retains undo entry (${crossBatch?'cross':'same'} batch)`,()=>{
 const batches=crossBatch?[{candidates:[candidate('older')]},{candidates:[candidate('newer')]}]:[{candidates:[candidate('older'),candidate('newer')]}];
 for(const rows of [batches,[...batches].reverse()]){
  const html=queue(rows)['batch-list'].innerHTML;
  assert.equal((html.match(/data-existing-item=/g)||[]).length,2);
  assert.match(html,/data-undo-merge="merge-older"/);assert.match(html,/data-undo-merge="merge-newer"/);
 }
});
test('fully linked photos open inventory without selection or confirmation',()=>{
 const elements=queue([{id:'batch',status:'ready',photos:['photo'],existing_links:{photo:[{id:'target',name:'已有'}]},candidates:[{id:'new',name:'候选',photos:['photo']}]}]);
 assert.equal(elements['tab-review-badge'].textContent,'0');
 assert.match(elements['batch-list'].innerHTML,/>在库</);
 assert.match(elements['batch-list'].innerHTML,/data-existing-item="target"/);
 assert.doesNotMatch(elements['batch-list'].innerHTML,/data-review-open|data-review-select/);
});
function undoHarness(){
 const drafts=new Map(),calls=[],messages=[];
 let version=2,receipt=null,fail=false;
 const context=vm.createContext({reviewSaving:false,uid:()=> 'new-operation',
  store:async(_table,_mode,run)=>run({get:key=>drafts.get(key),put:(v,k)=>drafts.set(k,v),delete:key=>drafts.delete(key)}),
  api:async(url,options)=>{
   calls.push({url,body:options?.body});
   if(url.startsWith('/api/operations/')){if(receipt)return receipt;throw Object.assign(new Error('missing'),{status:404});}
   if(options){if(fail)throw new Error('connection lost');receipt={ok:true};return receipt;}
   return {batch_id:'batch',version};
  },refresh:async()=>{},loadBatchList:async()=>{},batchMessage:m=>messages.push(m)});
 context.setReviewSaving=value=>{context.reviewSaving=value;};
 vm.runInContext(duplicates,context);
 return {context,drafts,calls,messages,setVersion:v=>version=v,setFail:v=>fail=v,setReceipt:r=>receipt=r};
}
test('undo network retry reads fresh version instead of persisted stale version',async()=>{
 const h=undoHarness();h.drafts.set('candidate-merge-undo:merge',{id:'stable',version:1});
 h.setFail(true);await h.context.undoCandidateMerge('merge');
 h.setVersion(3);h.setFail(false);await h.context.undoCandidateMerge('merge');
 const posts=h.calls.filter(c=>c.body);
 assert.deepEqual(posts.map(c=>c.body.version),[2,3]);
 assert.deepEqual(posts.map(c=>c.body.operation_id),['stable','stable']);
 assert.equal(h.drafts.size,0);assert.match(h.messages.at(-1),/已撤销/);
});
test('undo lost response uses persisted operation receipt without a second write',async()=>{
 const h=undoHarness();h.drafts.set('candidate-merge-undo:merge',{id:'committed',version:1});
 h.setReceipt({ok:true});h.setVersion(9);await h.context.undoCandidateMerge('merge');
 assert.equal(h.calls[0].url,'/api/operations/committed');
 assert.equal(h.calls.filter(c=>c.body).length,0);assert.equal(h.drafts.size,0);
 assert.match(h.messages.at(-1),/已撤销/);
});
test('dismissing duplicate hint does not declare a separate physical object',async()=>{
 const candidate={id:'candidate'},batch={id:'batch'},elements={};
 let removed=false;
 elements['review-not-same']={remove(){removed=true;}};
 elements['review-separate']={};
 elements['review-duplicates']={querySelectorAll:()=>[]};
 const context=vm.createContext({$:id=>elements[id],reviewFocus:{r:candidate},api:async()=>({matches:[{item_id:'target',name:'同款',reasons:[]}]}),
  escapeHTML:String,linkedCandidate:()=>true,reviewEditable:()=>true,reviewStatus(){}});
 vm.runInContext(duplicates,context);await context.loadReviewDuplicates(batch,candidate);
 elements['review-not-same'].onclick();assert.equal(candidate.separate_item,undefined);assert.ok(removed);
 elements['review-separate'].onclick();assert.equal(candidate.separate_item,true);
});
