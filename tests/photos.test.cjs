const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const context=vm.createContext({Blob,ArrayBuffer,Error});
vm.runInContext(fs.readFileSync('static/photos.js','utf8'),context);
test('snapshot owns bytes after original mobile File becomes invalid',async()=>{
 let valid=true;
 const file={name:'camera.jpg',type:'image/jpeg',size:3,arrayBuffer:async()=>{if(!valid)throw new Error('The object can not be found here.');return new Uint8Array([1,2,3]).buffer;}};
 const saved=structuredClone(await context.snapshotPhoto(file));
 valid=false;
 assert.deepEqual([...new Uint8Array(await context.photoBytes(saved))],[1,2,3]);
 assert.equal(context.photoBlob(saved).size,3);
});
test('legacy expired File gives a recoverable message',async()=>{
 await assert.rejects(context.photoBytes({arrayBuffer:async()=>{throw new Error('NotFoundError');}}),/补选照片/);
});
test('batch draft survives source expiry and a persistent round trip',async()=>{
 let valid=true;
 const file={name:'part.jpg',type:'image/jpeg',arrayBuffer:async()=>{
  if(!valid)throw new Error('NotFoundError');
  return new Uint8Array([4,5,6]).buffer;
 }};
 const saved=structuredClone(await context.snapshotBatchPhoto(file));
 valid=false;
 assert.ok(saved.bytes instanceof ArrayBuffer);
 assert.equal(saved.blob,undefined);
 assert.deepEqual([...new Uint8Array(await context.photoBytes(saved))],[4,5,6]);
 assert.equal(context.photoBlob(saved).size,3);
});
