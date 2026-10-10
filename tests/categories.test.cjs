const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const {webcrypto}=require('node:crypto');

// Load the app's helpers before its DOM event wiring and startup.
const source=fs.readFileSync('static/app.js','utf8').split('async function refresh()')[0];
function setup(fetch){
 const elements={};
 const context=vm.createContext({fetch,AbortSignal,Headers,FormData,crypto:webcrypto,
  document:{getElementById:id=>elements[id],createElement:()=>({}),querySelectorAll:()=>[]}});
 vm.runInContext(fs.readFileSync('static/api.js','utf8'),context);
 vm.runInContext(source,context);
 vm.runInContext('showLogin=()=>{}',context);
 const mount=id=>elements[id]={options:[],fills:0,replaceChildren(...options){this.options=options;this.fills++;}};
 return {context,elements,mount};
}
const success=()=>({ok:true,json:async()=>[{name:'数码设备',children:['音频','可穿戴']},{name:'配饰',children:[]}]});

test('category requests share an in-flight promise and cache results for newly opened forms',async()=>{
 let calls=0,resolve;
 const {context,elements,mount}=setup(()=>{calls++;return new Promise(r=>{resolve=r;});});
 mount('edit-categories');
 const first=context.loadCategorySuggestions();
 const second=context.loadCategorySuggestions();
 assert.equal(calls,1);
 resolve(success());
 await Promise.all([first,second]);
 assert.equal(elements['edit-categories'].fills,1);
 const firstOptions=elements['edit-categories'].options;
 mount('review-categories');
 await context.loadCategorySuggestions();
 assert.equal(calls,1);
 assert.deepEqual(elements['review-categories'].options.map(o=>o.value),['数码设备','数码设备/音频','数码设备/可穿戴','配饰']);
 await context.loadCategorySuggestions();
 assert.equal(elements['edit-categories'].options,firstOptions);
 assert.equal(elements['edit-categories'].fills,1);
 assert.equal(elements['review-categories'].fills,1);
 // The review dialog recreates its datalist; only this new element needs filling.
 mount('review-categories');
 await context.loadCategorySuggestions();
 assert.equal(calls,1);
 assert.equal(elements['edit-categories'].fills,1);
 assert.equal(elements['review-categories'].fills,1);
 assert.equal(elements['review-categories'].options.length,4);
});

for(const failure of [()=>Promise.reject(new Error('offline')),async()=>({ok:false,status:401})]){
 test('category failures leave global connectivity untouched and allow retry',async()=>{
  let calls=0;
  const {context,mount,elements}=setup(()=>++calls===1?failure():Promise.resolve(success()));
  mount('edit-categories');
  await context.loadCategorySuggestions();
  assert.equal(vm.runInContext('serverReachable',context),true);
  assert.equal(elements['edit-categories'].options.length,0);
  vm.runInContext('serverReachable=false',context);
  await context.loadCategorySuggestions();
  assert.equal(calls,2);
  assert.equal(vm.runInContext('serverReachable',context),false);
  assert.equal(elements['edit-categories'].options.length,4);
 });
}
