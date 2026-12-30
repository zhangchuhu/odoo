/** @odoo-module **/
import { Component, onPatched, onMounted, onWillDestroy, useState } from '@odoo/owl';
import { useService } from '@web/core/utils/hooks';
import { moveSelection } from './workbench_helpers';

const diagnostics = {
    binding_changed:'图库绑定已变化，请核对服装参考图',
    snapshot_changed:'商品快照已变化，请核对在售图片和变体',
    generation_changed:'生成条件已变化，请核对商品和图组',
};
const sameOrder = (a,b) => a.length === b.length && a.every((s,i)=>s.artifact_id === b[i].artifact_id);

// An original chart shares a task with a generated image. Only the artifact is unique.
export function orderedSlots(slots,{id,to,remove}) {
    const from = slots.findIndex(s=>s.artifact_id === id);
    if (from < 0) return slots;
    if (remove) return slots.filter(s=>s.artifact_id !== id);
    if (!Number.isInteger(to) || to < 0 || to >= slots.length || from === to) return slots;
    if (Math.abs(to-from) === 1) return moveSelection(slots,from,to-from);
    const copy = [...slots];
    copy.splice(from,1);
    copy.splice(to,0,slots[from]);
    return copy;
}

export class PatrolReviewPanel extends Component {
    static template = 'meli_optimization.PatrolReviewPanel';
    static props = {shopId:Number, lineId:{type:Number,optional:true}, line:{type:Object,optional:true}};

    setup() {
        this.orm = useService('orm');
        this.shopId = this.props.shopId;
        this.keys = new Map();
        this.state = useState({queue:{rows:[],total:0,page:0,limit:20},filter:'review',item:'',run:'',
            detail:null,slots:[],history:[],selected:null,original:0,reference:0,acceptPartial:false,
            busy:false,loadingQueue:true,error:'',zoom:null,reason:'',resolution:''});
        onMounted(()=>this.load(0,this.props.lineId));
        onPatched(()=>{
            // Moving the focused tile in the DOM can clear keyboard focus.
            this.movedTile?.focus();
            this.movedTile = null;
        });
        onWillDestroy(()=>{ this.destroyed = true; });
    }

