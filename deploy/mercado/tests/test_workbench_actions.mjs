import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import * as workbenchHelpers from '../addons/meli_optimization/static/src/workbench_helpers.js';
globalThis.__workbenchHelpers = workbenchHelpers;
const source = (await readFile(new URL('../addons/meli_optimization/static/src/workbench.js', import.meta.url), 'utf8'))
    .replace(/^import .*;$/gm, '')
    .replace("registry.category('actions').add('meli_optimization.workbench', OptimizationWorkbench);", '');
const { OptimizationWorkbench } = await import('data:text/javascript,' + encodeURIComponent('class Component {}\nconst { makeLibraryList, imageReviewWaiting, collectionSubmission, productSourceImages, garmentUsage, garmentScope, garmentPrice, workbenchLocation, displayValue, stylingStatus, confirmStylingSwitch }=globalThis.__workbenchHelpers;\n' + source));
function fixture() {
    const ui = Object.create(OptimizationWorkbench.prototype);
    ui.state = {libraryMain:workbenchHelpers.makeLibraryList(), loading:false, detail:{id:1,revision:1,snapshot:{id:1},artifacts:[]}, selections:{7:[0]},modal:'',preview:null};
    ui.notification = {add(){}};
    return ui;
}
test('direct image URLs come from the current responses and unmatched IDs keep authenticated fallback', () => {
    const ui = fixture();
    const url = 'https://yingshi-odoo-1253172695.cos.ap-guangzhou.myqcloud.com/production/companies/1/thumbnails/v1/300/ab/' + 'ab'.repeat(32) + '.webp';
    const large = url.replace('thumbnails/v1/300', 'previews/v1/800');
    ui.state.garments = {page:{media:{3:{300:url}},detail:{media:{5:{800:large}}}}};
    assert.equal(ui.garmentThumb(3), url);
    assert.equal(ui.garmentZoom({artifact_id:5}), large);
    assert.equal(ui.garmentThumb(5), '/optimization/media/5/300');
    assert.equal(ui.garmentThumb(null), '');
    ui.state.detail.media = {9:{800:large}};
    assert.equal(ui.productImage({artifact_id:'9'}), large);
    ui.state.detail = null;
    ui.setLibraryPage(ui.state.libraryMain, {media:{7:{300:url}}, rows:[], limit:50, offset:0});
    assert.equal(ui.libraryImage({artifact_id:7}), url);
    assert.equal(ui.libraryImage({artifact_id:9}), '/optimization/media/9/300');
});
test('image detail keeps unmapped tasks and hides tasks shown in plan cards', () => {
    const ui=fixture();
    Object.defineProperty(ui,'visibleTasks',{value:[{id:1,task_type:'image.generate'},{id:2,task_type:'image.generate'},{id:3,task_type:'image.qc'}]});
    Object.defineProperty(ui,'imagePlans',{value:[{rows:[{task:{id:1}}]},{rows:null}]});
    ui.state.tab='images';
    assert.deepEqual(ui.unmappedResultTasks.map(t=>t.id),[2,3]);
    ui.state.tab='research';assert.deepEqual(ui.unmappedResultTasks.map(t=>t.id),[1,2,3]);
});
test('saved review stays actionable after host expiry and a new snapshot', () => {
    const ui=fixture();
    const task={id:253,task_type:'image.generate',state:'running',lease_expired:true,lease_epoch:4,snapshot_id:1,
        status_detail:{code:'host_review_required',review_evidence_event_id:1,review_evidence:{candidate_artifact_id:42,review_seq:1,candidate_sha256:'a'.repeat(64),report:{}},review_report_hash:'b'.repeat(64)}};
    assert.equal(ui.imageDecisionAvailable(task),true);
    assert.equal(ui.taskStatusLabel(task),'待处理');
    assert.equal(ui.expiredImageAvailable(task),false);
    assert.equal(ui.imageDecisionAvailable({...task,snapshot_id:2}),true);
    for (const action of ['manual_accept', 'regenerate']) {
        ui.openImageDecision({...task,snapshot_id:2}, action);
        assert.equal(ui.state.imageDecision.task.snapshot_id,2);
        assert.equal(ui.state.imageDecision.action,action);
    }
    assert.equal(ui.imageDecisionAvailable({...task,status_detail:{code:'host_review_required'}}),false);
});
test('AI color warnings leave manual confirmation buttons enabled in both views', async () => {
    for (const view of ['workbench', 'patrol_panel']) {
        const xml = await readFile(new URL('../addons/meli_optimization/static/src/' + view + '.xml', import.meta.url), 'utf8');
        const buttons = xml.match(/<button\b[^<]*?>人工确认使用<\/button>/g) || [];
        assert.ok(buttons.length, view);
        for (const button of buttons) {
            assert.doesNotMatch(button, /wrongColor|wrong_color/);
        }
        assert.match(xml, /系统判断颜色不符/);
        assert.match(xml, /t-esc="check.label"/);
        assert.doesNotMatch(xml, /decisionEvidence\.report\.checks|必须排除/);
    }
});
test('operator may confirm a candidate with a color warning in the workbench', () => {
    const ui=fixture();
    const report={skill_report:{critical_defects:['wrong_color']},length_status:'unknown'};
    const task={id:1091,task_type:'image.generate',state:'running',snapshot_id:1,
        usage:{selected_reference_ids:[],excluded:{}},
        status_detail:{code:'host_review_required',review_evidence_event_id:42,review_report_hash:'b'.repeat(64),
            review_evidence:{candidate_artifact_id:3,review_seq:1,candidate_sha256:'a'.repeat(64),report}}};
    assert.equal(workbenchHelpers.garmentUsage(task).wrongColor,true);
    ui.openImageDecision(task,'manual_accept');
    assert.equal(ui.state.modal,'image-decision');
    assert.equal(ui.state.imageDecision.action,'manual_accept');
});
test('expired image regeneration uses the original task epoch after a new snapshot', async () => {
    const ui=fixture(), calls=[]; ui.navigationVersion=1;ui.disposed=false;
    ui.rpc=async(method,args)=>{calls.push([method,args]);return {state:'queued'}};ui.load=async()=>{};
    const task={id:253,task_type:'image.generate',state:'running',lease_expired:true,lease_epoch:4,snapshot_id:1};
    ui.state.detail.snapshot.id=2;
    assert.equal(ui.expiredImageAvailable(task),true);
    assert.equal(ui.expiredImageAvailable({...task,lease_expired:false}),false);
    ui.openExpiredImage(task);assert.equal(ui.state.modal,'expired-image');
    await ui.regenerateExpiredImage();
    assert.deepEqual(calls,[['workbench_regenerate_expired_image',[1,253,4]]]);
});
test('image plan defaults to target order and permits reordering and exclusion', () => {
    const ui=fixture(); ui.state.imagePlanSelections={};
    const plan={planId:8,rows:[{targetId:'a',task:{id:3,state:'succeeded'}},{targetId:'b',task:{id:2,state:'succeeded'}},{targetId:'c',task:{id:1,state:'running'}}]};
    assert.deepEqual(ui.imagePlanSelection(plan),[3,2]);
    ui.moveImagePlan(plan,1,-1); assert.deepEqual(ui.imagePlanSelection(plan),[2,3]);
    ui.toggleImagePlan(plan,3); assert.deepEqual(ui.imagePlanSelection(plan),[2]);
    plan.rows[1].task.id=20; assert.deepEqual(ui.imagePlanSelection(plan),[20]);
    plan.rows[1].task.id=2;
    ui.resetImagePlan(plan); assert.deepEqual(ui.imagePlanSelection(plan),[3,2]);
});
test('publish preview is bound to its confirmed plan and current navigation', async () => {
    const ui=fixture(), calls=[];
    ui.navigationVersion=1; ui.disposed=false;
    ui.rpc=async(method,args)=>{calls.push([method,args]);return {target:{model:'user_product'}}};
    await ui.previewImagePublish({id:7,digest:'digest'});
    assert.deepEqual(calls,[['workbench_image_publish_preview',[1,7,'digest']]]);
    assert.equal(ui.state.modal,'image-publish-preview');
    assert.equal(ui.state.imagePublishPreview.proposal_id,7);
});
test('selecting a SKU requests a new preview scoped to that SKU', async () => {
    const ui=fixture(), calls=[];ui.navigationVersion=1;ui.disposed=false;
    ui.rpc=async(method,args)=>{calls.push([method,args]);return {target:{model:'traditional',selected_variant_id:'12'}}};
    await ui.previewImagePublish({id:7,digest:'digest'},'12');
    assert.deepEqual(calls,[['workbench_image_publish_preview',[1,7,'digest','12']]]);
});
test('selected images and their order are rechecked and bound to publish', async () => {
    const ui=fixture(), calls=[]; ui.navigationVersion=1;ui.disposed=false;
    ui.state.imagePublishSelection=[2,0];
    ui.rpc=async(method,args)=>{calls.push([method,args]);return {case_id:1,proposal_id:7,proposal_digest:'p',digest:'d',image_indices:[2,0],target:{selected_variant_id:'12'}}};
    await ui.previewImagePublish({id:7,digest:'p'},'12',[2,0]);
    assert.deepEqual(calls[0],['workbench_image_publish_preview',[1,7,'p','12',[2,0]]]);
    ui.state.imagePublishSkuConfirmed=true;ui.runImagePublication=async()=>{};
    await ui.startImagePublish();
    assert.deepEqual(calls[1],['workbench_image_publish_start',[1,7,'p','d','12',true,[2,0]]]);
});
test('changed image selection cannot be published before it is rechecked', async () => {
    const ui=fixture(), calls=[];ui.navigationVersion=1;ui.disposed=false;
    ui.state.imagePublishPreview={case_id:1,proposal_id:7,proposal_digest:'p',digest:'d',image_indices:[2,0],target:{selected_variant_id:'12'}};
    ui.state.imagePublishSelection=[0,2];ui.state.imagePublishSkuConfirmed=true;
    ui.rpc=async(...args)=>{calls.push(args);return {id:9}};
    await ui.startImagePublish();assert.deepEqual(calls,[]);
});
test('publish template uses component selection check without accessing JSON global', async () => {
    const ui=fixture();
    ui.state.imagePublishPreview={image_indices:[2,0],all_desired_value:[{},{},{}]};
    ui.state.imagePublishSelection=[2,0];
    assert.equal(ui.imagePublishSelectionMatches(),true);
    ui.state.imagePublishSelection=[0,2];
    assert.equal(ui.imagePublishSelectionMatches(),false);
    const xml=await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml', import.meta.url),'utf8');
    assert.match(xml,/this\.imagePublishSelectionMatches\(\)/);
    assert.doesNotMatch(xml,/JSON\.stringify\(state\.imagePublishSelection/);
});
test('publication sends each step once and stops when an outcome needs reconciliation', async () => {
    const ui=fixture(), calls=[]; ui.navigationVersion=1;ui.disposed=false;ui.notification={add() {}};
    ui.state.imagePublishPreview={case_id:1,proposal_id:7,proposal_digest:'p',digest:'d'};
    ui.rpc=async(method,args)=>{calls.push(method); if(method==='workbench_image_publish_start')return {id:9};
      if(method==='workbench_image_publish_reserve')return {nonce:'a',operation:'update'};
      return {state:'reconciliation_required'};};
    ui.load=async()=>{};
    await ui.startImagePublish();
    assert.deepEqual(calls,['workbench_image_publish_start','workbench_image_publish_reserve','workbench_image_publish_dispatch']);
    assert.equal(ui.state.imagePublishResult.state,'reconciliation_required');
});
test('publication can complete a long staged image replacement', async () => {
    const ui=fixture(); ui.navigationVersion=1;ui.disposed=false;ui.load=async()=>{};
    let dispatched=0;
    ui.rpc=async(method)=>method==='workbench_image_publish_reserve' ? {nonce:'a'} : {state:++dispatched===130?'published':'linking'};
    await ui.runImagePublication({version:1,case_id:1,revision:1},9);
    assert.equal(dispatched,130);assert.equal(ui.state.imagePublishResult.state,'published');
});
test('publishing a selected SKU requires explicit source-garment confirmation', async () => {
    const ui=fixture(), calls=[];ui.navigationVersion=1;ui.disposed=false;ui.notification={add(){}};
    ui.state.imagePublishPreview={case_id:1,proposal_id:7,proposal_digest:'p',digest:'d',target:{selected_variant_id:'12'}};
    ui.state.imagePublishSkuConfirmed=false;ui.rpc=async(method,args)=>{calls.push([method,args]);return {id:9}};
    await ui.startImagePublish();assert.equal(calls.length,0);
    ui.state.imagePublishSkuConfirmed=true;ui.runImagePublication=async()=>{};await ui.startImagePublish();
    assert.deepEqual(calls[0],['workbench_image_publish_start',[1,7,'p','d','12',true]]);
});
test('reconciliation checks the existing publication instead of dispatching again', async () => {
    const ui=fixture(), calls=[];ui.navigationVersion=1;ui.disposed=false;ui.notification={add(){}};
    ui.rpc=async(method,args)=>{calls.push([method,args]);return {state:'published'}}; ui.load=async()=>{};
    await ui.reconcileImagePublication({id:9});
    assert.deepEqual(calls,[['workbench_image_publish_reconcile',[1,9]]]);
});
test('rate-limited update offers explicit resume after reconciliation without another dispatch', async () => {
    const ui=fixture(), calls=[], notices=[];
    ui.navigationVersion=1;ui.disposed=false;
    ui.notification={add:(message,opts)=>notices.push([message,opts.type])};
    ui.rpc=async(method)=>{calls.push(method);return {state:'updating',code:'update_retry_ready',message:'平台限流，可从第 3 步继续发布'};};
    ui.load=async()=>{};
    await ui.reconcileImagePublication({id:32});
    assert.deepEqual(calls,['workbench_image_publish_reconcile']);
    assert.deepEqual(notices,[['平台限流，可从第 3 步继续发布','success']]);
});
test('unknown upload is abandoned only after explicit confirmation', async () => {
    const ui=fixture(), calls=[];ui.navigationVersion=1;ui.disposed=false;ui.notification={add(){}};
    ui.rpc=async(method,args)=>{calls.push([method,args]);return {state:'failed'}};ui.load=async()=>{};
    globalThis.confirm=()=>false;await ui.abandonImagePublication({id:9});assert.equal(calls.length,0);
    globalThis.confirm=()=>true;await ui.abandonImagePublication({id:9});
    assert.deepEqual(calls,[['workbench_image_publish_abandon',[1,9]]]);
    delete globalThis.confirm;
});
test('refresh restoration reloads the authorized case and tab and falls back if inaccessible', async () => {
    const ui=fixture(), notices=[];
    ui.tabs=[['snapshot','商品快照'],['images','爆款复刻']];
    ui.notification={add:message=>notices.push(message)};
    ui.refresh=async()=>true;
    ui.rpc=async(method,args)=>({id:args[0],collection:false});
    await ui.restoreWorkbenchLocation({section:'cases',caseId:23,tab:'images'});
    assert.equal(ui.state.detail.id,23);
    assert.equal(ui.state.tab,'images');
    ui.rpc=async()=>{throw new Error('access denied')};
    await ui.restoreWorkbenchLocation({section:'cases',caseId:23,tab:'images'});
    assert.equal(ui.state.detail,null);
    assert.equal(ui.state.section,'cases');
    assert.match(notices[0],/不可访问或暂时无法加载/);
});
test('expired lease is displayed as interrupted rather than running', () => {
    const ui=fixture();
    assert.equal(ui.taskStatusLabel({state:'running',lease_expired:true}), '租约已过期');
    assert.equal(ui.taskStatusClass({state:'running',lease_expired:true}), 'waiting');
    assert.equal(ui.taskStatusLabel({state:'running',lease_expired:false}), '执行中');
    assert.equal(ui.taskStatusLabel({state:'succeeded',lease_expired:true}), '已完成');
});
test('library recollection targets the clicked record and reuses a pending task', async () => {
    const ui=fixture(), calls=[], notices=[];
    ui.notification={add:(message)=>notices.push(message)};
    ui.rpc=async(method,args)=>{calls.push([method,args]); return {task_id:51,reused:true};};
    ui.fetchLibraryPage=async()=>calls.push(['refresh']);
    await ui.recollectLibrary({id:205});
    assert.deepEqual(calls,[['workbench_library_recollect',[205]],['refresh']]);
    assert.match(notices[0],/复用.*等待人工采集/);
    assert.equal(ui.state.loading,false);
});
test('research with pending image import does not present as completed', async () => {
    const ui=fixture();
    assert.equal(ui.taskStatusLabel({task_type:'research.bestseller',state:'succeeded',status_detail:{code:'research_images_pending',message:'图片入库失败'}}),'结果待入库');
    assert.equal(ui.taskStatusLabel({task_type:'research.bestseller',state:'succeeded'}),'已完成');
    assert.equal(ui.taskStatusLabel({task_type:'research.bestseller',state:'succeeded',result:{candidates:[]}}),'未找到候选商品');
    assert.equal(ui.taskStatusLabel({task_type:'research.keywords',state:'running'}),'执行中');
    const xml=await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml',import.meta.url),'utf8');
    assert.equal((xml.match(/t-esc="taskStatusLabel\(task\)"/g)||[]).length,3);
    assert.ok((xml.match(/t-esc="task.status_detail.message"/g)||[]).length >= 2);
});
test('independent research import failure is not displayed as complete', async () => {
    const ui=fixture(), task={task_type:'research.bestseller',state:'succeeded',status_detail:{code:'derived_action_failed',message:'图库写入失败'}};
    ui.state.detail.collection=true;
    assert.equal(ui.taskStatusLabel(task),'入库失败／待重试');
    assert.equal(ui.taskStatusClass(task),'failed');
    ui.state.detail.collection=false;
    assert.equal(ui.taskStatusLabel(task),'已完成');
    const xml=await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml',import.meta.url),'utf8');
    assert.equal((xml.match(/t-esc="task.status_detail.message"/g)||[]).length,3);
    assert.equal((xml.match(/this.retryDerived\(task\)/g)||[]).length,2);
    assert.equal((xml.match(/taskStatusClass\(task\)/g)||[]).length,3);
});
test('independent collection supplies platform and numeric criteria', async () => {
    const ui=fixture(), calls=[];
    ui.collectionForm();
    assert.deepEqual([ui.state.form.platform,ui.state.form.min_sold,ui.state.form.min_reviews,ui.state.form.min_rating,ui.state.form.result_limit],['mercado-libre-mx',500,50,4.1,15]);
    Object.assign(ui.state.form,{source_sku:'MLM1',min_sold:'0',min_reviews:'50',min_rating:'4.1',result_limit:'15'});
    ui.rpc=async(method,args)=>{calls.push([method,args]);return {id:1}};ui.load=async()=>{};
    await ui.saveCollection();
    const v=calls[0][1][1];assert.equal(v.source_sku,'MLM1');assert.equal(v.min_sold,0);assert.equal(v.min_reviews,50);assert.equal(v.min_rating,4.1);assert.equal(v.result_limit,15);
    assert.equal('garment' in v,false);
});
test('collection searches exact ID and binds selected snapshot and image', async () => {
    const ui=fixture(), calls=[];ui.navigationVersion=1;ui.disposed=false;ui.collectionForm();ui.state.form.source_sku='MLM1';
    const row={case_id:7,snapshot_id:8,revision:2,item_id:'MLM1',images:[{artifact_id:9},{artifact_id:10}]};
    ui.rpc=async(method,args)=>{calls.push([method,args]);return {rows:[row],total:1,page:0}};
    await ui.searchCollectionSource();
    assert.equal(ui.state.collectionSelected.case_id,7);assert.equal(ui.state.form.source_artifact_id,9);
    ui.selectCollectionImage(10);assert.equal(ui.state.form.source_artifact_id,10);
    assert.deepEqual(calls[0],['workbench_collection_source_search',['MLM1',0]]);
});
test('late collection create does not replace a different page', async () => {
    const ui=fixture();ui.navigationVersion=1;ui.disposed=false;ui.collectionForm();ui.state.form.source_sku='MLM1';
    let resolve;ui.rpc=()=>new Promise(r=>{resolve=r});ui.load=async()=>{};
    const pending=ui.saveCollection(false);ui.navigationVersion=2;ui.state.detail={id:99};
    resolve({id:1,snapshot:{id:2},revision:1});await pending;
    assert.equal(ui.state.detail.id,99);
});
test('research dependency options only include current snapshot matching result type', () => {
    const ui=fixture();ui.state.detail.snapshot={id:9};
    ui.state.detail.tasks=[{id:2,task_type:'product.facts',state:'succeeded'},{id:3,task_type:'research.keywords',state:'succeeded'},{id:4,task_type:'product.facts',state:'cancelled'},{id:5,task_type:'research.keywords',state:'succeeded',result:{status:'empty'}}];
    ui.state.detail.artifacts=[{id:20,result_task_id:[2,'facts'],result_snapshot_id:[9,'v']},{id:30,result_task_id:[3,'kw'],result_snapshot_id:[9,'v']},{id:40,result_task_id:[2,'facts'],result_snapshot_id:[8,'old']},{id:50,result_task_id:[4,'cancelled'],result_snapshot_id:[9,'v']},{id:60,result_task_id:[5,'empty'],result_snapshot_id:[9,'v']}];
    assert.deepEqual(ui.artifactsFor('facts_artifact_id').map(x=>x.id),[20]);
    assert.deepEqual(ui.artifactsFor('keywords_artifact_id').map(x=>x.id),[30]);
});
test('collection groups keep distinct source records and isolate missing identifiers', () => {
    const ui=fixture();ui.state.collections=[{id:1,company_id:1,name:'a',snapshot:{source_sku:'SKU-1'}},{id:2,company_id:1,name:'b',snapshot:{source_sku:'SKU-1'}},{id:3,company_id:1,name:'c',snapshot:{}},{id:4,company_id:1,name:'d',snapshot:{}},{id:5,company_id:2,name:'e',snapshot:{source_sku:'SKU-1'}},{id:6,name:'f',snapshot:{source_sku:'SKU-1'}}];
    const groups=ui.collectionGroups;
    assert.deepEqual(groups.map(g=>g.records.map(r=>r.id)),[[1,2],[3],[4],[5],[6]]);
    assert.equal(groups[0].source,'SKU-1');
});
test('collection filters apply and reset using returned fields only', () => {
    const ui=fixture();ui.state.collections=[{id:1,name:'Summer',company_id:1,snapshot:{source_sku:'SKU-1',garment:'dress',collection_config:{platform:'shein-us'}}},{id:2,name:'Winter',company_id:1,snapshot:{source_sku:'SKU-2',collection_config:{platform:'mercado-libre-mx'}}}];
    ui.state.collectionFilters={query:'sku-1',platform:'shein-us'};ui.state.collectionApplied={};
    assert.equal(ui.collectionGroups.length,2);ui.applyCollectionFilters();assert.deepEqual(ui.collectionGroups.flatMap(g=>g.records.map(r=>r.id)),[1]);
    ui.state.collectionFilters.query='winter';assert.equal(ui.collectionGroups.length,1);
    ui.resetCollectionFilters();assert.equal(ui.collectionGroups.length,2);
});
test('collection table resolves first source image safely and presents columns', async () => {
    const ui=fixture();
    assert.equal(ui.collectionSourceImage({snapshot:{source_image_artifact_ids:[42,99]}}),'/optimization/media/42/800');
    assert.equal(ui.collectionSourceImage({snapshot:{source_image_artifact_ids:['12']}}),'/optimization/media/12/800');
    assert.equal(ui.collectionSourceImage({snapshot:{source_image_artifact_ids:['../unsafe']}}),'');
    assert.equal(ui.collectionSourceImage({}), '');
    ui.state.detail=null;
    assert.equal(ui.collectionSourceImage({snapshot:{source_image_artifact_ids:[42]}}),'/optimization/media/42/300');
    const xml=await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml',import.meta.url),'utf8');
    for(const name of ['原图','任务名称 / 记录','平台','来源','操作']) assert.ok(xml.includes(`<th scope="col">${name}</th>`));
    assert.ok(!xml.includes('<th scope="col">服装描述</th>'));
    assert.ok(xml.includes('暂无原图'));assert.ok(xml.includes('collectionSourceImage(row)'));
});
test('one-click collection start binds snapshot and ignores stale navigation', async () => {
    const ui=fixture();ui.navigationVersion=0;ui.state.detail.collection=true;ui.state.detail.snapshot.payload={collection_config:{platform:'shein-us'}};let resolve;const calls=[];
    ui.rpc=(method,args)=>{calls.push([method,args]);return new Promise(r=>resolve=r)};ui.load=async()=>{};
    const pending=ui.startCollection();assert.deepEqual(calls,[['workbench_collection_start',[1,1,1]]]);
    ui.back();ui.state.detail={id:2,revision:1,snapshot:{id:2}};resolve({});await pending;assert.equal(ui.state.detail.id,2);assert.notEqual(ui.state.tab,'tasks');
    const xml=await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml',import.meta.url),'utf8');assert.ok(xml.includes('一键开始采集'));assert.ok(xml.includes('t-on-click="startCollection"'));
});
test('late proposal never opens after navigating away', async () => {
    const ui = fixture(); let resolve;
    ui.rpc = () => new Promise(r=>resolve=r);
    const request = ui.propose({id:7,task_type:'title.generate',result_hash:'hash'});
    ui.state.detail = null;
    resolve({id:9,payload:{},digest:'digest'});
    await request;
    assert.equal(ui.state.modal, '');
    assert.equal(ui.state.preview, null);
    assert.equal(ui.imageUrl({artifact_id:'x'}), '');
});
test('confirmation targets preview case identity and discards changed context', async () => {
    const ui = fixture(); const calls=[];
    ui.state.preview={id:9,case_id:1,digest:'digest'};
    ui.state.detail={id:2,revision:1};
    ui.rpc=async (...args)=>calls.push(args);
    await ui.confirm();
    assert.deepEqual(calls, []);
});
test('late proposal is discarded after reopening same case or disposing action', async () => {
    for (const dispose of [false,true]) {
        const ui=fixture();ui.navigationVersion=0;let resolve;
        ui.rpc=()=>new Promise(r=>resolve=r);
        const request=ui.propose({id:7,task_type:'title.generate',result_hash:'hash'});
        if(dispose) ui.disposed=true;
        else {ui.back();ui.state.detail={id:1,revision:1};}
        resolve({id:9,payload:{},digest:'digest'});await request;
        assert.equal(ui.state.preview,null);
        assert.equal(ui.state.modal,'');
    }
});
test('library selection submits target indices and uses current snapshot sources', async () => {
    const ui=fixture(), calls=[];
    ui.state.librarySelection={id:20,payload:{images:[{artifact_id:'8'}]}};
    ui.state.libraryIndices=[0];ui.state.garmentArtifact='9';ui.state.libraryContext={case_id:1,revision:1};
    ui.load=async()=>{};
    ui.rpc=async (...args)=>{calls.push(args);return {task_ids:[30]};};
    await ui.saveLibrarySelection();
    assert.deepEqual(calls,[['workbench_library_generate',[1,20,[0],[],1]]]);
    assert.equal(ui.state.modal,'');
});
test('late library chooser does not reopen after leaving a product', async () => {
    const ui=fixture();ui.navigationVersion=0;let resolve;
    ui.readLibraryPage=()=>new Promise(r=>resolve=r);
    const request=ui.selectLibrary();ui.back();resolve();await request;
    assert.equal(ui.state.modal,'');
});
test('batch click during stale refresh queues latest scope and never installs old rows', async () => {
    const ui=fixture();ui.state.detail=null;ui.state.section='batches';ui.state.batch='';ui.state.page=3;
    ui.state.data={rows:[{id:'existing'}]};ui.navigationVersion=0;
    const calls=[];let resolveOld;
    ui.rpc=async(method,args)=>{
        calls.push({method,args});
        if(calls.length===1)return new Promise(r=>resolveOld=r);
        assert.notDeepEqual(ui.state.data.rows,[{id:'wrong-batch'}]);
        return {rows:[{id:'batch3'}]};
    };
    const staleRefresh=ui.refresh();
    const batchClick=ui.openBatch(3);
    resolveOld({rows:[{id:'wrong-batch'}]});
    // The obsolete response must never become visible while the next read starts.
    await new Promise(r=>setImmediate(r));
    await Promise.all([staleRefresh,batchClick]);
    assert.equal(calls.length,2);
    assert.equal(calls[1].args[2],3);
    assert.equal(calls[1].args[1],0);
    assert.deepEqual(ui.state.data.rows,[{id:'batch3'}]);
});
test('rapid batch switches install only final scope after pending refresh', async () => {
    const ui=fixture();ui.state.detail=null;ui.state.section='cases';ui.state.batch=1;ui.navigationVersion=0;
    let resolveOld;const seen=[];
    ui.rpc=async(method,args)=>{seen.push(args[2]);return seen.length===1?new Promise(r=>resolveOld=r):{rows:[{id:args[2]}]};};
    const request=ui.refresh();ui.openBatch(2);ui.openBatch(3);resolveOld({rows:[{id:1}]});await request;
    assert.deepEqual(seen,[1,3]);assert.deepEqual(ui.state.data.rows,[{id:3}]);
});
test('library queries and pages are sent to server', async (t) => {
    const ui=fixture(), calls=[];
    const list=ui.state.libraryMain;
    list.draft.query='vestido';
    list.applied.platform='shein-us';
    const expected={...list.draft,platform:'shein-us',withFacets:true};
    ui.rpc=async (method,args)=>{
        calls.push([method,args]);
        return {rows:[{id:args[3]+1}],total:80,limit:20,offset:args[3]};
    };
    await ui.applyLibraryFilters();
    assert.deepEqual(calls[0],['workbench_library',['','',expected,0,20]]);
    assert.equal(list.total,80);
    assert.equal(list.pageCount,4);
    const previous=globalThis.document;
    t.after(()=>{ if(previous===undefined) delete globalThis.document; else globalThis.document=previous; });
    globalThis.document={querySelector:()=>null};
    await ui.goToLibraryPage(1);
    assert.deepEqual(calls[1],['workbench_library',['','',expected,20,20]]);
    assert.equal(list.page,1);
    assert.equal(ui.state.libraryMain.rows[0].id,21);
    assert.equal(ui.state.error,'');
    await ui.goToLibraryPage(4);
    assert.equal(calls.length,2);
});
test('busy library request cannot install filters it did not fetch', async () => {
    const ui=fixture(), list=ui.state.libraryMain; let done;
    list.draft.query='first';
    ui.rpc=()=>new Promise(r=>{done=r;}); const pending=ui.applyLibraryFilters();
    list.draft.query='second'; await ui.applyLibraryFilters();
    assert.equal(list.applied.query,'');
    done({rows:[],total:0,limit:50,offset:0});await pending;
    assert.equal(list.applied.query,'first');
});
test('title optimization starts for the current case and does not change a later view', async () => {
    const ui=fixture(); ui.navigationVersion=0; const calls=[]; let resolve;
    ui.rpc=(method,args)=>{calls.push([method,args]); return new Promise(r=>resolve=r);};
    ui.load=async()=>{};
    const pending=ui.startTitleFlow();
    ui.back(); ui.state.detail={id:2,revision:1}; ui.state.tab='snapshot';
    resolve({stage:'facts'}); await pending;
    assert.deepEqual(calls,[['workbench_title_flow',[1]]]);
    assert.equal(ui.state.tab,'snapshot');
});
test('offline host hint is limited to active text tasks and a known offline heartbeat', () => {
    const ui=fixture();
    ui.state.detail.tasks=[{state:'running',task_type:'research.keywords'}];
    assert.equal(ui.hostOfflineHint, false);
    ui.state.detail.host_status={online:false};
    assert.equal(ui.hostOfflineHint, true);
    ui.state.detail.host_status.online=true;
    assert.equal(ui.hostOfflineHint, false);
    ui.state.detail.host_status.online=false;
    ui.state.detail.tasks=[{state:'running',task_type:'image.generate'}];
    assert.equal(ui.hostOfflineHint, false);
});
test('source image upload binds original case and snapshot revision without navigating later view', async () => {
    const ui=fixture(); ui.navigationVersion=0; ui.state.form={image_data:'aGVsbG8=',image_mime:'image/jpeg'};
    ui.state.sourceImageContext={version:0,case_id:1,revision:1}; let resolve; const calls=[];
    ui.rpc=(method,args)=>{calls.push([method,args]);return new Promise(r=>resolve=r);};
    const pending=ui.saveSnapshotImage(); ui.back();ui.state.detail={id:2,revision:1};
    resolve({id:1,revision:2}); await pending;
    assert.deepEqual(calls,[['workbench_snapshot_source_image',[1,'aGVsbG8=','image/jpeg',1]]]);
    assert.equal(ui.state.detail.id,2);
});
test('source image selection ignores earlier file reads and a reopened dialog', async () => {
    const ui=fixture(); ui.navigationVersion=0; ui.snapshotImageForm();
    const readers=[]; globalThis.FileReader=class { readAsDataURL() { readers.push(this); } };
    const a=ui.readSnapshotImage({target:{files:[{size:1,type:'image/jpeg'}]}});
    const b=ui.readSnapshotImage({target:{files:[{size:1,type:'image/png'}]}});
    readers[1].result='data:image/png;base64,Qg==';readers[1].onload(); await b;
    readers[0].result='data:image/jpeg;base64,QQ==';readers[0].onload();await a;
    assert.equal(ui.state.form.image_data,'Qg==');
    const c=ui.readSnapshotImage({target:{files:[{size:1,type:'image/jpeg'}]}});
    ui.snapshotImageForm(); readers[2].result='data:image/jpeg;base64,Qw==';readers[2].onload();await c;
    assert.equal(ui.state.form.image_data,undefined);
});
test('collection image reads cannot overwrite newer choice or reopened form', async () => {
    const ui=fixture();ui.collectionForm();const readers=[];globalThis.FileReader=class {readAsDataURL(){readers.push(this);}};
    const a=ui.readGarment({target:{files:[{size:1,type:'image/jpeg'}]}});const b=ui.readGarment({target:{files:[{size:1,type:'image/png'}]}});
    readers[1].result='data:image/png;base64,Qg==';readers[1].onload();await b;readers[0].result='data:image/jpeg;base64,QQ==';readers[0].onload();await a;assert.equal(ui.state.form.image_data,'Qg==');
    const c=ui.readGarment({target:{files:[{size:1,type:'image/jpeg'}]}});ui.collectionForm();readers[2].result='data:image/jpeg;base64,Qw==';readers[2].onload();await c;assert.equal(ui.state.form.image_data,undefined);
});
test('late open cannot override navigation or report stale errors', async () => {
    const ui=fixture();ui.navigationVersion=0;let resolve,reject;ui.rpc=()=>new Promise((r,j)=>{resolve=r;reject=j});
    let pending=ui.open(1);ui.back();ui.state.section='library';resolve({id:1,collection:true});await pending;assert.equal(ui.state.detail,null);assert.equal(ui.state.section,'library');
    pending=ui.open(2);ui.back();ui.state.section='cases';reject(new Error('old error'));await pending;assert.notEqual(ui.state.error,'old error');
});
test('library garment upload binds file and case before and after asynchronous reads', async () => {
    const ui=fixture();ui.navigationVersion=0;ui.state.modal='library-select';ui.state.form={};ui.state.libraryContext={version:0,case_id:1,revision:1};const readers=[];globalThis.FileReader=class {readAsDataURL(){readers.push(this);}};
    const calls=[];ui.rpc=async(method,args)=>{calls.push([method,args]);return 123};ui.load=async()=>{};
    let pending=ui.uploadGarment({target:{files:[{size:1,type:'image/png'}]}});readers[0].result='data:image/png;base64,QQ==';readers[0].onload();await pending;
    assert.deepEqual(calls[0][1],[1,'QQ==','image/png']);assert.equal(ui.state.garmentArtifact,'123');
    pending=ui.uploadGarment({target:{files:[{size:1,type:'image/png'}]}});ui.back();ui.state.detail={id:2,revision:1};ui.state.modal='library-select';readers[1].result='data:image/png;base64,Qg==';readers[1].onload();await pending;assert.equal(calls.length,1);
    ui.state.detail={id:3,revision:1};ui.state.libraryContext={version:ui.navigationVersion,case_id:3,revision:1};let resolve;ui.rpc=()=>new Promise(r=>resolve=r);ui.state.garmentArtifact='';
    pending=ui.uploadGarment({target:{files:[{size:1,type:'image/png'}]}});readers[2].result='data:image/png;base64,Qw==';readers[2].onload();await new Promise(r=>setTimeout(r,0));ui.back();ui.state.detail={id:4,revision:1};resolve(555);await pending;assert.equal(ui.state.garmentArtifact,'');
});
test('library upload locks controls and ignores a second file until finished', async () => {
    const ui=fixture();ui.navigationVersion=0;ui.state.modal='library-select';ui.state.form={};ui.state.libraryContext={version:0,case_id:1,revision:1};const readers=[];globalThis.FileReader=class {readAsDataURL(){readers.push(this);}};let resolve;const calls=[];ui.rpc=(method,args)=>{calls.push(args);return new Promise(r=>resolve=r)};ui.load=async()=>{};
    const a=ui.uploadGarment({target:{files:[{size:1,type:'image/png'}]}});assert.equal(ui.state.garmentUploadBusy,true);readers[0].result='data:image/png;base64,QQ==';readers[0].onload();await new Promise(r=>setTimeout(r,0));
    await ui.uploadGarment({target:{files:[{size:1,type:'image/jpeg'}]}});assert.equal(readers.length,1);assert.equal(calls.length,1);resolve(101);await a;assert.equal(ui.state.garmentUploadBusy,false);assert.equal(ui.state.garmentArtifact,'101');
    const xml=await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml',import.meta.url),'utf8');assert.ok(xml.includes("服装参考图自动使用当前商品快照的全部原图"));assert.ok(xml.includes("!productImages(state.detail.snapshot).length"));
});
test('resume image review submits original task and ignores a later navigation', async () => {
    const ui=fixture(); ui.navigationVersion=0; let resolve; const calls=[];
    ui.rpc=(method,args)=>{calls.push([method,args]);return new Promise(r=>resolve=r);};
    let loaded=false;ui.load=async()=>{loaded=true};
    const pending=ui.resumeImageReview({id:42,snapshot_id:1,status_detail:{code:'host_review_required'}});
    ui.back();ui.state.detail={id:2,revision:1};resolve({});await pending;
    assert.deepEqual(calls,[['workbench_request_host_review_resume',[1,42,null]]]);
    assert.equal(loaded,false);
    await ui.resumeImageReview({id:43,snapshot_id:1,status_detail:{code:'other'}});
    assert.equal(calls.length,1);
});
test('review migration requires another click and does not report requested', async () => {
    const ui=fixture(); ui.navigationVersion=0; const notices=[];
    ui.notification={add:(message)=>notices.push(message)};ui.load=async()=>{};
    ui.rpc=async()=>false;
    await ui.resumeImageReview({id:42,snapshot_id:1,status_detail:{code:'host_review_required'}});
    assert.deepEqual(notices,['旧复核状态已恢复，请再次点击继续复核']);
});

test('best review binds current candidate and exact review round', async () => {
 const ui=fixture();ui.navigationVersion=0;ui.load=async()=>{};const calls=[];ui.rpc=async(...a)=>{calls.push(a);return true;};
 await ui.resumeImageReview({id:42,snapshot_id:1,status_detail:{code:'host_review_required',review_kind:'best_of_budget',candidate_artifact_id:7,candidate_sha256:'digest',candidate_attempt_id:'run1',candidate_attempt_number:2,review_seq:3}});
 assert.deepEqual(calls,[['workbench_request_best_review_resume',[1,42,7,'digest','run1',2,3]]]);
});
test('snapshot gallery sync is bound to case and revision and gallery keys are unique', async () => {
    const ui=fixture(), calls=[]; ui.navigationVersion=0; ui.disposed=false;
    ui.rpc=async (...args)=>{calls.push(args); return {};}; ui.load=async()=>calls.push(['reload']);
    await ui.syncSnapshotGallery();
    assert.deepEqual(calls,[['workbench_archive_snapshot_gallery',[1,1]],['reload']]);
    const xml=await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml',import.meta.url),'utf8');
    assert.ok(xml.includes('t-on-click="syncSnapshotGallery"'));
    assert.equal(xml.includes('t-key="image.image_id"'),false);
});

test('activity navigation reads only its cache and ignores a late ads response', async () => {
    const ui = fixture(), calls = [];
    ui.state.tab = 'activity';
    ui.activitySerial = 0;
    let finish;
    ui.rpc = async (method, args) => {
        calls.push([method, ...args]);
        if (args[1] === 'ads') return new Promise(resolve => { finish = resolve; });
        return {status:'partial', data:{eligible:[]}};
    };
    const first = ui.openActivity('ads');
    await ui.openActivity('promotions');
    finish({status:'ok'});
    await first;
    assert.equal(ui.state.activity.snapshot.status, 'partial');
    await ui.readActivity(true);
    assert.deepEqual(calls, [
        ['workbench_activity_ads_get',1,'ads'],
        ['workbench_activity_ads_get',1,'promotions'],
        ['workbench_activity_ads_refresh',1,'promotions']
    ]);
});
test('activity metrics preserve zero and missing and preflight binds the edited offer', async () => {
    const ui = fixture(), calls = [];
    ui.state.tab = 'activity';
    ui.state.activity = {snapshot:{data:{summary:{clicks:0,ctr:0.11}}}};
    assert.equal(ui.activityMetric('clicks'), '0');
    assert.equal(ui.activityMetric('ctr'), '11.00%');
    assert.equal(ui.activityMetric('cost'), '—');
    ui.rpc = async (method,args) => {
        calls.push([method,...args]);
        return method.endsWith('_submit') ? {state:'pending_reconcile'} :
            {enabled:true,field:'price',scope:'item',offer:{price:args[2].price || '20'},preflight_version:'rev'};
    };
    await ui.activityCheck({promotion_id:'p1'});
    ui.state.activity.dialog.amount = '19';
    await ui.activityCheck();
    await ui.activitySubmit();
    assert.deepEqual(calls.at(-1), ['workbench_promotion_submit',1,'p1',{price:'19'},'rev']);
    assert.equal(ui.state.activity.operation.state,'pending_reconcile');
});
test('group joining requires manual choice, server scope and one confirmed submit', async () => {
    const ui = fixture(), calls = [];
    ui.state.tab = 'activity';
    ui.state.activity = {};
    let finish;
    ui.rpc = async (method, args) => {
        calls.push([method,...args]);
        if (method.endsWith('_options')) return {options:[{id:'3',name:'group'}]};
        if (method.endsWith('_preflight')) return {enabled:true, scope:'item',preflight_version:'server_rev'};
        return new Promise(resolve => { finish = resolve; });
    };
    await ui.activityOptions();
    const d = ui.state.activity.dialog;
    assert.equal(d.target,'');
    assert.equal(d.check,null);
    d.target='3';
    await ui.activityCheck();
    assert.equal(d.check.scope,'item');
    const submitting=ui.activitySubmit();
    await ui.activitySubmit();
    finish({operation_id:8,state:'pending_reconcile'});
    await submitting;
    assert.deepEqual(calls.at(-1), ['workbench_ad_group_submit',1,'3','server_rev']);
    assert.equal(calls.length,3);
});
test('refresh transport failure keeps observed snapshot and blocked preflight cannot submit', async () => {
    const ui=fixture();
    ui.state.tab='activity';
    ui.state.activity={section:'ads',snapshot:{status:'ok',observed_at:'prior'}};
    ui.rpc=async()=>{throw Error('offline');};
    await ui.readActivity(true);
    assert.equal(ui.state.activity.snapshot.observed_at,'prior');
    assert.equal(ui.state.activity.error,'offline');
    ui.rpc=async()=>({enabled:false,scope:'unknown',reason:'unverified'});
    await ui.activityCheck({promotion_id:'P1'});
    ui.rpc=async()=>assert.fail('blocked submit');
    await ui.activitySubmit();
    assert.equal(ui.state.activity.dialog.reason,'unverified');
});
test('ownership denial closes confirmation, removes history and fences stale requests', async () => {
    const ui = fixture();
    ui.state.tab = 'activity';
    ui.activitySerial = 0;
    const pending = [];
    ui.rpc = () => new Promise(resolve => pending.push(resolve));
    const initial = ui.openActivity('ads');
    pending.shift()({status:'ok'});
    await initial;
    const oldOptions = ui.activityOptions();
    const late = pending.shift();
    const reopening = ui.openActivity('ads');
    pending.shift()({status:'ok',operations:[{operation_id:1}]});
    await reopening;
    const options = ui.activityOptions();
    pending.shift()({options:[{id:'1'}]});
    await options;
    ui.state.activity.dialog.target='1';
    const preflight=ui.activityCheck();
    pending.shift()({enabled:true,preflight_version:'server-version'});
    await preflight;
    assert.equal(ui.state.activity.dialog.valid,true);
    ui.state.activity.operation={state:'pending_reconcile'};
    const refresh=ui.readActivity(true);
    pending.shift()({reason:'ownership_denied',status:'error',data:{}});
    await refresh;
    late({options:[{id:'stale'}]});
    await oldOptions;
    assert.equal(ui.state.activity.dialog,null);
    assert.equal(ui.state.activity.operation,null);
    assert.deepEqual(ui.state.activity.operations,[]);
    assert.equal(ui.state.activity.busy,false);
    await ui.activitySubmit();
    await ui.activityOptions();
    await ui.activityCheck({promotion_id:'p1'});
    await ui.reconcileActivity({operation_id:1});
    assert.equal(pending.length,0);
    assert.equal(ui.state.activity.dialog,null);
});
test('promotion confirmation displays the verified pricing model and labels unknown values', async () => {
    const ui = fixture();
    const xml = await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml',import.meta.url),'utf8');
    assert.match(xml,/报价口径：<t t-esc="activityPricingModel\(d\.check\.pricing_model\)"/);
    assert.equal(ui.activityPricingModel('listing_price'),'商品挂牌价');
    assert.equal(ui.activityPricingModel('net_proceeds'),'卖家净收入');
    assert.equal(ui.activityPricingModel('other'),'未知');
    assert.equal(ui.activityPricingModel(undefined),'未知');
});

test('failed activity refresh keeps the last observation and marks it stale', async () => {
    const ui = fixture(); ui.activitySerial = 0;
    ui.state.tab = 'activity';
    ui.rpc = async () => ({status:'ok', observed_at:'2026-12-01', data:{groups:[{id:7}]}});
    await ui.openActivity('ads');
    ui.rpc = async () => {throw new Error('offline');};
    await ui.readActivity(true);
    const {snapshot, error} = ui.state.activity;
    assert.equal(snapshot.status, 'error');
    assert.equal(snapshot.observed_at, '2026-12-01');
    assert.equal(snapshot.data.groups[0].id, 7);
    assert.equal(error, 'offline');
    const xml = await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml', import.meta.url), 'utf8');
    assert.equal(ui.activityGroupId({id:42, ad_group_external_id:'MLM123'}), '42');
    assert.equal(ui.activityGroupId({id:'MLM123'}), '未知');
    assert.ok(xml.includes('ID <t t-esc="activityGroupId(g)"'));
    assert.ok(!xml.includes('g.ad_group_external_id'));
});

test('operator discount converts verified listing price to a rounded amount before preflight', async () => {
    const ui = fixture(), calls = [];
    ui.state.tab = 'activity';
    const d = {kind:'promotion', target:'PRICE_DISCOUNT', mode:'discount', discount:'10',
        check:{type:'PRICE_DISCOUNT', field:'price', pricing_model:'listing_price',current_price:'10.00',reference_price:'12.35',precision:2},
        startDate:'2026-12-04',finishDate:'2026-12-05'};
    ui.state.activity = {dialog:d};
    const xml = await readFile(new URL("../addons/meli_optimization/static/src/workbench.xml", import.meta.url), "utf8");
    assert.ok(xml.includes('type="date" t-model="d.startDate"'));
    assert.ok(xml.includes('type="date" t-model="d.finishDate"'));
    assert.equal(ui.discountedActivityPrice(d),'11.12');
    ui.rpc = async (method,args) => {
        calls.push(args);
        return {...d.check,enabled:true,offer:args[2],preflight_version:'v1'};
    };
    await ui.activityCheck();
    assert.deepEqual(calls[0][2],{price:'11.12',start_date:d.startDate,finish_date:d.finishDate});
    assert.equal(d.valid,true);
    d.discount='100';
    await ui.activityCheck();
    assert.equal(calls.length,1);
    assert.equal(d.valid,false);
});

test('review uses the source campaign from the current preflight when a listing has moved', async () => {
    const xml = await readFile(new URL('../addons/meli_optimization/static/src/workbench.xml', import.meta.url), 'utf8');
    const expression = xml.match(/当前广告计划 <t t-esc="([^"]+)"/)[1];
    const current = new Function('d', 'return ' + expression);
    assert.equal(current({currentCampaign:'原先计划', check:{source_campaign_id:'27'}}), '27');
    assert.equal(current({currentCampaign:'原先计划', check:{}}), '尚未核验');
    assert.equal(current({currentCampaign:'原先计划', check:null}), '原先计划');
});

