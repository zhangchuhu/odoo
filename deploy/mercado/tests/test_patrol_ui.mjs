import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

async function component(file) {
    const src = await readFile(new URL('../addons/meli_optimization/static/src/' + file + '.js', import.meta.url), 'utf8');
    const mock = `
        class Component {}
        const useState = state => state, useService = () => null;
        let start, destroy;
        const onWillStart = fn => start = fn, onWillDestroy = fn => destroy = fn;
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
        const reason = !variant_key ? '请选择' : duplicate ? '已绑定' : conflict && !input.anchor_line_id ? '请选择同色依据'
            : conflict && !input.replace_id ? '请确认改绑' : '';
        return {...input,variants,variant_key,needs_anchor:!!conflict,conflict,duplicate,reason};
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

test('duplicate omitted and conflict needs explicit replacement and same-color image',async()=>{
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
                return {...page,total:1,rows:[run]};
            case 'workbench_patrol_lines':
                assert.equal(args[2].shop_id,1584);
                return {...page,rows:run.selected.map((label,id)=>({id,shop_id:1584,run_id:run.id,decision:{target:{label}}}))};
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
    assert.deepEqual(calls.at(-1)[1],[id,0,{shop_id:1584,item_id:'MLM123',state:'waiting_category'}]);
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
