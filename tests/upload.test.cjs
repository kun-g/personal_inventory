const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
function setup(){
 let xhr,tick,now=0,cleared=false,logins=0;
 class Request{
  constructor(){xhr=this;this.upload={};}
  open(method,path){this.method=method;this.path=path;this.headers=new Headers();}
  setRequestHeader(key,value){this.headers.set(key,value);} send(body){this.body=body;}
  abort(){this.aborted=true;this.onabort();}
 }
 const context=vm.createContext({Headers,FormData,XMLHttpRequest:Request,Date:{now:()=>now},setInterval:f=>(tick=f,1),clearInterval:()=>cleared=true});
 vm.runInContext(fs.readFileSync('static/api.js','utf8'),context);
 vm.runInContext('api',context).configure({onUnauthorized:()=>logins++});
 vm.runInContext(fs.readFileSync('static/upload.js','utf8'),context);
 const events=[];const handle=context.uploadPhotoWithProgress(new FormData(),p=>events.push(p));
 return {xhr,events,handle,advance:ms=>{now+=ms;tick();},cleared:()=>cleared,logins:()=>logins};
}
test('reports actual bytes then server processing and completion',async()=>{
 const s=setup();s.xhr.upload.onprogress({loaded:128,total:512,lengthComputable:true});
 assert.equal(s.events[0].sent,128);assert.equal(s.events[0].total,512);
 s.xhr.upload.onload();assert.equal(s.events[1].phase,'processing');
 s.xhr.status=200;s.xhr.responseText='{"id":"photo"}';s.xhr.onload();
 assert.equal((await s.handle.promise).id,'photo');assert.ok(s.cleared());
});
test('stalled upload stops after 30 seconds and clears its timer',async()=>{
 const s=setup();s.advance(30000);await assert.rejects(s.handle.promise,/连续 30 秒/);assert.ok(s.xhr.aborted);assert.ok(s.cleared());
});
test('progress resets inactivity deadline',async()=>{
 const s=setup();s.advance(29000);s.xhr.upload.onprogress({loaded:128,total:512,lengthComputable:true});s.advance(20000);assert.ok(!s.xhr.aborted);
 s.handle.cancel();await assert.rejects(s.handle.promise,/已停止上传/);
});
test('HTTP failure reports server error',async()=>{
 const s=setup();s.xhr.status=400;s.xhr.responseText='{"error":"照片格式无效"}';s.xhr.onload();await assert.rejects(s.handle.promise,/照片格式无效/);
});
test('upload shares CSRF header and preserves the browser multipart boundary',async()=>{
 const s=setup();
 assert.equal(s.xhr.method,'POST');assert.equal(s.xhr.path,'/api/photos');
 assert.equal(s.xhr.headers.get('X-Inventory-Client'),'web');
 assert.equal(s.xhr.headers.has('Content-Type'),false);assert.ok(s.xhr.body instanceof FormData);
 s.handle.cancel();await assert.rejects(s.handle.promise,/已停止上传/);
});
test('expired upload session returns to login and keeps the error envelope',async()=>{
 const s=setup();s.xhr.status=401;
 s.xhr.responseText=JSON.stringify({error:'请登录',code:'auth_required',retry:'never',details:{reason:'expired'}});
 s.xhr.onload();
 await assert.rejects(s.handle.promise,error=>{
  assert.equal(error.status,401);assert.equal(error.code,'auth_required');assert.equal(error.retry,'never');
  assert.equal(error.details.reason,'expired');return true;
 });
 assert.equal(s.logins(),1);assert.ok(s.cleared());
});
test('non-JSON 401 also returns to login; a late response cannot resolve a cancelled upload',async()=>{
 const s=setup();s.xhr.status=401;s.xhr.responseText='proxy';s.xhr.onload();
 await assert.rejects(s.handle.promise,/服务器返回异常/);assert.equal(s.logins(),1);
 const cancelled=setup();cancelled.handle.cancel();cancelled.xhr.status=200;
 cancelled.xhr.responseText='{"id":"late-photo"}';cancelled.xhr.onload();
 await assert.rejects(cancelled.handle.promise,/已停止上传/);
});

test('a cancelled upload ignores a late 401 and non-JSON 5xx gives a server hint',async()=>{
 const s=setup();s.handle.cancel();s.xhr.status=401;s.xhr.responseText='expired';s.xhr.onload();
 await assert.rejects(s.handle.promise,/已停止上传/);assert.equal(s.logins(),0);
 const failed=setup();failed.xhr.status=503;failed.xhr.responseText='<html>unavailable</html>';failed.xhr.onload();
 await assert.rejects(failed.handle.promise,error=>error.status===503&&error.message==='服务器暂时不可用，请稍后重试');
});