test('prices distinguish missing, historical, authorization and incomplete conversion', () => {
    const ui = fixture();
    assert.deepEqual(ui.priceLines().map(line => line.amount), ['未同步', '未同步']);
    const [listing, buyer] = ui.priceLines({
        listing:{amount:'17.10', currency:'USD', mxn:null, reason:'missing_rate'},
        buyer:{mxn:300, success_at:'2026-12-01', reason:'authorization_unavailable'},
    });
    assert.equal(listing.amount, 'USD 17.10（换算待更新）');
    assert.equal(buyer.amount, 'MXN 300.00（上次成功价）');
    assert.match(buyer.status, /授权/);
});

test('price sync binds the clicked page, rejects double clicks and ignores obsolete responses', async () => {
    const ui = fixture();
    ui.state.detail = null;
    ui.state.data = {can_edit:true, rows:[{id:2},{id:5}]};
    let release;
    const calls = [], notices = [];
    ui.notification.add = text => notices.push(text);
    ui.rpc = async (method, args) => {
        calls.push([method,args]);
        if (method === 'workbench_prepare_price_sync') return {groups:[[2],[5]], results:[], fx_token:'signed'};
        if (args[0][0] === 2) {
            await new Promise(done => {release = done;});
            throw new Error('timeout');
        }
        return {results:[{case_ids:[5], status:'success', prices:{buyer:{mxn:100}}}]};
    };
    const pending = ui.syncPrices();
    await ui.syncPrices();
    assert.equal(ui.state.priceProgress, '同步价格 0/2 件');
    ui.state.page = 1;
    ui.state.data = {can_edit:true, rows:[{id:5}]};
    release();
    await pending;
    assert.deepEqual(calls, [
        ['workbench_prepare_price_sync',[[2,5]]],
        ['workbench_sync_product_prices',[[2],'signed']],
        ['workbench_sync_product_prices',[[5],'signed']],
    ]);
    assert.match(notices[0], /完成 1 件，部分成功 0 件，失败 1 件/);
    assert.equal(ui.state.data.rows[0].prices, undefined);
    assert.equal(ui.state.priceBusy, false);
});

