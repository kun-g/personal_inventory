'use strict';
// Production review queue. Upload drafts keep their original IndexedDB keys.
let reviewBatches=[],reviewFocus=null,reviewSaving=false,reviewPoll=false,reviewFeedbackNotice=null,reviewTargetBatch=null;
const linkedCandidate=InventoryUI.inStock;
const activeFeedback=b=>(b.feedback||[]).find(j=>['queued','running'].includes(j.status));
let reviewSession=0,reviewWriteBatches=null;
const reviewReady=b=>b.status==='ready'&&!activeFeedback(b);
const reviewBusy=b=>reviewSaving&&(!reviewWriteBatches||reviewWriteBatches.has(b.id));
const reviewEditable=b=>reviewReady(b)&&!reviewBusy(b);
const reviewBusyNotice='操作尚未完成，本批次暂时只读；可以关闭，稍后继续编辑。';
function setReviewSaving(saving,batches=null){
 reviewSaving=saving;reviewWriteBatches=saving&&batches?new Set(batches.map(b=>b.id)):null;renderReviewList();
 if(!saving&&reviewFocus?.r&&$('review-form')&&$('review-dialog').open){
  const b=reviewBatches.find(b=>b.id===reviewFocus.b.id),r=b?.candidates.find(r=>r.id===reviewFocus.r.id&&!r.saved);
  if(!r){reviewFocus=null;$('review-detail').innerHTML='<p>这条候选已更新，请关闭后在列表中核对最新结果。</p>';reviewStatus('');}
  else if(r!==reviewFocus.r){openReview(b.id,r.id);return;}
 }
 applyReviewWriteState();
 if(!saving&&reviewFocus?.r&&$('review-form')&&reviewEditable(reviewFocus.b))loadReviewDuplicates(reviewFocus.b,reviewFocus.r);
}
function applyReviewWriteState(){
 const busy=reviewFocus?.b&&reviewBusy(reviewFocus.b);
 for(const el of $('review-detail').querySelectorAll('button,input,select,textarea')){
  if(el.id==='review-close-footer')continue;
  if(busy){if(!('reviewDisabled' in el.dataset))el.dataset.reviewDisabled=String(el.disabled);el.disabled=true;}
  else if('reviewDisabled' in el.dataset){el.disabled=el.dataset.reviewDisabled==='true';delete el.dataset.reviewDisabled;}
 }
 if(busy)reviewStatus(reviewBusyNotice);
 else if($('review-detail-status').textContent===reviewBusyNotice)reviewStatus('');
 applyReviewQuantityState();
}
function closeReviewSession(session){
 if(session!==reviewSession)return;
 $('review-dialog').close();reviewFocus=null;reviewSession++;
}
function reviewPending(b){return InventoryUI.pending(b);}
function reviewSelected(){return reviewBatches.flatMap(b=>reviewPending(b).filter(r=>r.selected&&reviewEditable(b)).map(r=>({b,r})));}
async function loadBatchList(){
 const rows=await api('/api/batches');
 const local=await Promise.all(rows.map(b=>store('draft','readonly',s=>s.get('batch-review:'+b.id))));
 const previous=JSON.stringify(reviewBatches),next=[];
 for(const [i,b] of rows.entries()){
  const current=reviewBatches.find(row=>row.id===b.id),draft=local[i];
  if(current&&(reviewSyncing.has(b.id)||current.version>b.version||(reviewFocus?.b===current&&$('review-dialog').open&&!reviewBusy(current)))){next.push(current);continue;}
  if(draft&&draft.version!==b.version){
   reviewDirty.delete(b.id);await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));
   toast('批次已由其他操作更新，已载入最新内容。');
  }
  next.push(draft?.version===b.version?Object.assign(current||{},b,draft,{existing_links:b.existing_links,feedback:b.feedback,dismissed_links:b.dismissed_links}):b);
 }
 if(JSON.stringify(next)!==previous||!$('batch-list').children.length){reviewBatches=next;renderReviewList();}
 else reviewBatches=next;
 const feedback=next.flatMap(b=>b.feedback||[]).find(j=>j.id===reviewFeedbackNotice);
 if(feedback?.status==='ready'){batchMessage(`重新整理完成，${feedback.result?.length||0} 条新建议待核对。`);reviewFeedbackNotice=null;}
 else if(feedback?.status==='failed'){batchMessage(InventoryModel.error(feedback,'重新整理未完成，原建议和意见已保留。'));reviewFeedbackNotice=null;}
 for(const b of next)if(local[rows.findIndex(row=>row.id===b.id)]?.version===b.version)reviewDirty.add(b.id);
 const oldDraft=await store('draft','readonly',s=>s.get('active'));const queue=await queueSnapshot();
 $('legacy-draft').classList.toggle('hidden',!oldDraft?.photos?.length&&!oldDraft?.data?.name&&!queue.length);
}
async function openReviewBatch(bid){
 await loadBatchList();
 if(!reviewBatches.some(b=>b.id===bid))throw new Error('原批次不存在，请刷新核对');
 reviewTargetBatch=bid;renderReviewList();switchView('batch');
 const target=[...document.querySelectorAll('[data-review-batch]')].find(el=>el.dataset.reviewBatch===bid);
 if(target){target.scrollIntoView({block:'center'});target.focus({preventScroll:true});}
}
function processingCard(b){
 const failed=b.status==='failed',total=b.photos.length,progress=Math.min(total,b.progress||0);
 return `<div class="proc-card ${failed?'failed':''}" role="status"><div class="proc-strip">${b.photos.slice(0,4).map((photo,index)=>`<img src="/photos/${escapeHTML(photo)}" alt="批次照片" data-photo="${index}">`).join('')}</div><div class="proc-main"><div class="proc-title"><b>${failed?'整理失败':b.status==='queued'?'排队中':b.status==='retrying'?'正在重试':'整理中'}</b><span>${progress}/${total} 张 · ${escapeHTML(pathName(b.location_id))}</span></div>${failed?`<p>${escapeHTML(InventoryModel.error(b,'自动整理未完成'))}</p>`:`<progress value="${Math.max(progress,total*.04)}" max="${total}" aria-label="整理进度"></progress>`}</div><div class="proc-actions">${failed?`<button class="secondary" data-batch-retry="${b.id}">重试</button>`:''}<button class="text-button" data-manual="${b.id}">手动整理</button></div></div>`;
}
function reviewRow(b,r){
 const linked=linkedCandidate(b,r),links=InventoryUI.linkedItems(b,r);
 const action=linked?`data-existing-item="${escapeHTML(links[0].id)}"`:`data-review-open="${r.id}" data-batch="${b.id}"`;
 return `<article class="review-row ${linked?'review-linked':''}">${linked?'':`<label class="review-check-wrap"><input type="checkbox" data-review-select="${r.id}" data-batch="${b.id}" aria-label="选择 ${escapeHTML(r.name)}" ${r.selected?'checked':''} ${reviewEditable(b)?'':'disabled'}></label>`}<button class="review-open" ${action} aria-label="${linked?'打开原物品':'核对'} ${escapeHTML(r.name)}">${r.photos?.length?`<img class="review-thumb" src="/photos/${escapeHTML(r.photos[0])}" alt="" loading="lazy">`:''}<span class="review-row-info"><strong>${escapeHTML(r.name)}</strong><p>${escapeHTML(r.category||'待核对')} · ${escapeHTML(quantityText(r))}</p><small>${escapeHTML(pathName(r.location_id))} · ${r.photos.length} 张照片</small>${typeof attributeCandidateLine==='function'?attributeCandidateLine(r.attributes):''}</span>${linked?'<span class="in-stock-tag">在库</span>':'<span class="review-chevron">›</span>'}</button>${linked?`<button class="text-button dismiss-linked" data-dismiss-candidate="${r.id}" data-batch="${b.id}">从批次移除</button>`:''}${linked&&links.length>1?`<button class="text-button" data-linked-choices="${r.id}" data-batch="${b.id}">另 ${links.length-1} 件</button>`:''}</article>`;
}
function renderReviewList(){
 let html='';
 for(const b of reviewBatches){
  const rows=b.candidates.filter(r=>!r.saved),job=activeFeedback(b),merged=b.candidates.filter(r=>r.saved&&r.merge_id);
  const covered=new Set(rows.flatMap(r=>r.photos));
  const otherLinks=new Map();
  for(const [photo,links] of Object.entries(b.existing_links||{}))if(!covered.has(photo))for(const item of links){
   if((b.dismissed_links||[]).some(link=>link.photo_id===photo&&link.item_id===item.id))continue;
   if(!otherLinks.has(item.id))otherLinks.set(item.id,{...item,photos:[]});otherLinks.get(item.id).photos.push(photo);
  }
  if(b.status==='ready'&&!rows.length&&!job&&!merged.length&&!otherLinks.size&&!(b.feedback||[]).some(j=>j.status==='failed')&&b.id!==reviewTargetBatch)continue;
  html+=`<section class="review-batch" data-review-batch="${b.id}" tabindex="-1">`;
  if(b.id===reviewTargetBatch)html+=`<p class="review-batch-meta">已定位原批次 · ${b.photos.length} 张照片</p>`;
  else html+=`<p class="review-batch-meta">${escapeHTML(new Date(b.created_at).toLocaleString())}</p>`;
  if(b.status!=='ready')html+=processingCard(b);
  if(job)html+=`<div class="panel soft" role="status">正在根据修改意见重新整理…<p>${escapeHTML(job.opinion)}</p></div>`;
  for(const j of (b.feedback||[]).filter(j=>j.status==='failed'))html+=`<div class="panel soft"><strong>重新整理未完成</strong><p>${escapeHTML(InventoryModel.error(j))}</p><p>你的意见：${escapeHTML(j.opinion)}</p><button data-feedback-retry="${j.id}" data-batch="${b.id}" class="secondary">重试</button></div>`;
  html+=rows.map(r=>reviewRow(b,r)).join('');
  for(const item of otherLinks.values())html+=`<article class="review-row review-linked"><button class="review-open" data-existing-item="${escapeHTML(item.id)}"><img class="review-thumb" src="/photos/${escapeHTML(item.photos[0])}" alt=""><span class="review-row-info"><strong>${escapeHTML(item.name)}</strong><small>${item.photos.length} 张照片</small></span><span class="in-stock-tag">在库</span></button><button class="text-button dismiss-linked" data-dismiss-item="${escapeHTML(item.id)}" data-dismiss-photos="${escapeHTML(JSON.stringify(item.photos))}" data-batch="${b.id}">从批次移除</button></article>`;
  for(const row of merged)html+=`<div class="review-undo"><button class="text-button" data-existing-item="${escapeHTML(row.merged_into)}">${escapeHTML(row.name)} · 在库</button><span></span><button class="text-button" data-undo-merge="${row.merge_id}">撤销这次合并</button></div>`;
  html+='</section>';
 }
 $('batch-list').innerHTML=html||'<div class="panel empty">没有待整理物品，照片可以从「收集」添加。</div>';
 const count=InventoryUI.badgeCount(reviewBatches);$('tab-review-badge').textContent=count>99?'99+':String(count);$('tab-review-badge').classList.toggle('hidden',!count);$('tab-review').setAttribute('aria-label',count?`待整理，${count} 件`:'待整理');
 for(const input of document.querySelectorAll('[data-review-select]'))input.onchange=async()=>{const b=reviewBatches.find(b=>b.id===input.dataset.batch);b.candidates.find(r=>r.id===input.dataset.reviewSelect).selected=input.checked;try{await persistReview(b);renderReviewActions();}catch{}};
 for(const button of document.querySelectorAll('[data-review-open]'))button.onclick=()=>openReview(button.dataset.batch,button.dataset.reviewOpen);
 for(const button of document.querySelectorAll('[data-existing-item]'))button.onclick=()=>openExistingItem(button.dataset.existingItem);
 for(const button of document.querySelectorAll('[data-dismiss-candidate],[data-dismiss-item]'))button.onclick=()=>dismissLinkedReview(button);
 for(const button of document.querySelectorAll('[data-linked-choices]'))button.onclick=()=>{
  const b=reviewBatches.find(b=>b.id===button.dataset.batch),r=b.candidates.find(r=>r.id===button.dataset.linkedChoices);
  $('review-detail').innerHTML=InventoryUI.linkedItems(b,r).map(item=>`<button class="secondary full" data-linked-item="${escapeHTML(item.id)}">${escapeHTML(item.name)} · 在库</button>`).join('');
  reviewSession++;reviewFocus=null;reviewStatus('');$('review-dialog').showModal();
  for(const item of $('review-detail').querySelectorAll('[data-linked-item]'))item.onclick=()=>{$('review-dialog').close();openExistingItem(item.dataset.linkedItem);};
 };
 for(const button of document.querySelectorAll('[data-manual]'))button.onclick=async()=>{try{await api('/api/batches/'+button.dataset.manual+'/manual',{method:'POST'});await loadBatchList();}catch(e){batchMessage(e.message);}};
 for(const button of document.querySelectorAll('[data-batch-retry]'))button.onclick=async()=>{button.disabled=true;try{await api('/api/batches/'+button.dataset.batchRetry+'/retry',{method:'POST'});await loadBatchList();}catch(e){button.disabled=false;batchMessage(e.message);}};
 for(const button of document.querySelectorAll('[data-feedback-retry]'))button.onclick=()=>{const b=reviewBatches.find(b=>b.id===button.dataset.batch),j=b.feedback.find(j=>j.id===button.dataset.feedbackRetry);openFeedback(b,j.candidate_ids,j.opinion);};
 for(const button of document.querySelectorAll('[data-undo-merge]'))button.onclick=()=>undoCandidateMerge(button.dataset.undoMerge);
 renderReviewActions();
}
async function openExistingItem(id){try{await refresh();if(items.some(item=>item.id===id))await openItem(id);else toast('该记录已变化，请刷新');}catch(error){toast(error.message);}}
function renderReviewActions(){const n=reviewSelected().length;$('review-selected').textContent=`已选 ${n} 件`;$('review-commit').disabled=!n||reviewSaving;$('review-merge').disabled=n<2||reviewSaving;$('review-actions').classList.toggle('hidden',!n);}
async function persistReview(b){reviewDirty.add(b.id);try{await store('draft','readwrite',s=>s.put(structuredClone(b),'batch-review:'+b.id));}catch(e){batchMessage('本机草稿保存失败，请保持页面打开。');throw e;}}
function reviewStatus(text){$('review-detail-status').textContent=text;}
async function commitReviews(entries){
 if(reviewSaving)return;
 entries=entries.filter(({b,r})=>!r.saved&&!linkedCandidate(b,r)&&reviewEditable(b));if(!entries.length)return;
 setReviewSaving(true,entries.map(({b})=>b));let completed=0;
 await reviewSyncChain.catch(()=>{});
 try{
  const grouped=new Map();for(const {b,r} of entries){if(!grouped.has(b.id))grouped.set(b.id,{b,ids:[]});grouped.get(b.id).ids.push(r.id);}
  for(const {b,ids} of grouped.values()){
   const copy=structuredClone(b);copy.candidates.forEach(r=>{r.selected=ids.includes(r.id);if(r.selected)r.identity='confirmed';});
   const payload={version:copy.version,candidates:copy.candidates};const separate=copy.candidates.filter(r=>r.selected&&r.separate_item).map(r=>r.id);if(separate.length)payload.separate_candidate_ids=separate;const signature=JSON.stringify(payload);
   const key='review-operation:'+b.id,old=await store('draft','readonly',s=>s.get(key));const op=old?.signature===signature?old:{signature,id:uid()};await store('draft','readwrite',s=>s.put(op,key));payload.operation_id=op.id;
   reviewStatus('正在保存到库存…');batchMessage(`正在确认入库，已完成 ${completed} 件…`);
   Object.assign(b,await api('/api/batches/'+b.id+'/commit',{method:'POST',body:payload}));completed+=ids.length;
   reviewDirty.delete(b.id);await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));await store('draft','readwrite',s=>s.delete(key));
  }
  await refresh();await loadBatchList();batchMessage(`${completed} 件已入库，其他物品继续留在待整理。`);
 }catch(e){batchMessage(`${completed} 件已完成；其余未完成：${e.message}`);throw e;}
 finally{setReviewSaving(false);}
}
function openFeedback(b,ids,opinion=''){
 reviewSession++;reviewFocus={b,ids};reviewStatus('');
 $('review-detail').innerHTML=`<h3>让 AI 重新整理</h3><p class="muted">说明哪里不对、希望怎样分类、合并或拆分。原照片与修改意见都会保留，新结果仍需你核对。</p><form id="feedback-form"><label>修改意见<textarea id="feedback-opinion" required maxlength="2000" placeholder="例如：这两张是同一件物品的正反面，请合并。">${escapeHTML(opinion)}</textarea></label><p class="muted small">修改意见和所选建议会发送到云端模型。</p><button class="primary full">提交意见并重新整理</button></form>`;
 const operation=uid();
 $('feedback-form').onsubmit=async e=>{e.preventDefault();if(reviewSaving)return;const opinion=$('feedback-opinion').value.trim();if(!opinion)return;const session=reviewSession;setReviewSaving(true,[b]);try{
  Object.assign(b,await api('/api/batches/'+b.id+'/feedback',{method:'POST',body:{version:b.version,candidate_ids:ids,opinion,operation_id:operation}}));
  await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));closeReviewSession(session);reviewFeedbackNotice=operation;batchMessage('修改意见已保存，后台正在重新整理。');await loadBatchList();
 }catch(err){reviewStatus(err.message);}finally{setReviewSaving(false);}};
 applyReviewWriteState();if(!$('review-dialog').open)$('review-dialog').showModal();
}
$('review-close').onclick=()=>closeReview();
$('review-dialog').addEventListener('cancel',event=>{event.preventDefault();closeReview();});
$('review-refresh').onclick=()=>loadBatchList().catch(e=>batchMessage(e.message));
$('review-commit').onclick=()=>commitReviews(reviewSelected()).catch(()=>{});
$('review-merge').onclick=()=>{const selected=reviewSelected();if(new Set(selected.map(x=>x.b.id)).size!==1)return batchMessage('请先选择同一次收集的物品进行合并；不同次收集请分别核对。');mergeReviewCandidates(selected).catch(error=>batchMessage(error.message));};
$('review-collect').onclick=()=>{switchView('collect');initBatchView();};
$('legacy-draft').onclick=()=>switchView('capture');
for(const view of ['collect','batch'])document.querySelector(`nav [data-view=${view}]`).addEventListener('click',()=>initBatchView());
setInterval(async()=>{if(document.hidden||$('shell').classList.contains('hidden')||$('review-dialog').open||batchBusy||reviewSaving||reviewPoll)return;reviewPoll=true;try{syncDirtyReviews().catch(e=>batchMessage(e.message));await loadBatchList();}catch(e){batchMessage(e.message);}finally{reviewPoll=false;}},4000);

