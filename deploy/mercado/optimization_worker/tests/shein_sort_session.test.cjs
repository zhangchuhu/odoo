const test=require('node:test'), assert=require('node:assert/strict');
require('../shein_extension/term_collection.js');
require('../shein_extension/sort_session.js');
const id='a'.repeat(64);
function fixture(){
  const tab={id:4,windowId:2,active:true,url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~0~homepage~sort=popular'};
  const b=SheinTerm.binding(tab.url),requests=[],started=[];
  const storage=()=>{const data={};return {get:async k=>structuredClone(k?{[k]:data[k]}:data),
    set:async o=>Object.assign(data,structuredClone(o)),remove:async k=>delete data[k]}};
  const api={storage:{local:storage(),session:storage()},tabs:{get:async()=>tab,query:async()=>[tab],
    sendMessage:async(t,m)=>m.type==='SHEIN_SORT_CAPABILITIES'?api.cap:new Promise(resolve=>requests.push({m,resolve}))},
    cap:{sort_capability:'controls-v1',document_id:'doc',selected:'recommend'}};
  const create=()=>SheinSortSession.create(api,async()=>'session',fn=>fn(),async(...args)=>started.push(args));
  let session=create();
  const act=(action='start',attempt,native_result)=>session.action({action,attempt,native_result},tab,b);
  const reserve=(i=0)=>session.reserve({...requests[i].m,phase:'select'},{tab,frameId:0});
  const reply=async(state,i=0)=>{
    const {m,resolve}=requests[i];api.cap.selected=state==='verified'?'popular':'recommend';
    resolve({attempt:m.attempt,document_id:'doc',state,selected:api.cap.selected,
      proof:{round_id:id,sort_code:'popular',query:'dress',page:1,refresh:'changed'}});
    await new Promise(r=>setImmediate(r));
  };
  return {tab,act,api,reserve,requests,started,reply,restart(){session=create();}};
}
test('one_start_for_double_click and popup_closed_during_switch',async()=>{
  const f=fixture();await f.act();await f.act();
  assert.equal(f.requests.length,1);assert.equal((await f.act('status')).sort_state.state,'preparing');
  assert.ok(await f.reserve());assert.ok(!await f.reserve());await f.reply('verified');
  assert.equal(f.started.length,1);
});
test('stale_content_script_rejected',async()=>{
  const f=fixture();f.api.cap={};await assert.rejects(f.act(),/upgrade/);assert.equal(f.requests.length,0);
});
for(const change of ['active_tab_changed','navigation_lost_fragment','stale_completion_ignored']){
  test(change,async()=>{const f=fixture();await f.act();await f.reserve();
    if(change==='active_tab_changed')f.tab.active=false;
    else if(change==='navigation_lost_fragment')f.tab.url=f.tab.url.split('#')[0];
    else f.api.cap.document_id='new';
    await f.reply('verified');assert.equal(f.started.length,0);
  });
}
test('takeover_waits_for_quiescence and late_extension_click_after_handoff',async()=>{
  const f=fixture();const {sort_state:s}=await f.act();await assert.rejects(f.act('takeOver',s.attempt));
  await f.reply('needs_native');
  const {sort_state:n}=await f.act('takeOver',s.attempt);
  assert.equal(n.state,'native_active');assert.notEqual(n.attempt,s.attempt);
  assert.ok(!await f.reserve());await assert.rejects(f.act('takeOver',s.attempt));
  await f.act('verifyAndStart',n.attempt);assert.equal(f.requests[1].m.type,'SHEIN_SORT_CHECK');
  await f.reply('verified',1);assert.equal(f.started.length,1);
});
test('lost_reply_after_select and restart_does_not_repeat_unknown_selection',async()=>{
  const f=fixture();await f.act();await f.reserve();await f.reply('unknown');
  f.api.storage.session={get:async()=>({}),set:async()=>{}};f.restart();
  const r=await f.act();assert.equal(r.sort_state.state,'unknown');assert.equal(f.requests.length,1);
  await assert.rejects(f.act('takeOver',r.sort_state.attempt));assert.equal(f.started.length,0);
});
test('refresh_pending_no_double_click and untrusted telemetry ignored',async()=>{
  const f=fixture();await f.act();await f.reserve();await f.reply('unknown');
  const {sort_state:s}=await f.act('status');
  assert.equal(s.reason,'sort_action_unconfirmed');assert.equal(s.can_take_over,false);
  await f.act('verifyAndStart',s.attempt);
  assert.equal(f.requests[1].m.type,'SHEIN_SORT_CHECK');
  await f.reply('verified',1);assert.equal(f.started.length,1);
  assert.equal((await f.act('status')).sort_state.phase,'capture');
});
test('a different sort or offset cannot reuse an unresolved term after session loss',async()=>{
  const f=fixture();await f.act();await f.reserve();await f.reply('unknown');
  f.api.storage.session={get:async()=>({}),set:async()=>{}};f.restart();
  f.tab.url=f.tab.url.replace('popular','rated');
  // Simulate the same term identifier reappearing with a different target.
  const session=SheinSortSession.create(f.api,async()=>'new',fn=>fn(),async()=>assert.fail('capture'));
  await assert.rejects(session.action({action:'start'},f.tab,SheinTerm.binding(f.tab.url)),/conflict/);
  assert.equal(f.requests.length,1);
});

async function handoff(f){
  const {sort_state:s}=await f.act();
  await f.reply('needs_native');
  f.api.cap.native_pending=true;
  return (await f.act('takeOver',s.attempt)).sort_state;
}
test('one native handoff per attempt and blocked outcome survives popup close',async()=>{
  const f=fixture();
  assert.equal((await f.act('status')).sort_state.remaining_ms,null);
  const n=await handoff(f);
  await assert.rejects(f.act('takeOver',n.attempt));
  await assert.rejects(f.act('reportNativeBlocked',n.attempt,'visual_both'));
  await assert.rejects(f.act('reportNativeBlocked','wrong','visual_ambiguous'));
  const s=(await f.act('reportNativeBlocked',n.attempt,'visual_menu_unopened')).sort_state;
  assert.equal(s.state,'blocked');assert.equal(s.reason,'sort_native_menu_unopened');
  assert.equal(s.selection_state,'reserved');assert.equal(s.attempt,n.attempt);
  f.restart();
  assert.equal((await f.act('status')).sort_state.native_result,'visual_menu_unopened');
  await assert.rejects(f.act('verifyAndStart',n.attempt));assert.equal(f.started.length,0);
});
test('lost reply permits check only after possible selection',async()=>{
  const f=fixture(), n=await handoff(f);
  f.api.cap.native_pending=false;
  f.restart();
  await assert.rejects(f.act('reportNativeBlocked',n.attempt,'visual_ambiguous'));
  await f.act('verifyAndStart',n.attempt,'visual_both');
  await assert.rejects(f.act('verifyAndStart',n.attempt,'visual_both'));
  assert.equal(f.requests[1].m.type,'SHEIN_SORT_CHECK');
  assert.equal((await f.act('status')).sort_state.native_result,'visual_both');
  assert.equal(f.started.length,0);
});
test('expired handoff does not renew since',async t=>{
  let now=10000;t.mock.method(Date,'now',()=>now);
  const f=fixture(), n=await handoff(f);
  now+=41000;
  assert.equal((await f.act('status')).sort_state.remaining_ms,19000);
  now+=19000;
  const s=(await f.act('status')).sort_state;
  assert.equal(s.remaining_ms,0);assert.equal(s.since,n.since);
  await assert.rejects(f.act('reportNativeBlocked',n.attempt,'visual_uncalibrated'));
  assert.equal(s.can_take_over,false);
});
test('changed current value invalidates takeover',async()=>{
  const f=fixture(), s=(await f.act()).sort_state;
  await f.reply('needs_native');f.api.cap.selected='popular';
  assert.equal((await f.act('status')).sort_state.can_take_over,false);
  await assert.rejects(f.act('takeOver',s.attempt));
});

test('mixed content cannot offer visual handoff',async()=>{
  const f=fixture();
  const old=await f.act('status');
  assert.equal(old.visual_capability,'visual-native-v1');
  assert.equal(old.page_visual_capability,null);
  f.api.cap.visual_capability='visual-native-v1';
  const n=await handoff(f);
  assert.equal((await f.act('status')).page_visual_capability,'visual-native-v1');
  f.api.cap.document_id='different';
  assert.equal((await f.act('status')).page_visual_capability,null);
  await assert.rejects(f.act('reportNativeBlocked',n.attempt,'visual_ambiguous'));
});
test('lost check reply starts at most once',async()=>{
  const f=fixture(),n=await handoff(f);
  await f.act('verifyAndStart',n.attempt,'visual_option');
  await f.reply('verified',1);
  f.restart();
  await assert.rejects(f.act('verifyAndStart',n.attempt,'visual_option'));
  assert.equal((await f.act('status')).sort_state.state,'collecting');
  assert.equal(f.started.length,1);
});
test('initial proof cannot start after native handoff',async()=>{
  const f=fixture(),n=await handoff(f);
  await f.act('verifyAndStart',n.attempt,'visual_both');
  const {m,resolve}=f.requests[1];
  f.api.cap.selected='popular';
  resolve({...m,state:'verified',proof:{round_id:id,sort_code:'popular',query:'dress',page:1,refresh:'initial'}});
  await new Promise(r=>setImmediate(r));
  assert.equal(f.started.length,0);
  assert.equal((await f.act('status')).sort_state.state,'unknown');
});

test('expired CHECK cannot begin capture or dispatch another action',async t=>{
  let now=10000;t.mock.method(Date,'now',()=>now);
  const f=fixture(),n=await handoff(f);
  now+=60001;
  await assert.rejects(f.act('verifyAndStart',n.attempt),/sort_action_unconfirmed/);
  assert.equal(f.requests.length,1);
  assert.equal(f.started.length,0);
});
test('late proof cannot start collection after the original deadline',async t=>{
  let now=10000;t.mock.method(Date,'now',()=>now);
  const f=fixture(),n=await handoff(f);
  now+=59999;await f.act('verifyAndStart',n.attempt);
  now+=5000;await f.reply('verified',1);
  assert.equal(f.started.length,0);
  assert.equal((await f.act('status')).sort_state.remaining_ms,0);
});
