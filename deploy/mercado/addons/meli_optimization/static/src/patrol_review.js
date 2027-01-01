/** @odoo-module **/
import { Component, onPatched, onMounted, onWillDestroy, useState } from '@odoo/owl';
import { useService } from '@web/core/utils/hooks';
import { moveSelection, stylingStatus, confirmStylingSwitch } from './workbench_helpers';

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
        this.state = useState({restyleFallback:{},queue:{rows:[],total:0,page:0,limit:20},filter:'review',item:'',run:'',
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
        const method = ['select_styling_version','styling_review','styling_switch','styling_recheck','styling_abandon'].includes(action) ? 'workbench_'+action : 'workbench_patrol_'+action;
        return this.orm.call('meli.optimization.case',method,args,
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
            // When live verification fails, redo and skip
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
        return this.targetForSlot(this.active);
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
    get stylingBlocked() {
        const report = this.state.detail?.styling;
        if (!report || (report.mode === 'strict' && (!report.state || report.state === 'strict'))) return false;
        if (report.state !== 'reviewed') return true;
        const ids = this.state.slots.filter(s=>!this.chart(s)).map(s=>String(s.artifact_id));
        return (report.review_ids.length > 0 && !ids.includes(report.review_ids[0])) || ids.some(id=>{
            const status = report.checks[id];
            return !status || status === 'identity_changed' || (status !== 'pass' && !report.accepted.includes(id));
        });
    }
    get canApprove() {
        const s = this.state;
        return this.editable && !s.busy && !this.stylingBlocked && this.valid(s.slots) && s.slots.length <= this.limit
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

    async write(action,args,options=[]) {
        const signature = JSON.stringify([action,...args,...options]);
        if (!this.keys.has(signature)) this.keys.set(signature,crypto.randomUUID());
        const result = await this.rpc(action,[...args,this.keys.get(signature),...options]);
        this.keys.delete(signature);
        return result;
    }
    stylingStatus(report) { return stylingStatus(report,this.state.detail.styling_modes); }
    currentStyling(planId,report) {
        const d = this.state.detail;
        if (this.current && this.editable && !this.state.busy && d.plan_id === planId &&
            report.digest && d.styling?.digest === report.digest) return d.styling;
    }
    retryStyling(planId,report) {
        const current = this.currentStyling(planId,report);
        if (current && this.stylingStatus(current).retry) return this.stylingReview(planId,current);
    }
    switchStyling(planId,report,mode) {
        const current = this.currentStyling(planId,report);
        const d = this.state.detail;
        if (current && confirmStylingSwitch(planId,current,mode,d.styling_modes)) {
            return this.stylingUpdate('styling_switch',[d.case_id,planId,current.digest,mode]);
        }
    }
    abandonStyling(planId,report) {
        if (window.confirm('放弃本组，取消剩余未开始任务？本组将无法审批。'))
            return this.stylingUpdate('styling_abandon',[this.state.detail.case_id,planId,report.digest]);
    }
    recheckStyling(d,report) {
        const ids = this.state.slots.filter(s=>s.kind === 'generated').map(s=>String(s.artifact_id));
        return this.stylingUpdate('styling_recheck',[d.case_id,d.plan_id,report.digest,ids]);
    }
    stylingReview(planId,report,imageId=null,reason=null) {
        return this.stylingUpdate('styling_review',[this.state.detail.case_id,planId,report.digest,imageId,reason]);
    }
    stylingUpdate(action,args) {
        return this.request(async()=>{
            const d = this.state.detail;
            await this.rpc(action,args);
            if (!this.current || this.state.detail !== d) return;
            const fresh = await this.rpc('review',[d.line_id]);
            if (!this.current) return;
            if (fresh.plan_id !== d.plan_id || fresh.revision !== d.revision ||
                !sameOrder(fresh.default_slots,d.default_slots)) return this.read(d.line_id);
            this.state.detail = fresh;
            this.state.acceptPartial = false;
        });
    }
    restyle(d,mode) {
        if (!d.can_restyle || this.state.busy || d.styling_mode === mode) return;
        const excluded = new Set(d.excluded_indices);
        for (const slot of d.default_slots) {
            if (slot.kind === 'generated' && !this.state.slots.some(s=>s.artifact_id === slot.artifact_id)) {
                excluded.add(d.target_artifact_ids.indexOf(this.targetForSlot(slot)));
            }
        }
        excluded.delete(-1);
        const text = '保留爆款构图，重新生成全部 '+d.target_artifact_ids.length+' 张，可能消耗生成额度。' +
            (excluded.size ? '包含原先排除的第 '+[...excluded].map(i=>i+1).join('、')+' 张。' : '') +
            '旧版保留，未保存的排序将丢失，新版需重新审批。';
        if (!window.confirm(text)) return;
        return this.request(async()=>{
            const receipt = await this.write('restyle',[d.line_id,d.plan_id,d.revision,d.digest,mode],
                mode === 'strict' ? [] : [this.state.restyleFallback[d.plan_id] !== false]);
            if (this.current) this.state.detail = {line_id:d.line_id,target:d.target,shop_name:d.shop_name,
                run_id:d.run_id,...receipt,state:'preparing'};
        });
    }
    targetForSlot(slot) {
        const d = this.state.detail;
        const position = d.default_slots.findIndex(s=>s.artifact_id === slot.artifact_id);
        const available = d.allocation.indices.filter(i=>!d.failed.includes(i) && !d.skipped.includes(i));
        return d.target_artifact_ids[d.allocation.indices.indexOf(available[position])];
    }
    selectStylingVersion(planId,v) {
        const d = this.state.detail;
        if (v.state !== 'available' || !window.confirm('切回 V'+v.version+' 并重新核对方案？原有确认将失效。')) return;
        return this.request(async()=>{
            await this.write('select_styling_version',[d.root_plan_id,planId,d.revision,d.digest]);
            if (this.current) await this.read(d.line_id);
        });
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
