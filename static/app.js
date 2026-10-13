'use strict';
const $ = id => document.getElementById(id);
const escapeHTML = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const uid = () => { const b = crypto.getRandomValues(new Uint8Array(16)); b[6]=(b[6]&15)|64;b[8]=(b[8]&63)|128;const h=[...b].map(x=>x.toString(16).padStart(2,'0')).join('');return `${h.slice(0,8)}-${h.slice(8,12)}-${h.slice(12,16)}-${h.slice(16,20)}-${h.slice(20)}`; };
let locations=[], items=[], draftPhotos=[], objectURLs=[], editItem=null, draftID=uid(), db, working=false, draftChain=Promise.resolve(), toastTimer, locationCreateID=uid();
let serverReachable=true;
const suspendedDialogs=[];
function suspendDialogsForLogin(){
 for(const dialog of document.querySelectorAll('dialog[open]')){
  if(!suspendedDialogs.includes(dialog))suspendedDialogs.push(dialog);
  // Leave the browser's modal layer without running user-close discard handlers.
  // This listener belongs to this queued close event, even if login finishes first.
  dialog.addEventListener('close',event=>event.stopImmediatePropagation(),{capture:true,once:true});
  dialog.close();
 }
}
function resumeDialogsAfterLogin(){
 if(!suspendedDialogs.length)return false;
 $('login').classList.add('hidden');$('shell').classList.remove('hidden');
 // Keep the original DOM and editor objects; start/openItem would reset drafts.
 for(const dialog of suspendedDialogs.splice(0))if(!dialog.open)dialog.showModal();
 if($('detail-dialog').open && editItem){
  if(!editPhotosDirty)loadRecognition(editItem.id);
  loadCompletion(editItem.id);
 }
 // Refresh the list without reinitializing selectors or any unsaved editor state.
 api('/api/items').then(value=>{items=value;renderItems();}).catch(error=>toast(error.message));
 return true;
}
function toast(message){const dialog=document.querySelector('dialog[open]');(dialog||document.body).appendChild($('toast'));$('toast').textContent=message;$('toast').classList.remove('hidden');clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').classList.add('hidden'),6500);}
api.configure({onUnauthorized:() => {
 suspendDialogsForLogin();
 showLogin();
}, onConnection:reachable => {serverReachable=reachable;network();}});
function network(){const offline=!navigator.onLine||!serverReachable;$('network').textContent=offline?'等待连接':'已连接';$('network').classList.toggle('offline',offline);}
function openDB(){return new Promise((resolve,reject)=>{const req=indexedDB.open('you-wu-inventory',1);req.onupgradeneeded=()=>{req.result.createObjectStore('draft');req.result.createObjectStore('queue',{keyPath:'id'});};req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);});}
function store(name,mode,action){return new Promise((resolve,reject)=>{const tx=db.transaction(name,mode);let req;try{req=action(tx.objectStore(name));}catch(e){reject(e);return;}tx.oncomplete=()=>resolve(req?.result);tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error||new Error('本地保存失败'));});}
function queueSnapshot(){return store('queue','readonly',s=>s.getAll());}
function localError(){toast('本机草稿保存失败，可能存储空间不足。请保持页面打开后重试。');$('draft-status').textContent='草稿未保存，请勿关闭页面';}
const fields=['name','precision','quantity','unit','model','category','identity','condition','notes'];
function captureValue(){const b={id:draftID,operation_id:draftID,location_id:$('capture-location').value};for(const f of fields)b[f]=$('item-'+f).value;b.quantity=b.precision==='unknown'?null:Number(b.quantity);return b;}
function persistDraft(){const snapshot={data:captureValue(),photos:[...draftPhotos]};draftChain=draftChain.catch(()=>{}).then(()=>store('draft','readwrite',s=>s.put(snapshot,'active')));draftChain.then(()=>$('draft-status').textContent='草稿已保存在本机',localError);return draftChain;}
function pathName(id){let a=[],seen=new Set();while(id&&!seen.has(id)){seen.add(id);const l=locations.find(x=>x.id===id);if(!l)break;a.unshift(l.name);id=l.parent_id;}return a.join(' / ')||'未定位';}
function locationOptions(emptyLabel,{activeOnly=false,selected=''}={}){return (emptyLabel?`<option value="">${escapeHTML(emptyLabel)}</option>`:'')+locations.filter(l=>!activeOnly||!l.archived||l.id===selected).map(l=>`<option value="${l.id}">${escapeHTML(l.code+' · '+pathName(l.id)+(l.archived?'（已归档）':''))}</option>`).join('')+(selected&&!locations.some(l=>l.id===selected)?`<option value="${escapeHTML(selected)}">原位置已删除，请改选位置</option>`:'');}
function fillLocationSelector(id,label,selected,activeOnly=true){$(id).innerHTML=locationOptions(label,{activeOnly,selected});$(id).value=selected||'';}
function locationSelectors(){for(const [id,label] of [['capture-location','选择存放位置'],['filter-location','全部位置'],['parent-location','顶层位置'],['edit-location','选择位置'],['batch-location','选择统一位置']]){fillLocationSelector(id,label,$(id).value,['capture-location','parent-location','batch-location'].includes(id));}}
const quantityText=i=>i.precision==='unknown'?`数量未知 · ${i.unit}`:`${i.precision==='estimate'?'约 ':''}${i.quantity} ${i.unit}`;
const stateText=i=>i.identity==='pending'?'待确认':({untested:'待复核',usable:'可用',broken:'损坏',disposed:'已处理',incoming:'待发货'}[i.condition]||'待复核');
let itemShowcases={};
let showcasePollBusy=false;
const itemPhoto=(i,cls)=>{
 const choice=itemShowcases[i.id],cutout=choice?.resolved_kind==='cutout';
 const url=choice?.url||(i.photos.length?'/photos/'+i.photos[0]:null);
 if(!url)return `<div class="${cls}">▧</div>`;
 if(cutout)return `<div class="${cls} showcase ${escapeHTML(choice.background)}"><img src="${escapeHTML(url)}" alt="${escapeHTML(i.name)}" loading="lazy"></div>`;
 const label=['reference','generated'].includes(choice?.resolved_kind)?`<span class="showcase-label" title="${escapeHTML(choice.source_url||'AI 生成，可能改动物品细节')}">${escapeHTML(choice.label)}</span>`:'';
 return `<div class="${cls} showcase-preview"><img src="${escapeHTML(url)}" alt="${escapeHTML(i.name)}" loading="lazy">${label}</div>`;
};
async function refreshShowcases(){
 if(showcasePollBusy)return;
 showcasePollBusy=true;
 try{
  const values=await api('/api/items/showcases',{timeout:5000,background:true});
  const next=Object.fromEntries(values.map(value=>[value.item_id,value]));
  if(JSON.stringify(next)!==JSON.stringify(itemShowcases)){itemShowcases=next;renderItems();if($('detail-dialog').open)renderItemHero();}
 }catch{/* Optional decoration must not block inventory. */}
 finally{showcasePollBusy=false;}
}
function renderItems(){
 $('total-count').textContent=items.length;$('pending-count').textContent=items.filter(i=>i.identity==='pending').length;
 $('recent-list').innerHTML=items.slice(0,4).map(i=>`<button class="recent" data-item="${i.id}">${itemPhoto(i,'thumb')}<div><strong>${escapeHTML(i.name)}</strong><p>${escapeHTML(pathName(i.location_id))}</p></div></button>`).join('')||'<div class="empty">从第一件开始<br>你的物品会出现在这里。</div>';
 const q=$('search').value.trim().toLowerCase(),loc=$('filter-location').value,state=$('filter-state').value;
 const found=items.filter(i=>(!q||[i.name,i.model,i.category,i.notes,pathName(i.location_id),locations.find(l=>l.id===i.location_id)?.code].join(' ').toLowerCase().includes(q))&&(!loc||InventoryUI.isWithin(locations,i.location_id,loc))&&(state!=='pending'||i.identity==='pending')&&(state!=='usable'||(i.condition==='usable'&&i.identity==='confirmed'))&&(state!=='unlocated'||locations.find(l=>l.id===i.location_id)?.system_type==='unlocated'));
 $('result-count').textContent=`共 ${found.length} 条记录`;
 $('inventory-grid').innerHTML=found.map(i=>`<button class="item-card" data-item="${i.id}">${itemPhoto(i,'item-picture')}<div class="item-content"><h3>${escapeHTML(i.name)}</h3><p>${escapeHTML(i.model||i.category||'信息待补全')}</p><p>⌑ ${escapeHTML(pathName(i.location_id))}</p><div class="card-foot"><span>${escapeHTML(quantityText(i))}</span><span class="tag">${escapeHTML(stateText(i))}</span></div></div></button>`).join('')||'<div class="empty">没有匹配的物品。<br>试试其他关键词，或去整理页登记。</div>';
 document.querySelectorAll('[data-item]').forEach(b=>b.onclick=()=>openItem(b.dataset.item));
}
function switchView(name){if(name!=='live'&&typeof stopLiveCapture==='function')stopLiveCapture();const url=new URL(location.href);url.searchParams.set('view',name);if(name!=='find')url.searchParams.delete('location');history.replaceState(null,'',url);if(name==='consumables')loadConsumables();if(name==='digital')loadDigital();if(name==='find'&&typeof loadDigitalEntry==='function')loadDigitalEntry();document.querySelectorAll('.view').forEach(v=>v.classList.toggle('hidden',v.id!=='view-'+name));if(name==='live'&&typeof openLiveCapture==='function')openLiveCapture();document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('active',b.dataset.view===name));window.scrollTo({top:0,behavior:'smooth'});}
let categorySuggestionsPromise=null;
const populatedCategoryLists=new WeakSet();
async function loadCategorySuggestions(){
 const lists=['edit-categories','review-categories'].map($).filter(list=>list&&!populatedCategoryLists.has(list));
 if(!lists.length)return;
 if(!categorySuggestionsPromise){
  categorySuggestionsPromise=api('/api/categories',{background:true})
   .then(categories=>categories.flatMap(c=>[c.name,...c.children.map(child=>c.name+'/'+child)]))
   .catch(()=>{categorySuggestionsPromise=null;return null;});
 }
 const values=await categorySuggestionsPromise;
 if(!values)return;
 for(const list of lists){
  if(populatedCategoryLists.has(list))continue;
  list.replaceChildren(...values.map(value=>{const option=document.createElement('option');option.value=value;return option;}));
  populatedCategoryLists.add(list);
 }
}
async function refresh(){const values=await Promise.all([api('/api/locations'),api('/api/items'),api('/api/meta').catch(()=>({}))]);[locations,items]=values;InventoryModel.configure(values[2].model);locationSelectors();for(const id of ['batch-location','edit-location'])enhanceLocationSelect(id);renderItems();renderLocations();if(db)await renderQueue();refreshShowcases();}
function renderPhotos(){objectURLs.forEach(u=>URL.revokeObjectURL(u));objectURLs=draftPhotos.map(p=>URL.createObjectURL(photoBlob(p)));$('photo-preview').innerHTML=objectURLs.map((u,n)=>`<div class="photo-wrap"><img src="${u}" alt="草稿照片 ${n+1}"><button type="button" data-remove="${n}" aria-label="移除照片 ${n+1}">×</button></div>`).join('');$('photo-empty').classList.toggle('hidden',draftPhotos.length>0);document.querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>{draftPhotos.splice(Number(b.dataset.remove),1);renderPhotos();persistDraft();});}
function setQuantity(prefix){const unknown=$(prefix+'precision').value==='unknown';$(prefix+'quantity').disabled=unknown;if(unknown)$(prefix+'quantity').value='';}
function applyDraft(saved){if(!saved)return;draftID=saved.data.id;for(const f of fields)$('item-'+f).value=saved.data[f]??'';fillLocationSelector('capture-location','选择存放位置',saved.data.location_id);draftPhotos=saved.photos||[];setQuantity('item-');renderPhotos();}
function resetDraft(){draftID=uid();$('capture-form').reset();draftPhotos=[];setQuantity('item-');renderPhotos();$('draft-status').textContent='准备好记录下一件';}
async function renderQueue(){
 const queue=await queueSnapshot();
 $('queue-count').textContent=queue.length;
 $('upload-status').classList.toggle('hidden',!queue.length);
 const entry=q=>`<div class="queue-item"><strong>${escapeHTML(q.data.name||'待识别物品')}</strong><p>${escapeHTML(q.error||'等待上传')}</p><label>存放位置<select data-queue-location="${q.id}" ${working?'disabled':''}>${locationOptions('选择存放位置',{activeOnly:true,selected:q.data.location_id})}</select></label>${q.locationRepairNeeded?`<button class="secondary" data-repair-location="${q.id}" ${working?'disabled':''}>改选位置后重试</button>`:''}${(q.repairNeeded||q.error?.includes('临时文件已失效'))?`<label class="button secondary">重拍或选择照片（至少 1 张）<input data-repair="${q.id}" type="file" accept="image/*" multiple hidden></label>`:''}</div>`;
 $('upload-status').innerHTML=queue.length?`<strong>待上传 ${queue.length}</strong>`+queue.map(entry).join(''):'';
 $('queue-panel').classList.toggle('hidden',!queue.length);
 $('queue-list').innerHTML=queue.map(entry).join('');
 document.querySelectorAll('[data-queue-location]').forEach(select=>{
  select.value=queue.find(q=>q.id===select.dataset.queueLocation).data.location_id;
  // Selection is applied only after a definitive location error, never after an ambiguous timeout.
  select.disabled=working||!queue.find(q=>q.id===select.dataset.queueLocation).locationRepairNeeded;
 });
 document.querySelectorAll('[data-repair-location]').forEach(button=>button.onclick=async()=>{
  if(working)return;
  const selected=button.parentElement.querySelector('[data-queue-location]').value;
  if(!locations.some(l=>l.id===selected)){toast('请选择有效的存放位置');return;}
  const q=(await queueSnapshot()).find(q=>q.id===button.dataset.repairLocation);
  if(!q?.locationRepairNeeded)return;
  q.data.location_id=selected;q.data.operation_id=uid();q.locationRepairNeeded=false;q.error='';
  try{await store('queue','readwrite',s=>s.put(q));await renderQueue();await processQueue();}
  catch(e){toast(e.message);}
 });
 document.querySelectorAll('[data-repair]').forEach(input=>input.onchange=async()=>{
  if(working){toast('正在上传，请稍后补选');return;}
  const files=[...input.files];if(!files.length)return;
  const q=(await queueSnapshot()).find(q=>q.id===input.dataset.repair);if(!q)return;
  try{validatePhotos(files,0);const photos=await Promise.all(files.map(snapshotPhoto));q.replacedPhotos=q.photos;q.photos=photos;q.uploaded=[];q.error='';q.repairNeeded=false;await store('queue','readwrite',s=>s.put(q));input.value='';await renderQueue();await processQueue();}catch(e){q.error=e.message;q.repairNeeded=true;await store('queue','readwrite',s=>s.put(q));await renderQueue();toast(e.message);}
 });
}
async function processQueue(){if(working)return;working=true;try{
 for(const q of await queueSnapshot()){
  try{q.error='正在上传照片…';await store('queue','readwrite',s=>s.put(q));await renderQueue();q.uploaded=q.uploaded||[];for(let n=q.uploaded.length;n<q.photos.length;n++){const bytes=await photoBytes(q.photos[n]);const form=new FormData();form.append('photo',new Blob([bytes],{type:q.photos[n].type||'application/octet-stream'}),q.photos[n].name||'photo');const p=await api('/api/photos',{method:'POST',body:form});q.uploaded.push(p.id);await store('queue','readwrite',s=>s.put(q));}
   await api('/api/items',{method:'POST',body:{...q.data,photos:q.uploaded}});await store('queue','readwrite',s=>s.delete(q.id));toast('已保存到库存：'+(q.data.name||'待识别物品'));await refresh();
  }catch(e){q.error=e.message;q.locationRepairNeeded=e.code==='location_missing';await store('queue','readwrite',s=>s.put(q));if(q.locationRepairNeeded){try{await refresh();}catch{}}if(!serverReachable)break;}
 }
}finally{working=false;await renderQueue();}}
function showLogin(){if(typeof stopLiveCapture==='function')stopLiveCapture();$('login').classList.remove('hidden');$('shell').classList.add('hidden');}
async function start(){await refresh();$('login').classList.add('hidden');$('shell').classList.remove('hidden');const saved=await store('draft','readonly',s=>s.get('active'));applyDraft(saved);const queryLoc=new URLSearchParams(location.search).get('location');if(queryLoc&&locations.some(l=>l.id===queryLoc)){$('filter-location').value=queryLoc;if(!saved?.photos?.length&&!saved?.data?.name)$('capture-location').value=queryLoc;switchView('find');renderItems();}await renderQueue();await initBatchView();if(!queryLoc){const view=new URLSearchParams(location.search).get('view');switchView(['collect','batch','find','locations','consumables','digital','live'].includes(view)?view:'batch');}processQueue().catch(e=>toast(e.message));}
$('login-form').onsubmit=async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{await api('/api/login',{method:'POST',body:{password:$('password').value}});$('password').value='';if(!resumeDialogsAfterLogin())await start();}catch(err){toast(err.message);}finally{b.disabled=false;}};
$('logout').onclick=async()=>{try{await draftChain;await api('/api/logout',{method:'POST'});showLogin();}catch(e){toast(e.message);}};
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>switchView(b.dataset.view));
$('new-location-shortcut').onclick=()=>openNewLocation({onCreated:id=>{$('capture-location').value=id;persistDraft();}});$('show-all').onclick=()=>switchView('find');
$('item-precision').onchange=()=>setQuantity('item-');$('edit-precision').onchange=()=>setQuantity('edit-');
$('capture-form').addEventListener('input',()=>persistDraft());$('capture-form').addEventListener('change',()=>persistDraft());$('capture-location').onchange=()=>persistDraft();
$('one-item').onclick=()=>{$('item-precision').value='exact';setQuantity('item-');$('item-quantity').value='1';$('item-unit').value='件';persistDraft();};
function validatePhotos(files,existing){
 if(existing+files.length>8)throw new Error('每条记录最多 8 张照片');
 for(const f of files){if(f.size>20*1024*1024)throw new Error('单张照片需小于 20 MB');if(!(['image/jpeg','image/png','image/webp','image/heic','image/heif'].includes(f.type)||/\.hei[cf]$/i.test(f.name)))throw new Error('请选择 JPEG、PNG、WebP 或 HEIC 照片。');}
}
async function addPhotos(e){
 const files=[...e.target.files];
 try{validatePhotos(files,draftPhotos.length);const owned=await Promise.all(files.map(snapshotPhoto));draftPhotos.push(...owned);await persistDraft();e.target.value='';renderPhotos();}catch(error){toast(error.message);}
}
$('camera-input').onchange=e=>addPhotos(e).catch(localError);$('album-input').onchange=e=>addPhotos(e).catch(localError);
$('capture-form').onsubmit=async e=>{e.preventDefault();if(!draftPhotos.length)return toast('先拍一张照片');if(!$('capture-location').value)return toast('请先选择或创建一个位置');if($('item-precision').value!=='unknown'&&$('item-quantity').value==='')return toast('请填写数量，或选择未知');const b=$('save-item');b.disabled=true;try{await draftChain;const q={id:draftID,data:captureValue(),photos:[...draftPhotos],uploaded:[]};await new Promise((resolve,reject)=>{const tx=db.transaction(['draft','queue'],'readwrite');tx.objectStore('queue').put(q);tx.objectStore('draft').delete('active');tx.oncomplete=resolve;tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error);});resetDraft();await persistDraft();await renderQueue();toast('已加入上传队列，可以拍下一件');processQueue().catch(err=>toast(err.message));}catch(err){localError();}finally{b.disabled=false;}};
$('close-detail').onclick=()=>$('detail-dialog').close();$('close-label').onclick=()=>$('label-dialog').close();$('print-label').onclick=()=>window.print();
for(const id of ['search','filter-location','filter-state'])$(id).addEventListener('input',renderItems);
$('retry-all').onclick=()=>processQueue().catch(e=>toast(e.message));
window.addEventListener('online',()=>{serverReachable=true;network();processQueue().catch(e=>toast(e.message));});window.addEventListener('offline',network);
(async()=>{try{db=await openDB();network();const s=await api('/api/session');$('logout').classList.toggle('hidden',!!s.no_auth);$('auth-mode').classList.toggle('hidden',!s.no_auth);if(s.authenticated)await start();else showLogin();}catch(e){showLogin();toast(e.message||'浏览器存储不可用，请退出隐私模式后重试');}})();
