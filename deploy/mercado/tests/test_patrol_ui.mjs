import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

import {garmentCategories, moveSelection, stylingStatus, confirmStylingSwitch} from '../addons/meli_optimization/static/src/workbench_helpers.js';

globalThis.__patrolStylingHelpers = {stylingStatus,confirmStylingSwitch};

async function component(file) {
    const src = await readFile(new URL('../addons/meli_optimization/static/src/' + file + '.js', import.meta.url), 'utf8');
    const mock = `
        ${file === "patrol_review" ? moveSelection.toString() : ""}
        const {stylingStatus,confirmStylingSwitch} = globalThis.__patrolStylingHelpers;
        const garmentCategories = ${JSON.stringify(garmentCategories)};
        class Component {}
        const useState = state => state, useService = () => null;
        let start, destroy;
        const onMounted = fn => start = fn, onWillStart = fn => start = fn, onWillDestroy = fn => destroy = fn, onPatched = () => {};
        export const hooks = () => ({start,destroy});
    `;
    return import('data:text/javascript,' + encodeURIComponent(mock + src
        .replace(/^import .*;$/gm,'').replace(/^registry.category.*$/gm,'')));
}

function preview(inputs) {
    const rows = inputs.map(input => {
        const multi = input.item_id === 'MLM12';
        const variants = (multi ? ['blue','pink'] : ['blue']).map(variant_key => ({variant_key,label:variant_key,sizes:['M']}));
        const variant_key = input.variant_key || (multi ? '' : 'blue');
        const conflict = input.item_id === 'MLM88' ? {id:90,rev:4,garment_id:6} : null;
        const duplicate = input.item_id === 'MLM99';
        const reason = !variant_key ? '请选择' : duplicate ? '已绑定' : conflict && !input.replace_id ? '请确认改绑' : '';
        return {...input,variants,variant_key,needs_anchor:false,conflict,duplicate,reason};
    });
    return {rows,can_apply:rows.every(row => !row.reason),digest:JSON.stringify(inputs)};
}

async function bindings() {
    const mod = await component('garment_binding');
    const panel = new mod.GarmentBindingPanel();
    const changes = [], writes = [];
    let current = [];
    panel.props = {garmentId:7,onChanged:()=>changes.push(7),onClose(){}};
    panel.setup();
    const hooks = mod.hooks();
    const stores = [1584,1585,1586,1587].map(id=>({id,name:String(id),site:'MLM',
        available:id!==1586,account_type:id===1587 ? 'local' : 'global'}));
    panel.orm = {async call(model,method,args) {
        assert.equal(model,'meli.optimization.case');
        switch (method) {
            case 'workbench_store_scope': return {enabled:true,stores};
            case 'workbench_garment_capabilities': return {enabled:true,can_edit:true};
            case 'workbench_garment_detail': return {id:7,lines:[{id:21,thumb_id:30}]};
            case 'workbench_garment_binding_list': return {page:0,rows:current,total:current.length,limit:20};
            case 'workbench_garment_binding_preview': return preview(args[1]);
            case 'workbench_garment_binding_apply':
                writes.push(args);
                current = args[1].map((row,i)=>({...row,id:100+i,rev:1}));
                return {binding_ids:current.map(row=>row.id)};
            case 'workbench_garment_binding_unbind':
                writes.push(args);
                current = current.filter(row=>row.id!==args[0]);
                return {id:args[0],state:'unbound'};
            default: throw Error(method);
        }
    }};
    await hooks.start();
    return {panel,changes,writes,destroy:hooks.destroy,parseBindingRows:mod.parseBindingRows};
}

test('binding_rows_preserve_shop_and_reset_on_switch', async () => {
    const {panel:p,parseBindingRows,destroy} = await bindings();
    assert.deepEqual(parseBindingRows(1584,'MLM11\nMLM11 MLM12'),[
        {shop_id:1584,item_id:'MLM11'},{shop_id:1584,item_id:'MLM12'}]);
    assert.deepEqual(p.state.stores.map(s=>s.id),[1584,1585]);
    p.switchShop(1584);
    p.state.text = 'MLM12';
    await p.addBatch();
    assert.equal(p.canSave,false);
    assert.equal(p.state.rows[0].input.variant_key,undefined);
    await p.chooseVariant(p.state.rows[0],'blue');
    assert.equal(p.canSave,true);
    let finish;
    p.orm.call = () => new Promise(resolve => {finish=resolve;});
    for (const close of [false,true]) {
        p.state.text = 'MLM11';
        const pending = p.addBatch();
        const shop_id = p.state.shopId;
        if (close) destroy();
        else p.switchShop(1585);
        finish(preview([{shop_id,item_id:'MLM11'}]));
        await pending;
        assert.deepEqual(p.state.rows.map(r=>r.input),[{shop_id:1584,item_id:'MLM12',variant_key:'blue'}]);
    }
});

test('saved selections preserve shop pairs and unbind only the indicated revision',async()=>{
    const {panel:p,writes,changes} = await bindings();
    p.switchShop(1584);
    p.state.text = 'mlm11, MLM13';
    await p.addBatch();
    p.switchShop(1585);
    p.state.text = 'MLM11';
    await p.addBatch();
    assert.equal(p.canSave,true);
    await p.save();
    const [id,rows,digest,key] = writes[0];
    assert.equal(id,7);
    assert.equal(digest,JSON.stringify(rows));
    assert.match(key,/^[a-f0-9-]{36}$/);
    assert.deepEqual(rows,[[1584,'MLM11'],[1584,'MLM13'],[1585,'MLM11']].map(
        ([shop_id,item_id])=>({shop_id,item_id,variant_key:'blue'})));
    await p.unbind(p.state.list.rows[1]);
    assert.deepEqual(writes[1].slice(0,2),[101,1]);
    assert.deepEqual(p.state.list.rows.map(r=>r.id),[100,102]);
    assert.equal(changes.length,2);
});

