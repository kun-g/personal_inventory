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

// Compare JPEG image data while ignoring export metadata (EXIF, comments, etc.).
// Keep compressed pixels and decoding tables exact; do not merge merely similar images.
function photoContentParts(photo){
 if(!(photo.bytes instanceof ArrayBuffer))return null;
 const data=new Uint8Array(photo.bytes);
 if(data[0]!==255||data[1]!==216)return [data];
 const parts=[data.subarray(0,2)];let at=2;
 while(at<data.length){
  if(data[at]!==255)return [data];
  const start=at;while(data[at]===255)at++;
  const marker=data[at++];
  if(marker===218||marker===217){parts.push(data.subarray(start));return parts;}
  if(at+1>=data.length)return [data];
  const length=data[at]*256+data[at+1];if(length<2||at+length>data.length)return [data];
  const end=at+length;
  if(!((marker>=224&&marker<=239)||marker===254))parts.push(data.subarray(start,end));
  at=end;
 }
 return [data];
}
function samePhotoBytes(a,b){
 const left=photoContentParts(a),right=photoContentParts(b);
 if(!left||!right||left.reduce((n,p)=>n+p.length,0)!==right.reduce((n,p)=>n+p.length,0))return false;
 let r=0,j=0;
 for(const part of left)for(let i=0;i<part.length;i++){
  while(j===right[r].length){r++;j=0;}
  if(part[i]!==right[r][j++])return false;
 }
 return true;
}