test('single price sync updates detail and its row, and respects read-only permissions', async () => {
    const ui = fixture(), calls = [], notices = [];
    ui.state.data = {can_edit:false, rows:[{id:7},{id:1}]};
    const prices = {listing:{amount:19, currency:'USD', mxn:360}, buyer:{reason:'unavailable'}};
    ui.notification.add = message => notices.push(message);
    ui.rpc = async (method,args) => {
        calls.push(args);
        return {results:[{case_ids:[1], status:'partial', prices}]};
    };
    await ui.syncPrices();
    assert.equal(calls.length, 0);
    ui.state.data.can_edit = true;
    await ui.syncPrices();
    assert.deepEqual(calls,[[[1]]]);
    assert.equal(ui.state.detail.prices, prices);
    assert.equal(ui.state.data.rows[1].prices, prices);
    assert.equal(ui.state.data.rows[0].prices, undefined);
    assert.match(notices[0], /部分成功 1 件/);
});

test('MXN input uses the server quote and submits only the verified USD amount', async () => {
    const ui = fixture(), calls = [];
    const d = {kind:'promotion', target:'P1', mode:'price', amount:'24', mxn:'', check:{field:'price'}};
    ui.state.tab = 'activity';
    ui.state.activity = {dialog:d};
    ui.rpc = async (method,args) => {
        calls.push([method,args]);
        if (method.endsWith('_submit')) return {state:'reconfirm', enabled:false};
        return {field:'price', enabled:!!args[3], fx:{suggestion:'473.44'},
            offer:args[3] ? {price:'23.32'} : undefined, preflight_version:'verified'};
    };
    await ui.changeActivityPricingMode({target:{value:'mxn'}});
    assert.equal(d.mxn,'473.44');
    assert.equal(d.valid,false);
    d.mxn='460';
    await ui.activityCheck();
    assert.deepEqual(calls[1][1],[1,'P1',{},'460']);
    await ui.activitySubmit();
    assert.deepEqual(calls[2][1],[1,'P1',{price:'23.32'},'verified']);
    assert.equal(d.valid,false);
});