test('duplicate omitted and conflict needs explicit replacement and color reference remains optional',async()=>{
    const {panel:p,writes} = await bindings();
    p.switchShop(1584);
    p.state.text = 'MLM88 MLM99';
    await p.addBatch();
    const [row,duplicate] = p.state.rows;
    assert.equal(duplicate.selected,false);
    assert.equal(p.canSave,false);
    await p.chooseAnchor(row,21);
    assert.equal(p.canSave,false);
    await p.replace(row,true);
    assert.equal(p.canSave,true);
    await p.chooseAnchor(row,null);
    assert.equal(p.canSave,true);
    assert.equal('anchor_line_id' in row.input,false);
    await p.chooseAnchor(row,21);
    await p.save();
    assert.deepEqual(writes[0][1],[{shop_id:1584,item_id:'MLM88',variant_key:'blue',anchor_line_id:21,replace_id:90,replace_rev:4}]);
});

test('garment lookup keeps numeric shop and exact listing filters after changing a binding',async()=>{
    const {OptimizationWorkbench} = await component('workbench');
    const ui = Object.create(OptimizationWorkbench.prototype);
    const page = {filters:{bindingShopId:'1584',bindingItemId:' mlm11 '}};
    ui.state = {garments:{page},section:'garments'};
    const calls = [];
    ui.rpc = async (method,args) => {
        calls.push([method,args]);
        return {rows:[{id:7,binding_count:3}],total:1,page:0};
    };
    await ui.filterGarments('page');
    ui.openGarmentBindings(7);
    assert.equal(ui.state.garments.bindingId,7);
    assert.equal(ui.state.modal,'garment-binding');
    await ui.bindingsChanged();
    assert.deepEqual(calls,Array(2).fill(['workbench_garments',[{bindingShopId:1584,bindingItemId:'MLM11'},0]]));
    page.filters.bindingShopId = '';
    await ui.filterGarments('page');
    assert.deepEqual(calls[2][1][0],{bindingItemId:'MLM11'});
});

test('selection changes require a new matching digest and a lost response retries the same UUID',async()=>{
    const {panel:p,writes} = await bindings();
    p.switchShop(1584);
    p.state.text = 'MLM11 MLM12';
    await p.addBatch();
    assert.equal(p.canSave,false);
    await p.toggle(p.state.rows[1]);
    assert.equal(p.canSave,true);
    const original = p.orm.call;
    let failed;
    p.orm.call = async (...args) => {
        if (!failed && args[1] === 'workbench_garment_binding_apply') {
            failed = structuredClone(args[2]);
            throw Error('timeout');
        }
        return original(...args);
    };
    await p.save();
    assert.equal(p.state.error,'timeout');
    await p.save();
    assert.deepEqual(writes[0],failed);
    assert.equal(writes[0][1].length,1);
    assert.equal(writes[0][1][0].item_id,'MLM11');
    assert.deepEqual(p.state.rows.map(r=>r.input.item_id),['MLM12']);
});

test('binding close and Escape cannot dismiss a pending write before the parent refreshes', async () => {
    const {panel} = await bindings();
    const {OptimizationWorkbench} = await component('workbench');
    const ui = Object.create(OptimizationWorkbench.prototype);
    ui.state = {modal:'garment-binding', garments:{}};
    panel.props.onWriting = ui.bindingWriting.bind(ui);
    let release;
    panel.props.onChanged = () => new Promise(resolve => { release = resolve; });
    const pending = panel.unbind({id:1,rev:2});
    ui.modalKeydown({key:'Escape'});
    assert.equal(ui.state.modal,'garment-binding');
    await new Promise(resolve=>setImmediate(resolve));
    ui.closeWorkbenchDialog();
    assert.equal(ui.state.modal,'garment-binding');
    release();
    await pending;
    ui.modalKeydown({key:'Escape'});
    assert.equal(ui.state.modal,'');
});

async function patrol(available=true) {
    const mod = await component('patrol_panel');
    const p = new mod.PatrolPanel();
    p.props = {shopId:1584,onReview(){}};
    p.setup();
    const calls = [];
    const page = {page:0,total:0,rows:[],limit:20,counts:{}};
    let run;
    p.orm = {async call(model, method, args, {context}) {
        assert.equal(model,'meli.optimization.case');
        assert.deepEqual(context,{optimization_scope_v2:true,meli_store_selection:1584});
        calls.push([method,structuredClone(args)]);
        switch (method) {
            case 'workbench_patrol_policies': return {...page,enabled:true,shop:available ? {id:1584,name:'墨西哥'} : null};
            case 'workbench_patrol_preview': {
                const selected = {any:['蓝色','粉色'],broken:['蓝色'],intact:['粉色']}[args[0].size_mode];
                run = {id:calls.length,shop_id:1584,mode:'preview',state:'complete',criteria:args[0],
                    counts:{matched_variants:selected.length,matched_items:1},downstream:{preview:selected.length},selected};
                return {run_id:run.id};
            }
            case 'workbench_patrol_runs':
                assert.equal(args[1],run.id);
                assert.equal(args[3].filters.shop_id,1584);
                return {...page,total:1,rows:[run],lines:{...page,rows:(run.selected || []).map((label,id)=>
                    ({id,shop_id:1584,run_id:run.id,decision:{target:{label}}}))}};
            case 'workbench_patrol_save': return {id:31,rev:1,state:'draft'};
            case 'workbench_patrol_resume': return {id:31,rev:2,state:'active'};
            case 'workbench_patrol_run':
                run = {id:45,shop_id:1584,mode:'manual',state:'queued',counts:{},downstream:{}};
                return {run_id:45};
            default: throw Error(method);
        }
    }};
    const hooks = mod.hooks();
    await hooks.start();
    p.edit();
    return {p,calls,destroy:hooks.destroy};
}

