// IndexedDB key-value store. Photo bytes live here so iOS File references never matter after selection.
const NAME = 'youwu';
let opened;

function open() {
  if (!opened) {
    opened = new Promise((resolve, reject) => {
      const req = indexedDB.open(NAME, 1);
      req.onupgradeneeded = () => { req.result.createObjectStore('kv'); req.result.createObjectStore('blobs'); };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => { opened = null; reject(req.error); };
    });
  }
  return opened;
}

async function run(store, mode, fn) {
  const db = await open();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(store, mode);
    const req = fn(tx.objectStore(store));
    tx.oncomplete = () => resolve(req?.result);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error || new Error('本机存储失败'));
  });
}

export const kvGet = key => run('kv', 'readonly', s => s.get(key));
export const kvSet = (key, value) => run('kv', 'readwrite', s => s.put(value, key));
export const kvDel = key => run('kv', 'readwrite', s => s.delete(key));

// Store raw bytes (ArrayBuffer) + type; Safari is more reliable with ArrayBuffer than Blob in IDB.
export const blobSet = (key, value) => run('blobs', 'readwrite', s => s.put(value, key));
export const blobGet = key => run('blobs', 'readonly', s => s.get(key));
export const blobDel = key => run('blobs', 'readwrite', s => s.delete(key));

export async function readFileBytes(file) {
  const bytes = await file.arrayBuffer();
  if (!bytes.byteLength) throw new Error('照片读取为空，请重新选择');
  return { bytes, type: file.type || 'image/jpeg', name: file.name || 'photo.jpg' };
}

export function toBlob(record) {
  return new Blob([record.bytes], { type: record.type || 'image/jpeg' });
}