test('title tab distinguishes sourced candidates, facts-only rows and historical titles', () => {
    const ui=fixture();
    const result={max_title_length:60, observations:[{id:'s1',text:'falda mujer'}], visual_facts:[{id:'f1',name:'服装类别',value:'半身裙'}]};
    const row={text:'Falda mujer',fact_refs:['f1'],suggestion_refs:['s1']};
    const info=ui.titleEvidence(result,row);
    assert.equal(info.source,'使用平台联想');
    assert.deepEqual(info.suggestions,['falda mujer']);
    assert.deepEqual(info.facts,['服装类别：半身裙']);
    assert.equal(ui.titleEvidence(result,{...row,suggestion_refs:[]}).source,'仅依据商品事实');
    assert.equal(ui.titleEvidence({}, {text:'旧标题'}).source,'来源未记录');
});
test('title tab reports only the latest current snapshot keyword obstruction', () => {
    const ui=fixture();
    ui.state.detail.tasks=[{id:12,snapshot_id:2,task_type:'research.keywords',result:{status:'empty',reason:'old'}},
        {id:8,snapshot_id:1,task_type:'research.keywords',result:{status:'empty',reason:'缺少品类'}}];
    assert.equal(ui.titleFlowNotice,'缺少品类');
    ui.state.detail.tasks.unshift({id:13,snapshot_id:1,task_type:'research.keywords',state:'running'});
    assert.equal(ui.titleFlowNotice,'');
    ui.state.detail.tasks[0].status_detail={code:'title_flow_blocked',message:'类目查询失败，请重试一键标题优化'};
    assert.match(ui.titleFlowNotice,/类目查询失败/);
});

test('opening a screening batch defaults to its frozen list and applies its own filters', async () => {
    const ui = fixture(), calls = [];
    ui.navigationVersion = 1;
    ui.state = {...ui.state, query:'old product query', screeningShowCases:true, screeningQuery:'stale', screeningDisposition:'created', screeningPage:3};
    ui.rpc = async (method, args) => {
        calls.push([method, args]);
        if (method === 'workbench_overview') return {screening_batch_ids:[79]};
        return {batch_id: args[0]};
    };
    await ui.openBatch(79);
    assert.equal(ui.screeningResult.batch_id, 79);
    assert.equal(ui.state.screeningShowCases, false);
    assert.equal(ui.state.query, '');
    assert.deepEqual(calls.at(-1), ['workbench_screening_results',[79,'','',0]]);
    ui.state.screeningQuery='MLM1';
    ui.state.screeningDisposition='existing';
    await ui.filterScreening();
    assert.deepEqual(calls.at(-1), ['workbench_screening_results',[79,'MLM1','existing',0]]);
    await ui.openBatch(42);
    assert.equal(ui.screeningResult, null);
    assert.equal(calls.at(-1)[0], 'workbench_overview');
});

test('returning to a batch after restoring a product detail reloads its screening results', async () => {
    const ui = fixture(), calls = [];
    ui.navigationVersion = 1;
    Object.assign(ui.state, {section:'cases', batch:79, screeningQuery:'', screeningDisposition:'', screeningPage:0});
    ui.rpc = async (method, args) => {
        calls.push([method, args]);
        return method === 'workbench_overview' ? {screening_batch_ids:[79]} : {batch_id:79};
    };
    await ui.backToList();
    assert.equal(ui.state.detail, null);
    assert.equal(ui.screeningResult.batch_id, 79);
    assert.deepEqual(calls.at(-1), ['workbench_screening_results',[79,'','',0]]);
});

function ordersFixture() {
    const ui = fixture(), calls = [], notices = [];
    Object.assign(ui.state, {
        detail:null, section:'cases', batch:80,
        data:{can_edit:true, rows:[{id:9}]},
        screening:{batch_id:80, shop_id:1584, criteria:{site_id:'MLM'}, rows:[
            {case_id:314, item_id:'MLM2450456013'}, {case_id:315, item_id:'MLM2450456013'},
            {case_id:false, item_id:'MLM2466553305'}]},
    });
    ui.rpc = async (...args) => { calls.push(args); return 2; };
    ui.load = async () => { calls.push('refresh'); };
    ui.notification.add = (...args) => notices.push(args);
    return {ui, calls, notices};
}

test('screening requests seven-day order counts for distinct listings, without daily or stock jobs', async () => {
    const {ui, calls, notices} = ordersFixture();
    await ui.syncListMetrics();
    assert.deepEqual(calls, [['workbench_sync_orders7d', [80, 1584, ['MLM2450456013','MLM2466553305']]], 'refresh']);
    assert.equal(notices[0][1].type, 'success');
    assert.equal(ui.screeningPrice({mxn:0}), '0.00');
    assert.equal(ui.screeningPrice({}), '未同步');
});

test('order sync does not overwrite the page after an API failure or a batch change', async () => {
    const {ui, calls, notices} = ordersFixture();
    ui.rpc = async () => { throw Error('disconnected'); };
    await ui.syncListMetrics();
    assert.equal(notices.pop()[1].type, 'danger');
    ui.rpc = async () => { ui.state.batch++; return 2; };
    await ui.syncListMetrics();
    assert.equal(calls.length, 0);
    assert.equal(notices.length, 0);
    assert.equal(ui.state.metricBusy, false);
});

test('ordinary optimization list still synchronizes daily sales and stock jobs', async () => {
    const {ui, calls} = ordersFixture();
    ui.state.screeningShowCases = true;
    ui.rpc = async (...args) => {
        calls.push(args);
        return {failed:0,jobs:[{ids:[9],source:'stock'},{ids:[9],source:'orders',day:'2026-12-24'}]};
    };
    await ui.syncListMetrics();
    assert.deepEqual(calls, [
        ['workbench_prepare_metric_sync', [[9]]],
        ['workbench_sync_list_metric', [[9], 'stock', null]],
        ['workbench_sync_list_metric', [[9], 'orders', '2026-12-24']],
        'refresh',
    ]);
});

test('title publish requires a ready preview, explicit confirmation and matching context', async () => {
    for (const status of ['ready', 'already_current', 'blocked', 'conflict']) {
        const ui = fixture(), calls = [];
        ui.load = async () => {};
        ui.rpc = async (method, args) => {
            calls.push([method, args]);
            return {status, preview_digest: 'live'};
        };
        await ui.previewTitlePublish({id: 9, digest: 'saved'});
        await ui.startTitlePublish();
        assert.deepEqual(calls, [['workbench_title_publish_preview', [1, 9, 'saved']]]);
        ui.state.titlePublishConfirmed = true;
        ui.state.detail.revision++;
        await ui.startTitlePublish();
        assert.equal(calls.length, 1);
        ui.state.detail.revision--;
        await ui.startTitlePublish();
        if (status === 'ready') assert.deepEqual(calls[1], ['workbench_title_publish_start', [1, 9, 'saved', 'live']]);
        else assert.equal(calls.length, 1);
    }
});
test('title reconciliation only requests a readback for the selected publication', async () => {
    const ui = fixture(), calls = [];
    ui.load = async () => {};
    ui.rpc = async (...args) => { calls.push(args); return {state:'published'}; };
    await ui.reconcileTitlePublication({id: 42});
    assert.deepEqual(calls, [['workbench_title_publish_reconcile', [1, 42]]]);
});

test('recording an already matching title uses its preview digest and never requests a dispatch', async () => {
    const ui = fixture(), calls = [];
    ui.load = async () => {};
    ui.rpc = async (...args) => {
        calls.push(args);
        return {status:'already_current', preview_digest:'matched'};
    };
    await ui.previewTitlePublish({id:11, digest:'confirmed'});
    await ui.recordMatchingTitle();
    assert.deepEqual(calls[1], ['workbench_title_publish_start',[1,11,'confirmed','matched']]);
    assert.equal(calls.length, 2);
});

