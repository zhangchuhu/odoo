const test=require('node:test'), assert=require('node:assert/strict'), vm=require('node:vm'),fs=require('node:fs');
function fixture({open=false,focus=false,wrong=false,duplicate=false,selected=false,native=false,refresh=true}={}){
  const id='a'.repeat(64), clicks=[];
  const node=attrs=>({getClientRects:()=>[{}],getAttribute:k=>attrs[k]??null,
    matches:()=>false,querySelectorAll:()=>[],contains(){return false;}});
  const input={value:selected?'Most Popular':'Recommend'};
  const opt={...node({}),innerText:'Most Popular',textContent:'Most Popular',value:'p',click(){
    clicks.push('select'); input.value='Most Popular';
    if(refresh)setTimeout(()=>{link.isConnected=false;link={...link,isConnected:true};},30);
  }};
  const attrs={'aria-label':'Sort By','aria-controls':'menu','aria-expanded':String(open)};
  const combo={...node(attrs),tagName:native?'SELECT':'DIV',querySelector:()=>input,
    click(){clicks.push('open');if(!focus){attrs['aria-expanded']='true';open=true;}}};
  if(native)Object.assign(combo,{options:[opt],selectedOptions:[{textContent:'Recommend'}],
    dispatchEvent(e){if(e.type==='change'){this.selectedOptions=[opt];opt.click();}}});
  const menu={...node({}),getClientRects:()=>open?[{}]:[],querySelectorAll:()=>open?[opt]:[]};
  let link={...node({}),href:'https://us.shein.com/Dress-p-121.html',isConnected:true};
  const events={},notes=[];
  const doc={readyState:'complete',addEventListener(k,fn){(events[k]??=[]).push(fn);},querySelector(css){
      return ctx.unrelatedBusy && !css.includes('product-list')?{}:null;},
    getElementById:()=>wrong?null:menu,querySelectorAll(css){
      if(css.includes('a['))return ctx.banner && !css.includes('product-list')?[ctx.banner,link]:[link];
      if(css==='h1')return [];
      if(css.includes('combobox'))return duplicate?[combo,{...combo}]:[combo];
      return [];
    }};
  const ctx={document:doc,location:{href:'https://us.shein.com/pdsearch/dress/?src=normal'},
    URL,Event,clearTimeout,getComputedStyle:()=>({}),setTimeout};
  for(const script of ['term_collection','sort_guard','sort_controls'])
    vm.runInNewContext(fs.readFileSync(require.resolve('../shein_extension/'+script+'.js'),'utf8'),ctx);
  const msg={id,query:'dress',offset:0,code:'popular',attempt:'one',document_id:'doc',mode:'native-sort-v5',type:'SHEIN_SORT_ARM'};
  const run=changes=>ctx.SheinSortControls.run({...msg,...changes},{documentId:'doc',blocked:()=>false,
    visibleQuery:()=> 'dress',empty:()=>false,notify:()=>notes.push(1),timeoutMs:550});
  return {notes,clicks,run,ctx,events,opt,input,attrs,combo,show(){open=true;attrs['aria-expanded']='true';},redraw(){link.isConnected=false;link={...link,isConnected:true};},
    native(){open=true;attrs['aria-expanded']='true';
      for(const fn of events.click)fn({type:"click",target:opt,isTrusted:true});
      input.value='Most Popular';}};
}
const check={type:'SHEIN_SORT_CHECK'};
async function stable(f){
  assert.equal((await f.run(check)).state,'pending');
  await new Promise(resolve=>setTimeout(resolve,230));
  return f.run(check);
}
test('no refresh remains pending, late redraw verifies, hiding the tab revokes',async()=>{
  const f=fixture();await f.run();f.native();
  assert.equal((await stable(f)).state,'pending');
  f.redraw();assert.equal((await stable(f)).state,'verified');
  f.ctx.document.hidden=true;f.events.visibilitychange.at(-1)();
  f.ctx.document.hidden=false;assert.equal((await f.run(check)).state,'unknown');
});
for(const params of [{},{open:true},{selected:true},{native:true}]){
  test('passive ARM '+JSON.stringify(params),async()=>{
    const f=fixture(params),r=await f.run();
    assert.equal(r.state,params.selected?'already_selected':'armed');
    assert.deepEqual(f.clicks,[]);
    if(params.native){
      f.combo.selectedOptions=[f.opt];
      f.events.change.at(-1)({type:'change',target:f.combo,isTrusted:true});
    }else if(!params.selected)f.native();
    if(!params.selected)f.redraw();
    assert.equal(f.notes.length,params.selected?0:1);
    assert.equal((await stable(f)).proof.refresh,params.selected?'initial':'replaced');
    assert.equal((await f.run({...check,attempt:'other'})).state,'unknown');
    assert.deepEqual(f.clicks,[]);
  });
}
test('a corrected input cannot authorize a stale or concatenated search result title',async()=>{
  const f=fixture();
  const query=f.ctx.document.querySelectorAll;
  const heading={getClientRects:()=>[{}],textContent:''};
  f.ctx.document.querySelectorAll=css=>css==='h1'?[heading]:query(css);
  for(const title of ['2 piece sets woman','2 piece sets womandress','Dress']){
    heading.textContent='Search results for "' + title + '"';
    const result=await f.run({type:'SHEIN_SORT_VALIDATE'});
    assert.equal(result.state,title==='Dress'?'valid':'blocked');
    if(title!=='Dress')assert.equal(result.reason,'sort_wrong_page');
  }
  assert.deepEqual(f.clicks,[]);
});

