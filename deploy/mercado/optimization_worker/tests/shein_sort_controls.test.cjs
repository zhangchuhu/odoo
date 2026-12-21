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
  const doc={readyState:'complete',addEventListener(){},querySelector(){return null;},
    getElementById:()=>wrong?null:menu,querySelectorAll(css){
      if(css.startsWith('a['))return [link];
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
  return {clicks,run,ctx};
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
