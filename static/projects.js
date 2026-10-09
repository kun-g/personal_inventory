'use strict';
const stockLabels={intent:'意向',reserved:'预留',held:'项目占用',consumed:'消耗'};
let stockRequest=0,projectsRequest=0,materialsRequest=0;
async function loadItemStock(id){
 const request=++stockRequest;
 $('item-stock').textContent='正在读取可用量…';
 try{
  const item=await api('/api/items/'+id),s=item.availability;
  if(request!==stockRequest)return;
  const available=s.available===null?(s.precision==='estimate'?'待确认（估计数量）':s.precision==='unknown'?'待确认（数量未知）':'不计入现存'):s.available+' '+s.unit;
  $('item-stock').innerHTML=`<h3>库存与项目</h3><p>可用：${escapeHTML(available)} · 预留：${escapeHTML(s.reserved+' '+s.unit)} · 项目占用：${escapeHTML(s.held+' '+s.unit)}</p>`+
   s.projects.map(p=>`<p>${escapeHTML(p.name)} · ${stockLabels[p.bucket]}${p.quantity===null?'':' '+escapeHTML(p.quantity+' '+p.unit)}</p>`).join('');
 }catch(e){if(request===stockRequest)$('item-stock').textContent=e.message;}
}
async function loadProjects(){
 const request=++projectsRequest;
 $('projects-status').textContent='加载中…';
 try{
  const {projects}=await api('/api/projects');
  if(request!==projectsRequest)return;
  $('projects-status').textContent=projects.length?`共 ${projects.length} 个项目`:'还没有项目';
  $('project-list').innerHTML=projects.map(p=>`<button class="panel full" data-project="${escapeHTML(p.id)}"><strong>${escapeHTML(p.name)}</strong> · ${p.status==='open'?'进行中':'已关闭'}<p>${escapeHTML(p.goal)}</p></button>`).join('');
  $('project-list').querySelectorAll('[data-project]').forEach(b=>b.onclick=()=>loadProjectMaterials(b.dataset.project));
 }catch(e){if(request===projectsRequest)$('projects-status').textContent=e.message;}
}
async function loadProjectMaterials(id){
 const request=++materialsRequest,element=$('project-materials');
 element.classList.remove('hidden');element.textContent='读取用料中…';
 try{
  const data=await api('/api/projects/'+id);
  if(request!==materialsRequest)return;
  element.innerHTML=`<h2>${escapeHTML(data.project.name)}</h2>`+(data.commitments.length?data.commitments.map(c=>`<p>${escapeHTML(c.name)} · ${stockLabels[c.bucket]}${c.quantity===null?'':' '+escapeHTML(c.quantity+' '+c.unit)}<br><span class="small muted">${escapeHTML(pathName(c.location_id))}</span></p>`).join(''):'<p>暂无用料记录</p>');
 }catch(e){if(request===materialsRequest)element.textContent=e.message;}
}
let pendingProject=null;
$('refresh-projects').onclick=()=>{++materialsRequest;$('project-materials').classList.add('hidden');loadProjects();};
$('project-form').onsubmit=async event=>{
 event.preventDefault();
 if($('project-create').disabled)return;
 const fields={name:$('project-name').value.trim(),goal:$('project-goal').value.trim(),reason:'创建项目'};
 if(!fields.name){$('project-create-status').textContent='请填写项目名称';return;}
 // Keep the same body after a lost response; server receipts handle duplicate submissions.
 if(!pendingProject||JSON.stringify(pendingProject.fields)!==JSON.stringify(fields))pendingProject={fields,operation_id:uid()};
 const body={...fields,id:pendingProject.operation_id,operation_id:pendingProject.operation_id};
 $('project-create').disabled=true;
 try{
  await api('/api/projects',{method:'POST',body});
  pendingProject=null;$('project-form').reset();$('project-create-status').textContent='项目已创建';await loadProjects();
 }catch(e){$('project-create-status').textContent=e.message;}
 finally{$('project-create').disabled=false;}
};