test('collection and gallery lists reuse loaded context and skip unrelated product overview', async () => {
    const ui = fixture(), calls = [];
    const data = {company:'A',can_edit:true,rows:[]};
    Object.assign(ui.state, {detail:null, data, section:'collections'});
    ui.state.libraryMain.page=1;
    ui.rpc = async (method, args) => {
        calls.push(method);
        if (method === 'workbench_collections') return [{id:123}];
        if (method === 'workbench_library') return {rows:[{id:456}],total:21,limit:20,offset:20};
        return data;
    };
    await ui.load();
    assert.deepEqual(ui.state.collections, [{id:123}]);
    ui.state.section = 'library';
    await ui.load();
    assert.deepEqual(ui.state.libraryMain.rows, [{id:456}]);
    assert.equal(ui.state.data, data);
    assert.deepEqual(calls, ['workbench_collections', 'workbench_library']);
    ui.state.data = null;
    await ui.load();
    assert.equal(ui.state.data, data);
    assert.deepEqual(calls.slice(2), ['workbench_overview', 'workbench_library']);
});

test('restored gallery requests its page without waiting for the initial overview', async () => {
    const ui = fixture(), calls = [];
    Object.assign(ui.state, {detail:null, data:null, section:'library'});
    let finish;
    ui.rpc = (method) => {
        calls.push(method);
        if (method === 'workbench_overview') return new Promise(resolve => {finish = resolve;});
        return Promise.resolve({rows:[], total:0, limit:20, offset:0});
    };
    const loaded = ui.load();
    const requested = calls.slice();
    finish({company:'A'});
    await loaded;
    assert.deepEqual(requested, ['workbench_overview','workbench_library']);
});

function garmentView() {
    const ui = fixture();
    ui.navigationVersion = 1;
    Object.assign(ui.state, {section:'garments', detail:null, data:{company_id:1}, garments:ui.newGarments()});
    Object.assign(ui.state.garments, {enabled:true, can_edit:true});
    return ui;
}
const garmentPage = (id, page=0) => ({rows:[{id}], page, total:42, limit:20});
const garmentDetail = (id, version_id=1) => ({id, version_id, color_name:'蓝', lines:[], uploads:[]});
test('garment jobs track an older active row until it leaves the history window', async () => {
    const ui = garmentView(), g = ui.state.garments;
    const history = Array.from({length:50}, (_,i) => ({id:51-i,state:'done'}));
    g.jobs = [...history,{id:1,state:'waiting_cos'}];
    assert.equal(ui.garmentPolling,true);
    ui.rpc = async () => history;
    assert.equal(await ui.loadGarmentJobs(),true);
    assert.equal(ui.garmentPolling,false);
    assert.equal(ui.garmentStatus('superseded'),'已被新批次替代');
    for (const state of ['done','cancelled','superseded']) assert.equal(ui.canCancelGarmentJob(state),false);
    for (const state of ['queued','running','waiting','waiting_cos','failed']) assert.equal(ui.canCancelGarmentJob(state),true);
});
test('garments skip overview and ignore stale replies', async () => {
    const view = garmentView(), calls = [];
    let finish;
    view.rpc = async (method, args) => {
        calls.push(method);
        if (method === 'workbench_garment_jobs') return [];
        if (method === 'workbench_garments' && args[1] === 1) return garmentPage(22,1);
        return new Promise(resolve => {finish = resolve;});
    };
    const first = view.load();
    assert.equal(calls.includes("workbench_overview"), false);
    assert.deepEqual(calls.sort(), ['workbench_garment_jobs','workbench_garments']);
    await view.loadGarments(1,{query:'new'},'page');
    finish(garmentPage(11));
    await first;
    assert.equal(view.state.garments.page.rows[0].id, 22);
    assert.equal(view.state.garments.page.applied.query,'new');
    const oldCompany = view.loadGarments(0,{},'page');
    view.state.data.company_id = 2;
    finish(garmentPage(33));
    await oldCompany;
    assert.equal(view.state.garments.page.rows[0].id,22);
    const oldSection = view.loadGarments(0,{},'page');
    view.back();
    finish(garmentPage(44));
    await oldSection;
    assert.equal(view.state.garments.page.rows[0].id,22);
});
test('picker and page have independent records, filters and detail requests', async () => {
    const ui = garmentView(), g = ui.state.garments;
    let finish;
    ui.rpc = async (method, [arg, page]) => {
        if (method === 'workbench_garments') return garmentPage(10 + page,page);
        return arg === 33 ? garmentDetail(arg) : new Promise(resolve => {finish = resolve;});
    };
    await ui.loadGarments(1,{query:'a'},'page');
    await ui.loadGarments(2,{query:'b'},'picker');
    const stale = ui.openGarment(11,'picker');
    await ui.openGarment(33,'picker');
    finish(garmentDetail(11));
    await stale;
    assert.equal(g.picker.detail.id,33);
    assert.equal(g.page.detail,null);
    assert.equal(g.page.page,1);
    assert.equal(g.picker.page,2);
    await ui.filterGarments('picker',true);
    assert.equal(g.picker.page,0);
    assert.equal(g.picker.applied.query,'');
    assert.equal(g.page.applied.query,'a');
});
test('manual file failure preserves siblings', async () => {
    const ui = garmentView(), calls = [], detail = garmentDetail(7);
    ui.readGarmentFile = async file => file.name;
    ui.rpc = async (method, args) => {
        if (method === 'workbench_garment_detail') return structuredClone(detail);
        if (method === 'workbench_garments') return garmentPage(7);
        if (method === 'workbench_garment_jobs') return [];
        assert.equal(method,'workbench_garment_upload');
        calls.push(args);
        if (args[3] === '2') throw Error('损坏的图片');
        if (args[3] === '3' && args[1] === 1) {
            detail.version_id = 2;
            throw {data:{message:'公司图库版本已变化，请刷新后重试'}};
        }
        const row = {id:Number(args[3]), state:'waiting_cos'};
        detail.uploads.push(row);
        return row;
    };
    await ui.openGarment(7);
    await ui.uploadGarments(['1','2','3'].map(name => ({name,type:'image/png'})));
    const states = ui.state.garments.files.map(row => row.state);
    assert.deepEqual(states, ["waiting_cos", "failed", "waiting_cos"]);
    assert.deepEqual(calls.map(c => [c[1],c[3]]),[[1,'1'],[1,'2'],[1,'3'],[2,'3']]);
    assert.equal(calls[2][2],calls[3][2]);
    assert.equal(ui.garmentPolling,true);
    ui.back(); ui.state.section = 'library';
    assert.equal(ui.garmentPolling,false);
});
test('empty garment can be replenished', async t => {
    const ui = garmentView(), g = ui.state.garments, calls = [];
    let detail = {...garmentDetail(7),lines:[{id:12},{id:14}]};
    ui.rpc = async (method,args) => {
        if (method === 'workbench_garment_detail') return detail;
        if (method === 'workbench_garments') return garmentPage(7);
        if (method === 'workbench_garment_jobs') return [];
        calls.push([method,args]);
        if (method === 'workbench_garment_remove') { detail = garmentDetail(7,2); return 2; }
        return {id:34,state:'waiting_cos'};
    };
    await ui.openGarment(7);
    let ok = false;
    t.mock.method(ui,'confirmGarmentRemoval',count => {assert.equal(count,2);return ok;});
    await ui.removeGarments([12,14]);
    assert.deepEqual(calls,[]);
    ok = true;
    await ui.removeGarments([12,14]);
    assert.deepEqual(calls,[['workbench_garment_remove',[7,1,[12,14]]]]);
    assert.deepEqual(g.page.detail.lines,[]);
    ui.readGarmentFile = async () => 'data';
    await ui.uploadGarments([{name:'blue',type:'image/webp'}]);
    assert.deepEqual(calls[1][1].slice(0,2),[7,2]);
    g.can_edit = false;
    await ui.uploadGarments([{name:'red',type:'image/webp'}]);
    await ui.removeGarments([12,14]);
    await ui.garmentAction(7,'retry');
    assert.equal(calls.length,2);
});
test('inline garment form submits a link once and clears it only on success', async () => {
    const ui = garmentView(), g = ui.state.garments, calls = [];
    ui.refreshGarments = async () => {};
    ui.rpc = async (method,args) => {
        calls.push([method,args]);
        if (calls.length === 1) throw Error('connection');
    };
    const url = 'https://us.shein.com/Test-p-419690883.html';
    g.draft.url = url;
    await ui.submitGarmentLink();
    assert.equal(g.draft.url,url);
    await ui.submitGarmentLink();
    await ui.submitGarmentLink();
    assert.equal(g.draft.url,'');
    assert.equal(calls.length,2);
    assert.deepEqual(calls[0],['workbench_garment_collect',[url,calls[0][1][1]]]);
    assert.deepEqual(calls[1],calls[0]);
    g.draft.url = url;
    await ui.submitGarmentLink();
    assert.equal(calls.length,3);
    assert.notEqual(calls[2][1][1],calls[0][1][1]);
});

test('garment submission starts directly and reuses key after transport errors', async () => {
    const ui = garmentView(), g = ui.state.garments, calls = [];
    ui.rpc = async (method,args) => {
        if (method === 'workbench_garment_collect') {
            calls.push(args);
            if(calls.length === 1) throw Error('connection');
        }
        if (method === 'workbench_garments') return garmentPage(7);
        if (method === 'workbench_garment_jobs') return [{id:10,state:'queued'}];
    };
    ui.garmentLinkForm({id:7,version_id:2,url:'https://www.temu.com/goods.html?goods_id=7&spec_id=8'});
    const url = g.link.url;
    await ui.submitGarmentLink();
    await ui.submitGarmentLink();
    assert.deepEqual(calls[0],[url,calls[0][1],7,2]);
    assert.deepEqual(calls[1],calls[0]);
    assert.equal(ui.garmentPolling,true);
    g.jobs = [{state:'done'}];
    assert.equal(ui.garmentPolling,false);
});

test('restored garments check the switch, unavailable companies return to cases', async () => {
    const ui = garmentView(), calls = [];
    ui.state.data = null;
    ui.rpc = async method => {
        calls.push(method);
        if (method === 'workbench_garment_capabilities') return {enabled:false,can_edit:false};
        if (method === 'workbench_overview') return {company:'A'};
        assert.fail(method);
    };
    await ui.startWorkbench({section:'garments'});
    assert.equal(ui.state.section,'cases');
    assert.deepEqual(calls,['workbench_garment_capabilities','workbench_overview']);
});
test('last garment job completion refreshes an old snapshot using the applied filter and page', async () => {
    const ui = garmentView(), g = ui.state.garments, calls = [];
    let finish;
    g.jobs = [{id:8,state:'waiting_cos'}];
    ui.rpc = async (method,args) => {
        if (method === 'workbench_garment_jobs') return [{id:8,state:'done'}];
        calls.push(args);
        if (calls.length === 1) return new Promise(resolve => {finish=resolve;});
        return garmentPage(22,1);
    };
    const applying = ui.loadGarments(1,{query:'new'});
    await ui.pollGarments();
    assert.equal(calls.length,1);
    assert.equal(ui.garmentPolling,false);
    g.page.filters.query = 'unsubmitted';
    finish(garmentPage(11,1));
    await applying;
    assert.equal(g.page.rows[0].id,22);
    assert.deepEqual(calls,[[{query:'new'},1],[{query:'new'},1]]);
});
test('garment polling isolates missing, forbidden and transient records after dialogs close', async () => {
    const ui = garmentView(), g = ui.state.garments, reads = [], notices = [];
    ui.notification.add = msg => notices.push(msg);
    g.pending = [1,2,3,4];
    ui.rpc = async (method,[id]) => {
        if (method === 'workbench_garment_jobs') return [];
        if (method === 'workbench_garments') return garmentPage(42);
        reads.push(id);
        if (id === 1) throw {data:{name:'odoo.exceptions.AccessError',message:'forbidden'}};
        if (id === 2) throw {data:{name:'odoo.exceptions.ValidationError',message:'公司图库记录不存在'}};
        if (id === 3 && reads.length < 4) throw Error('timeout');
        return garmentDetail(id);
    };
    await ui.pollGarments();
    assert.deepEqual(reads,[1,2,3,4]);
    assert.deepEqual(g.pending,[3]);
    assert.equal(g.page.rows[0].id,42);
    assert.equal(ui.garmentPolling,true);
    const count = notices.length;
    await ui.pollGarments();
    assert.deepEqual(reads,[1,2,3,4,3]);
    assert.equal(ui.garmentPolling,false);
    assert.equal(notices.length,count);
});
test('company gallery reports a failed detail read without keeping a loading dialog', async () => {
    const ui = garmentView();
    ui.rpc = async () => {throw Error('access');};
    await ui.openGarment(9);
    assert.equal(ui.state.modal,'');
});

test('manual retry reuses the uncertain upload key without repeating accepted files', async () => {
    const ui = garmentView(), sent = [];
    ui.readGarmentFile = async file => file.name;
    ui.rpc = async (method,args) => {
        if (method === 'workbench_garment_detail') return garmentDetail(7);
        if (method === 'workbench_garments') return garmentPage(7);
        if (method === 'workbench_garment_jobs') return [];
        assert.equal(method,'workbench_garment_upload');
        sent.push(args);
        if (sent.length === 1) throw Error('timeout');
        return {id:sent.length,state:'done'};
    };
    await ui.openGarment(7);
    await ui.uploadGarments(['a','b'].map(name=>({name,type:'image/png'})));
    const failed = ui.state.garments.files[0];
    await ui.uploadGarments([],failed);
    assert.equal(failed.state,'done');
    assert.deepEqual(sent.map(row=>row[3]),['a','b','a']);
    assert.deepEqual(sent[0],sent[2]);
    assert.notEqual(sent[1][2],sent[0][2]);
});

