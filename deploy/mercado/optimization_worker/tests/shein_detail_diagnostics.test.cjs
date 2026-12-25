const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');

function load(file, ctx) {
  vm.runInNewContext(fs.readFileSync(require.resolve('../shein_extension/'+file),'utf8'),ctx);
}

async function click(readDetailLink, {offline=false, reply={ok:true}}={}) {
  const button={}, status={setAttribute(){}}, host={style:{}, attachShadow:()=>({append(){}})};
  const document={body:{innerText:'',append(){}},createElement:t=>({aside:host,button,span:status})[t]};
  const window={addEventListener(){}};
  window.top=window;
  const messages=[];
  const chrome={runtime:{sendMessage:async msg=>{
    messages.push(msg);
    if (msg.operation==='detail_link_target') return {ok:true,epoch:'b'.repeat(32),target:{}};
    if (msg.operation==='detail_link_receipt') return reply;
    if (offline) throw Error('native offline');
  }}};
  load('detail_link_panel.js',{chrome,window,document,performance,readDetailLink,URLSearchParams,
    location:{hash:'#odoo-detail-link='+'a'.repeat(32),hostname:'us.shein.com',pathname:'/Dress-p-123.html'}});
  await button.onclick({isTrusted:true});
  return {status, messages, steps:messages.filter(m=>m.operation==='detail_link_diagnostic').map(m=>m.data)};
}

test('detail errors are limited to allowlisted codes and an exact position',async()=>{
  const {steps,messages}=await click(async (_,report)=>{
    report('photo',3,6);
    throw Error('gallery_thumbnail_only：private page text https://example.com/private');
  });
  assert.equal(steps[1].code,'gallery_thumbnail_only');
  assert.equal(steps[1].position,3);
  assert.equal(steps[1].total,6);
  assert.ok(steps[1].elapsed_ms>=0);
  assert.doesNotMatch(JSON.stringify(messages),/private/);
  assert.ok(!messages.some(m=>m.operation==='detail_link_receipt'));
});

test('diagnostic errors cannot lose a receipt and native send failures remain distinct',async()=>{
  const read=async (_,report)=>{report('title');return {observation:{photos:[{}]},metadata:{}};};
  const {status,messages}=await click(read,{offline:true});
  assert.equal(status.textContent,'已回传当前商品原图清单');
  assert.equal(messages.filter(m=>m.operation==='detail_link_receipt').length,1);
  for(const bridgeError of [false,true]){
    const {steps}=await click(read,{reply:{ok:false,bridgeError}});
    assert.equal(steps.at(-1).code,bridgeError?'bridge_error':'receipt_rejected');
  }
});

test('the diagnostic port is ordered, reuses the native process and binds sender identity',()=>{
  let listener, timer, opens=0;
  const posted=[];
  const runtime={id:'shein',onMessage:{addListener:f=>listener=f},connectNative(){
    opens++;
    return {onDisconnect:{addListener(){}},postMessage:m=>posted.push(m),disconnect(){}};
  }};
  load('detail_link_background.js',{chrome:{runtime},setTimeout:f=>timer=f,clearTimeout(){}});
  const sender={id:'shein',frameId:0,tab:{id:17,windowId:123},url:'private'};
  const msg={detailLink:true,operation:'detail_link_diagnostic',tab_id:98,window_id:1,epoch:'test',attempt:'test'};
  listener(msg,{...sender,frameId:2},()=>{});
  listener(msg,{...sender,id:'other'},()=>{});
  for(const stage of ['initial','photo']) listener({...msg,data:{stage}},sender,()=>{});
  assert.equal(opens,1);
  assert.deepEqual(posted.map(m=>[m.data.stage,m.tab_id,m.window_id]),[['initial',17,123],['photo',17,123]]);
  assert.doesNotMatch(JSON.stringify(posted),/private/);
  timer();
});
