'use strict';
let consumablesRequest=0;
const consumableAmount=value=>String(Number(Number(value).toPrecision(6)));
async function loadConsumables(){
 const request=++consumablesRequest;
 $('consumables-status').textContent='正在读取清单…';
 $('consumables-list').textContent='';
 try{
  const data=await api('/api/consumables?filter='+encodeURIComponent($('consumables-filter').value));
  if(request!==consumablesRequest)return;
  $('consumables-status').textContent=data.items.length?`共 ${data.items.length} 条 · ${data.summary.low} 条需补货`:'当前清单没有待办';
  $('consumables-list').innerHTML=data.items.map(item=>{
   const quantity=item.quantity===null?'余量未知':`${item.precision==='estimate'?'约 ':''}${consumableAmount(item.quantity)} ${item.unit}`;
   const observation=item.projected?`<p class="small muted">根据消耗速度估算 · 上次记录 ${escapeHTML(item.observed_on)}：${escapeHTML(consumableAmount(item.observed_quantity)+' '+item.unit)}</p>`:'';
   const duration=item.remaining_days===null?'尚不能估计可用天数':`估计还能用 ${item.remaining_days} 天（${item.rate_source==='history'?'根据余量记录':'分类默认速度'}）`;
   return `<article class="panel"><h2>${escapeHTML(item.name)}</h2><p>${escapeHTML(pathName(item.location_id))} · ${escapeHTML(quantity)}</p>${observation}<p>${escapeHTML(item.needs.join(' / ')||'余量达标')}</p><p>${escapeHTML(item.reason)}</p><p class="small muted">${escapeHTML(duration)}</p>${item.expires_on?`<p>有效期：${escapeHTML(item.expires_on)}${item.remind_on?' · 提醒日：'+escapeHTML(item.remind_on):''}</p>`:''}${item.damp_sensitive?`<p>${escapeHTML(item.damp_hint)}${item.desiccant_due_on?' · 下次更换：'+escapeHTML(item.desiccant_due_on):''}</p>`:''}<button class="secondary" data-consumable="${escapeHTML(item.id)}">查看物品 / 核对属性</button></article>`;
  }).join('');
  $('consumables-list').querySelectorAll('[data-consumable]').forEach(button=>button.onclick=async()=>{
   try{await refresh();await openItem(button.dataset.consumable);}catch(error){toast(error.message);}
  });
 }catch(error){if(request===consumablesRequest)$('consumables-status').textContent=error.message;}
}
$('open-consumables').onclick=()=>switchView('consumables');
$('close-consumables').onclick=()=>switchView('find');
$('refresh-consumables').onclick=loadConsumables;
$('consumables-filter').onchange=loadConsumables;