    statuses = {review:'待审批',approved:'已批准待发布',publishing:'发布中',published:'已发布',
        unknown:'结果待核对',needs_review:'需人工处理',preparing:'准备资料',skipped:'已跳过',failed:'失败'};
    sources = {bound:'公司图库 · 明确绑定',same_source:'公司图库 · 同源匹配',snapshot:'商品快照'};
    get current() { return !this.destroyed && this.shopId === this.props.shopId; }
    rpc(action,args) {
        return this.orm.call('meli.optimization.case','workbench_patrol_'+action,args,
            {context:{optimization_scope_v2:true,meli_store_selection:this.shopId}});
    }
    async request(fn) {
        const s = this.state;
        if (s.busy || !this.current) return;
        s.busy = true;
        s.error = '';
        try {
            await fn();
        } catch (e) {
            if (this.current) s.error = e.data?.message || e.message || '审批请求失败，请重试';
        } finally {
            if (this.current) s.busy = false;
        }
    }
    load(page=0,lineId) {
        return this.request(async()=>{
            const s = this.state;
            s.loadingQueue = true;
            s.detail = null;
            s.queue = {...s.queue,rows:[],total:0,page:0};
            const filters = {shop_id:this.shopId,state:s.filter};
            if (s.item.trim()) filters.item_id = s.item.trim().toUpperCase();
            this.query = {run:s.run ? Number(s.run) : null,filters};
            let queue;
            try {
                queue = await this.rpc('lines',[this.query.run,page,filters]);
            } finally {
                if (this.current) s.loadingQueue = false;
            }
            if (!this.current) return;
            s.queue = queue;
            const first = queue.rows[0];
            if (lineId || first) await this.read(lineId || first.id);
        });
    }
    async read(id) {
        const s = this.state;
        Object.assign(s,{detail:null,slots:[],history:[],selected:null,acceptPartial:false,zoom:null,reason:'',resolution:''});
        this.dragId = null;
        // A link from a patrol run can point outside the first queue page.
        const row = s.queue.rows.find(r=>r.id === id) || this.props.line;
        const scoped = row?.id === id && row.shop_id === this.shopId;
        if (scoped && !row.publication_id && (['skipped','preparing','failed'].includes(row.state)
                || (row.state === 'needs_review' && row.confirmation_id === false))) {
            s.detail = {line_id:id,...row,target:row.decision?.target,
                reasons:(row.reasons || []).map(code=>diagnostics[code] || code)};
            return;
        }
        let d;
        try {
            d = await this.rpc('review',[id]);
        } catch (error) {
            // A changed snapshot or binding blocks approval, but redo and skip
            // only need the scoped queue identity. The server checks its revision.
            if (this.current && scoped && row.state === 'review' && row.mode !== 'preview'
                    && Number.isInteger(row.revision) && row.revision > 0) {
                s.detail = {line_id:id,revision:row.revision,state:row.state,shop_id:row.shop_id,
                    shop_name:row.shop_name,run_id:row.run_id,item_id:row.item_id,
                    target:row.decision?.target,can_approve:false};
            }
            throw error;
        }
        if (!this.current) return;
        if (d.shop_id !== this.shopId || d.line_id !== id) throw Error('店铺或审批单已变化，请刷新');
        Object.assign(s,{detail:d,slots:d.slots,selected:d.slots[0].artifact_id,original:0,reference:0});
    }
    select(id) {
        return this.request(()=>this.read(id));
    }
    get matchingRow() { return this.state.queue.rows.find(r=>r.id === this.state.detail?.line_id); }
    get index() { return this.state.slots.findIndex(s=>s.artifact_id === this.state.selected); }
    get active() { return this.state.slots[this.index]; }
    get composition() {
        const d = this.state.detail;
        if (this.active.kind === 'source_chart') return null;
        const position = d.default_slots.findIndex(s=>s.artifact_id === this.state.selected);
        const available = d.allocation.indices.filter(i=>!d.failed.includes(i) && !d.skipped.includes(i));
        return d.target_artifact_ids[d.allocation.indices.indexOf(available[position])];
    }
    media(id,size=800) { return '/optimization/media/'+id+'/'+size; }
    get pictures() {
        const s = this.state, d = s.detail;
        const originals = d.target.picture_ids.map(id=>d.scope.pictures.find(p=>p.id===id)?.url);
        const target = this.composition;
        return [
            {key:'original',title:'在售原图',url:originals[s.original],index:s.original,total:originals.length},
            {key:'reference',title:'服装参考',url:this.media(d.reference_artifact_ids[s.reference]),
                index:s.reference,total:d.reference_artifact_ids.length},
            {key:'target',title:'爆款构图',url:target && this.media(target),label:target ? d.allocation.source_platform : '原尺码表'},
            {key:'result',title:'待发布图片',url:this.media(s.selected),index:this.index,total:s.slots.length},
        ];
    }
    zoom(event,pic) {
        this.state.zoom = pic;
        event.currentTarget.closest('.rv-detail').querySelector('dialog').showModal();
    }
    step(pic,delta) {
        const pos = (pic.index + delta + pic.total) % pic.total;
        if (pic.key === 'result') this.state.selected = this.state.slots[pos].artifact_id;
        else this.state[pic.key] = pos;
    }
    get changed() { return !sameOrder(this.state.slots,this.state.detail.default_slots); }
    get partial() { const d = this.state.detail; return !!(d.failed.length || d.skipped.length); }
    numbers(indices) { return indices.map(i=>i+1).join('、'); }
    get limit() {
        const d = this.state.detail;
        if (d.capacity) return Math.min(50,d.capacity.max_new);
        return Math.max(0,Math.min(50,d.scope.picture_limit)-d.scope.picture_ids.length);
    }
    chart(slot) {
        return slot.kind === 'source_chart' || this.state.detail.chart_task_ids.includes(slot.task_id);
    }
    valid(slots) { return slots.length > 0 && !this.chart(slots[0]); }
    get editable() { return this.state.detail?.state === 'review' && this.state.detail.can_approve; }
    get canApprove() {
        const s = this.state;
        return this.editable && !s.busy && this.valid(s.slots) && s.slots.length <= this.limit
            && s.detail.limit_code !== 'existing_picture_limit' && (!this.partial || s.acceptPartial);
    }
    canEdit(action) {
        return this.editable && !this.state.busy && this.valid(orderedSlots(this.state.slots,action));
    }
    edit(action) {
        const s = this.state;
        if (!this.editable || s.busy) return;
        const slots = action.restore ? s.detail.default_slots : orderedSlots(s.slots,action);
        if (!this.valid(slots) || sameOrder(slots,s.slots)) return;
        s.history.push({slots:s.slots,selected:s.selected});
        const index = this.index;
        s.slots = slots;
        s.selected = action.restore ? slots[0].artifact_id :
            action.remove ? slots[Math.min(index,slots.length-1)].artifact_id : action.id;
    }
    undo() {
        const s = this.state;
        if (this.editable && !s.busy && s.history.length) Object.assign(s,s.history.pop());
    }
    keydown(event,id) {
        if (!['ArrowLeft','ArrowRight'].includes(event.key)) return;
        event.preventDefault();
        const slots = this.state.slots;
        const index = slots.findIndex(s=>s.artifact_id === id);
        this.edit({id,to:index + (event.key === 'ArrowLeft' ? -1 : 1)});
        if (slots !== this.state.slots) this.movedTile = event.currentTarget;
    }
    drag(event,id) {
        this.dragId = id;
        event.dataTransfer.setData('text/plain',id);
    }
    drop(to) {
        if (this.dragId) this.edit({id:this.dragId,to});
        this.dragId = null;
    }