test('patrol_preview_is_read_only_and_store_scoped', async () => {
    const {p,calls,destroy} = await patrol();
    const f = p.state.form;
    assert.deepEqual([f.stock_gt,f.orders_lt,f.days_gt,f.size_mode,f.local_time],[15,3,14,'any','02:00']);
    const counts = [];
    for (const mode of ['any','broken','intact']) {
        p.change('size_mode',mode);
        await p.preview();
        assert.equal(p.state.error,'');
        counts.push(p.state.run.counts.matched_variants);
        assert.deepEqual(p.state.lines.rows.map(r=>r.decision.target.label),
            {any:['蓝色','粉色'],broken:['蓝色'],intact:['粉色']}[mode]);
    }
    assert.deepEqual(counts,[2,1,1]);
    assert.equal(calls.some(([m])=>/_(save|run|resume|category)$/.test(m)),false);
    let finish;
    p.orm.call = () => new Promise(resolve=>{finish=resolve;});
    const pending = p.refresh();
    p.props.shopId = 1585;
    destroy();
    finish({rows:[{id:99,shop_id:1584}]});
    await pending;
    assert.equal(p.state.lines.rows.length,0);
});

test('patrol activation respects identity, revision, immediate option and teardown',async()=>{
    const unavailable = await patrol(false);
    await unavailable.p.save(true);
    assert.equal(unavailable.calls.length,1);
    unavailable.destroy();
    for (const instant of [false,true]) {
        const {p,calls,destroy} = await patrol();
        p.state.instant = instant;
        await Promise.all([p.save(true),p.save(true)]);
        const writes = calls.filter(([m])=>/_(save|run|resume)$/.test(m));
        assert.equal(p.state.error,'');
        assert.deepEqual(writes.map(([m])=>m.split('_').pop()),instant?['save','resume','run']:['save','resume']);
        assert.equal(writes[0][1][0].shop_id,1584);
        assert.equal(writes[0][1][1],0);
        assert.deepEqual(writes[1][1].slice(0,2),[31,1]);
        if (instant) {
            assert.deepEqual(writes[2][1].slice(0,2),[31,2]);
            assert.ok(p.timer);
        }
        destroy();
        assert.ok(!p.timer);
    }
});

test('lost activation acknowledgment retries only the unconfirmed step with its original UUID',async()=>{
    const {p,calls,destroy} = await patrol();
    const call = p.orm.call;
    let failed;
    p.orm.call = (...args) => {
        if (args[1] === 'workbench_patrol_resume' && !failed) {
            failed = args[2];
            throw Error('timeout');
        }
        return call(...args);
    };
    await p.save(true);
    assert.equal(p.state.error,'timeout');
    assert.equal(p.state.form.id,31);
    await p.save(true);
    assert.equal(calls.filter(([m])=>m==='workbench_patrol_save').length,1);
    assert.deepEqual(calls.find(([m])=>m==='workbench_patrol_resume')[1],failed);
    destroy();
});

test('history filters use the run and store, and only actionable live lines allow corrections',async()=>{
    const {p,calls,destroy} = await patrol();
    await p.preview();
    const id = p.state.runId;
    const line = {id:8,revision:3,state:'waiting_category',mode:'preview'};
    p.state.categories[8] = 'dress';
    const before = calls.length;
    await p.classify(line);
    assert.equal(calls.length,before);
    p.state.query = ' mlm123 ';
    await p.filter('waiting_category');
    assert.deepEqual(calls.at(-1)[1],[0,id,null,{page:0,filters:{shop_id:1584,item_id:'MLM123',state:'waiting_category'}}]);
    const call = p.orm.call;
    let payload;
    p.orm.call = (...args) => {
        if (args[1] === 'workbench_patrol_category') {
            payload = args[2];
            return {state:'classified'};
        }
        return call(...args);
    };
    await p.classify({...line,mode:'manual'});
    assert.deepEqual(payload.slice(0,3),[8,'dress',3]);
    assert.match(payload[3],/^[a-f0-9-]{36}$/);
    destroy();
});

test('editing thresholds cancels an in-flight poll and refuses invalid preview inputs',async()=>{
    const {p,calls,destroy} = await patrol();
    await p.preview();
    const old = p.state.run;
    let resolve;
    p.orm.call = () => new Promise(finish=>{resolve=finish;});
    const pending = p.refresh();
    p.change('orders_lt',0);
    resolve({rows:[old]});
    await pending;
    assert.equal(p.state.run,null);
    assert.deepEqual(p.state.lines.rows,[]);
    const before = calls.length;
    p.orm.call = async (...args)=>calls.push(args);
    await p.preview();
    p.change('orders_lt',3);
    p.change('stock_gt',1.5);
    await p.save(true);
    assert.equal(calls.length,before);
    destroy();
});

