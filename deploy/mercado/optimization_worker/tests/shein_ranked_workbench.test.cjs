const test = require('node:test');
const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync(require.resolve('../../addons/meli_optimization/static/src/workbench_helpers.js'));
const helpers = import('data:text/javascript;base64,' + src.toString('base64'));
test('ranked_gallery_current_snapshot_only', async () => {
    const {rankedTaskVisible} = await helpers;
    const task = {task_type:'research.bestseller',snapshot_id:4,result:{ranked:true}};
    assert.ok(rankedTaskVisible(task,4));
    assert.ok(!rankedTaskVisible(task,3));
    assert.ok(!rankedTaskVisible({...task,result:{}},4));
});
test('legacy_score_absent', async () => {
    const {rankingDetails} = await helpers;
    assert.equal(rankingDetails({}).summary,'未评分');
    const score = rankingDetails({original_rank:11,import_order:10,ranking:{visual:850000,total:840000,parts:{belt:{status:'difference'}}}});
    assert.match(score.summary,/视觉 85.*综合 84.*递补/);
    assert.match(score.details,/腰带/);
});
test('provisional_to_final', async () => {
    const {rankingProgressText} = await helpers;
    const data={k:10,qualified_count:11,phase:'visual',sort:'rated',min_selected_visual:770000,kth_visual:800000};
    assert.match(rankingProgressText(data),/Top Rated.*暂定入选 10\/10.*80.*77/);
    assert.match(rankingProgressText({...data,phase:'gallery'}),/名单已冻结/);
});
