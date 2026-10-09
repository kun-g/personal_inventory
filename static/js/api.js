// Same-origin JSON client. Every error carries the backend's Chinese message.
import { emit } from './bus.js';

export class ApiError extends Error {
  constructor(message, status, body) { super(message); this.status = status; this.body = body || {}; }
}

let online = navigator.onLine;
export const isOnline = () => online;
function setOnline(value) {
  if (online !== value) { online = value; emit('network', value); }
}
addEventListener('online', () => setOnline(true));
addEventListener('offline', () => setOnline(false));

export async function api(path, { method = 'GET', body, timeout = 30000 } = {}) {
  const headers = { 'X-Inventory-Client': 'web' };
  let payload;
  if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body); }
  let res;
  try {
    res = await fetch(path, { method, headers, body: payload, credentials: 'same-origin', signal: AbortSignal.timeout(timeout) });
  } catch {
    setOnline(false);
    throw new ApiError('网络中断，内容仍在本机', 0);
  }
  setOnline(true);
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (res.status === 401 && !path.startsWith('/api/login')) emit('unauthorized');
  if (!res.ok) throw new ApiError(data?.error || `请求失败（${res.status}）`, res.status, data);
  return data;
}

// XHR gives byte-level progress for photo uploads; abort() lets the user stop and keep the draft.
export function uploadPhoto(blob, name, onProgress) {
  const xhr = new XMLHttpRequest();
  const promise = new Promise((resolve, reject) => {
    const form = new FormData();
    form.append('photo', blob, name || 'photo.jpg');
    xhr.open('POST', '/api/photos');
    xhr.setRequestHeader('X-Inventory-Client', 'web');
    xhr.timeout = 120000;
    xhr.upload.onprogress = e => e.lengthComputable && onProgress?.(e.loaded / e.total);
    xhr.onload = () => {
      setOnline(true);
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300 && data?.id) resolve(data);
      else reject(new ApiError(data?.error || `上传失败（${xhr.status}）`, xhr.status, data));
    };
    xhr.onerror = () => { setOnline(false); reject(new ApiError('网络中断，照片仍在本机', 0)); };
    xhr.ontimeout = () => reject(new ApiError('上传超时，照片仍在本机', 0));
    xhr.onabort = () => reject(new ApiError('已停止上传', -1));
    xhr.send(form);
  });
  promise.abort = () => xhr.abort();
  return promise;
}

export const photoURL = (id, variant) => (variant === 'cutout' ? `/photos/${id.slice(0, 64)}.cutout.webp` : `/photos/${id}`);
