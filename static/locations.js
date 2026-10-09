'use strict';
let locationEdit=null,locationEditBusy=false;
const locationOperations=new Map();

async function openLocationEditor(id){
 try{
  await refresh();
  const location=locations.find(l=>l.id===id);
  if(!location)throw new Error('位置已被删除，请刷新列表');
  locationEdit={...location};
  $('location-edit-name').value=location.name;
  $('location-edit-code').value=location.code;
  $('location-edit-code').disabled=!!location.is_system;
  // The server checks descendants too, including when another client moves them.
  $('location-edit-parent').innerHTML=locationOptions('顶层位置');
  $('location-edit-parent').querySelector(`option[value="${id}"]`)?.remove();
  $('location-edit-parent').value=location.parent_id||'';
  $('location-archive').textContent=location.archived?'取消归档':'归档位置';
  $('location-delete').classList.toggle('hidden',!!location.is_system);
  $('location-archive').classList.toggle('hidden',!!location.is_system);
  $('location-edit-status').textContent=location.archived?'已归档，已有物品仍可查看。':'';
  $('location-label-preview').innerHTML=`<img src="/api/locations/${id}/qr" alt="位置二维码"><div><b>${escapeHTML(location.code)}</b><p>${escapeHTML(pathName(id))}</p></div>`;$('location-edit-dialog').showModal();
 }catch(e){toast(e.message);}
}

async function saveLocation(method,suffix,fields,reason){
 if(locationEditBusy)return;
 const location=locationEdit;
 const payload={...fields,version:location.version,reason};
 const signature=JSON.stringify([location.id,method,suffix,payload]);
 if(!locationOperations.has(signature))locationOperations.set(signature,uid());
 payload.operation_id=locationOperations.get(signature);
 locationEditBusy=true;
 $('location-edit-fields').disabled=true;
 $('location-edit-status').textContent='正在保存…';
 try{
  await api('/api/locations/'+location.id+suffix,{method,body:payload});
  $('location-edit-dialog').close();
  await refresh();
  toast('位置已更新');
 }catch(e){$('location-edit-status').textContent=e.message;}
 finally{locationEditBusy=false;$('location-edit-fields').disabled=false;}
}

$('location-edit-form').onsubmit=e=>{
 e.preventDefault();
 saveLocation('PUT','',{name:$('location-edit-name').value,code:$('location-edit-code').value,
  parent_id:$('location-edit-parent').value||null},'编辑位置');
};
$('location-archive').onclick=()=>saveLocation('POST','/archive',{archived:!locationEdit.archived},
 locationEdit.archived?'取消归档位置':'归档位置');
$('location-delete').onclick=()=>{
 if(confirm('删除位置「'+locationEdit.name+'」？只有空位置可以删除。'))saveLocation('DELETE','',{},'删除空位置');
};
$('location-edit-close').onclick=()=>{if(!locationEditBusy)$('location-edit-dialog').close();};
$('location-edit-dialog').addEventListener('cancel',e=>{if(locationEditBusy)e.preventDefault();});

let locationPrinting=false,locationShowArchived=false,locationPicked=new Set(),locationCreatedCallback=null;
function renderLocations(){
 const totals=InventoryUI.totalCounts(locations),rows=InventoryUI.locationTree(locations).filter(({loc})=>locationShowArchived||!loc.archived);
 const row=({loc,depth})=>`<div class="loc-row ${loc.archived?'archived':''}"><button class="loc-main" data-browse="${loc.id}" data-depth="${Math.min(depth,6)}">${locationPrinting?`<span class="location-print-check">${locationPicked.has(loc.id)?'✓':''}</span>`:''}${locationGlyph(loc)}<span class="loc-name">${escapeHTML(loc.name)}${loc.archived?'（已归档）':''}${!loc.is_system?`<small>${escapeHTML(loc.code)}</small>`:''}</span><span class="loc-count">${totals.get(loc.id)||0}</span></button>${locationPrinting?'':`<button class="loc-more" aria-label="管理 ${escapeHTML(loc.name)}" data-manage-location="${loc.id}">···</button>`}</div>`;
 const group=system=>rows.filter(({loc})=>!!loc.is_system===system).map(row).join('');
 $('location-list').innerHTML=`<div class="loc-list system">${group(true)}</div><div class="loc-list">${group(false)||'<p class="empty">还没有位置，点「新建」开始。</p>'}</div>`;
 $('location-show-archived').classList.toggle('hidden',!locations.some(loc=>loc.archived));
 $('location-show-archived').textContent=locationShowArchived?'隐藏归档':'显示归档';
 $('location-print-mode').textContent=locationPrinting?'取消打印':'打印标签';
 $('location-print-bar').classList.toggle('hidden',!locationPrinting);
 $('location-print-count').textContent=locationPicked.size?`已选 ${locationPicked.size} 个位置`:'点选位置';
 $('location-print-selected').disabled=!locationPicked.size;
 for(const button of $('location-list').querySelectorAll('[data-browse]'))button.onclick=()=>{
  const id=button.dataset.browse;
  if(locationPrinting){locationPicked.has(id)?locationPicked.delete(id):locationPicked.add(id);renderLocations();}
  else browseLocation(id);
 };
 for(const button of $('location-list').querySelectorAll('[data-manage-location]'))button.onclick=()=>openLocationEditor(button.dataset.manageLocation);
}
function browseLocation(id){
 $('filter-location').value=id;$('filter-state').value='';$('search').value='';switchView('find');renderItems();
 const url=new URL(location.href);url.searchParams.set('view','find');url.searchParams.set('location',id);history.replaceState(null,'',url);
}
function showLabel(id){ showLabels([id]); }
function showLabels(ids){
 $('print-area').innerHTML=ids.map(id=>{
  const loc=locations.find(loc=>loc.id===id);
  return `<div class="label-card"><p class="eyebrow">有物 · 位置标签</p><h2>${escapeHTML(loc.code)}</h2><img src="/api/locations/${id}/qr" alt="位置二维码"><h3>${escapeHTML(loc.name)}</h3><p class="muted small">${escapeHTML(pathName(id))}</p></div>`;
 }).join('');
 $('label-dialog').showModal();
}
function openNewLocation({parentId='',onCreated=null}={}){
 locationCreateID=uid();locationCreatedCallback=onCreated;$('location-form').reset();
 fillLocationSelector('parent-location','顶层位置',parentId);
 $('location-create-status').textContent='';$('location-new-dialog').showModal();
}
$('location-form').onsubmit=async event=>{
 event.preventDefault();const button=event.submitter;if(button.disabled)return;button.disabled=true;
 try{
  const loc=await api('/api/locations',{method:'POST',body:{id:locationCreateID,name:$('location-name').value,code:$('location-code').value,parent_id:$('parent-location').value||null}});
  await refresh();$('location-new-dialog').close();locationCreatedCallback?.(loc.id);toast('位置已创建');
 }catch(error){$('location-create-status').textContent=error.message;}
 finally{button.disabled=false;}
};
$('location-new-close').onclick=()=>$('location-new-dialog').close();
$('location-new').onclick=()=>openNewLocation();
$('location-print-mode').onclick=()=>{locationPrinting=!locationPrinting;locationPicked.clear();renderLocations();};
$('location-print-selected').onclick=()=>showLabels([...locationPicked]);
$('location-show-archived').onclick=()=>{locationShowArchived=!locationShowArchived;renderLocations();};
$('location-detail-print').onclick=()=>showLabel(locationEdit.id);
$('location-detail-browse').onclick=()=>{$('location-edit-dialog').close();browseLocation(locationEdit.id);};
