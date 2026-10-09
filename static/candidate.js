'use strict';
// Kimi's focused bottom sheet, wired to the production batch draft and merge APIs.
function applyReviewQuantityState(){
 if(!$('review-quantity')||!reviewFocus?.r)return;
 const row=reviewFocus.r,locked=InventoryUI.quantityState(row).locked;
 $('review-precision').disabled=locked||!reviewEditable(reviewFocus.b);
 $('review-unit').disabled=locked||!reviewEditable(reviewFocus.b);
 $('review-quantity').disabled=locked||$('review-precision').value==='unknown'||!reviewEditable(reviewFocus.b);
 $('review-one').disabled=locked||!reviewEditable(reviewFocus.b);
 if($('review-precision').value==='unknown')$('review-quantity').value='';
 enhanceSegments('review-precision');
}
function captureReviewFields(){
 if(!reviewFocus?.r||!$('review-form')||!reviewEditable(reviewFocus.b))return;
 const {b,r}=reviewFocus;
 for(const field of ['name','model','category','notes','condition'])r[field]=$('review-'+field).value;
 r.location_id=$('review-location').value;
 Object.assign(r,InventoryUI.withQuantity(r,{precision:$('review-precision').value,quantity:$('review-quantity').value===''?null:Number($('review-quantity').value),unit:$('review-unit').value}));
 return persistReview(b).catch(()=>{reviewStatus('本机草稿保存失败，请保持页面打开后重试。');return false;});
}
async function closeReview(){
 if(reviewSaving)return;
 if(reviewFocus?.r&&$('review-form')){
  if(await captureReviewFields()===false)return;
  const b=reviewFocus.b;
  // Incomplete numeric input can stay local until the user finishes it.
  const invalid=b.candidates.some(r=>!r.saved&&r.precision!=='unknown'&&(r.quantity===null||!Number.isFinite(Number(r.quantity))));
  if(!invalid){
   reviewSaving=true;
   try{await syncReview(b);}catch(error){reviewStatus(error.message);if(error.status===409){await loadBatchList();reviewFocus=null;$('review-dialog').close();toast('批次已更新，已载入最新内容，请重新核对。');}else{batchMessage('修改已保留在本机：'+error.message);$('review-dialog').close();reviewFocus=null;renderReviewList();}return;}
   finally{reviewSaving=false;}
  }
 }
 $('review-dialog').close();reviewFocus=null;renderReviewList();
}
async function openReview(bid,rid){
 await reviewSyncChain.catch(()=>{});
 const b=reviewBatches.find(batch=>batch.id===bid),r=b?.candidates.find(row=>row.id===rid);
 if(!r||r.saved)return;
 if(linkedCandidate(b,r))return openExistingItem(InventoryUI.linkedItems(b,r)[0].id);
 reviewFocus={b,r};reviewStatus('');
 const history=(r.feedback_history||[]).map(entry=>`<div class="review-history"><strong>你的修改意见</strong><p>${escapeHTML(entry.opinion)}</p><p class="small">原建议：${escapeHTML((entry.before||[]).join('、'))}</p></div>`).join('');
 $('review-detail').innerHTML=`<div class="photo-preview candidate-photos">${r.photos.map(photo=>`<a href="/photos/${escapeHTML(photo)}" target="_blank" rel="noopener"><img src="/photos/${escapeHTML(photo)}" alt="物品来源照片"></a>`).join('')}</div><form id="review-form"><fieldset ${reviewEditable(b)?'':'disabled'}><label>名称<input id="review-name" required maxlength="150" value="${escapeHTML(r.name)}"></label><label>存放位置<select id="review-location">${locationOptions('选择位置',{activeOnly:true,selected:r.location_id})}</select></label><div class="form-grid"><label>数量精度<select id="review-precision"><option value="exact">精确</option><option value="estimate">估计</option><option value="unknown">未知</option></select></label><label>数量<input id="review-quantity" type="number" min="0" step="any" inputmode="decimal" value="${r.quantity??''}"></label><label>单位<input id="review-unit" required maxlength="20" value="${escapeHTML(r.unit)}"></label></div><div class="quick-actions"><button id="review-one" class="chip" type="button">就是 1 件</button></div>${r.quantity_locked?'<p class="quantity-lock-note">多条说明中的数量需要重新核对，本条数量已锁定。</p>':''}<div class="form-grid two"><label>分类<input id="review-category" maxlength="80" list="review-categories" value="${escapeHTML(r.category)}"><datalist id="review-categories"></datalist></label><label>型号<input id="review-model" maxlength="150" value="${escapeHTML(r.model)}"></label></div><label>实物状态<select id="review-condition"><option value="untested">待测试</option><option value="usable">可用</option><option value="broken">损坏</option><option value="disposed">已处理</option><option value="incoming">待发货</option></select></label><label>备注<textarea id="review-notes" maxlength="5000">${escapeHTML(r.notes)}</textarea></label>${typeof attributeCandidateLine==='function'?attributeCandidateLine(r.attributes):''}${history}<div id="review-duplicates"></div><div class="candidate-secondary"><button id="review-split" class="text-button" type="button">拆分一条</button><button id="review-delete" class="text-button danger" type="button">删除此条</button></div><footer class="sheet-footer"><button id="review-close-footer" class="secondary" type="button">关闭</button><button id="review-feedback-button" class="secondary" type="button">识别有误</button><button id="review-confirm" class="primary" type="submit">确认入库</button></footer></fieldset></form>`;
 for(const field of ['location','precision','condition'])$('review-'+field).value=r[field==='location'?'location_id':field];
 enhanceLocationSelect('review-location');applyReviewQuantityState();
 $('review-precision').addEventListener('change',applyReviewQuantityState);
 $('review-one').onclick=()=>{if(r.quantity_locked)return;$('review-precision').value='exact';$('review-quantity').value='1';$('review-unit').value='件';applyReviewQuantityState();captureReviewFields();};
 $('review-form').addEventListener('input',captureReviewFields);$('review-form').addEventListener('change',captureReviewFields);
 $('review-close-footer').onclick=closeReview;
 $('review-feedback-button').onclick=async()=>{
  await captureReviewFields();reviewSaving=true;
  try{await syncReview(b);openFeedback(b,[r.id]);}catch(error){reviewStatus(error.message);}finally{reviewSaving=false;}
 };
 $('review-split').onclick=()=>mutateCandidate('split');$('review-delete').onclick=()=>mutateCandidate('delete');
 $('review-form').onsubmit=async event=>{
  event.preventDefault();if(reviewSaving)return;await captureReviewFields();
  if(r.precision!=='unknown'&&(r.quantity===null||!Number.isFinite(r.quantity)))return reviewStatus('请填写数量或选择未知');
  r.identity='confirmed';
  try{await commitReviews([{b,r}]);$('review-dialog').close();reviewFocus=null;}catch(error){reviewStatus(error.message);}
 };
 if(!reviewEditable(b))reviewStatus('正在后台整理，原照片和建议已保留。');
 if(!$('review-dialog').open)$('review-dialog').showModal();loadCategorySuggestions();
 if(reviewEditable(b))loadReviewDuplicates(b,r);
}
async function mutateCandidate(action){
 if(reviewSaving||!reviewFocus?.r)return;
 await captureReviewFields();const {b,r}=reviewFocus;
 if(action==='delete'&&!confirm('删除这条候选？原照片仍保留在批次中。'))return;
 reviewSaving=true;
 try{
  const copy=structuredClone(b);
  if(action==='delete')copy.candidates=copy.candidates.filter(row=>row.id!==r.id);
  else copy.candidates.push({...structuredClone(r),id:uid(),name:r.name+'（拆分）',quantity:null,precision:'unknown',selected:false,saved:false});
  const saved=await api('/api/batches/'+b.id,{method:'PUT',body:{version:b.version,candidates:copy.candidates}});
  Object.assign(b,saved);reviewDirty.delete(b.id);await store('draft','readwrite',s=>s.delete('batch-review:'+b.id));
  $('review-dialog').close();reviewFocus=null;renderReviewList();toast(action==='delete'?'已删除候选，原照片保留':'已拆分一条，请分别核对数量');
 }catch(error){reviewStatus(error.message);}finally{reviewSaving=false;}
}