async function mixedView(originals=[16,12]) {
    const ui = garmentView();
    ui.state.section = 'cases';
    ui.state.detail = {id:3, revision:4, snapshot:{id:7, source_images:originals.map(artifact_id => ({artifact_id}))}};
    ui.rpc = async (method,[id]) => {
        if (method === 'workbench_library') return {rows:[{id:5}],total:1,offset:0,limit:20};
        if (method === 'workbench_garments') return garmentPage(6);
        if (method === 'workbench_garment_detail') return {...garmentDetail(id,9),
            lines:Array.from({length:10},(_,i)=>({id:id*10+i}))};
        if (method === 'workbench_garment_preview') return {
            blockers:id.indices.length && (id.garment || id.snapshot_ids.length) ? [] : ['请选择图片'],
            task_count:id.indices.length, anchor_ref:id.anchor_ref, max_per_target:9,
        };
        throw Error(method);
    };
    await ui.selectLibrary();
    await ui.chooseLibrary(ui.state.libraryPicker.rows[0]);
    await ui.toggleLibrary(3);
    return ui;
}
test('switch and cancel retain confirmed selection', async () => {
    const ui = await mixedView();
    await ui.selectOriginals([16]);
    await ui.openGarmentPicker();
    await ui.openGarment(6,'picker');
    ui.toggleGarmentLine('picker',64);
    ui.toggleGarmentLine('picker',60);
    await ui.confirmGarmentPicker();
    const confirmed = structuredClone(ui.buildGarmentSelection());
    assert.deepEqual(confirmed,{case_id:3, snapshot_id:7, expected_revision:4, indices:[3], library_id:5,
        snapshot_ids:[16], garment:{id:6, version_id:9, line_ids:[60,64]}, anchor_ref:null});
    await ui.openGarmentPicker();
    let prompts = 0;
    ui.confirmGarmentSwitch = () => ++prompts > 1;
    await ui.openGarment(8,'picker');
    assert.deepEqual(ui.state.garments.picker.selected,[60,64]);
    await ui.openGarment(8,'picker');
    assert.deepEqual(ui.state.garments.picker.selected,[]);
    ui.toggleGarmentLine('picker',80);
    ui.modalKeydown({key:'Escape'});
    assert.equal(ui.state.modal,'library-select');
    assert.deepEqual(ui.buildGarmentSelection(),confirmed);
    await ui.openGarmentPicker();
    await ui.openGarment(8,'picker');
    ui.toggleGarmentLine('picker',80);
    await ui.confirmGarmentPicker();
    assert.deepEqual(ui.buildGarmentSelection(),{...confirmed,garment:{id:8,version_id:9,line_ids:[80]}});
});
test('empty selection stays empty', async () => {
    for (const originals of [[],[1,2]]) {
        const ui = await mixedView(originals);
        assert.deepEqual(ui.buildGarmentSelection().snapshot_ids,originals);
        await ui.selectOriginals([]);
        assert.ok(ui.garmentBlockers.length);
        await ui.openGarmentPicker();
        await ui.openGarment(6,'picker');
        ui.toggleGarmentLine('picker',60);
        await ui.confirmGarmentPicker();
        const companyOnly = ui.buildGarmentSelection();
        assert.deepEqual(companyOnly.snapshot_ids,[]);
        assert.deepEqual(companyOnly.garment.line_ids,[60]);
        assert.deepEqual(ui.garmentBlockers,[]);
    }
});
test('late previews and picker reads cannot cross product, snapshot, company or modal boundaries', async () => {
    for (const change of [s=>s.detail.id++,s=>s.detail.snapshot.id++,s=>s.data.company_id++,s=>s.modal='']) {
        const ui = await mixedView();
        let finish;
        ui.rpc = () => new Promise(resolve => {finish=resolve;});
        const pending = ui.toggleLibrary(0);
        change(ui.state);
        finish({task_count:99,blockers:[]});
        await pending;
        assert.notEqual(ui.state.garments.mix.preview?.task_count,99);
        assert.ok(ui.garmentBlockers.length);
    }
    const ui = await mixedView();
    await ui.openGarmentPicker();
    let finish;
    ui.rpc = () => new Promise(resolve => {finish=resolve;});
    const pending = ui.openGarment(8,'picker');
    ui.cancelGarmentPicker();
    finish(garmentDetail(8));
    await pending;
    assert.equal(ui.state.garments.picker.detail,null);
    assert.equal(ui.buildGarmentSelection().garment,null);
});
test('double click keeps request key and edits invalidate it', async () => {
    const ui = await mixedView(), sent = [];
    await ui.openGarmentPicker();
    await ui.openGarment(6,'picker');
    for (let i=60;i<70;i++) ui.toggleGarmentLine('picker',i);
    await ui.confirmGarmentPicker();
    for (const index of [0,2,1]) await ui.toggleLibrary(index);
    assert.equal(ui.state.garments.mix.preview.task_count,4);
    const read = ui.rpc;
    ui.rpc = async (method,args) => {
        if (method === 'workbench_garment_generate') {
            sent.push(args);
            throw Error('network unavailable');
        }
        return read(method,args);
    };
    await Promise.all([ui.submitGarmentGeneration(),ui.submitGarmentGeneration()]);
    assert.equal(sent.length,1);
    await ui.submitGarmentGeneration();
    assert.equal(sent.length,2);
    assert.match(sent[0][1],/^[0-9a-f-]{36}$/);
    assert.deepEqual(sent[1],sent[0]);
    assert.deepEqual(sent[0][0].indices,[3,0,2,1]);
    assert.equal(sent[0][0].garment.line_ids.length,10);
    await ui.selectOriginals([12]);
    await ui.submitGarmentGeneration();
    assert.equal(sent.length,3);
    assert.notEqual(sent[2][1],sent[0][1]);
});
test('stale version and unconfirmed colors block generation', async () => {
    const ui = await mixedView(), writes = [];
    ui.rpc = async (method,[selection]) => {
        if (method !== 'workbench_garment_preview') return writes.push(method);
        if (!selection.snapshot_ids.length) throw {data:{message:'公司图库版本已变化'}};
        return {needs_anchor:true, target_color:'black', anchor_ref:selection.anchor_ref,
            blockers:selection.anchor_ref ? [] : ['请确认同色图']};
    };
    await ui.previewGarmentSelection();
    assert.deepEqual(ui.garmentBlockers,['请确认同色图']);
    await ui.submitGarmentGeneration();
    await ui.setGarmentAnchor('snapshot:16');
    assert.deepEqual(ui.garmentBlockers,[]);
    await ui.selectOriginals([]);
    assert.deepEqual(ui.garmentBlockers,['公司图库版本已变化']);
    assert.equal(ui.buildGarmentSelection().anchor_ref,null);
    await ui.submitGarmentGeneration();
    assert.deepEqual(writes,[]);
});
test('cancelled picker leaves an earlier pending preview unable to replace the fresh preview', async () => {
    const ui = await mixedView();
    const read = ui.rpc;
    let finish;
    ui.rpc = (method,args) => method === 'workbench_garment_preview'
        ? new Promise(resolve => {finish=resolve;}) : read(method,args);
    const pending = ui.toggleLibrary(2);
    ui.rpc = read;
    await ui.openGarmentPicker();
    await ui.cancelGarmentPicker();
    finish({task_count:1,blockers:[]});
    await pending;
    assert.equal(ui.state.garments.mix.preview.task_count,2);
});
test('a version changed while opening a confirmed record clears only the draft and allows reselecting', async () => {
    const ui = await mixedView();
    await ui.openGarmentPicker();
    await ui.openGarment(6,'picker');
    ui.toggleGarmentLine('picker',60);
    await ui.confirmGarmentPicker();
    const read = ui.rpc;
    ui.rpc = (method,args) => method === 'workbench_garment_detail'
        ? {...garmentDetail(6,11),lines:[{id:90}]} : read(method,args);
    await ui.openGarmentPicker();
    assert.equal(ui.state.garments.picker.changed,true);
    assert.deepEqual(ui.state.garments.picker.selected,[]);
    assert.deepEqual(ui.buildGarmentSelection().garment.line_ids,[60]);
    ui.toggleGarmentLine('picker',90);
    await ui.confirmGarmentPicker();
    assert.deepEqual(ui.buildGarmentSelection().garment,{id:6,version_id:11,line_ids:[90]});
    assert.deepEqual(ui.garmentBlockers,[]);
});
test('confirmed company images can be removed when their source record is no longer available', async () => {
    const ui = await mixedView();
    await ui.openGarmentPicker();
    await ui.openGarment(6,'picker');
    ui.toggleGarmentLine('picker',64);
    await ui.confirmGarmentPicker();
    await ui.setGarmentAnchor('garment:64');
    await ui.clearCompanyImages();
    const selection = ui.buildGarmentSelection();
    assert.equal(selection.garment,null);
    assert.equal(selection.anchor_ref,null);
    assert.deepEqual(selection.snapshot_ids,[16,12]);
});
test('a second record cannot replace the first while its confirmed details are loading without warning', async () => {
    const ui = await mixedView();
    await ui.openGarmentPicker();
    await ui.openGarment(6,'picker');
    ui.toggleGarmentLine('picker',64);
    await ui.confirmGarmentPicker();
    let finish;
    const read = ui.rpc;
    ui.rpc = (method,args) => method === 'workbench_garment_detail' && args[0] === 6
        ? new Promise(resolve => {finish=resolve;}) : read(method,args);
    const opening = ui.openGarmentPicker();
    ui.confirmGarmentSwitch = () => false;
    await ui.openGarment(8,'picker');
    finish(await read('workbench_garment_detail',[6]));
    await opening;
    assert.equal(ui.state.garments.picker.detail.id,6);
    assert.deepEqual(ui.state.garments.picker.selected,[64]);
});

for (const operation of ['select all originals', 'confirm unchanged company images']) {
    test(operation + ' preserves the color anchor and retry key after an unknown result', async () => {
        const ui = await mixedView(), sent = [];
        await ui.openGarmentPicker();
        await ui.openGarment(6,'picker');
        ui.toggleGarmentLine('picker',64);
        await ui.confirmGarmentPicker();
        await ui.setGarmentAnchor('snapshot:16');
        const read = ui.rpc;
        ui.rpc = async (method,args) => {
            if (method !== 'workbench_garment_generate') return read(method,args);
            sent.push(args);
            throw Error('network unavailable');
        };
        await ui.submitGarmentGeneration();
        if (operation === 'select all originals') await ui.selectOriginals([16,12]);
        else {
            await ui.openGarmentPicker();
            await ui.confirmGarmentPicker();
        }
        assert.equal(ui.buildGarmentSelection().anchor_ref,'snapshot:16');
        assert.equal(ui.state.garments.mix.preview.anchor_ref,'snapshot:16');
        await ui.submitGarmentGeneration();
        assert.equal(sent.length,2);
        assert.deepEqual(sent[1],sent[0]);
    });
}
test('cancel after discovering a new company version retains choices but blocks stale submission', async () => {
    const ui = await mixedView(), writes = [];
    await ui.openGarmentPicker();
    await ui.openGarment(6,'picker');
    ui.toggleGarmentLine('picker',64);
    await ui.confirmGarmentPicker();
    await ui.setGarmentAnchor('garment:64');
    const confirmed = structuredClone(ui.buildGarmentSelection());
    const read = ui.rpc;
    ui.rpc = (method,args) => {
        if (method === 'workbench_garment_detail') return {...garmentDetail(6,11), lines:[{id:90}]};
        if (method === 'workbench_garment_generate') return writes.push(args);
        return read(method,args);
    };
    await ui.openGarmentPicker();
    await ui.cancelGarmentPicker();
    assert.deepEqual(ui.buildGarmentSelection(),confirmed);
    assert.match(ui.garmentBlockers.join(''),/版本已变化/);
    await ui.previewGarmentSelection();
    await ui.toggleLibrary(0);
    await ui.submitGarmentGeneration();
    assert.deepEqual(writes,[]);
    assert.match(ui.garmentBlockers.join(''),/版本已变化/);
    await ui.clearCompanyImages();
    assert.deepEqual(ui.garmentBlockers,[]);
});

test('link list recovers without erasing a submit error or discarding loaded jobs', async () => {
    const ui = fixture();
    Object.assign(ui.state,{section:'detailLinks', detail:null, detailLinkJobs:[{id:23}], error:'提交失败'});
    ui.rpc = async () => { throw Error('Connection lost'); };
    await ui.refreshDetailLinkJobs();
    assert.match(ui.state.detailLinkError, /自动重试/);
    assert.equal(ui.state.detailLinkJobs[0].id,23);
    ui.rpc = async () => [{id:24}];
    await ui.refreshDetailLinkJobs();
    assert.equal(ui.state.detailLinkError,'');
    assert.equal(ui.state.error,'提交失败');
    assert.equal(ui.state.detailLinkJobs[0].id,24);
});

test('late link poll failure cannot overwrite a newer result or another section', async () => {
    const ui = fixture();
    Object.assign(ui.state,{section:'detailLinks', detail:null, detailLinkError:''});
    let reject;
    ui.rpc = () => new Promise((resolve, fail) => { reject = fail; });
    const poll = ui.refreshDetailLinkJobs();
    const late = reject;
    const other = ui.refreshDetailLinkJobs();
    ui.rpc = async () => [{id:24}];
    await ui.refreshDetailLinkJobs();
    late(Error('stale')); reject(Error('stale'));
    await Promise.all([poll,other]);
    assert.equal(ui.state.detailLinkError,'');
    ui.rpc = async () => { ui.state.section='library'; throw Error('left'); };
    await ui.refreshDetailLinkJobs();
    assert.equal(ui.state.detailLinkError,'');
    assert.equal(ui.state.detailLinkJobs[0].id,24);
});

test('successful link submission stays successful when its list read fails', async () => {
    const ui = fixture(), calls = [];
    Object.assign(ui.state,{section:'detailLinks',detail:null, detailLinkUrl:'https://www.temu.com/dress-g-98.html'});
    ui.rpc = async method => {
        calls.push(method);
        if (method === 'workbench_detail_link_jobs') throw Error('offline');
    };
    await ui.submitDetailLink();
    assert.equal(ui.state.error,'');
    assert.equal(ui.state.detailLinkUrl,'');
    assert.match(ui.state.detailLinkError, /自动重试/);
    assert.deepEqual(calls,['workbench_detail_link_submit','workbench_detail_link_jobs']);
});

test('chart correction keeps original dual sizes and only selected columns without a model', async () => {
    const ui = fixture();
    ui.navigationVersion = 1;
    const task = {id:801, snapshot_id:1, state:'skipped', status_detail:{
        code:'size_chart_review_required', evidence:{size_chart_draft:{issue:'no_complete_columns',values:null}}}};
    ui.openSizeChart(task);
    const chart = ui.state.sizeChart;
    chart.reference = '10';
    chart.unit = 'cm';
    for (const key of ['bust','waist','skirt_length']) ui.toggleChartField(key);
    chart.rows = 'S (CH) 98 85 90\nM (M) 102 - 91';
    ui.perform = fn => fn();
    ui.contextMatches = () => true;
    let sent;
    ui.rpc = async (method, args) => { sent = args[2]; return {}; };
    await ui.previewSizeChart();
    assert.deepEqual(sent, {reference_id:'10', model_id:null, unit:'cm', sizes:['S (CH)','M (M)'],
        measurements:{bust:['98','102'],waist:['85',null],skirt_length:['90','91']}});
    assert.equal(ui.sizeChartAvailable({...task,status_detail:{code:'size_chart_omitted'}}), false);
});

test('garment video previews resolve on demand and stale responses cannot switch versions', async () => {
    const ui = garmentView(), list = ui.state.garments.page;
    list.detail = {...garmentDetail(8), videos:[{id:4},{id:2}]};
    ui.state.modal = 'garment-detail';
    const calls = [];
    let finish;
    ui.rpc = async (method,args) => {
        calls.push([method,args]);
        if (calls.length === 1) return new Promise(resolve => {finish = resolve;});
        return {url:'https://cdn.test/' + calls.length};
    };
    const pending = ui.openGarmentVideo(4);
    await ui.openGarmentVideo(2);
    finish({url:'https://cdn.test/old'});
    await pending;
    assert.equal(list.video.url,'https://cdn.test/2');
    await ui.openGarmentVideo(2);
    assert.equal(list.video.url,'https://cdn.test/3');
    assert.deepEqual(calls,[4,2,2].map(id => ['workbench_garment_video',[8,id,false]]));
    ui.closeWorkbenchDialog();
    assert.equal(list.video,null);
});

