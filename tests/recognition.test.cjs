const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');

test('recognition UI explains cloud processing without stale local-model claims',()=>{
 for(const entry of fs.readdirSync('static',{recursive:true,withFileTypes:true})){
  if(!entry.isFile()||! /\.(html|js|css)$/.test(entry.name))continue;
  const file=path.join(entry.parentPath,entry.name);
  assert.doesNotMatch(fs.readFileSync(file,'utf8'),/本机模型|Mac 本机识别|在这台 Mac 上识别/,file);
 }
 const html=fs.readFileSync('static/index.html','utf8');
 assert.match(html,/新登记的待确认物品会发送预览图到云端识别/);
 assert.match(html,/照片预览会发送到云端 Claude 识别/);
 const script=fs.readFileSync('static/recognition.js','utf8');
 assert.match(script,/等待云端识别/);
 assert.match(script,/云端模型正在识别照片预览/);
});
