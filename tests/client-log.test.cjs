const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createClientLog} = require('../static/client-log.js');

function storage() {
 const data = new Map();
 return {
  getItem: key => data.has(key) ? data.get(key) : null,
  setItem: (key, value) => data.set(key, String(value)),
 };
}

test('offline events stay capped and flush in order after the network returns', async () => {
 const saved = storage();
 let online = false;
 const sent = [];
 const log = createClientLog({
  storage: saved,
  online: () => online,
  now: () => '2026-10-12T16:28:00.000Z',
  post: async body => { sent.push(body.events.length); return {accepted: body.events.length, dropped: 0}; },
 });
 assert.equal(log.record('live.capture', {name: '笔', recording_id: 'rec'}), true);
 assert.equal(log.pending().length, 1);
 assert.deepEqual(sent, []);
 for (let index = 0; index < 50; index += 1) log.record('live.record_state', {status: '录制中', pending: index});
 assert.equal(log.pending().length, log.limits.maxEvents);
 assert.equal(log.pending()[0].kind, 'live.capture');
 online = true;
 assert.equal(await log.flush(), log.limits.maxEvents);
 assert.equal(log.pending().length, 0);
 assert.equal(sent.reduce((sum, count) => sum + count, 0), log.limits.maxEvents);
 const restored = createClientLog({storage: saved, online: () => false, post: async () => ({accepted: 0, dropped: 0})});
 assert.equal(restored.pending().length, 0);
});

test('online records coalesce into one post', async () => {
 let posted;
 const done = new Promise(resolve => { posted = resolve; });
 const log = createClientLog({
  delay: 20,
  online: () => true,
  post: async body => {
   posted(body.events.map(event => event.kind));
   return {accepted: body.events.length, dropped: 0};
  },
 });
 log.record('live.error', {message: 'a'});
 log.record('live.capture', {name: '笔'});
 const kinds = await Promise.race([
  done,
  new Promise((_, reject) => setTimeout(() => reject(new Error('batch did not flush')), 500)),
 ]);
 assert.deepEqual(kinds, ['live.error', 'live.capture']);
 assert.equal(log.pending().length, 0);
});

test('a 4xx drops that batch and a 5xx keeps it', async () => {
 const rejected = createClientLog({
  delay: 60000,
  online: () => true,
  post: async () => { throw Object.assign(new Error('bad'), {status: 400}); },
 });
 rejected.record('live.error', {message: 'drop-me'});
 rejected.record('live.capture', {name: '笔'});
 assert.equal(await rejected.flush(), 2);
 assert.equal(rejected.pending().length, 0);

 const kept = createClientLog({
  delay: 60000,
  online: () => true,
  post: async () => { throw Object.assign(new Error('down'), {status: 503}); },
 });
 kept.record('live.error', {message: 'later'});
 assert.equal(await kept.flush(), 0);
 assert.equal(kept.pending().length, 1);
});

test('one event clips its text and a failed post keeps the queue', async () => {
 const log = createClientLog({
  online: () => true,
  post: async () => { throw new Error('offline'); },
 });
 log.record('live.error', {message: '错'.repeat(500)});
 assert.equal(log.pending()[0].message.length, log.limits.maxText);
 assert.equal(await log.flush(), 0);
 assert.equal(log.pending().length, 1);
});
