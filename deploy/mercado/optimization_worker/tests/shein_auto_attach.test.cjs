const test=require('node:test'),assert=require('node:assert/strict');
const {fixture}=require('./sort_fixture.cjs');
test('942 closing the popup and reopening never cancels or repeats switch',async()=>{
  const f=fixture({manual:true});
  assert.equal((await f.act('status')).next,'waiting');
  assert.equal((await f.act()).next,'close_popup');
  await f.closePopup();await f.advance(300);
  const attempt=f.api.arm.attempt;
  f.restart();
  assert.equal((await f.act()).next,'waiting');
  assert.equal(f.api.arm.attempt,attempt);
  assert.equal((await f.act('status')).sort_state.state,'native_active');
  assert.deepEqual(f.api.calls,['attach','confirm']);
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
test('949 waits outside the popup for two stable original foreground samples',async()=>{
  const f=fixture({manual:true});
  f.focus(false);
  assert.equal((await f.act()).next,'close_popup');
  assert.equal(f.armCount(),0);
  assert.equal((await f.act()).next,'waiting');
  await f.closePopup();
  await f.advance(500);
  assert.equal(f.armCount(),0);
  f.focus(true);
  await f.advance(300);
  assert.equal(f.armCount(),1);
  assert.equal(f.started.length,0);
  await f.closePopup();
  await f.advance(500);
  assert.equal(f.armCount(),1);
});
for(const fault of ['timeout','switch','tab','reload','early','restart','stale','cancel']){
  test('no arm on handoff '+fault,async()=>{
    const f=fixture({manual:true});
    await f.act();
    if(fault==='restart')f.restart();
    if(fault==='cancel')f.api.denied=true;
    if(fault==='timeout')f.focus(false);
    await f.closePopup(fault!=='early');
    if(fault==='switch'){f.focus(true,7);f.focus(true);}
    if(fault==='tab'){f.activate(88);f.activate(4);}
    if(fault==='reload')f.reload();
    if(fault==='stale')f.cap.document_id='new';
    await f.advance(3200);
    assert.equal(f.armCount(),0);
    assert.equal(f.started.length,0);
    if(fault==='timeout')assert.equal((await f.act('status')).sort_state.reason,'sort_focus_timeout');
  });
}
test('handoff states follow the first popup and require Worker acknowledgement',async()=>{
  for(const reject of [null,'bound_wait','waiting_focus','switch','verifying']){
    const f=fixture({manual:true}),send=f.api.runtime.sendNativeMessage,states=[];
    f.api.runtime.sendNativeMessage=async(h,m)=>{
      if(m.phase==='handoff'){
        states.push(m.state);
        return {protocol:'native-sort-v5',ok:m.state!==reject,next:m.state};
      }
      return send(h,m);
    };
    await f.act();
    assert.deepEqual(states,['bound_wait',...(reject==='bound_wait'?['blocked']:[])]);
    await f.closePopup();await f.advance(300);
    if(!reject||reject==='verifying'){
      await f.observe();
      if(!reject)await f.reply();
    }
    if(!reject)assert.deepEqual(states,['bound_wait','waiting_focus','switch','verifying','collecting']);
    else{
      assert.equal(states.at(-1),'blocked');
      assert.equal(f.started.length,0);
    }
  }
});
for(const overlap of ['confirm','arm','bounce','sibling']){
  test('no stale switch when original tab changes during '+overlap,async()=>{
    const f=fixture({manual:true});
    const {api,tab}=f,send=api.runtime.sendNativeMessage,toPage=api.tabs.sendMessage;
    const states=[];
    let changed=false;
    api.tabs.query=async q=>q.url&&changed&&['confirm','arm'].includes(overlap)?[tab,{...tab,id:33}]:[tab];
    api.runtime.sendNativeMessage=async(h,m)=>{
      if(m.phase==='handoff')states.push(m.state);
      if(!changed&&m.phase==='attach'&&api.calls.length&&overlap!=='arm'){
        changed=true;
        if(overlap==='bounce'){f.focus(false);f.focus(true);}
        if(overlap==='sibling'){f.navigateSibling(tab.url);f.navigateSibling('about:blank');}
      }
      return send(h,m);
    };
    api.tabs.sendMessage=async(id,m)=>{
      if(overlap==='arm'&&m.type==='SHEIN_SORT_ARM')changed=true;
      return toPage(id,m);
    };
    await f.act();await f.closePopup();await f.advance(150);
    assert.equal(changed,true);
    assert.equal(states.includes('switch'),false);
    assert.equal(f.armCount(),overlap==='arm'?1:0);
    if(overlap==='bounce'){
      await f.advance(299);
      assert.equal(f.armCount(),0);
      await f.advance(1);
      assert.equal(f.armCount(),1);
      assert.equal(states.at(-1),'switch');
    }else assert.equal(states.at(-1),'blocked');
  });
}
test('a late first sample cannot shorten the 150 ms confirmation interval at the deadline',async()=>{
  const f=fixture({manual:true,firstTickDelay:100});
  f.focus(false);
  await f.act();await f.closePopup();await f.advance(2900);
  f.focus(true);
  // The first focused sample at 2950 leaves only 50 ms before timeout.
  await f.advance(100);
  assert.equal(f.armCount(),0);
  assert.equal((await f.act('status')).sort_state.reason,'sort_focus_timeout');
});
