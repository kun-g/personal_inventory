'use strict';
// Metadata supplies the existing localized messages; branches use stable codes.
const InventoryModel = (() => {
 let metadata = {};
 function configure(value) { metadata = value || {}; }
 function error(job, fallback = '') {
  if (!job) return fallback;
  const code = job.error_code || job.code;
  const reason = job.details?.reason;
  const messages = metadata.errors || {};
  let message;
  if (['model_unavailable', 'model_rejected'].includes(code)) {
   message = /^http_\d+$/.test(reason || '') ? messages.http?.replace('{status}', reason.slice(5)) : messages[reason];
   if (job.details?.context === 'book' && ['unparseable', 'invalid_output'].includes(reason)) message = messages.book_invalid_output;
  } else if (code === 'not_ready' && reason === 'preview') message = messages.preview;
  if (message && job.details?.feedback) message += '原建议与修改意见已保留，可重试或手动修改。';
  return message || job.error || fallback;
 }
 function name() { return metadata.name || ''; }
 return { configure, error, name };
})();
if (typeof module !== 'undefined') module.exports = InventoryModel;
