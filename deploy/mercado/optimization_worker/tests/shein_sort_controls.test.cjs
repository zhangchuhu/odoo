const test=require('node:test'), assert=require('node:assert/strict'), vm=require('node:vm'),fs=require('node:fs');
function fixture({initial='Recommend',open=false,focus=false,wrong=false,duplicate=false,selected=false,native=false,refresh=true}={}){
  const id='a'.repeat(64), clicks=[];
  const node=attrs=>({getClientRects:()=>[{}],getAttribute:k=>attrs[k]??null,
    matches:()=>false,querySelectorAll:()=>[],contains(){return false;}});
  const input={value:selected?'Most Popular':initial};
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
  const heading={...node({}),textContent:'Search results for "Dress"'};
  const query=doc.querySelectorAll;
  doc.querySelectorAll=css=>css==='h1'?[heading]:query(css);
  const msg={id,code:'popular',query:'dress',offset:0};
  const url=ctx.location.href+'#codex-term='+id+'~dress~0~homepage~sort=popular';
  ctx.location.href=url;
  const run=(overrides={})=>ctx.SheinSortControls.confirm({...msg,...overrides},
    {documentId:'doc',blocked:()=>false,empty:()=>false,visibleQuery:()=>input.search||'dress'});
  return {ctx,heading,input,clicks,run,
    select(){input.value='Most Popular';events.change[0]();},
    redraw(){link.isConnected=false;link={...link,isConnected:true};}};
}
test('confirm without ARM waits for actual card refresh even after marker change',async()=>{
  const f=fixture(); f.select();
  let done=false;
  const proof=f.run().then(r=>{done=true;return r;});
  await new Promise(resolve=>setTimeout(resolve,440));
  assert.equal(done,false);
  f.redraw();
  assert.equal((await proof).refresh,'replaced');
  assert.deepEqual(f.clicks,[]);
  f.input.value='Top Rated';
  await assert.rejects(f.run(),/sort_changed|sort_unconfirmed/);
});
test('already selected sort permits initial proof, scroll uses same document',async()=>{
  const f=fixture({selected:true});
  assert.equal((await f.run()).refresh,'initial');
  f.heading.getClientRects=()=>[];
  assert.equal((await f.run()).round_id,'a'.repeat(64));
  await assert.rejects(f.run({document_id:'old'}),/document_changed/);
});
test('wrong marker, stale title, hidden tab, wrong page and ambiguous control never confirm',async()=>{
  for(const mutate of [f=>f.ctx.location.href+='x',f=>f.ctx.location.href=f.ctx.location.href.replace('src=normal','page=2'),
    f=>f.ctx.document.hidden=true,f=>f.heading.textContent='Search results for "old dress"',
    f=>f.heading.textContent='Search results for "old"',f=>f.input.search='another']) {
    const f=fixture({selected:true});mutate(f);await assert.rejects(f.run());
  }
  await assert.rejects(fixture({duplicate:true,selected:true}).run());
  await assert.rejects(fixture({selected:true}).run({offset:1}));
});
test('status verifies the heading without consuming refresh proof',async()=>{
  const f=fixture({selected:true});
  const inspect=()=>f.ctx.SheinSortControls.check({id:'a'.repeat(64),query:'dress',code:'popular',offset:0},
    {visibleQuery:()=> 'dress',blocked:()=>false});
  inspect();
  f.heading.textContent='Search results for "old query"';
  assert.throws(inspect,/sort_wrong_page/);
});
for(const initial of ['New Arrivals','Price Low to High']){
  test('wait for new cards after switching from '+initial,async()=>{
    const f=fixture({initial});f.select();
    let completed=false;
    const p=f.run().then(r=>{completed=true;return r;});
    await new Promise(resolve=>setTimeout(resolve,460));
    assert.equal(completed,false);
    f.redraw();
    assert.equal((await p).refresh,'replaced');
  });
}
test('same-document offset change needs an approved prefix and fresh proof',async()=>{
  const f=fixture({selected:true});
  await f.run();
  f.ctx.location.href=f.ctx.location.href.replace('~0~homepage','~1~viewport=640~homepage~anchor=121~at=0');
  await assert.rejects(f.run({offset:1}),/sort_changed/);
  assert.equal((await f.run({offset:1,resume:true})).sort_code,'popular');
  assert.equal((await f.run({offset:1})).sort_code,'popular');
  f.ctx.location.href=f.ctx.location.href.replace('src=normal','src=other');
  await assert.rejects(f.run({offset:1,resume:true}),/sort_changed/);
});
