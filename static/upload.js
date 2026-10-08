'use strict';
// Byte progress is from the browser's upload events, not a simulated percentage.
function uploadPhotoWithProgress(form, onProgress){
 const xhr=new XMLHttpRequest();let lastActivity=Date.now(),settled=false,watchdog;
 const promise=new Promise((resolve,reject)=>{
  const finish=(error,data)=>{if(settled)return;settled=true;clearInterval(watchdog);error?reject(new Error(error)):resolve(data);};
  xhr.open('POST','/api/photos');xhr.setRequestHeader('X-Inventory-Client','web');xhr.timeout=120000;
  xhr.upload.onprogress=e=>{lastActivity=Date.now();onProgress({sent:e.loaded,total:e.lengthComputable?e.total:null,phase:'upload'});};
  xhr.upload.onload=()=>{lastActivity=Date.now();onProgress({phase:'processing'});};
  xhr.onload=()=>{let data;try{data=JSON.parse(xhr.responseText);}catch{finish('服务器返回异常，请重试');return;}
   if(xhr.status<200||xhr.status>=300){finish(data.error||`上传失败（${xhr.status}）`);return;}
   finish(null,data);
  };
  xhr.onerror=()=>finish('连接中断，请检查手机与 Mac 是否仍在同一 Wi-Fi');
  xhr.onabort=()=>finish('已停止上传，照片仍保留，可重试');
  xhr.ontimeout=()=>finish('上传超过 120 秒，已停止等待，请重试');
  watchdog=setInterval(()=>{if(Date.now()-lastActivity>=30000){finish('连续 30 秒没有上传进展或服务器回复，已停止等待，请重试');xhr.abort();}},1000);
  xhr.send(form);
 });
 return {promise,cancel:()=>xhr.abort()};
}
