const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('hit test fixture is inert and distinguishes focus from open', () => {
  const file = path.join(__dirname, 'fixtures/shein_native_hit_test.html');
  assert.ok(fs.existsSync(file), 'offline native hit test fixture missing');
  const html = fs.readFileSync(file,'utf8');
  assert.doesNotMatch(html, /https?:|<form|src=|fetch\(|XMLHttpRequest/i);
  for (const name of ['focusCount','openCount','selectCount','missCount','click','hoverOnly','delayed','overlay'])
    assert.ok(html.includes(name), name);
});

test('fixture challenges duplicate targets and invalidates a pending gesture on blur and resize',()=>{
  const html=fs.readFileSync(path.join(__dirname,'fixtures/shein_native_hit_test.html'),'utf8');
  assert.ok(html.includes('<button>duplicate</button>'));
  for(const event of ['blur','resize'])assert.ok(html.includes("addEventListener('"+event+"'"));
});
