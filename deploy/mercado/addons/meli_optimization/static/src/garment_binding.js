/** @odoo-module **/
import { Component, onWillStart, onWillDestroy, useState } from '@odoo/owl';
import { useService } from '@web/core/utils/hooks';
import { garmentCategories } from './workbench_helpers';

export function parseBindingRows(shopId, text) {
    const ids = text.trim().toUpperCase().split(/[\s,，;；]+/).filter(Boolean);
    return [...new Set(ids)].map(item_id => ({shop_id:shopId, item_id}));
}

export function bindingStores(scope) {
    if (!scope?.enabled) return [];
    return scope.stores.filter(shop => shop.available && shop.site === 'MLM' && shop.account_type === 'global');
}

class BindingPanel extends Component {
    rpc(method, args=[]) {
        return this.orm.call('meli.optimization.case', 'workbench_' + method, args);
    }
    async run(action, request) {
        const s = this.state;
        if (this.destroyed || s.busy) return;
        const sequence = ++this.sequence;
        const current = () => this.sequence === sequence;
        Object.assign(s,{busy:action, error:'', notice:''});
        if (action === 'write') this.props.onWriting?.(true);
        try {
            await request(current);
        } catch (error) {
            if (current()) s.error = error.data?.message || error.message || '操作失败，请重试';
        } finally {
            if (action === 'write') this.props.onWriting?.(false);
            if (current()) s.busy = '';
        }
    }
}

export class GarmentBindingPanel extends BindingPanel {
    static template = 'meli_optimization.GarmentBindingPanel';
    static props = {garmentId:Number, onClose:Function, onChanged:Function, onWriting:{type:Function, optional:true}};

    setup() {
        this.orm = useService('orm');
        this.state = useState({
            stores:[], shopId:0, text:'', detail:null, canEdit:false, list:null,
            rows:[], digest:'', busy:'', error:'', notice:'',
        });
        this.sequence = 0;
        this.rowId = 0;
        onWillStart(() => this.load());
        onWillDestroy(() => { this.destroyed = true; this.sequence++; });
    }
    load() {
        return this.run('list', async current => {
            const [scope, caps, detail, list] = await Promise.all([
                this.rpc('store_scope'), this.rpc('garment_capabilities'),
                this.rpc('garment_detail',[this.props.garmentId]),
                this.rpc('garment_binding_list',[this.props.garmentId,0]),
            ]);
            if (current()) Object.assign(this.state,{
                stores:bindingStores(scope), canEdit:caps.enabled && caps.can_edit, detail, list,
            });
        });
    }
    async readList(page, current) {
        const list = await this.rpc('garment_binding_list',[this.props.garmentId,page]);
        if (current()) this.state.list = list;
    }
    goToPage(page) {
        return this.run('list', current => this.readList(page,current));
    }
    shopName(id) {
        return this.state.stores.find(shop => shop.id === id)?.name;
    }
    thumbnail(line) {
        const id = line.thumb_id || line.artifact_id;
        return this.state.detail.media?.[id]?.[300] || '/optimization/media/' + id + '/300';
    }
    switchShop(id) {
        const s = this.state;
        if (s.busy && s.busy !== 'preview') return;
        // Completed batches keep their explicit shop IDs. Discard only the pending read and paste.
        this.sequence++;
        Object.assign(s,{shopId:s.stores.some(shop => shop.id === id) ? id : 0,
            text:'', error:'', notice:'', busy:''});
    }
    get selected() {
        return this.state.rows.filter(row => row.selected);
    }
    get canSave() {
        const s = this.state;
        return !!(s.canEdit && !s.busy && s.digest && this.selected.length &&
            this.selected.every(row => row.input.variant_key && row.info.variant_key === row.input.variant_key
                && !row.info.reason && !row.info.duplicate));
    }
    addBatch() {
        const s = this.state;
        if (!s.canEdit || !s.shopId || !s.text.trim()) return;
        const inputs = parseBindingRows(s.shopId,s.text);
        if (!inputs.length || inputs.some(row => !/^MLM[0-9]{1,20}$/.test(row.item_id))) {
            s.error = '商品 ID 应为 MLM 加数字，请用空格、逗号或换行分隔';
            return;
        }
        return this.run('preview', async current => {
            const result = await this.rpc('garment_binding_preview',[this.props.garmentId,inputs]);
            if (!current()) return;
            result.rows.forEach((info,i) => {
                const input = inputs[i];
                if (info.variant_key) input.variant_key = info.variant_key;
                const selected = !info.duplicate && info.variants.some(v => !v.reason);
                s.rows.push({id:++this.rowId, selected, input, info});
            });
            s.text = '';
            s.digest = '';
            if (this.selected.every(row => row.input.variant_key)) await this.checkSelection(current);
        });
    }
    // The digest covers exactly the checked inputs, including explicit single-group defaults.
    async checkSelection(current) {
        this.state.digest = '';
        const rows = this.selected;
        if (!rows.length) return;
        const result = await this.rpc('garment_binding_preview',[this.props.garmentId,rows.map(r => r.input)]);
        if (!current()) return;
        rows.forEach((row,i) => { row.info = result.rows[i]; });
        if (result.can_apply) {
            this.state.digest = result.digest;
            this.saveKey = crypto.randomUUID();
        }
    }
    preview() {
        return this.run('preview', current => this.checkSelection(current));
    }
    chooseVariant(row, key) {
        if (this.state.busy) return;
        const {shop_id,item_id} = row.input;
        row.input = {shop_id,item_id,variant_key:key};
        row.selected = true;
        return this.preview();
    }
    chooseAnchor(row, id) {
        if (this.state.busy) return;
        if (id == null) delete row.input.anchor_line_id;
        else row.input.anchor_line_id = id;
        return this.preview();
    }
    replace(row, checked) {
        if (this.state.busy) return;
        const {id,rev} = row.info.conflict;
        if (checked) Object.assign(row.input,{replace_id:id,replace_rev:rev});
        else {
            delete row.input.replace_id;
            delete row.input.replace_rev;
        }
        return this.preview();
    }
    toggle(row) {
        if (this.state.busy) return;
        row.selected = !row.selected;
        return this.preview();
    }
    remove(row) {
        if (this.state.busy) return;
        this.state.rows = this.state.rows.filter(r => r.id !== row.id);
        return this.preview();
    }
    save() {
        if (!this.canSave) return;
        return this.write('apply',[this.props.garmentId,this.selected.map(r => r.input),this.state.digest,this.saveKey]);
    }
    unbind(row) {
        if (!this.state.canEdit) return;
        row.requestKey ||= crypto.randomUUID();
        return this.write('unbind',[row.id,row.rev,row.requestKey]);
    }
    write(action,args) {
        return this.run('write', async current => {
            await this.rpc('garment_binding_' + action,args);
            if (!current()) return;
            const s = this.state;
            s.digest = '';
            if (action === 'apply') s.rows = s.rows.filter(row => !row.selected);
            s.notice = action === 'apply' ? '已保存所选绑定' : '已解除该条绑定';
            await this.props.onChanged();
            await this.readList(action === 'apply' ? 0 : s.list.page,current);
        });
    }
}

