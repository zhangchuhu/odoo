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
  f=>f.cap.mode='native-sort-v5']){
  test('reject before capture '+String(change),async()=>{
    const f=fixture();change(f);
    assert.ok((await f.action('start')).error);assert.equal(f.beginCount(),0);
  });
}

for(const [reason,change] of [
  ['sort_window_invalid',f=>f.chrome.windows.get=async id=>({id,type:'popup'})],
  ['sort_window_invalid',f=>f.chrome.windows.get=async id=>({id,type:'normal',incognito:true})],
  ['sort_target_changed',f=>f.switchAway()],
  ['sort_navigation_pending',f=>f.tab.pendingUrl=f.tab.url],
]){
  test('popup refuses unsafe target: '+change,async()=>{
    const f=fixture();change(f);
    assert.equal((await f.action('status')).error,reason);
    assert.equal(f.db.stores.terms.size,0);
  });
}
test('871 starts and exports in the original window without foreground focus',async()=>{
  const f=fixture();
  f.chrome.windows.get=async id=>({id,type:'normal',focused:false});
  f.chrome.windows.getLastFocused=async()=>{throw Error('unexpected foreground lookup');};
  assert.equal((await f.action('status')).state,'ready');
  assert.equal((await f.action('start')).running,true);
  assert.equal((await f.finish()).count,1);
  assert.equal(f.beginCount(),1);
});
