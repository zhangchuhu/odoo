const test=require('node:test'),assert=require('node:assert/strict');
require('../shein_extension/term_collection.js');
require('../shein_extension/sort_session.js');
const id='a'.repeat(64),mode='native-sort-v5',key='sort:v5:'+id+':0:popular';
function fixture(){
  const tab={id:4,windowId:2,active:true,url:'https://us.shein.com/pdsearch/dress/?src=normal'};
  const b={id,query:'dress',offset:0,fullPage:true,sort:'popular',viewport:null,anchor:[],anchorY:null},requests=[],started=[];
  const storage=()=>{const data={};return {get:async k=>structuredClone(k?{[k]:data[k]}:data),
    set:async o=>Object.assign(data,structuredClone(o)),remove:async k=>delete data[k]}};
  const cap={mode,visual_capability:'visual-native-v1',sort_capability:'controls-v1',document_id:'doc',selected:'recommend',native_pending:true};
  const api={windows:{get:async id=>({id,type:'normal'}),getLastFocused:async()=>({id:2,focused:true,type:'normal'})},calls:[],runtime:{sendNativeMessage:async(host,m)=>{
    if(m.operation==='shein_sort_event')return {ok:true};
    api.calls.push(m.phase);
    return api.denied?{ok:false}:{ok:true,protocol:mode,next:m.phase==='attach'?'armed':m.phase==='resume'?'resume':'begin'};
  }},storage:{local:storage(),session:storage()},tabs:{get:async()=>tab,query:async()=>[tab],
    sendMessage:async(t,m)=>{
      if(m.type==='SHEIN_SORT_CAPABILITIES')return cap;
      if(m.type==='SHEIN_SORT_VALIDATE')return {state:'valid',document_id:cap.document_id};
      if(m.type==='SHEIN_SORT_CANCEL')return {};
      if(m.type==='SHEIN_SORT_RECHECK')return api.stale?null:api.proof;
      if(m.type==='SHEIN_SORT_ARM'){
        api.arm=m;cap.sort_attempt=m.attempt;
        return api.lost?null:{...m,selected:cap.selected,state:cap.selected===b.sort?'already_selected':'armed'};
      }
      return new Promise(resolve=>requests.push({m,resolve}));
    }}};
  let chain=Promise.resolve();
  function lock(fn){const r=chain.then(fn);chain=r.catch(()=>{});return r;}
  const create=()=>SheinSortSession.create(api,async()=>'session',lock,async(...args)=>started.push(args));
  let session=create();
  const act=(action='attach',native_result,extra={},resume=false)=>lock(()=>session.action({mode,action,document_id:'doc',offset:0,target:'popular',window:2,query:'dress',attempt:api.arm?.attempt,native_result,...extra},tab,b,resume));
  const observe=(frameId=0)=>lock(()=>{
    cap.selected_at??=Date.now();
    return session.observed(api.arm,{tab,frameId,url:tab.url});
  });
  const reply=async(refresh='changed',reason)=>{
    const {m,resolve}=requests.shift();cap.selected='popular';
    resolve(api.proof={...m,state:reason?'unknown':'verified',reason,proof:{round_id:id,sort_code:'popular',query:'dress',page:1,refresh}});
    await new Promise(r=>setImmediate(r));await chain;
  };
  return {tab,cap,act,stable:()=>lock(()=>session.stable(api.arm,{tab,frameId:0,url:tab.url})),api,observe,requests,started,reply,restart(){session=create();}};
}
module.exports={fixture,key,mode};
