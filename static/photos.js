// Store owned bytes, never browser-managed File references, in persistent drafts.
async function snapshotPhoto(file) {
  const bytes = await file.arrayBuffer();
  if (!bytes.byteLength) throw new Error('照片内容为空，请重新选择');
  return { bytes, type: file.type || 'application/octet-stream', name: file.name || 'photo', size: bytes.byteLength };
}
async function photoBytes(photo) {
  try {
    const bytes = photo.blob instanceof Blob ? await photo.blob.arrayBuffer() : photo.bytes instanceof ArrayBuffer ? photo.bytes : await photo.arrayBuffer();
    if (!bytes.byteLength) throw new Error('empty');
    return bytes;
  } catch (error) {
    throw new Error('照片临时文件已失效，请补选照片；物品信息已保留');
  }
}
function photoBlob(photo) {
  return photo.blob instanceof Blob ? photo.blob : photo.bytes instanceof ArrayBuffer ? new Blob([photo.bytes], {type: photo.type}) : photo;
}

async function snapshotBatchPhoto(file){
  // Safari can display an IndexedDB Blob while its bytes are no longer readable.
  // Persist owned ArrayBuffer data and build a fresh Blob only for display/upload.
  return snapshotPhoto(file);
}
