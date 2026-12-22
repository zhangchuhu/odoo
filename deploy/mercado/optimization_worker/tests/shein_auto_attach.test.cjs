const test=require('node:test'),assert=require('node:assert/strict');
const {fixture,id}=require('./sort_fixture.cjs');
test('no attachment or native messaging during popup status',async()=>{
  const f=fixture();
  const s=await f.action('status');
  assert.equal(s.state,'ready');
  assert.equal(s.count,0);
  assert.equal(s.exported,false);
  assert.equal(s.acknowledged,false);
  assert.equal(f.db.stores.terms.size,0);
  assert.equal(f.beginCount(),0);
  assert.deepEqual(f.nativeCalls,[]);
  for(const action of ['attach','discover'])assert.ok((await f.action(action)).error);
});
for(const change of [f=>f.cap.selected='rated',f=>f.cap.blocked=true,f=>f.tab.active=false,
  f=>f.cap.document_id=null,f=>f.tab.url+='~extra',f=>f.tab.url=f.tab.url.replace(id,'b'.repeat(64)),
  f=>f.chrome.windows.getLastFocused=async()=>({focused:false}),f=>f.cap.mode='native-sort-v5']){
  test('reject before capture '+String(change),async()=>{
    const f=fixture();change(f);
    assert.ok((await f.action('start')).error);assert.equal(f.beginCount(),0);
  });
}
