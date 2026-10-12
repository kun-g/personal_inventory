'use strict';
// Item detail keeps the production feature panels and photo upload pipeline.
async function openItem(id){editItem=structuredClone(items.find(i=>i.id===id));if(!editItem)return toast('物品不存在，请刷新');$('edit-id').value=id;for(const f of fields)$('edit-'+f).value=editItem[f]??'';$('edit-location').value=editItem.location_id;$('edit-reason').value='';$('edit-conflict').classList.add('hidden');setQuantity('edit-');resetEditPhotos();$('item-history').textContent='加载中';renderItemHero();enhanceLocationSelect('edit-location');enhanceSegments('edit-identity');enhanceSegments('edit-precision');refreshItemSave();if(!$('detail-dialog').open)$('detail-dialog').showModal();loadCategorySuggestions();$('completion-panel').open=false;loadCompletion(id);loadRecognition(id);loadAttributes(id);loadPurchases(id);resetBookLookup();try{const h=await api('/api/items/'+id+'/history');$('item-history').innerHTML=h.map(e=>{const a=JSON.parse(e.after_json),b=e.before_json?JSON.parse(e.before_json):null;return `<div class="history-entry">${escapeHTML(new Date(e.created_at).toLocaleString())}<p>${escapeHTML(e.reason)}</p><p>${b?escapeHTML(quantityText(b)+' → '):''}${escapeHTML(quantityText(a))} · ${escapeHTML(pathName(a.location_id))}</p></div>`;}).join('')||'导入记录尚无后续修改';}catch(e){$('item-history').textContent=e.message;}}

$('edit-form').onsubmit=async e=>{
 e.preventDefault();if(editPhotosBusy)return;
 if(editPhotos.length>8)return editFeedback('照片合并后超过 8 张，请在照片管理中选择删除，再保存。','error');
 if(!$('edit-form').checkValidity()){
  const invalid=$('edit-form').querySelector(':invalid');
  editFeedback('尚未保存：'+(invalid?.closest('label')?.firstChild?.textContent?.trim()||'表单')+'需要检查。'+(invalid?.validationMessage||''),'error');
  invalid?.focus();return;
 }
 lockPhotoEditor(true);editFeedback('正在准备保存…','busy');
 try{
  const payload={id:editItem.id,version:editItem.version,location_id:$('edit-location').value,reason:$('edit-reason').value.trim()||itemChangeReason()};
  for(const f of fields)payload[f]=$('edit-'+f).value;
  if(payload.precision!=='unknown'&&payload.quantity==='')throw new Error('请填写数量');
  payload.quantity=payload.precision==='unknown'?null:Number(payload.quantity);
  payload.photos=await uploadEditPhotos();
  const signature=JSON.stringify(payload);
  if(editItem.editSignature!==signature){editItem.editOperation=uid();editItem.editSignature=signature;}
  payload.operation_id=editItem.editOperation;
  editFeedback('照片上传完成，正在保存物品信息…','busy');
  const saved=await api('/api/items/'+editItem.id,{method:'PUT',body:payload});
  if($('completion-panel').open){
   const categoryChanged=editItem.category!==saved.category;editItem=saved;resetEditPhotos();renderItemHero();refreshItemSave();
   await refresh();loadCompletion(saved.id);loadRecognition(saved.id);if(categoryChanged)loadAttributes(saved.id);
  }else{$('detail-dialog').close();await refresh();}
  toast('修改已保存');
 }catch(err){if(err.status===409)$('edit-conflict').classList.remove('hidden');editFeedback('保存未完成：'+err.message+'。新增照片仍保留在当前表单，请勿刷新或关闭页面。','error');}finally{lockPhotoEditor(false);refreshItemSave();}
};
function renderItemHero() {
 if (!editItem) return;
 $('item-hero').innerHTML = `${itemPhoto(editItem, 'item-hero-picture')}<button class="item-location-tag" type="button">⌑ ${escapeHTML(pathName($('edit-location').value))}</button>`;
 $('item-hero').querySelector('button').onclick = () => openLocationPicker('edit-location');
}
function itemChangeReason() {
 if (!editItem) return '';
 const labels = {name:'名称',model:'型号',category:'分类',identity:'身份',condition:'状态',notes:'备注',unit:'单位',precision:'数量精度',quantity:'数量'};
 const changed = fields.filter(field => String(editItem[field]??'') !== $('edit-'+field).value).map(field => labels[field]);
 if (editItem.location_id !== $('edit-location').value) changed.push('位置');
 if (editPhotosDirty) changed.push('照片');
 return changed.length ? '修改'+changed.join('、') : '';
}
function refreshItemSave() {
 if (!editItem || editPhotosBusy) return;
 const reason = itemChangeReason();
 $('edit-save').disabled = !reason || editPhotos.length > 8;
 if ($('edit-save-status').dataset.state !== 'error') $('edit-save-status').textContent = reason || '没有改动';
 $('edit-reason').placeholder = reason || '没有改动';
 $('edit-save').textContent = $('edit-save-status').dataset.state === 'error' ? '重试保存' : '保存';
 enhanceSegments('edit-precision'); enhanceSegments('edit-identity');
}
$('edit-form').addEventListener('input', refreshItemSave);
$('edit-form').addEventListener('change', refreshItemSave);
$('edit-location').addEventListener('change', renderItemHero);

$('edit-rebase').onclick=async()=>{
 const button=$('edit-rebase');button.disabled=true;
 try{
  const before=editItem,latest=await api('/api/items/'+before.id);
  for(const field of fields)if($('edit-'+field).value===String(before[field]??''))$('edit-'+field).value=latest[field]??'';
  if($('edit-location').value===before.location_id)$('edit-location').value=latest.location_id;
  const merged=InventoryUI.rebasePhotos(before.photos,editPhotos,latest.photos);
  editItem=latest;editPhotos=merged.photos;
  editPhotosDirty=JSON.stringify(editPhotos.map(p=>p.id))!==JSON.stringify(latest.photos);renderEditPhotos();
  $('edit-conflict').classList.add('hidden');setQuantity('edit-');enhanceLocationSelect('edit-location');renderItemHero();
  editFeedback(merged.conflict?'照片合并后超过 8 张：双方新增照片均已保留，请在照片管理中选择删除，再保存。':'已载入最新版本，双方照片变更已合并，请核对后保存',merged.conflict?'error':'idle');refreshItemSave();
  if(merged.conflict){$('detail-photos').closest('details').open=true;$('detail-photos').scrollIntoView({block:'center'});}
 }catch(error){editFeedback(error.message,'error');}finally{button.disabled=false;}
};
