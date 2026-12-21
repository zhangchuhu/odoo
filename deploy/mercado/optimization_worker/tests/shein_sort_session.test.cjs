const test=require('node:test'),assert=require('node:assert/strict');
const {fixture,key}=require('./sort_fixture.cjs');
test('stale scripts and old actions fail closed',async()=>{
  const f=fixture();
  for(const a of ['startNative','beginVerified','cancelNative','verifyOnly','reportNativeBlocked','start','takeOver','verifyAndStart','anything'])await assert.rejects(f.act(a));
  delete f.cap.mode;await assert.rejects(f.act(),/upgrade/);assert.ok(!f.api.arm);
});
test('lost ARM response and browser session loss never grant',async()=>{
  const f=fixture();f.api.lost=true;assert.equal((await f.act()).next,'blocked');
  f.api.storage.session.remove(key);f.restart();f.cap.selected='popular';
  assert.equal((await f.act()).sort_state.state,'unknown');assert.equal(f.requests.length,0);
});
test('inconsistent local intent blocks a first-read shortcut',async()=>{
  const f=fixture();await f.api.storage.local.set({[key]:{owner:'extension',attempt:'old'}});
  f.cap.selected='popular';assert.equal((await f.act()).sort_state.state,'unknown');assert.ok(!f.api.arm);
});
test('popup must start the same document, term offset and sort it inspected',async()=>{
  for(const changed of [{document_id:'new'},{offset:1},{target:'rated'},{window:3},{query:'shoe'}]){
    const f=fixture();
    const r=await f.act('status');assert.equal(r.sort_state.document_id,'doc');
    await assert.rejects(f.act('attach',null,changed));
    assert.ok(!f.api.arm);
  }
});
test('same-offset pause never grants after session loss',async()=>{
  const f=fixture();
  assert.equal((await f.act('attach',null,{},'same')).sort_state.state,'unknown');
  assert.ok(!f.api.arm);
});
