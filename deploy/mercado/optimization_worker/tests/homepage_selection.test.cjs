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