$('organize-existing').onclick=async()=>{
 if(!editItem?.photos.length)return toast('请先添加并保存照片');
 const button=$('organize-existing');button.disabled=true;
 try{await api('/api/batches',{method:'POST',body:{id:uid(),photos:editItem.photos,location_id:editItem.location_id,source_item_id:editItem.id}});$('detail-dialog').close();switchView('batch');await loadBatchList();batchMessage('已开始整理照片中的独立物品，原库存记录继续保留。');}catch(e){toast(e.message);}finally{button.disabled=false;}
};

const reviewDirty=new Set(),reviewSyncing=new Set();
let reviewSyncChain=Promise.resolve();
function syncReview(b){
 const task=async()=>{
  if(!reviewDirty.has(b.id)||!reviewReady(b))return b;
  const signature=JSON.stringify(b.candidates),version=b.version;reviewSyncing.add(b.id);
  try{
   const saved=await api('/api/batches/'+b.id,{method:'PUT',body:{version,candidates:JSON.parse(signature)}});
   const unchanged=signature===JSON.stringify(b.candidates);
   if(unchanged){saved.candidates=saved.candidates.map(row=>Object.assign(b.candidates.find(old=>old.id===row.id)||{},row));Object.assign(b,saved);reviewDirty.delete(b.id);await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));}
   else {b.version=saved.version;await persistReview(b);}
   return b;
  }catch(error){
   if(error.status===409){reviewDirty.delete(b.id);await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));}
   throw error;
  }finally{reviewSyncing.delete(b.id);}
 };
 reviewSyncChain=reviewSyncChain.catch(()=>{}).then(task);return reviewSyncChain;
}
function reportReviewSyncError(error){batchMessage(error.status===409?'批次已更新，请重新打开核对。':'修改已保留在本机：'+error.message);}
async function syncDirtyReviews(){
 for(const b of reviewBatches)if(reviewDirty.has(b.id)&&!reviewSyncing.has(b.id)&&!InventoryUI.incompleteDraft(b)){
  try{await syncReview(b);}catch(error){reportReviewSyncError(error);}
 }
}
async function regroupReview(b,action,ids){
 await syncReview(b);
 const payload={version:b.version,action,candidate_ids:ids},key='review-regroup:'+b.id,signature=JSON.stringify(payload);
 const prior=await store('draft','readonly',s=>s.get(key)),op=prior?.signature===signature?prior:{signature,id:uid()};
 await store('draft','readwrite',s=>s.put(op,key));
 const saved=await api('/api/batches/'+b.id+'/regroup',{method:'POST',body:{...payload,operation_id:op.id}});
 await store('draft','readwrite',s=>s.delete(key));return saved;
}
async function mergeReviewCandidates(selected){
 if(reviewSaving||selected.length<2)return;
 const b=selected[0].b,first=selected[0].r,session=reviewSession;setReviewSaving(true,[b]);
 try{
  const saved=await regroupReview(b,'merge',selected.map(({r})=>r.id));
  Object.assign(b,saved);reviewDirty.delete(b.id);await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));renderReviewList();if(reviewSession===session&&!$('review-dialog').open)openReview(b.id,first.id);
 }finally{setReviewSaving(false);renderReviewActions();}
}
async function dismissLinkedReview(button){
 if(reviewSaving)return;
 const b=reviewBatches.find(row=>row.id===button.dataset.batch);setReviewSaving(true,[b]);button.disabled=true;
 try{
  await syncReview(b);
  const body={version:b.version,operation_id:uid(),...(button.dataset.dismissCandidate?{candidate_id:button.dataset.dismissCandidate}:{item_id:button.dataset.dismissItem,photos:JSON.parse(button.dataset.dismissPhotos)})};
  const saved=await api('/api/batches/'+b.id+'/dismiss-linked',{method:'POST',body});
  Object.assign(b,saved);reviewDirty.delete(b.id);await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));renderReviewList();toast('已从批次移除，库存和原照片保留');
 }catch(error){batchMessage(error.message);button.disabled=false;}finally{setReviewSaving(false);renderReviewActions();}
}
