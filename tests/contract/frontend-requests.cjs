// Execute the existing UI request builders; emit only synthetic request samples.
// No server, browser, network, production data or generated duplicate client.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const samples = [];
const id = '00000000-0000-4000-8000-000000000001';
const location = '00000000-0000-4000-8000-000000000002';
const photo = 'a'.repeat(64) + '.preview.jpg';
const item = {id, version: 1, name: 'Book', location_id: location, precision: 'unknown',
  quantity: null, unit: '件', category: '书籍与资料/书籍', model: '', notes: '',
  identity: 'confirmed', condition: 'usable', photos: [photo]};
const batch = {id, version: 1, status: 'ready', photos: [photo],
  candidates: [{...item, saved: false, selected: true}], feedback: [], existing_links: {}};

function harness(file) {
  const elements = new Map(), drafts = new Map(), messages = [];
  const element = key => {
    if (!elements.has(key)) elements.set(key, {value: '', open: false, disabled: false, dataset: {},
      classList: {add(){}, remove(){}, toggle(){}, contains(){return false;}},
      addEventListener(){}, checkValidity(){return true;}, close(){}, showModal(){},
      querySelectorAll(){return [];}, querySelector(){return null;}, focus(){}});
    return elements.get(key);
  };
  const context = vm.createContext({console, structuredClone, Blob, FormData,
    $: element, document: {getElementById: () => null, querySelectorAll: () => [], querySelector: element},
    uid: () => id, editItem: structuredClone(item), editPhotos: [{id: photo}], editPhotosDirty: false,
    editPhotosBusy: false, fields: ['name','model','category','quantity','precision','unit','condition','identity','notes'],
    InventoryUI: require('../../static/ui-logic.js'),
    escapeHTML: String, quantityText: () => '', pathName: () => '',
    setTimeout(){}, clearTimeout(){}, setInterval(){}, clearInterval(){}, confirm: () => true,
    toast: message => messages.push(message), refresh: async () => {}, loadCompletion(){}, loadRecognition(){},
    loadAttributes: async () => {}, lockPhotoEditor(){}, editFeedback(){}, enhanceSegments(){},
    uploadEditPhotos: async () => [photo], locationCreateID: location,
    store: async (_table, _mode, run) => run({get: k => drafts.get(k), put: (v,k) => drafts.set(k,v), delete: k => drafts.delete(k)}),
    api: async (url, options = {}) => {
      samples.push({source: file, url, method: options.method || 'GET', body: options.body});
      if (url.includes('/book-lookup') && !url.endsWith('/apply')) return {id, isbn: '9787115428028',
        candidates: [{conflicts: [], document: {parameters: {isbn: {value: '9787115428028'}}}}],
        attempts: [], message: '', current_parameters: {}};
      if (url.startsWith('/api/batches')) return structuredClone(batch);
      if (url.startsWith('/api/candidate-merges')) return {batch_id: id, version: 1};
      return structuredClone(item);
    },
  });
  vm.runInContext(fs.readFileSync(file, 'utf8'), context, {filename: file});
  return {context, element, messages, run: source => vm.runInContext(source, context)};
}

