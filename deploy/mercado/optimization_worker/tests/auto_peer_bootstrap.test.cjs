'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const {accept}=require('../shein_extension/auto_peer_bootstrap.js');
const request='12345678-1234-4123-8123-123456789012';const anchor='a'.repeat(32),peer='b'.repeat(32);
test('only a live matching anchor can request an automatic task collector',async()=>{
 const calls=[];const api={runtime:{id:peer,sendNativeMessage:async()=>({request_id:request,platform:'shein-us',anchor_extension_id:anchor,peer_extension_id:peer,anchor_active:true})},tabs:{get:async()=>({id:8,windowId:4})},storage:{session:{set:async x=>calls.push(x)}}};
 const data={request_id:request,tab_id:8,window_id:4};
 assert.equal(await accept(api,'host',data,{id:anchor},async(id,options)=>calls.push({id,options})) ,true);
 assert.equal(calls[0]['auto-connect:8'],request);assert.equal(calls[1].id,8);
 assert.equal(await accept(api,'host',data,{id:'c'.repeat(32)},async()=>{throw Error('must not open')}),false);
});
