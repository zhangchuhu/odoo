const test = require('node:test');
const assert = require('node:assert/strict');
const {readProduct} = require('../shein_extension/direct_detail.js');
const url = 'https://us.shein.com/Skirt-p-123.html';
const actual = {page_url:url, title:'Skirt', identity_matches:true, product_id:'123', reviews_display:'(15)', rating_display:'4.8'};
function read(overrides = {}) {
  return readProduct({readId:'r1', expected:'123', documentProduct:'123', current:()=> '123',
    canonical:()=> '123', extract:()=>actual, ...overrides});
}
test('returns the current product and explicit missing fields',()=>{
  const result=read();
  assert.deepEqual([result.read_id,result.status,result.product_id,result.reviews_display,result.listed_at],['r1','ok','123','(15)',null]);
});
test('rejects stale document, wrong canonical and navigation during extraction',()=>{
  for(const overrides of [{documentProduct:'321'},{canonical:()=> '321'},{expected:'321'}])
    assert.notEqual(read(overrides).status,'ok');
  let count=0;
  assert.notEqual(read({current:()=>++count===1?'123':'321'}).status,'ok');
});
test('distinguishes waiting for product data from a blocked page',()=>{
  assert.equal(read({extract:()=>({...actual,title:''})}).status,'not_ready');
  assert.equal(read({extract:()=>({blocked:true})}).status,'blocked');
});