async function main() {
  const edit = harness('static/item.js');
  for (const field of edit.context.fields) edit.element('edit-' + field).value = String(item[field] ?? '');
  edit.element('edit-location').value = location;
  edit.element('edit-reason').value = '核对实物';
  await edit.element('edit-form').onsubmit({preventDefault(){}});

  const places = harness('static/locations.js');
  places.run(`locationEdit=${JSON.stringify({id: location, version: 1, archived: 0})}`);
  for (const [method, suffix, fields] of [['PUT','',{name:'盒',code:'BOX',parent_id:null}],
    ['POST','/archive',{archived:true}],['DELETE','',{}]]) {
    await places.context.saveLocation(method, suffix, fields, '整理位置');
  }
  places.element('location-name').value = '盒';
  places.element('location-code').value = 'BOX';
  await places.element('location-form').onsubmit({preventDefault(){}, submitter: {disabled:false}});

  const books = harness('static/books.js');
  books.element('edit-category').value = item.category;
  books.element('book-isbn').value = '9787115428028';
  books.element('detail-dialog').open = true;
  books.run('renderBookLookup=()=>{}');
  await books.context.lookupBook();
  books.element('book-result').querySelector = () => ({querySelectorAll: () => [{dataset:{bookField:'isbn'}}]});
  await books.context.applyBookCandidate(0);

  const attributes = harness('static/attributes.js');
  attributes.element('edit-category').value = item.category;
  attributes.element('edit-reason').value = '核对属性';
  attributes.run(`attributeView={version:0,category:${JSON.stringify(item.category)}};
    attributeDocumentFromForm=()=>({capabilities:[],parameters:{}});renderAttributes=()=>{}`);
  await attributes.context.saveAttributes();

  const review = harness('static/review.js');
  review.context.sampleBatch = structuredClone(batch);
  review.run(`reviewBatches=[sampleBatch];renderReviewList=()=>{};loadBatchList=async()=>{};
    applyReviewWriteState=()=>{};batchMessage=()=>{};syncReview=async()=>{};renderReviewActions=()=>{}`);
  await review.context.commitReviews([{b:review.context.sampleBatch, r:review.context.sampleBatch.candidates[0]}]);
  review.context.openFeedback(review.context.sampleBatch, [id], '保留照片');
  review.element('feedback-opinion').value = '保留照片';
  await review.element('feedback-form').onsubmit({preventDefault(){}});
  await review.context.regroupReview(review.context.sampleBatch, 'split', [id]);
  await review.context.dismissLinkedReview({dataset:{batch:id,dismissCandidate:id}});
  await review.context.dismissLinkedReview({dataset:{batch:id,dismissItem:id,dismissPhotos:JSON.stringify([photo])}});

  const collect = harness('static/batches.js');
  collect.element('batch-location').value = location;
  collect.run(`batchRestored=true;batchUpload=${JSON.stringify({id, location_id:location, note:'封底',photos:[{id:photo}]})};
    persistBatchUpload=async()=>{};resetBatchUpload=async()=>{};renderBatchPhotos=()=>{};
    renderBatchProgress=()=>{};loadBatchList=async()=>{};switchView=()=>{}`);
  await collect.element('batch-start').onclick();

  const duplicate = harness('static/duplicates.js');
  duplicate.context.reviewSaving = false;
  duplicate.context.reviewSession = 1;
  duplicate.context.reviewDirty = new Set();
  duplicate.context.setReviewSaving = () => {};
  duplicate.context.reviewStatus = () => {};
  duplicate.context.closeReviewSession = () => {};
  duplicate.context.loadBatchList = async () => {};
  duplicate.context.batchMessage = () => {};
  duplicate.element('review-detail').querySelectorAll = selector => selector.includes('data-merge-photo') ? [{dataset:{mergePhoto:photo}}] : [];
  duplicate.context.renderCandidateMerge(batch, batch.candidates[0], {version:1,merge_plan:{item,
    attribute_version:0, photos:[photo], conflicts:[], warnings:[], suggested_action:'same_item',
    candidate_quantity:item,candidate_location_id:location,attribute_notice:''}});
  await duplicate.element('candidate-merge-form').onsubmit({preventDefault(){}});
  await duplicate.context.undoCandidateMerge(id);

  const expected = [
    ['PUT',`/api/items/${id}`],['POST','/api/locations'],['PUT',`/api/locations/${location}`],
    ['DELETE',`/api/locations/${location}`],['POST',`/api/locations/${location}/archive`],
    ['POST',`/api/items/${id}/book-lookup`],['POST',`/api/items/${id}/book-lookup/apply`],
    ['PUT',`/api/items/${id}/attributes`],['POST','/api/batches'],
    ...['commit','feedback','regroup','dismiss-linked','merge'].map(action=>['POST',`/api/batches/${id}/${action}`]),
    ['POST',`/api/candidate-merges/${id}/revert`],
  ];
  for (const [method,url] of expected) assert.ok(samples.some(s=>s.method===method && s.url===url), `${method} ${url} was not emitted`);
  process.stdout.write(JSON.stringify(samples));
}

main().catch(error => { console.error(error); process.exitCode = 1; });
