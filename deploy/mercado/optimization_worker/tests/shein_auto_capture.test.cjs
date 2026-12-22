const test=require('node:test'),assert=require('node:assert/strict');
const {fixture,id}=require('./sort_fixture.cjs');
test('explicit start only once, cache remains until correct terminal acknowledgment',async()=>{
  const f=fixture();
  await Promise.all([f.action('start'),f.action('start')]);
  const r=await f.finish();assert.equal(r.count,1);assert.equal(f.beginCount(),1);
  assert.equal([...f.files.values()][0].data.batches[0].sort_proof.round_id,id);
  const next=f.restart();await next.action('start');assert.equal(f.beginCount(),1);
  const ack=f.tab.url.split('#')[0]+'#codex-term-ack='+id;
  f.tab.url=ack+'~2~dress';assert.equal((await next.action('ack')).error,'receipt_mismatch');
  assert.equal(f.db.stores.batches.size,1);
  f.tab.url=ack+'~1~dress';assert.ok((await next.action('ack')).acknowledged);
  assert.ok((await next.action('ack')).acknowledged);assert.equal(f.db.stores.batches.size,0);
});
test('document changed during screenshot never commits a batch',async()=>{
  const f=fixture();
  f.chrome.tabs.captureVisibleTab=async()=>{f.cap.document_id='other';return 'data:image/jpeg;base64,YQ==';};
  await f.action('start');await new Promise(resolve=>setTimeout(resolve,45));
  assert.equal(f.db.stores.batches.size,0);
});

test('871 focus changes leave the current frame and its original window intact',async()=>{
  const f=fixture(),win=f.chrome.windows;
  let captures=0;
  f.chrome.tabs.captureVisibleTab=async windowId=>{
    assert.equal(windowId,f.tab.windowId);
    captures++;
    win.onFocusChanged.fire?.(win.WINDOW_ID_NONE);
    win.onFocusChanged.fire?.(87);
    win.get=async id=>({id,type:'normal',focused:false});
    return 'data:image/jpeg;base64,YQ==';
  };
  await f.action('start');
  await f.finish();
  assert.equal(f.files.size,1);
  assert.equal([...f.files.values()][0].data.batches[0].screenshot,'YQ==');
  assert.equal(captures,2);
});
for(const [reason,change] of [
  ['sort_target_changed',f=>f.switchAway()],
  ['sort_target_changed',f=>f.tab.windowId++],
  ['sort_target_changed',f=>f.tab.url+='-changed'],
  ['sort_navigation_pending',f=>f.tab.pendingUrl=f.tab.url],
]){
  test('discard screenshot when the target changes: '+change,async()=>{
    const f=fixture();
    f.chrome.tabs.captureVisibleTab=async()=>{
      change(f);
      return 'data:image/jpeg;base64,YQ==';
    };
    await f.action('start');
    for(let i=0;i<50&&!f.db.stores.terms.get(JSON.stringify(id)).paused;i++)
      await new Promise(resolve=>setTimeout(resolve,3));
    assert.equal(f.db.stores.terms.get(JSON.stringify(id)).paused,reason);
    assert.equal(f.db.stores.batches.size,0);
    assert.equal(f.files.size,0);
  });
}
