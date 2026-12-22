const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const {fixture}=require('./sort_fixture.cjs');
async function popup(f,delay=0){
  const buttons={},actions=[];
  let deliver;
  const status=new Promise(resolve=>{deliver=resolve;});
  function element(){return {style:{},append(){},setAttribute(){},replaceChildren(){},set id(id){buttons[id]=this;}};}
  const chrome={tabs:f.chrome.tabs,windows:f.chrome.windows,runtime:{getManifest:()=>({version:'0.10.3'}),sendMessage:async msg=>{
    actions.push(msg.action);if(delay)await status;
    return f.action(msg.action,msg);
  }}};
  const ctx=vm.createContext({chrome,URL,window:{close:()=>f.closePopup?.()},location:{},document:{body:element(),createElement:element,getElementById:element},setTimeout,clearTimeout});
  for(const name of ['term_collection','popup_entry'])vm.runInContext(fs.readFileSync(require.resolve('../shein_extension/'+name+'.js'),'utf8'),ctx);
  const flush=()=>new Promise(resolve=>setImmediate(resolve));
  await flush();
  return {buttons,actions,async advance(ms){delay-=ms;if(delay<=0){delay=0;deliver();}await flush();}};
}
test('958 slow popup is read only until explicit start',async()=>{
  const f=fixture(),p=await popup(f,3408);
  await p.advance(3000);
  assert.ok(p.buttons.startTerm.disabled);
  await p.advance(408);
  assert.deepEqual(p.actions,['status']);
  assert.equal(f.beginCount(),0);
  assert.equal(p.buttons.startTerm.disabled,false);
  await Promise.all([p.buttons.startTerm.onclick(),p.buttons.startTerm.onclick()]);
  await f.finish();
  assert.equal(p.actions.filter(a=>a==='start').length,1);
  assert.equal(f.beginCount(),1);
  assert.ok((await popup(f)).buttons.startTerm.disabled);
  assert.equal(f.nativeCalls.length,0);
});
test('no marker or invalid marker cannot launch collection',async()=>{
  for(const suffix of ['','#codex-term=invalid']){
    const f=fixture();f.tab.url=f.tab.url.split('#')[0]+suffix;
    const p=await popup(f);assert.equal(p.buttons.startTerm,undefined);assert.deepEqual(p.actions,[]);
  }
});

test('961 popup may own focus during status, but only the original foreground tab can collect',async()=>{
  const f=fixture();
  let closed=0,focus=false,reads=0;
  f.chrome.windows.getLastFocused=async()=>({id:8,type:'popup',focused:true});
  f.chrome.windows.get=async id=>{
    assert.equal(id,2);
    if(closed && ++reads>=3)focus=true;
    return {id,type:'normal',focused:focus};
  };
  f.closePopup=()=>closed++;
  const send=f.chrome.tabs.sendMessage;
  f.chrome.tabs.sendMessage=async(id,m)=>{
    if(!focus)assert.equal(m.type,'SHEIN_SORT_CAPABILITIES');
    return send(id,m);
  };
  const p=await popup(f);
  assert.equal(p.buttons.startTerm.disabled,false);
  assert.equal(f.db.stores.terms.size,0);
  assert.equal(closed,0);
  await p.buttons.startTerm.onclick();
  assert.equal(closed,1);
  await f.finish();
  assert.deepEqual(p.actions,['status','start']);
  assert.equal(f.beginCount(),1);
});
for(const change of [f=>f.tab.windowId++,f=>f.cap.document_id='new-doc']){
  test('a ready popup cannot start on a relocated or reloaded tab: '+change,async()=>{
    const f=fixture(),p=await popup(f);
    assert.equal(p.buttons.startTerm.disabled,false);
    change(f);
    await p.buttons.startTerm.onclick();
    assert.equal(f.db.stores.terms.size,0);
    assert.equal(f.beginCount(),0);
  });
}

test('961 checking a running writer releases popup focus without interrupting capture',async()=>{
  const f=fixture();
  let closed=0,focus=true;
  const win=f.chrome.windows;
  win.get=async id=>({id,type:'normal',focused:focus});
  f.closePopup=()=>{focus=true;closed++;win.onFocusChanged.fire(f.tab.windowId);};
  const send=f.chrome.tabs.sendMessage;
  let reading;
  const started=new Promise(resolve=>{reading=resolve;});
  let resume;
  const hold=new Promise(resolve=>{resume=resolve;});
  f.chrome.tabs.sendMessage=async(id,m)=>{
    if(m.type==='SHEIN_TERM_VIEWPORT'){reading();await hold;}
    return send(id,m);
  };
  await f.action('start');
  await started;
  focus=false;win.onFocusChanged.fire(win.WINDOW_ID_NONE);
  const p=await popup(f);
  resume();
  assert.deepEqual(p.actions,['status']);
  assert.equal(closed,1);
  await f.finish();
  assert.equal(f.files.size,1);
});
