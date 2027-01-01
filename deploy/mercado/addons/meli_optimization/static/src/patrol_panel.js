/** @odoo-module **/
import { Component, onMounted, onWillDestroy, useState } from '@odoo/owl';
import { useService } from '@web/core/utils/hooks';
import { garmentCategories, stylingStatus } from './workbench_helpers';

const defaults = {timezone:'Asia/Shanghai', local_time:'02:00', stock_gt:15, orders_lt:3, days_gt:14, size_mode:'any'};
const labels = {
    draft:'草稿', active:'已启用', paused:'已暂停', manual:'手动', scheduled:'定时', preview:'预览',
    queued:'等待扫描', scanning:'扫描中', incomplete:'数据不完整', complete:'扫描完成',
    db_conflict_exhausted:'数据库多次写入冲突，扫描已停止', order_search_changed:'订单查询结果持续变化',
    pagination_incomplete:'订单分页不完整', order_scope_mismatch:'订单归属、状态或时间不符',
    invalid_order_identities:'订单标识无效或重复', platform_http_error:'平台请求异常',
    catalog:'读取在售清单', observe:'采集商品', orders:'读取已付款订单', verify_catalog:'复核在售清单',
    verify:'复核商品', evaluate:'筛选图片变体', pending:'待扫描完成', missed:'未命中', check:'待核对',
    eligible:'待处理', occupied:'已在处理', preparing:'准备资料', ready:'待分配', reserved:'已预占图组',
    waiting_category:'待分类', classified:'已纠正分类', waiting_library:'待补库', needs_review:'需人工处理',
    image_queued:'排队中', image_review:'待人工复核', image_waiting:'等待恢复', image_finishing:'汇总中',
    generating:'生成中', review:'待审批', approved:'已批准待发布', publishing:'发布中', published:'已发布',
    unknown:'结果待核对', failed:'失败', skipped:'已跳过', scan_in_progress:'本次触发已合并到正在进行的扫描',
    authorization_or_identity:'请检查店铺授权和执行人权限', stock_gt:'库存未超过下限', orders_lt:'已达订单上限',
    days_gt:'距上次换图未超过设定天数', size_mode:'断码条件不符', stock_unknown:'库存未知',
    orders_unknown:'订单数未知', history_unknown:'历史证据待核对', group_unverified:'图片分组无法核验',
    unsupported_model:'暂不支持此刊登类型', cross_site:'影响其他站点或刊登', ownership_unverified:'商品归属待核对',
    target_unverified:'无法核验在售商品和变体', generation_unavailable:'生成资料暂时不可用',
    identity_review:'变体归属待核对', version_changed:'来源版本已变化', generation_changed:'生成条件已变化',
    reference_blocked:'服装参考不可用', binding_changed:'图库绑定已变化', snapshot_changed:'快照已变化',
    reference_changed:'服装参考已变化', manual_active:'已有手工任务', patrol_active:'已有巡检任务',
    publication_active:'已有在途发布', invalid_evidence:'数据校验失败', platform_request_failed:'平台读取失败',
};
const exceptions = ['check','needs_review','unknown','failed','waiting_category','waiting_library'];
const imageStates = ['image_review','generating','image_queued','image_waiting','image_finishing'];
const progress = ['eligible','preparing','ready','reserved',...imageStates,'approved','publishing'];
const emptyPage = () => ({page:0,limit:20,total:0,rows:[],counts:{}});
const blankDetail = () => ({run:null,runId:null,focusLine:null,decision:null,lines:emptyPage(),filter:'',query:'',itemId:'',categories:{}});
const beijing = new Intl.DateTimeFormat('zh-CN',{
    timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',
});

export class PatrolPanel extends Component {
    static template = 'meli_optimization.PatrolPanel';
    static props = {shopId:Number, onReview:Function, onOpenCase:{type:Function,optional:true}};

