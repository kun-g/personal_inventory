'use strict';
// The existing review dialog hosts the small merge flow; versions come from its preview.
async function loadReviewDuplicates(b,r){
 const panel=$('review-duplicates');
 try{
  const data=await api(`/api/batches/${b.id}/candidates/${r.id}/duplicates`);
  if(reviewFocus?.r!==r||$('review-duplicates')!==panel||!reviewEditable(b))return;
  panel.innerHTML=data.matches.map(match=>`<div class="panel soft"><strong>疑似重复：${escapeHTML(match.name)}</strong><p class="small">${escapeHTML(match.reasons.join('；'))}</p><button class="secondary" data-merge-target="${match.item_id}">合并到已有物品</button></div>`).join('');
  if(data.matches.length||linkedCandidate(b,r))panel.innerHTML+='<button id="review-separate" type="button" class="secondary">作为同款另一件新建</button> <button id="review-not-same" type="button" class="text-button">不是同一件</button>';
  for(const button of panel.querySelectorAll('[data-merge-target]'))button.onclick=()=>openCandidateMerge(b,r,button.dataset.mergeTarget);
  if($('review-separate'))$('review-separate').onclick=()=>{r.separate_item=true;panel.textContent='将作为另一件实物新建，请核对下方字段后确认入库。';};
  if($('review-not-same'))$('review-not-same').onclick=()=>{panel.querySelectorAll('[data-merge-target]').forEach(button=>button.parentElement.remove());$('review-not-same').remove();reviewStatus('已忽略本次重复提示；复用已关联照片仍需明确选择同款另一件。');};
 }catch(e){if($('review-duplicates')===panel)panel.textContent='重复检查未完成：'+e.message;}
}
function reviewFormCandidate(r){
 const row=structuredClone(r);
 for(const field of ['name','model','category','notes','unit','condition','precision'])row[field]=$('review-'+field).value;
 row.location_id=$('review-location').value;
 if(row.precision!=='unknown'&&$('review-quantity').value==='')throw new Error('请填写数量或选择未知');
 Object.assign(row,InventoryUI.withQuantity(r,{precision:row.precision,quantity:row.precision==='unknown'?null:Number($('review-quantity').value),unit:row.unit}));
 return row;
}
async function openCandidateMerge(b,r,itemId){
 if(reviewSaving)return;
 const session=reviewSession;setReviewSaving(true,[b]);
 try{
  const copy=structuredClone(b),row=reviewFormCandidate(r);
  copy.candidates=copy.candidates.map(candidate=>candidate.id===r.id?row:candidate);
  const saved=await api('/api/batches/'+b.id,{method:'PUT',body:{version:b.version,candidates:copy.candidates}});
  // Keep the visible review state in sync even if fetching the plan fails.
  Object.assign(b,saved);if(reviewSession===session)reviewFocus.r=b.candidates.find(candidate=>candidate.id===r.id);
  reviewDirty.delete(b.id);await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));
  const data=await api(`/api/batches/${b.id}/candidates/${r.id}/duplicates?item_id=${encodeURIComponent(itemId)}`);
  if(reviewSession===session)renderCandidateMerge(b,reviewFocus.r,data);
 }catch(e){reviewStatus(e.message);}
 finally{setReviewSaving(false);}
}
function mergeQuantity(plan,mode){
 const item=plan.item,candidate=plan.candidate_quantity;
 if(mode==='new_item')return '返回核对，按候选数量新建';
 if(mode==='same_item')return quantityText(item);
 if(item.unit!==candidate.unit)return '单位不同，需先返回核对';
 if(item.location_id!==plan.candidate_location_id)return '位置不同，请返回选择已有位置或新建份额';
 const precision=[item.precision,candidate.precision].includes('unknown')?'unknown':[item.precision,candidate.precision].includes('estimate')?'estimate':'exact';
 return quantityText({quantity:precision==='unknown'?null:item.quantity+candidate.quantity,precision,unit:item.unit});
}
function renderCandidateMerge(b,r,data){
 const plan=data.merge_plan,item=plan.item;
 const labels={name:'名称',model:'型号',category:'分类',notes:'备注'};
 $('review-detail').innerHTML=`<h3>合并到 ${escapeHTML(item.name)}</h3><p>位置：${escapeHTML(pathName(item.location_id))}</p>${(plan.warnings||[]).map(w=>`<p class="panel soft">${escapeHTML(w)}</p>`).join('')}<p>${escapeHTML((plan.comparison?.reasons||[]).join('；'))}</p><form id="candidate-merge-form"><label>数量处理<select id="merge-mode"><option value="new_item">可能是另一件：返回核对后新建</option><option value="same_item">同一件物品：数量不变</option><option value="add_stock">又找到同款散装：追加数量</option></select></label><p>合并后数量：<strong id="merge-quantity"></strong></p><p class="small">已有 ${escapeHTML(quantityText(item))}；候选 ${escapeHTML(quantityText(plan.candidate_quantity))}。新位置请新建份额。</p><h4>保留照片（最多 8 张）</h4><p class="small">取消勾选可剔除重复角度，原文件与历史保留。</p><div class="photo-preview">${plan.photos.map(photo=>`<label class="merge-photo"><img src="/photos/${escapeHTML(photo)}" alt="待选择照片"><input type="checkbox" data-merge-photo="${escapeHTML(photo)}" checked>保留</label>`).join('')}</div><p id="merge-photo-count"></p>${plan.conflicts.map(conflict=>`<label>${escapeHTML(labels[conflict.field]||conflict.field)}<select data-merge-choice="${escapeHTML(conflict.field)}"><option value="existing">保留已有：${escapeHTML(conflict.existing)}</option><option value="candidate">采用候选：${escapeHTML(conflict.candidate)}</option></select></label>`).join('')}${typeof attributeCandidateLine==='function'?attributeCandidateLine(plan.candidate_attributes):''}<p class="small">${escapeHTML(plan.attribute_notice)}</p><p class="small">已有空字段会补全；身份、状态和位置沿用已有记录。</p><button id="confirm-candidate-merge" class="primary full" type="submit">确认合并</button><button id="cancel-candidate-merge" class="secondary full" type="button">返回核对</button></form>`;
 reviewStatus('');
 const update=()=>{
  const n=$('review-detail').querySelectorAll('[data-merge-photo]:checked').length;
  $('merge-photo-count').textContent=`已选 ${n} / 8 张`;
  const creating=$('merge-mode').value==='new_item';
  $('confirm-candidate-merge').disabled=!creating&&n>8;
  $('confirm-candidate-merge').textContent=creating?'返回核对并新建另一件':'确认合并';
  $('merge-quantity').textContent=mergeQuantity(plan,$('merge-mode').value);
 };
 for(const input of $('review-detail').querySelectorAll('[data-merge-photo]'))input.onchange=update;
 $('merge-mode').value=plan.suggested_action||'new_item';$('merge-mode').onchange=update;update();
 $('cancel-candidate-merge').onclick=()=>openReview(b.id,r.id);
 $('candidate-merge-form').onsubmit=async event=>{
  event.preventDefault();if(reviewSaving)return;
  if($('merge-mode').value==='new_item'){r.separate_item=true;openReview(b.id,r.id);reviewStatus('已选择另一件，请核对数量后确认入库。');return;}
  const session=reviewSession;setReviewSaving(true,[b]);
  const fields=$('review-detail').querySelectorAll('input,select,button');fields.forEach(el=>el.disabled=true);
  try{
   const choices=Object.fromEntries([...$('review-detail').querySelectorAll('[data-merge-choice]')].map(el=>[el.dataset.mergeChoice,el.value]));
   const payload={version:data.version,candidate_id:r.id,item_id:item.id,item_version:item.version,attribute_version:plan.attribute_version,
    quantity_mode:$('merge-mode').value,photos:[...$('review-detail').querySelectorAll('[data-merge-photo]:checked')].map(el=>el.dataset.mergePhoto),choices,reason:'核对候选后合并到已有物品'};
   const key='candidate-merge-operation:'+b.id+':'+r.id,signature=JSON.stringify(payload),old=await store('draft','readonly',s=>s.get(key));
   const operation=old?.signature===signature?old:{signature,id:uid()};await store('draft','readwrite',s=>s.put(operation,key));
   await api('/api/batches/'+b.id+'/merge',{method:'POST',body:{...payload,operation_id:operation.id}});
   reviewDirty.delete(b.id);await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));await store('draft','readwrite',s=>s.delete(key));
   closeReviewSession(session);await refresh();await loadBatchList();batchMessage('已合并，可在原批次卡片上撤销这次合并。');
  }catch(e){reviewStatus(e.message);}
  finally{setReviewSaving(false);fields.forEach(el=>el.disabled=false);if(reviewSession===session&&$('merge-photo-count'))update();}
 };
}
async function undoCandidateMerge(id){
 if(reviewSaving)return;setReviewSaving(true);
 const key='candidate-merge-undo:'+id;
 try{
  const old=await store('draft','readonly',s=>s.get(key));
  let receipt=null;
  if(old){try{receipt=await api('/api/agent/operations/'+old.id);}catch(e){if(e.status!==404)throw e;}}
  const record=await api('/api/candidate-merges/'+id);
  if(!receipt){
   const operation={id:old?.id||uid()};await store('draft','readwrite',s=>s.put(operation,key));
   await api('/api/candidate-merges/'+id+'/revert',{method:'POST',body:{version:record.version,operation_id:operation.id,reason:'核对页撤销合并'}});
  }
  await store('draft','readwrite',s=>s.delete(key));
  await store('draft','readwrite',s=>s.delete('batch-review:'+record.batch_id));
  await refresh();await loadBatchList();batchMessage('已撤销合并，候选回到待核对。');
 }catch(e){if(e.status===409)await store('draft','readwrite',s=>s.delete(key));batchMessage(e.message);}
 finally{setReviewSaving(false);}
}
