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
  const events={};
  const doc={readyState:'complete',addEventListener(k,fn){(events[k]??=[]).push(fn);},querySelector(css){
      return ctx.unrelatedBusy && !css.includes('product-list')?{}:null;},
    getElementById:()=>wrong?null:menu,querySelectorAll(css){
      if(css.includes('a['))return ctx.banner && !css.includes('product-list')?[ctx.banner,link]:[link];
      if(css==='h1')return [];
      if(css.includes('combobox'))return duplicate?[combo,{...combo}]:[combo];
      return [];
    }};
  const ctx={document:doc,location:{href:'https://us.shein.com/pdsearch/dress/#codex-term='+id+'~dress~0~homepage~sort=popular'},
    URL,Event,getComputedStyle:()=>({}),setTimeout};
  for(const script of ['term_collection','sort_guard','sort_controls'])
    vm.runInNewContext(fs.readFileSync(require.resolve('../shein_extension/'+script+'.js'),'utf8'),ctx);
  const msg={id,query:'dress',offset:0,code:'popular',attempt:'one',document_id:'doc',type:'SHEIN_SORT_PREPARE'};
  const run=changes=>ctx.SheinSortControls.run({...msg,...changes},{documentId:'doc',blocked:()=>false,
    visibleQuery:()=> 'dress',empty:()=>false,reserve:async()=>true,menuMs:60,timeoutMs:550});
  return {clicks,run,ctx,events,opt,input,attrs,combo,show(){open=true;attrs['aria-expanded']='true';},redraw(){link.isConnected=false;link={...link,isConnected:true};},
    native(){open=true;attrs['aria-expanded']='true';
      for(const fn of events.click)fn({target:opt,isTrusted:true});
      input.value='Most Popular';}};
}
for(const [name,params,expected] of [
  ['already_selected_zero_clicks',{selected:true},[]],['late_list_replacement',{},['open','select']],
  ['already_open_no_toggle',{open:true},['select']],['native_select',{native:true},['select']]]){
  test(name,async()=>{const f=fixture(params);const r=await f.run();
    assert.equal(r.state,'verified',r.reason);assert.deepEqual(f.clicks,expected);
    assert.equal(r.proof.refresh,expected.length?'replaced':'initial');});
}
for(const [name,params,state] of [['focus_only_is_not_open',{focus:true},'needs_native'],
  ['portal_listbox_for_other_filter_rejected',{wrong:true},'blocked'],
  ['ambiguous_control_stops',{duplicate:true},'blocked'],['same_cards_without_refresh',{refresh:false},'unknown']]){
  test(name,async()=>{const f=fixture(params);const r=await f.run();
    assert.equal(r.state,state);assert.equal(f.clicks.includes('select'),state==='unknown');assert.ok(!r.proof);});
}
test('blocked_before_click',async()=>{const f=fixture();f.ctx.location.href+='x';
  assert.equal((await f.run()).state,'blocked');assert.deepEqual(f.clicks,[]);});
test('ignored carousel changes and unrelated busy indicator',async()=>{
  const f=fixture({refresh:false});
  f.ctx.banner={getClientRects:()=>[{}],href:'https://us.shein.com/b-p-120.html'};
  const p=f.run();setTimeout(()=>{f.ctx.banner.href='https://us.shein.com/b-p-123.html';f.ctx.unrelatedBusy=true;},80);
  setTimeout(()=>f.ctx.unrelatedBusy=false,290);
  assert.equal((await p).state,'unknown');
});
test('redraw before native selection is not the requested refresh',async()=>{
  const f=fixture({focus:true});assert.equal((await f.run()).state,'needs_native');
  f.redraw();f.native();
  assert.equal((await f.run({type:'SHEIN_SORT_CHECK'})).state,'unknown');
});
test('lost verified reply can be checked again without another click',async()=>{
  const f=fixture();const first=await f.run();assert.equal(first.state,'verified');
  const again=await f.run({type:'SHEIN_SORT_CHECK',attempt:'two'});
  assert.equal(again.state,'verified');assert.deepEqual(again.proof,first.proof);
  assert.deepEqual(f.clicks,['open','select']);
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
  assert.equal((await f.run({type:'SHEIN_SORT_CHECK'})).state,'verified');
});
test('a vanished menu cannot authorize the same-document check',async()=>{
  const f=fixture({focus:true});await f.run();
  f.events.click.forEach(fn=>fn({target:f.opt,isTrusted:true}));
  f.input.value='Most Popular';f.redraw();
  assert.equal((await f.run({type:'SHEIN_SORT_CHECK'})).state,'unknown');
});
