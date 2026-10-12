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
  const missing = text(hint.missing_evidence);
  const action = text(hint.action);
  if (!missing && !action && hint.capture_suggested === true) {
   return (name ? name + ' · ' : '') + '✓ 信息够了，可以换下一件';
  }
  const title = name ? name + (hint.model_visible ? ' ✓' : '') : '还没看清';
  return [title, missing, action].filter(Boolean).join(' · ');
 }
 function speechText(hint) {
  if (!hint || hint.degraded) return '';
  return overlayText(hint);
 }
 const SPEECH_HELD = '录音时已关闭语音播报，避免被麦克风收成讲解';
 function shouldSpeak(enabled, previous, next, audible) {
  // An open microphone would record the prompt and the later narration pass would treat it as speech.
  if (audible === true) return false;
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
 const FALLBACK_ACTION = '够用了，可以换下一件，信息不全的回头补';
 const RETAKE_LIMIT = 3;
 const CONTEXT_LIMIT = 400;
 const MEMORY_SEEN_LIMIT = 8;
 const AUTO_SHOT_LIMIT = 3;
 function cleanField(value, limit) {
  const clean = text(value).replace(/[\u0000-\u001F\u007F\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/g, '').replace(/\s+/g, ' ').trim();
  return limit && clean.length > limit ? clean.slice(0, limit) : clean;
 }
 function emptyMemory() {
  return {name: '', seen: [], modelVisible: false, retakeStreak: 0};
 }
 function emptyCapture(itemId) {
  return {itemId: Number(itemId) || 1, shots: 0, seen: [], pending: false};
 }
 function captureFeedback(itemNumber, total) {
  return '已抓拍 · 第 ' + itemNumber + ' 件 · 共 ' + total + ' 张';
 }
 function captureSummary(items, photos) {
  return '当前 ' + items + ' 件 · ' + photos + ' 张';
 }
 function preferName(current, incoming) {
  const next = cleanField(incoming, 40);
  const previous = cleanField(current, 40);
  if (!previous) return next;
  if (!next) return previous;
  return next.replace(/\s+/g, '').length > previous.replace(/\s+/g, '').length ? next : previous;
 }
 function itemNote(name, seen) {
  const label = cleanField(name, 40);
  const bits = (Array.isArray(seen) ? seen : []).map(item => cleanField(item, 15)).filter(Boolean);
  const parts = [];
  if (label) parts.push(label);
  if (bits.length) parts.push('已看到：' + bits.join('、'));
  return parts.join(' · ');
 }
 function noteSameItem(falseStreak, hint, hadContext) {
  const streak = Math.max(0, Number(falseStreak) || 0);
  if (hadContext !== true || !hint || hint.degraded || hint.same_item !== false) return {falseStreak: 0, switchItem: false};
  const next = streak + 1;
  if (next >= 2) return {falseStreak: 0, switchItem: true};
  return {falseStreak: next, switchItem: false};
 }
 function planAutoCapture(session, hint) {
  const current = session && typeof session === 'object' ? {
   itemId: Number(session.itemId) || 1,
   shots: Math.max(0, Number(session.shots) || 0),
   seen: (Array.isArray(session.seen) ? session.seen : []).map(item => cleanField(item, 15)).filter(Boolean),
   pending: session.pending === true,
  } : emptyCapture();
  if (!hint || hint.degraded || current.pending) return {session: current, capture: false};
  const name = cleanField(hint.name, 40);
  if (!name) return {session: current, capture: false};
  const seen = cleanField(hint.seen, 15);
  if (current.shots >= AUTO_SHOT_LIMIT) return {session: current, capture: false};
  const pending = {...current, pending: true};
  if (current.shots === 0) {
   return {session: pending, committed: {...current, shots: 1, seen: seen ? [seen] : [], pending: false}, capture: true};
  }
  if (seen && !current.seen.includes(seen)) {
   return {
    session: pending,
    committed: {...current, shots: current.shots + 1, seen: current.seen.concat(seen).slice(-MEMORY_SEEN_LIMIT), pending: false},
    capture: true,
   };
  }
  return {session: current, capture: false};
 }
 function contextText(memory) {
  if (!memory) return '';
  const name = cleanField(memory.name, 40);
  const seen = (Array.isArray(memory.seen) ? memory.seen : []).map(item => cleanField(item, 15)).filter(Boolean);
  const streak = Math.max(0, Math.min(99, Number(memory.retakeStreak) || 0));
  const modelVisible = memory.modelVisible === true;
  if (!name && !seen.length && !modelVisible && streak === 0) return '';
  const lines = ['连续补拍：' + streak];
  if (name) lines.push('名称：' + name);
  if (seen.some(item => item.includes('品牌'))) lines.push('品牌：已看到');
  if (seen.some(item => /规格|容量|净含量/.test(item))) lines.push('规格：已看到');
  if (modelVisible) lines.push('型号：已看清');
  if (seen.length) lines.push('已看到：' + seen.join('、'));
  const body = lines.join('\n');
  return body.length <= CONTEXT_LIMIT ? body : body.slice(0, CONTEXT_LIMIT);
 }
 function absorbMemory(memory, hint) {
  const current = memory && typeof memory === 'object' ? {
   name: cleanField(memory.name, 40),
   seen: (Array.isArray(memory.seen) ? memory.seen : []).map(item => cleanField(item, 15)).filter(Boolean).slice(-MEMORY_SEEN_LIMIT),
   modelVisible: memory.modelVisible === true,
   retakeStreak: Math.max(0, Math.min(99, Number(memory.retakeStreak) || 0)),
  } : emptyMemory();
  if (!hint || hint.degraded) return {memory: current, hint};
  let next = current;
  const name = cleanField(hint.name, 40);
  if (name) next = {...next, name: preferName(next.name, name)};
  if (hint.model_visible === true) next = {...next, modelVisible: true};
  const seen = cleanField(hint.seen, 15);
  if (seen && !next.seen.includes(seen)) next = {...next, seen: next.seen.concat(seen).slice(-MEMORY_SEEN_LIMIT)};
  const action = text(hint.action);
  const missing = text(hint.missing_evidence);
  const enough = !missing && !action && hint.capture_suggested === true;
  const retake = action !== FALLBACK_ACTION && !!(missing || action);
  let shown = hint;
  if (retake && next.retakeStreak >= RETAKE_LIMIT) {
   shown = {...hint, missing_evidence: '', action: FALLBACK_ACTION, capture_suggested: true};
  } else if (retake) {
   next = {...next, retakeStreak: next.retakeStreak + 1};
  } else if (enough) {
   next = {...next, retakeStreak: 0};
  }
  return {memory: next, hint: shown};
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
 return {NOTE_LIMIT, NOTES_TOTAL_LIMIT, FULL_BATCH, FALLBACK_ACTION, RETAKE_LIMIT, CONTEXT_LIMIT, AUTO_SHOT_LIMIT, SPEECH_HELD, overlayText, speechText, shouldSpeak, groupKey, hintKey, autoCaptureKey, canTakeStill, acceptHint, dropPhoto, restorePhoto, emptyMemory, emptyCapture, captureFeedback, captureSummary, preferName, itemNote, noteSameItem, planAutoCapture, contextText, absorbMemory, batchText};
})();
if (typeof module !== 'undefined') module.exports = LiveLogic;
