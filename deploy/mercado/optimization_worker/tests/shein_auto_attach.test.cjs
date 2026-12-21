const test=require('node:test'),assert=require('node:assert/strict');
const {fixture}=require('./sort_fixture.cjs');
test('942 closing the popup and reopening never cancels or repeats switch',async()=>{
  const f=fixture();
  assert.equal((await f.act('status')).next,'waiting');
  assert.equal((await f.act()).next,'switch');
  const attempt=f.api.arm.attempt;
  f.restart();
  assert.equal((await f.act()).next,'waiting');
  assert.equal(f.api.arm.attempt,attempt);
  assert.equal((await f.act('status')).sort_state.state,'native_active');
  assert.deepEqual(f.api.calls,['attach']);
  assert.equal(await f.observe(1),false);
});
test('same selection needs no click',async()=>{
  const f=fixture();f.cap.selected='popular';
  assert.equal((await f.act()).next,'waiting');
  assert.equal(f.requests.length,1);await f.reply('initial');
});
test('wrong tab or rejected binding never arms',async()=>{
  const f=fixture();f.tab.active=false;
  await assert.rejects(f.act());f.tab.active=true;f.api.denied=true;
  await assert.rejects(f.act());assert.ok(!f.api.arm);
});
