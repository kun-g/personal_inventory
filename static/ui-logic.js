'use strict';
// Pure presentation rules shared by the page modules and Node regression tests.
const InventoryUI = (() => {
 function linkedItems(batch, row) {
  const ids = new Map();
  for (const photo of row.photos || []) for (const item of batch.existing_links?.[photo] || []) {
   if (item.id) ids.set(item.id, item);
  }
  return [...ids.values()];
 }
 function inStock(batch, row) {
  return !row.saved && !!row.photos?.length && row.photos.every(photo =>
   batch.existing_links?.[photo]?.some(item => !!item.id));
 }
 function pending(batch) { return (batch.candidates || []).filter(row => !row.saved && !inStock(batch, row)); }
 function badgeCount(batches) { return batches.reduce((sum, batch) => sum + pending(batch).length, 0); }
 function quantityState(row) {
  return { locked: row.quantity_locked === true, disabled: row.precision === 'unknown' };
 }
 function withQuantity(row, input) {
  return { precision: input.precision, quantity: input.precision === 'unknown' ? null : input.quantity, unit: input.unit };
 }
 function incompleteDraft(batch) {
  return batch.candidates.some(row => !row.saved && row.precision !== 'unknown' &&
   (row.quantity === null || row.quantity === '' || !Number.isFinite(Number(row.quantity))));
 }
 function rebasePhotos(base, local, remote) {
  const removed = new Set(base.filter(id => !local.some(photo => photo.id === id)));
  const photos = remote.filter(id => !removed.has(id)).map(id => local.find(photo => photo.id === id) || {id});
  for (const photo of local) if ((!photo.id || !base.includes(photo.id)) && !photos.some(p => p.id && p.id === photo.id)) photos.push(photo);
  return {photos, conflict: photos.length > 8};
 }
 function isWithin(locations, id, ancestor) {
  const index = new Map(locations.map(loc => [loc.id, loc])), seen = new Set();
  while (id && !seen.has(id)) {
   if (id === ancestor) return true;
   seen.add(id); id = index.get(id)?.parent_id;
  }
  return false;
 }
 function totalCounts(locations) {
  const totals = new Map(locations.map(loc => [loc.id, 0]));
  const index = new Map(locations.map(loc => [loc.id, loc]));
  for (const loc of locations) {
   let id = loc.id; const seen = new Set();
   while (index.has(id) && !seen.has(id)) {
    seen.add(id); totals.set(id, totals.get(id) + (Number(loc.count) || 0)); id = index.get(id).parent_id;
   }
  }
  return totals;
 }
 function locationTree(locations) {
  const result = [], seen = new Set();
  const visit = (loc, depth) => {
   if (seen.has(loc.id)) return;
   seen.add(loc.id); result.push({loc, depth});
   for (const child of locations.filter(child => child.parent_id === loc.id)) visit(child, depth + 1);
  };
  const rank = loc => loc.system_type === 'carry' || loc.code === 'CARRY' ? 0 : loc.is_system ? 1 : 2;
  const roots = locations.filter(loc => !loc.parent_id || !locations.some(parent => parent.id === loc.parent_id));
  roots.sort((a,b) => rank(a) - rank(b)).forEach(loc => visit(loc, 0));
  locations.forEach(loc => visit(loc, 0)); // Defensive fallback for malformed legacy hierarchies.
  return result;
 }
 return { linkedItems, inStock, pending, badgeCount, quantityState, withQuantity, incompleteDraft, rebasePhotos, isWithin, totalCounts, locationTree };
})();
if (typeof module !== 'undefined') module.exports = InventoryUI;
