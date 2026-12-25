const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync(require.resolve('../chrome_extension/detail_windows.js'),'utf8');
const url='https://us.shein.com/Test-p-123.html';
function fixture() {
    const all=new Map();
    let sequence=0,windows=0,session='first';
    const tabs={
        async create(fields){const tab={id:++sequence,...fields};all.set(tab.id,tab);return tab},
        async update(id,fields){Object.assign(all.get(id),fields);return all.get(id)},
        async query({windowId}){return [...all.values()].filter(t=>!windowId || t.windowId===windowId)},
        async get(id){return all.get(id)},
        async remove(id){all.delete(id)},
    };
    const storage={};
    const chrome={storage:{session:{async get(k){return {[k]:storage[k]}},async set(v){Object.assign(storage,v)}}},runtime:{getURL:n=>'chrome-extension://test/'+n},tabs,windows:{
        async create({url}){const id=++windows;await tabs.create({url,windowId:id});return {id}},
        async update(){},
    }};
    const context={module:{exports:{}},chrome,URL,URLSearchParams,sessionId:async()=>session};
    vm.runInNewContext(source,context);
    const run=(command,extra={})=>context.module.exports({command,profile:'a'.repeat(32),url,owner:'b'.repeat(32),...extra});
    return {tabs,all,run,restart:()=>{session='next'}};
}
test('recover lost acknowledgement, resume a challenge and close only the owned page',async()=>{
    const {run,tabs,all}=fixture();
    const first=await run('open');
    const recovered=await run('open');
    assert.equal(recovered.tab,first.tab);
    const manual=await tabs.create({windowId:first.win,url});
    await tabs.update(first.tab,{url:'https://us.shein.com/risk/challenge'});
    assert.equal((await run('open',first)).result,'verification');
    assert.equal((await run('focus',first)).tab,first.tab);
    await tabs.update(first.tab,{url});
    assert.equal((await run('open',first)).tab,first.tab);
    assert.equal((await run('close',first)).result,'closed');
    assert.ok(all.has(manual.id));
    assert.equal((await run('close',first)).result,'released');
});
test('different jobs, restarts, user navigation, and moving or closing a tab',async()=>{
    const {run,tabs,all,restart}=fixture();
    const first=await run('open');
    const second=await run('open',{owner:'c'.repeat(32)});
    assert.equal(first.win,second.win);
    assert.notEqual(first.tab,second.tab);
    restart();
    const restored=await run('open',first);
    assert.equal(restored.tab,first.tab);
    await tabs.update(first.tab,{url:'https://us.shein.com/Other-p-321.html'});
    assert.equal((await run('close',restored)).result,'released');
    const replacement=await run('open',restored);
    assert.notEqual(replacement.tab,first.tab);
    const copy=await tabs.create({...all.get(replacement.tab),id:500});
    await tabs.update(replacement.tab,{windowId:900});
    assert.equal((await run('close',replacement)).result,'released');
    assert.ok(all.has(copy.id));
    await tabs.remove(replacement.tab);
    assert.equal((await run('close',replacement)).result,'released');
});

test('replacement tab survives a lost acknowledgement after the original tab moved',async()=>{
    const {run,tabs}=fixture();
    const first=await run('open',{ticket:'first'});
    await tabs.update(first.tab,{windowId:999});
    const request={...first,ticket:'new'};
    const replacement=await run('open',request);
    assert.notEqual(replacement.tab,first.tab);
    assert.equal((await run('open',request)).tab,replacement.tab);
});

test('only current gallery tolerates landing colour changes, never SKU or listing changes', async()=>{
    for (const [before,after,mode,expected] of [
        ['color=Blue','color=Pink','current_gallery','closed'],
        ['color=Blue','color=Pink',undefined,'released'],
        ['sku_id=123','sku_id=456','current_gallery','released'],
        ['wid=MLM123','wid=MLM456','current_gallery','released'],
    ]) {
        const {run,tabs}=fixture();
        const command={url:url+'?'+before,capture_mode:mode};
        const first=await run('open',command);
        const tab=await tabs.get(first.tab);
        await tabs.update(first.tab,{url:tab.url.replace(before,after)});
        assert.equal((await run('close',{...first,...command})).result,expected);
    }
});

test('verified SHEIN item returns to the marked product once in the original tab',async()=>{
    const {run,tabs,all}=fixture();
    const first=await run('open');
    const challenge='https://us.shein.com/risk/challenge?redirection='+encodeURIComponent(url);
    await tabs.update(first.tab,{url:challenge});
    const resume={...first,ticket:'resume1',resume_verification:true,capture_mode:'current_gallery'};
    const size=all.size;
    assert.equal((await run('focus',resume)).result,'focused');
    assert.equal((await tabs.get(first.tab)).url,challenge);
    const reply=await run('open',resume);
    assert.equal(reply.result,'reused');
    assert.equal(reply.tab,first.tab);
    assert.equal(all.size,size);
    const landed=new URL((await tabs.get(first.tab)).url);
    assert.equal(landed.origin+landed.pathname,url);
    assert.equal(new URLSearchParams(landed.hash.slice(1)).get('odoo-detail-link'),'b'.repeat(32));
    await tabs.update(first.tab,{url:challenge});
    assert.equal((await run('open',resume)).result,'verification');
    assert.equal((await tabs.get(first.tab)).url,challenge);
});

test('resume never follows a foreign redirect, another item, another owner or a login',async()=>{
    const {run,tabs}=fixture();
    const first=await run('open');
    const challenge='https://us.shein.com/risk/challenge?redirection=';
    for(const page of [challenge+encodeURIComponent('https://example.org/'),challenge+encodeURIComponent(url.replace('123','321')),
        challenge+encodeURIComponent(url)+'#odoo-detail-link='+'c'.repeat(32),'https://us.shein.com/login']){
        await tabs.update(first.tab,{url:page});
        const reply=await run('open',{...first,ticket:'resume2',resume_verification:true,capture_mode:'current_gallery'});
        assert.equal(reply.result,'verification');
        assert.equal((await tabs.get(first.tab)).url,page);
    }
});

test('a second platform challenge keeps the batch waiting without another navigation',async()=>{
    const {run,tabs,all}=fixture();
    const first=await run('open');
    const challenge='https://us.shein.com/risk/challenge?redirection='+encodeURIComponent(url);
    await tabs.update(first.tab,{url:challenge});
    const size=all.size;
    const update=tabs.update;
    tabs.update=async(id,fields)=>update(id,fields.url ? {url:challenge+'&again=1'} : fields);
    const reply=await run('open',{...first,ticket:'resume3',resume_verification:true,capture_mode:'current_gallery'});
    assert.equal(reply.result,'verification');
    assert.equal(reply.tab,first.tab);
    assert.equal((await tabs.get(reply.tab)).url,challenge+'&again=1');
    assert.equal(all.size,size);
});
