'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const {bootstrap}=require('../chrome_extension/auto_task_bootstrap.js');
const request='12345678-1234-4123-8123-123456789012';
test('discovers only a fenced task then prepares its own tab and collector',async()=>{
 const calls=[];const state={request_id:request,platform:'shein-us',anchor_extension_id:'a'.repeat(32),peer_extension_id:'b'.repeat(32)};
 const result=await bootstrap({extensionId:'a'.repeat(32),discover:async()=>state,register:async id=>(calls.push(['register',id]),{window_id:4,session_id:'s'}),create:async(id,anchor)=>(calls.push(['create',id]),{tab_id:8,window_id:4}),open:async(info)=>calls.push(['open',info])});
 assert.equal(result,'ready');assert.deepEqual(calls.map(x=>x[0]),['register','create','open']);assert.equal(calls[2][1].request_id,request);assert.equal(calls[2][1].tab_id,8);
});
test('no task or mismatched anchor cannot open or bind any window',async()=>{
 for(const state of [null,{request_id:request,platform:'shein-us',anchor_extension_id:'b'.repeat(32)}]){
  let called=false;const result=await bootstrap({extensionId:'a'.repeat(32),discover:async()=>state,register:async()=>{called=true},create:async()=>{called=true},open:async()=>{called=true}});
  assert.equal(result,'idle');assert.equal(called,false);
 }
});
test('rejects mismatched task tab window',async()=>{
 await assert.rejects(bootstrap({extensionId:'a'.repeat(32),discover:async()=>({request_id:request,platform:'mercado-libre-mx',anchor_extension_id:'a'.repeat(32)}),register:async()=>({window_id:4}),create:async()=>({tab_id:8,window_id:5}),open:async()=>{throw Error('should not open')}}),/task_tab_window_changed/);
});
