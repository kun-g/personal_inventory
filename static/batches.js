'use strict';
// Keep in lockstep with inventory.batches.service.BATCH_PHOTO_LIMIT.
const BATCH_PHOTO_LIMIT = 20;
function batchPhotoLimit(){return BATCH_PHOTO_LIMIT;}
let batchUpload={id:uid(),photos:[],location_id:'',note:''},batchBusy=false,batchURLs=[],batchLocalChain=Promise.resolve();
const batchMessage=text=>$('batch-feedback').textContent=text;
// Store each photo once; the manifest contains metadata and keys, never all image bytes.
let batchTransfer=null,batchStopped=false,batchRetry=false,batchCurrentPhoto=-1;
let batchStoredKeys=new Set(),batchRestored=false,batchRestorePending=null,batchConflict=null;
function clearBatchConflict(){
 if(batchConflict)$('batch-upload-status').textContent='可重新提交当前草稿。';
 batchConflict=null;$('batch-open-original').classList.add('hidden');
}
function batchControls(){
 for(const id of ['batch-note','batch-location','batch-files','batch-camera','batch-clear','batch-start','batch-open-original'])$(id).disabled=batchBusy||!batchRestored;
 if(typeof document!=='undefined')document.querySelectorAll('[data-batch-remove]').forEach(button=>button.disabled=batchBusy||!batchRestored);
 if(typeof enhanceLocationSelect==='function')enhanceLocationSelect('batch-location');
 $('batch-start').textContent=batchBusy?'正在保存…':batchRetry?`重试（已传 ${batchUpload.photos.filter(p=>p.id).length}/${batchUpload.photos.length}）`:'保存照片并开始整理';
}
function batchDraftError(message){
 $('batch-upload-status').textContent=message;
 $('batch-retry-draft').textContent=batchRestored?'重试保存草稿':'重试读取草稿';
 $('batch-retry-draft').classList.remove('hidden');
}
function persistBatchUpload(){
 if(!batchRestored)return Promise.reject(new Error('照片草稿尚未恢复，请先重试读取；原草稿仍保留'));
 for(const p of batchUpload.photos)if(!p.draftKey)p.draftKey='batch-photo:'+uid();
 const copy={...batchUpload,photos:batchUpload.photos.map(p=>({...p}))};
 batchLocalChain=batchLocalChain.catch(()=>{}).then(async()=>{
  const keep=new Set(copy.photos.map(p=>p.draftKey));
  await store('draft','readwrite',s=>{
   for(const p of copy.photos)if(!batchStoredKeys.has(p.draftKey))s.put(p,p.draftKey);
   for(const key of batchStoredKeys)if(!keep.has(key))s.delete(key);
   return s.put({...copy,photos:copy.photos.map(({bytes,blob,...metadata})=>metadata)},'batch-upload');
  });
  batchStoredKeys=keep;
  $('global-draft').textContent=copy.photos.length?`${copy.photos.length} 张草稿`:'';
  $('global-draft').classList.toggle('hidden',!copy.photos.length);
 });return batchLocalChain;
}
async function restoreBatchUpload(){
 if(batchRestored)return;
 if(batchRestorePending)return batchRestorePending;
 batchRestorePending=(async()=>{
  const saved=await store('draft','readonly',s=>s.get('batch-upload'));
  if(saved){
   const keys=new Set();
   saved.photos=await Promise.all(saved.photos.map(async p=>{
    if(!p.draftKey||p.bytes||p.blob)return p; // Migrate the earlier inline draft on its next save.
    const body=await store('draft','readonly',s=>s.get(p.draftKey));
    if(!body)throw new Error('照片草稿读取失败，请重试；原草稿仍保留');
    keys.add(p.draftKey);return {...body,...p};
   }));
   batchStoredKeys=keys;batchUpload={note:'',...saved};
  }
  batchRestored=true;
 })();
 try{await batchRestorePending;}finally{batchRestorePending=null;batchControls();}
}
function renderRecoveredNote(){
 $('batch-recovered-note').value=batchUpload.recovered_note||'';
 $('batch-recovered').classList.toggle('hidden',!batchUpload.recovered_note);
}
async function resetBatchUpload(savedPhotos,recoveredNote=''){
 if(!Array.isArray(savedPhotos))throw new Error('无法确认原批次照片，草稿仍保留');
 const photos=batchUpload.photos.filter(p=>!p.id||!savedPhotos.includes(p.id));
 const recovered=[batchUpload.recovered_note,recoveredNote].filter(Boolean).join('\n\n');
 batchUpload={id:uid(),photos,location_id:batchUpload.location_id,note:'',recovered_note:recovered};
 $('batch-note').value='';renderBatchPhotos();renderRecoveredNote();
 await persistBatchUpload();
}
function renderBatchPhotos(){
 batchURLs.forEach(URL.revokeObjectURL);batchURLs=[];
 $('batch-photo-draft').innerHTML=batchUpload.photos.map((p,n)=>{const src=p.id?'/photos/'+p.id:URL.createObjectURL(photoBlob(p));if(!p.id)batchURLs.push(src);return `<div class="photo-wrap" data-batch-photo="${n}"><img src="${escapeHTML(src)}" alt="批次照片 ${n+1}" loading="lazy" decoding="async"><span class="photo-transfer-state">${p.id?'✓ 已保存':n===batchCurrentPhoto?'上传中':'本机'}</span><button type="button" data-batch-remove="${n}" aria-label="移除批次照片 ${n+1}" ${batchBusy?'disabled':''}>×</button></div>`;}).join('');
 $('collect-photos').classList.toggle('has-photos',!!batchUpload.photos.length);
 $('batch-picker-label').textContent=batchUpload.photos.length?'相册':'从相册添加';$('batch-clear').classList.toggle('hidden',!batchUpload.photos.length);
 $('collect-photo-count').textContent=`${batchUpload.photos.length} / ${BATCH_PHOTO_LIMIT} 张 · 重复照片会跳过`;
 document.querySelectorAll('[data-batch-remove]').forEach(button=>button.onclick=async()=>{if(batchBusy||!batchRestored)return;clearBatchConflict();batchUpload.photos.splice(Number(button.dataset.batchRemove),1);renderBatchPhotos();try{await persistBatchUpload();}catch{batchDraftError('移除照片尚未保存，请重试保存草稿');}});
 $('batch-upload-status').textContent=`已选 ${batchUpload.photos.length} / ${BATCH_PHOTO_LIMIT} 张，照片草稿保留在本机`;
 $('global-draft').textContent=batchUpload.photos.length?`${batchUpload.photos.length} 张草稿`:'';
 $('global-draft').classList.toggle('hidden',!batchUpload.photos.length);
}
function renderBatchProgress(index, fraction=0, processing=false){
 const total=batchUpload.photos.length,done=batchUpload.photos.filter(p=>p.id).length;
 $('batch-progress').value=total?Math.min(100,(done+fraction)/total*100):0;
 $('batch-progress-label').textContent=processing?`照片 ${index+1}/${total} 已发送，等待保存`:`上传中 ${done}/${total} 张 · ${Math.floor($('batch-progress').value)}%`;
}
$('batch-stop').onclick=()=>{batchStopped=true;batchTransfer?.cancel();};
async function addBatchPhotos(e){
 if(batchBusy||!batchRestored)return;const files=[...e.target.files];if(!files.length)return;batchBusy=true;
 batchControls();
 const originalCount=batchUpload.photos.length;let duplicates=0;
 try{
  for(const file of files)validatePhotos([file],0);
  for(let n=0;n<files.length;n++){
   $('batch-upload-status').textContent=`已接收选择，正在准备第 ${n+1} / ${files.length} 张照片；已保留 ${batchUpload.photos.length-originalCount} 张。`;
   // Yield before each large read so mobile Safari can paint the status and react.
   await new Promise(resolve=>setTimeout(resolve,0));
   const photo=await snapshotBatchPhoto(files[n]);
   if(batchUpload.photos.some(p=>samePhotoBytes(p,photo))){duplicates++;continue;}
   if(batchUpload.photos.length>=BATCH_PHOTO_LIMIT)throw new Error(`每批最多保留 ${BATCH_PHOTO_LIMIT} 张照片，请先保存这一批`);
   clearBatchConflict();batchUpload.photos.push(photo);
   try{await persistBatchUpload();}catch(error){batchUpload.photos.pop();throw new Error('本机存储不足或不可用。前面已保存的照片仍保留，请先上传这一批');}
  }
  e.target.value='';renderBatchPhotos();if(duplicates)$('batch-upload-status').textContent+=`，已跳过 ${duplicates} 张重复照片`;
 }catch(err){renderBatchPhotos();$('batch-upload-status').textContent=err.message+`。当前保留 ${batchUpload.photos.length} 张照片。`;}
 finally{batchBusy=false;batchControls();}
}
$('batch-clear').onclick=async()=>{if(batchBusy||!batchRestored)return;clearBatchConflict();batchBusy=true;batchControls();const previous=batchUpload.photos;try{batchUpload.photos=[];await persistBatchUpload();$('batch-files').value='';renderBatchPhotos();}catch{batchUpload.photos=previous;renderBatchPhotos();$('batch-upload-status').textContent='清空未完成，原照片已保留，请重试';}finally{batchBusy=false;batchControls();}};
$('batch-files').onchange=addBatchPhotos;$('batch-camera').onchange=addBatchPhotos;
$('batch-location').onchange=async()=>{
 if(!batchRestored)return;
 clearBatchConflict();
 batchUpload.location_id=$('batch-location').value;
 try{await persistBatchUpload();}catch{batchDraftError('位置草稿保存失败，请保持页面打开后重试。');}
};
$('batch-note').oninput=async()=>{
 if(!batchRestored)return;
 clearBatchConflict();
 batchUpload.note=$('batch-note').value;
 try{await persistBatchUpload();}catch{batchDraftError('说明草稿保存失败，请保持页面打开后重试。');}
};
async function submitBatchUpload(options={}){
 const refuse = message => {
  $('batch-upload-status').textContent = message;
  if (options.throwOnError) throw new Error(message);
 };
 if(batchBusy||!batchRestored){
  if(options.throwOnError) throw new Error(batchBusy?'正在保存上一批，请稍后再试':'照片草稿尚未恢复，请先重试读取');
  return;
 }
 clearBatchConflict();
 if(!batchUpload.photos.length||!$('batch-location').value) return refuse('请先选择照片和统一存放位置');
 if(batchUpload.photos.length>BATCH_PHOTO_LIMIT) return refuse(`每批最多保留 ${BATCH_PHOTO_LIMIT} 张照片，请先保存这一批`);
 batchBusy=true;batchStopped=false;batchControls();let savedBatch=null;
 $('batch-progress-panel').classList.remove('hidden');$('batch-stop').disabled=false;renderBatchProgress(0);
 try{
  batchUpload.location_id=$('batch-location').value;await persistBatchUpload();
  for(let i=0;i<batchUpload.photos.length;i++){
   if(batchStopped)throw new Error('已停止上传');
   const p=batchUpload.photos[i];
   if(p.id){if(p.source==='live'&&typeof noteLivePhotoId==='function') await noteLivePhotoId(p);continue;}
   batchCurrentPhoto=i;renderBatchPhotos();
   const prefix=`照片 ${i+1} / ${batchUpload.photos.length}`;
   $('batch-upload-status').textContent=prefix+' 正在上传…';
   let bytes;
   try{bytes=await photoBytes(p);}catch{const error=new Error(`第 ${i+1} 张照片的本机缓存已失效，请移除该照片后从相册重新选择`);error.reselectPhoto=true;throw error;}
   const form=new FormData();form.append('photo',new Blob([bytes],{type:p.type}),p.name||'photo');
   const transfer=batchTransfer=uploadPhotoWithProgress(form,progress=>{renderBatchProgress(i,progress.total?progress.sent/progress.total:0,progress.phase==='processing');$('batch-upload-status').textContent=prefix+(progress.phase==='processing'?' 已发送，等待原文件保存':progress.total?` 上传 ${Math.floor(progress.sent/progress.total*100)}%`:' 正在发送…');});
   try{p.id=(await transfer.promise).id;}finally{batchTransfer=null;}
   if(p.source==='live'&&typeof noteLivePhotoId==='function') await noteLivePhotoId(p);
   await persistBatchUpload();renderBatchPhotos();renderBatchProgress(i);
  }
  if(batchStopped)throw new Error('已停止上传');
  $('batch-stop').disabled=true;$('batch-progress-label').textContent='照片已保存，正在提交整理';
  const photos=[...new Set(batchUpload.photos.map(p=>p.id))];
  const body={id:batchUpload.id,location_id:batchUpload.location_id,photos,note:batchUpload.note};
  const photoNotes={};
  for(const p of batchUpload.photos) if(p.id&&p.liveNote) photoNotes[p.id]=p.liveNote;
  if(Object.keys(photoNotes).length) body.photo_notes=photoNotes;
  const b=await api('/api/batches',{method:'POST',body});
  savedBatch=b;batchRetry=false;clearBatchConflict();
  await resetBatchUpload(b.photos);await loadBatchList();
  if(!options.stay){switchView('batch');$('batch-upload-status').textContent='照片已保存，后台整理中。可以继续上传下一批。';}
  return b;
 }catch(e){
  if(savedBatch){
   batchDraftError('批次已保存；本机草稿清理或列表刷新未完成，请保持页面打开后重试保存草稿。');
   return savedBatch;
  }
  batchRetry=true;
  let shown=e.message||'这一批没有保存';
  if(e.status===409&&e.code==='batch_notes_conflict'&&e.batch_id){
   batchConflict=e;shown=e.message+'。打开原批次后仅移除已在该批次保存的照片，其余照片和未提交说明会保留。';
   $('batch-upload-status').textContent=shown;
   $('batch-open-original').classList.remove('hidden');
  }else{$('batch-upload-status').textContent=shown+(e.reselectPhoto?'。其他照片和位置已保留。':'。草稿已保留，可再次点击重试。');shown=$('batch-upload-status').textContent;}
  if(options.throwOnError) throw new Error(shown);
 }
 finally{batchBusy=false;batchTransfer=null;batchCurrentPhoto=-1;$('batch-progress-panel').classList.add('hidden');batchControls();if(typeof document!=='undefined'){document.querySelectorAll('[data-batch-remove]').forEach(button=>button.disabled=false);document.querySelectorAll('[data-batch-photo]').forEach(el=>el.querySelector('.photo-transfer-state').textContent=batchUpload.photos[Number(el.dataset.batchPhoto)]?.id?'✓ 已保存':'本机');}}
}
$('batch-start').onclick=submitBatchUpload;
$('batch-open-original').onclick=async()=>{
 if(batchBusy||!batchRestored||!batchConflict)return;
 batchBusy=true;batchControls();const bid=batchConflict.batch_id;
 try{
  const original=await api('/api/batches/'+bid);
  await resetBatchUpload(original.photos,batchUpload.note);
  await openReviewBatch(bid);
  batchMessage('已打开原批次。'+(batchUpload.photos.length?`其他 ${batchUpload.photos.length} 张照片仍保留在收集草稿。`:'')+(batchUpload.recovered_note?'未提交的说明已保留在收集页，可复制到原批次备注：\n'+batchUpload.recovered_note:''));
  clearBatchConflict();
 }catch(e){batchDraftError('打开原批次未完成：'+e.message+'。保留的说明仍可在收集页复制。');}
 finally{batchBusy=false;batchControls();}
};
$('batch-clear-recovered').onclick=async()=>{
 if(batchBusy||!batchRestored)return;
 batchUpload.recovered_note='';renderRecoveredNote();
 try{await persistBatchUpload();}catch{batchDraftError('清除保留文字未保存，请重试保存草稿。');}
};
$('batch-retry-draft').onclick=async()=>{
 if(batchBusy)return;
 if(!batchRestored)return initBatchView();
 try{await persistBatchUpload();$('batch-retry-draft').classList.add('hidden');$('batch-upload-status').textContent='草稿已保存在本机。';}
 catch{batchDraftError('草稿保存失败，请保持页面打开后重试。');}
};
async function initBatchView(){
 if(batchBusy)return;
 batchControls();
 try{const saved=await batchLocalChain.then(()=>true,()=>false);await restoreBatchUpload();const selected=batchUpload.location_id||$('capture-location').value;$('batch-location').innerHTML=locationOptions('选择统一位置',{activeOnly:true,selected});$('batch-location').value=selected;$('batch-note').value=batchUpload.note;renderBatchPhotos();renderRecoveredNote();await loadBatchList();if(!saved)batchDraftError('草稿尚未保存，请保持页面打开后重试保存草稿。');}catch(e){batchDraftError(e.message);}finally{batchControls();}
}
function liveDraftBlocked(){return batchUpload.photos.some(photo=>photo.source!=='live');}
async function stageLivePhotos(photos, locationId){
 await restoreBatchUpload();
 if(batchBusy) throw new Error('正在保存上一批，请稍后再拍');
 if(liveDraftBlocked()) throw new Error('收集页还有未提交的照片，请先保存或清空后再边拍边录');
 if(photos.length>BATCH_PHOTO_LIMIT) throw new Error(`每批最多保留 ${BATCH_PHOTO_LIMIT} 张照片，请先保存这一批`);
 const previousLocation=batchUpload.location_id;
 batchUpload.photos=photos;
 if(locationId){
  batchUpload.location_id=locationId;
  $('batch-location').innerHTML=locationOptions('选择统一位置',{activeOnly:true,selected:locationId});
  $('batch-location').value=locationId;
  if(typeof enhanceLocationSelect==='function') enhanceLocationSelect('batch-location');
 }
 try{await persistBatchUpload();}
 catch(error){
  // A failed still removes itself by draftKey. Putting this whole list back would also drop a later still.
  if(locationId){
   batchUpload.location_id=previousLocation;
   $('batch-location').innerHTML=locationOptions('选择统一位置',{activeOnly:true,selected:previousLocation});
   $('batch-location').value=previousLocation||'';
   if(typeof enhanceLocationSelect==='function') enhanceLocationSelect('batch-location');
  }
  throw error;
 }
 renderBatchPhotos();
}
async function finishLiveBatch({note, locationId, stay}={}){
 let closing=false;
 try{
 if(typeof settleLiveDraft==='function'){await settleLiveDraft();closing=true;}
 await restoreBatchUpload();
 if(liveDraftBlocked()) throw new Error('收集页还有未提交的照片，请先保存或清空后再结束边拍边录');
 if(!batchUpload.photos.length) throw new Error('还没有抓到照片');
 if(!locationId) throw new Error('请先选择存放位置');
 if(note==null&&typeof LiveLogic!=='undefined') note=LiveLogic.batchText(liveGroups).note;
 batchUpload.note=note;
 batchUpload.location_id=locationId;
 $('batch-location').innerHTML=locationOptions('选择统一位置',{activeOnly:true,selected:locationId});
 $('batch-location').value=locationId;
 $('batch-note').value=note;
 if(typeof enhanceLocationSelect==='function') enhanceLocationSelect('batch-location');
 await persistBatchUpload();
 renderBatchPhotos();
 return await submitBatchUpload({stay: stay === true, throwOnError: true});
 }finally{
  if(closing&&typeof releaseLiveDraft==='function') releaseLiveDraft();
 }
}
