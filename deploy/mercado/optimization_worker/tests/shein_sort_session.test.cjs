const test=require('node:test'),assert=require('node:assert/strict');
require('../shein_extension/term_collection.js');
require('../shein_extension/sort_session.js');
const id='a'.repeat(64),mode='native-sort-v3',key='sort:'+id+':0:popular';
function fixture(){
  const tab={id:4,windowId:2,active:true,url:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~0~homepage~sort=popular'};
  const b=SheinTerm.binding(tab.url),requests=[],started=[];
  const storage=()=>{const data={};return {get:async k=>structuredClone(k?{[k]:data[k]}:data),
    set:async o=>Object.assign(data,structuredClone(o)),remove:async k=>delete data[k]}};
  const cap={mode,visual_capability:'visual-native-v1',sort_capability:'controls-v1',document_id:'doc',selected:'recommend',native_pending:true};
  const api={storage:{local:storage(),session:storage()},tabs:{get:async()=>tab,query:async()=>[tab],
    sendMessage:async(t,m)=>{
      if(m.type==='SHEIN_SORT_CAPABILITIES')return cap;
      if(m.type==='SHEIN_SORT_CANCEL')return {};
      if(m.type==='SHEIN_SORT_RECHECK')return api.stale?null:api.proof;
      if(m.type==='SHEIN_SORT_ARM'){
        api.arm=m;cap.sort_attempt=m.attempt;
        return api.lost?null:{...m,selected:cap.selected,state:cap.selected===b.sort?'already_selected':'armed'};
      }
      return new Promise(resolve=>requests.push({m,resolve}));
    }}};
  let chain=Promise.resolve();
  function lock(fn){const r=chain.then(fn);chain=r.catch(()=>{});return r;}
  const create=()=>SheinSortSession.create(api,async()=>'session',lock,async(...args)=>started.push(args));
  let session=create();
  const act=(action='startNative',native_result,extra={},resume=false)=>lock(()=>session.action({mode,action,document_id:'doc',offset:0,target:'popular',window:2,query:'dress',attempt:api.arm?.attempt,native_result,...extra},tab,b,resume));
  const observe=(frameId=0)=>lock(()=>{
    cap.selected_at??=Date.now();
    return session.observed(api.arm,{tab,frameId,url:tab.url});
  });
  const reply=async(refresh='changed',reason)=>{
    const {m,resolve}=requests[0];cap.selected='popular';
    resolve(api.proof={...m,state:reason?'unknown':'verified',reason,proof:{round_id:id,sort_code:'popular',query:'dress',page:1,refresh}});
    await new Promise(r=>setImmediate(r));await chain;
  };
  return {tab,cap,act,api,observe,requests,started,reply,restart(){session=create();}};
}
test('one grant, one verification and one capture even across popup reopen',async()=>{
  const f=fixture(),[a,b]=await Promise.all([f.act(),f.act()]);
  assert.equal(a.grant,true);assert.ok(!b.grant);assert.equal(a.sort_state.owner,'native');
  f.restart();assert.ok(!(await f.act('status')).grant);
  assert.equal(await f.observe(1),false);assert.equal(await f.observe(),true);
  await f.observe();assert.equal(f.requests.length,1);
  await f.reply();await f.observe();assert.equal(f.started.length,0);
  assert.equal((await f.act('status')).sort_state.state,'verified');
  await f.act('beginVerified');await f.act('beginVerified');assert.equal(f.started.length,1);
  assert.equal((await f.act('status')).sort_state.state,'collecting');
});
test('already selected never grants and only then accepts initial',async()=>{
  const f=fixture();f.cap.selected='popular';assert.ok(!(await f.act()).grant);
  await f.reply('initial');await f.act('beginVerified');assert.equal(f.started.length,1);
  const g=fixture();await g.act();await g.observe();await g.reply('initial');assert.equal(g.started.length,0);
});
test('stale scripts and old actions fail closed',async()=>{
  const f=fixture();
  for(const a of ['start','takeOver','verifyAndStart','anything'])await assert.rejects(f.act(a));
  delete f.cap.mode;await assert.rejects(f.act(),/upgrade/);assert.ok(!f.api.arm);
});
test('lost ARM response and browser session loss never grant',async()=>{
  const f=fixture();f.api.lost=true;assert.ok(!(await f.act()).grant);
  f.api.storage.session.remove(key);f.restart();f.cap.selected='popular';
  assert.equal((await f.act()).sort_state.state,'unknown');assert.equal(f.requests.length,0);
});
test('legacy local intent blocks a first-read shortcut',async()=>{
  const f=fixture();await f.api.storage.local.set({[key]:{owner:'extension',attempt:'old'}});
  f.cap.selected='popular';assert.equal((await f.act()).sort_state.state,'unknown');assert.ok(!f.api.arm);
});
for(const change of ['inactive','document','window','marker']){
  test('reject stale completion '+change,async()=>{
    const f=fixture();await f.act();await f.observe();
    if(change==='inactive')f.tab.active=false;
    if(change==='document')f.cap.document_id='new';
    if(change==='window')f.tab.windowId++;
    if(change==='marker')f.tab.url=f.tab.url.split('#')[0];
    await f.reply();await f.act('beginVerified').catch(()=>{});
    assert.equal(f.started.length,0);
  });
}
test('delayed ARM and ten minute native selection require a fresh begin',async()=>{
  const f=fixture(),now=Date.now,send=f.api.tabs.sendMessage;
  f.api.tabs.sendMessage=async(t,m)=>{
    const r=await send(t,m);
    if(m.type==='SHEIN_SORT_ARM')Date.now=()=>now()+6000;
    return r;
  };
  try{
    assert.equal((await f.act()).grant,true);
    Date.now=()=>now()+606000;assert.equal(await f.observe(),true);
    Date.now=()=>now()+636000;await f.reply();
    assert.equal((await f.act('status')).sort_state.state,'verified');
    assert.equal(f.started.length,0);await f.act('beginVerified');assert.equal(f.started.length,1);
  }finally{Date.now=now;}
});
for(const fault of ['cancel','stale','revision','old']){
  test('no initiation after '+fault,async()=>{
    const f=fixture();await f.act();await f.observe();
    if(fault==='cancel'){await f.act('cancelNative');await f.act('cancelNative');}
    await f.reply();
    if(fault==='stale')f.api.stale=true;
    if(['revision','old'].includes(fault)){
      let disk=(await f.api.storage.local.get(key))[key];
      if(fault==='revision')disk.revision++;else disk.mode='native-sort-v2';
      await f.api.storage.local.set({[key]:disk});
    }
    await f.act('beginVerified').catch(()=>{});
    assert.equal(f.started.length,0);assert.ok(!(await f.act()).grant);
  });
}
test('verify only uses an existing observed selection',async()=>{
  const f=fixture();await f.act();f.cap.selected='popular';
  await assert.rejects(f.act('verifyOnly'));f.cap.native_pending=false;f.cap.selected_at=Date.now();
  assert.ok(!(await f.act('verifyOnly')).grant);
  await assert.rejects(f.act('verifyOnly'));
  await f.reply();await f.act('beginVerified');assert.equal(f.started.length,1);
});
test('verified value without refresh and absent selection are distinct',async()=>{
  for(const selected of ['recommend','popular']){
    const f=fixture();await f.act();await f.observe();
    const send=f.api.tabs.sendMessage;
    f.api.tabs.sendMessage=(t,m)=>{f.cap.selected=selected;return send(t,m);};
    await f.reply(null,'sort_refresh_unconfirmed');
    const s=(await f.act('status')).sort_state;
    assert.equal(s.reason,selected==='popular'?'sort_refresh_unconfirmed':'sort_action_unconfirmed');
    assert.equal(s.begin_count,0);assert.equal(s.selection_state,'observed');
  }
});
test('blocked report cannot claim unopened when menu was observed',async()=>{
  const f=fixture();await f.act();f.cap.menu_seen=true;
  await assert.rejects(f.act('reportNativeBlocked','menu_unopened'));
  const s=(await f.act('reportNativeBlocked','visual_ambiguous')).sort_state;
  assert.equal(s.reason,'sort_native_unavailable');assert.equal(s.menu_seen,true);
  assert.equal(s.expand_input,'unknown');assert.equal(s.begin_count,0);
});
test('native menu failure records observed input separately',async()=>{
  const f=fixture();await f.act();f.cap.expand_input='observed';f.cap.menu_seen=false;
  const s=(await f.act('reportNativeBlocked','menu_unopened')).sort_state;
  assert.equal(s.reason,'sort_native_menu_unopened');assert.equal(s.expand_input,'observed');
  assert.ok(!(await f.act()).grant);
});
test('popup must start the same document, term offset and sort it inspected',async()=>{
  for(const changed of [{document_id:'new'},{offset:1},{target:'rated'},{window:3},{query:'shoe'}]){
    const f=fixture();
    const r=await f.act('status');assert.equal(r.sort_state.document_id,'doc');
    await assert.rejects(f.act('startNative',null,changed));
    assert.ok(!f.api.arm);
  }
});
test('same-offset pause never grants after session loss',async()=>{
  const f=fixture();
  assert.equal((await f.act('startNative',null,{},'same')).sort_state.state,'unknown');
  assert.ok(!f.api.arm);
});
test('lost observation can only verify, even much later',async()=>{
  const f=fixture();await f.act();f.cap.selected='popular';f.cap.native_pending=false;
  f.cap.selected_at=Date.now();const now=Date.now;
  try{
    Date.now=()=>now()+20001;
    await f.act('verifyOnly');await f.reply();
    assert.equal(f.started.length,0);
  }finally{Date.now=now;}
});
test('two slow native reads like 933 and delayed return cannot regrant or start on cancel',async()=>{
  const now=Date.now;
  try{
    for(const cancel of [true,false]){
      let elapsed=0;
      Date.now=()=>now()+elapsed;
      const f=fixture();assert.equal((await f.act()).grant,true);
      for(const ms of [45780,38607,30000]){
        elapsed+=ms;
        const r=await f.act('status');
        assert.equal(r.grant,false);assert.ok(r.sort_state.elapsed_ms>=elapsed);
      }
      await f.observe();
      if(cancel)await f.act('cancelNative');
      await f.reply();
      assert.equal(f.started.length,0);
      await f.act('beginVerified');
      assert.equal(f.started.length,Number(!cancel));
    }
  }finally{Date.now=now;}
});
test('revocation after RECHECK cannot start an invalidated attempt',async()=>{
  const f=fixture();
  await f.act();await f.observe();await f.reply();
  const send=f.api.tabs.sendMessage;
  f.api.tabs.sendMessage=async(t,m)=>{
    const r=await send(t,m);
    if(m.type==='SHEIN_SORT_RECHECK')delete f.cap.sort_attempt;
    return r;
  };
  const s=(await f.act('beginVerified')).sort_state;
  assert.equal(f.started.length,0);
  assert.equal(s.state,'unknown');
});
