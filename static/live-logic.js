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
 function overlayText(hint) {
  if (!hint || hint.degraded) return text(hint && hint.action) || '这一帧已跳过';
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
 return {NOTE_LIMIT, NOTES_TOTAL_LIMIT, overlayText, speechText, shouldSpeak, groupKey, hintKey, batchText};
})();
if (typeof module !== 'undefined') module.exports = LiveLogic;
