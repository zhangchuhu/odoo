const test = require('node:test');
const assert = require('node:assert/strict');
require('../shein_extension/sort_guard.js');
const guard=globalThis.SheinSort;
const expected={code:'popular',query:'dress'};
const page={query:'dress',code:'popular',page:1,ready:true,stable:true,loaded:true};
test('sort label changes before cards',()=>{
  assert.equal(guard.verify(expected,{code:'rated'},page),null);
});
test('same cards after verified refresh',()=>{
  assert.equal(guard.verify(expected,{code:'rated'},{...page,replaced:true}).refresh,'replaced');
  assert.equal(guard.verify(expected,null,page).refresh,'initial');
});
test('wrong query',()=>assert.throws(()=>guard.verify(expected,null,{...page,query:'maxi'})));
test('old extension',()=>assert.throws(()=>guard.verify(expected,null,null)));
test('captcha stops collection',()=>assert.throws(()=>guard.verify(expected,null,{...page,blocked:true})));
test('keyboard selection cannot attest old cards as initial',async()=>{
  const vm=require('node:vm');
  const label={innerText:'Sort By Recommend',getClientRects:()=>[{}]};
  const link={href:'Dress-p-123',isConnected:true,getClientRects:()=>[{}]};
  const document={readyState:'complete',addEventListener(){},querySelector(){return null;},
      querySelectorAll(css){return css.startsWith('a[')?[link]:[label];}};
  const context={document,location:{href:'https://us.shein.com/pdsearch/dress/'},
      URL,getComputedStyle:()=>({}),setTimeout};
  vm.runInNewContext(require('node:fs').readFileSync(require.resolve('../shein_extension/sort_guard.js'),'utf8'),context);
  label.innerText='Sort By Most Popular';
  await assert.rejects(context.SheinSort.waitForSortedPage({...expected,id:'t',blocked:()=>false},undefined,350),/sort_timeout/);
});
