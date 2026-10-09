'use strict';
// Production review queue. Upload drafts keep their original IndexedDB keys.
let reviewBatches=[],reviewFilter='pending',reviewFocus=null,reviewSaving=false,reviewPoll=false,reviewFeedbackNotice=null,reviewTargetBatch=null;
const linkedCandidate=(b,r)=>!r.saved&&r.photos.every(p=>b.existing_links?.[p]?.length);
const activeFeedback=b=>(b.feedback||[]).find(j=>['queued','running'].includes(j.status));
const reviewEditable=b=>b.status==='ready'&&!activeFeedback(b);
function reviewPending(b){return b.candidates.filter(r=>!r.saved&&!linkedCandidate(b,r));}
function reviewSelected(){return reviewBatches.flatMap(b=>reviewPending(b).filter(r=>r.selected&&reviewEditable(b)).map(r=>({b,r})));}
async function loadBatchList(){
 const rows=await api('/api/batches');
 const local=await Promise.all(rows.map(b=>store('draft','readonly',s=>s.get('batch-review:'+b.id))));
 const stale=[];
 const next=rows.map((b,i)=>{const saved=local[i];if(saved&&saved.version===b.version)return {...b,candidates:saved.candidates};if(saved&&JSON.stringify(saved.candidates)!==JSON.stringify(b.candidates))stale.push(b.id);return b;});
 if(stale.length){await Promise.all(stale.map(id=>store('draft','readwrite',s=>s.delete('batch-review:'+id))));const note=$('review-sync');if(note)note.textContent='服务器上的核对内容已更新，列表已改用最新结果。';}
 if(JSON.stringify(next)!==JSON.stringify(reviewBatches)||!$('batch-list').children.length){reviewBatches=next;renderReviewList();}
 const feedback=next.flatMap(b=>b.feedback||[]).find(j=>j.id===reviewFeedbackNotice);
 if(feedback?.status==='ready'){batchMessage(`重新整理完成，${feedback.result?.length||0} 条新建议待核对。`);reviewFeedbackNotice=null;}
 else if(feedback?.status==='failed'){batchMessage(feedback.error||'重新整理未完成，原建议和意见已保留。');reviewFeedbackNotice=null;}
 const oldDraft=await store('draft','readonly',s=>s.get('active'));const queue=await queueSnapshot();
 $('legacy-draft').classList.toggle('hidden',!oldDraft?.photos?.length&&!oldDraft?.data?.name&&!queue.length);
}
async function openReviewBatch(bid){
 await loadBatchList();
 if(!reviewBatches.some(b=>b.id===bid))throw new Error('原批次不存在，请刷新核对');
 reviewTargetBatch=bid;reviewFilter='pending';renderReviewList();switchView('batch');
 const target=[...document.querySelectorAll('[data-review-batch]')].find(el=>el.dataset.reviewBatch===bid);
 if(target){target.scrollIntoView({block:'center'});target.focus({preventScroll:true});}
}
function renderReviewList(){
 let count=0,existing=new Map(),html='';
 for(const b of reviewBatches){
  for(const entries of Object.values(b.existing_links||{}))for(const entry of entries)existing.set(entry.id,entry);
  for(const r of b.candidates.filter(r=>r.saved))existing.set(r.id,{id:r.id,name:r.name});
  const rows=reviewPending(b);count+=rows.length;
  if(reviewFilter!=='pending')continue;
  const job=activeFeedback(b);
  if(b.status==='ready'&&!rows.length&&!job&&!(b.feedback||[]).some(j=>j.status==='failed')&&b.id!==reviewTargetBatch)continue;
  html+=`<section data-review-batch="${b.id}" tabindex="-1">`;
  if(b.id===reviewTargetBatch)html+=`<p class="panel soft">已定位原批次 · ${b.photos.length} 张照片${b.status==='ready'&&!rows.length?' · 已无待核对物品，可在“已在库存”查看关联记录':''}</p>`;
  if(b.status!=='ready'){
   const failed=b.status==='failed',retrying=b.status==='retrying'||(b.status==='running'&&b.attempts>1);
   const title=failed?'自动整理失败':retrying?`正在自动重试（${b.status==='running'?b.attempts-1:b.attempts}/2）`:'照片已保存，后台整理中';
   html+=`<div class="panel soft" role="status"><strong>${title}</strong><p>${b.photos.length} 张照片已保存 · 进度 ${Number(b.progress)||0}/${b.photos.length}</p>${b.error?`<p>${escapeHTML(b.error)}。${failed?`${b.attempts>1?`已自动重试 ${b.attempts-1} 次。`:''}可以重新整理，或直接手动整理。`:'系统会自动继续，无需重新上传。'}</p>`:''}${failed?`<button class="secondary" data-batch-retry="${b.id}">重新整理</button> `:''}<button class="secondary" data-manual="${b.id}">手动整理</button></div>`;
  }
  if(job)html+=`<div class="panel soft" role="status">正在根据修改意见重新整理…<p>${escapeHTML(job.opinion)}</p><span class="small">可以继续处理其他组，结果会自动更新。</span></div>`;
  for(const j of (b.feedback||[]).filter(j=>j.status==='failed'))html+=`<div class="panel soft"><strong>重新整理未完成</strong><p>${escapeHTML(j.error)}</p><p>你的意见：${escapeHTML(j.opinion)}</p><button data-feedback-retry="${j.id}" data-batch="${b.id}" class="secondary">重试</button></div>`;
  html+=rows.map(r=>`<article class="review-row"><input type="checkbox" data-review-select="${r.id}" data-batch="${b.id}" aria-label="选择${escapeHTML(r.name)}" ${r.selected?'checked':''} ${reviewEditable(b)?'':'disabled'}><img src="/photos/${escapeHTML(r.photos[0])}" alt="${escapeHTML(r.name)}" loading="lazy"><div class="review-row-info"><strong>${escapeHTML(r.name)}</strong><p>${r.photos.length} 张照片 · ${escapeHTML(pathName(r.location_id))}</p><small><span>${job?'重新整理中':r.feedback_history?.length?'新建议待核对':escapeHTML(r.category||'待核对')}</span><span>${escapeHTML(quantityText(r))}</span></small></div><button class="text-button" data-review-open="${r.id}" data-batch="${b.id}">核对 ›</button></article>`).join('');
  html+='</section>';
 }
 $('review-summary').textContent=`${count} 件待核对 · ${existing.size} 件已关联库存`;
 const badge=$('nav-review-count');if(badge){badge.textContent=count?String(count):'';badge.classList.toggle('hidden',!count);}
 if(reviewFilter==='existing')html=[...existing.values()].map(r=>`<div class="review-row"><div class="review-row-info"><strong>${escapeHTML(r.name)}</strong><p>照片已关联已有记录</p></div><button class="secondary" data-existing-item="${r.id}">打开原记录</button></div>`).join('');
 $('batch-list').innerHTML=html||'<div class="panel empty">'+(reviewFilter==='existing'?'暂无已关联的库存':'没有待整理物品，照片可以从“收集”添加。')+'</div>';
 $('review-all').classList.toggle('active',reviewFilter==='pending');$('review-existing').classList.toggle('active',reviewFilter==='existing');
 for(const input of document.querySelectorAll('[data-review-select]'))input.onchange=async()=>{const b=reviewBatches.find(b=>b.id===input.dataset.batch);b.candidates.find(r=>r.id===input.dataset.reviewSelect).selected=input.checked;await persistReview(b);scheduleReviewSync(b);renderReviewActions();};
 for(const button of document.querySelectorAll('[data-review-open]'))button.onclick=()=>openReview(button.dataset.batch,button.dataset.reviewOpen);
 for(const button of document.querySelectorAll('[data-existing-item]'))button.onclick=async()=>{try{await refresh();if(items.some(i=>i.id===button.dataset.existingItem))await openItem(button.dataset.existingItem);else toast('该记录已变化，请刷新');}catch(e){toast(e.message);}};
 for(const button of document.querySelectorAll('[data-manual]'))button.onclick=async()=>{try{await api('/api/batches/'+button.dataset.manual+'/manual',{method:'POST'});await loadBatchList();}catch(e){batchMessage(e.message);}};
 for(const button of document.querySelectorAll('[data-batch-retry]'))button.onclick=async()=>{button.disabled=true;try{await api('/api/batches/'+button.dataset.batchRetry+'/retry',{method:'POST'});await loadBatchList();}catch(e){button.disabled=false;batchMessage(e.message);}};
 for(const button of document.querySelectorAll('[data-feedback-retry]'))button.onclick=()=>{const b=reviewBatches.find(b=>b.id===button.dataset.batch),j=b.feedback.find(j=>j.id===button.dataset.feedbackRetry);openFeedback(b,j.candidate_ids,j.opinion);};
 renderReviewActions();
}
function renderReviewActions(){const n=reviewSelected().length;$('review-selected').textContent=`已选 ${n} 件`;$('review-commit').disabled=!n||reviewSaving;$('review-merge').disabled=n<2||reviewSaving;$('review-actions').classList.toggle('hidden',reviewFilter!=='pending');}
async function persistReview(b){try{await store('draft','readwrite',s=>s.put(structuredClone(b),'batch-review:'+b.id));}catch(e){batchMessage('本机草稿保存失败，请保持页面打开。');throw e;}}
const reviewEditGen=new Map();
function candidatesReady(rows){return rows.every(r=>r.saved||(r.unit&&r.location_id&&(r.precision==='unknown'?r.quantity==null:typeof r.quantity==='number'&&!Number.isNaN(r.quantity))));}
function scheduleReviewSync(b){reviewEditGen.set(b.id,(reviewEditGen.get(b.id)||0)+1);}
async function flushReviewSync(id,gen=reviewEditGen.get(id)||0){const b=reviewBatches.find(x=>x.id===id);if(!b||!reviewEditable(b)||reviewSaving||!candidatesReady(b.candidates))return;try{const saved=await api('/api/batches/'+id,{method:'PUT',body:{version:b.version,candidates:b.candidates}});if((reviewEditGen.get(id)||0)!==gen)return;b.version=saved.version;if(!($('review-dialog').open&&reviewFocus?.b?.id===id)){b.candidates=saved.candidates;b.existing_links=saved.existing_links;b.feedback=saved.feedback;b.status=saved.status;b.progress=saved.progress;}await persistReview(b);reviewEditGen.delete(id);}catch(e){const message=e.status===409?`${e.message} 当前编辑仍留在本机。`:e.message;if($('review-dialog').open)reviewStatus(message);else{const note=$('review-sync');if(note)note.textContent=message;}}}
function applyOpenReview(){const {b,r}=reviewFocus||{};if(!b||!r||!$('review-name'))return;for(const f of ['name','model','category','notes','unit','condition','precision'])r[f]=$('review-'+f).value;r.location_id=$('review-location').value;r.quantity=r.precision==='unknown'||$('review-quantity').value===''?null:Number($('review-quantity').value);}
async function splitReviewCandidate(b,r){if(!reviewEditable(b)||reviewSaving)return;applyOpenReview();const created={id:uid(),name:r.name,model:r.model||'',category:r.category||'',notes:'',photos:[...r.photos],location_id:r.location_id,quantity:null,precision:'unknown',unit:r.unit||'件',condition:r.condition||'untested',identity:'pending',selected:false,saved:false};b.candidates.push(created);try{await persistReview(b);}catch(e){b.candidates.pop();return reviewStatus(e.message);}$('review-dialog').close();batchMessage('已拆出一条，数量保持未知。');await flushReviewSync(b.id);renderReviewList();}
async function deleteReviewCandidate(b,r){if(r.saved||!reviewEditable(b)||reviewSaving)return;if(!confirm('删除这条待整理记录？照片仍留在本批。'))return;const index=b.candidates.findIndex(x=>x.id===r.id);const [removed]=b.candidates.splice(index,1);try{await persistReview(b);}catch(e){b.candidates.splice(index,0,removed);return reviewStatus(e.message);}$('review-dialog').close();batchMessage('已从待整理删除。');await flushReviewSync(b.id);renderReviewList();}
function reviewStatus(text){$('review-detail-status').textContent=text;}
function openReview(bid,rid){
 const b=reviewBatches.find(b=>b.id===bid),r=b?.candidates.find(r=>r.id===rid);if(!r)return;
 reviewFocus={b,r};reviewStatus('');
 const history=(r.feedback_history||[]).map(h=>`<div class="review-history"><strong>你的修改意见</strong><p>${escapeHTML(h.opinion)}</p><p class="small">原建议：${escapeHTML((h.before||[]).join('、'))}</p></div>`).join('');
 $('review-detail').innerHTML=`<div class="photo-preview">${r.photos.map(p=>`<a href="/photos/${escapeHTML(p)}" target="_blank" rel="noopener"><img src="/photos/${escapeHTML(p)}" alt="物品来源照片"></a>`).join('')}</div>${history}<form id="review-form"><fieldset ${reviewEditable(b)?'':'disabled'}><label>名称<input id="review-name" required maxlength="150" value="${escapeHTML(r.name)}"></label><label>存放位置<select id="review-location">${locationOptions()}</select></label><div class="form-grid"><label>数量精度<select id="review-precision"><option value="unknown">未知</option><option value="exact">精确</option><option value="estimate">估计</option></select></label><label>数量<input id="review-quantity" type="number" min="0" step="any" value="${r.quantity??''}"></label><label>单位<input id="review-unit" required maxlength="20" value="${escapeHTML(r.unit)}"></label></div><button id="review-one" class="chip" type="button">就是 1 件</button><label>型号<input id="review-model" maxlength="150" value="${escapeHTML(r.model)}"></label><label>分类<input id="review-category" maxlength="80" list="review-categories" value="${escapeHTML(r.category)}"><datalist id="review-categories"></datalist></label><details><summary>实物状态</summary><label>实物状态<select id="review-condition"><option value="untested">待测试</option><option value="usable">可用</option><option value="broken">损坏</option><option value="disposed">已处理</option><option value="incoming">待发货</option></select></label></details><label>识别依据 / 备注<textarea id="review-notes" maxlength="5000">${escapeHTML(r.notes)}</textarea></label><div class="row-actions"><button id="review-split" class="secondary" type="button">拆出一条</button><button id="review-delete" class="text-button" type="button">删除这条</button></div><button id="review-feedback-button" class="secondary" type="button">识别有误，重新整理</button><div class="edit-actions"><button class="primary full" type="submit">确认入库</button></div></fieldset></form>`;
 for(const f of ['location','precision','condition'])$('review-'+f).value=r[f==='location'?'location_id':f];
 $('review-quantity').disabled=r.precision==='unknown';$('review-precision').onchange=()=>{$('review-quantity').disabled=$('review-precision').value==='unknown';if($('review-quantity').disabled)$('review-quantity').value='';};
 const syncFields=()=>{applyOpenReview();persistReview(b).then(()=>scheduleReviewSync(b)).catch(e=>reviewStatus(e.message));};
 $('review-form').addEventListener('input',syncFields);$('review-form').addEventListener('change',syncFields);
 $('review-one').onclick=()=>{$('review-precision').value='exact';$('review-quantity').disabled=false;$('review-quantity').value='1';$('review-unit').value='件';syncFields();};
 $('review-split').onclick=()=>splitReviewCandidate(b,r);$('review-delete').onclick=()=>deleteReviewCandidate(b,r);
 $('review-feedback-button').onclick=()=>openFeedback(b,[r.id]);
 $('review-form').onsubmit=async e=>{e.preventDefault();if(reviewSaving)return;const copy=structuredClone(b);const row=copy.candidates.find(x=>x.id===r.id);for(const f of ['name','model','category','notes','unit','condition','precision'])row[f]=$('review-'+f).value;row.location_id=$('review-location').value;row.quantity=row.precision==='unknown'?null:Number($('review-quantity').value);if(row.precision!=='unknown'&&$('review-quantity').value==='')return reviewStatus('请填写数量或选择未知');row.identity='confirmed';try{await commitReviews([{b:copy,r:row}]);$('review-dialog').close();}catch(e){reviewStatus(e.message);}};
 if(!reviewEditable(b))reviewStatus('正在后台整理，原照片和建议已保留。关闭后可以处理其他物品。');
 if(!$('review-dialog').open)$('review-dialog').showModal();loadCategorySuggestions();
}
async function commitReviews(entries){
 if(reviewSaving)return;reviewSaving=true;renderReviewActions();let completed=0;
 $('review-dialog').querySelectorAll('button,input,select,textarea').forEach(e=>e.disabled=true);
 try{
  const grouped=new Map();for(const {b,r} of entries){if(!grouped.has(b.id))grouped.set(b.id,{b,ids:[]});grouped.get(b.id).ids.push(r.id);}
  for(const {b,ids} of grouped.values()){
   const copy=structuredClone(b);copy.candidates.forEach(r=>{r.selected=ids.includes(r.id);if(r.selected)r.identity='confirmed';});
   const payload={version:copy.version,candidates:copy.candidates};const signature=JSON.stringify(payload);
   const key='review-operation:'+b.id,old=await store('draft','readonly',s=>s.get(key));const op=old?.signature===signature?old:{signature,id:uid()};await store('draft','readwrite',s=>s.put(op,key));payload.operation_id=op.id;
   reviewStatus('正在保存到库存…');batchMessage(`正在确认入库，已完成 ${completed} 件…`);
   await api('/api/batches/'+b.id+'/commit',{method:'POST',body:payload});completed+=ids.length;
   await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));await store('draft','readwrite',s=>s.delete(key));
  }
  await refresh();await loadBatchList();batchMessage(`${completed} 件已入库，其他物品继续留在待整理。`);
 }catch(e){batchMessage(`${completed} 件已完成；其余未完成：${e.message}`);throw e;}
 finally{reviewSaving=false;renderReviewActions();$('review-dialog').querySelectorAll('button,input,select,textarea').forEach(e=>e.disabled=false);if($('review-quantity'))$('review-quantity').disabled=$('review-precision').value==='unknown';}
}
function openFeedback(b,ids,opinion=''){
 reviewFocus={b,ids};reviewStatus('');
 $('review-detail').innerHTML=`<h3>让 AI 重新整理</h3><p class="muted">说明哪里不对、希望怎样分类、合并或拆分。原照片与修改意见都会保留，新结果仍需你核对。</p><form id="feedback-form"><label>修改意见<textarea id="feedback-opinion" required maxlength="2000" placeholder="例如：这两张是同一件物品的正反面，请合并。">${escapeHTML(opinion)}</textarea></label><p class="muted small">修改意见和所选建议会发送到云端模型。</p><button class="primary full">提交意见并重新整理</button></form>`;
 const operation=uid();
 $('feedback-form').onsubmit=async e=>{e.preventDefault();if(reviewSaving)return;const opinion=$('feedback-opinion').value.trim();if(!opinion)return;reviewSaving=true;e.submitter.disabled=true;reviewStatus('正在保存修改意见…');try{
  await api('/api/batches/'+b.id+'/feedback',{method:'POST',body:{version:b.version,candidate_ids:ids,opinion,operation_id:operation}});
  await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));$('review-dialog').close();reviewFeedbackNotice=operation;batchMessage('修改意见已保存，后台正在重新整理。');await loadBatchList();
 }catch(err){reviewStatus(err.message);}finally{reviewSaving=false;e.submitter.disabled=false;}};
 if(!$('review-dialog').open)$('review-dialog').showModal();
}
$('review-close').onclick=async()=>{if(reviewSaving)return;const b=reviewFocus?.b;if(b&&$('review-name')){applyOpenReview();try{await persistReview(b);}catch{/* status already shown */}}$('review-dialog').close();if(b)flushReviewSync(b.id);};
$('review-dialog').addEventListener('cancel',e=>{if(reviewSaving)e.preventDefault();});
$('review-all').onclick=()=>{reviewFilter='pending';renderReviewList();};$('review-existing').onclick=()=>{reviewFilter='existing';renderReviewList();};
$('review-refresh').onclick=()=>loadBatchList().catch(e=>batchMessage(e.message));
$('review-commit').onclick=()=>commitReviews(reviewSelected()).catch(()=>{});
$('review-merge').onclick=()=>{const selected=reviewSelected();if(new Set(selected.map(x=>x.b.id)).size!==1)return batchMessage('请先选择同一次收集的物品进行合并；不同次收集请分别核对。');openFeedback(selected[0].b,selected.map(x=>x.r.id),'这些照片属于同一件实物，请合并为一件；数量保持未知。');};
$('review-collect').onclick=()=>{switchView('collect');initBatchView();};$('collect-location').onclick=()=>switchView('locations');
$('legacy-draft').onclick=()=>switchView('capture');
for(const view of ['collect','batch'])document.querySelector(`nav [data-view=${view}]`).addEventListener('click',()=>initBatchView());
setInterval(async()=>{if(document.hidden||$('view-batch').classList.contains('hidden')||$('review-dialog').open||batchBusy||reviewSaving||reviewPoll)return;reviewPoll=true;try{await loadBatchList();for(const b of reviewBatches)if(reviewEditGen.has(b.id))await flushReviewSync(b.id);}catch(e){batchMessage(e.message);}finally{reviewPoll=false;}},4000);

$('organize-existing').onclick=async()=>{
 if(!editItem?.photos.length)return toast('请先添加并保存照片');
 const button=$('organize-existing');button.disabled=true;
 try{await api('/api/batches',{method:'POST',body:{id:uid(),photos:editItem.photos,location_id:editItem.location_id,source_item_id:editItem.id}});$('detail-dialog').close();switchView('batch');await loadBatchList();batchMessage('已开始整理照片中的独立物品，原库存记录继续保留。');}catch(e){toast(e.message);}finally{button.disabled=false;}
};
