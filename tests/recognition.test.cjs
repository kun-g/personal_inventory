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
 assert.match(script,/InventoryModel.name\(\)/);
 assert.match(script,/正在识别照片预览/);
 assert.match(script,/InventoryModel.error\(job\)/);
});

test('collection discloses sending previews and notes to the cloud',()=>{
 const html=fs.readFileSync('static/index.html','utf8');
 const collect=html.match(/<section id="view-collect"[\s\S]*?<\/section>/)[0];
 assert.match(collect,/保存后会把照片预览和填写的说明发送到云端识别/);
 assert.match(collect,/id="batch-note"/);
});

test('feedback form discloses sending opinions and selected suggestions to the cloud',()=>{
 const script=fs.readFileSync('static/review.js','utf8');
 const form=script.match(/<form id="feedback-form">[\s\S]*?<\/form>/)[0];
 assert.match(form,/修改意见和所选建议会发送到云端模型/);
});

test('missing model metadata leaves recognition polling active with cloud fallback', async()=>{
 const vm=require('node:vm');
 const elements={};
 const element=id=>elements[id]??={textContent:'',classList:{add(){},toggle(){}},addEventListener(){},open:true};
 let polls=0;
 const context=vm.createContext({$:element,editItem:{id:'item',photos:['photo']},editPhotosDirty:false,
  InventoryModel:{name(){throw new Error('metadata unavailable');}},clearTimeout(){},setTimeout(){polls++;},
  api:async()=>({status:'queued'}),});
 vm.runInContext(fs.readFileSync('static/recognition.js','utf8'),context);
 await vm.runInContext("loadRecognition('item')",context);
 assert.equal(element('recognition-result').textContent,'等待云端识别…');
 assert.equal(polls,1);
 assert.equal(element('recognize').disabled,true);
});

test('meta HTTP failure does not reject the inventory refresh', async()=>{
 const vm=require('node:vm');
 const refresh=fs.readFileSync('static/app.js','utf8').split('\n').find(line=>line.startsWith('async function refresh()'));
 let configured=false,rendered=false;
 const context=vm.createContext({api:async path=>{if(path==='/api/meta')throw new Error('offline');return [];},
  InventoryModel:{configure(){configured=true;}},locationSelectors(){},enhanceLocationSelect(){},
  renderItems(){rendered=true;},renderLocations(){},db:null,refreshShowcases(){}});
 vm.runInContext(refresh,context);
 await vm.runInContext('refresh()',context);
 assert.ok(configured&&rendered);
});

test('a pre-login reader cannot overwrite a newly resumed recognition request', async()=>{
 const vm=require('node:vm'), elements={}, replies=[];
 const element=id=>elements[id]??={textContent:'',classList:{add(){},toggle(){}},addEventListener(){},open:true};
 const context=vm.createContext({$:element,editItem:{id:'item',photos:['photo']},editPhotosDirty:false,
  clearTimeout(){},setTimeout(){},api:()=>new Promise((resolve,reject)=>replies.push({resolve,reject}))});
 vm.runInContext(fs.readFileSync('static/recognition.js','utf8'),context);
 const old=vm.runInContext("loadRecognition('item')",context);
 const resumed=vm.runInContext("loadRecognition('item')",context);
 replies[1].resolve({status:'queued'});await resumed;
 replies[0].reject(new Error('expired'));await old;
 assert.equal(element('recognition-result').textContent,'等待云端识别…');
 assert.equal(element('recognize').disabled,true);
});