test('old request, ambiguous control, unrelated portal, wrong page',async()=>{
  for(const f of [fixture({duplicate:true}),fixture({open:true,wrong:true})])assert.equal((await f.run()).state,'blocked');
  for(const url of ['https://other.org/','https://us.shein.com/pdsearch/dress/?page=2']){
    const f=fixture();f.ctx.location.href=url+'#'+f.ctx.location.href.split('#')[1];
    assert.equal((await f.run()).state,'blocked');
  }
  assert.equal((await fixture().run({type:'SHEIN_SORT_PREPARE'})).state,'blocked');
});
test('forged event and duplicate options cannot authorize',async()=>{
  const f=fixture({open:true});await f.run();
  f.events.click.at(-1)({target:f.opt,isTrusted:false});
  assert.equal(f.notes.length,0);
  f.ctx.document.getElementById().querySelectorAll=()=>[f.opt,f.opt];
  f.native();assert.equal(f.notes.length,0);
});
test('blocked_before_click',async()=>{const f=fixture();f.ctx.location.href+='&page=2';
  assert.equal((await f.run()).state,'blocked');assert.deepEqual(f.clicks,[]);});
test('ignored carousel changes and unrelated busy indicator',async()=>{
  const f=fixture({refresh:false});
  f.ctx.banner={getClientRects:()=>[{}],href:'https://us.shein.com/b-p-120.html'};
  await f.run();f.native();const p=f.run(check);setTimeout(()=>{f.ctx.banner.href='https://us.shein.com/b-p-123.html';f.ctx.unrelatedBusy=true;},80);
  setTimeout(()=>f.ctx.unrelatedBusy=false,290);
  assert.equal((await p).state,'pending');
});
test('redraw before native selection is not the requested refresh',async()=>{
  const f=fixture({focus:true});assert.equal((await f.run()).state,'armed');
  f.redraw();f.native();
  assert.equal((await f.run({type:'SHEIN_SORT_CHECK'})).state,'pending');
});
test('focus is not selection and a trusted child captures the before snapshot once',async()=>{
  const f=fixture({focus:true});await f.run();
  const send=target=>f.events.click.forEach(fn=>fn({target,isTrusted:true}));
  send(f.input);
  assert.equal(f.ctx.SheinSortControls.nativePending(),true);
  f.show();send({innerText:'Most Popular'});
  assert.equal(f.ctx.SheinSortControls.nativePending(),true);
  const child={};f.opt.contains=node=>node===child;send(child);
  assert.equal(f.ctx.SheinSortControls.nativePending(),false);
  f.input.value='Most Popular';f.redraw();
  assert.equal((await stable(f)).state,'verified');
});
test('a vanished menu cannot authorize the same-document check',async()=>{
  const f=fixture({focus:true});await f.run();
  f.events.click.forEach(fn=>fn({target:f.opt,isTrusted:true}));
  f.input.value='Most Popular';f.redraw();
  assert.equal((await f.run({type:'SHEIN_SORT_CHECK'})).state,'unknown');
});
for(const native of [false,true])test('redraw before selection with unreadable old value '+native,async()=>{
  const f=fixture({native});await f.run();f.redraw();
  if(native){
    f.combo.selectedOptions=[f.opt];
    f.events.change.at(-1)({type:'change',target:f.combo,isTrusted:true});
  }else{f.input.value='';f.native();}
  assert.equal((await f.run(check)).state,'pending');
  assert.ok(f.ctx.SheinSortControls.diagnostics().selected_at>0);
});
test('switching away and back during ARM permanently invalidates that grant',async()=>{
  const f=fixture(), response=f.run();
  f.ctx.document.hidden=true;f.events.visibilitychange.at(-1)();
  f.ctx.document.hidden=false;
  assert.equal((await response).state,'blocked');
  assert.equal(f.ctx.SheinSortControls.nativePending(),false);
});
test('read-only target validation does not arm or disturb page listeners',async()=>{
  const f=fixture();
  assert.equal((await f.run({type:'SHEIN_SORT_VALIDATE'})).state,'valid');
  assert.equal(f.ctx.SheinSortControls.nativePending(),false);
  assert.equal((await f.run({type:'SHEIN_SORT_VALIDATE',query:'pants'})).state,'blocked');
});
