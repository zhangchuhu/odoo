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

test('losing foreground during capture pauses without saving the screenshot',async()=>{
  const f=fixture();
  f.chrome.tabs.captureVisibleTab=async()=>{
    f.chrome.windows.get=async id=>({id,type:'normal',focused:false});
    return 'data:image/jpeg;base64,YQ==';
  };
  await f.action('start');
  for(let i=0;i<50;i++){
    const stored=f.db.stores.terms.get(JSON.stringify(id));
    if(stored?.paused)break;
    await new Promise(resolve=>setTimeout(resolve,3));
  }
  assert.equal(f.db.stores.terms.get(JSON.stringify(id)).paused,'window_unavailable');
  assert.equal(f.db.stores.batches.size,0);
  assert.equal(f.files.size,0);
});

test('temporary popup focus transition discards the interrupted frame and rechecks the original',async()=>{
  const f=fixture(),win=f.chrome.windows;
  let captures=0;
  f.chrome.tabs.captureVisibleTab=async()=>{
    if(++captures===1){
      win.onFocusChanged.fire(win.WINDOW_ID_NONE);
      win.onFocusChanged.fire(f.tab.windowId);
      return 'data:image/jpeg;base64,Yg==';
    }
    return 'data:image/jpeg;base64,YQ==';
  };
  await f.action('start');
  await f.finish();
  assert.equal(f.files.size,1);
  assert.equal([...f.files.values()][0].data.batches[0].screenshot,'YQ==');
  assert.equal(captures,3);
});
test('switching to another Chrome window and back still pauses the writer',async()=>{
  const f=fixture(),win=f.chrome.windows;
  f.chrome.tabs.captureVisibleTab=async()=>{
    win.onFocusChanged.fire(87);
    win.onFocusChanged.fire(f.tab.windowId);
    return 'data:image/jpeg;base64,YQ==';
  };
  await f.action('start');
  for(let i=0;i<50&&!f.db.stores.terms.get(JSON.stringify(id)).paused;i++)
    await new Promise(resolve=>setTimeout(resolve,3));
  assert.equal(f.db.stores.terms.get(JSON.stringify(id)).paused,'window_unavailable');
  assert.equal(f.db.stores.batches.size,0);
});
