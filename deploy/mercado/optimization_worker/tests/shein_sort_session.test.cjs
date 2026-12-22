const test=require('node:test'),assert=require('node:assert/strict');
const {fixture,id}=require('./sort_fixture.cjs');
test('a restarted service cannot reissue start with an unresolved writer',async()=>{
  const f=fixture();
  await f.action('status');
  f.db.stores.terms.set(JSON.stringify(id),{id,mode:'marker-sort-v1',query:'dress',sort:'popular',offset:0,count:0});
  assert.notEqual((await f.action('status')).state,'ready');
  await f.action('start');assert.equal(f.beginCount(),0);
});
test('only a confirmed prefix permits the next offset',async()=>{
  const f=fixture();await f.action('status');
  const saved={id,mode:'marker-sort-v1',query:'dress',sort:'popular',offset:0,count:1,paused:'window_unavailable'};
  f.db.stores.terms.set(JSON.stringify(id),saved);
  f.tab.url=f.tab.url.replace('~0~homepage','~1~viewport=800~homepage~anchor=1');
  assert.ok((await f.action('start')).error);
  saved.prefix_exported=1;
  assert.equal((await f.action('status')).state,'ready');
  assert.equal(f.beginCount(),0);
});