    setup() {
        this.orm = useService('orm');
        this.shopId = this.props.shopId;
        this.sequence = 0;
        this.keys = new Map();
        this.state = useState({view:'jobs',initial:true,jobs:emptyPage(),history:emptyPage(),policyId:null,form:null,
            error:'',notice:'',writing:false,loading:false,...blankDetail()});
        onMounted(() => this.refresh().finally(() => { if (!this.destroyed) this.state.initial = false; }));
        onWillDestroy(() => {
            this.destroyed = true;
            this.cancel();
            Object.assign(this.state,blankDetail(),{jobs:emptyPage(),history:emptyPage()});
        });
    }

    sizes = {any:'不限',broken:'仅断码',intact:'仅不断码'};
    thresholds = [
        {key:'stock_gt',label:'可售库存',op:'大于',min:0,unit:'件'},
        {key:'orders_lt',label:'近 7 天订单数',op:'小于',min:1,unit:'单'},
        {key:'days_gt',label:'距上次换图',op:'超过',min:0,unit:'天'},
    ];
    categories = garmentCategories;
    label(code) { return labels[code] || code; }
    scanStatus(run) {
        if (!['queued','scanning'].includes(run.state)) return this.label(run.state);
        if (run.next_retry_at) return '等待重试';
        if (run.progress?.db_deferrals || (run.stage === 'orders' && run.progress?.order_restarts)) {
            return '正在恢复扫描';
        }
        return this.label(run.state);
    }
    readProgress(run) {
        if (run.stage === 'orders') {
            const p = run.progress || {};
            const groups = p.groups_total == null ? '搜索组统计中' :
                '搜索组已完成 '+p.groups_done+' / '+p.groups_total;
            return groups+(p.page_details_done ? ' · 本页已核对 '+p.page_details_done+' 笔详情' : '');
        }
        if (run.stage === 'evaluate' || run.offset == null) return '';
        return '已读取 '+run.offset+(run.listing_total != null ? ' / '+run.listing_total : '');
    }
    checks = {garment_construction:'服装结构',color_material:'颜色与材质',garment_details:'服装细节',
        identity_pose:'人物与姿势',accessories:'配饰',scene_lighting_framing:'场景、光线与构图',text_layout:'文字与排版'};
    imageUrl(id, size=800) {
        return /^[1-9][0-9]*$/.test(String(id)) ? '/optimization/media/'+id+'/'+size : '';
    }
    hasImages(run) { return imageStates.some(key=>run.downstream?.[key]); }
    imageProgress(line) {
        if (line.image_progress) return line.image_progress;
        const g=line.decision?.generation;
        if (!g || g.pending?.length || line.state==='generating') return null;
        const succeeded=g.slots?.filter(item=>item.kind==='generated').length || 0;
        const skipped=g.skipped?.length || 0, failed=g.failed?.length || 0;
        return {succeeded,skipped,failed,total:succeeded+skipped+failed,reviews:[]};
    }
    imageStyling(images) {
        if (!images?.styling_state) return null;
        return stylingStatus({state:images.styling_state,mode:images.styling_mode,issue:images.styling_issue,
            switch_reason:images.styling_switch_reason,failures:images.styling_failures,next_at:images.styling_next_at});
    }
    imageCounts(p) {
        return [['running','生成中'],['queued','排队'],['review','待复核'],['waiting','等待恢复'],
            ['skipped','跳过'],['failed','失败']].filter(([key])=>p[key])
            .map(([key,text])=>text+' '+p[key]).join(' · ');
    }
    recoverImage(line, item) {
        if (this.state.writing || line.shop_id !== this.shopId || line.state !== 'generating') return;
        const live = this.state.lines.rows.find(row => row.id === line.id && row.shop_id === this.shopId);
        if (live?.state !== 'generating' || !live.image_progress?.interruptions?.some(i =>
            i.can_recover && i.task_id === item.task_id && i.epoch === item.epoch)) return;
        return this.request(async current => {
            await this.orm.call('meli.optimization.case', 'workbench_patrol_recover_image',
                [line.id, item.task_id, item.epoch],
                {context:{optimization_scope_v2:true, meli_store_selection:this.shopId}});
            if (!current()) return;
            this.state.notice = '任务 #' + item.task_id + ' 已优先安排恢复，等待原图片服务接手。';
            await this.read(current);
        }, true);
    }
    openDecision(line, item, action) {
        if (this.state.writing || line.shop_id!==this.shopId || !item.can_decide ||
            !['regenerate','manual_accept'].includes(action)) return;
        this.state.decision = {lineId:line.id,caseId:line.case_id,item,action,note:'',intent:crypto.randomUUID().replaceAll('-','')};
    }
    validDecision(d) {
        const line=this.state.lines.rows.find(l=>l.id===d.lineId && l.case_id===d.caseId && l.shop_id===this.shopId);
        return line?.state==='generating' && line.image_progress?.reviews?.some(r=>r.can_decide &&
            ['task_id','seq','sha256','hash','artifact_id'].every(key=>r[key]===d.item[key]));
    }
    submitDecision() {
        const s=this.state, d=s.decision;
        if (!d || s.writing) return;
        if (!this.validDecision(d)) {
            s.decision=null;
            s.error='候选图或任务已变化，请刷新后重新核对';
            return;
        }
        return this.request(async current=>{
            const item=d.item;
            const receipt = await this.orm.call('meli.optimization.case','workbench_image_review_decide',
                [d.caseId,item.task_id,d.action,item.seq,item.sha256,item.hash,d.note,d.intent],
                {context:{optimization_scope_v2:true,meli_store_selection:this.shopId}});
            if (!current()) return;
            s.decision=null;
            const message = receipt?.state === 'succeeded' ? '已确认使用原候选图' :
                receipt?.state === 'queued' ? '已重新排队生成' : '已记录处理决定，等待图片服务处理';
            s.notice='任务 #'+item.task_id+' '+message;
            await this.read(current);
        },true);
    }
    lineLabel(state) { return state === 'preview' ? '可生成' : this.label(state); }
    time(value) { return value ? beijing.format(new Date(value.replace(' ','T')+'Z')) : '—'; }
    exceptions(row) { return exceptions.reduce((sum,key)=>sum+(row.downstream?.[key] || 0),0); }
    rules(f) {
        return '库存 > '+f.stock_gt+' 件 · 近 7 天订单 < '+f.orders_lt+' 单 · 换图间隔 > '+f.days_gt+' 天 · 断码'+this.sizes[f.size_mode];
    }
    sizeText(d) {
        if (d.broken) return '缺 '+d.zero_skus.map(sku=>d.sku_sizes?.[sku] || sku).join('、');
        return d.broken === false ? '不断码' : '库存未知';
    }
    canClassify(line) {
        return line.mode !== 'preview' && ['waiting_category','waiting_library','classified'].includes(line.state);
    }
    get available() { return this.state.jobs.shop?.id === this.shopId; }
    get valid() {
        const f = this.state.form;
        return this.available && !!f?.name.trim() && /^([01]\d|2[0-3]):[0-5]\d$/.test(f.local_time)
            && this.thresholds.every(({key,min})=>Number.isInteger(f[key]) && f[key]>=min && f[key]<=2147483647);
    }
    get currentPage() {
        return this.state.view === 'jobs' ? this.state.jobs :
            this.state.view === 'history' ? this.state.history : this.state.lines;
    }
    cancel() {
        clearTimeout(this.timer);
        this.timer = null;
        this.sequence++;
        this.state.loading = false;
    }
    rpc(action,args) {
        return this.orm.call('meli.optimization.case','workbench_patrol_'+action,args,
            {context:{optimization_scope_v2:true,meli_store_selection:this.shopId}});
    }
    async write(action,args) {
        const signature = JSON.stringify([action,...args]);
        if (!this.keys.has(signature)) this.keys.set(signature,crypto.randomUUID());
        const result = await this.rpc(action,[...args,this.keys.get(signature)]);
        this.keys.delete(signature);
        return result;
    }
    async request(action,writing=false) {
        const s = this.state;
        if (this.destroyed || s.writing) return;
        this.cancel();
        const version = this.sequence;
        const current = () => version === this.sequence && this.props.shopId === this.shopId;
        Object.assign(s,{loading:true,writing,error:''});
        try {
            await action(current);
        } catch (e) {
            if (current()) s.error = e.data?.message || e.message || '巡检请求失败，请重试';
        } finally {
            if (current()) {
                Object.assign(s,{loading:false,writing:false});
                const live = row => ['queued','scanning'].includes(row.last_state || row.state)
                    || progress.some(key=>row.downstream?.[key]);
                const running = s.run ? live(s.run) : ['jobs','history'].includes(s.view) && this.currentPage.rows.some(live);
                if (!s.error && running) this.timer = setTimeout(()=>this.poll(),5000);
            }
        }
    }
    refresh() {
        return this.request(current=>this.read(current));
    }
    poll() {
        if (!this.progressVersion) return this.refresh();
        return this.request(current=>this.read(current,this.currentPage.page,true));
    }
    async read(current, page=this.currentPage.page, poll=false) {
        const s = this.state;
        const view = s.runId ? 'detail' : s.view;
        const filters = {shop_id:this.shopId};
        if (s.filter) filters.state = s.filter;
        if (s.itemId) filters.item_id = s.itemId;
        if (s.focusLine) filters.id = s.focusLine;
        const detail = s.runId ? {page,filters} : null;
        let data;
        if (poll) {
            data = await this.rpc('progress',[view,this.progressVersion,view==='detail'?0:page,
                s.runId,view==='history'?s.policyId:null,detail]);
        } else if (view === 'jobs') {
            data = await this.rpc('policies',[page]);
        } else if (view === 'history') {
            data = await this.rpc('runs',[page,null,s.policyId]);
        } else if (s.runId) {
            data = await this.rpc('runs',[0,s.runId,null,detail]);
        }
        if (!current() || !data || data.unchanged) return;
        this.progressVersion = data.version;
        if (view === 'jobs' || view === 'history') {
            s[view] = data;
        } else if (s.runId) {
            const [run] = data.rows;
            if (run?.shop_id !== this.shopId || run.id !== s.runId) {
                Object.assign(s,blankDetail());
                throw Error('无法访问本轮记录，请核对店铺授权');
            }
            s.run = run;
            if (run.state !== 'complete') return;
            if (imageStates.includes(s.filter) && !run.downstream?.[s.filter]) {
                s.filter='';
            }
            s.lines = data.lines;
            if (s.decision && !this.validDecision(s.decision)) {
                s.decision=null;
                s.notice='候选图或任务状态已变化，已关闭本次确认';
            }
        }
    }
    page(delta) {
        return this.request(current=>this.read(current,this.currentPage.page+delta));
    }
    filter(state) {
        const s = this.state;
        if (s.writing) return;
        Object.assign(s,{decision:null,focusLine:null,filter:state,itemId:s.query.trim().toUpperCase(),lines:emptyPage()});
        return this.refresh();
    }
    openActivePatrol(line,link) {
        const s = this.state;
        if (s.writing || line.shop_id !== this.shopId || line.run_id !== s.runId ||
            line.state !== 'occupied' || !line.active_patrols?.some(
                x => x.run_id === link.run_id && x.line_id === link.line_id)) return;
        Object.assign(s,blankDetail(),{view:'detail',policyId:link.policy_id,runId:link.run_id,
            focusLine:link.line_id,query:line.item_id,itemId:line.item_id,notice:'',form:null});
        return this.request(current=>this.read(current,0));
    }
    show(view,policyId=null,runId=null) {
        if (this.state.writing) return;
        Object.assign(this.state,blankDetail(),{view,policyId,runId,history:emptyPage(),notice:'',form:null});
        return this.request(current=>this.read(current,0));
    }
    edit(policy=null) {
        if (!this.available || this.state.writing) return;
        this.cancel();
        const form = {name:'店铺 '+this.shopId+' · 每日低订单换图',shop_id:this.shopId,...defaults};
        if (policy) {
            for (const key of Object.keys(form)) form[key] = policy[key];
            form.id = policy.id;
        }
        if (this.state.jobs.styling_modes?.includes('coordinate') || policy?.styling_mode) {
            form.styling_mode = policy ? policy.styling_mode || 'strict' : 'coordinate';
            form.allow_restyle = Boolean(policy?.allow_restyle);
            form.allow_fallback = !policy || (form.styling_mode !== 'strict' && policy.allow_fallback === true);
            this.fallbackConsent = form.allow_fallback;
        }
        Object.assign(this.state,blankDetail(),{view:'edit',form,rev:policy?.rev || 0,status:policy?.state || 'draft',
            saved:null,instant:false,error:'',notice:''});
    }
    retryStylingGallery() {
        return this.request(async current=>{
            const coverage = await this.rpc('retry_styling_gallery',[]);
            if (current()) this.state.jobs.styling_gallery = coverage;
        },true);
    }
    changeStyling(mode, allow=false, fallback) {
        if (this.state.writing || !this.state.jobs.styling_modes?.includes(mode)) return;
        const form = this.state.form;
        this.fallbackConsent = fallback ?? this.fallbackConsent ?? form.allow_fallback;
        this.change('styling_mode',mode);
        form.allow_fallback = mode !== 'strict' && this.fallbackConsent;
        this.state.form.allow_restyle = mode === 'coordinate' && allow;
    }
    change(key,value) {
        if (this.state.writing) return;
        this.cancel();
        this.state.form[key] = value;
        Object.assign(this.state,blankDetail(),{saved:null,notice:'',error:''});
    }
    preview() {
        if (!this.valid) return;
        return this.request(async current=>{
            const result = await this.write('preview',[{...this.state.form}]);
            if (!current()) return;
            Object.assign(this.state,blankDetail(),{runId:result.run_id,notice:''});
            await this.read(current);
        },true);
    }
    async runNow(policy,current) {
        const {run_id,merged} = await this.write('run',[policy.id,policy.rev]);
        if (!current()) return;
        Object.assign(this.state,blankDetail(),{view:'detail',form:null,runId:run_id,policyId:policy.id,
            notice:merged ? labels.scan_in_progress : '已提交后台巡检'});
        await this.read(current);
    }
    get canRetryInstant() {
        const s = this.state;
        return s.view === 'edit' && s.instant && s.saved?.state === 'active' && !s.writing;
    }
    retryInstant() {
        if (this.canRetryInstant) return this.manage(this.state.saved,'run');
    }
    save(activate) {
        const s = this.state;
        if (!this.valid || (activate && !s.jobs.enabled)) return;
        return this.request(async current=>{
            // Resume the same activation after an uncertain response, without saving a second revision.
            let policy = s.saved || await this.write('save',[{...s.form},s.rev]);
            if (!current()) return;
            s.saved = policy;
            s.form.id = policy.id;
            s.rev = policy.rev;
            s.status = policy.state;
            s.notice = '已保存任务';
            if (activate && policy.state !== 'active') {
                policy = await this.write('resume',[policy.id,policy.rev]);
                if (!current()) return;
                s.saved = policy;
                s.rev = policy.rev;
                s.status = policy.state;
                s.notice = '任务已启用';
            }
            if (activate && s.instant) return this.runNow(policy,current);
            Object.assign(s,blankDetail(),{view:'jobs',form:null});
            await this.read(current,0);
        },true);
    }
    manage(policy,action) {
        if (!this.available || (!this.state.jobs.enabled && action !== 'pause')) return;
        return this.request(async current=>{
            if (action === 'run') return this.runNow(policy,current);
            await this.write(action,[policy.id,policy.rev]);
            if (!current()) return;
            this.state.notice = action === 'pause' ? '已暂停新调度，已有审批和发布继续处理' : '任务已启用';
            await this.read(current);
        },true);
    }
    classify(line) {
        const code = this.state.categories[line.id];
        if (!this.canClassify(line) || !this.categories[code]) return;
        return this.request(async current=>{
            await this.write('category',[line.id,code,line.revision]);
            if (!current()) return;
            this.state.notice = '分类已纠正，下次巡检将重新判断是否符合条件';
            await this.read(current);
        },true);
    }
}
