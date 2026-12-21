'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {createAnchorSerial}=require('../chrome_extension/anchor_serial.js');

test('serializes registration and reconnect without replacing an in-flight challenge',async()=>{
 const run=createAnchorSerial(),order=[];let release;
 const first=run(async()=>{order.push('challenge_a');await new Promise(r=>{release=r});order.push('confirm_a');return 'a'});
 await new Promise(r=>setImmediate(r));
 const second=run(async()=>{order.push('challenge_b');order.push('confirm_b');return 'b'});
 await new Promise(r=>setImmediate(r));assert.deepEqual(order,['challenge_a']);
 release();assert.equal(await first,'a');assert.equal(await second,'b');
 assert.deepEqual(order,['challenge_a','confirm_a','challenge_b','confirm_b']);
});
test('a failed handshake releases the next operation',async()=>{
 const run=createAnchorSerial();const a=run(async()=>{throw Error('fail')});const b=run(async()=>42);
 await assert.rejects(a);assert.equal(await b,42);
});