test('history discards the previous policy before a delayed or rejected query',async()=>{
    const {p,destroy} = await patrol();
    let fail;
    p.orm.call = async (model,method,[page,runId,policy]) => {
        assert.equal(method,'workbench_patrol_runs');
        if (policy===31) return {rows:[{id:11,policy_id:31}],total:1,page};
        return new Promise((_,reject)=>{fail=reject;});
    };
    await p.show('history',31);
    assert.equal(p.state.history.rows[0].id,11);
    const pending = p.show('history',32);
    assert.equal(p.state.policyId,32);
    assert.deepEqual(p.state.history.rows,[]);
    fail(Error('timeout'));
    await pending;
    assert.equal(p.state.error,'timeout');
    assert.equal(p.state.history.total,0);
    assert.deepEqual(p.state.history.rows,[]);
    destroy();
});

test('immediate run can retry a lost receipt directly after activation with its original UUID',async()=>{
    const {p,calls,destroy} = await patrol();
    p.state.instant = true;
    const call = p.orm.call;
    let failed;
    p.orm.call = (...args) => {
        if (args[1] === 'workbench_patrol_run' && !failed) {
            failed = args[2];
            throw Error('timeout');
        }
        return call(...args);
    };
    await p.save(true);
    assert.equal(p.state.error,'timeout');
    assert.equal(p.state.status,'active');
    assert.ok(p.canRetryInstant);
    await Promise.all([p.retryInstant(),p.retryInstant()]);
    assert.equal(p.state.runId,45);
    assert.ok(!p.canRetryInstant);
    assert.deepEqual(calls.filter(([m])=>/_(save|resume|run)$/.test(m)).map(([m])=>m.split('_').pop()),['save','resume','run']);
    assert.deepEqual(calls.find(([m])=>m==='workbench_patrol_run')[1],failed);
    destroy();
});

test('occupied lines open the linked case only while the originating shop stays selected',async()=>{
    const {OptimizationWorkbench} = await component('workbench');
    const ui = Object.create(OptimizationWorkbench.prototype);
    ui.state = {section:'patrol',selection:1584};
    const opened = [];
    ui.navigate = async section=>{ui.state.section=section;};
    ui.open = async id=>opened.push([ui.state.selection,id]);
    await ui.openPatrolCase(1585,2);
    assert.equal(ui.state.section,'patrol');
    await ui.openPatrolCase(1584,12);
    assert.deepEqual(opened,[[1584,12]]);
    ui.state.section='patrol';
    ui.navigate = async section=>Object.assign(ui.state,{section,selection:1585});
    await ui.openPatrolCase(1584,13);
    assert.deepEqual(opened,[[1584,12]]);
});

const slots = ['11','22','33','44'].map((artifact_id,i)=>({
    kind:i===3 ? 'source_chart':'generated', task_id:i===3 ? 1 : i+1, artifact_id, digest:'sha'+artifact_id,
}));

test('slot moves preserve the original objects and distinguish a chart from its witness task',async()=>{
    const {orderedSlots} = await component('patrol_review');
    const [a,b,c,chart] = slots;
    const moved = orderedSlots(slots,{id:'33',to:0});
    assert.deepEqual(moved,[c,a,b,chart]);
    assert.equal(moved[0],c);
    assert.deepEqual(orderedSlots(moved,{id:'44',remove:true}),[c,a,b]);
    assert.deepEqual(orderedSlots(slots,{id:'11',to:2}),[b,c,a,chart]);
    assert.deepEqual(slots,[a,b,c,chart]);
});

async function reviewPanel(values={}, lineId) {
    const mod = await component('patrol_review');
    const panel = new mod.PatrolReviewPanel();
    const calls = [];
    panel.props = {shopId:1584,lineId};
    panel.setup();
    panel.orm = {async call(model,method,args,options) {
        assert.equal(model,'meli.optimization.case');
        assert.deepEqual(options.context,{optimization_scope_v2:true,meli_store_selection:1584});
        const action = method.replace(/^workbench_patrol_/,'');
        calls.push([action,...args]);
        if (action==='lines') return {rows:[{id:7,state:'review'}],page:0,total:1,limit:20};
        if (action==='review') return {line_id:args[0],shop_id:1584,state:'review',revision:2,digest:'whole',
            slots, default_slots:slots, can_approve:true, chart_task_ids:[], failed:[],skipped:[],
            capacity:{max_new:5},allocation:{indices:[0,1,2]},target_artifact_ids:['a','b','c'],...values};
        if (action==='save_draft') return {state:'review',revision:3,digest:'edited'};
        return {state:{approve:'approved',redo:'preparing',skip:'skipped'}[action],revision:args.at(-2)+1};
    }};
    const hooks = mod.hooks();
    await hooks.start();
    return {panel,calls,destroy:hooks.destroy};
}

test('approval uses the preview digest once and does not save untouched slots',async()=>{
    const {panel:p,calls,destroy} = await reviewPanel({},99);
    assert.equal(p.state.detail.line_id,99);
    await Promise.all([p.decide('approve'),p.decide('approve')]);
    await p.decide('approve');
    destroy();
    assert.deepEqual(calls.filter(([a])=>!['lines','review'].includes(a)).map(c=>c.slice(0,-1)),
        [['approve',99,'whole',false,2]]);
});

