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
  const link={href:'https://us.shein.com/Dress-p-123.html',isConnected:true,getClientRects:()=>[{}]};
  const document={readyState:'complete',addEventListener(){},querySelector(){return null;},
      querySelectorAll(css){return css.includes('a[')?[link]:[label];}};
  const context={document,location:{href:'https://us.shein.com/pdsearch/dress/'},
      URL,getComputedStyle:()=>({}),setTimeout};
  vm.runInNewContext(require('node:fs').readFileSync(require.resolve('../shein_extension/sort_guard.js'),'utf8'),context);
  label.innerText='Sort By Most Popular';
  await assert.rejects(context.SheinSort.waitForSortedPage({...expected,id:'t',blocked:()=>false},undefined,350),/sort_timeout/);
});

test('visible Sort By combobox attests the selected input, never a menu option',()=>{
  const vm=require('node:vm');
  const ctx={getComputedStyle:()=>({visibility:'visible'})};
  vm.runInNewContext(require('node:fs').readFileSync(require.resolve('../shein_extension/sort_guard.js'),'utf8'),ctx);
  const combo={innerText:'Sort By',childElementCount:2,getClientRects:()=>[{}],
    matches:selector=>selector.includes('combobox'),getAttribute:key=>key==='aria-label'?'Sort By: Most Popular':null,
    querySelector:()=>({value:'Most Popular'})};
  const doc={querySelectorAll:()=>[combo]};
  assert.equal(ctx.SheinSort.readSort(doc),'popular');
  combo.getAttribute=()=>null;
  combo.querySelector=()=>({value:'Top Rated'});
  assert.equal(ctx.SheinSort.readSort(doc),'rated');
  combo.innerText='Search';
  assert.equal(ctx.SheinSort.readSort(doc),null);
});

test('SHEIN retry cannot attest the previous sort, a busy list, or the wrong page',()=>{
  const prior = {code:'recommend'};
  for (const changes of [{code:'recommend'},{stable:false},{loaded:false},{ready:false}]) {
    assert.equal(guard.verify(expected,prior,{...page,changed:true,...changes}), null);
  }
  assert.throws(()=>guard.verify(expected,prior,{...page,page:2,changed:true}), /sort_wrong_page/);
  assert.equal(guard.verify(expected,prior,{...page,changed:true}).sort_label,'Most Popular');
});
test('menu_option_is_not_selection',()=>{
  const vm=require('node:vm'),ctx={getComputedStyle:()=>({})};
  vm.runInNewContext(require('node:fs').readFileSync(require.resolve('../shein_extension/sort_guard.js'),'utf8'),ctx);
  const option={innerText:'Most Popular',getClientRects:()=>[{}],matches:()=>true};
  assert.equal(ctx.SheinSort.readSort({querySelectorAll:css=>css.includes('combobox')?[]:[option]}),null);
});
test('open menu text cannot override the current aria value',()=>{
  const vm=require('node:vm'),ctx={getComputedStyle:()=>({})};
  vm.runInNewContext(require('node:fs').readFileSync(require.resolve('../shein_extension/sort_guard.js'),'utf8'),ctx);
  const combo={innerText:'Sort By Most Popular',getClientRects:()=>[{}],
    getAttribute:k=>({'aria-label':'Sort By','aria-expanded':'true','aria-valuetext':'Recommend'})[k]};
  assert.equal(ctx.SheinSort.readSort({querySelectorAll:()=>[combo]}),'recommend');
});
test('selected label without list refresh cannot start',()=>{
  const before={selected:'popular'};
  assert.equal(guard.verify(expected,before,page),null);
  for(const key of ['stable','loaded','ready'])
    assert.equal(guard.verify(expected,before,{...page,changed:true,[key]:false}),null);
  assert.throws(()=>guard.verify(expected,before,{...page,changed:true,page:2}),/sort_wrong_page/);
});
