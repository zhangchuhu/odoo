const test=require('node:test'),assert=require('node:assert/strict');
require('../shein_extension/term_collection.js');
require('../shein_extension/sort_session.js');
const id='a'.repeat(64),mode='native-sort-v5',key='sort:v5:'+id+':0:popular';
function fixture({manual=false,firstTickDelay=0}={}){
  const tab={id:4,windowId:2,active:true,url:'https://us.shein.com/pdsearch/dress/?src=normal'};
  const b={id,query:'dress',offset:0,fullPage:true,sort:'popular',viewport:null,anchor:[],anchorY:null},requests=[],started=[];
  const storage=()=>{const data={};return {get:async k=>structuredClone(k?{[k]:data[k]}:data),
    set:async o=>Object.assign(data,structuredClone(o)),remove:async k=>delete data[k]}};
  const cap={mode,visual_capability:'visual-native-v1',sort_capability:'controls-v1',document_id:'doc',selected:'recommend',native_pending:true};
  const api={windows:{get:async id=>({id,type:'normal'}),getLastFocused:async()=>({id:2,focused:true,type:'normal'})},calls:[],runtime:{sendNativeMessage:async(host,m)=>{
    if(m.operation==='shein_sort_event')return {ok:true};
    if(m.phase==='handoff')return {ok:!api.denied,protocol:mode,next:m.state};
    const confirm=m.phase==='attach'&&api.calls.includes('attach');
    api.calls.push(confirm?'confirm':m.phase);
    return api.denied?{ok:false}:{ok:true,protocol:mode,next:confirm?'status':m.phase==='attach'?'armed':m.phase==='resume'?'resume':'begin'};
  }},storage:{local:storage(),session:storage()},tabs:{get:async()=>tab,query:async()=>[tab],
    sendMessage:async(t,m)=>{
      if(m.type==='SHEIN_SORT_CAPABILITIES')return cap;
      if(m.type==='SHEIN_SORT_VALIDATE')return {state:'valid',document_id:cap.document_id};
      if(m.type==='SHEIN_SORT_CANCEL')return {};
      if(m.type==='SHEIN_SORT_RECHECK')return api.stale?null:api.proof;
      if(m.type==='SHEIN_SORT_ARM'){
        arms++;api.arm=m;cap.sort_attempt=m.attempt;
        return api.lost?null:{...m,selected:cap.selected,state:cap.selected===b.sort?'already_selected':'armed'};
      }
      return new Promise(resolve=>requests.push({m,resolve}));
    }}};
  let chain=Promise.resolve(),now=0,job,arms=0,first,focused=true,windowId=2;
  const clock={now:()=>now,schedule(fn,delay){job={fn,at:now+delay+firstTickDelay};firstTickDelay=0;}};
  const events={};
  const listen=name=>({addListener(fn){events[name]=fn;}});
  api.windows.getLastFocused=async()=>({id:windowId,focused,type:'normal'});
  api.windows.onFocusChanged=listen('focus');
  api.tabs.onActivated=listen('activate');
  api.tabs.onUpdated=listen('update');
  const focus=(value,id=2)=>{focused=value;windowId=id;events.focus(value?id:-1);};
  const activate=tabId=>events.activate({tabId,windowId:2});
  const reload=()=>events.update(4,{status:'loading'});
  const navigateSibling=url=>events.update(33,{url});
  async function advance(ms){
    const until=now+ms;await chain;
    while(job&&job.at<=until){
      const current=job;job=null;now=current.at;await current.fn();await chain;
    }
    now=until;
  }
  async function closePopup(shown=true){
    await lock(()=>session.popupClosed(first,shown));
    await advance(0);
  }
  function lock(fn){const r=chain.then(fn);chain=r.catch(()=>{});return r;}
  const create=()=>SheinSortSession.create(api,async()=>'session',lock,async(...args)=>started.push(args),clock);
  let session=create();
  const sendAction=(action='attach',native_result,extra={},resume=false)=>lock(()=>session.action({mode,action,document_id:'doc',offset:0,target:'popular',window:2,query:'dress',attempt:api.arm?.attempt,native_result,...extra},tab,b,resume));
  async function act(...args){
    const result=await sendAction(...args);
    if(result.next==='close_popup'){
      first=result.sort_state;
      if(!manual){
        await closePopup();await advance(200);
        return sendAction('status');
      }
    }
    return result;
  }
  const observe=(frameId=0)=>lock(()=>{
    cap.selected_at??=Date.now();
    return session.observed(api.arm,{tab,frameId,url:tab.url});
  });
  const reply=async(refresh='changed',reason)=>{
    const {m,resolve}=requests.shift();cap.selected='popular';
    resolve(api.proof={...m,state:reason?'unknown':'verified',reason,proof:{round_id:id,sort_code:'popular',query:'dress',page:1,refresh}});
    await new Promise(r=>setImmediate(r));await chain;
  };
  return {focus,activate,reload,navigateSibling,closePopup,advance,armCount:()=>arms,tab,cap,act,stable:()=>lock(()=>session.stable(api.arm,{tab,frameId:0,url:tab.url})),api,observe,requests,started,reply,restart(){session=create();}};
}
module.exports={fixture,key,mode};