test('garment video download resolves the clicked delivery with attachment disposition', async () => {
    const ui = garmentView(), list = ui.state.garments.page;
    list.detail = {...garmentDetail(8), videos:[{id:2}]};
    ui.state.modal = 'garment-detail';
    const original = globalThis.document;
    let downloaded;
    globalThis.document = {createElement:() => ({click() {downloaded = this.href;}})};
    try {
        ui.rpc = async (method,args) => {
            assert.equal(method,'workbench_garment_video');
            assert.deepEqual(args,[8,2,true]);
            return {url:'https://cdn.test/signed'};
        };
        await ui.openGarmentVideo(2,true);
        assert.equal(downloaded,'https://cdn.test/signed');
    } finally { globalThis.document = original; }
});

test('token management preserves shop ID, separates checks from sync and drops late responses', async () => {
    const ui=fixture(), calls=[];
    ui.state.section='tokens';
    ui.state.detail=null;
    ui.state.data={can_manage_tokens:true};
    ui.state.tokenRows=[];
    ui.orm={call: async (...args) => {
        calls.push(args);
        return [{id:1584, enabled:true, status:'healthy', comparison:'matched'}];
    }};
    await ui.tokenAction('check');
    await ui.tokenAction('sync',1584);
    assert.deepEqual(calls,[
        ['meli.independent.store','token_dashboard',['check']],
        ['meli.independent.store','token_dashboard',['sync',1584]],
    ]);
    assert.equal(ui.state.tokenRows[0].id,1584);
    assert.equal(workbenchHelpers.workbenchLocation({section:'tokens',caseId:7}).caseId,null);
    assert.equal(workbenchHelpers.workbenchLocation({section:'tokens'}).section,'tokens');
    assert.match(ui.tokenTime('2026-12-17 12:30:10'), /20:30:10/);
    ui.state.tokenRows=[];
    const pending=ui.tokenAction('sync');
    ui.state.section='library';
    await pending;
    assert.deepEqual(ui.state.tokenRows,[]);
});

test('non-manager restoring authorization page cannot call token dashboard', async () => {
    const ui=fixture();
    ui.state.section='tokens';
    ui.state.detail=null;
    ui.rpc=async()=>({can_manage_tokens:false});
    ui.orm={call:()=>assert.fail('restricted dashboard')};
    await ui.load();
    assert.equal(ui.state.section,'cases');
    assert.deepEqual(ui.state.tokenRows,[]);
});

test('switch_drops_late_response', async () => {
    const ui=fixture();
    ui.navigationVersion=0;
    ui.state.scope={enabled:true,stores:[{id:1},{id:2}]};
    Object.assign(ui.state,{selection:1,section:'cases',data:{old:true},batch:80});
    ui.setStoreKeys=()=>{};
    ui.saveWorkbenchLocation=()=>{};
    let finish;
    ui.rpc=async method=>method==='workbench_detail' ? new Promise(resolve=>finish=resolve) : {shop:2};
    const old=ui.open(4);
    const next=ui.switchStore(2,()=>{});
    assert.equal(ui.state.detail,null);
    finish({id:4});
    await Promise.all([next,old]);
    assert.deepEqual(ui.state.data,{shop:2});
    assert.equal(ui.state.detail,null);
    assert.equal(ui.state.batch,'');
});
test('dirty_form_cancels_switch', async()=>{
    const ui=fixture();
    ui.state.modal='variant-create';
    ui.state.scope={stores:[{id:2}]};
    ui.confirmDiscard=()=>false;
    assert.equal(await ui.switchStore(2,()=>assert.fail()),false);
});
test('same_user_two_companies and non_workbench_keeps_products_redirect',async()=>{
    const src=await readFile(new URL('../addons/meli_accounts/static/src/store_switcher.js',import.meta.url),'utf8');
    const start=new Function('user','browser','session','reactive',src.slice(src.indexOf('export const'),src.indexOf('registry.category')).replace('export const','const')+'; return storeSelectionService.start;');
    const map=new Map(),storage={getItem:k=>map.get(k),setItem:(k,v)=>map.set(k,v),removeItem:k=>map.delete(k)};
    let url;
    const user={activeCompany:{id:1},userId:5,hasGroup:async()=>true,updateContext(){}};
    const init=()=>start(user,{localStorage:storage,sessionStorage:storage,location:{assign:v=>url=v}},{db:'test'},v=>v)({}, {orm:{searchRead:async()=>[{id:1},{id:2}]}});
    const a=await init();
    await a.select(2);
    assert.equal(url,'/odoo/meli-store-products');
    user.activeCompany.id=2;
    assert.notEqual((await init()).selection,2);
    user.hasGroup=async()=>false;
    user.checkAccessRight=async()=>true;
    const reader=await init();
    reader.registerWorkbenchSwitch((id,commit)=>commit());
    await reader.select(2);
    assert.equal(reader.selection,2);
});

async function bulkPanel() {
    const src=(await readFile(new URL('../addons/meli_optimization/static/src/screening_run.js',import.meta.url),'utf8')).replace(/^import .*;$/gm,'');
    const mod=await import('data:text/javascript,'+encodeURIComponent('class Component {}\n'+src));
    const panel=Object.create(mod.ScreeningRunPanel.prototype);
    panel.props={stores:[{id:2,available:true},{id:3,available:false}],currentShopId:1,onActivity(){}};
    panel.state={ids:[],run:{state:'preview'}};
    return panel;
}
test('bulk_select_does_not_switch_header',async()=>{
    const panel=await bulkPanel();
    panel.selectAll();
    assert.deepEqual(panel.state.ids,[2]);
    assert.equal(panel.props.currentShopId,1);
    assert.equal(panel.state.run,null);
});
test('failed_is_not_zero',async()=>{
    const panel=await bulkPanel();
    assert.equal(panel.count({counts:null},'matched'),'—');
    assert.equal(panel.count({counts:{matched:0}},'matched'),0);
});
test('all_existing_opens_results',async()=>{
    const ui=fixture();
    ui.state.selection=2;
    ui.state.data={screening_batch_ids:[80]};
    ui.filter=()=>{};
    await ui.openRunBatch(2,80,4);
    assert.equal(ui.state.batch,80);
    assert.equal(ui.state.screeningShowCases,false);
});
test('promotion submit blocks store switch even after leaving the activity view',async()=>{
    const ui=fixture();
    ui.state.scope={stores:[{id:2}]};
    ui.state.activity={dialog:null};
    ui.state.tab='activity';
    let resolve;
    ui.rpc=()=>new Promise(r=>resolve=r);
    const pending=ui.activityRequest('workbench_promotion_submit',[],()=>{});
    ui.state.tab='facts';
    assert.equal(await ui.switchStore(2,()=>assert.fail()),false);
    resolve({});
    await pending;
});

test('library facet clicks apply both dimensions and paging preserves applied filters', async () => {
    const ui=fixture(), calls=[];
    const list=ui.state.libraryMain=workbenchHelpers.makeLibraryList();
    ui.rpc=async (method,args)=>{
        calls.push(args);
        return {rows:[{id:args[3]+1}],total:42,offset:args[3],limit:20,facets:{styles:[{key:'dress'}]}};
    };
    list.draft.query='azul';
    await ui.applyLibraryFilters(list);
    list.draft.query='draft';
    await ui.selectLibraryFacet(list,'platform','temu');
    await ui.selectLibraryFacet(list,'style','dress');
    await ui.goToLibraryPage(1,list);
    assert.equal(calls.length,4);
    assert.deepEqual(calls[3],['','',{query:'azul',platform:'temu',style:'dress',dateFrom:'',dateTo:'',withFacets:true},20,20]);
    assert.equal(list.page,1);
    assert.equal(list.facets.styles[0].key,'dress');
    await ui.selectLibraryFacet(list,'style','');
    assert.equal(list.applied.platform,'temu');
    assert.equal(list.page,0);
    await ui.resetLibraryFilters(list);
    assert.deepEqual(list.applied,workbenchHelpers.makeLibraryList().applied);
    assert.equal(list.draft.query,'');
});
test('late library scope response is ignored', async () => {
    const ui=fixture(), list=ui.state.libraryMain=workbenchHelpers.makeLibraryList();
    ui.state.data={company_id:1};
    ui.rpc=async()=>{ui.state.data.company_id=2;return {rows:[{id:2}],total:1,offset:0,limit:20};};
    await ui.selectLibraryFacet(list,'style','dress');
    assert.deepEqual(list.rows,[]);
    assert.equal(list.applied.style,'');
});

test('picker matches main page and drops responses after close', async () => {
    const ui=fixture(), calls=[];
    ui.state.garments={enabled:false};
    ui.rpc=async (name,args)=>{
        calls.push(args);
        return {rows:[{id:1}],total:1,limit:20,offset:0,facets:{styles:[],platforms:[]}};
    };
    await ui.applyLibraryFilters();
    await ui.selectLibrary();
    assert.deepEqual(calls[0],calls[1]);
    const picker=ui.state.libraryPicker;
    assert.notEqual(ui.state.libraryMain,picker);
    await ui.selectLibraryFacet(picker,'style','dress');
    assert.equal(ui.state.libraryMain.applied.style,'');
    assert.equal(picker.applied.style,'dress');
    ui.rpc=async()=>{ui.state.modal='';return {rows:[{id:2}],total:1,offset:0,limit:20};};
    await ui.selectLibraryFacet(picker,'style','pants');
    assert.equal(picker.rows[0].id,1);
});
test('picker preserves selected targets across pages and submits in original order', async () => {
    const ui=await mixedView();
    await ui.toggleLibrary(1);
    const list=ui.state.libraryPicker;
    let sent;
    ui.rpc=async (method,args)=>{
        if (method==='workbench_library') return {rows:[{id:9}],total:30,limit:20,offset:args[3]};
        if (method==='workbench_garment_generate') sent=args[0];
    };
    ui.load=async()=>{};
    await ui.selectLibraryFacet(list,'platform','temu');
    await ui.goToLibraryPage(1,list);
    assert.equal(list.page,1);
    assert.equal(ui.libraryTargetOffPage,true);
    await ui.submitGarmentGeneration();
    assert.equal(sent.library_id,5);
    assert.deepEqual(sent.indices,[3,1]);
});
test('picker replaces targets without losing sources, invalidates late previews and guards retry', async () => {
    const ui=await mixedView(), mix=ui.state.garments.mix;
    mix.company={id:2,version_id:4,lines:[{id:66}]};
    ui.confirmLibraryReplacement=()=>false;
    await ui.chooseLibrary({id:9});
    assert.equal(ui.state.librarySelection.id,5);
    ui.confirmLibraryReplacement=()=>true;
    mix.retry='unknown'; mix.key='original';
    ui.clearLibrarySelection();
    await ui.chooseLibrary({id:9});
    assert.equal(ui.state.librarySelection.id,5);
    assert.equal(mix.key,'original');
    mix.retry='';
    let finish;
    ui.rpc=()=>new Promise(r=>{finish=r;});
    const preview=ui.chooseLibrary({id:9});
    assert.equal(ui.state.librarySelection.id,9);
    assert.deepEqual(ui.state.libraryIndices,[]);
    assert.equal(mix.preview,null);
    ui.clearLibrarySelection();
    finish({blockers:[]}); await preview;
    assert.equal(ui.state.librarySelection,null);
    assert.equal(mix.preview,null);
    assert.equal(mix.busy,false);
    assert.deepEqual(mix.selected,[16,12]);
    assert.equal(mix.company.id,2);
    assert.ok(ui.garmentBlockers.length);
});

test('definitive rejection of a same-key retry unlocks picker targets', async () => {
    const ui=await mixedView(), mix=ui.state.garments.mix, keys=[];
    const sources=[...mix.selected];
    ui.rpc=async (method,args)=>{
        keys.push(args[1]);
        if (keys.length === 1) throw new Error('timeout');
        throw {data:{name:'odoo.exceptions.ValidationError',message:'invalid target'}};
    };
    await ui.submitGarmentGeneration();
    assert.ok(ui.libraryRetryPending);
    await ui.submitGarmentGeneration();
    assert.equal(keys.length,2);
    assert.equal(keys[0],keys[1]);
    assert.equal(mix.error,'invalid target');
    assert.equal(ui.libraryRetryPending,false);
    ui.confirmLibraryReplacement=()=>true;
    assert.equal(ui.clearLibrarySelection(),true);
    assert.deepEqual(mix.selected,sources);
});
test('late library errors are discarded on scope change', async () => {
    const ui=fixture();
    ui.rpc=async()=>{ui.state.data={company_id:999}; throw new Error('stale');};
    await ui.fetchLibraryPage();
});

test('keyword collection submits literal terms, zero threshold and retries the same key', async()=>{
    const ui=fixture(), calls=[];
    Object.assign(ui.state,{section:'keywords',detail:null,data:{company_id:1},
        keywordForm:{query:'  white lace  ',platform:'shein-us',min_sold:'0',result_limit:'15',garment:'',search_audience:''}});
    ui.rpc=async(method,args)=>{
        calls.push([method,args]);
        if(calls.length===1) throw Error('offline');
        if(method==='workbench_keyword_jobs') return [{id:1}];
        return 1;
    };
    await ui.submitKeyword();
    await ui.submitKeyword();
    assert.deepEqual(calls[0],calls[1]);
    assert.equal(calls[0][0],'workbench_keyword_submit');
    assert.equal(calls[0][1][0].query,'white lace');
    assert.equal(calls[0][1][0].min_sold,0);
    assert.equal(calls[2][0],'workbench_keyword_jobs');
    assert.equal(ui.state.keywordJobs[0].id,1);
    assert.equal(workbenchHelpers.workbenchLocation({section:'keywords'}).section,'keywords');
});
test('late keyword response never replaces detail jobs after navigation',async()=>{
    const ui=fixture();
    Object.assign(ui.state,{section:'keywords',detail:null,data:{company_id:1},detailLinkJobs:[{id:4}],keywordJobs:[]});
    ui.rpc=async()=>{ui.state.section='detailLinks';return [{id:9}];};
    await ui.refreshKeywordJobs();
    assert.deepEqual(ui.state.detailLinkJobs,[{id:4}]);
    assert.deepEqual(ui.state.keywordJobs,[]);
});

test('one click retries a keyword batch once and reports the server count after refresh',async()=>{
    const ui=fixture(), calls=[], messages=[];
    const batch={id:34,state:'running',failed_count:34};
    Object.assign(ui.state,{section:'keywords',detail:null,data:{company_id:1,can_edit:true},keywordJobs:[batch]});
    ui.notification.add=message=>messages.push(message);
    let count=33;
    ui.rpc=async(method,args)=>{
        calls.push([method,args]);
        if(method==='workbench_keyword_jobs') return [{...batch,failed_count:0}];
        return count;
    };
    await Promise.all([ui.keywordAction(batch,'retry_failed'),ui.keywordAction(batch,'retry_failed')]);
    assert.deepEqual(calls,[['workbench_keyword_action',[34,'retry_failed']],['workbench_keyword_jobs',[]]]);
    assert.equal(ui.state.keywordJobs[0].failed_count,0);
    assert.match(messages[0],/33 件/);
    count=0;
    await ui.keywordAction(batch,'retry_failed');
    assert.match(messages[1],/没有可重试/);
});

test('image queue labels follow image heartbeat independently of text and completed jobs', () => {
    const ui = fixture();
    const task = {task_type:'image.generate', state:'queued'};
    ui.state.detail.host_status = {online:true};
    for (const [state, expected] of Object.entries({offline:'图片服务离线',unavailable:'图片能力异常',checking:'图片能力检测中',ready:'正常排队'})) {
        ui.state.detail.image_host_status = {state};
        assert.equal(ui.taskStatusLabel(task), expected);
        assert.equal(ui.taskStatusLabel({...task, state:'succeeded'}),'已完成');
        assert.equal(ui.taskStatusLabel({...task, task_type:'title.generate'}),'排队中');
    }
});

