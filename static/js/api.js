// API wrapper: JSON + X-Inventory-Client header + Chinese error extraction + offline hooks.

export class ApiError extends Error {
  constructor(status, message, data) {
    super(message);
    this.status = status;
    this.code = data && data.code;
    this.data = data || {};
  }
  get conflict() { return this.status === 409; }
  get offline() { return this.status === 0; }
}

let offlineHook = null;
export function onOfflineChange(fn) { offlineHook = fn; }
function reportOffline(off) { if (offlineHook) offlineHook(off); }

async function request(path, { method = 'GET', body, form } = {}) {
  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  if (form !== undefined) init.body = form;
  if (method !== 'GET') init.headers['X-Inventory-Client'] = 'web';
  let res;
  try {
    res = await fetch(path, init);
  } catch (err) {
    reportOffline(true);
    throw new ApiError(0, '连接中断，请检查网络后重试');
  }
  reportOffline(false);
  let data = null;
  const text = await res.text();
  if (text) { try { data = JSON.parse(text); } catch { data = null; } }
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith('/api/login') && !path.startsWith('/api/session')) {
      window.dispatchEvent(new CustomEvent('inventory:unauthorized'));
    }
    throw new ApiError(res.status, (data && data.error) || `请求失败（${res.status}）`, data);
  }
  return { data, replayed: res.headers.get('X-Inventory-Replayed') === 'true', status: res.status };
}

export const api = {
  get: path => request(path).then(r => r.data),
  post: (path, body) => request(path, { method: 'POST', body }).then(r => ({ data: r.data, replayed: r.replayed, status: r.status })),
  put: (path, body) => request(path, { method: 'PUT', body }).then(r => ({ data: r.data, replayed: r.replayed, status: r.status })),
  patch: (path, body) => request(path, { method: 'PATCH', body }).then(r => r.data),
  del: (path, body) => request(path, { method: 'DELETE', body }).then(r => r.data),
};

// XHR for byte-level upload progress (fetch cannot report upload progress).
export function uploadPhoto(blob, type, name, onProgress) {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append('photo', new File([blob], name || 'photo.jpg', { type: type || 'image/jpeg' }));
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/photos');
    xhr.setRequestHeader('X-Inventory-Client', 'web');
    xhr.upload.onprogress = event => {
      if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
    };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300 && data && data.id) {
        reportOffline(false);
        resolve(data);
      } else {
        reject(new ApiError(xhr.status, (data && data.error) || `上传失败（${xhr.status}）`, data));
      }
    };
    xhr.onerror = () => { reportOffline(true); reject(new ApiError(0, '连接中断，请检查网络后重试')); };
    xhr.onabort = () => reject(new ApiError(0, '上传已停止'));
    xhr.send(form);
  });
}
