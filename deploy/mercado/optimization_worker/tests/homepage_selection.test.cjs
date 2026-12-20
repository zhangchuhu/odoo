const test = require('node:test');
const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync(require.resolve('../../addons/meli_optimization/static/src/workbench_helpers.js'));
const helpers = import('data:text/javascript;base64,' + src.toString('base64'));
test('scoring progress does not claim an early selection', async () => {
    const {rankingProgressText, rankingDetails} = await helpers;
    const progress=rankingProgressText({version:'homepage-visual-v1',term:1,sort:'rated',phase:'visual',
        processed:114,expected:120,sort_count:2,sort_total:2,k:1,qualified_count:100});
    const start=rankingProgressText({version:'homepage-visual-v1',term:1,sort:'rated',phase:'search',
        processed:0,expected:0,sort_count:1,sort_total:2,k:1});
    assert.match(start,/Most Popular 已完成.*Top Rated 采集中/);
    assert.doesNotMatch(start,/0\/0/);
    assert.match(progress,/首页 2\/2.*114\/120.*尚未录取/);
    assert.doesNotMatch(rankingDetails({ranking:{version:'homepage-visual-v1',visual:990000,parts:{}}}).summary,/综合/);
});
test('hybrid quotas distinguish selection from admission',async()=>{
    const {rankingProgressText,rankingDetails}=await helpers;
    const p={version:'homepage-visual-v1',term:2,phase:'visual',processed:9,expected:16,k:3,
        shortlist_counts:{eligible:35,excluded:19,by_sort:{popular:{text:6,page:0},rated:{text:8,page:2}}}};
    assert.match(rankingProgressText(p),/热门 6.*高分 10.*文字择优 14.*排名补充 2.*9\/16/);
    p.expected=0;
    assert.doesNotMatch(rankingProgressText(p),/0\/0/);
    assert.match(rankingDetails({admission:'reserve',ranking:{visual:640000,parts:{}}}).summary,/择优递补/);
});
test('global progress distinguishes the pool from decisions',async()=>{
    const {rankingProgressText}=await helpers;
    const p={version:'homepage-visual-v1',pool_limit:50,term:2,sort:'rated',sort_count:1,sort_total:2,
        phase:'search',expected:36,processed:0,exposures:90};
    assert.match(rankingProgressText(p),/Top Rated.*累计入围 36\/50/);
    Object.assign(p,{phase:'visual',processed:33,expected:33,evaluated_count:32,unavailable:1});
    assert.match(rankingProgressText(p),/已处理 33\/33.*已评分 32.*图片不可用 1/);
});

test('new collection freezes optional selection without leaking checkbox state',async()=>{
    const {collectionSubmission}=await helpers;
    for (const platform of ['shein-us','mercado-libre-mx']) {
        for (const visual_selection of [true,false]) {
            const form=collectionSubmission({platform,visual_selection});
            assert.equal(form.selection_mode,visual_selection ? 'visual' : 'text_sales');
            assert.ok(!('visual_selection' in form));
        }
    }
});

test('fast mode separates composite score from visual similarity',async()=>{
    const {rankingProgressText,rankingDetails}=await helpers;
    const p={version:'homepage-visual-v1',selection_mode:'text_sales',term:1,phase:'gallery',
        expected:6,pool_limit:6,k:3};
    assert.match(rankingProgressText(p),/快速采集.*6\/6/);
    const info=rankingDetails({original_rank:2,ranking:{...p,total:750000,title_points:90,sold:1500,page_position:3}});
    assert.match(info.summary,/综合分 75.00/);
    assert.match(info.details,/90.*1500.*3/);
});
