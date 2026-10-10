// Small fail-closed reader for the current client's literal/concatenated URLs.
// No generated endpoint list: read every call site, including dynamic location actions.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function tokens(source) {
 return source.match(/\/\/[^\n]*|\/\*[\s\S]*?\*\/|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`|[\w$]+|[^\s]/g)
  .filter(token => !token.startsWith('//') && !token.startsWith('/*'));
}
function split(tokens, separator) {
 const result = [[]], stack = [];
 for (const token of tokens) {
  if (!stack.length && token === separator) {result.push([]); continue;}
  result.at(-1).push(token);
  if (['(', '[', '{'].includes(token)) stack.push(token);
  if ([')', ']', '}'].includes(token)) assert.equal(stack.pop(), {')':'(', ']':'[', '}':'{'}[token]);
 }
 assert.equal(stack.length, 0, 'Unbalanced request expression');
 return result;
}
function calls(source, name) {
 const stream = tokens(source), found = [];
 for (let i = 0; i < stream.length; i++) {
  if (stream[i] !== name || stream[i-1] === 'function') continue;
  let j = i + 1, kind = '';
  if (stream[j] === '.') {kind = stream[j+1]; j += 2;}
  if (stream[j] !== '(' || (kind && !['raw','upload'].includes(kind))) continue;
  let depth = 1, end = j + 1;
  for (; end < stream.length && depth; end++) {
   if (stream[end] === '(') depth++;
   if (stream[end] === ')') depth--;
  }
  assert.equal(depth, 0);
  found.push({kind, args:split(stream.slice(j+1, end-1), ',')});
 }
 return found;
}
function literal(token) {
 assert.match(token, /^['"`]/, `Expected a literal: ${token}`);
 return vm.runInNewContext(token.replace(/\$\{[^}]+\}/g, '{}'));
}
function url(expression, substitutions = {}) {
 assert.match(expression[0], /^['"`]/, 'New dynamic URL builder needs explicit contract coverage');
 return split(expression, '+').map(part => {
  if (part.length === 1 && /^['"`]/.test(part[0])) return literal(part[0]);
  const variable = part.join('');
  if (variable in substitutions) return substitutions[variable];
  assert.notEqual(variable, 'suffix', 'Unresolved location action suffix');
  return '{}';
 }).join('').split('?')[0];
}
function endpoints(source) {
 const result = [];
 const stream = tokens(source);
 // Aliases hide call sites from this intentionally small parser. Fail closed
 // until an alias form is explicitly supported, including aliases of raw/upload.
 for (let i = 0; i < stream.length; i++) {
  if (stream[i] === '=' && stream[i+1] === 'api' &&
      stream[i+2] !== '(' && !(stream[i+2] === '.' && stream[i+4] === '(')) {
   assert.fail('API aliases need explicit contract coverage');
  }
  if (stream[i] === '.' && ['src','href'].includes(stream[i+1]) && stream[i+2] === '=' &&
      /^['"`]\/(?:api|photos)\//.test(stream[i+3] || '')) {
   let end = i + 3, depth = 0;
   for (; end < stream.length; end++) {
    const token = stream[end];
    if (!depth && [';',',',')','}'].includes(token)) break;
    if (['(', '[', '{'].includes(token)) depth++;
    if ([')', ']', '}'].includes(token)) depth--;
   }
   result.push(['GET', url(stream.slice(i+3, end))]);
  }
 }
 for (const {kind, args} of calls(source, 'api')) {
  let method = kind === 'upload' ? 'POST' : 'GET';
  if (kind !== 'upload' && args[1]) {
   assert.equal(args[1][0], '{', 'New request options builder needs explicit contract coverage');
   const fields = split(args[1].slice(1,-1), ',');
   const field = fields.find(field => field[0] === 'method');
   if (field) {
    if (field.length === 1) {
     // saveLocation forwards both arguments; inspect ALL its literal callers.
     assert.equal(args[0].join(''), "'/api/locations/'+location.id+suffix");
     const actions = calls(source, 'saveLocation');
     assert.ok(actions.length);
     for (const action of actions) {
      assert.equal(action.args[0].length, 1); assert.equal(action.args[1].length, 1);
      result.push([literal(action.args[0][0]), url(args[0], {suffix:literal(action.args[1][0])})]);
     }
     continue;
    }
    assert.equal(field.length, 3, 'New dynamic method needs explicit contract coverage');
    method = literal(field[2]);
   }
  }
  result.push([method, url(args[0])]);
 }
 // Browser-owned img requests: retain cookies, lazy loading, cache/Range and print.
 for (const match of source.matchAll(/\s(?:src|href)=["'](\/(?:api|photos)\/[^"']*)["']/g)) {
  result.push(['GET', match[1].replace(/\$\{[^}]+\}/g, '{}').split('?')[0]]);
 }
 // Photo URLs also appear as JS expressions assigned to src or a lightbox link.
 for (const match of source.matchAll(/(['"])\/photos\/\1\s*\+/g)) result.push(['GET', '/photos/{}']);
 return result;
}
function validate(endpoints, contract) {
 const paths = new Map(Object.entries(contract.paths).map(([path, methods]) => [path.replace(/\{[^}]+\}/g, '{}'), methods]));
 for (const [method, path] of endpoints) {
  assert.ok(!path.startsWith('/api/agent/'), `Deprecated frontend alias: ${method} ${path}`);
  assert.ok(paths.get(path)?.[method.toLowerCase()], `Frontend endpoint missing from OpenAPI: ${method} ${path}`);
 }
}
function inventory() {
 const result = [];
 for (const entry of fs.readdirSync('static', {recursive:true, withFileTypes:true})) {
  if (!entry.isFile() || !/\.(js|html)$/.test(entry.name)) continue;
  const file = path.join(entry.parentPath, entry.name);
  if (file === path.join('static','api.js')) continue;
  const source = fs.readFileSync(file, 'utf8');
  assert.doesNotMatch(source, /\bfetch\s*\(|\bXMLHttpRequest\b/, `Transport bypass in ${file}`);
  try {result.push(...endpoints(source));} catch (error) {error.message = `${file}: ${error.message}`; throw error;}
 }
 return result;
}
module.exports = {endpoints, validate, inventory};
