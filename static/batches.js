'use strict';
let batchUpload={id:uid(),photos:[],location_id:''},batchBusy=false,batchURLs=[],batchLocalChain=Promise.resolve();
const batchMessage=text=>$('batch-feedback').textContent=text;
// Freeze metadata; immutable photo bytes are cloned once by IndexedDB itself.
function persistBatchUpload(){const copy={...batchUpload,photos:batchUpload.photos.map(p=>({...p}))};batchLocalChain=batchLocalChain.catch(()=>{}).then(()=>store('draft','readwrite',s=>s.put(copy,'batch-upload')));return batchLocalChain;}
function renderBatchPhotos(){
 batchURLs.forEach(URL.revokeObjectURL);batchURLs=[];
 $('batch-photo-draft').innerHTML=batchUpload.photos.map((p,n)=>{const src=p.id?'/photos/'+p.id:URL.createObjectURL(photoBlob(p));if(!p.id)batchURLs.push(src);return `<div class="photo-wrap"><img src="${escapeHTML(src)}" alt="批次照片 ${n+1}" loading="lazy" decoding="async" width="96" height="96"><button type="button" data-batch-remove="${n}" aria-label="移除批次照片 ${n+1}">×</button></div>`;}).join('');
 document.querySelectorAll('[data-batch-remove]').forEach(b=>b.onclick=async()=>{if(batchBusy)return;batchUpload.photos.splice(Number(b.dataset.batchRemove),1);renderBatchPhotos();await persistBatchUpload();});
 $('batch-upload-status').textContent=`已选 ${batchUpload.photos.length} / 20 张，照片草稿保留在本机`;
}
async function addBatchPhotos(e){
 if(batchBusy)return;const files=[...e.target.files];if(!files.length)return;batchBusy=true;
 $('batch-start').disabled=true;$('batch-files').disabled=true;$('batch-camera').disabled=true;
 const originalCount=batchUpload.photos.length;
 try{
  if(originalCount+files.length>20)throw new Error('每批最多 20 张照片');
  for(const file of files)validatePhotos([file],0);
  for(let n=0;n<files.length;n++){
   $('batch-upload-status').textContent=`已接收选择，正在准备第 ${n+1} / ${files.length} 张照片；已保留 ${batchUpload.photos.length-originalCount} 张。`;
   // Yield before each large read so mobile Safari can paint the status and react.
   await new Promise(resolve=>setTimeout(resolve,0));
   const photo=await snapshotBatchPhoto(files[n]);
   batchUpload.photos.push(photo);
   try{await persistBatchUpload();}catch(error){batchUpload.photos.pop();throw new Error('本机存储不足或不可用。前面已保存的照片仍保留，请先上传这一批');}
  }
  e.target.value='';renderBatchPhotos();
 }catch(err){renderBatchPhotos();$('batch-upload-status').textContent=err.message+`。当前保留 ${batchUpload.photos.length} 张照片。`;}
 finally{batchBusy=false;$('batch-start').disabled=false;$('batch-files').disabled=false;$('batch-camera').disabled=false;}
}
$('batch-files').onchange=addBatchPhotos;$('batch-camera').onchange=addBatchPhotos;
$('batch-location').onchange=()=>{batchUpload.location_id=$('batch-location').value;persistBatchUpload();};
$('batch-start').onclick=async()=>{
 if(batchBusy)return;if(!batchUpload.photos.length||!$('batch-location').value){$('batch-upload-status').textContent='请先选择照片和统一存放位置';return;}
 batchBusy=true;$('batch-start').disabled=true;
 try{
  batchUpload.location_id=$('batch-location').value;await persistBatchUpload();
  for(let i=0;i<batchUpload.photos.length;i++){
   const p=batchUpload.photos[i];if(p.id)continue;
   const prefix=`照片 ${i+1} / ${batchUpload.photos.length}`;
   $('batch-upload-status').textContent=prefix+' 正在上传…';
   let bytes;
   try{bytes=await photoBytes(p);}catch{const error=new Error(`第 ${i+1} 张照片的本机缓存已失效，请移除该照片后从相册重新选择`);error.reselectPhoto=true;throw error;}
   const form=new FormData();form.append('photo',new Blob([bytes],{type:p.type}),p.name||'photo');
   const transfer=uploadPhotoWithProgress(form,progress=>{$('batch-upload-status').textContent=prefix+(progress.phase==='processing'?' 已发送，等待原文件保存':progress.total?` 上传 ${Math.floor(progress.sent/progress.total*100)}%`:' 正在发送…');});
   p.id=(await transfer.promise).id;await persistBatchUpload();
  }
  const b=await api('/api/batches',{method:'POST',body:{id:batchUpload.id,location_id:batchUpload.location_id,photos:[...new Set(batchUpload.photos.map(p=>p.id))]}});
  batchUpload={id:uid(),photos:[],location_id:batchUpload.location_id};await persistBatchUpload();renderBatchPhotos();await loadBatchList();switchView('batch');$('batch-upload-status').textContent='照片已保存，后台整理中。可以继续上传下一批。';
 }catch(e){$('batch-upload-status').textContent=e.message+(e.reselectPhoto?'。其他照片和位置已保留。':'。草稿已保留，可再次点击重试。');}
 finally{batchBusy=false;$('batch-start').disabled=false;}
};
async function initBatchView(){
 if(batchBusy)return;
 try{const saved=await store('draft','readonly',s=>s.get('batch-upload'));if(saved)batchUpload=saved;$('batch-location').innerHTML=locationOptions('选择统一位置');$('batch-location').value=batchUpload.location_id||$('capture-location').value;renderBatchPhotos();await loadBatchList();}catch(e){$('batch-upload-status').textContent=e.message;}
}
