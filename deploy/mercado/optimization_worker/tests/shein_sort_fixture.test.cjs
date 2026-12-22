const test=require('node:test'), assert=require('node:assert/strict'), fs=require('node:fs'),path=require('node:path');
const file=path.join(__dirname,'fixtures/shein_sort_controls.html');
test('isolated sort fixture has no production host grants or live assets',()=>{
  const html=fs.readFileSync(file,'utf8');
  assert.doesNotMatch(html,/https?:|<script[^>]+src/i);
  const manifest=require('../shein_extension/manifest.json');
  assert.deepEqual(manifest.host_permissions,['https://us.shein.com/*']);
  assert.equal(manifest.version,'0.10.0');
  assert.deepEqual(manifest.permissions,['activeTab','alarms','downloads','nativeMessaging','storage','tabs']);
  const scripts=manifest.content_scripts[0].js;
  assert.ok(scripts.indexOf('sort_controls.js')>scripts.indexOf('sort_guard.js'));
  assert.ok(scripts.indexOf('content.js')>scripts.indexOf('sort_controls.js'));
});
if(process.env.SHEIN_FIXTURE_PY)test('isolated Chrome input and extension integration',()=>{
  const r=require('node:child_process').spawnSync(process.env.SHEIN_FIXTURE_PY,
    [path.join(__dirname,'fixtures/run_sort_fixture.py')],{encoding:'utf8',timeout:110000});
  console.log(r.stdout);
  assert.equal(r.status,0,r.error?.message||r.stderr);
  assert.deepEqual(r.stdout.split('\n').filter(line=>line.startsWith('real toolbar popup ')),[
    'real toolbar popup 1 popular','real toolbar popup 1 rated',
    'real toolbar popup 2 popular','real toolbar popup 2 rated',
  ]);
});

test('sort code has no page activation primitive',()=>{
  for(const name of ['sort_controls','sort_guard','sort_session']){
    const source=fs.readFileSync(path.join(__dirname,'../shein_extension',name+'.js'),'utf8');
    assert.doesNotMatch(source,/\.click\s*\(|dispatchEvent|\.selected\s*=[^=]|\.value\s*=[^=]|SHEIN_SORT_PREPARE/);
  }
});