export class LibraryBindingPanel extends BindingPanel {
    static template = 'meli_optimization.LibraryBindingPanel';
    static props = {entry:Object, onChanged:Function, onWriting:Function, imageUrl:Function};

    setup() {
        this.orm = useService('orm');
        this.sequence = 0;
        this.state = useState({shop:0, text:'', stores:[], list:null, checked:null,
            confirmed:false, busy:'', error:'', notice:''});
        onWillStart(() => this.load());
        onWillDestroy(() => { this.destroyed = true; this.sequence++; });
    }
    load() {
        return this.run('list', async current => {
            const scope = await this.rpc('store_scope');
            if (!current()) return;
            this.state.stores = bindingStores(scope);
            await this.readPage(0, current);
        });
    }
    async readPage(page, current) {
        const list = await this.rpc('library_binding_list', [this.props.entry.id, page]);
        if (!current()) return;
        this.state.list = list;
        this.props.onChanged(list.total);
    }
    go(page) {
        return this.run('list', current => this.readPage(page, current));
    }
    categoryName(code) { return garmentCategories[code] || code; }
    get inputs() {
        return parseBindingRows(Number(this.state.shop), this.state.text);
    }
    get checked() {
        const checked = this.state.checked;
        return checked?.input === JSON.stringify(this.inputs) ? checked : null;
    }
    get canApply() {
        return this.checked?.can_apply && (!this.checked.needs_confirmation || this.state.confirmed);
    }
    reset() {
        this.state.checked = null;
        this.state.confirmed = false;
    }
    preview() {
        const rows = this.inputs;
        if (!this.state.shop || !rows.length) return;
        return this.run('preview', async current => {
            this.reset();
            const data = await this.rpc('library_binding_preview', [this.props.entry.id, rows]);
            if (current()) this.state.checked = {...data, input:JSON.stringify(rows), key:crypto.randomUUID()};
        });
    }
    apply() {
        if (!this.canApply) return;
        const {digest, key} = this.checked;
        const args = [this.props.entry.id, this.inputs, digest, key, this.state.confirmed];
        return this.run('write', async current => {
            const result = await this.rpc('library_binding_apply', args);
            if (!current()) return;
            this.reset();
            this.state.text = '';
            this.state.notice = '已绑定 ' + result.binding_ids.length + ' 个商品，可继续绑定其他店铺。';
            await this.readPage(0, current);
        });
    }
    unbind(row) {
        if (!window.confirm('解除店铺 #' + row.shop_id + ' 商品 ' + row.item_id + ' 的绑定？已生成任务和使用历史将保留。')) return;
        row.requestKey ||= crypto.randomUUID();
        return this.run('write', async current => {
            await this.rpc('library_binding_unbind',[row.id, row.revision, row.requestKey]);
            if (!current()) return;
            this.reset();
            this.state.notice = '已解绑，历史使用记录已保留。';
            await this.readPage(this.state.list.page, current);
        });
    }
}
