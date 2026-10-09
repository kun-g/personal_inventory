// IndexedDB: photo bytes live in `blobs`, manifests/drafts in `kv`.
// The collect draft manifest never stores bytes inline, so metadata saves do not rewrite photos.

const DB_NAME = 'youwu';
const DB_VERSION = 1;

let opening = null;

function open() {
  if (!opening) {
    opening = new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains('kv')) db.createObjectStore('kv');
        if (!db.objectStoreNames.contains('blobs')) db.createObjectStore('blobs');
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error('无法打开本机存储'));
    });
  }
  return opening;
}

function run(store, mode, fn) {
  return open().then(db => new Promise((resolve, reject) => {
    const tx = db.transaction(store, mode);
    const os = tx.objectStore(store);
    let result;
    let failed = null;
    try {
      Promise.resolve(fn(os)).then(r => { result = r; }, err => { failed = err; });
    } catch (err) { failed = err; }
    tx.oncomplete = () => (failed ? reject(failed) : resolve(result));
    tx.onerror = () => reject(failed || tx.error || new Error('本机存储失败'));
    tx.onabort = () => reject(failed || tx.error || new Error('本机存储被取消'));
  }));
}

function reqToPromise(req) {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('本机存储读取失败'));
  });
}

export const kv = {
  get: key => run('kv', 'readonly', os => reqToPromise(os.get(key))),
  set: (key, value) => run('kv', 'readwrite', os => reqToPromise(os.put(value, key))),
  del: key => run('kv', 'readwrite', os => reqToPromise(os.delete(key))),
};

export const blobs = {
  get: key => run('blobs', 'readonly', os => reqToPromise(os.get(key))),
  set: (key, value) => run('blobs', 'readwrite', os => reqToPromise(os.put(value, key))),
  del: key => run('blobs', 'readwrite', os => reqToPromise(os.delete(key))),
};

export function blobUrl(record) {
  if (!record || !record.bytes) return null;
  return URL.createObjectURL(new Blob([record.bytes], { type: record.type || 'image/jpeg' }));
}
