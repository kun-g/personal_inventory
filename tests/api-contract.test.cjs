const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {endpoints, validate, inventory} = require('./contract/frontend-endpoints.cjs');
const contract = JSON.parse(fs.readFileSync('docs/api/openapi.json', 'utf8'));

test('every frontend method/path template, including uploads and native images, exists in OpenAPI', () => {
 const requests = inventory();
 validate(requests, contract);
 for (const endpoint of [['POST','/api/photos'], ['GET','/photos/{}'], ['GET','/api/locations/{}/qr'],
  ['DELETE','/api/locations/{}'], ['POST','/api/locations/{}/archive']]) {
  assert.ok(requests.some(request => JSON.stringify(request) === JSON.stringify(endpoint)), endpoint.join(' '));
 }
});

test('contract check rejects missing endpoints, wrong methods and unsupported dynamic builders', () => {
 for (const source of ["api('/api/missing')", "api('/api/items/'+id+'/history',{method:'DELETE'})",
  "api(`/api/items/${id}/typo`)", "api.upload('/api/missing',form,onProgress)"]) {
  assert.throws(() => validate(endpoints(source), contract), /missing from OpenAPI/);
 }
 assert.throws(() => endpoints('api(dynamicURL, options)'), /explicit contract coverage/);
 assert.throws(() => endpoints(`function saveLocation(method,suffix) {
  api('/api/locations/'+location.id+suffix,{method});
 } saveLocation(action,'');`), /Expected a literal/);
});

test('contract check rejects deprecated agent aliases even when present in OpenAPI', () => {
 for (const source of ["api('/api/agent/operations/'+id)",
  "api(`/api/agent/items/${id}`,{method:'PUT'})",
  "api.raw('/api/'+'agent/operations/'+id+'?reveal=1')",
  "api.upload('/api/agent/photos',form,onProgress)",
  '<img src="/api/agent/locations/${id}/qr">']) {
  assert.throws(() => validate(endpoints(source), contract), /Deprecated frontend alias/);
 }
});
