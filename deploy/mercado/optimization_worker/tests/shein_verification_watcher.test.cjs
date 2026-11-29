'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const {startWatch,checkWatch}=require('../shein_extension/verification_watcher.js');
test('rearms saved gallery and reports only matching readable product',async()=>{
 const state={},calls=[];let blocked=true,product='456';
 const api={storage:{session:{get:async k=>({[k]:state[k]}),set:async x=>Object.assign(state,x),remove:async k=>delete state[k]}},alarms:{create:async()=>{},clear:async()=>{}},
 runtime:{sendNativeMessage:async(_h,m)=>{calls.push(m);return m.operation==='home_verification_rearm_gallery'?{ok:true,event_id:1,stage:'gallery',expected:{platform:'shein-us',product_id:'123'}}:{ok:true}}},
 tabs:{get:async()=>({id:7,windowId:8}),sendMessage:async(_i,m)=>m.type==='SHEIN_COLLECTOR_STATUS'?{error:blocked?'captcha':null,page_url:'https://us.shein.com/a-p-123.html'}:{identity_matches:product==='123',product_id:product,title:'A',page_url:'https://us.shein.com/a-p-123.html'}}};
 assert.equal(await startWatch(api,'host',{request_id:'r',tab_id:7,window_id:8,session_id:'a'.repeat(32)},true),true);
 assert.equal(await checkWatch(api,'host','r'),false);blocked=false;assert.equal(await checkWatch(api,'host','r'),false);
 product='123';assert.equal(await checkWatch(api,'host','r'),true);
 assert.deepEqual(calls.at(-1).page,{url:'https://us.shein.com/a-p-123.html',product_id:'123',blocked:false});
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