test('partial approval is explicit and binds the edited order to its saved digest',async()=>{
    const {panel:p,calls} = await reviewPanel({failed:[1],skipped:[3],capacity:{max_new:2},
        allocation:{indices:[0,1,2,3,4]},target_artifact_ids:['a','b','c','d','e']});
    assert.equal(p.canApprove,false);
    p.edit({id:'44',to:0});
    assert.deepEqual(p.state.slots,slots);
    p.edit({id:'33',to:0});
    assert.equal(p.composition,'e');
    p.edit({id:'22',remove:true});
    p.edit({id:'44',remove:true});
    await p.decide('approve');
    assert.deepEqual(calls.map(c=>c[0]),['lines','review']);
    p.state.acceptPartial = true;
    await p.decide('approve');
    assert.deepEqual(calls[2].slice(0,-1),['save_draft',7,[slots[2],slots[0]],'whole',2]);
    assert.deepEqual(calls[3].slice(0,-1),['approve',7,'edited',true,3]);
    assert.notEqual(calls[2].at(-1),calls[3].at(-1));
});

test('closing an edited review is local and closing during draft save cannot approve',async()=>{
    for (const submit of [false,true]) {
        const {panel:p,calls,destroy} = await reviewPanel();
        p.edit({id:'33',to:0});
        const pending = submit && p.decide('approve');
        destroy();
        await pending;
        assert.deepEqual(calls.slice(2).map(c=>c[0]),submit ? ['save_draft'] : []);
    }
});

test('redo and skip require no draft or approval and remain bound to the chosen line',async()=>{
    for (const action of ['redo','skip']) {
        const {panel:p,calls} = await reviewPanel();
        p.edit({id:'22',remove:true});
        await p.decide(action);
        assert.deepEqual(calls.slice(2).map(c=>c.slice(0,-1)),[[action,7,2]]);
    }
});

test('review filters stay shop-scoped and an approval on a full page keeps the next page reachable',async()=>{
    const {panel:p,calls} = await reviewPanel();
    p.state.run = '42';
    p.state.item = ' mlm19 ';
    await p.load();
    assert.deepEqual(calls[2],['lines',42,0,{state:'review',item_id:'MLM19',shop_id:1584}]);
    Object.assign(p.state.queue,{total:21,limit:20,rows:Array.from({length:20},(_,i)=>({id:7+i}))});
    const rpc = p.orm.call;
    p.orm.call = async (...args)=>args[1] === 'workbench_patrol_lines' ?
        {total:20,page:0,limit:20,rows:Array.from({length:20},(_,i)=>({id:8+i}))} : rpc(...args);
    await p.decide('approve');
    assert.equal(p.state.queue.total,20);
    assert.equal(p.state.queue.rows.at(-1).id,27);
    assert.equal(p.state.detail.state,'approved');
});

test('permission and capacity gates keep invalid slots out of approval',async()=>{
    for (const options of [{can_approve:false},{capacity:null,scope:{picture_limit:5,picture_ids:['a','b']}},
        {chart_task_ids:[1]}]) {
        const {panel:p,calls} = await reviewPanel(options);
        await p.decide('approve');
        assert.equal(p.canApprove,false);
        assert.deepEqual(calls.map(c=>c[0]),['lines','review']);
    }
});

test('lost approval receipt retries the same digest and UUID without re-saving',async()=>{
    const {panel:p,calls} = await reviewPanel();
    const rpc = p.orm.call;
    p.edit({id:'33',to:0});
    p.orm.call = async (...args)=>{
        const result = await rpc(...args);
        if (args[1]==='workbench_patrol_approve') throw Error('receipt lost');
        return result;
    };
    await p.decide('approve');
    assert.equal(p.state.error,'receipt lost');
    p.orm.call = rpc;
    await p.decide('approve');
    assert.deepEqual(calls.map(c=>c[0]),['lines','review','save_draft','approve','approve']);
    assert.deepEqual(calls[3],calls[4]);
});

test('stale edited subset cannot silently acknowledge a new failed slot',async()=>{
    const {panel:p,calls} = await reviewPanel({failed:[3]});
    p.edit({id:'33',to:0});
    p.edit({id:'22',remove:true});
    p.state.acceptPartial = true;
    const rpc = p.orm.call;
    p.orm.call = async (...args)=>{
        if (args[1] === 'workbench_patrol_save_draft' && args[2][2] === 'whole') throw Error('请重新预览');
        return rpc(...args);
    };
    await p.decide('approve');
    assert.equal(p.state.error,'请重新预览');
    assert.equal(p.state.detail.digest,'whole');
    assert.equal(calls.some(c=>c[0]==='approve'),false);
});

test('needs_review shows scoped reasons before approval and recovery after confirmation',async()=>{
    const {panel:p,calls} = await reviewPanel({state:'needs_review',can_approve:false,
        confirmation_id:92,recovery:{can_close:true}});
    const row = {id:18,shop_id:1584,state:'needs_review',confirmation_id:false,reasons:['binding_changed']};
    p.state.queue.rows.push(row,{...row,id:19,confirmation_id:92},{...row,id:20,shop_id:1585});
    await p.select(18);
    assert.deepEqual(p.state.detail.reasons,['图库绑定已变化，请核对服装参考图']);
    assert.equal(p.state.detail.line_id,18);
    assert.equal(p.state.error,'');
    assert.equal(p.canApprove,false);
    assert.deepEqual(p.state.slots,[]);
    await p.select(19);
    assert.equal(p.state.detail.recovery.can_close,true);
    await p.select(20);
    assert.deepEqual(calls.slice(2),[['review',19],['review',20]]);
});

