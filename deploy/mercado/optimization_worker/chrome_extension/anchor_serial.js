'use strict';
function createAnchorSerial(){
 let tail=Promise.resolve();
 return action=>{
  const current=tail.then(action,action);
  tail=current.catch(()=>{});
  return current;
 };
}
globalThis.AnchorSerial={createAnchorSerial};
if(typeof module!=='undefined')module.exports={createAnchorSerial};
