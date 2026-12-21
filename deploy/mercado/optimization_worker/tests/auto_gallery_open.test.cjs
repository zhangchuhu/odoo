'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
for(const ext of ['chrome_extension','shein_extension'])test(ext+' automatically verifies a gallery with bounded retries',async()=>{
 const {create}=require('../'+ext+'/auto_gallery_open.js');const state=create(2);let calls=0;
 const fail=async()=>{calls++;throw Error('unavailable')};
 await assert.rejects(state.open(fail));await assert.rejects(state.open(fail));
 assert.equal(state.exhausted(),true);await assert.rejects(state.open(fail),/retry_exhausted/);assert.equal(calls,2);
 state.reset();assert.equal(await state.open(async()=> 'shein-us:1'),'shein-us:1');assert.equal(state.exhausted(),false);
});
