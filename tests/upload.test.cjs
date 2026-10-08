const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
function setup(){
 let xhr,tick,now=0,cleared=false;
 class Request{
  constructor(){xhr=this;this.upload={};}
  open(){} setRequestHeader(){} send(){}
  abort(){this.aborted=true;this.onabort();}
 }
 const context=vm.createContext({XMLHttpRequest:Request,Date:{now:()=>now},setInterval:f=>(tick=f,1),clearInterval:()=>cleared=true});
 vm.runInContext(fs.readFileSync('static/upload.js','utf8'),context);
 const events=[];const handle=context.uploadPhotoWithProgress({},p=>events.push(p));
 return {xhr,events,handle,advance:ms=>{now+=ms;tick();},cleared:()=>cleared};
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