test('image status polling never replaces another product or an open dialog', async () => {
    const ui = fixture();
    ui.state.tab = 'images';
    const original = ui.state.detail;
    original.tasks = [{task_type:'image.generate',state:'queued'}];
    const updated = {...original,image_host_status:{state:'ready'}};
    ui.rpc = async () => updated;
    const pending = ui.refreshImageStatus();
    ui.state.detail = {id:2};
    await pending;
    assert.equal(ui.state.detail.id,2);
    ui.state.detail = original;
    const pendingDialog = ui.refreshImageStatus();
    ui.state.modal = 'image';
    await pendingDialog;
    assert.equal(ui.state.detail,original);
    ui.state.modal = '';
    await ui.refreshImageStatus();
    assert.equal(ui.state.detail,updated);
});

test('garment charts use frozen order, survive reloads and preview as originals, never as tasks', async () => {
    const ui = fixture(), calls = [];
    const payload = {operation:'garment_swap', snapshot_id:1, selection_version:2,
        source_manifest:['10','12','11','13'].map(artifact_id => ({artifact_id, origins:[{snapshot_id:1}]})),
        target_artifact_ids:['101','102','103'], selected_indices:[2,0,1]};
    const tasks = [1,2,3].map(id => ({id, task_type:'image.generate', snapshot_id:1, generation_plan_id:'8',
        target_artifact_id:String(100+id), state:id === 3 ? 'running' : 'succeeded',
        usage:{excluded:{10:'less_relevant',11:'size_chart',12:'size_chart',13:id === 3 ? 'size_chart' : 'limit',99:'size_chart'}}}));
    const plan = workbenchHelpers.imagePlanGroups(tasks,[{id:8,payload}],1)[0];
    assert.deepEqual(plan.charts.map(c => c.id), ['12','11']);
    assert.equal(plan.total, 3);
    assert.equal(plan.completed, 2);
    ui.state.imagePlanSelections = {};
    assert.deepEqual(ui.imagePlanSelection(plan), [1,2,'chart:12','chart:11']);
    ui.state.imagePlanSelections[8] = ['102']; // selection saved before detection
    assert.deepEqual(ui.imagePlanSelection(plan), [2,'chart:12','chart:11']);
    ui.toggleImagePlan(plan,'chart:11');
    ui.moveImagePlan(plan,1,-1);
    ui.state.imagePlanSelections = JSON.parse(JSON.stringify(ui.state.imagePlanSelections));
    assert.deepEqual(ui.imagePlanSelection(plan), ['chart:12',2]);
    assert.match(ui.imagePlanLabel(plan,'chart:12'), /尺码表.*12/);
    ui.perform = fn => fn();
    ui.contextMatches = () => true;
    ui.rpc = async (name,args) => { calls.push([name,args]); return {}; };
    await ui.proposeImagePlan(plan);
    assert.deepEqual(calls,[['workbench_image_plan_propose',[1,8,[2],[{index:0,artifact_id:'12',task_id:1}]]]]);
    ui.resetImagePlan(plan);
    plan.rows[1].task.result = {visual_qc:{report:{renderer:'size-chart-v1',reference_id:12}}};
    assert.deepEqual(ui.imagePlanSelection(plan), [1,'chart:12','chart:11']);
    ui.state.imagePlanSelections[8] = ['101','102'];
    assert.deepEqual(ui.imagePlanSelection(plan), [1,2,'chart:11']);
});

test('shipping labels retain the selected ML code and quantity alongside the paged gallery', async () => {
    const ui = fixture();
    ui.state.shippingPlan = {id: 14, process_id: '12345', rows: [
        {id: 1, inventory_id: 'MLA1', quantity: 1},
        {id: 2, inventory_id: 'MLB2', quantity: 3},
    ]};
    ui.toggleShippingSelect(2, true);
    ui.openShippingLabels();
    assert.equal(ui.state.modal, 'shipping-labels');
    assert.equal(ui.state.shippingLabelForm.inbound_id, '12345');
    ui.updateShippingLabelQty('MLB2', 4);
    ui.setLibraryPage(ui.state.libraryMain, {rows: [], total: 51, offset: 20, limit: 20});
    assert.equal(ui.state.libraryMain.page, 1);
    const requests = [];
    ui.rpc = async (method, args) => { requests.push([method, args]); };
    await ui.printShippingLabels();
    await ui.downloadShippingLabelsWord();
    assert.deepEqual(requests.map(([method]) => method), [
        'workbench_shipping_plan_labels', 'workbench_shipping_plan_labels_word',
    ]);
    for (const [, [id, items, inbound]] of requests) {
        assert.equal(id, 14);
        assert.equal(inbound, '12345');
        assert.deepEqual(items.map(i => [i.inventory_id, i.quantity]), [['MLB2', 4]]);
    }
});

test('patrol and approval panels reuse existing context but load it when missing',async()=>{
    const ui = fixture(), calls = [];
    ui.state.data = {company_id:1,can_edit:true};
    ui.rpc = async method => {calls.push(method);return {company_id:1,can_edit:true};};
    await ui.navigate('patrol');
    await ui.navigate('review');
    assert.deepEqual(calls,[]);
    ui.state.data = null;
    await ui.load();
    assert.deepEqual(calls,['workbench_overview']);
});

test('patrol preview makes no proposal and requires explicit exclusion before review', async () => {
    const ui=fixture(), calls=[];
    Object.assign(ui.state,{imagePlanSelections:{},selection:1585});
    ui.state.detail.shop_id=1585;
    ui.rpc=async(method,args)=>{calls.push([method,args]);return {line_id:255};};
    ui.navigate=async(...args)=>calls.push(args);
    const plan={planId:'14499',route:{patrol:true,line_id:255,state:'generating'},rows:[
        {targetId:'a',task:{id:1167,state:'succeeded',result:{image:{artifact_id:'15098'}}}},
        {targetId:'b',task:{id:1166,state:'running',lease_expired:true,status_detail:{code:'host_review_required'}}}
    ],charts:[{key:'chart:14488',id:'14488',taskId:1167}]};
    await ui.proposeImagePlan(plan);
    assert.equal(ui.state.modal,'patrol-plan');
    await ui.openPlanReview();
    assert.deepEqual(calls,[]);
    ui.state.patrolPreview.accept=true;
    await ui.openPlanReview();
    assert.deepEqual(calls,[['workbench_patrol_prepare_review',[255,14499,1,['15098','14488'],[1166]]],
        ['review',{id:255}]]);
    plan.rows[1].task.lease_expired=false;
    await ui.proposeImagePlan(plan);
    assert.equal(ui.state.patrolPreview.canTransfer,false);
});

test('styling selection defaults to coordinate only for enabled shops and resets consent on mode change', async () => {
    const ui = fixture();
    const mix = {selected:[2],anchor:null,preview:{},key:'old',allow_restyle:true};
    Object.assign(ui.state,{libraryContext:{case_id:1,revision:1,snapshot_id:1},librarySelection:{id:4},
        libraryIndices:[0],garments:{mix}});
    assert.ok(!('styling_mode' in ui.buildGarmentSelection()));
    ui.state.detail.styling_modes = ['strict','coordinate','restyle'];
    assert.equal(ui.buildGarmentSelection().styling_mode,'coordinate');
    ui.previewGarmentSelection = () => { assert.equal(mix.key,null); assert.equal(mix.preview,null); };
    await ui.changeStyling('restyle');
    assert.equal(ui.buildGarmentSelection().allow_restyle,false);
    mix.retry = 'unknown';
    await ui.changeStyling('strict');
    assert.equal(ui.buildGarmentSelection().styling_mode,'restyle');
});

test('styling review records the operator choice independently of the diagnostic', async () => {
    const ui = fixture();
    ui.stylingAction = (method, args) => [method, args];
    const report = {digest:'v1',checks:{22:'shoes'}};
    assert.deepEqual(ui.stylingReview(27, report, '22', 'hair_makeup'),
        ['workbench_styling_review',[ui.state.detail.id,27,'v1','22','hair_makeup']]);
    assert.deepEqual(ui.stylingReview(27, report),
        ['workbench_styling_review',[ui.state.detail.id,27,'v1',null,null]]);
});

test('smart generation sends explicit fallback consent in preview and submission, locking unknown requests', async()=>{
    const ui = fixture(), calls = [];
    const mix = {selected:[2],styling_mode:'coordinate',allow_restyle:true,previewRequest:0};
    Object.assign(ui.state,{modal:'library-select',libraryContext:{case_id:1,revision:1,snapshot_id:1},
        librarySelection:{id:4},libraryIndices:[0],garments:{mix,can_edit:true}});
    ui.state.detail.styling_modes=['strict','coordinate','restyle'];
    Object.defineProperty(ui,'garmentContextCurrent',{value:true});
    ui.garmentRequest = () => () => true;
    ui.perform = fn => fn();
    ui.load = async()=>{};
    ui.rpc = async (m,[input]) => { calls.push([m,input]); return {blockers:[]}; };
    await ui.previewGarmentSelection();
    assert.equal(calls[0][1].allow_fallback,true);
    mix.key='old';
    await ui.changeStyling('coordinate',true,false);
    assert.equal(mix.key,null);
    assert.equal(calls[1][1].allow_restyle,true);
    await ui.changeStyling('strict');
    assert.equal(calls[2][1].allow_fallback,false);
    await ui.changeStyling('restyle');
    assert.equal(mix.allow_fallback,false);
    assert.equal(calls[3][1].allow_fallback,false);
    mix.retry='unknown';
    await ui.changeStyling('restyle',false,true);
    assert.equal(calls.length,4);
    await ui.submitGarmentGeneration();
    assert.deepEqual(calls[4],['workbench_garment_generate',calls[3][1]]);
});

test('smart task badges show group blockers without replacing terminal states or host review', ()=>{
    const ui=fixture(), task={task_type:'image.generate',generation_plan_id:'7',state:'queued'};
    const report={mode:'restyle'};
    Object.assign(ui.state.detail,{image_host_status:{state:'ready'},styling_plans:{7:report}});
    for (const [state,issue,expected] of [
        ['pending',null,/等待搭配分析/],['analyzing',null,/正在分析/],['analyzing','correcting',/纠正/],
        ['analyzing','retry_wait',/等待重试/],['anchor_pending',null,/首张/],['ready',null,/等待生成与质检/],
        ['checking',null,/等待组内核对/],['comparing',null,/正在核对/],['needs_review','network',/人工复核/],
        ['needs_review','inputs',/人工核对输入/],['needs_review','source_unverified',/人工核对输入/],
    ]) {
        Object.assign(report,{state,issue});
        assert.match(ui.taskStatusLabel(task),expected);
        assert.equal(ui.taskStatusLabel({...task,state:'succeeded'}),'已完成');
        assert.equal(ui.taskStatusLabel({...task,state:'running',status_detail:{code:'host_review_required'}}),'待处理');
    }
    Object.assign(report,{state:'ready',issue:null,requested:'restyle',mode:'strict',switch_reason:'fallback_strict'});
    assert.match(ui.taskStatusLabel(task),/已降级.*等待生成/);
    assert.match(ui.taskStatusLabel({...task,state:'running'}),/已降级.*质检中/);
    ui.state.detail.image_host_status.state='offline';
    assert.match(ui.taskStatusLabel(task),/图片服务离线/);
});

test('styling actions enforce current report, retry window, safer mode, permission and confirmation', ()=>{
    const ui=fixture(), calls=[], prompts=[];
    const report={digest:'current',mode:'restyle',state:'pending',failures:0};
    ui.state.data={can_edit:true};
    Object.assign(ui.state.detail,{styling_plans:{7:report},styling_modes:['strict','coordinate','restyle']});
    ui.stylingAction=(...args)=>calls.push(args);
    const previous=globalThis.window;
    try {
        globalThis.window={confirm:message=>{prompts.push(message);return prompts.length>1;}};
        ui.retryStyling('7',report);
        report.failures=1;
        ui.retryStyling('7',{...report,digest:'stale'});
        ui.retryStyling('7',report);
        assert.deepEqual(calls,[['workbench_styling_review',[1,7,'current',null,null]]]);
        Object.assign(report,{state:'needs_review',diagnostic:'analysis_failed',can_retry:false});
        ui.retryStyling('7',report);
        ui.switchStyling('7',report,'strict');
        report.can_switch=true;
        ui.switchStyling('7',report,'restyle');
        ui.state.data.can_edit=false;
        ui.switchStyling('7',report,'strict');
        ui.state.data.can_edit=true;
        ui.state.detail.styling_versions={7:{active:false}};
        ui.switchStyling('7',report,'strict');
        ui.state.detail.styling_versions[7].active=true;
        ui.switchStyling('7',report,'strict');
        assert.equal(calls.length,1);
        assert.equal(prompts.length,1);
        assert.match(prompts[0],/保留原构图.*不会自动发布/);
        ui.switchStyling('7',report,'coordinate');
        assert.deepEqual(calls[1],['workbench_styling_switch',[1,7,'current','coordinate']]);
        report.issue='source_unverified';
        ui.switchStyling('7',report,'strict');
        assert.equal(prompts.length,2);
    } finally { globalThis.window=previous; }
});

test('group comparison keeps detail polling after all image tasks finish', async()=>{
    const ui=fixture();
    ui.state.tab='images';
    Object.assign(ui.state.detail,{tasks:[{state:'succeeded',task_type:'image.generate'}],
        styling_plans:{8:{state:'comparing'}}});
    ui.rpc=async m=>{assert.equal(m,'workbench_detail'); return {...ui.state.detail,styling_plans:{8:{state:'reviewed'}}};};
    await ui.refreshImageStatus();
    assert.equal(ui.state.detail.styling_plans[8].state,'reviewed');
});

test('group failure text and retry timestamps are localized, limited to known diagnostics', ()=>{
    for (const issue of ['product_invalid','scene_invalid','observation_invalid','network','checking_failed']) {
        const info = workbenchHelpers.stylingStatus({state:'checking',issue,failures:1,next_at:'2026-11-14 00:03:22'});
        assert.match(info.issueText,/[\u4e00-\u9fff]/);
        assert.match(info.next,/08:03:22/);
        assert.equal(info.retry,true);
    }
    const info=workbenchHelpers.stylingStatus({state:'analyzing',issue:'private',can_retry:true,failures:1});
    assert.equal(info.issueText,'');
    assert.equal(info.retry,false);
});

test('library style saves the selected revision, refreshes facets, and ignores stale rows', async () => {
    const ui = fixture(), calls = [];
    const entry = {id:1119, style_stamp:'old', styleDraft:'dress'};
    ui.rpc = async (...args) => calls.push(args);
    ui.fetchLibraryPage = async () => calls.push('refresh');
    await ui.saveLibraryStyle(entry);
    ui.state.libraryMain.rows = [entry];
    await ui.saveLibraryStyle(entry);
    assert.deepEqual(calls, [['workbench_library_set_style', [1119, 'old', 'dress']], 'refresh']);
    ui.rpc = async () => { throw Error('已变更'); };
    await ui.saveLibraryStyle(entry);
    assert.equal(ui.state.error, '已变更');
    assert.equal(calls.length, 2);
});
