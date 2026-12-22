const test=require('node:test'),assert=require('node:assert/strict');
const {fixture,key}=require('./sort_fixture.cjs');
test('pending without popup, one capture even after duplicate observations and restart',async()=>{
  const f=fixture();await f.act();await f.observe();await f.observe();
  assert.equal(f.requests.length,1);
  const {m,resolve}=f.requests.shift();resolve({...m,state:'pending'});
  await new Promise(r=>setImmediate(r));f.restart();
  await f.stable();await f.stable();assert.equal(f.requests.length,1);
  await f.reply();await f.stable();
  assert.equal(f.started.length,1);
  assert.equal((await f.act()).next,'collecting');
  assert.deepEqual(f.api.calls,['attach','confirm','before_begin']);
});
test('already selected auto starts with initial proof only',async()=>{
  const f=fixture();f.cap.selected='popular';await f.act();
  await f.reply('initial');assert.equal(f.started.length,1);
  const g=fixture();await g.act();await g.observe();await g.reply('initial');assert.equal(g.started.length,0);
});
test('only focus changed, wrong frame or no input never verifies',async()=>{
  const f=fixture();await f.act();f.cap.selected='popular';await f.observe(1);
  await f.stable();assert.equal(f.requests.length,0);assert.equal(f.started.length,0);
});
for(const fault of ['inactive','document','window','wrongQuery','cancel','stale','revision','old','captcha','recheck','noRefresh']){
  test('no initiation after '+fault,async()=>{
    const f=fixture();await f.act();await f.observe();
    if(fault==='inactive')f.tab.active=false;
    if(fault==='document')f.cap.document_id='new';
    if(fault==='window')f.tab.windowId++;
    if(fault==='wrongQuery')f.tab.url=f.tab.url.replace('dress','skirt');
    if(fault==='cancel')f.api.denied=true;
    if(fault==='captcha')f.cap.blocked=true;
    if(fault==='stale')f.api.stale=true;
    if(fault==='recheck'){
      const send=f.api.tabs.sendMessage;
      f.api.tabs.sendMessage=async(t,m)=>{
        const r=await send(t,m);
        if(m.type==='SHEIN_SORT_RECHECK')delete f.cap.sort_attempt;
        return r;
      };
    }
    if(['revision','old'].includes(fault)){
      let disk=(await f.api.storage.local.get(key))[key];
      if(fault==='revision')disk.revision++;else disk.mode='native-sort-v2';
      await f.api.storage.local.set({[key]:disk});
    }
    await f.reply('changed',fault==='noRefresh'?'sort_refresh_unconfirmed':null);
    assert.equal(f.started.length,0);
    if(fault==='noRefresh')assert.equal((await f.act('status')).sort_state.reason,'sort_refresh_unconfirmed');
  });
}
test('slow visual operations are not expired by a local deadline',async()=>{
  const now=Date.now;
  try{
    const f=fixture();await f.act();Date.now=()=>now()+636000;
    assert.equal((await f.act('status')).next,'waiting');
    await f.observe();await f.reply();assert.equal(f.started.length,1);
  }finally{Date.now=now;}
});
test('restart during starting does not dispatch a second begin',async()=>{
  const f=fixture();await f.act();
  const s=(await f.api.storage.session.get(key))[key];s.state='starting';s.begin_count=1;
  for(const store of Object.values(f.api.storage))await store.set({[key]:s});
  f.restart();assert.equal((await f.act()).next,'blocked');assert.equal(f.started.length,0);
});

test('duplicate results page on another tab never arms',async()=>{
  const f=fixture();
  f.api.tabs.query=async q=>q.active?[f.tab]:[f.tab,{...f.tab,id:22}];
  await assert.rejects(f.act());assert.ok(!f.api.arm);
});
test('window loses focus after last capture',async()=>{
  const f=fixture();f.api.windows={getLastFocused:async()=>({id:33,focused:true})};
  await assert.rejects(SheinSortSession.ensureFocused(f.api,f.tab));
});
test('same offset must resume the persisted attempt without another arm or begin',async()=>{
  const f=fixture();f.cap.selected='popular';await f.act();await f.reply('initial');
  const original=f.api.arm.attempt;
  f.restart();
  const r=await f.act('attach',null,{},'same');
  assert.equal(r.next,'collecting');
  assert.equal(f.api.arm.attempt,original);
  assert.deepEqual(f.api.calls,['attach','confirm','before_begin','resume']);
  assert.equal(f.started.length,1);
});
test('focus loss before start receipt does not consume it',async()=>{
  const f=fixture();await f.act();await f.observe();
  const query=f.api.tabs.query;
  f.api.tabs.query=async o=>{if(o.url)f.focus(false);return query(o);};
  await f.reply();
  assert.ok(!f.api.calls.includes('before_begin'));
  assert.equal(f.started.length,0);
});
test('lost focus after receipt forbids start or replay',async()=>{
  const f=fixture();await f.act();await f.observe();
  const send=f.api.runtime.sendNativeMessage;
  f.api.runtime.sendNativeMessage=async(h,m)=>{
    const r=await send(h,m);
    if(m.phase==='before_begin')f.focus(false);
    return r;
  };
  await f.reply();f.focus(true);
  await f.act();
  assert.equal(f.api.calls.filter(x=>x==='before_begin').length,1);
  assert.equal(f.started.length,0);
});
test('restart still tracks a focus loss during the last check before the start receipt',async()=>{
  const f=fixture();await f.act();f.restart();await f.observe();
  const send=f.api.tabs.sendMessage,host=f.api.runtime.sendNativeMessage;
  let verified=false,bounced=false;
  f.api.runtime.sendNativeMessage=async(h,m)=>{
    if(m.phase==='verified')verified=true;
    return host(h,m);
  };
  f.api.tabs.sendMessage=async(id,m)=>{
    if(verified&&!bounced&&m.type==='SHEIN_SORT_CAPABILITIES'){
      bounced=true;f.focus(false);f.focus(true);
    }
    return send(id,m);
  };
  await f.reply();
  assert.equal(bounced,true);
  assert.equal(f.api.calls.includes('before_begin'),false);
  assert.equal(f.started.length,0);
});
