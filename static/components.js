'use strict';
// Native form values stay authoritative; these controls supply the shared visual treatment.
function enhanceSegments(id) {
 const select = $(id); if (!select) return;
 select.classList.add('native-value');
 let group = $(id + '-segments');
 if (!group) {
  group = document.createElement('div'); group.id = id + '-segments'; group.className = 'segments';
  group.setAttribute('role', 'group'); group.setAttribute('aria-label', select.getAttribute('aria-label') || select.closest('label')?.firstChild.textContent || '选择');
  select.after(group);
  group.innerHTML = [...select.options].map(o => `<button type="button" data-value="${escapeHTML(o.value)}">${escapeHTML(o.text)}</button>`).join('');
  group.querySelectorAll('button').forEach(button => button.onclick = () => {
   if (select.disabled) return;
   select.value = button.dataset.value; select.dispatchEvent(new Event('change', {bubbles:true})); enhanceSegments(id);
  });
  select.addEventListener('change', () => enhanceSegments(id));
 }
 group.querySelectorAll('button').forEach(button => {
  button.setAttribute('aria-pressed', String(button.dataset.value === select.value));
  button.disabled = select.disabled || !!select.closest('fieldset:disabled');
 });
}
function locationGlyph(loc) {
 if (loc?.system_type === 'carry' || loc?.code === 'CARRY') return '<span class="location-glyph">↗</span>';
 if (loc?.is_system) return '<span class="location-glyph">?</span>';
 return `<span class="location-code">${escapeHTML(loc?.code || '⌑')}</span>`;
}
function enhanceLocationSelect(id) {
 const select = $(id); if (!select) return;
 select.classList.add('native-value');
 let button = $(id + '-picker');
 if (!button) {
  button = document.createElement('button'); button.type = 'button'; button.id = id + '-picker'; button.className = 'location-select';
  select.after(button);
  button.onclick = () => openLocationPicker(id);
  select.addEventListener('change', () => enhanceLocationSelect(id));
 }
 const loc = locations.find(loc => loc.id === select.value);
 button.disabled = select.disabled || !!select.closest('fieldset:disabled');
 button.innerHTML = `${locationGlyph(loc)}<span><b>${escapeHTML(loc?.name || '选择位置')}</b>${loc?.parent_id ? `<small>${escapeHTML(pathName(loc.parent_id))}</small>` : ''}</span><span class="chevron">⌄</span>`;
}
function openLocationPicker(selectId) {
 const select = $(selectId), dialog = $('location-picker-dialog');
 $('location-picker-search').value = '';
 const render = () => {
  const query = $('location-picker-search').value.trim().toLowerCase();
  const rows = InventoryUI.locationTree(locations).filter(({loc}) => (!loc.archived || loc.id === select.value) &&
   (!query || `${loc.name} ${loc.code} ${pathName(loc.id)}`.toLowerCase().includes(query)));
  $('location-picker-list').innerHTML = rows.map(({loc,depth}) => `<button type="button" class="picker-row" role="option" aria-selected="${loc.id === select.value}" data-pick-location="${escapeHTML(loc.id)}" data-depth="${query ? 0 : Math.min(depth,6)}">${locationGlyph(loc)}<span>${escapeHTML(loc.name)}${loc.archived ? '（已归档）' : ''}</span><span class="picker-check">${loc.id === select.value ? '✓' : ''}</span></button>`).join('') || '<p class="empty">没有匹配的位置</p>';
  for (const button of $('location-picker-list').querySelectorAll('button')) button.onclick = () => {
   select.value = button.dataset.pickLocation; select.dispatchEvent(new Event('change', {bubbles:true})); dialog.close();
  };
 };
 $('location-picker-search').oninput = render;
 $('location-picker-new').onclick = () => openNewLocation({onCreated: id => {
  fillLocationSelector(selectId, '选择位置', id); select.dispatchEvent(new Event('change', {bubbles:true})); dialog.close();
 }});
 render(); dialog.showModal();
}
$('location-picker-close').onclick = () => $('location-picker-dialog').close();
