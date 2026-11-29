'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
for(const ext of ['chrome_extension','shein_extension'])test(ext+' only consumes a task-scoped bootstrap marker',async()=>{
 const {consume}=require('../'+ext+'/auto_collector_connect.js');const request='12345678-1234-4123-8123-123456789012';let values={'auto-connect:8':request},removed=[];
 const api={storage:{session:{get:async key=>({[key]:values[key]}),remove:async key=>{removed.push(key);delete values[key]}}}};
 assert.equal(await consume(api,8),request);assert.deepEqual(removed,['auto-connect:8']);assert.equal(await consume(api,8),null);
 values={'auto-connect:8':request};assert.equal(await consume(api,8,'abcdefab-1234-4123-8123-123456789012'),null);assert.equal(values['auto-connect:8'],request);
 values={'auto-connect:8':'not-a-valid-task'};assert.equal(await consume(api,8),null);assert.deepEqual(removed,['auto-connect:8']);
});
