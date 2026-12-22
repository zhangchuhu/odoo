const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const {fixture}=require('./sort_fixture.cjs');
async function popup(f,delay=0){
  const buttons={},actions=[];
  let deliver;
  const status=new Promise(resolve=>{deliver=resolve;});
  function element(){return {style:{},append(){},setAttribute(){},replaceChildren(){},set id(id){buttons[id]=this;}};}
  const chrome={tabs:f.chrome.tabs,runtime:{getManifest:()=>({version:'0.10.0'}),sendMessage:async msg=>{
    actions.push(msg.action);if(delay)await status;
    return f.action(msg.action,msg);
  }}};
  const ctx=vm.createContext({chrome,URL,location:{},document:{body:element(),createElement:element,getElementById:element},setTimeout,clearTimeout});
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
