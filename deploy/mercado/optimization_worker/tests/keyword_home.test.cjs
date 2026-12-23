const test=require('node:test'), assert=require('node:assert/strict'), fs=require('node:fs');
const {collect}=require('../chrome_extension/keyword_home.js');
test('both readers collect beyond 15, update missing sales and stop at stable bottom',async()=>{
    assert.equal(fs.readFileSync(__dirname+'/../chrome_extension/keyword_home.js','utf8'),
                 fs.readFileSync(__dirname+'/../shein_extension/keyword_home.js','utf8'));
    let i=0;
    const read=()=>({observations:Array.from({length:19},(_,j)=>({product_id:String(j),sales_text:i?'500 sold':null})),search_query:'lace'});
    const cards=await collect('lace',read,()=>++i>1,async()=>{});
    assert.equal(cards.length,19);
    assert.equal(cards[0].sales_text,'500 sold');
    assert.ok(i>=4);
});
test('no unverified empty result or search substitution',async()=>{
    for (const result of [{observations:[],search_query:'other',no_results:true},{observations:[],search_query:'lace'},{error:'bad'}]){
        await assert.rejects(collect('lace',()=>result,()=>true,async()=>{}));
    }
    assert.deepEqual(await collect('lace',()=>({observations:[],search_query:'lace',no_results:true}),()=>true,async()=>{}),[]);
});