test('failed review clears previous images and allows only redo or skip with the selected shop revision',async()=>{
    for (const action of ['skip','redo']) {
        const {panel:p,calls} = await reviewPanel();
        p.edit({id:'33',to:0});
        p.state.queue.rows.push({id:18,shop_id:1584,state:'review',revision:6,item_id:'MLM9',decision:{target:{label:'蓝'}}});
        const rpc = p.orm.call;
        p.orm.call = async (...args)=>{
            if (args[1] === 'workbench_patrol_review') throw Error('商品或快照已变化');
            return rpc(...args);
        };
        await p.select(18);
        assert.equal(p.state.error,'商品或快照已变化');
        assert.equal(p.state.detail?.line_id,18);
        assert.equal(p.state.detail.target.label,'蓝');
        assert.deepEqual(p.state.slots,[]);
        assert.equal(p.canApprove,false);
        await p.decide('approve');
        await p.decide(action);
        assert.deepEqual(calls.slice(2).map(c=>c.slice(0,-1)),[[action,18,6]]);
    }
});

test('direct review of a line outside the first page only trusts the scoped handoff',async()=>{
    for (const [id,shop_id,allowed] of [[44,1584,true],[44,1585,false],[45,1584,false]]) {
        const {panel:p,calls} = await reviewPanel();
        const rpc = p.orm.call;
        p.props.lineId = 44;
        p.props.line = {id,shop_id,state:'review',revision:9,item_id:'MLM21'};
        p.orm.call = async (...args)=>{
            if (args[1] === 'workbench_patrol_review') throw Error('绑定已变化');
            return rpc(...args);
        };
        await p.load(0,44);
        await p.decide('skip');
        assert.deepEqual(calls.slice(3).map(c=>c.slice(0,-1)),allowed ? [['skip',44,9]] : []);
    }
});

test('a successful retry replaces failed evidence with the fresh server review',async()=>{
    const {panel:p} = await reviewPanel();
    Object.assign(p.state.queue.rows[0],{shop_id:1584,revision:1});
    const rpc = p.orm.call;
    p.orm.call = async ()=>{ throw Error('平台暂不可用'); };
    await p.select(7);
    assert.equal(p.state.detail?.revision,1);
    assert.equal(p.canApprove,false);
    p.orm.call = rpc;
    await p.select(7);
    assert.equal(p.state.error,'');
    assert.equal(p.state.detail.revision,2);
    assert.equal(p.canApprove,true);
});

test('review navigation carries only the selected store line out of the patrol results',async()=>{
    const {OptimizationWorkbench} = await component('workbench');
    const ui = Object.create(OptimizationWorkbench.prototype);
    ui.state = {section:'patrol',selection:1584};
    ui.back = ()=>{};
    ui.refresh = async()=>{};
    const row = {id:22,shop_id:1584,revision:4,state:'review'};
    await ui.openPatrolReview(22,90,{...row,shop_id:1585});
    assert.equal(ui.state.section,'patrol');
    await ui.openPatrolReview(22,90,row);
    assert.equal(ui.state.section,'review');
    assert.equal(ui.state.reviewLine,row);
    await ui.navigate('review');
    assert.equal(ui.state.reviewLine,undefined);
});

test('recovery requires a reason, respects read-only access and refreshes the resolved line',async()=>{
    const {panel:p,calls} = await reviewPanel({state:'unknown',recovery:{can_verify:true,can_close:false}});
    await p.resolve('verify');
    p.state.reason = ' 检查平台记录 ';
    await p.resolve('close_unapplied');
    await Promise.all([p.resolve('verify'),p.resolve('verify')]);
    assert.deepEqual(calls.filter(([a])=>a==='resolve').map(c=>c.slice(0,-1)),
        [['resolve',7,'verify','检查平台记录',2]]);
    assert.deepEqual(calls.at(-1),['review',7]);
    assert.equal(p.state.reason,'');
});

test('scan progress distinguishes completed groups from detail reads and recovery', async () => {
    const {PatrolPanel} = await component('patrol_panel');
    const panel = new PatrolPanel();
    const run = {state:'scanning',stage:'orders',offset:0,progress:{groups_done:0,groups_total:109,
        page_details_done:5,order_restarts:1,db_deferrals:1}};
    assert.equal(panel.readProgress(run), '搜索组已完成 0 / 109 · 本页已核对 5 笔详情');
    assert.equal(panel.scanStatus(run), '正在恢复扫描');
    assert.equal(panel.scanStatus({...run,next_retry_at:'2026-12-30 02:01:00'}), '等待重试');
    assert.equal(panel.readProgress({...run,progress:{}}), '搜索组统计中');
    assert.equal(panel.readProgress({...run,stage:'observe',offset:3,listing_total:45}), '已读取 3 / 45');
    assert.equal(panel.readProgress({...run,stage:'evaluate'}), '');
    assert.equal(panel.scanStatus({...run,state:'complete'}), '扫描完成');
    assert.match(panel.label('db_conflict_exhausted'), /冲突/);
});

