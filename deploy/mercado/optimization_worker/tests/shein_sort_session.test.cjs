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

test('discovery on the actual first page sends no URL or supplied term and never navigates',async()=>{
  const {api,tab}=fixture();
  const url=tab.url='https://us.shein.com/pdsearch/Red%20dress/?source=private&page=1';
  const binding={id:'a'.repeat(64),query:'red dress',sort:'rated',offset:1,
    fullPage:true,viewport:640,anchor:['123'],anchorY:0};
  api.runtime.sendNativeMessage=async(_,m)=>{
    assert.deepEqual(m,{operation:'shein_sort_context',phase:'discover',query:'red dress',
      window_id:2,tab_id:4,document_id:'doc'});
    return {protocol:'native-sort-v5',ok:true,binding};
  };
  const link=await SheinSortSession.discover(api,tab);
  assert.equal(link.binding.sort,'rated');
  assert.deepEqual(link.binding.anchor,['123']);
  assert.equal(tab.url,url);
  assert.ok(!api.arm);
});
test('no discovery on wrong origin, malformed query, existing task URL or wrong page',async()=>{
  for(const url of ['https://example.org/pdsearch/dress/','https://us.shein.com/pdsearch/%zz/',
    'https://us.shein.com/pdsearch/dress/?page=2','https://us.shein.com/pdsearch/dress/#codex-term=old']){
    const {api,tab}=fixture();tab.url=url;
    await assert.rejects(SheinSortSession.discover(api,tab),/wrong_page/);
    assert.deepEqual(api.calls,[]);
  }
});
test('missing Worker, malformed checkpoint, wrong search and document switch never bind',async()=>{
  for(const fault of ['missing','prefix','query','changed','protocol']){
    const {api,tab,cap}=fixture();
    api.runtime.sendNativeMessage=async()=>{
      if(fault==='changed')cap.document_id='another';
      return {ok:fault!=='missing',protocol:fault==='protocol'?'old':'native-sort-v5',
        binding:{id:'a'.repeat(64),query:fault==='query'?'pants':'dress',fullPage:true,
          sort:'popular',offset:fault==='prefix'?2:0,viewport:null,anchor:[],anchorY:null}};
    };
    await assert.rejects(SheinSortSession.discover(api,tab));
    assert.ok(!api.arm);
  }
});
test('949 discovery is scoped to the parent window even while the popup holds focus',async()=>{
  for(const bad of ['none','type','doc','tab','query','duplicate','lease','page']){
    const {api,tab,cap}=fixture();
    api.windows.getLastFocused=async()=>{throw Error('unexpected focus read')};
    api.windows.get=async id=>({id,type:bad==='type'?'popup':'normal',focused:false});
    api.tabs.query=async q=>{
      if(q.active){assert.equal(q.windowId,2);return bad==='tab'?[]:[tab];}
      return bad==='duplicate'?[tab,{...tab,id:17}]:[tab];
    };
    const send=api.tabs.sendMessage;
    api.tabs.sendMessage=async(t,m)=>bad==='page'&&m.type==='SHEIN_SORT_VALIDATE'?
      {state:'blocked',reason:'sort_wrong_page'}:send(t,m);
    api.runtime.sendNativeMessage=async()=>{
      if(bad==='doc')cap.document_id='reloaded';
      return {ok:bad!=='lease',protocol:'native-sort-v5',binding:{id:'a'.repeat(64),
        query:bad==='query'?'pants':'dress',sort:'popular',offset:0,fullPage:true,
        viewport:null,anchor:[],anchorY:null}};
    };
    if(bad==='none')assert.equal((await SheinSortSession.discover(api,tab)).document_id,'doc');
    else await assert.rejects(SheinSortSession.discover(api,tab),/sort_|document_changed|window_unavailable/);
    assert.ok(!api.arm);
  }
});

test('only a missing first receiver on a unique loaded tab is eligible for page recovery',async()=>{
  for(const [fault,reason] of [
    ['missing','sort_receiver_missing'],['duplicate','sort_binding_conflict'],
    ['loading','message_unavailable'],['timeout','message_unavailable'],
    ['empty','message_unavailable'],['old','sort_extension_upgrade_required'],
    ['after_discovery','sort_target_changed']
  ]){
    const {api,tab,cap}=fixture();
    tab.status=fault==='loading'?'loading':'complete';
    api.tabs.query=async q=>!q.active&&fault==='duplicate'?[tab,{...tab,id:8}]:[tab];
    let calls=0;
    api.tabs.sendMessage=async()=>{
      if(fault==='timeout')throw Error('The message port closed before a response was received.');
      if(fault==='empty')return null;
      if(fault==='old')return {...cap,mode:'old'};
      if(fault==='after_discovery'&&!calls++)return cap;
      throw Error('Could not establish connection. Receiving end does not exist.');
    };
    api.runtime.sendNativeMessage=async(_,m)=>{
      assert.equal(m.phase,'discover');
      api.calls.push(m.phase);
      return {ok:true,protocol:'native-sort-v5',binding:{id:'a'.repeat(64),query:'dress',
        sort:'popular',offset:0,fullPage:true,viewport:null,anchor:[],anchorY:null}};
    };
    await assert.rejects(SheinSortSession.discover(api,tab),{message:reason},fault);
    assert.deepEqual(api.calls,fault==='after_discovery'?['discover']:[]);
    assert.ok(!api.arm);
  }
});