    async write(action,args) {
        const signature = JSON.stringify([action,...args]);
        if (!this.keys.has(signature)) this.keys.set(signature,crypto.randomUUID());
        const result = await this.rpc(action,[...args,this.keys.get(signature)]);
        this.keys.delete(signature);
        return result;
    }
    resolve(action) {
        const s = this.state, d = s.detail, reason = s.reason.trim();
        const allowed = action === 'verify' ? d?.recovery?.can_verify :
            action === 'close_unapplied' && d?.recovery?.can_close;
        if (!allowed || !reason) return;
        return this.request(async()=>{
            const receipt = await this.write('resolve',[d.line_id,action,reason,d.revision]);
            if (!this.current) return;
            Object.assign(d,receipt,{recovery:null});
            if (this.query && this.matchingRow && receipt.state !== this.query.filters.state) {
                const {run,filters} = this.query;
                const queue = await this.rpc('lines',[run,s.queue.page,filters]);
                if (!this.current) return;
                s.queue = queue;
            }
            await this.read(d.line_id);
            if (this.current) s.resolution = receipt.message;
        });
    }
    decide(action) {
        const s = this.state, d = s.detail;
        if (d?.state !== 'review' || (action === 'approve' && !this.canApprove)) return;
        return this.request(async()=>{
            if (action === 'approve' && !sameOrder(s.slots,d.slots)) {
                const saved = await this.write('save_draft',[d.line_id,s.slots,d.digest,d.revision]);
                if (!this.current) return;
                Object.assign(d,saved,{slots:s.slots});
            }
            const args = action === 'approve' ? [d.digest,s.acceptPartial] : [];
            const receipt = await this.write(action,[d.line_id,...args,d.revision]);
            if (!this.current) return;
            Object.assign(d,receipt,{can_approve:false});
            const queue = s.queue;
            // Approval removes a row from the server's filtered list. Fill the
            // gap before advancing a page so the first unseen line isn't lost.
            if (queue.rows.some(r=>r.id===d.line_id)) {
                const more = queue.total > (queue.page+1)*queue.limit;
                queue.rows = queue.rows.filter(r=>r.id!==d.line_id);
                queue.total--;
                if (more) {
                    const {run,filters} = this.query;
                    const refreshed = await this.rpc('lines',[run,queue.page,filters]);
                    if (this.current) s.queue = refreshed;
                }
            }
        });
    }
}
