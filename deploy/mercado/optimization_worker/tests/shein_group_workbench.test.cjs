const test = require('node:test');
const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync(require.resolve('../../addons/meli_optimization/static/src/workbench_helpers.js'));
const helpers = import('data:text/javascript;base64,' + src.toString('base64'));
test('resume or stop without replacing unknown metrics by zero',async () => {
    const {searchGroupRows} = await helpers;
    assert.deepEqual(searchGroupRows({}), []);
    const data={version:5,rows:[{group:'exact',status:'active',new_items:0},
        {group:'expand',reason:'missing_style',status:'not_generated'},
        {group:'fallback',reason:'early_stop',status:'not_run'}]};
    const rows=searchGroupRows(data);
    assert.equal(rows[0].new_items,0);
    assert.match(rows[1].label,/缺少可靠风格/);
    assert.match(rows[2].label,/已提前结束/);
    data.rows[0].status='completed';
    assert.match(searchGroupRows(data)[0].label,/已完成/);
});
test('both platforms accept optional style and audience',async () => {
    const {collectionSubmission}=await helpers;
    assert.equal(collectionSubmission({platform:'shein-us',garment:'休闲衬衫裙'}).garment,'休闲衬衫裙');
    const mx=collectionSubmission({platform:'mercado-libre-mx',garment:'休闲衬衫裙',search_audience:'women'});
    assert.equal(mx.garment,'休闲衬衫裙');
    assert.equal(mx.search_audience,'women');
    assert.equal(mx.strategy,undefined);
});
