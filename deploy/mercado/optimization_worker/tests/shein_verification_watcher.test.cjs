'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const {startWatch,checkWatch}=require('../shein_extension/verification_watcher.js');
test('rearms saved gallery and reports only matching readable product',async()=>{
 const state={},calls=[];let blocked=true,product='456',viewer=false;
 const url='https://us.shein.com/a-p-123.html',checkpoint='b'.repeat(64);
 const api={storage:{session:{get:async k=>({[k]:state[k]}),set:async x=>Object.assign(state,x),remove:async k=>delete state[k]}},alarms:{create:async()=>{},clear:async()=>{}},
 runtime:{sendNativeMessage:async(_h,m)=>{calls.push(m);return m.operation==='home_verification_rearm_gallery'?{ok:true,event_id:1,stage:'gallery',expected:{platform:'shein-us',product_id:'123',checkpoint}}:{ok:true}}},
 tabs:{get:async()=>({id:7,windowId:8,url}),sendMessage:async(_i,m)=>m.type==='SHEIN_COLLECTOR_STATUS'?{error:blocked?'captcha':null,page_url:url}:m.type==='COLLECTOR_VISIBLE_GALLERY'?{identity:'shein-us:'+product,page_url:url,sourceArea:viewer?'viewer':'gallery',rows:[{width:800,height:900}]}:{identity_matches:product==='123',product_id:product,title:'A',page_url:url}}};
 assert.equal(await startWatch(api,'host',{request_id:'r',tab_id:7,window_id:8,session_id:'a'.repeat(32)},true),true);
 assert.equal(await checkWatch(api,'host','r'),false);blocked=false;assert.equal(await checkWatch(api,'host','r'),false);
 product='123';assert.equal(await checkWatch(api,'host','r'),false);
 assert.equal(calls.some(m=>m.operation==='home_verification_observed'),false);
 viewer=true;assert.deepEqual(await Promise.all([checkWatch(api,'host','r'),checkWatch(api,'host','r')]),[true,false]);
 const receipts=calls.filter(m=>m.operation==='home_verification_observed');
 assert.equal(receipts.length,1);
 assert.deepEqual(receipts[0].page,{url,product_id:'123',blocked:false,gallery:{version:1,checkpoint,area:'viewer',width:800,height:900}});
});
test('records safe state changes and missing tab without page contents',async()=>{
 const state={},calls=[];let step=0;
 const api={storage:{session:{get:async k=>({[k]:state[k]}),set:async x=>Object.assign(state,x),remove:async k=>delete state[k]}},alarms:{create:async()=>{},clear:async()=>{}},
 runtime:{sendNativeMessage:async(_h,m)=>{calls.push(m);return m.operation==='home_verification_info'?{ok:true,event_id:7,stage:'detail',expected:{platform:'shein-us',product_id:'123'}}:{ok:true}}},
 tabs:{get:async()=>{if(step===2)throw Error('PRIVATE');return {id:7,windowId:8}},sendMessage:async(_i,m)=>m.type==='SHEIN_COLLECTOR_STATUS'?{error:step===0?'PRIVATE CAPTCHA':null,page_url:'https://us.shein.com/a-p-123.html'}:{identity_matches:false,product_id:'456',title:'PRIVATE',page_url:'https://us.shein.com/a-p-123.html'}}};
 assert.equal(await startWatch(api,'host',{request_id:'r',tab_id:7,window_id:8,session_id:'a'.repeat(32)}),true);
 await checkWatch(api,'host','r');step=1;await checkWatch(api,'host','r');step=2;await checkWatch(api,'host','r');
 assert.deepEqual(calls.filter(x=>x.operation==='home_verification_diagnostic').map(x=>x.code),['watch_started','page_blocked','page_changed','tab_unavailable']);
 assert.equal(JSON.stringify(calls).includes('PRIVATE'),false);
});
test('lost control probes only the saved observer at 5, 15 and 30 seconds',async()=>{
 const {resumeObserver}=require('../shein_extension/collector_popup.js');
 const saved=new Map(),times=[],storage={getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v)};
 let now=0;
 const run=()=>resumeObserver(storage,'request',()=>now,async()=>{times.push(now);return false});
 for(now of [0,4999,5000,10000,15000,20000,30000,60000])await run();
 assert.deepEqual(times,[5000,15000,30000]);
});
test('late detail receipt leaves the newer observer and alarm active',async()=>{
 const state={},url='https://us.shein.com/a-p-123.html',binding={request_id:'r',tab_id:7,window_id:8,session_id:'a'.repeat(32)};
 let event=1, clears=0;
 const api={storage:{session:{get:async k=>({[k]:state[k]}),set:async data=>Object.assign(state,data),remove:async k=>delete state[k]}},
  alarms:{create:async()=>{},clear:async()=>{clears++;}},
  tabs:{get:async()=>({id:7,windowId:8,url}),sendMessage:async(_,m)=>m.type==='SHEIN_COLLECTOR_STATUS'?{page_url:url}:
    {product_id:'123',identity_matches:true,title:'A',visual_bbox:[0,0,100,100],page_url:url}},
  runtime:{sendNativeMessage:async(_,m)=>{
   if(m.operation==='home_verification_info')return {ok:true,event_id:event,stage:'detail',expected:{platform:'shein-us',product_id:'123'}};
   if(m.operation==='home_verification_observed'){event=2;await startWatch(api,'host',binding);}
   return {ok:true};
  }}};
 await startWatch(api,'host',binding);
 assert.equal(await checkWatch(api,'host','r'),true);
 assert.equal(state['shein-verification:r'].event_id,2);
 assert.equal(clears,0);
});
