const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../shein_extension/popup_entry.js'), 'utf8');
const node = () => ({children:[], append(child){this.children.push(child)},replaceChildren(child){this.children=[child]}});

async function openPopup({marked, switched=false, end=false}) {
  const id = '8'.repeat(64);
  const url = 'https://us.shein.com/pdsearch/dress/' + (marked ? '#codex-search='+id+'~dress'+(end ? '~end':'') : '');
  const tab = {id:42, windowId:7, url};
  const state = {body:node(), downloads:[]};
  let queries=0;
  class LocalURL extends URL {
    static createObjectURL(blob){state.file=blob; return 'blob:test'}
  }
  const chrome = {
    runtime:{getURL:name=>'chrome-extension://test/'+name},
    tabs:{
      query:async()=>[++queries>1 && switched ? {...tab,id:43} : tab],
      sendMessage:async()=>({page_url:url,search_query:'dress',observations:[{product_id:'123'}]}),
      captureVisibleTab:async()=> 'data:image/jpeg;base64,Zm9v'
    },
    downloads:{download:async spec=>{state.downloads.push(spec);return 1}}
  };
  await vm.runInNewContext(source,{
    chrome, document:{body:state.body,createElement:node}, URL:LocalURL, Blob,
    setTimeout:()=>{}, location:{replace:value=>{state.redirect=value}}
  });
  return state;
}

test('marked tab exports one complete operation scoped packet',async()=>{
  const state=await openPopup({marked:true});
  const packet=JSON.parse(await state.file.text());
  assert.equal(packet.operation,'search_save');
  assert.equal(packet.data.operation_id,'8'.repeat(64));
  assert.equal(packet.data.observation.operation_id,packet.data.operation_id);
  assert.equal(packet.data.observation.end,false);
  assert.equal(packet.data.screenshot,'Zm9v');
  assert.equal(state.downloads.length,1);
  assert.equal(state.downloads[0].saveAs,false);
  assert.equal(state.downloads[0].filename,'shein-search-'+packet.data.operation_id+'.json');
});

test('switching tab during a read prevents export',async()=>{
  const state=await openPopup({marked:true,switched:true});
  assert.equal(state.downloads.length,0);
});

test('ordinary extension actions retain the original collector',async()=>{
  const state=await openPopup({marked:false});
  assert.equal(state.redirect,'chrome-extension://test/collector.html');
});

test('explicit term end exports a final batch on toolbar activation',async()=>{
  const state=await openPopup({marked:true,end:true});
  assert.equal(JSON.parse(await state.file.text()).data.observation.end,true);
});