test('patrol image review confirms a pinned candidate and never submits an outdated one',async()=>{
    const {p,destroy}=await patrol();
    const calls=[];
    p.read=async()=>{};
    p.orm.call=async(model,method,args,opts)=>calls.push({method,args,opts});
    const line={id:30,case_id:279,shop_id:1584,state:'generating',image_progress:{reviews:[]}};
    const item={task_id:1056,seq:2,sha256:'a'.repeat(64),hash:'b'.repeat(64),artifact_id:123,can_decide:true,wrong_color:true};
    line.image_progress.reviews=[item];
    p.state.lines.rows=[line];
    p.openDecision(line,item,'manual_accept');
    assert.equal(p.state.decision.action,'manual_accept');
    assert.equal(p.validDecision(p.state.decision),true);
    p.state.decision=null;
    p.openDecision(line,item,'regenerate');
    assert.equal(calls.length,0);
    const original=p.state.decision;
    line.image_progress.reviews=[{...item,seq:3}];
    await p.submitDecision();
    assert.equal(calls.length,0);
    assert.equal(p.state.decision,null);
    for (const length_status of ['failed', 'unknown']) {
        const review = {...item,wrong_color:false,length_status};
        line.image_progress.reviews=[review];
        p.openDecision(line,review,'manual_accept');
        assert.equal(p.state.decision.action,'manual_accept');
        assert.equal(p.validDecision(p.state.decision),true);
        assert.equal(calls.length,0);
        p.state.decision=null;
    }
    const next={...item,length_status:'unknown'};
    line.image_progress.reviews=[next];
    p.openDecision(line,next,'manual_accept');
    assert.notEqual(p.state.decision.intent,original.intent);
    await p.submitDecision();
    assert.equal(calls[0].method,'workbench_image_review_decide');
    assert.deepEqual(calls[0].args.slice(0,6),[279,1056,'manual_accept',2,item.sha256,item.hash]);
    assert.match(calls[0].args[7],/^[a-f0-9]{32}$/);
    assert.equal(calls[0].opts.context.meli_store_selection,1584);
    assert.equal(p.state.decision,null);
    for (const [action,state,label] of [['manual_accept','succeeded','已确认使用原候选图'],['regenerate','queued','已重新排队生成']]) {
        p.orm.call=async()=>({state});
        p.openDecision(line,next,action);
        await p.submitDecision();
        assert.equal(p.state.notice,'任务 #1056 '+label);
    }
    destroy();
});

test('unchanged poll retains rows and avoids reloading details, changed poll updates them',async()=>{
    const {p,destroy} = await patrol();
    const called = [];
    const run = {id:4,shop_id:1584,state:'complete',downstream:{generating:1}};
    let version = 'a'.repeat(64);
    p.rpc = async (action,args)=>{
        called.push(action);
        if (action==='progress') {
            assert.deepEqual(args,['detail','a'.repeat(64),0,4,null,{page:0,filters:{shop_id:1584}}]);
            if (args[1]===version) return {unchanged:true};
        }
        return {version,rows:[run],lines:{page:0,total:1,rows:[{id:21,revision:version}]}};
    };
    try {
        await p.show('detail',null,4);
        const lines = p.state.lines;
        await p.poll();
        assert.equal(p.state.lines,lines);
        version = 'b'.repeat(64);
        await p.poll();
        assert.equal(p.state.error,'');
        assert.deepEqual(called,['runs','progress','progress']);
        assert.equal(p.state.lines.rows[0].revision,version);
    } finally {destroy();}
});

test('patrol panels load after mount without gating the initial frame',async()=>{
    for (const file of ['patrol_panel','patrol_review']) {
        const src = await readFile(new URL('../addons/meli_optimization/static/src/'+file+'.js',import.meta.url),'utf8');
        assert.ok(src.includes('onMounted(') && !src.includes('onWillStart('));
    }
});

test('patrol recovery pins one interrupted image to the current shop and epoch', async()=>{
    const {p,destroy}=await patrol();
    const calls=[];
    p.read=async()=>{};
    p.orm.call=async(model,method,args,opts)=>calls.push({method,args,opts});
    const item={task_id:1086,epoch:1,number:5,can_recover:true};
    const line={id:30,shop_id:1584,state:'generating',image_progress:{interruptions:[item]}};
    p.state.lines.rows=[line];
    await p.recoverImage(line,{...item,epoch:2});
    await p.recoverImage({...line,shop_id:1585},item);
    await p.recoverImage(line,{...item,task_id:1082});
    assert.equal(calls.length,0);
    await p.recoverImage(line,item);
    assert.deepEqual(calls,[{method:'workbench_patrol_recover_image',args:[30,1086,1],
        opts:{context:{optimization_scope_v2:true,meli_store_selection:1584}}}]);
    assert.match(p.state.notice,/恢复/);
    const xml=await readFile(new URL('../addons/meli_optimization/static/src/patrol_panel.xml',import.meta.url),'utf8');
    assert.match(xml,/恢复任务/);
    assert.match(xml,/item.reason/);
    destroy();
});

test('library binding requires fresh preview and confirmation on category conflict', async () => {
    const {LibraryBindingPanel} = await component('garment_binding');
    assert.equal(typeof LibraryBindingPanel, 'function');
    const panel = new LibraryBindingPanel();
    panel.props = {entry:{id:3},onChanged() {},onClose() {}};
    panel.setup();
    const s = panel.state;
    Object.assign(s,{shop:1584, text:'mlm12, MLM12\nMLM13'});
    let writes = 0;
    panel.rpc = async (method, args) => {
        if (method === 'library_binding_preview') {
            assert.equal(args[1].length,2);
            return {rows:args[1],digest:'abc',can_apply:true,needs_confirmation:true};
        }
        if (method === 'library_binding_apply') {
            assert.equal(args[2],'abc');
            assert.equal(args[4],true);
            writes++;
            return {binding_ids:[1,2]};
        }
        return {rows:[],total:2};
    };
    await panel.preview();
    await panel.apply();
    assert.equal(writes,0);
    s.confirmed = true;
    s.text = 'MLM555';
    await panel.apply();
    assert.equal(writes,0);
    s.text = 'MLM12 MLM13';
    await panel.preview();
    s.confirmed = true;
    await panel.apply();
    assert.equal(writes,1);
    assert.equal(s.text,'');
});

