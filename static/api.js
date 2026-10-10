'use strict';
// HTTP transport only: callers own drafts, operation IDs and explicit retries.
const api = (() => {
 let onUnauthorized = () => {}, onConnection = () => {};
 let authGeneration = 0;
 const hints = {
  auth_required: '请重新登录',
  version_conflict: '记录已更新，请重新打开后重试',
  batch_notes_conflict: '请打开原批次核对',
  location_deleted: '请重新选择位置后重试',
  location_archived: '请重新选择位置后重试',
  rate_limited: '请求过于频繁，请稍后重试',
  busy: '正在处理中，请稍后重试',
  not_ready: '尚未准备好，请稍后重试',
 };
 function retryHint(data) {
  return hints[data.code] || ({refresh:'请刷新后核对再重试', wait:'请稍后重试',
   same:'请重试，记录仍保留', never:''}[data.retry] || '');
 }
 function failure(data, status, fallback = '请求失败') {
  if (!data || typeof data !== 'object') data = {};
  const hint = retryHint(data);
  // Keep the existing model-error metadata and localized server messages.
  const message = typeof InventoryModel === 'undefined' ? data.error : InventoryModel.error(data);
  if (status >= 500 && !message && !hint) fallback = '服务器暂时不可用，请稍后重试';
  return Object.assign(new Error(message || hint || fallback), {
   error:data.error, code:data.code, retry:data.retry, details:data.details,
   batch_id:data.batch_id, version:data.version, status, retryHint:hint,
  });
 }
 function authentication(path, status, generation) {
  if (path.split('?')[0] === '/api/login') {
   if (status >= 200 && status < 300) authGeneration++;
  } else if (status === 401 && generation === authGeneration) onUnauthorized();
 }
 function prepare(options) {
  const headers = new Headers(options.headers);
  // Existing CSRF convention: browser Origin + X-Inventory-Client, no new token.
  headers.set('X-Inventory-Client', 'web');
  let body = options.body;
  if (body && !(body instanceof FormData)) {
   headers.set('Content-Type', 'application/json');
   body = JSON.stringify(body);
  }
  return {headers, body};
 }
 async function raw(path, options = {}) {
  const {timeout = 60000, background = false, ...request} = options;
  const {headers, body} = prepare(request);
  const generation = authGeneration;
  let response;
  try {
   response = await fetch(path, {...request, headers, body,
    signal:request.signal || (timeout === null ? undefined : AbortSignal.timeout(timeout))});
  } catch (cause) {
   if (!background) onConnection(false);
   throw Object.assign(new Error('连接中断，记录仍保留在本机，请重试'), {cause});
  }
  if (!background) onConnection(true);
  authentication(path, response.status, generation);
  // Raw responses preserve Range (206), cache validation (304), and binary data.
  if (!response.ok && response.status !== 304) {
   let data;
   try { data = await response.json(); } catch { /* Proxy/HTTP errors may not be JSON. */ }
   throw failure(data, response.status);
  }
  return response;
 }
 async function request(path, options) {
  const response = await raw(path, options);
  if ([204, 304].includes(response.status)) return null;
  try { return await response.json(); }
  catch (cause) { throw Object.assign(new Error('服务器返回异常，请重试'), {status:response.status, cause}); }
 }
 // XHR is required for actual upload byte progress; share headers/auth/errors.
 // The existing deadlines, cancellation messages and caller-owned retry stay intact.
 function upload(path, form, onProgress) {
  const xhr = new XMLHttpRequest();
  const generation = authGeneration;
  let lastActivity = Date.now(), settled = false, watchdog;
  const promise = new Promise((resolve, reject) => {
   const finish = (error, data) => {
    if (settled) return;
    settled = true; clearInterval(watchdog);
    error ? reject(typeof error === 'string' ? new Error(error) : error) : resolve(data);
   };
   xhr.open('POST', path);
   prepare({body:form}).headers.forEach((value, key) => xhr.setRequestHeader(key, value));
   xhr.timeout = 120000;
   xhr.upload.onprogress = event => {
    lastActivity = Date.now();
    onProgress({sent:event.loaded, total:event.lengthComputable ? event.total : null, phase:'upload'});
   };
   xhr.upload.onload = () => { lastActivity = Date.now(); onProgress({phase:'processing'}); };
   xhr.onload = () => {
    if (settled) return;
    authentication(path, xhr.status, generation);
    let data;
    try { data = JSON.parse(xhr.responseText); } catch {
     finish(failure(null, xhr.status, '服务器返回异常，请重试')); return;
    }
    if (xhr.status < 200 || xhr.status >= 300) {
     finish(failure(data, xhr.status, `上传失败（${xhr.status}）`)); return;
    }
    finish(null, data);
   };
   xhr.onerror = () => finish('连接中断，请检查手机与 Mac 是否仍在同一 Wi-Fi');
   xhr.onabort = () => finish('已停止上传，照片仍保留，可重试');
   xhr.ontimeout = () => finish('上传超过 120 秒，已停止等待，请重试');
   watchdog = setInterval(() => {
    if (Date.now() - lastActivity >= 30000) {
     finish('连续 30 秒没有上传进展或服务器回复，已停止等待，请重试'); xhr.abort();
    }
   }, 1000);
   xhr.send(form);
  });
  return {promise, cancel:() => xhr.abort()};
 }
 request.configure = hooks => {
  if (hooks.onUnauthorized) onUnauthorized = hooks.onUnauthorized;
  if (hooks.onConnection) onConnection = hooks.onConnection;
 };
 request.raw = raw;
 request.upload = upload;
 request.retryHint = retryHint;
 return request;
})();
if (typeof module !== 'undefined') module.exports = api;
