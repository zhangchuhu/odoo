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