test('patrol mode defaults only for new jobs, preserves legacy strict, resets optional upgrade', async()=>{
    const {p,destroy} = await patrol();
    p.state.jobs.styling_modes = ['strict','coordinate','restyle'];
    p.edit();
    assert.equal(p.state.form.styling_mode,'coordinate');
    assert.equal(p.state.form.allow_restyle,false);
    p.changeStyling('coordinate',true);
    assert.equal(p.state.form.allow_restyle,true);
    p.changeStyling('strict');
    assert.equal(p.state.form.allow_restyle,false);
    p.edit({id:8});
    assert.equal(p.state.form.styling_mode,'strict');
    destroy();
});

test('styling review refreshes the manifest, preserves order and checks all selected images', async()=>{
    const {panel:p,calls,destroy} = await reviewPanel({case_id:55,plan_id:27,
        styling:{state:'reviewed',mode:'coordinate',digest:'style',accepted:[],review_ids:['11','22','33'],
            checks:{11:'pass',22:'shoes',33:'pass'}}});
    assert.equal(p.canApprove,false);
    p.edit({id:'22',to:0});
    await p.stylingReview(27,p.state.detail.styling,'22','accessories');
    assert.deepEqual(calls.at(-2),['workbench_styling_review',55,27,'style','22','accessories']);
    assert.deepEqual(calls.at(-1),['review',7]);
    assert.equal(p.state.slots[0].artifact_id,'22');
    p.state.detail.styling.accepted = ['22'];
    assert.equal(p.canApprove,true);
    p.state.detail.styling.checks['22'] = 'identity_changed';
    p.state.detail.styling.accepted = [];
    assert.equal(p.canApprove,false);
    p.state.detail.styling.accepted = ['22'];
    assert.equal(p.canApprove,true);
    p.edit({id:'11',remove:true});
    assert.equal(p.canApprove,false);
    await p.recheckStyling(p.state.detail,p.state.detail.styling);
    assert.deepEqual(calls.at(-2),['workbench_styling_recheck',55,27,'style',['22','33']]);
    destroy();
});

test('restyle keeps composition, prompts with omitted positions, and submits once', async()=>{
    const {panel:p,calls,destroy} = await reviewPanel({can_restyle:true,styling_mode:'coordinate',
        excluded_indices:[1],plan_id:88,case_id:12});
    const prior = globalThis.window;
    const messages = [];
    try {
        globalThis.window = {confirm:text=>{messages.push(text); return true;}};
        const d = p.state.detail;
        await Promise.all([p.restyle(d,'strict'),p.restyle(d,'strict')]);
        assert.equal(messages.length,1);
        assert.match(messages[0],/第 2 张/);
        assert.deepEqual(calls.filter(([a])=>a==='restyle').map(c=>c.slice(0,-1)),[['restyle',7,88,2,'whole','strict']]);
        assert.equal(p.state.detail.state,'preparing');
    } finally { globalThis.window = prior; destroy(); }
});

test('patrol policy preserves old consent and binds explicit fallback to preview and save',async()=>{
    const {p,calls,destroy}=await patrol();
    p.state.jobs.styling_modes=['strict','coordinate','restyle'];
    p.edit({id:9,styling_mode:'coordinate'});
    assert.equal(p.state.form.allow_fallback,false);
    p.changeStyling('strict');
    p.changeStyling('restyle');
    assert.equal(p.state.form.allow_fallback,false);
    p.edit();
    assert.equal(p.state.form.allow_fallback,true);
    await p.preview();
    assert.equal(p.state.run.criteria.allow_fallback,true);
    p.changeStyling('coordinate',true,false);
    assert.equal(p.state.run,null);
    p.changeStyling('strict');
    p.changeStyling('coordinate',true);
    assert.equal(p.state.form.allow_fallback,false);
    await p.save(false);
    const values=calls.find(([m])=>m==='workbench_patrol_save')[1][0];
    assert.equal(values.allow_fallback,false);
    assert.equal(values.allow_restyle,true);
    assert.match(p.imageStyling({styling_state:'analyzing',styling_issue:'correcting'}).label,/纠正/);
    destroy();
});

test('fallen-back strict plans remain blocked while comparison waits and support guarded retry',async()=>{
    const styling={state:'checking',mode:'strict',requested_mode:'coordinate',digest:'report',
        failures:1,switch_reason:'fallback_strict',issue:'checking_failed'};
    const {panel:p,calls,destroy}=await reviewPanel({case_id:55,plan_id:8,styling});
    assert.equal(p.canApprove,false);
    await Promise.all([p.retryStyling(8,styling),p.retryStyling(8,styling)]);
    assert.deepEqual(calls.slice(2),[['workbench_styling_review',55,8,'report',null,null],['review',7]]);
    Object.assign(styling,{state:'reviewed',review_ids:['11','22','33'],checks:{11:'pass',22:'pass',33:'pass'},accepted:[]});
    assert.equal(p.canApprove,true);
    destroy();
});

test('patrol smart new versions pass separate fallback choice after idempotency key',async()=>{
    const prior=globalThis.window;
    try {
        globalThis.window={confirm:()=>true};
        for (const consent of [true,false]) {
            const {panel:p,calls,destroy}=await reviewPanel({can_restyle:true,styling_mode:'strict',
                excluded_indices:[],plan_id:88,case_id:12});
            if (!consent) p.state.restyleFallback[88]=false;
            await p.restyle(p.state.detail,'restyle');
            assert.deepEqual(calls.at(-1).slice(0,-2),['restyle',7,88,2,'whole','restyle']);
            assert.equal(typeof calls.at(-1).at(-2),'string');
            assert.equal(calls.at(-1).at(-1),consent);
            destroy();
        }
    } finally {globalThis.window=prior;}
});
