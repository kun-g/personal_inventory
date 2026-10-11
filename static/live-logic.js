'use strict';
// Pure hint text, speech dedup and batch-note limits shared with Node tests.
// NOTE_LIMIT and NOTES_TOTAL_LIMIT match inventory.batches.service.
const LiveLogic = (() => {
 const NOTE_LIMIT = 1000;
 const NOTES_TOTAL_LIMIT = 3000;
 function text(value) {
  return typeof value === 'string' ? value.trim() : '';
 }
 function clip(value, limit) {
  const clean = text(value).replace(/\s+/g, ' ');
  if (clean.length <= limit) return clean;
  return limit < 1 ? '' : clean.slice(0, limit - 1) + '…';
 }
 function degradedText(hint) {
  const action = text(hint && hint.action);
  // Recognition copy talks about saved photos and manual forms. Live frames are neither.
  if (!action || action.includes('原照片已保留') || action.includes('手动填写') || action.includes('请减少一次识别')) return '这一帧已跳过';
  return action;
 }
 function overlayText(hint) {
  if (!hint || hint.degraded) return degradedText(hint);
  const name = text(hint.name);
  const title = name ? name + (hint.model_visible ? ' ✓' : '') : '还没看清';
  return [title, text(hint.missing_evidence), text(hint.action)].filter(Boolean).join(' · ');
 }
 function speechText(hint) {
  if (!hint || hint.degraded) return '';
  return overlayText(hint);
 }
 function shouldSpeak(enabled, previous, next) {
  return enabled === true && !!next && next !== previous;
 }
 function groupKey(hint) {
  return text(hint && hint.name) || '未命名';
 }
 function hintKey(hint) {
  return [text(hint && hint.name), hint && hint.model_visible ? '1' : '0', text(hint && hint.missing_evidence), text(hint && hint.action)].join('\n');
 }
 function autoCaptureKey(hint) {
  return groupKey(hint);
 }
 function canTakeStill(count, limit) {
  return count < limit;
 }
 const FULL_BATCH = '这一批已经满了，请先结束提交或删除一些抓拍。';
 function acceptHint(token, current, hidden, hasStream) {
  return token === current && hidden !== true && hasStream === true;
 }
 function dropPhoto(groups, key, index) {
  const groupIndex = (groups || []).findIndex(group => group.key === key);
  if (groupIndex < 0 || !(groups[groupIndex].photos || [])[index]) return null;
  const next = groups.map(group => ({key: group.key, label: group.label, photos: group.photos.slice()}));
  const photo = next[groupIndex].photos[index];
  const label = next[groupIndex].label;
  next[groupIndex].photos.splice(index, 1);
  if (!next[groupIndex].photos.length) next.splice(groupIndex, 1);
  return {groups: next, photo, key, index, groupIndex, label};
 }
 function restorePhoto(groups, drop) {
  if (!drop || !drop.photo) return groups || [];
  const next = (groups || []).map(group => ({key: group.key, label: group.label, photos: group.photos.slice()}));
  let group = next.find(item => item.key === drop.key);
  if (!group) {
   group = {key: drop.key, label: drop.label, photos: []};
   next.splice(Math.max(0, Math.min(drop.groupIndex, next.length)), 0, group);
  }
  group.photos.splice(Math.max(0, Math.min(drop.index, group.photos.length)), 0, drop.photo);
  return next;
 }
 function batchText(groups) {
  const lines = ['边拍边录'];
  for (const group of groups || []) lines.push(clip(group.label || group.key || '未命名', 80));
  const note = clip(lines.join('\n'), NOTE_LIMIT);
  const photos = (groups || []).flatMap(group => group.photos || []);
  let used = note.length;
  for (const photo of photos) {
   const room = NOTES_TOTAL_LIMIT - used;
   const source = photo.liveNote || '';
   photo.liveNote = room > 0 ? clip(source, Math.min(NOTE_LIMIT, room)) : '';
   used += photo.liveNote.length;
  }
  return {note, photos};
 }
 return {NOTE_LIMIT, NOTES_TOTAL_LIMIT, FULL_BATCH, overlayText, speechText, shouldSpeak, groupKey, hintKey, autoCaptureKey, canTakeStill, acceptHint, dropPhoto, restorePhoto, batchText};
})();
if (typeof module !== 'undefined') module.exports = LiveLogic;
