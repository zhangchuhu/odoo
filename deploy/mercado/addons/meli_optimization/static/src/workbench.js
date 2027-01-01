/** @odoo-module **/
import { Component, onWillStart, useState, useEffect, onWillUnmount } from '@odoo/owl';
import { registry } from '@web/core/registry';
import { useService } from '@web/core/utils/hooks';
import { user } from '@web/core/user';
import { PatrolReviewPanel } from './patrol_review';
import { PatrolPanel } from './patrol_panel';
import { GarmentBindingPanel, LibraryBindingPanel, bindingStores } from './garment_binding';
import { ScreeningRunPanel } from './screening_run';
import { session } from '@web/session';
import { makeLibraryList, searchGroupRows, rankingDetails, rankingProgressText, rankedTaskVisible, garmentUsage, garmentScope, garmentPrice, candidateRows, displayValue, moveSelection, productFactsView, libraryGalleryLabel, libraryMetadataOrigin, productSourceImages, groupResearchRetries, visibleCollectionTasks, groupImageTasks, imagePlanGroups, imageReviewWaiting, workbenchLocation, workbenchListPosition, collectionSubmission, stylingStatus, confirmStylingSwitch } from './workbench_helpers';

const SIZE_CHART_FIELDS = {
    bust:'胸围', waist:'腰围', skirt_length:'裙长', dress_length:'连衣裙长', hip:'臀围',
    chest:'胸宽 / 胸围（Pecho）', length:'衣长', shoulder:'肩宽', sleeve_length:'袖长',
    underbust:'下胸围', thigh:'大腿围', inseam:'内侧裤长',
    vest_chest:'背心胸围', vest_length:'背心衣长', trouser_waist:'裤腰', trouser_length:'裤长',
};

export class OptimizationWorkbench extends Component {
    static template = 'meli_optimization.Workbench';
    static get components() { return { ScreeningRunPanel, GarmentBindingPanel, LibraryBindingPanel, PatrolPanel, PatrolReviewPanel }; }
    bulkActivity(busy,dirty) { this.state.bulkBusy=busy; this.state.bulkDirty=dirty; }
    showRuns(id=false) {
        if (this.state.bulkBusy) return;
        this.back();
        Object.assign(this.state,{section:'batches',bulkOpen:true,bulkRunId:id});
    }
    closeRuns() {
        this.state.bulkOpen=false;
        return this.refresh();
    }
    async openRunBatch(shop,batch,run) {
        if (shop!==this.state.selection && !(await this.storeService.select(shop))) return;
        if (this.state.selection!==shop || this.disposed) return;
        this.state.bulkOpen=false;
        this.state.returnRun=run;
        return this.openBatch(batch);
    }
    static props = ['*'];
    setup() {
        // A COS outage or blocked image should not break the optimization workflow.
        const fallback = (event) => {
            const image = event.target;
            if (!(image instanceof HTMLImageElement)) return;
            const src = image.getAttribute('src') || '';
            if (src.startsWith('https://')) {
                for (const media of this.imageMaps()) {
                    const entry = Object.entries(media).find(([, variants]) => Object.values(variants).includes(src));
                    if (entry && this.validImageArtifactId(Number(entry[0]))) {
                        image.src = `/web/image/meli.optimization.artifact/${entry[0]}/data`;
                        return;
                    }
                }
            }
            if (image.hasAttribute('data-garment')) {
                image.hidden = true;
                image.nextElementSibling.hidden = false;
                return;
            }
            const match = /^\/optimization\/media\/(\d+)\/(?:300|800|original)$/.exec(image.getAttribute('src') || '');
            if (match) image.src = `/web/image/meli.optimization.artifact/${match[1]}/data`;
        };
        useEffect(() => {
            document.addEventListener("error", fallback, true);
            return () => document.removeEventListener("error", fallback, true);
        }, () => []);
        this.navigationVersion = 0;
        this.disposed = false;
        onWillUnmount(() => { this.disposed = true; this.navigationVersion++; });
        this.user = user;
        this.storeService = useService('meli_store_selection');
        onWillUnmount(() => this.unregisterStore?.());
        this.orm = useService('orm');
        this.notification = useService('notification');
        this.storeSelection = useService('meli_store_selection');
        this.locationKey = `meli.optimization.workbench.location.v1:${session.uid || 'anonymous'}`;
        this.imagePlanKey = `meli.optimization.image-plans.v1:${session.uid || 'anonymous'}`;
        let storedLocation;
        try { storedLocation = JSON.parse(sessionStorage.getItem(this.locationKey) || 'null'); }
        catch { storedLocation = null; }
        const initialLocation = workbenchLocation(storedLocation);
        const initialList = workbenchListPosition(storedLocation?.list);
        this.initialScrollTop = initialLocation.scrollTop;
        this.locationReady = false;
        this.state = useState({ restyleFallback:{}, decisionPages:{}, tokenRows:[], garments:this.newGarments(), loading: false, priceBusy: false, priceProgress: '', metricBusy: false, metricProgress: '', effects: null, effectError: '', effectDraft: {date:'', type:'price', note:''}, effectScope:'listing', error: '', data: null, detail: null, tab: 'snapshot', query: '', page: 0,
            batch: '', status: '', shop: '', site: '', section: 'cases',
            screening: null, screeningShowCases: false, screeningQuery: '', screeningDisposition: '', screeningPage: 0, modal: '', form: {}, variantShops: [], variantForm: {}, variantPreview: null, variantSelection: [], variantResults: null, taskType: 'product.facts',
            taskValues: {}, selections: {}, imagePlanSelections: {}, preview: null, imagePublishPreview: null, imagePublishVariant: '', imagePublishSkuConfirmed: false, imageDecision: null, collections: [], collectionStartStatus: null, collectionFilters: {query:'',platform:''}, collectionApplied: {}, libraryPicker: makeLibraryList(), librarySelection: null, libraryContext: null, libraryIndices: [], garmentArtifact: '', garmentUploadBusy: false, keywordForm:{query:'',platform:'mercado-libre-mx',garment:'',search_audience:'',result_limit:15,min_sold:500},
            keywordJobs:[], keywordError:'', detailLinkUrl: '', detailLinkPreview: '', detailLinkJobs: [], detailLinkError: '', libraryMain: makeLibraryList(), shippingStores: [], shippingFilters: {store:'', query:'', status:'', shipping_date:''}, shippingApplied: {}, shippingRows: [], shippingTotal: 0, shippingPlan: null, shippingSku: '', shippingScanBusy: false, shippingHighlight: null, shippingPage: 0, shippingPageSize: 20, pendingDeletePlanId: null, shippingCreateForm: {name:'', plan_name:'', store:'', shipping_date:'', note:''}, shippingSelection: [], shippingLabelForm: {inbound_id:'', items:[]}, shippingPrintBusy: false });
        Object.assign(this.state, initialList);
        try { const saved = JSON.parse(sessionStorage.getItem(this.imagePlanKey) || '{}'); if (saved && typeof saved === 'object' && !Array.isArray(saved)) this.state.imagePlanSelections = saved; } catch {}
        this.tabs = [['snapshot','商品快照'],['facts','商品事实'],['tasks','任务队列'],['titles','标题候选'],['research','爆款研究'],
            ['gallery','类似爆款'],['images','爆款复刻'],['proposals','变更确认'],['activity','活动与广告'],['effects','效果观察'],['audit','审计记录']];
        useEffect(() => {
            const caseId = this.state.detail?.id;
            this.state.effects = null;
            this.state.effectError = '';
            if (caseId && this.state.tab === 'effects') this.loadEffects();
            return () => { this.effectsRequest = (this.effectsRequest || 0) + 1; };
        }, () => [this.state.detail?.id, this.state.tab]);
        useEffect(() => {
            if (!['keywords','detailLinks'].includes(this.state.section) || this.state.detail) return;
            let active = true, timer;
            const poll = async () => {
                try {
                    if (!this.state.loading) {
                        if (this.state.section === 'keywords') await this.refreshKeywordJobs();
                        else await this.refreshDetailLinkJobs();
                    }
                } finally {
                    if (active) timer = setTimeout(poll, 5000);
                }
            };
            timer = setTimeout(poll, 5000);
            return () => { active = false; clearTimeout(timer); };
        }, () => [this.state.section, this.state.detail?.id, this.state.data?.company_id]);
        useEffect(() => {
            if (!this.state.detail || !['images', 'tasks'].includes(this.state.tab)) return;
            let active = true, timer;
            const poll = async () => {
                try {
                    if (!document.hidden) await this.refreshImageStatus();
                } finally {
                    if (active) timer = setTimeout(poll, 15000);
                }
            };
            timer = setTimeout(poll, 15000);
            return () => { active = false; clearTimeout(timer); };
        }, () => [this.state.detail?.id, this.state.tab, this.state.selection]);
        this.activitySerial = 0;
        useEffect(() => {
            this.activitySerial++;
            if (this.state.tab === 'activity' && this.state.detail?.id) this.openActivity('ads');
            return () => { this.activitySerial++; };
        }, () => [this.state.detail?.id, this.state.tab]);
        this.activityMetrics = {impressions:'曝光', clicks:'点击', ctr:'点击率', cost:'花费', ad_sales:'广告销售额', direct_units:'直接归因件数', direct_sales:'直接归因销售额', acos:'ACOS', roas:'ROAS'};
        this.activityReasons = {ownership_denied:'商品归属校验失败', authorization_unavailable:'店铺授权不可用', authorization_required:'需要店铺授权',
            missing_currency:'币种缺失', mixed_currency:'涉及多种币种', incomplete_metrics:'部分指标缺失', pagination_incomplete:'分页不完整',
            no_verified_ad_group:'没有已核实的广告组', site_timezone_unknown:'站点时区待核验', platform_read_failed:'平台读取失败',
            rate_limited:'平台限流', shared_or_ambiguous_ads:'共享广告组或归属待核验', identity_unverified:'部分记录归属待核验',
            resource_unconfirmed:'资源待核验', ad_day_missing:'部分日期缺少数据'};
        this.activityGroups = {enrolled:'已参加', eligible:'可报名', unknown:'资格待核验'};
        this.taskLabels = {'product.facts':'整理商品事实','research.keywords':'关键词研究','research.bestseller':'爆款研究',
            'gallery.collect':'采集 SKU 图库','title.generate':'生成标题候选','image.generate':'逐图生成','image.qc':'图片质检'};
        this.labels = {cases:'商品流程', batches:'优化批次', waiting:'等待条件', failed:'失败任务', pending:'待确认方案'};
        useEffect(() => { if (this.locationReady) this.saveWorkbenchLocation(); },
            () => [this.state.section, this.state.detail?.id || null, this.state.tab, this.state.query, this.state.page,
                   this.state.batch, this.state.status, this.state.shop, this.state.site]);
        useEffect(() => {
            const main = document.querySelector('.meli-workbench .mw-main');
            if (!main) return;
            const save = () => this.saveWorkbenchLocation(main.scrollTop);
            main.addEventListener('scroll', save, {passive:true});
            const frame = requestAnimationFrame(() => { main.scrollTop = this.initialScrollTop; });
            return () => { cancelAnimationFrame(frame); main.removeEventListener('scroll', save); };
        }, () => []);
        useEffect(() => {
            if (!this.state.modal) return;
            const dialog = document.querySelector('.mw-modal');
            const previous = document.activeElement;
            const controls = () => [...dialog.querySelectorAll('button,input,textarea,select,a[href],summary')].filter(el => !el.disabled);
            controls()[0]?.focus();
            const trap = (event) => {
                if (event.key !== 'Tab') return;
                const items = controls(), first = items[0], last = items[items.length - 1];
                if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
                if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
            };
            dialog.addEventListener('keydown', trap);
            return () => {dialog.removeEventListener('keydown', trap); previous?.focus();};
        }, () => [this.state.modal]);
        useEffect(() => {
            if (!this.garmentPolling) return;
            let active = true, timer;
            const poll = async () => {
                try {
                    if (!this.state.loading && !this.state.garments.uploading) await this.pollGarments();
                } catch (error) {
                    if (active) this.garmentError(error);
                } finally {
                    if (active && this.garmentPolling) timer = setTimeout(poll,5000);
                }
            };
            timer = setTimeout(poll,5000);
            return () => { active = false; clearTimeout(timer); };
        }, () => [this.garmentPolling, this.state.data?.company_id]);
        onWillStart(() => this.startWorkbench(initialLocation));
    }
    saveWorkbenchLocation(scrollTop = null) {
        if (!this.locationReady) return;
        const main = document.querySelector('.meli-workbench .mw-main');
        const value = workbenchLocation({section:this.state.section,caseId:this.state.detail?.id || null,
            tab:this.state.tab,scrollTop:scrollTop ?? main?.scrollTop ?? this.initialScrollTop});
        value.list = workbenchListPosition(this.state);
        try { sessionStorage.setItem(this.locationKey, JSON.stringify(value)); } catch { /* Storage may be disabled. */ }
    }
    async restoreWorkbenchLocation(location) {
        const version=this.navigationVersion;
        this.state.section = location.section;
        if (location.caseId) {
            try {
                const detail = await this.rpc('workbench_detail',[location.caseId]);
                if (this.disposed || version!==this.navigationVersion) return;
                const validTabs = detail.collection ? ['tasks','research','gallery','audit'] : this.tabs.map(([key]) => key);
                this.state.detail = detail;
                this.state.tab = validTabs.includes(location.tab) ? location.tab : (detail.collection ? 'tasks' : 'snapshot');
            } catch {
                if (this.disposed || version!==this.navigationVersion) return;
                this.state.detail = null;
                this.state.section = 'cases';
                this.state.tab = 'snapshot';
                this.initialScrollTop = 0;
                this.notification.add('原商品不可访问或暂时无法加载，已返回商品列表。', {type:'warning'});
            }
        }
        this.locationReady = true;
        return this.refresh();
    }
    modalKeydown(event) {
        if (event.key !== 'Escape') return;
        this.closeWorkbenchDialog();
    }
    bindingWriting(writing) {
        this.state.garments.bindingWriting = writing;
    }
    closeWorkbenchDialog() {
        if (this.state.garments.bindingWriting) return;
        const g = this.state.garments;
        const scope = {'garment-detail':g.page,'garment-picker':g.picker,'library-select':g.mix}[this.state.modal];
        if (scope?.zoom) scope.zoom = null;
        else if (this.state.modal === 'garment-picker') this.cancelGarmentPicker();
        else if (!g.uploading && !(this.state.loading && this.state.modal === 'library-select')) {
            if (this.state.modal === 'garment-detail') {
                g.page.video = null;
                g.page.videoRequest = (g.page.videoRequest || 0) + 1;
                g.page.downloadRequest = (g.page.downloadRequest || 0) + 1;
            }
            this.state.modal = '';
        }
    }
    async loadEffects(publicationId = null, showFeedback = false) {
        const caseId = this.state.detail?.id;
        const request = this.effectsRequest = (this.effectsRequest || 0) + 1;
        this.state.effectError = '';
        this.state.effectsLoading = true;
        try {
            const result = await this.rpc('workbench_effects', [caseId, publicationId]);
            if (this.effectsRequest === request && this.state.detail?.id === caseId) {
                this.state.effects = result;
                if (showFeedback) this.notification.add('已重新读取效果数据', {type: 'info'});
            }
        } catch (error) {
            if (this.effectsRequest === request) this.state.effectError = error.data?.message || error.message;
        } finally {
            if (this.effectsRequest === request) this.state.effectsLoading = false;
        }
    }
    async toggleEffectSync(event) {
        const enabled = event.target.checked;
        const caseId = this.state.detail.id;
        const publication = this.state.effects.observation?.id ?? null;
        event.target.checked = !enabled;
        await this.perform(async () => {
            await this.rpc('workbench_effect_sync_toggle', [caseId, enabled]);
            if (this.state.detail?.id === caseId) await this.loadEffects(publication);
        }, enabled ? '已开启整条链接的效果同步，最近 14 天已加入队列' : '已关闭整条链接的效果同步');
    }
    async syncEffects() {
        const caseId = this.state.detail.id;
        const publication = this.state.effects.observation?.id ?? null;
        await this.perform(async () => {
            await this.rpc('workbench_effect_sync', [caseId, publication]);
            if (this.state.detail?.id === caseId) await this.loadEffects(publication);
        }, '已加入效果数据同步队列');
    }
    async saveEffectEvent() {
        const caseId = this.state.detail.id;
        const {date, type, note} = this.state.effectDraft;
        const publication = this.state.effects.observation?.id ?? null;
        await this.perform(async () => {
            await this.rpc('workbench_effect_event_add', [caseId, date, type, note]);
            if (this.state.detail?.id === caseId) {
                this.state.effectDraft.note = '';
                await this.loadEffects(publication);
            }
        }, '已登记同期变动');
    }
    effectFields(scope) {
        const ads = [['units_per_click','归因件数 / 点击'], ['cost_per_unit','每件广告花费'], ['ctr','广告 CTR'],
            ['impressions','曝光'], ['clicks','点击'], ['cpc','平均点击成本'], ['direct_units','直接归因售出件数'],
            ['cost','广告花费'], ['direct_sales','直接归因销售额'], ['acos','ACOS']];
        if (this.state.effects?.observation?.kind !== 'detail_images') ads.unshift(...ads.splice(2, 1));
        return {
            listing: [['conversion','链接下单转化率'], ['visits','访问量（平台日桶）'], ['orders','已付款订单（站点日）'], ['units','售出件数'], ['conversion_orders','转化率分子订单（访问日桶）']],
            variant: [['units','售出件数'], ['orders','已付款订单'], ['stock','期内最新库存'], ['out_of_size','断码天数']],
            ads,
        }[scope];
    }
    effectValue(row, key) {
        const value = row?.metrics?.[key];
        if (value == null) {
            const denominators = {conversion:'visits', ctr:'impressions', units_per_click:'clicks',
                cost_per_unit:'direct_units', cpc:'clicks', acos:'ad_sales'};
            return row?.metrics?.[denominators[key]] === 0 ? '不可计算' : '缺数据';
        }
        if (['ctr','conversion','acos'].includes(key)) return (value * 100).toFixed(2) + '%';
        const money = ['cost','cost_per_unit','cpc','direct_sales'].includes(key);
        const number = Number(value).toLocaleString(undefined, {maximumFractionDigits: key === 'units_per_click' ? 4 : 2});
        return money && row.currency ? number + ' ' + row.currency : number;
    }
    effectDelta(left, right, key) {
        const before = right?.metrics?.[key], after = left?.metrics?.[key];
        if (before == null || after == null || left.currency !== right.currency && ['cost','cost_per_unit','cpc','direct_sales','acos'].includes(key)) return '—';
        const rate = ['ctr','conversion','acos'].includes(key);
        const diff = (after - before) * (rate ? 100 : 1);
        return (diff > 0 ? '+' : '') + Number(diff.toFixed(2)) + (rate ? ' 个百分点' : '');
    }
    effectRange(row) {
        if (!row?.range) return '—';
        const end = new Date(row.range[1] + 'T00:00:00Z');
        end.setUTCDate(end.getUTCDate() - 1);
        return row.range[0] + ' 至 ' + end.toISOString().slice(0, 10);
    }
    openActivity(section) {
        this.activitySerial++;
        this.state.activity = {section, busy:false, snapshot:null, error:'', dialog:null, filter:'', operations:[], operation:null};
        return this.readActivity(false);
    }
    async activityRequest(method, args, apply) {
        const a = this.state.activity, id = this.state.detail.id, serial = this.activitySerial;
        if (a.busy) return;
        const current = () => !this.disposed && this.activitySerial === serial && this.state.tab === 'activity' && this.state.detail?.id === id;
        const submitting = method.endsWith('_submit') || method.endsWith('_reconcile');
        if (submitting) this.activityWrites = (this.activityWrites || 0) + 1;
        a.busy = true;
        a.error = '';
        try {
            const result = await this.rpc(method, args);
            if (current()) apply(result);
        } catch (err) {
            if (current()) {
                a.error = err.data?.message || err.message || '请求失败';
                if (method === 'workbench_activity_ads_refresh' && a.snapshot) {
                    a.snapshot = {...a.snapshot, status:'error', reason:'platform_read_failed'};
                }
            }
        } finally {
            if (submitting) this.activityWrites--;
            if (current()) a.busy = false;
        }
    }
    readActivity(refresh) {
        const a = this.state.activity;
        return this.activityRequest('workbench_activity_ads_' + (refresh ? 'refresh' : 'get'), [this.state.detail.id, a.section], result => {
            a.snapshot = result;
            if (result.reason === 'ownership_denied') {
                this.activitySerial++;
                Object.assign(a, {busy:false, dialog:null, operation:null, operations:[]});
            } else if (!refresh) {
                a.operations = result.operations || [];
            }
        });
    }
    activityGroupId(group) {
        const id = group.id;
        if (typeof id === 'number' && Number.isSafeInteger(id) && id > 0) return String(id);
        if (typeof id === 'string' && /^[1-9][0-9]*$/.test(id)) return id;
        return '未知';
    }
    activityMetric(key) {
        const value = this.state.activity.snapshot?.data?.summary?.[key];
        if (typeof value !== 'number') return '—';
        return ['ctr','acos'].includes(key) ? (value * 100).toFixed(2) + '%' : value.toLocaleString('zh-CN',{maximumFractionDigits:2});
    }
    activityOptions() {
        const a = this.state.activity;
        if (a.snapshot?.reason === 'ownership_denied') return;
        return this.activityRequest('workbench_ad_group_options',[this.state.detail.id],result => {
            a.dialog = {kind:'ad_group', options:result.options || [], currentCampaign:result.current_campaign_name || result.current_campaign_id, reason:result.reason, target:'', check:null};
        });
    }
    changeActivityPricingMode(event) {
        const d = this.state.activity.dialog;
        d.valid = false;
        d.mode = event.target.value;
        d.reason = '';
        if (d.mode === 'mxn') return this.activityCheck();
    }
    activityCheck(row) {
        const a = this.state.activity;
        if (a.snapshot?.reason === 'ownership_denied' || (!row && !a.dialog)) return;
        if (row) a.dialog = {kind:'promotion', target:row.action_target || row.promotion_id, name:row.name, check:null, amount:'', mode:'price', mxn:'', discount:'', startDate:'', finishDate:''};
        const d = a.dialog, field = d.check?.field;
        const args = [this.state.detail.id, d.target];
        if (d.kind === 'promotion') {
            const value = d.mode === 'discount' ? this.discountedActivityPrice(d) : d.amount;
            if (d.mode === 'discount' && value === null) {
                d.valid = false;
                d.reason = '请输入大于 0 且小于 100 的折扣百分比';
                return;
            }
            const offer = d.mode !== 'mxn' && field && value !== '' && value != null ? {[field]:value} : {};
            if (d.check?.type === 'PRICE_DISCOUNT') {
                if (d.startDate) offer.start_date = d.startDate;
                if (d.finishDate) offer.finish_date = d.finishDate;
            }
            args.push(offer);
            if (d.mode === 'mxn') args.push(String(d.mxn ?? ''));
        }
        d.valid = false;
        return this.activityRequest('workbench_' + d.kind + '_preflight', args, result => {
            d.check = result;
            d.reason = result.reason;
            d.valid = result.enabled;
            if (d.mode === 'mxn' && !d.mxn && result.fx?.suggestion) d.mxn = result.fx.suggestion;
            if (result.offer) d.amount = result.offer[result.field];
            if (d.mode === 'discount' && Number(this.discountedActivityPrice(d)) !== Number(d.amount)) {
                d.valid = false;
                d.reason = '参考价或计价规则已变化，请核对折后售价并重新核验';
            }
        });
    }
    discountedActivityPrice(d) {
        const check = d.check || {};
        const base = String(check.reference_price ?? '');
        const pct = String(d.discount ?? '');
        const scale = check.precision;
        if (check.pricing_model !== 'listing_price' || !/^\d{1,16}(\.\d{1,8})?$/.test(base) ||
            !/^\d{1,2}(\.\d{1,2})?$/.test(pct) || !Number.isInteger(scale) || scale < 0 || scale > 8) return null;
        const [whole, fraction = ''] = base.split('.');
        const [percent, decimal = ''] = pct.split('.');
        const percentBasisPoints = BigInt(percent + decimal.padEnd(2, '0'));
        if (percentBasisPoints === 0n) return null;
        const denominator = 10000n * 10n ** BigInt(fraction.length);
        const numerator = BigInt(whole + fraction) * (10000n - percentBasisPoints) * 10n ** BigInt(scale);
        const minor = (numerator + denominator / 2n) / denominator;
        if (minor <= 0n) return null;
        const digits = String(minor).padStart(scale + 1, '0');
        return scale ? digits.slice(0, -scale) + '.' + digits.slice(-scale) : digits;
    }
    activitySubmit() {
        const a = this.state.activity, d = a.dialog;
        if (a.snapshot?.reason === 'ownership_denied' || !d?.valid || !d.check?.enabled) return;
        const args = [this.state.detail.id, d.target];
        if (d.kind === 'promotion') args.push(d.check.offer);
        args.push(d.check.preflight_version);
        return this.activityRequest('workbench_' + d.kind + '_submit', args, result => {
            if (result.state === 'reconfirm') {
                d.check = result;
                d.valid = result.enabled;
                d.amount = result.offer?.[result.field] ?? d.amount;
                d.reason = result.reason || '平台条件已变化，请重新确认';
                if (d.mode === 'discount' || d.mode === 'mxn') {
                    d.valid = false;
                    d.reason = '平台条件已变化，请重新核验活动售价';
                }
                return;
            }
            this.recordActivityOperation(result, d.target);
            a.dialog = null;
        });
    }
    recordActivityOperation(result, target) {
        const a = this.state.activity;
        if (!result.operation_id) {
            a.operation = result;
            return;
        }
        a.operation = null;
        a.operations = [{...result,target}, ...(a.operations || []).filter(row => row.operation_id !== result.operation_id)];
    }
    reconcileActivity(operation) {
        if (this.state.activity.snapshot?.reason === 'ownership_denied') return;
        return this.activityRequest('workbench_activity_operation_reconcile',[operation.operation_id],
            result => this.recordActivityOperation(result, operation.target));
    }
    activityPricingModel(model) {
        if (model === 'listing_price') return '商品挂牌价';
        if (model === 'net_proceeds') return '卖家净收入';
        return '未知';
    }
    activityState(state) {
        return {pending_reconcile:'待平台核对',confirmed:'已确认成功',rejected:'平台已拒绝',
            blocked:'操作受限',not_applied:'已核实未生效'}[state] || state;
    }
    async rpc(method, args) {
        if (!this.state.scope?.enabled) return this.orm.call('meli.optimization.case', method, args);
        return this.orm.call('meli.optimization.case', method, args, {context:{
            optimization_scope_v2:true, meli_store_selection:this.state.selection,
        }});
    }
    setStoreKeys() {
        const key = [session.db,user.userId,this.state.scope.company_id,this.state.selection].join(':');
        this.locationKey = 'meli.optimization.workbench.location.v2:' + key;
        this.imagePlanKey = 'meli.optimization.image-plans.v2:' + key;
        this.state.imagePlanSelections = {};
        try { this.state.imagePlanSelections = JSON.parse(sessionStorage.getItem(this.imagePlanKey)) || {}; } catch {}
    }
    get sharedSection() {
        return ['library','collections','keywords','detailLinks','garments','tokens'].includes(this.state.section);
    }
    get scopeLabel() {
        if (this.sharedSection) return '公司共享';
        const store = this.state.scope?.stores.find(s=>s.id===this.state.selection);
        return store ? '#' + store.id + ' · ' + store.name : this.state.selection==='unassigned' ? '待归属商品' : '请在顶部选择店铺';
    }
    confirmDiscard() { return window.confirm('切换店铺将关闭当前表单，放弃未保存的内容？'); }
    async switchStore(id, commit) {
        if (this.disposed || (id!=='unassigned' && !this.state.scope.stores.some(s=>s.id===id))) return false;
        if (id===this.state.selection) return true;
        const s=this.state;
        if (s.garments?.bindingWriting || this.writing || this.activityWrites || s.priceBusy || s.metricBusy || s.garmentUploadBusy || s.bulkBusy) {
            this.notification.add('操作进行中，请完成后切换店铺。',{type:'warning'});
            return false;
        }
        if ((s.modal || s.activity?.dialog || s.bulkDirty || s.effectDraft?.note) && !this.confirmDiscard()) return false;
        this.back();
        this.loadGeneration=(this.loadGeneration||0)+1;
        this.effectsRequest=(this.effectsRequest||0)+1;
        commit();
        Object.assign(s,{selection:id,reviewLine:undefined,activity:null,data:null,batch:'',page:0,query:'',shop:'',site:'',status:'',tab:'snapshot',
            screening:null,screeningShowCases:false,screeningQuery:'',screeningDisposition:'',screeningPage:0,
            selections:{},form:{},variantForm:{},variantShops:[],variantPreview:null,variantSelection:[],variantResults:null,
            librarySelection:null,libraryContext:null,libraryIndices:[],effects:null,effectDraft:{date:'',type:'price',note:''},
            taskValues:{},imagePublishPreview:null,imageDecision:null,bulkDirty:false,bulkOpen:false,returnRun:false,error:''});
        this.setStoreKeys();
        this.initialScrollTop=0;
        this.locationReady=true;
        this.saveWorkbenchLocation(0);
        await this.refresh();
        return true;
    }
    priceLines(prices = {}) {
        return [['listing', '刊登价'], ['buyer', '买家价']].map(([key, label]) => {
            const value = prices?.[key] || {};
            const present = amount => amount !== false && amount != null && amount !== '' && Number.isFinite(Number(amount));
            const original = present(value.amount) && value.currency ? value.currency + ' ' + Number(value.amount).toFixed(2) : '';
            const converted = present(value.mxn) ? 'MXN ' + Number(value.mxn).toFixed(2) : '';
            const foreign = key === 'listing' && original && value.currency !== 'MXN';
            let amount = foreign && converted ? '≈ ' + converted + '（' + original + '）' : converted;
            if (!amount && foreign) amount = original + '（换算待更新）';
            const reason = String(value.reason || '');
            const denied = /authoriz|forbidden|token|403|授权/i.test(reason);
            const status = denied ? '授权失效或无权读取' : reason ? '暂未取得' : '';
            if (!amount) amount = status || (value.attempt_at ? '暂未取得' : '未同步');
            else if (reason && converted) amount += '（上次成功价）';
            return {key, label, amount, value, status};
        });
    }
    get showingScreeningResults() {
        return this.state.section === 'cases' && !this.state.detail && !this.state.screeningShowCases && !!this.screeningResult;
    }
    get screeningCaseIds() {
        return [...new Set((this.screeningResult?.rows || []).map(row => row.case_id).filter(Boolean))];
    }
    screeningPrice(price) {
        return Number.isFinite(price?.mxn) ? new Intl.NumberFormat('es-MX', {
            minimumFractionDigits:2, maximumFractionDigits:2,
        }).format(price.mxn) : '未同步';
    }
    async syncScreeningOrders() {
        const s = this.state;
        if (!this.showingScreeningResults || !s.data?.can_edit || s.metricBusy || s.loading || s.priceBusy) return;
        const screen = this.screeningResult;
        const items = [...new Set(screen.rows.map(row => row.item_id))];
        if (!items.length || screen.criteria.site_id !== 'MLM') return;
        const scope = this.loadScope();
        const current = () => !this.disposed && this.loadScope() === scope && this.screeningResult === screen;
        s.metricBusy = true;
        s.metricProgress = '查询近7天订单…';
        try {
            const updated = await this.rpc('workbench_sync_orders7d', [screen.batch_id, screen.shop_id, items]);
            if (!current()) return;
            this.notification.add('已同步 ' + updated + ' 个商品的近7天订单', {type:'success'});
            await this.load();
        } catch (error) {
            if (current()) this.notification.add(error.data?.message || error.message || '订单同步失败', {type:'danger'});
        } finally {
            if (!this.disposed) s.metricBusy = false;
        }
    }
    async syncListMetrics() {
        if (this.state.metricBusy || this.state.loading || !this.state.data?.can_edit) return;
        if (this.showingScreeningResults) return this.syncScreeningOrders();
        const ids = this.state.data.rows.map(row => row.id);
        if (!ids.length) return;
        const scope = this.loadScope();
        this.state.metricBusy = true;
        this.state.metricProgress = '准备同步…';
        try {
            const prepared = await this.rpc('workbench_prepare_metric_sync', [ids]);
            const {failed} = prepared;
            const jobs = prepared.jobs;
            const failures = [];
            if (failed) failures.push(`${failed} 条商品无法确认店铺`);
            for (const [index, job] of jobs.entries()) {
                if (this.disposed) return;
                this.state.metricProgress = `同步销量和库存 ${index + 1}/${jobs.length}`;
                try {
                    await this.rpc('workbench_sync_list_metric', [job.ids, job.source, job.day || null]);
                } catch (error) {
                    const reason = error.data?.message || error.message || '平台读取失败';
                    failures.push(`${job.day || '库存'} · ${reason}`);
                }
            }
            if (this.disposed) return;
            this.notification.add(failures.length ? `同步有 ${failures.length} 项失败，${failures[0]}` : '本页销量和库存已同步',
                {type: failures.length ? 'warning' : 'success'});
            if (this.loadScope() === scope) await this.load();
        } catch (error) {
            if (!this.disposed) this.notification.add(error.data?.message || error.message || '同步失败', {type:'danger'});
        } finally {
            if (!this.disposed) this.state.metricBusy = false;
        }
    }
    async syncPrices() {
        const data = this.state.data;
        if (this.state.priceBusy || this.state.loading || !data?.can_edit) return;
        const detail = this.state.detail;
        const screening = this.showingScreeningResults;
        const ids = screening ? this.screeningCaseIds : [...new Set(detail ? [detail.id] : data.rows.map(row => row.id))];
        if (!ids.length) return;
        const scope = this.loadScope(), generation = this.loadGeneration;
        const current = () => !this.disposed && this.loadScope() === scope && this.loadGeneration === generation;
        const counts = {success:0, partial:0, failed:0};
        const accept = result => {
            counts[result.status]++;
            if (!current()) return;
            for (const record of [...data.rows, detail]) {
                if (!record || !result.case_ids.includes(record.id)) continue;
                if (result.reason) {
                    record.prices = Object.fromEntries(['listing', 'buyer'].map(key =>
                        [key, {...record.prices?.[key], reason:result.reason}]));
                } else {
                    record.prices = result.prices;
                }
            }
        };
        this.state.priceBusy = true;
        this.state.priceProgress = '正在准备价格同步…';
        try {
            const batch = detail ? {groups:[ids], results:[]} :
                await this.rpc('workbench_prepare_price_sync', [ids]);
            for (const result of batch.results) accept(result);
            const total = batch.groups.length + batch.results.length;
            let done = batch.results.length;
            for (const group of batch.groups) {
                if (this.disposed) return;
                this.state.priceProgress = `同步价格 ${done}/${total} 件`;
                try {
                    const args = detail ? [group] : [group, batch.fx_token];
                    const {results} = await this.rpc('workbench_sync_product_prices', args);
                    for (const result of results) accept(result);
                } catch (error) {
                    accept({status:'failed', case_ids:group, reason:error.data?.message || error.message || '价格同步失败'});
                }
                done++;
            }
            if (this.disposed) return;
            this.notification.add(`完成 ${counts.success} 件，部分成功 ${counts.partial} 件，失败 ${counts.failed} 件`,
                {type: counts.failed || counts.partial ? 'warning' : 'success'});
            if (screening && current()) await this.load();
        } catch (error) {
            if (current()) this.notification.add(error.data?.message || error.message || '价格同步失败', {type:'danger'});
        } finally {
            if (!this.disposed) {
                this.state.priceBusy = false;
                this.state.priceProgress = '';
            }
        }
    }
    async perform(action, message, reading=false) {
        if (this.state.loading) return;
        this.writing = !reading;
        this.state.loading = true; this.state.error = '';
        try { const result = await action(); if (message) this.notification.add(message, { type:'success' }); return result; }
        catch (error) { this.state.error = error.data?.message || error.message || '操作失败，请重试'; this.notification.add(this.state.error, { type:'danger' }); }
        finally {
            this.writing = false;
            this.state.loading = false;
            if (this.refreshPending) {
                this.refreshPending = false;
                const waiters = this.refreshWaiters || [];
                this.refreshWaiters = [];
                try { if (!this.disposed) await this.refresh(); }
                finally { waiters.forEach(resolve => resolve()); }
            }
        }
    }
    loadScope() {
        return JSON.stringify([this.navigationVersion, this.state.query, this.state.page, this.state.batch,
            this.state.status, this.state.shop, this.state.site, this.state.section, this.state.detail?.id || false,
            this.state.screeningShowCases, this.state.screeningQuery, this.state.screeningDisposition, this.state.screeningPage]);
    }
    async load() {
        const scope = this.loadScope();
        const generation = this.loadGeneration = (this.loadGeneration || 0) + 1;
        const current = () => !this.disposed && this.loadGeneration === generation && this.loadScope() === scope;
        const section = this.state.section, detailId = this.state.detail?.id;
        try {
            if (section === 'garments') return this.refreshGarments();
            // These lists only need the existing company and permission context.
            const independentList = ['collections', 'library', 'patrol', 'review'].includes(section);
            const main = this.state.libraryMain;
            const libraryRequest = section === 'library' ? ++main.requestId : null;
            const libraryScope = this.libraryScope();
            const [data, collections, library] = await Promise.all([
                independentList && this.state.data ? this.state.data : this.rpc('workbench_overview', [
                    this.state.query, this.state.page, this.state.batch || false, this.state.status, this.state.shop, this.state.site,
                ]),
                section === 'collections' ? this.rpc('workbench_collections', []) : null,
                section === 'library' ? this.readLibraryPage(main, main.page, main.applied) : null,
            ]);
            if (!current()) return;
            const batch = Number(this.state.batch);
            const screening = section === 'cases' && !detailId && data.screening_batch_ids?.includes(batch)
                ? await this.rpc('workbench_screening_results', [batch, this.state.screeningQuery, this.state.screeningDisposition, this.state.screeningPage])
                : null;
            const shipping = section === 'shipping' ? await this.loadShippingData() : null;
            const detail = detailId ? await this.rpc('workbench_detail',[detailId]) : null;
            if (!current()) return;
            if (library && (main.requestId !== libraryRequest || this.libraryScope() !== libraryScope)) return;
            this.state.data = data;
            if (section === 'tokens') {
                if (data.can_manage_tokens) return await this.readTokens();
                this.state.tokenRows = [];
                this.state.section = 'cases';
            }
            if (!detailId) this.state.screening = screening || null;
            if (section === 'keywords' && !detailId) return this.refreshKeywordJobs();
            if (section === 'detailLinks' && !detailId) return this.refreshDetailLinkJobs();
            if (collections) this.state.collections = collections;
            if (library) this.setLibraryPage(main, library);
            if (shipping) { this.state.shippingRows = shipping.rows; this.state.shippingTotal = shipping.total; }
            if (detail) {
                this.state.detail = detail;
                this.state.selections = {}; this.state.preview = null;
            }
        } catch (error) { if (current()) throw error; }
    }
    async refresh() {
        if (this.state.loading) {
            this.refreshPending = true;
            return new Promise(resolve => {
                (this.refreshWaiters ||= []).push(resolve);
            });
        }
        return this.perform(() => this.load(), null, true);
    }
    async filter() { this.state.page = 0; return this.refresh(); }
    get screeningResult() {
        const result = this.state.screening;
        return result?.batch_id === Number(this.state.batch) ? result : null;
    }
    async readTokens(action='status', shopId=null) {
        const scope = this.loadScope();
        const args = shopId === null ? [action] : [action, shopId];
        const rows = await this.orm.call('meli.independent.store', 'token_dashboard', args);
        if (this.disposed || this.state.section !== 'tokens' || scope !== this.loadScope()) return;
        this.state.tokenRows = rows;
        if (action === 'status') return;
        const targets = rows.filter(r => shopId === null || r.id === shopId);
        const ok = targets.every(r => action === 'check' ? r.comparison === 'matched'
            : action === 'disable' ? !r.enabled : !r.enabled || r.status === 'healthy');
        const message = {check:'线上映射与版本一致', disable:'本机同步已暂停', enable:'已启用本机同步', sync:'已同步启用的店铺'};
        this.notification.add(ok ? message[action] : '请查看店铺状态和最近记录', {type:ok ? 'success' : 'warning'});
    }
    tokenAction(action, shopId=null) {
        return this.perform(() => this.readTokens(action, shopId));
    }
    tokenTime(value) {
        if (!value) return '—';
        const utc = String(value).replace(' ', 'T');
        return this.screeningTime(/(?:[+-]\d\d:\d\d|Z)$/.test(utc) ? utc : utc + 'Z');
    }
    tokenLabel(status) {
        return ({
            healthy:'正常', disabled:'本机已暂停', expired:'已过期', expiring:'即将过期', stale:'巡检超时',
            matched:'映射和版本一致', waiting:'待同步', error:'同步失败', identity:'身份不匹配',
            invalid_grant:'需重新授权', invalid_client:'应用配置错误', unauthorized:'访问令牌无效',
            version_regression:'线上版本回退', version_conflict:'同版本凭据冲突', missing_source:'线上店铺未启用',
            pending:'线上刷新待确认', unknown:'刷新结果待核对', unverified:'等待平台核验',
            source_expiring:'线上令牌即将过期', source_unavailable:'线上暂不可用',
        })[status] || status;
    }
    tokenBadge(status) {
        if (['healthy','matched'].includes(status)) return 'succeeded';
        if (status === 'disabled') return '';
        return ['waiting','expiring','stale','unverified','pending'].includes(status) ? 'waiting' : 'failed';
    }
    screeningTime(value) {
        if (!value) return '当次未保存';
        return new Intl.DateTimeFormat('zh-CN', {
            dateStyle:'short', timeStyle:'medium', timeZone:'Asia/Shanghai', hour12:false,
        }).format(new Date(value));
    }
    screeningDiagnosticLabel(reason) {
        return ({
            variant_identity_unverified:'变体身份无法核实', variant_stock_unknown:'变体库存缺失',
            variant_size_unknown:'变体尺码无法核实',
        })[reason] || '筛选证据待核实';
    }
    filterScreening() {
        this.state.screeningPage = 0;
        return this.refresh();
    }
    pageScreening(delta) {
        this.state.screeningPage += delta;
        return this.refresh();
    }
    openBatch(batchId) {
        this.back();
        this.state.batch = Number(batchId);
        this.state.section = 'cases';
        this.state.query = '';
        this.state.shop = '';
        this.state.site = '';
        this.state.status = '';
        this.state.screeningShowCases = false;
        this.state.screeningQuery = '';
        this.state.screeningDisposition = '';
        this.state.screeningPage = 0;
        return this.filter();
    }
    back() { this.navigationVersion++; this.state.detail=null; this.state.preview=null; this.state.modal=''; this.state.shippingPlan=null; this.state.shippingSku=''; }
    backToList() {
        this.back();
        if (this.state.section === 'cases' && this.state.batch && !this.screeningResult) return this.refresh();
    }
    async open(id) {
        if (this.state.loading) return;
        const version = ++this.navigationVersion;
        const current = () => !this.disposed && this.navigationVersion === version;
        return this.perform(async () => {
            let detail;
            try { detail = await this.rpc('workbench_detail',[id]); } catch (error) { if (current()) throw error; return; }
            if (!current()) return;
            this.state.detail=detail; this.state.tab=detail.collection ? 'tasks' : 'snapshot'; this.state.selections={}; this.state.preview=null;
        },null,true);
    }
    async openPatrolCase(shopId, caseId) {
        if (!caseId || this.state.section !== 'patrol' || this.state.selection !== shopId) return;
        await this.navigate('cases');
        if (!this.disposed && this.state.section === 'cases' && this.state.selection === shopId) await this.open(caseId);
    }
    openPatrolReview(lineId,caseId,line) {
        if (this.state.section !== 'patrol' || (line && (line.id !== lineId || line.shop_id !== this.state.selection))) return;
        return this.navigate('review',line || {id:lineId});
    }
    async navigate(section,reviewLine) {
        if (this.state.bulkBusy || this.state.garments?.bindingWriting) return;
        this.state.bulkOpen=false;
        this.state.returnRun=false;
        this.back(); this.state.reviewLine=reviewLine; this.state.section=section; this.state.status=''; this.state.page=0; return this.refresh(); }
    async page(delta) { this.state.page += delta; return this.refresh(); }
    async createForm() {
        this.state.variantForm={shop_id:Number.isInteger(this.state.selection)?String(this.state.selection):'',item_id:'',batch_name:''};this.state.variantShops=[];this.state.variantPreview=null;this.state.variantSelection=[];this.state.variantResults=null;this.state.modal='variant-create';
        return this.perform(async()=>{const shops=await this.rpc('workbench_variant_shops',[]);if(this.state.modal==='variant-create')this.state.variantShops=shops;});
    }
    manualCreateForm() {
        const store=this.state.scope?.stores.find(s=>s.id===this.state.selection);
        this.state.form = {shop:store?.name || '',item_id:'',title:'',site_id:store?.site || 'MLM',seller_sku:'',available_quantity:'',image_url:'',batch_name:''}; this.state.modal='create'; }
    variantItemId(value) { const id=String(value || '').trim().toUpperCase();return /^[0-9]+$/.test(id) ? 'MLM'+id : id; }
    async readVariants() {
        const f=this.state.variantForm, shop=Number(f.shop_id), id=this.variantItemId(f.item_id);
        if (!shop || !id) return;
        this.state.variantPreview=null;this.state.variantSelection=[];
        return this.perform(async()=>{const p=await this.rpc('workbench_variant_preview',[shop,id]);if(this.state.modal==='variant-create' && this.state.variantForm===f && Number(f.shop_id)===shop && this.variantItemId(f.item_id)===id){this.state.variantPreview=p;this.state.variantSelection=p.item.groups.filter(g=>g.selectable).map(g=>g.key);}});
    }
    toggleVariant(key) { this.state.variantSelection=this.state.variantSelection.includes(key) ? this.state.variantSelection.filter(k=>k!==key) : [...this.state.variantSelection,key]; }
    toggleAllVariants() { const keys=(this.state.variantPreview?.item.groups || []).filter(g=>g.selectable).map(g=>g.key);this.state.variantSelection=keys.every(k=>this.state.variantSelection.includes(k)) ? [] : keys; }
    async syncVariantResult(row) {
        try { const detail=await this.rpc('workbench_detail',[row.case_id]);await this.rpc('workbench_archive_snapshot_gallery',[row.case_id,detail.revision]);row.synced=true;row.error=''; }
        catch (error) { row.synced=false;const message=error?.data?.message || error?.message;row.error='原图同步失败：' + (typeof message === 'string' ? message.slice(0,300) : '请查看记录并重试'); }
    }
    async createVariants() {
        const p=this.state.variantPreview, f=this.state.variantForm, keys=[...this.state.variantSelection];if(!p || !keys.length)return;
        return this.perform(async()=>{const rows=await this.rpc('workbench_variant_create',[p.shop_id,p.item.item_id,p.digest,keys,f.batch_name || '']);let results=rows.map(r=>({...r,synced:false,error:''}));if(this.state.modal==='variant-create' && this.state.variantForm===f){this.state.variantResults=results;results=this.state.variantResults;}for(const row of results)await this.syncVariantResult(row);await this.load();});
    }
    async retryVariantSync(row) { return this.perform(async()=>{await this.syncVariantResult(row);}); }
    async openVariantCase(id) { this.state.modal='';await this.open(id); }
    async splitVariantForm() {
        const detail=this.state.detail;
        if(!detail?.snapshot?.payload?.item_id)return;
        await this.createForm();
        if(this.state.modal==='variant-create') {
            this.state.variantForm.shop_id=detail.shop_id ? String(detail.shop_id) : '';
            this.state.variantForm.item_id=detail.snapshot.payload.item_id;
            if(detail.shop_id)await this.readVariants();
        }
    }
    snapshotForm() { this.state.form = {...this.state.detail.snapshot.payload}; this.state.form.available_quantity ??= ''; this.state.modal='snapshot'; }
    snapshotImageForm() {
        this.snapshotImageReadGeneration = (this.snapshotImageReadGeneration || 0) + 1;
        this.state.sourceImageContext = {version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        this.state.form = {}; this.state.modal='snapshot-image';
    }
    async saveSnapshotImage() {
        const context=this.state.sourceImageContext;
        if (!context || !this.contextMatches(context) || !this.state.form.image_data) return;
        const data=this.state.form.image_data, mime=this.state.form.image_mime;
        return this.perform(async()=>{
            const detail=await this.rpc('workbench_snapshot_source_image',[context.case_id,data,mime,context.revision]);
            if (!this.contextMatches(context)) return;
            this.state.detail=detail; this.state.modal=''; this.state.selections={}; this.state.preview=null;
        }, '源图已绑定到新快照');
    }
    async readSnapshotImage(event) {
        const context=this.state.sourceImageContext, file=event.target.files[0];
        const generation=this.snapshotImageReadGeneration = (this.snapshotImageReadGeneration || 0) + 1;
        this.state.form.image_data='';
        if (!context || !file) return;
        if(file.size > 8*1024*1024) { this.state.error='图片不得超过 8 MiB'; return; }
        const data=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=reject;reader.readAsDataURL(file);});
        if (this.snapshotImageReadGeneration !== generation || this.state.sourceImageContext !== context || !this.contextMatches(context) || this.state.modal !== 'snapshot-image') return;
        this.state.form.image_data=data; this.state.form.image_mime=file.type;
    }
    async saveProduct() {
        await this.perform(async () => {
            const form = {...this.state.form};
            if (form.available_quantity !== '') form.available_quantity = Number(form.available_quantity);
            this.state.detail = await this.rpc(this.state.modal === 'create' ? 'workbench_create' : 'workbench_snapshot', this.state.modal === 'create' ? [form] : [this.state.detail.id, form]);
            this.state.modal=''; this.state.tab='snapshot'; await this.load();
        }, '商品快照已保存');
    }
    async syncSnapshotGallery() {
        const detail = this.state.detail;
        if (!detail?.snapshot || detail.collection) return;
        const context = {version:this.navigationVersion, case_id:detail.id, revision:detail.revision};
        return this.perform(async () => {
            await this.rpc('workbench_archive_snapshot_gallery', [context.case_id, context.revision]);
            if (this.contextMatches(context)) await this.load();
        });
    }
    collectionForm() {
        this.state.form={name:'',source_sku:'',source_url:'',source_mode:'existing',garment:'',search_audience:'',visual_selection:true,card_only_acceptance:false,platform:'mercado-libre-mx',min_sold:500,min_reviews:50,min_rating:4.1,result_limit:15};
        this.state.collectionResults=null;this.state.collectionSelected=null;this.state.collectionRequestKey=globalThis.crypto.randomUUID().replaceAll('-','');
        this.state.collectionRequestPayload=null;this.state.modal='collection';
    }
    async collectionFromOriginal() {
        const {id, snapshot} = this.state.detail;
        const version = this.navigationVersion;
        await this.perform(async () => {
            const image = await this.rpc('workbench_collection_original', [id, snapshot.id]);
            if (this.disposed || this.navigationVersion !== version) return;
            this.collectionForm();
            const {platform, min_sold, result_limit} = snapshot.payload.collection_config;
            Object.assign(this.state.form, image, {source_mode:'manual', platform, min_sold, result_limit,
                source_sku:snapshot.payload.source_sku, source_url:snapshot.payload.source_url || '',
                garment:snapshot.payload.garment || '', search_audience:snapshot.payload.search_audience || ''});
        });
    }
    collectionSourceMode(mode) {
        this.state.form.source_mode=mode;this.state.collectionResults=null;this.state.collectionSelected=null;
        for (const k of ['source_case_id','source_snapshot_id','source_revision','source_artifact_id','image_data','image_mime']) delete this.state.form[k];
    }
    collectionIdChanged(event) {
        this.state.form.source_sku=event.target.value;this.state.form.source_url='';this.state.collectionResults=null;this.state.collectionSelected=null;
        for (const k of ['source_case_id','source_snapshot_id','source_revision','source_artifact_id']) delete this.state.form[k];
    }
    async searchCollectionSource(page=0) {
        const form=this.state.form, id=String(form.source_sku || '').trim(), version=this.navigationVersion;
        if (!id) { this.state.error='请输入源商品 ID'; return; }
        this.state.collectionSelected=null;
        for (const k of ['source_case_id','source_snapshot_id','source_revision','source_artifact_id']) delete form[k];
        return this.perform(async()=>{
            const result=await this.rpc('workbench_collection_source_search',[id,page]);
            if (this.disposed || this.navigationVersion!==version || this.state.modal!=='collection' || this.state.form!==form || String(form.source_sku || '').trim()!==id) return;
            this.state.collectionResults=result;this.state.collectionSelected=null;
            if (result.total===1 && result.rows.length===1) this.selectCollectionSource(result.rows[0]);
        });
    }
    selectCollectionSource(row) {
        this.state.collectionSelected=row;
        Object.assign(this.state.form,{source_sku:row.item_id,source_case_id:row.case_id,source_snapshot_id:row.snapshot_id,source_revision:row.revision,source_url:row.source_url || '',source_artifact_id:row.images?.[0]?.artifact_id || false});
    }
    selectCollectionImage(id) { this.state.form.source_artifact_id=id; }
    applyCollectionFilters() { this.state.collectionApplied = {...this.state.collectionFilters}; }
    resetCollectionFilters() { this.state.collectionFilters = {query:'',platform:''}; this.state.collectionApplied = {}; }
    productImages(value) { return productSourceImages(value); }
    productImage(image) { return image?.artifact_id ? this.libraryImage(image) : this.safeUrl(image?.url); }
    validImageArtifactId(id) { return Number.isSafeInteger(id) && id > 0; }
    collectionSourceImage(row) {
        const id = row.snapshot?.source_image_artifact_ids?.[0];
        if (!/^[1-9][0-9]*$/.test(String(id || '')) || !Number.isSafeInteger(Number(id))) return '';
        return this.libraryImage({artifact_id:Number(id)});
    }
    collectionPlatform(row) { return ({'shein-us':'SHEIN US','mercado-libre-mx':'Mercado Libre México'})[row.snapshot?.collection_config?.platform] || '未记录'; }
    get collectionGroups() {
        const groups = new Map();
        const filters = this.state.collectionApplied || {};
        const query = String(filters.query || '').trim().toLowerCase();
        for (const row of this.state.collections || []) {
            const snapshot = row.snapshot || {};
            if (query && ![row.id, row.name, snapshot.source_sku, snapshot.garment].some(v => String(v || '').toLowerCase().includes(query))) continue;
            if (filters.platform && snapshot.collection_config?.platform !== filters.platform) continue;
            const source = String(row.snapshot?.source_sku || '').trim();
            const company = Array.isArray(row.company_id) ? row.company_id[0] : row.company_id;
            const key = source && company ? `company:${company}:source:${source}` : `case:${row.id}`;
            if (!groups.has(key)) groups.set(key, {key, source:source || '未知', company:row.company_name || (company ? `公司 #${company}` : '公司未知'), records:[]});
            groups.get(key).records.push(row);
        }
        return [...groups.values()];
    }
    async readGarment(event) {
        const generation = this.garmentReadGeneration = (this.garmentReadGeneration || 0) + 1;
        const form = this.state.form, modal = this.state.modal, version = this.navigationVersion, context = this.state.libraryContext;
        form.image_data='';
        const file=event.target.files[0]; if (!file) return;
        if(file.size > 8*1024*1024) { this.state.error='图片不得超过 8 MiB'; return; }
        const data=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=reject;reader.readAsDataURL(file);});
        if (this.disposed || this.garmentReadGeneration !== generation || this.state.modal !== modal || this.state.form !== form || this.navigationVersion !== version || (modal === 'library-select' && (this.state.libraryContext !== context || !context || !this.contextMatches(context)))) return;
        form.image_data=data;form.image_mime=file.type;
        return {data, mime:file.type};
    }
    async saveCollection(start=false) {
        const version=this.navigationVersion, sourceForm=this.state.form;
        const current=()=>!this.disposed && this.navigationVersion===version && this.state.modal==='collection' && this.state.form===sourceForm;
        await this.perform(async()=>{
            const form=collectionSubmission(this.state.form);
            const fingerprint=JSON.stringify(form);
            if (this.state.collectionRequestPayload && this.state.collectionRequestPayload!==fingerprint) throw new Error('上次创建结果尚未确认，请恢复原内容后重试，或关闭并重新填写');
            this.state.collectionRequestPayload=fingerprint;
            const detail=await this.rpc('workbench_collection_create_request',[this.state.collectionRequestKey,form]);
            if (start) {
                try {
                    const result=await this.rpc('workbench_collection_start',[detail.id,detail.snapshot.id,detail.revision]);
                    if (current()) this.state.collectionStartStatus={case_id:detail.id,snapshot_id:detail.snapshot.id,message:result?.message || ''};
                } catch(error) {
                    if (current()) { this.state.detail=detail;this.state.modal='';this.state.tab='tasks';await this.load(); }
                    throw new Error('采集记录已保存，但启动失败：'+(error.data?.message || error.message || '请重试启动'));
                }
            }
            if (current()) { this.state.detail=detail;this.state.modal='';this.state.tab='tasks';await this.load(); }
        }, start ? '采集记录已保存，执行状态请查看任务列表' : '采集记录已保存');
    }
    async refreshKeywordJobs() {
        if (this.disposed || this.state.section !== 'keywords' || this.state.detail) return;
        const request = this.keywordRequest = (this.keywordRequest || 0) + 1;
        const scope = this.libraryScope(), navigation = this.navigationVersion;
        if (this.keywordScope !== scope) {
            this.keywordScope = scope;
            this.state.keywordJobs = [];
            this.state.keywordError = '';
        }
        const current = () => !this.disposed && this.keywordRequest === request && !this.state.detail &&
            this.navigationVersion === navigation && this.libraryScope() === scope;
        try {
            const jobs = await this.rpc('workbench_keyword_jobs', []);
            if (!current()) return;
            this.state.keywordJobs = jobs;
            this.state.keywordError = '';
        } catch (error) {
            if (!current()) return;
            if (error.data?.name === 'odoo.exceptions.AccessError') this.state.keywordJobs = [];
            this.state.keywordError = error.data?.message || '刷新中断，5 秒后自动重试';
        }
    }
    async submitKeyword() {
        const form = this.state.keywordForm;
        const config = {...form, query:form.query.trim(), min_sold:Number(form.min_sold), result_limit:Number(form.result_limit)};
        const signature = JSON.stringify([this.state.data?.company_id, config]);
        return this.perform(async () => {
            if (this.pendingKeyword?.signature !== signature) this.pendingKeyword = {signature, key:crypto.randomUUID()};
            await this.rpc('workbench_keyword_submit', [config, this.pendingKeyword.key]);
            this.pendingKeyword = null;
            if (this.state.keywordForm.query.trim() === config.query) this.state.keywordForm.query = '';
            await this.refreshKeywordJobs();
        }, '搜索词已加入采集队列');
    }
    async keywordAction(job, action) {
        return this.perform(async () => {
            const result = await this.rpc('workbench_keyword_action', [job.id, action]);
            await this.refreshKeywordJobs();
            if (action === 'retry_failed') {
                this.notification.add(result ? `批次 #${job.id} 已将 ${result} 件失败商品重新排队` : `批次 #${job.id} 没有可重试的失败商品`,
                    { type: result ? 'success' : 'info' });
            }
        });
    }
    async previewDetailLink() {
        const url = this.state.detailLinkUrl.trim();
        if (!url) return;
        try {
            const target = await this.rpc('workbench_detail_link_preview', [url]);
            if (this.state.detailLinkUrl.trim() === url) {
                const site = target.platform === 'temu' ? 'Temu' : target.platform === 'shein-us' ? 'SHEIN 美国站' : target.platform === 'shein-mx' ? 'SHEIN 墨西哥站' : '美客多墨西哥站';
                this.state.detailLinkPreview = [site, target.item, target.listing].filter(Boolean).join(' · ');
            }
        } catch (error) {
            if (this.state.detailLinkUrl.trim() === url) this.state.detailLinkPreview = error.data?.message || error.message;
        }
    }
    async refreshDetailLinkJobs() {
        if (this.disposed || this.state.section !== 'detailLinks' || this.state.detail) return;
        const request = this.linkRequest = (this.linkRequest || 0) + 1;
        const generation = this.loadGeneration, navigation = this.navigationVersion;
        const company = this.state.data?.company_id;
        if (company !== this.linkCompany) {
            this.linkCompany = company;
            this.state.detailLinkJobs = [];
            this.state.detailLinkError = '';
        }
        const current = () => !this.disposed && request === this.linkRequest &&
            generation === this.loadGeneration && navigation === this.navigationVersion &&
            this.state.section === 'detailLinks' && !this.state.detail && company === this.state.data?.company_id;
        try {
            const jobs = await this.rpc('workbench_detail_link_jobs', []);
            if (!current()) return;
            this.state.detailLinkJobs = jobs;
            this.state.detailLinkError = '';
        } catch (error) {
            if (!current()) return;
            if (error.data?.name === 'odoo.exceptions.AccessError') this.state.detailLinkJobs = [];
            this.state.detailLinkError = error.data?.message || '任务列表刷新中断，5 秒后自动重试。';
        }
    }
    async submitDetailLink() {
        const url = this.state.detailLinkUrl.trim();
        return this.perform(async () => {
            if (this.pendingLink?.url !== url) this.pendingLink = {url, key: crypto.randomUUID()};
            await this.rpc('workbench_detail_link_submit', [url, this.pendingLink.key]);
            this.pendingLink = null;
            this.state.detailLinkUrl = '';
            this.state.detailLinkPreview = '';
            await this.refreshDetailLinkJobs();
        }, '商品链接已加入采集队列');
    }
    async detailLinkAction(job, action) {
        return this.perform(async () => {
            await this.rpc('workbench_detail_link_action', [job.id, action]);
            await this.refreshDetailLinkJobs();
        });
    }
    newGarments() {
        return {enabled:false, can_edit:false, page:garmentScope(), picker:garmentScope(),
            jobs:[], files:[], uploading:false, draft:{url:''}, link:null, pending:[]};
    }
    async startWorkbench(location) {
        if (this.storeService) {
            const scope = await this.rpc('workbench_store_scope', []);
            if (this.disposed) return;
            this.state.scope = scope;
            if (scope.enabled) {
                this.unregisterStore = this.storeService.registerWorkbenchSwitch?.((id,commit)=>this.switchStore(id,commit));
                const id=this.storeService.selection;
                this.state.selection=id==='unassigned'||scope.stores.some(store=>store.id===id) ? id : 'choose';
                this.setStoreKeys();
                let saved;
                try { saved=JSON.parse(sessionStorage.getItem(this.locationKey)); } catch {}
                location=workbenchLocation(saved);
                Object.assign(this.state,workbenchListPosition(saved?.list),{shop:''});
                this.initialScrollTop=location.scrollTop;
            }
        }
        const capabilities = this.rpc('workbench_garment_capabilities', []).then(result => {
            if (!this.disposed) Object.assign(this.state.garments, result);
        }).catch(() => {
            if (!this.disposed) this.notification.add('公司图库暂时不可用，请重新加载工作台。', {type:'warning'});
        });
        if (location.section === 'garments') {
            await capabilities;
            if (!this.state.garments.enabled) location = workbenchLocation(null);
        }
        await Promise.all([capabilities, this.restoreWorkbenchLocation(location)]);
    }
    // Keep independent sequences for jobs, lists and detail. A new picker instance invalidates both reads.
    garmentRequest(scope, key) {
        const list = this.state.garments[scope];
        const sequence = list[key] = (list[key] || 0) + 1;
        const context = () => JSON.stringify([this.navigationVersion, this.state.section, this.user?.activeCompany?.id,
            this.state.data?.company_id, this.state.data?.company, this.state.detail?.id,
            this.state.detail?.revision, this.state.detail?.snapshot?.id,
            scope !== 'page' || key === 'detailRequest' ? this.state.modal : null]);
        const start = context();
        return () => !this.disposed && this.state.garments[scope] === list && list[key] === sequence && start === context();
    }
    garmentError(error) {
        const message = error.data?.message || error.message || '公司图库加载失败，请重试';
        this.notification.add(message, {type:'danger'});
    }
    get garmentBindingStores() {
        return bindingStores(this.state.scope);
    }
    openLibraryBindings(entry) {
        this.state.bindingEntry = entry;
        this.state.modal = 'library-binding';
    }
    libraryBindingsChanged(total) {
        this.state.bindingEntry.binding_count = total;
    }
    openGarmentBindings(id) {
        this.state.garments.bindingId = id;
        this.state.modal = 'garment-binding';
    }
    bindingsChanged() {
        const list = this.state.garments.page;
        return this.loadGarments(list.page,list.applied);
    }
    async loadGarments(page, filters, scope='page') {
        const list = this.state.garments[scope];
        const current = this.garmentRequest(scope,'pageRequest');
        const applied = {...filters};
        if (applied.bindingShopId) applied.bindingShopId = Number(applied.bindingShopId);
        else delete applied.bindingShopId;
        if (applied.bindingItemId) applied.bindingItemId = applied.bindingItemId.trim().toUpperCase();
        list.fetching = true;
        try {
            const result = await this.rpc('workbench_garments',[applied,page]);
            if (current()) Object.assign(list, result, {applied});
        } catch (error) { if (current()) this.garmentError(error); }
        if (!current()) return;
        list.fetching = false;
        // A terminal poll can arrive after the server read this page but before the response.
        if (list.refreshAfterFetch) {
            list.refreshAfterFetch = false;
            await this.loadGarments(list.page,list.applied,scope);
        }
    }
    filterGarments(scope, reset=false) {
        const list = this.state.garments[scope];
        if (reset) list.filters = garmentScope().filters;
        return this.loadGarments(0,list.filters,scope);
    }
    garmentPages(list) {
        const count = Math.ceil(list.total / list.limit);
        const first = Math.max(0, Math.min(list.page - 2, count - 5));
        return {count, numbers:Array.from({length:Math.min(5,count)}, (_,i) => first+i)};
    }
    async goToGarmentPage(scope,page) {
        const list = this.state.garments[scope];
        if (page < 0 || page >= this.garmentPages(list).count || page === list.page) return;
        await this.loadGarments(page,list.applied,scope);
        if (!this.disposed && list.page === page) {
            document.querySelector(`.mw-garment-${scope}`)?.scrollIntoView({block:'start'});
        }
    }
    async openGarment(id, scope='page') {
        const g = this.state.garments, list = g[scope];
        if (scope === 'page') {
            if (g.uploading) return;
            this.state.modal = 'garment-detail';
            g.files = [];
        }
        if (scope === 'picker') {
            const previous = list.detail ? (list.selected.length && list.detail.id) : g.mix?.company?.id;
            if (previous && previous !== id && !this.confirmGarmentSwitch()) return;
            list.reading = true;
        } else Object.assign(list,{detail:null,selected:[],zoom:null,video:null});
        await this.readGarmentDetail(id,scope);
    }
    async openGarmentVideo(id, download=false) {
        const list = this.state.garments.page, detail = list.detail;
        if (this.state.modal !== 'garment-detail' || !detail?.videos?.some(row => row.id === id)) return;
        const active = this.garmentRequest('page',download ? 'downloadRequest' : 'videoRequest');
        const current = () => active() && this.state.modal === 'garment-detail'
            && list.detail?.id === detail.id && list.detail.videos?.some(row => row.id === id);
        if (!download) list.video = {id, loading:true};
        try {
            const result = await this.rpc('workbench_garment_video',[detail.id,id,download]);
            if (!current()) return;
            const url = this.safeUrl(result.url);
            if (!url) throw new Error('商品视频暂不可用，请稍后重试');
            if (download) {
                const link = document.createElement('a');
                link.href = url;
                link.download = 'product-video.mp4';
                link.rel = 'noreferrer';
                link.click();
            } else {
                list.video = {id, url, cover:this.safeUrl(result.cover_url)};
            }
        } catch (error) {
            if (!current()) return;
            if (!download) list.video = null;
            this.garmentError(error);
        }
    }
    stopTrackingUnavailableGarment(id,error) {
        if (['odoo.exceptions.AccessError','odoo.exceptions.MissingError'].includes(error.data?.name)
            || error.data?.message === '公司图库记录不存在') {
            const g = this.state.garments;
            g.pending = g.pending.filter(other => other !== id);
            return true;
        }
        return false;
    }
    async readGarmentDetail(id,scope='page') {
        const g = this.state.garments, list = g[scope];
        const current = this.garmentRequest(scope,'detailRequest');
        try {
            const detail = await this.rpc('workbench_garment_detail',[id]);
            if (!current() || detail.id !== id) return;
            if (scope === 'picker') {
                const company = g.mix?.company;
                list.browsing = false;
                list.changed = company?.id === id && company.version_id !== detail.version_id;
                if (list.changed) {
                    // Cancel restores the confirmed choices, but cannot make their old version current.
                    company.expired = true;
                    Object.assign(g.mix,{preview:null,busy:false,retry:''});
                }
                if (list.detail?.id !== id || list.detail.version_id !== detail.version_id) {
                    list.selected = company?.id === id && !list.changed ? company.lines.map(line => line.id) : [];
                }
                list.zoom = null;
            } else if (list.detail?.version_id !== detail.version_id) {
                list.selected = [];
                list.zoom = null;
            }
            list.detail = detail;
            if (scope === 'page') {
                g.pending = g.pending.filter(other => other !== id);
                if (detail.uploads.some(row => row.state === 'waiting_cos')) g.pending.push(id);
            }
            return detail;
        } catch (error) {
            if (current()) {
                if (scope === 'page' && (this.stopTrackingUnavailableGarment(id,error) || !list.detail)) this.state.modal = '';
                this.garmentError(error);
            }
        } finally {
            if (scope === 'picker' && current()) list.reading = false;
        }
    }
    toggleGarmentLine(scope,id) {
        const list = this.state.garments[scope];
        list.selected = list.selected.includes(id) ? list.selected.filter(value => value !== id) : [...list.selected,id];
    }
    keywordSort(platform, code) {
        return (platform === 'shein-mx' ? {popular:'Más populares',rated:'Mejor valorados'}
            : {default:'首页',popular:'Most Popular',rated:'Top Rated'})[code];
    }
    garmentPlatform(site) {
        return ({temu:'Temu','shein-us':'SHEIN US','shein-mx':'SHEIN México','mercado-libre-mx':'Mercado Libre México'})[site] || '未知';
    }
    garmentStatus(status) {
        return ({waiting_color:'待重试入库',waiting:'等待验证',waiting_cos:'等待 COS 核验',done:'已完成',superseded:'已被新批次替代',uploading:'上传中',pending:'等待上传'})[status]
            || this.label(status) || '未知';
    }
    garmentPrice(row) { return garmentPrice(row); }
    imageMaps() {
        const {garments, detail, libraryPicker, libraryMain} = this.state;
        return [garments?.page?.media, garments?.page?.detail?.media, garments?.picker?.media,
            garments?.picker?.detail?.media, detail?.media, libraryPicker?.media, libraryMain?.media].filter(Boolean);
    }
    mediaUrl(id, size) {
        for (const media of this.imageMaps()) {
            if (media[id]?.[size]) return media[id][size];
        }
        return `/optimization/media/${id}/${size}`;
    }
    garmentThumb(id) { return this.validImageArtifactId(id) ? this.mediaUrl(id, 300) : ''; }
    garmentZoom(line) { return this.validImageArtifactId(line?.artifact_id) ? this.mediaUrl(line.artifact_id, 800) : ''; }
    canCancelGarmentJob(state) {
        return ['queued','running','waiting','waiting_cos','waiting_color','failed'].includes(state);
    }
    get garmentPolling() {
        const g = this.state.garments;
        return !this.disposed && this.state.section === 'garments' && (g.pending.length > 0 ||
            g.jobs.some(job => ['queued','running','waiting','waiting_cos'].includes(job.state)));
    }
    async loadGarmentJobs() {
        const current = this.garmentRequest('page','jobsRequest');
        const g = this.state.garments;
        try {
            const jobs = await this.rpc('workbench_garment_jobs',[]);
            if (!current()) return;
            const changed = jobs.length !== g.jobs.length || jobs.some((job,i) => job.id !== g.jobs[i]?.id || job.state !== g.jobs[i]?.state);
            g.jobs = jobs;
            return changed;
        } catch (error) { if (current()) this.garmentError(error); }
    }
    async pollGarments() {
        const g = this.state.garments, list = g.page;
        const current = this.garmentRequest('page','pollRequest');
        const changed = await this.loadGarmentJobs();
        if (!current() || this.state.loading || g.uploading) return;
        const detail = this.state.modal === 'garment-detail' && list.detail;
        const pending = [...g.pending];
        if (detail && (changed || pending.includes(detail.id))) await this.readGarmentDetail(detail.id);
        // Closed dialogs may still have files waiting for COS. Stop following each record on completion.
        for (const id of pending) {
            if (!current() || this.state.loading || g.uploading) return;
            if (id === detail?.id) continue;
            try {
                const result = await this.rpc('workbench_garment_detail',[id]);
                if (current() && !result.uploads.some(row => row.state === 'waiting_cos')) {
                    g.pending = g.pending.filter(other => other !== id);
                }
            } catch (error) {
                if (!current()) return;
                // Forget confirmed access loss. Keep transient failures eligible for the next poll.
                if (this.stopTrackingUnavailableGarment(id,error)) this.garmentError(error);
            }
        }
        if (current() && (changed || pending.length)) {
            if (list.fetching) list.refreshAfterFetch = true;
            else await this.loadGarments(list.page,list.applied);
        }
    }
    async refreshGarments() {
        const g = this.state.garments, list = g.page;
        await Promise.all([this.loadGarments(list.page,list.applied), this.loadGarmentJobs(),
            this.state.modal === 'garment-detail' && list.detail ? this.readGarmentDetail(list.detail.id) : null]);
    }
    garmentLinkForm(row) {
        if (!this.state.garments.can_edit || !row?.url) return;
        this.state.garments.link = {url:row.url, row, key:null};
        this.state.modal = 'garment-link';
    }
    async submitGarmentLink() {
        const g = this.state.garments;
        if (this.state.loading || !g.can_edit || this.state.section !== 'garments') return;
        const link = this.state.modal === 'garment-link' ? g.link : !this.state.modal && g.draft;
        if (!link || !link.url.trim()) return;
        const url = link.url.trim();
        if (link.row && url !== link.row.url) return;
        const current = this.garmentRequest('page','submitRequest');
        return this.perform(async () => {
            if (link.sentUrl !== url) Object.assign(link,{sentUrl:url,key:crypto.randomUUID()});
            const args = [url,link.key];
            if (link.row) args.push(link.row.id,link.row.version_id);
            await this.rpc('workbench_garment_collect',args);
            if (!current()) return;
            if (link === g.draft && link.url.trim() === url) g.draft = {url:''};
            if (link === g.link && this.state.modal === 'garment-link') this.state.modal = '';
            await this.refreshGarments();
        });
    }
    async garmentAction(id, action, upload=false) {
        const g = this.state.garments;
        if (!g.can_edit || g.uploading) return;
        return this.perform(async () => {
            const current = this.garmentRequest('page','actionRequest');
            await this.rpc(upload ? 'workbench_garment_upload_action' : 'workbench_garment_action',[id,action]);
            if (current()) await this.refreshGarments();
        });
    }
    confirmGarmentRemoval(count) {
        return window.confirm(`确认删除所选的 ${count} 张图片？仅从当前图库移除，不影响历史版本。`);
    }
    async removeGarments(lineIds) {
        const g = this.state.garments, detail = g.page.detail;
        if (!g.can_edit || g.uploading || this.state.loading || !detail || !lineIds.length || !this.confirmGarmentRemoval(lineIds.length)) return;
        return this.perform(async () => {
            const current = this.garmentRequest('page','actionRequest');
            try { await this.rpc('workbench_garment_remove',[detail.id,detail.version_id,[...lineIds]]); }
            finally { if (current()) await this.refreshGarments(); }
        });
    }
    async readGarmentFile(file) {
        if (!['image/jpeg','image/png','image/webp'].includes(file.type) || file.size > 8*1024*1024) {
            throw Error('请选择不超过 8 MiB 的 JPEG、PNG 或 WebP 图片');
        }
        return new Promise((resolve,reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result.split(',')[1]);
            reader.onerror = () => reject(Error('图片读取失败，请重新选择'));
            reader.readAsDataURL(file);
        });
    }
    async uploadGarments(files, retry=null) {
        const g = this.state.garments, list = g.page;
        if (!g.can_edit || g.uploading || this.state.loading || !list.detail || this.state.modal !== 'garment-detail') return;
        const id = list.detail.id, current = this.garmentRequest('page','uploadRequest');
        g.uploading = true;
        try {
            const start = g.files.length;
            for (const file of files) g.files.push({file,name:file.name,key:crypto.randomUUID(),state:'pending'});
            for (const row of retry ? [retry] : g.files.slice(start)) {
                if (!current()) break;
                row.state = 'uploading';
                try {
                    const data = await this.readGarmentFile(row.file);
                    for (let attempt=0; current(); attempt++) {
                        const version = list.detail.version_id;
                        try {
                            const result = await this.rpc('workbench_garment_upload',[id,version,row.key,data,row.file.type]);
                            if (!current()) return;
                            Object.assign(row,result,{file:null});
                            if (row.state === 'waiting_cos' && !g.pending.includes(id)) g.pending.push(id);
                            break;
                        } catch (error) {
                            if (!current()) return;
                            if (attempt >= 2 || !(error.data?.message || error.message).includes('版本已变化')) throw error;
                            const fresh = await this.readGarmentDetail(id);
                            if (!fresh || fresh.version_id === version) throw error;
                        }
                    }
                } catch (error) {
                    if (current()) Object.assign(row,{state:'failed',message:error.data?.message || error.message});
                }
            }
            if (current()) await this.refreshGarments();
        } finally { g.uploading = false; }
    }
    async viewImportedCandidate(item) {
        return this.perform(async()=>{
            const rows=(await this.rpc('workbench_library',[item.identity.split(':').slice(1).join(':'),''])).rows;
            const entry=rows.find(row=>row.id===item.library_id);
            if (!entry) throw new Error('图库记录不存在或无权访问');
            this.state.librarySelection=entry;this.state.modal='library-detail';
        });
    }
    get filteredLibrary() { return this.state.libraryMain.rows; }
    async readLibraryPage(list, page, filters, current = () => true) {
        try {
            const result = await this.rpc('workbench_library', ['', '', {...filters, withFacets:true}, page * list.pageSize, list.pageSize]);
            return current() ? result : null;
        } catch (error) {
            if (current()) throw error;
            return null;
        }
    }
    currentShippingStoreId() {
        const selection = this.storeSelection && this.storeSelection.enabled ? this.storeSelection.selection : null;
        if (selection && selection !== 'unassigned') return selection;
        return this.state.shippingStores[0] ? this.state.shippingStores[0].id : '';
    }
    async loadShippingData() {
        if (!this.state.shippingStores.length) {
            this.state.shippingStores = await this.orm.searchRead('meli.independent.store', [['state','=','connected']], ['name','site'], {order:'name asc'});
            if (!this.state.shippingFilters.store) {
                this.state.shippingFilters.store = this.currentShippingStoreId();
            }
        }
        const applied = this.state.shippingApplied || {};
        const chosen = applied.store || this.state.shippingFilters.store;
        const shopId = chosen ? Number(chosen) : 0;
        if (!shopId) {
            return {rows: [], total: 0};
        }
        const result = await this.rpc('workbench_shipping_plan_list', [shopId, this.state.shippingPage * this.state.shippingPageSize, this.state.shippingPageSize, (applied.query || '').trim(), applied.status || '', applied.shipping_date || '']);
        if (!result || !result.success) {
            return {rows: [], total: 0};
        }
        return {rows: result.rows || [], total: result.total || 0};
    }
    async loadShipping() {
        const {rows, total} = await this.loadShippingData();
        this.state.shippingRows = rows; this.state.shippingTotal = total;
    }
    applyShippingFilters() { this.state.shippingApplied = {...this.state.shippingFilters}; this.state.shippingPage = 0; return this.perform(() => this.loadShipping()); }
    async shippingPageBy(delta) { this.state.shippingPage += delta; return this.perform(() => this.loadShipping()); }
    resetShippingFilters() { if (this.state.loading) return; this.state.shippingFilters = {store: this.state.shippingStores[0] ? this.state.shippingStores[0].id : '', query: '', status: '', shipping_date: ''}; return this.applyShippingFilters(); }
    shippingShopId() {
        const chosen = this.state.shippingApplied.store || this.state.shippingFilters.store;
        return chosen ? Number(chosen) : (this.state.shippingStores[0] ? this.state.shippingStores[0].id : 0);
    }
    createShippingPlan() {
        const now = new Date();
        const pad = n => String(n).padStart(2, '0');
        const code = String(now.getFullYear()) + pad(now.getMonth() + 1) + pad(now.getDate()) + pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds());
        this.state.shippingCreateForm = {
            name: code,
            plan_name: '',
            store: this.state.shippingFilters.store || this.currentShippingStoreId(),
            shipping_date: new Date().toISOString().slice(0, 10),
            note: '',
        };
        this.state.modal = 'shipping-create';
    }
    async submitShippingPlan() {
        const f = this.state.shippingCreateForm;
        const planName = (f.plan_name || '').trim();
        if (!planName) { this.notification.add('请填写计划名称', {type:'warning'}); return; }
        if (!f.store) { this.notification.add('请选择发货店铺', {type:'warning'}); return; }
        if (!f.shipping_date) { this.notification.add('请选择发货时间', {type:'warning'}); return; }
        return this.perform(async () => {
            const detail = await this.rpc('workbench_shipping_plan_create', [Number(f.store), planName, f.shipping_date, f.note || '', f.name || '']);
            this.state.modal = '';
            this.state.shippingPlan = detail;
            this.state.shippingSku = '';
            this.focusShippingScan();
            return this.loadShipping();
        });
    }
    async deleteShippingPlan(planId) {
        this.state.pendingDeletePlanId = planId;
        this.state.modal = 'shipping-delete';
    }
    async confirmDeleteShippingPlan() {
        const planId = this.state.pendingDeletePlanId;
        this.state.modal = '';
        this.state.pendingDeletePlanId = null;
        if (!planId) return;
        return this.perform(async () => {
            await this.rpc('workbench_shipping_plan_delete', [planId]);
            this.notification.add('发货计划已删除', {type:'success'});
            return this.loadShipping();
        });
    }
    async openShippingPlan(planId) {
        return this.perform(async () => {
            this.state.shippingPlan = await this.rpc('workbench_shipping_plan_detail', [planId]);
            this.state.shippingSku = '';
            this.focusShippingScan();
        });
    }
    backShippingPlans() {
        this.state.shippingPlan = null;
        this.state.shippingSku = '';
        return this.loadShipping();
    }
    focusShippingScan() {
        requestAnimationFrame(() => {
            const input = document.querySelector('.mw-shipping-scan-input');
            if (input) input.focus();
        });
    }
    async scanShippingSku() {
        const sku = (this.state.shippingSku || '').trim();
        if (!sku || !this.state.shippingPlan || this.state.shippingScanBusy) return;
        this.state.shippingScanBusy = true; this.state.error = '';
        try {
            // 本地查重：命中数量 +1、高亮并移到第一行，不调后端、不落库
            const rows = this.state.shippingPlan.rows;
            const existing = rows.find(r => (r.inventory_id || '') === sku);
            if (existing) {
                existing.quantity += 1;
                const index = rows.indexOf(existing);
                if (index > 0) {
                    rows.splice(index, 1);
                    rows.unshift(existing);
                }
                this.state.shippingSku = '';
                this.highlightShippingRow(existing.id);
                return;
            }
            const result = await this.rpc('workbench_shipping_plan_scan', [this.state.shippingPlan.id, sku]);
            if (result && result.success) {
                const line = result.line;
                line.id = this.tempShippingId();
                this.state.shippingPlan.rows.unshift(line);
                this.state.shippingSku = '';
                this.highlightShippingRow(line.id);
            }
        } catch (error) {
            this.state.error = error.data?.message || error.message || '扫码录入失败';
            this.notification.add(this.state.error, { type:'danger' });
        } finally {
            this.state.shippingScanBusy = false;
            this.focusShippingScan();
        }
    }
    async updateShippingLine(lineId, quantity) {
        const q = Number(quantity);
        if (!Number.isInteger(q) || q < 1) {
            this.notification.add('数量必须为不小于 1 的整数', {type:'warning'});
            return;
        }
        const row = this.state.shippingPlan.rows.find(r => r.id === lineId);
        if (row) row.quantity = q;
    }
    async deleteShippingLine(lineId) {
        this.state.shippingPlan.rows = this.state.shippingPlan.rows.filter(r => r.id !== lineId);
    }
    async copyShippingInventory(text) {
        if (!text) return;
        try {
            await navigator.clipboard.writeText(text);
            this.notification.add('已复制 ML代码：' + text, {type:'success'});
        } catch (e) {
            this.notification.add('复制失败，请手动复制', {type:'warning'});
        }
    }
    highlightShippingRow(lineId) {
        this.state.shippingHighlight = lineId;
        const id = lineId;
        setTimeout(() => { if (this.state.shippingHighlight === id) this.state.shippingHighlight = null; }, 1200);
    }
    shippingStats() {
        const rows = (this.state.shippingPlan && this.state.shippingPlan.rows) || [];
        return {
            skuCount: rows.length,
            productCount: rows.reduce((n, r) => n + (Number(r.quantity) || 0), 0),
            totalPrice: rows.reduce((n, r) => n + (Number(r.price) || 0) * (Number(r.quantity) || 0), 0).toFixed(2),
        };
    }
    tempShippingId() {
        this._shippingTempSeq = (this._shippingTempSeq || 0) + 1;
        return 'tmp-' + Date.now() + '-' + this._shippingTempSeq;
    }
    currentShippingItems() {
        return (this.state.shippingPlan.rows || []).map(r => ({
            inventory_id: r.inventory_id || '',
            seller_sku: r.seller_sku || '',
            user_product_id: r.user_product_id || '',
            item_id: r.item_id || '',
            title: r.title || '',
            image_url: r.image_url || '',
            price: r.price,
            site_id: r.site_id || '',
            spec: r.spec || '',
            quantity: r.quantity,
        }));
    }
    async saveShippingPlan() {
        if (!this.state.shippingPlan) return;
        return this.perform(async () => {
            const result = await this.rpc('workbench_shipping_plan_save', [this.state.shippingPlan.id, this.currentShippingItems()]);
            if (result && result.success) {
                this.state.shippingPlan = result.detail;
                this.notification.add('已保存草稿', {type:'success'});
            }
        });
    }
    async pushShippingPlan() {
        if (!this.state.shippingPlan) return;
        this.state.modal = 'shipping-push';
    }
    async confirmPushShippingPlan() {
        if (!this.state.shippingPlan) { this.state.modal = ''; return; }
        return this.perform(async () => {
            const saved = await this.rpc('workbench_shipping_plan_save', [this.state.shippingPlan.id, this.currentShippingItems()]);
            if (!(saved && saved.success)) {
                this.notification.add('保存明细失败，无法推送', {type:'danger'});
                return;
            }
            const result = await this.rpc('workbench_shipping_plan_push', [this.state.shippingPlan.id]);
            if (!(result && result.success)) {
                this.notification.add((result && result.error) || '推送美客多失败', {type:'danger'});
                return;
            }
            this.state.modal = '';
            this.state.shippingPlan = result.detail;
            this.notification.add('推送成功，物流ID：' + result.process_id, {type:'success'});
        });
    }
    async refreshShippingPlan() {
        if (!this.state.shippingPlan) return;
        return this.perform(async () => {
            this.state.shippingPlan = await this.rpc('workbench_shipping_plan_detail', [this.state.shippingPlan.id]);
        });
    }
    toggleShippingSelect(lineId, checked) {
        const set = new Set(this.state.shippingSelection || []);
        if (checked) set.add(lineId); else set.delete(lineId);
        this.state.shippingSelection = [...set];
    }
    toggleAllShippingSelect(checked) {
        this.state.shippingSelection = checked ? (this.state.shippingPlan?.rows || []).map(r => r.id) : [];
    }
    shippingSelectionCount() {
        return (this.state.shippingSelection || []).length;
    }
    allShippingSelected() {
        const rows = (this.state.shippingPlan?.rows || []);
        return rows.length > 0 && (this.state.shippingSelection || []).length === rows.length;
    }
    openShippingLabels() {
        const selected = this.state.shippingSelection || [];
        const rows = (this.state.shippingPlan?.rows || []).filter(r => selected.includes(r.id));
        if (!rows.length) {
            this.notification.add('请先勾选要打印标签的商品', {type:'warning'});
            return;
        }
        this.state.shippingLabelForm = {
            inbound_id: this.state.shippingPlan.process_id || '',
            items: rows.map(r => ({
                inventory_id: r.inventory_id || '',
                title: r.title || '',
                seller_sku: r.seller_sku || '',
                spec: r.spec || '',
                image_url: r.image_url || '',
                quantity: Number(r.quantity) || 1,
            })),
        };
        this.state.modal = 'shipping-labels';
    }
    updateShippingLabelQty(inventoryId, qty) {
        const item = (this.state.shippingLabelForm.items || []).find(i => i.inventory_id === inventoryId);
        if (!item) return;
        const q = Number(qty);
        if (Number.isInteger(q) && q >= 1) item.quantity = q;
    }
    resetShippingLabelQty() {
        for (const item of (this.state.shippingLabelForm.items || [])) {
            item.quantity = 1;
        }
    }
    async printShippingLabels() {
        const form = this.state.shippingLabelForm;
        const items = (form.items || []).filter(i => (i.inventory_id || '') && (Number(i.quantity) || 0) > 0);
        if (!items.length) {
            this.notification.add('请至少选择一件商品', {type:'warning'});
            return;
        }
        if (!(form.inbound_id || '').trim()) {
            this.notification.add('请填写物流ID', {type:'warning'});
            return;
        }
        const result = await this.perform(async () => {
            return await this.rpc('workbench_shipping_plan_labels', [this.state.shippingPlan.id, items, form.inbound_id]);
        });
        if (!result || !result.success || !(result.labels || []).length) {
            return;
        }
        this.renderShippingLabels(result.labels);
    }
    async downloadShippingLabelsWord() {
        const form = this.state.shippingLabelForm;
        const items = (form.items || []).filter(i => (i.inventory_id || '') && (Number(i.quantity) || 0) > 0);
        if (!items.length) {
            this.notification.add('请至少选择一件商品', {type:'warning'});
            return;
        }
        if (!(form.inbound_id || '').trim()) {
            this.notification.add('请填写物流ID', {type:'warning'});
            return;
        }
        const result = await this.perform(async () => {
            return await this.rpc('workbench_shipping_plan_labels_word', [this.state.shippingPlan.id, items, form.inbound_id]);
        });
        if (!result || !result.success || !result.docx_b64) {
            return;
        }
        this.downloadDocx(result.docx_b64, result.filename || 'labels.docx');
    }
    downloadDocx(b64, filename) {
        const byteChars = atob(b64);
        const bytes = new Uint8Array(byteChars.length);
        for (let i = 0; i < byteChars.length; i++) bytes[i] = byteChars.charCodeAt(i);
        const blob = new Blob([bytes], {type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'});
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        link.rel = 'noreferrer';
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
    }
    renderShippingLabels(labels) {
        const parts = [];
        for (const label of labels) {
            const q = Math.max(1, Number(label.quantity) || 1);
            for (let i = 0; i < q; i++) {
                parts.push(`<img src="data:image/png;base64,${label.png_b64}" style="width:${label.width_mm}mm;height:${label.height_mm}mm"/>`);
            }
        }
        const html = `<!doctype html><html><head><meta charset="utf-8"/><style>
            @page { size: auto; margin: 0; }
            body { margin: 0; }
            img { display:block; page-break-after: always; }
        </style></head><body>${parts.join('')}</body></html>`;
        const frame = document.createElement('iframe');
        frame.setAttribute('aria-hidden', 'true');
        frame.style.cssText = 'position:fixed;right:0;bottom:0;width:0;height:0;border:0;';
        document.body.appendChild(frame);
        const win = frame.contentWindow;
        const doc = win.document;
        doc.open();
        doc.write(html);
        doc.close();
        setTimeout(() => {
            try { win.focus(); win.print(); } catch (e) { /* ignore */ }
            setTimeout(() => frame.remove(), 2000);
        }, 250);
    }
    saveLibraryStyle(entry) {
        if (!entry.styleDraft || !this.state.libraryMain.rows.includes(entry)) return;
        return this.perform(async () => {
            await this.rpc('workbench_library_set_style', [entry.id, entry.style_stamp, entry.styleDraft]);
            await this.fetchLibraryPage();
        }, '已保存人工确认的款式');
    }
    setLibraryPage(list, result) {
        Object.assign(list, {
            rows:result.rows, total:result.total, pageSize:result.limit, media:result.media || {},
            styleChoices:result.style_choices || [],
            page:Math.floor(result.offset / result.limit), facets:result.facets || {styles:[], platforms:[]},
        });
    }
    async fetchLibraryPage(list = this.state.libraryMain, page = list.page, filters = list.applied, scroll = false) {
        const scope = this.libraryScope(), version = this.navigationVersion;
        const context = this.state.libraryContext;
        const picker = list === this.state.libraryPicker;
        const request = ++list.requestId;
        const current = () => !this.disposed && request === list.requestId && version === this.navigationVersion &&
            this.libraryScope() === scope && (!picker || (this.state.modal === 'library-select' &&
                this.state.libraryPicker === list && this.state.libraryContext === context && context &&
                this.contextMatches(context) && context.scope === scope));
        const result = await this.readLibraryPage(list, page, filters, current);
        if (!result || !current()) return;
        list.applied = filters;
        this.setLibraryPage(list, result);
        if (scroll && picker) {
            globalThis.document?.querySelector('.mw-library-dialog .mw-library-facets')?.scrollIntoView({block:'start'});
        } else if (scroll) {
            globalThis.document?.querySelector('.meli-workbench .mw-main')?.scrollTo(0, 0);
        }
    }
    applyLibraryFilters(list = this.state.libraryMain) {
        return this.perform(() => this.fetchLibraryPage(list, 0, {...list.applied,
            query:list.draft.query, dateFrom:list.draft.dateFrom, dateTo:list.draft.dateTo}), '', true);
    }
    selectLibraryFacet(list, field, key) {
        return this.perform(() => this.fetchLibraryPage(list, 0, {...list.applied, [field]:key}), '', true);
    }
    resetLibraryFilters(list = this.state.libraryMain) {
        if (this.state.loading) return;
        list.draft = makeLibraryList().draft;
        return this.perform(() => this.fetchLibraryPage(list, 0, {...list.draft}), '', true);
    }
    goToLibraryPage(page, list = this.state.libraryMain) {
        if (page < 0 || page >= list.pageCount || page === list.page) return;
        return this.perform(() => this.fetchLibraryPage(list, page, list.applied, true), '', true);
    }
    async recollectLibrary(entry) {
        return this.perform(async()=>{
            const result = await this.rpc('workbench_library_recollect',[entry.id]);
            this.notification.add(result.reused ? '已复用图片补采任务，等待人工采集' : '已创建图片补采任务，等待人工采集', {type:'success'});
            await this.fetchLibraryPage();
        });
    }
    async importGallery(task) {
        return this.perform(async()=>{await this.rpc('workbench_library_import',[this.state.detail.id,task.id,task.result_hash]);}, '已验证图片已保存到爆款图库');
    }
    libraryGalleryLabel(state) { return libraryGalleryLabel(state); }
    libraryMetadataOrigin(origin) { return libraryMetadataOrigin(origin); }
    libraryImage(image) {
        const size = this.state.modal === 'library-detail' || this.state.librarySelection || this.state.detail ? 800 : 300;
        return this.mediaUrl(image.artifact_id, size);
    }
    libraryScope() {
        return JSON.stringify([this.state.section,this.user?.activeCompany?.id,this.state.data?.company_id,
            this.state.data?.company,this.state.detail?.snapshot?.id]);
    }
    async selectLibrary() {
        const context = {version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision,
            snapshot_id:this.state.detail.snapshot?.id,scope:this.libraryScope()};
        const modal = this.state.modal;
        return this.perform(async () => {
            const picker = makeLibraryList();
            const current = () => !this.disposed && this.contextMatches(context) &&
                context.scope === this.libraryScope() && modal === this.state.modal;
            const result = await this.readLibraryPage(picker, 0, picker.applied, current);
            if (!result || !current()) return;
            this.setLibraryPage(picker, result);
            Object.assign(this.state,{libraryPicker:picker,libraryContext:context,librarySelection:null,libraryIndices:[],
                garmentArtifact:'',modal:'library-select'});
            const g = this.state.garments;
            if (!g?.enabled) return;
            const smart = this.state.detail.styling_modes?.includes('coordinate') === true;
            const originals = [...new Set(this.productImages(this.state.detail.snapshot)
                .map(image => Number(image.artifact_id)).filter(id => this.validImageArtifactId(id)))];
            g.mix = {styling_mode:smart ? 'coordinate' : 'strict',
                allow_restyle:false,allow_fallback:smart,originals,selected:originals,company:null,anchor:null,preview:null,zoom:null,
                key:null,error:'',retry:'',busy:false,previewRequest:0};
        });
    }
    get libraryTargetOffPage() {
        const chosen = this.state.librarySelection;
        return Boolean(chosen && !this.state.libraryPicker.rows.some(row => row.id === chosen.id));
    }
    get libraryRetryPending() {
        return Boolean(this.state.garments?.enabled && this.state.garments.mix?.retry);
    }
    showLibrarySelection() {
        globalThis.document?.querySelector('.mw-library-dialog .mw-library-selected-title')?.scrollIntoView({block:'start'});
    }
    confirmLibraryReplacement() {
        return window.confirm('这会清空已勾选的构图，保留服装参考图。继续吗？');
    }
    clearLibrarySelection() {
        if (this.state.loading || this.libraryRetryPending ||
            (this.state.libraryIndices.length && !this.confirmLibraryReplacement())) return false;
        this.state.librarySelection = null;
        this.state.libraryIndices = [];
        const mix = this.state.garments?.mix;
        if (mix) {
            mix.previewRequest++;
            Object.assign(mix,{preview:null, signature:null, busy:false, key:null, error:'', retry:''});
        }
        return true;
    }
    chooseLibrary(entry) {
        if (this.state.librarySelection?.id === entry.id) return this.showLibrarySelection();
        if (!this.clearLibrarySelection()) return;
        this.state.librarySelection = entry;
        globalThis.requestAnimationFrame?.(() => this.showLibrarySelection());
        if (this.state.garments?.enabled) return this.previewGarmentSelection();
    }
    toggleLibrary(index) {
        if (this.state.loading || this.libraryRetryPending) return;
        const list = this.state.libraryIndices;
        this.state.libraryIndices = list.includes(index) ? list.filter(i => i !== index) : [...list,index];
        if (this.state.garments?.enabled) return this.previewGarmentSelection();
    }
    get garmentContextCurrent() {
        const context = this.state.libraryContext;
        return this.state.garments.enabled && context && this.contextMatches(context)
            && context.scope === this.libraryScope();
    }
    selectOriginals(ids) {
        if (this.state.loading) return;
        const mix = this.state.garments.mix;
        const selected = mix.originals.filter(id => ids.includes(id));
        if (selected.length === mix.selected.length && selected.every((id,i) => mix.selected[i] === id)) return;
        mix.selected = selected;
        return this.setGarmentAnchor(null);
    }
    toggleOriginal(id) {
        const ids = this.state.garments.mix.selected;
        return this.selectOriginals(ids.includes(id) ? ids.filter(value => value !== id) : [...ids,id]);
    }
    async openGarmentPicker() {
        if (this.state.loading || !this.garmentContextCurrent || this.state.modal !== 'library-select') return;
        const g = this.state.garments, company = g.mix.company;
        g.mix.previewRequest++;
        g.picker = garmentScope();
        this.state.modal = 'garment-picker';
        await Promise.all([this.loadGarments(0,g.picker.filters,'picker'),
            company ? this.openGarment(company.id,'picker') : null]);
    }
    confirmGarmentSwitch() {
        return window.confirm('切换颜色记录将清除上一条公司图的勾选，商品原图保持不变。继续吗？');
    }
    cancelGarmentPicker() {
        const g = this.state.garments;
        g.picker = garmentScope();
        this.state.modal = 'library-select';
        if (g.mix.busy) return this.previewGarmentSelection();
    }
    confirmGarmentPicker() {
        const g = this.state.garments, list = g.picker, detail = list.detail;
        if (this.state.modal !== 'garment-picker' || !this.garmentContextCurrent || !detail || list.reading) return;
        const lines = detail.lines.filter(row => list.selected.includes(row.id));
        const company = g.mix.company;
        const unchanged = company ? company.id === detail.id && company.version_id === detail.version_id
            && company.lines.length === lines.length && lines.every((row,i) => company.lines[i].id === row.id)
            : !lines.length;
        if (unchanged) return this.cancelGarmentPicker();
        g.mix.company = lines.length ? {id:detail.id,version_id:detail.version_id,color_name:detail.color_name,lines} : null;
        g.picker = garmentScope();
        this.state.modal = 'library-select';
        return this.setGarmentAnchor(null);
    }
    clearCompanyImages() {
        if (this.state.loading) return;
        this.state.garments.mix.company = null;
        return this.setGarmentAnchor(null);
    }
    setGarmentAnchor(ref) {
        if (this.state.loading) return;
        this.state.garments.mix.anchor = ref;
        return this.previewGarmentSelection();
    }
    changeStyling(mode, allow=false, fallback) {
        const mix = this.state.garments.mix;
        if (this.state.loading || mix.retry || !this.state.detail.styling_modes?.includes(mode)) return;
        // Keep the user's choice while strict mode hides the checkbox. The request
        // builder always sends false for strict mode.
        Object.assign(mix,{styling_mode:mode,allow_restyle:mode === 'coordinate' && allow,
            allow_fallback:fallback ?? mix.allow_fallback ?? true,preview:null,key:null});
        return this.previewGarmentSelection();
    }
    buildGarmentSelection() {
        const {case_id,revision,snapshot_id} = this.state.libraryContext;
        const {selected,company,anchor,styling_mode='coordinate',allow_restyle=false,allow_fallback=true} = this.state.garments.mix;
        const options = this.state.detail?.styling_modes?.includes('coordinate')
            ? {styling_mode,allow_restyle,allow_fallback:styling_mode !== 'strict' && allow_fallback} : {};
        return {case_id,snapshot_id,expected_revision:revision,library_id:this.state.librarySelection.id,
            ...options,indices:[...this.state.libraryIndices],snapshot_ids:[...selected],anchor_ref:anchor,
            garment:company ? {id:company.id,version_id:company.version_id,line_ids:company.lines.map(row => row.id)} : null};
    }
    async previewGarmentSelection() {
        if (!this.garmentContextCurrent || this.state.modal !== 'library-select' || !this.state.librarySelection) return;
        const mix = this.state.garments.mix;
        if (mix.company?.expired) return;
        const selection = this.buildGarmentSelection();
        const signature = JSON.stringify(selection);
        if (signature !== mix.signature) Object.assign(mix,{signature,key:null,retry:''});
        Object.assign(mix,{preview:null,error:'',busy:true});
        const current = this.garmentRequest('mix','previewRequest');
        try {
            const preview = await this.rpc('workbench_garment_preview',[selection]);
            if (current()) mix.preview = preview;
        } catch (error) {
            if (current()) mix.error = error.data?.message || error.message || '预览失败，请重试';
        } finally {
            if (current()) mix.busy = false;
        }
    }
    get garmentBlockers() {
        const {mix,can_edit} = this.state.garments;
        if (!this.garmentContextCurrent || this.state.modal !== 'library-select') return ['商品、快照或公司已变化，请重新打开选图窗口'];
        if (!this.state.librarySelection || !this.state.libraryIndices.length) return ['请选择目标构图'];
        if (mix.company?.expired) return ['公司图库版本已变化，请重新选择或清空公司图'];
        if (mix.error) return [mix.error];
        if (mix.busy) return ['正在核对图片和颜色…'];
        if (!mix.preview || mix.signature !== JSON.stringify(this.buildGarmentSelection())) return ['请重新预览选图'];
        if (!can_edit) return ['当前账号或公司无法提交换装任务，请核对权限和图片存储配置'];
        return mix.preview.blockers;
    }
    async submitGarmentGeneration() {
        if (this.state.loading || this.garmentBlockers.length) return;
        const mix = this.state.garments.mix, selection = this.buildGarmentSelection();
        const current = this.garmentRequest('mix','submitRequest');
        return this.perform(async () => {
            mix.key ||= crypto.randomUUID();
            try {
                await this.rpc('workbench_garment_generate',[selection,mix.key]);
            } catch (error) {
                if (!current()) return;
                if (error.data?.message) Object.assign(mix, {error:error.data.message, retry:''});
                else mix.retry = '提交结果未知。请保留当前选图并重试，系统将复用本次请求。';
                return;
            }
            if (!current()) return;
            this.state.modal = '';
            this.state.tab = 'tasks';
            this.notification.add('所选目标图已冻结计划并逐图加入队列',{type:'success'});
            await this.load();
        });
    }
    garmentUsage(task) { return garmentUsage(task); }
    get garmentArtifacts() { return (this.state.detail?.artifacts || []).filter(a=>a.mime_type?.startsWith('image/') && !a.library_origin_id); }
    async uploadGarment(event) {
        if (this.state.garmentUploadBusy || this.state.loading) return;
        this.state.garmentUploadBusy = true;
        try {
        const context=this.state.libraryContext, form=this.state.form;
        if (!context || this.state.modal !== 'library-select' || !this.contextMatches(context)) return;
        const image=await this.readGarment(event);
        if (!image || this.state.modal !== 'library-select' || this.state.libraryContext !== context || this.state.form !== form || !this.contextMatches(context)) return;
        await this.perform(async()=>{
            const id=await this.rpc('workbench_upload_garment',[context.case_id,image.data,image.mime]);
            if (this.state.modal !== 'library-select' || this.state.libraryContext !== context || !this.contextMatches(context)) return;
            await this.load();
            if (this.state.modal !== 'library-select' || this.state.libraryContext !== context || !this.contextMatches(context)) return;
            this.state.garmentArtifact=String(id);
            this.notification.add('服装参考图已归档', {type:'success'});
        });
        } finally { this.state.garmentUploadBusy = false; }
    }
    async saveLibrarySelection() {
        if (this.state.garmentUploadBusy) return;
        const context=this.state.libraryContext;
        if(!context || this.disposed || this.navigationVersion !== context.version || this.state.detail?.id !== context.case_id) return;
        return this.perform(async()=>{
            await this.rpc('workbench_library_generate',[context.case_id,this.state.librarySelection.id,[...this.state.libraryIndices],[],context.revision]);
            if(!this.contextMatches(context)) return;
            this.state.modal='';this.state.tab='tasks';await this.load();
        }, '所选目标图已冻结计划并逐图加入队列');
    }
    async startCollection() {
        if (this.state.loading || !this.state.detail?.collection || !this.state.detail.snapshot) return;
        const context={version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision,snapshot_id:this.state.detail.snapshot.id};
        const current=()=>this.contextMatches(context) && this.state.detail?.snapshot?.id === context.snapshot_id;
        return this.perform(async()=>{
            let result;
            try { result=await this.rpc('workbench_collection_start',[context.case_id,context.snapshot_id,context.revision]); }
            catch (error) { if (current()) throw error; return; }
            if (!current()) return;
            this.state.tab='tasks';
            try { await this.load(); } catch (error) { if (current()) throw error; return; }
            if (!current()) return;
            this.state.collectionStartStatus={case_id:context.case_id,snapshot_id:context.snapshot_id,message:result?.message || ''};
        });
    }
    async startTitleFlow() {
        const context = {version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        return this.perform(async () => {
            await this.rpc('workbench_title_flow', [context.case_id]);
            if (!this.contextMatches(context)) return;
            this.state.tab='tasks'; await this.load();
        }, '标题优化流程已启动');
    }
    taskForm() { this.state.taskType='product.facts'; this.state.taskValues={site_id:'MLM',language:'es-MX'}; this.state.modal='task'; }
    get taskFields() { return this.state.data?.task_inputs[this.state.taskType] || []; }
    fieldLabel(field) { return ({facts_artifact_id:'商品事实产物',keywords_artifact_id:'关键词研究产物',site_id:'目标站点',reference_item_id:'已选参考商品 ID',selected_variant:'准确的参考 SKU',language:'标题语言',source_artifact_ids:'服装参考图产物',target_artifact_id:'目标构图图产物',generation_plan_id:'生成计划产物',image_artifact_id:'待质检图片产物'})[field] || field; }
    isArtifact(field) { return field.endsWith('_artifact_id') || ['generation_plan_id','source_artifact_ids'].includes(field); }
    artifactsFor(field) {
        const expected = {facts_artifact_id:'product.facts',keywords_artifact_id:'research.keywords'}[field];
        const artifacts = this.state.detail?.artifacts || [];
        if (!expected) return artifacts;
        const idOf = value => Array.isArray(value) ? value[0] : value;
        const current = this.state.detail?.snapshot?.id;
        return artifacts.filter(a => idOf(a.result_snapshot_id) === current && (this.state.detail?.tasks || []).some(t => t.id === idOf(a.result_task_id) && t.task_type === expected && t.state === 'succeeded' && (expected !== 'research.keywords' || t.result?.status !== 'empty')));
    }
    async saveTask() {
        await this.perform(async () => {
            const values = {...this.state.taskValues};
            if (this.state.taskType === 'gallery.collect') values.selected_variant = {seller_sku: values.selected_variant};
            if (values.source_artifact_ids) values.source_artifact_ids = [values.source_artifact_ids];
            await this.rpc('workbench_task',[this.state.detail.id,this.state.taskType,values]); this.state.modal=''; this.state.tab='tasks'; await this.load();
        }, '任务已加入队列，等待具备能力的 Worker');
    }
    async control(task, operation) { return this.perform(async () => {await this.rpc('workbench_control',[this.state.detail.id,task.id,operation]); await this.load();}, '任务状态已更新'); }
    expiredImageAvailable(task) {
        return task?.task_type === 'image.generate' && task.state === 'running' && task.lease_expired &&
            !(imageReviewWaiting(task) && task.status_detail?.review_evidence) &&
            Number.isSafeInteger(task.lease_epoch) && task.lease_epoch > 0;
    }
    openExpiredImage(task) {
        if (!this.expiredImageAvailable(task)) return;
        this.state.expiredImageTask = task;
        this.state.modal = 'expired-image';
    }
    async regenerateExpiredImage() {
        const task = this.state.expiredImageTask;
        if (!this.expiredImageAvailable(task)) return;
        const context={version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        return this.perform(async()=>{
            await this.rpc('workbench_regenerate_expired_image',[context.case_id,task.id,task.lease_epoch]);
            if (this.contextMatches(context)) {this.state.modal='';await this.load();}
        }, '已重新加入生成队列');
    }
    imageDecisionAvailable(task) {
        const detail = task?.status_detail;
        const evidence = detail?.review_evidence;
        return imageReviewWaiting(task) &&
            !!(detail?.review_evidence_event_id && evidence?.candidate_artifact_id && evidence.review_seq && evidence.candidate_sha256 &&
                evidence.report && detail.review_report_hash);
    }
    reviewCheckStatus(status) { return ({failed:'未通过',unknown:'无法确定',passed:'通过'})[status] || status; }
    openImageDecision(task, action) {
        if (!this.imageDecisionAvailable(task) || !['regenerate','manual_accept'].includes(action)) return;
        this.state.imageDecision = {task, action, note:'', intent_id:crypto.randomUUID().replaceAll('-', '')};
        this.state.modal = 'image-decision';
    }
    async submitImageDecision() {
        const item=this.state.imageDecision, task=item?.task, status=task?.status_detail, evidence=status?.review_evidence;
        if (!item || !this.imageDecisionAvailable(task) || !evidence) return;
        const context={version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        return this.perform(async()=>{
            await this.rpc('workbench_image_review_decide',[context.case_id,task.id,item.action,evidence.review_seq,evidence.candidate_sha256,status.review_report_hash,item.note,item.intent_id]);
            if (this.contextMatches(context)) {this.state.modal='';await this.load();}
        }, '已记录处理决定');
    }
    async resumeImageReview(task) {
        if (task?.status_detail?.code !== 'host_review_required' || !this.state.detail || task.snapshot_id !== this.state.detail.snapshot?.id) return;
        const context={version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        const review=task.status_detail;
        const best=review.review_kind === 'best_of_budget';
        const args=best ? [context.case_id,task.id,review.candidate_artifact_id,review.candidate_sha256,review.candidate_attempt_id,review.candidate_attempt_number,review.review_seq ?? null] : [context.case_id,task.id,review.review_seq ?? null];
        return this.perform(async()=>{
            const requested=await this.rpc(best ? 'workbench_request_best_review_resume' : 'workbench_request_host_review_resume',args);
            if (this.contextMatches(context)) {
                await this.load();
                this.notification.add(requested === false ? '旧复核状态已恢复，请再次点击继续复核' : '已请求继续复核原图片', {type: 'success'});
            }
        });
    }
    sizeChartAvailable(task) {
        const status = task?.status_detail;
        if (task?.state !== 'skipped' || task.snapshot_id !== this.state.detail?.snapshot?.id) return false;
        return status?.code === 'size_chart_review_required' || (
            status?.code === 'reference_insufficient' && status.evidence?.texts?.some(row =>
                /(?:(?:gu[ií]a|tabla|carta|cuadro)\s+de\s+(?:tallas|tamaños))|\bsize\s+(?:chart|guide)\b|尺码[表指南]/iu.test(row.replacement || ''))
        );
    }
    openSizeChart(task) {
        if (!this.sizeChartAvailable(task)) return;
        const draft = task.status_detail.evidence.size_chart_draft;
        const values = draft?.values;
        const fields = Object.keys(values?.measurements || {}).filter(key => Object.hasOwn(SIZE_CHART_FIELDS, key));
        const rows = values?.sizes.map((size, index) => [
            size, ...fields.map(field => {
                const cell = values.measurements[field]?.[index];
                return cell === 'unreadable' ? '?' : (cell ?? '-');
            }),
        ].join(' ')).join('\n');
        const context = { version: this.navigationVersion, case_id: this.state.detail.id, revision: this.state.detail.revision };
        this.state.sizeChart = { task, context, fields, labels: SIZE_CHART_FIELDS, issue: draft?.issue, reference: values?.reference_id || '',
            model: values?.model_id || '', unit: values?.unit || '', rows: rows || '', preview: null };
        this.state.modal = 'size-chart';
    }
    toggleChartField(key) {
        const draft = this.state.sizeChart;
        if (!draft || draft.rows.trim()) return;
        draft.fields = draft.fields.includes(key) ? draft.fields.filter(k => k !== key) : [...draft.fields, key];
        draft.preview = null;
    }
    async previewSizeChart() {
        const draft = this.state.sizeChart;
        if (!draft || !this.contextMatches(draft.context)) return;
        const rows = draft.rows.trim().split(/\r?\n/).map(line => line.trim().split(/\s+(?!\()/));
        if (!draft.fields.length || rows.some(row => row.length !== draft.fields.length + 1)) {
            this.notification.add('请按所选列的顺序填写尺码和测量值。缺失填 -，看不清填 ?。', { type: 'danger' });
            return;
        }
        const parseCell = value => value === '-' ? null : value === '?' ? 'unreadable' : value;
        const values = {
            reference_id: draft.reference, model_id: draft.model || null, unit: draft.unit || null,
            sizes: rows.map(row => row[0]),
            measurements: Object.fromEntries(draft.fields.map((name, index) => [
                name, rows.map(row => parseCell(row[index + 1])),
            ])),
        };
        return this.perform(async () => {
            const result = await this.rpc('workbench_size_chart', [draft.context.case_id, draft.task.id, values]);
            if (this.contextMatches(draft.context) && this.state.modal === 'size-chart' && this.state.sizeChart === draft) {
                draft.preview = { ...result, values };
            }
        });
    }
    async saveSizeChart() {
        const draft = this.state.sizeChart;
        if (!draft?.preview || !this.contextMatches(draft.context)) return;
        return this.perform(async () => {
            await this.rpc('workbench_size_chart', [draft.context.case_id, draft.task.id, draft.preview.values, draft.preview.review_digest]);
            if (this.contextMatches(draft.context) && this.state.modal === 'size-chart' && this.state.sizeChart === draft) {
                this.state.modal = '';
                await this.load();
            }
        }, '尺码图已保存到原计划');
    }
    async retryDerived(task) { return this.perform(async () => { const result = await this.rpc('workbench_retry_derived',[this.state.detail.id,task.id]); await this.load(); if (!result.ok) throw new Error('后续操作仍未完成，请检查任务详情'); }, '后续操作已完成'); }
    get groupedTasks() { return visibleCollectionTasks(groupResearchRetries(this.state.detail?.tasks || [], this.state.detail?.retry_events || []), this.state.detail); }
    get taskQueueGroups() { return groupImageTasks(this.groupedTasks); }
    stylingStatus(report) { return stylingStatus(report,this.state.detail.styling_modes); }
    currentStyling(planId,report) {
        const d = this.state.detail;
        if (!this.state.data?.can_edit || this.state.loading || !report.digest ||
            d?.styling_versions?.[planId]?.active === false) return;
        const current = d?.styling_plans?.[planId];
        if (current?.digest === report.digest) return current;
    }
    retryStyling(planId,report) {
        const current = this.currentStyling(planId,report);
        if (current && this.stylingStatus(current).retry) return this.stylingReview(planId,current);
    }
    switchStyling(planId,report,mode) {
        const current = this.currentStyling(planId,report);
        const d = this.state.detail;
        if (current && confirmStylingSwitch(planId,current,mode,d.styling_modes)) {
            return this.stylingAction('workbench_styling_switch',[d.id,Number(planId),current.digest,mode]);
        }
    }
    stylingAction(method,args,version=false,options=[]) {
        const context = this.loadScope();
        return this.perform(async()=>{
            const key = JSON.stringify([method,...args,...options]);
            this.styleKeys ||= new Map();
            if (version && !this.styleKeys.has(key)) this.styleKeys.set(key,crypto.randomUUID());
            const result = await this.rpc(method,version ? [...args,this.styleKeys.get(key),...options] : args);
            this.styleKeys.delete(key);
            if (context !== this.loadScope()) return;
            if (result.generation_plan_id) this.notification.add('当前计划 #' + result.generation_plan_id,{type:'success'});
            await this.load();
        });
    }
    abandonStyling(planId,report) {
        if (window.confirm('放弃本组，取消剩余未开始任务？本组将无法审批。'))
            return this.stylingAction('workbench_styling_abandon',[this.state.detail.id,Number(planId),report.digest]);
    }
    recheckStyling(plan, report) {
        const selected = this.imagePlanSelection(plan);
        const ids = plan.rows.filter(r=>selected.includes(r.task?.id)).map(r=>String(r.task.result.image.artifact_id));
        return this.stylingAction('workbench_styling_recheck',[this.state.detail.id,Number(plan.planId),report.digest,ids]);
    }
    stylingReview(planId, report, imageId=null, reason=null) {
        return this.stylingAction('workbench_styling_review',[this.state.detail.id,Number(planId),report.digest,imageId,reason]);
    }
    restyle(plan,mode) {
        const d = this.state.detail, v = d.styling_versions[plan.planId];
        if (!v?.can_restyle || this.state.loading || mode === v.styling_mode) return;
        const chosen = this.imagePlanSelection(plan);
        const excluded = plan.rows.flatMap((r,i)=>chosen.includes(r.task?.id) ? [] : [i+1]);
        const text = '保留原构图，按新模式重新生成全部 ' + plan.total + ' 张，可能消耗生成额度。' +
            (excluded.length ? '包含原来未选的第 '+excluded.join('、')+' 张。' : '') + '旧版保留，新版需重新审批。';
        if (window.confirm(text)) return this.stylingAction('workbench_restyle_plan',
            [d.id,Number(plan.planId),d.revision,mode],true,
            mode === 'strict' ? [] : [this.state.restyleFallback?.[plan.planId] !== false]);
    }
    selectStylingVersion(planId,v) {
        if (v.can_select && window.confirm('切回 V'+v.version+' 并重新核对方案？原有确认将失效。'))
            return this.stylingAction('workbench_select_styling_version',
                [v.root_plan_id,Number(planId),v.revision,v.digest],true);
    }
    get imagePlans() { return imagePlanGroups(this.state.detail?.tasks, this.state.detail?.artifacts, this.state.detail?.snapshot?.id, this.state.detail?.image_plan_routes); }
    imagePlanSelection(plan) {
        const available = (plan.rows || []).filter(row => row.task?.state === 'succeeded');
        const saved = this.state.imagePlanSelections[plan.planId];
        const charts = plan.charts || [];
        const order = Array.isArray(saved) ? saved : saved?.order;
        const renderedRef = row => {
            const report = row.task.result?.visual_qc?.report;
            return report?.renderer === 'size-chart-v1' ? String(report.reference_id) : null;
        };
        if (Array.isArray(order)) {
            // Preserve earlier selections when a chart is identified after a refresh.
            const keys = new Map(available.map(row => [row.targetId, row.task.id]));
            for (const chart of charts) keys.set(chart.key, chart.key);
            const selected = order.filter(key => keys.has(key)).map(key => keys.get(key));
            const rendered = new Set(available.filter(row => order.includes(row.targetId)).map(renderedRef));
            const added = charts.filter(c => !order.includes(c.key) && !saved.excludedCharts?.includes(c.key) && !rendered.has(c.id));
            return selected.concat(added.map(c => c.key));
        }
        // Don't select both a replacement chart and the original it was based on.
        const outputs = available.filter(row => !charts.some(c => c.id === renderedRef(row)));
        return outputs.map(row => row.task.id).concat(charts.map(c => c.key));
    }
    imagePlanLabel(plan, id) {
        if (typeof id === 'string') return '服装尺码表 · 原图 #' + id.slice(6);
        const row = plan.rows.find(row => row.task?.id === id);
        return '目标图第 ' + (row.libraryIndex + 1) + ' 张 · 任务 #' + id;
    }
    saveImagePlanSelection(plan, ids) {
        const order = ids.map(id => typeof id === 'string' ? id : plan.rows.find(row => row.task?.id === id)?.targetId).filter(Boolean);
        const excludedCharts = (plan.charts || []).filter(c => !ids.includes(c.key)).map(c => c.key);
        this.state.imagePlanSelections[plan.planId] = {order, excludedCharts};
        try { sessionStorage.setItem(this.imagePlanKey, JSON.stringify(this.state.imagePlanSelections)); } catch {}
    }
    toggleImagePlan(plan, id) {
        const selected = this.imagePlanSelection(plan);
        this.saveImagePlanSelection(plan, selected.includes(id) ? selected.filter(i => i !== id) : [...selected, id]);
    }
    moveImagePlan(plan, index, delta) {
        const selected = [...this.imagePlanSelection(plan)], next = index + delta;
        if (next >= 0 && next < selected.length) [selected[index], selected[next]] = [selected[next], selected[index]];
        this.saveImagePlanSelection(plan, selected);
    }
    resetImagePlan(plan) { delete this.state.imagePlanSelections[plan.planId]; try { sessionStorage.setItem(this.imagePlanKey, JSON.stringify(this.state.imagePlanSelections)); } catch {} }
    async openPlanReview() {
        const p = this.state.patrolPreview;
        if (!p || this.state.loading || !this.contextMatches(p.context) || !p.route.line_id ||
            this.state.selection !== p.shopId || this.state.modal !== 'patrol-plan') return;
        if (p.route.state === 'generating') {
            if (!p.accept || !p.canTransfer) return;
            const result = await this.perform(() => this.rpc('workbench_patrol_prepare_review',
                [p.route.line_id,p.planId,p.snapshotId,p.images.map(i=>i.artifact_id),p.exclude]));
            if (result?.line_id !== p.route.line_id || !this.contextMatches(p.context) ||
                this.state.modal !== 'patrol-plan' || this.state.selection !== p.shopId) return;
        }
        if (['review','generating'].includes(p.route.state)) await this.navigate('review',{id:p.route.line_id});
    }
    async proposeImagePlan(plan) {
        const context={version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        const selected = this.imagePlanSelection(plan);
        if (plan.route?.patrol) {
            const pending = plan.rows.filter(r=>!['succeeded','failed','cancelled','skipped'].includes(r.task?.state));
            const exclude = pending.filter(r=>r.task?.state === 'running' && r.task.lease_expired &&
                r.task.status_detail?.code === 'host_review_required').map(r=>r.task.id);
            const images = selected.map(id=>{
                if (typeof id === 'string') return {artifact_id:id.slice(6),chart:true};
                const result = plan.rows.find(r=>r.task?.id === id).task.result;
                return {artifact_id:String(result.image.artifact_id),chart:result.image.role === 'size_chart',
                    manual:result.visual_qc?.status === 'manual_accepted'};
            });
            this.state.patrolPreview = {context,route:plan.route,planId:Number(plan.planId),images,exclude,
                snapshotId:this.state.detail.snapshot.id,shopId:this.state.detail.shop_id,accept:false,
                canTransfer:exclude.length > 0 && exclude.length === pending.length && images.length > 0 && !images[0].chart};
            this.state.modal='patrol-plan';
            return;
        }
        const taskIds = selected.filter(Number.isInteger);
        const charts = [];
        selected.forEach((key, index) => {
            const chart = plan.charts?.find(c => c.key === key);
            if (chart) charts.push({index, artifact_id:chart.id, task_id:chart.taskId});
        });
        await this.perform(async () => {
            const proposal=await this.rpc('workbench_image_plan_propose',[context.case_id,Number(plan.planId),taskIds,charts]);
            if (this.contextMatches(context)) { this.state.preview={...proposal,case_id:context.case_id,revision:context.revision}; this.state.modal='preview'; }
        });
    }
    get titleFlowNotice() {
        const detail = this.state.detail;
        const latest = detail?.tasks?.find(t => t.snapshot_id === detail.snapshot?.id && t.task_type === 'research.keywords');
        if (latest?.result?.status === 'empty') return latest.result.reason || '缺少可核实的商品品类，请核对原图。';
        if (latest?.status_detail?.code === 'title_flow_blocked') return latest.status_detail.message;
        return '';
    }
    titleEvidence(result, row) {
        const known = Array.isArray(row.fact_refs) && Array.isArray(row.suggestion_refs);
        const suggestions = (result.observations || []).filter(obs => row.suggestion_refs?.includes(obs.id)).map(obs => obs.text);
        const facts = (result.visual_facts || []).filter(fact => row.fact_refs?.includes(fact.id)).map(fact => fact.name + '：' + fact.value);
        const source = !known ? '来源未记录' : suggestions.length ? '使用平台联想' : '仅依据商品事实';
        return {source, suggestions, facts, length:[...row.text.normalize('NFC')].length, limit:result.max_title_length};
    }
    titleFallback(reason) {
        return ({browser_unavailable:'未能连接浏览器',page_unavailable:'搜索页暂时不可用',
            suggestions_unavailable:'未取得可用的搜索框联想',no_suggestions:'搜索框未返回联想',
            no_prefix:'缺少可用的搜索前缀',no_relevant_suggestions:'联想词与商品事实不符',browser_timeout:'读取平台联想超时'})[reason] || reason;
    }
    get visibleTasks() {
        const kinds={titles:['title.generate'],research:['research.bestseller','research.keywords'],gallery:['gallery.collect'],images:['image.generate','image.qc']};
        return this.groupedTasks.filter(t => (kinds[this.state.tab] || []).includes(t.task_type)
            || (this.state.tab === 'gallery' && rankedTaskVisible(t,this.state.detail?.snapshot?.id)));
    }
    get unmappedResultTasks() {
        if (this.state.tab !== 'images') return this.visibleTasks;
        const shown = new Set(this.imagePlans.flatMap(plan => (plan.rows || []).map(row => row.task?.id).filter(id => id != null)));
        return this.visibleTasks.filter(task => !shown.has(task.id));
    }
    async refreshImageStatus() {
        const {detail, tab, selection} = this.state;
        const current = () => !this.disposed && this.state.detail === detail && this.state.tab === tab
            && this.state.selection === selection && !this.state.loading && !this.state.modal;
        if (!detail || !current()) return;
        const active = (detail.tasks || []).some(task => task.task_type === 'image.generate'
            && (task.state === 'queued' || (task.state === 'running' && !task.lease_expired)))
            || Object.values(detail.styling_plans || {}).some(report =>
                ['pending','analyzing','anchor_pending','ready','checking','comparing'].includes(report.state));
        try {
            if (active) {
                const result = await this.rpc('workbench_detail', [detail.id]);
                if (current() && result.snapshot?.id === detail.snapshot?.id) this.state.detail = result;
                else if (current()) detail.image_host_status = result.image_host_status;
            } else if (tab === 'images') {
                const status = await this.rpc('workbench_image_host_status', [detail.id]);
                if (current()) detail.image_host_status = status;
            }
        } catch {
            if (current()) detail.image_host_status = null;
        }
    }
    get imageHost() {
        const state = this.state.detail?.image_host_status?.state;
        return ({
            offline: {label:'图片服务离线', tone:'failed', hint:'未收到近期心跳。请检查 Mac 图片服务及连接，任务仍保留在队列中。'},
            checking: {label:'图片能力检测中', tone:'waiting', hint:'检测通过后自动领取任务。'},
            unavailable: {label:'图片能力异常', tone:'failed', hint:'已暂停领取新任务，服务会自动重检，恢复后继续。'},
            ready: {label:'图片服务就绪', tone:'succeeded', hint:'智能模式需先完成搭配分析，图片服务按可执行任务生成。'},
        })[state] || {label:'图片服务状态未知', tone:'waiting', hint:'暂时无法获取心跳，稍后自动刷新。'};
    }
    imageQueued(task) {
        return task.task_type === 'image.generate' && task.state === 'queued';
    }
    get hostOfflineHint() {
        const detail = this.state.detail;
        return detail?.host_status?.online === false && (detail.tasks || []).some(task => task.state === 'running' && ['research.keywords','title.generate'].includes(task.task_type));
    }
    get factsView() { return productFactsView(this.state.detail); }
    async showDecisions(task, page) {
        if (page === null) {
            delete this.state.decisionPages[task.id];
            return;
        }
        await this.perform(async () => {
            this.state.decisionPages[task.id] = await this.rpc('workbench_homepage_decisions',
                [this.state.detail.id, task.id, page]);
        }, '', true);
    }
    rankingDetails(row) { return rankingDetails(row); }
    searchGroupRows(task) {
        const progress = task.research_operator_progress;
        const rows = searchGroupRows(progress?.search_groups_v5);
        if (progress?.pool_progress?.pool_stop === 'pool_full') {
            for (const row of rows) if (row.status === 'not_run') row.label = '候选已满，未搜索';
        }
        return rows;
    }
    rankingProgressText(data) { return rankingProgressText(data); }
    rows(result) { return candidateRows(result); }
    value(value) { return displayValue(value); }
    json(value) { return JSON.stringify(value,null,2); }
    researchReason(value) { return ({target_reached:'达到目标结果数量',candidates_exhausted:'已核验完可用候选',budget_exhausted:'达到候选核验数量上限',time_budget_exhausted:'达到采集时间上限',search_plan_exhausted:'搜索词及候选已处理完',visual_candidate_limit_reached:'达到本次款式核验上限'})[value] || value; }
    similarityLabel(value) { return ({highly_similar:'高度相似',competitor:'类似竞品',broad_competitor:'宽范围竞品',text_sales:'快速采集'})[value] || value; }
    designComparison(row) {
        const labels={category:'商品类别',components:'套装组成',piece_count:'套装件数',top_length:'上衣衣长',skirt_length:'裙长',length:'主要长度',shoulders:'肩部形态',structure:'穿着结构',silhouette:'整体廓形',fit:'整体版型',sleeve_length:'袖长'};
        const states={match:'符合',mismatch:'不符合',unknown:'待核对',not_applicable:'未比较'};
        const fields=row?.design_comparison?.features;
        const comparison=row?.design_comparison;
        if (!fields && comparison && Array.isArray(comparison.matches) && Array.isArray(comparison.differences) && Array.isArray(comparison.unknown)) {
            return [['符合',comparison.matches],['不符合',comparison.differences],['待核对',comparison.unknown]].filter(([,values])=>values.length).map(([title,values])=>`${title}：${values.map(name=>labels[name] || name).join('、')}`).join('；');
        }
        return fields && typeof fields==='object' ? Object.entries(fields).map(([key,value])=>`${labels[key] || key}：${states[value] || '未知'}`).join('；') : '';
    }
    collectionImportFailed(task) { return !!this.state.detail?.collection && task.task_type === 'research.bestseller' && task.state === 'succeeded' && task.status_detail?.code === 'derived_action_failed'; }
    imageStylingStatus(task) {
        if (task.task_type !== 'image.generate' || !task.generation_plan_id) return;
        const report = this.state.detail?.styling_plans?.[task.generation_plan_id];
        if (!report) return;
        const status = this.stylingStatus(report);
        if (task.state === 'queued') {
            if (report.state !== 'ready' && status.label) return status;
            const host = this.imageHost;
            const label = host.tone === 'succeeded' ? '等待生成与质检' : host.label;
            return {label:(status.fallback ? '已降级 · ' : '')+label,
                tone:host.tone === 'succeeded' ? 'queued' : host.tone};
        }
        if (task.state === 'running' && !task.lease_expired && !imageReviewWaiting(task)
                && task.status_detail?.code !== 'size_chart_review_required') {
            return {label:(status.fallback ? '已降级 · ' : '')+'生成与质检中',tone:'running'};
        }
    }
    taskStatusClass(task) {
        const status = this.imageStylingStatus(task);
        if (status) return status.tone;
        if (this.imageQueued(task)) return this.imageHost.tone === 'succeeded' ? 'queued' : this.imageHost.tone;
        return this.collectionImportFailed(task) ? 'failed' : (imageReviewWaiting(task) || task.status_detail?.code === 'size_chart_review_required' || (task.state === 'running' && task.lease_expired) ? 'waiting' : task.state); }
    taskStatusLabel(task) {
        const status = this.imageStylingStatus(task);
        if (status) return status.label;
        if (this.imageQueued(task)) return this.imageHost.tone === 'succeeded' ? '正常排队' : this.imageHost.label;
        if (this.collectionImportFailed(task)) return '入库失败／待重试';
        if (task.status_detail?.code === 'size_chart_review_required') return '尺码表待核对';
        if (task.state === 'running' && task.status_detail?.code === 'host_color_required') return '同色依据待核对';
        if (task.state === 'running' && task.lease_expired && !this.imageDecisionAvailable(task)) return '租约已过期';
        if (imageReviewWaiting(task)) return '待处理';
        if (task.task_type === 'image.generate' && task.state === 'succeeded' && task.result?.visual_qc?.status === 'manual_accepted') return '已完成 · 人工确认使用';
        if (task.task_type === 'research.bestseller') {
            if (task.status_detail?.code === 'research_images_pending') return '结果待入库';
            if (task.state === 'succeeded' && task.result?.gallery_deferred?.length) return '已完成 · 部分入库待核对';
            if (task.state === 'succeeded' && task.result?.gallery_skips?.length) return (task.result?.candidates?.length || task.result?.supplemental_candidates?.length) ? '已完成 · 部分商品跳过' : '已完成 · 无可入库商品';
            if (task.state === 'succeeded' && Array.isArray(task.result?.candidates) && !task.result.candidates.length) return task.result?.supplemental_candidates?.length ? '未达销量门槛 · 有补充候选' : '未找到候选商品';
        }
        return this.label(task.state);
    }
    galleryItemReason(reason) {
        return ({
            gallery_conflict: '已有图库与本次证据冲突',
            archive_unverified: '历史图库凭证待核对',
            receipt_unknown: '入库结果待确认',
            operator_requested: '人工跳过',
            retry_exhausted: '重试后采集失败',
            primary_unverified: '主图未能核验',
        })[reason] || reason;
    }
    label(state) { return ({queued:'排队中',running:'执行中',waiting:'等待条件',succeeded:'已完成',failed:'失败',cancelled:'已取消',skipped:'已跳过'})[state] || state; }
    safeUrl(value) { return typeof value === 'string' && /^https?:\/\//i.test(value) ? value : ''; }
    imageUrl(row) {
        const artifact = (this.state.detail?.artifacts || []).find(a => String(a.id) === String(row.artifact_id));
        return artifact?.mime_type?.startsWith('image/') ? this.mediaUrl(artifact.id, 'original') : this.safeUrl(row.image_url);
    }
    selectable(task) { return task.state==='succeeded' && task.snapshot_id === this.state.detail.snapshot.id && ['title.generate','research.bestseller','gallery.collect','image.generate'].includes(task.task_type); }
    selected(task, index) { return (this.state.selections[task.id] || []).includes(index); }
    toggle(task,index) {
        const multi=['gallery.collect','image.generate'].includes(task.task_type);
        const current=this.state.selections[task.id] || [];
        this.state.selections[task.id] = current.includes(index) ? current.filter(i=>i!==index) : multi ? [...current,index] : [index];
    }
    move(task,index,delta) { this.state.selections[task.id]=moveSelection(this.state.selections[task.id], index, delta); }
    contextMatches(context) {
        return !this.disposed && this.navigationVersion === context.version && this.state.detail?.id === context.case_id && this.state.detail?.revision === context.revision;
    }
    async archive(task) {
        const context = {version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        await this.perform(async () => {
            await this.rpc('workbench_archive',[context.case_id,task.id,task.result_hash]);
            if (this.contextMatches(context)) await this.load();
        }, '真实任务结果已归档，可用于后续任务');
    }
    async propose(task) {
        const context = {version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        await this.perform(async () => {
            const kind=task.task_type==='title.generate'?'title':task.task_type==='research.bestseller'?'reference':'images';
            const proposal=await this.rpc('workbench_propose',[context.case_id,task.id,task.result_hash,kind,this.state.selections[task.id] || []]);
            if (!this.contextMatches(context)) return;
            this.state.preview={...proposal,case_id:context.case_id,revision:context.revision};
            this.state.modal='preview';
        });
    }
    preview(proposal) { this.state.preview={...proposal,case_id:this.state.detail.id,revision:this.state.detail.revision}; this.state.modal='preview'; }
    async refreshImageProposal(proposal) {
        const context = {version:this.navigationVersion, case_id:this.state.detail.id, revision:this.state.detail.revision};
        await this.perform(async () => {
            const refreshed = await this.rpc('workbench_refresh_image_proposal', [context.case_id, proposal.id, context.revision]);
            if (!this.contextMatches(context)) return;
            await this.load();
            if (!this.contextMatches(context)) return;
            const draft = this.state.detail.proposals.find(row => row.id === refreshed.id);
            if (draft) this.preview(draft);
        }, '已基于同步后的图库创建待确认方案');
    }
    titlePublicationLabel(state) {
        return ({ready:'可发布', already_current:'平台标题已一致', blocked:'无法发布',
            conflict:'标题冲突', queued:'排队中', sending:'正在提交', pending:'待回读核对',
            published:'已发布并核验', failed:'发布失败'})[state] || state;
    }
    proposalStatus(proposal) {
        if (!proposal.current) return '输入已失效';
        if (!proposal.confirmed) return '待确认';
        if (proposal.payload.action === 'title') {
            const latest = this.state.detail.title_publications?.find(job => job.proposal_id === proposal.id);
            if (latest) return this.titlePublicationLabel(latest.state);
        }
        return '已确认';
    }
    async previewTitlePublish(proposal) {
        const context = {version:this.navigationVersion, case_id:this.state.detail.id, revision:this.state.detail.revision};
        await this.perform(async () => {
            const preview = await this.rpc('workbench_title_publish_preview', [context.case_id, proposal.id, proposal.digest]);
            if (!this.contextMatches(context)) return;
            this.state.titlePublishPreview = {...preview, context, proposal_id:proposal.id, proposal_digest:proposal.digest};
            this.state.titlePublishConfirmed = false;
            this.state.modal = 'title-publish-preview';
        });
    }
    async startTitlePublish() {
        const preview = this.state.titlePublishPreview;
        if (preview?.status === 'ready' && this.state.titlePublishConfirmed) await this.submitTitlePreview(preview);
    }
    async recordMatchingTitle() {
        const preview = this.state.titlePublishPreview;
        if (preview?.status === 'already_current') await this.submitTitlePreview(preview);
    }
    async submitTitlePreview(preview) {
        if (this.state.modal !== 'title-publish-preview' || !preview.preview_digest || !this.contextMatches(preview.context)) return;
        await this.perform(async () => {
            await this.rpc('workbench_title_publish_start', [preview.context.case_id, preview.proposal_id,
                preview.proposal_digest, preview.preview_digest]);
            if (!this.contextMatches(preview.context)) return;
            this.state.modal = '';
            await this.load();
        });
    }
    async reconcileTitlePublication(job) {
        const context = {version:this.navigationVersion, case_id:this.state.detail.id, revision:this.state.detail.revision};
        await this.perform(async () => {
            await this.rpc('workbench_title_publish_reconcile', [context.case_id, job.id]);
            if (this.contextMatches(context)) await this.load();
        });
    }
    pendingImagePublication(proposalId) {
        return this.state.detail?.image_publications?.find(job => job.proposal_id === proposalId &&
            ['queued', 'uploading', 'linking', 'updating', 'reconciliation_required'].includes(job.state));
    }
    showPendingImagePublication(proposalId) {
        const job = this.pendingImagePublication(proposalId);
        if (!job) return false;
        this.state.modal = '';
        this.state.tab = 'proposals';
        this.notification.add(`请在图片发布记录 #${job.id} 中核对平台结果或继续发布`, {type:'warning'});
        return true;
    }
    async previewImagePublish(proposal, variantId=null, imageIndices=null) {
        if (this.showPendingImagePublication(proposal.id)) return;
        const context={version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        await this.perform(async () => {
            const args=[context.case_id,proposal.id,proposal.digest];
            if (variantId || imageIndices) args.push(variantId);
            if (imageIndices) args.push(imageIndices);
            const preview=await this.rpc('workbench_image_publish_preview',args);
            if (!this.contextMatches(context)) return;
            this.state.imagePublishPreview={...preview,proposal_id:proposal.id};
            this.state.imagePublishVariant=variantId || '';
            this.state.imagePublishSelection=imageIndices || (preview.all_desired_value || []).map((_, i) => i);
            this.state.imagePublishSkuConfirmed=false;
            this.state.modal='image-publish-preview';
        });
    }
    togglePublishImage(index) {
        const selection=this.state.imagePublishSelection || [];
        this.state.imagePublishSelection=selection.includes(index) ? selection.filter(i=>i!==index) : [...selection,index];
    }
    movePublishImage(index, delta) {
        const selection=[...(this.state.imagePublishSelection || [])], pos=selection.indexOf(index), dest=pos+delta;
        if (pos < 0 || dest < 0 || dest >= selection.length) return;
        [selection[pos],selection[dest]]=[selection[dest],selection[pos]];
        this.state.imagePublishSelection=selection;
    }
    imagePublishSelectionMatches() {
        const p=this.state.imagePublishPreview;
        if (!p || !Array.isArray(this.state.imagePublishSelection)) return false;
        const checked=p.image_indices || (p.all_desired_value || []).map((_,i)=>i);
        return checked.length === this.state.imagePublishSelection.length && checked.every((value,i)=>value===this.state.imagePublishSelection[i]);
    }
    async startImagePublish() {
        const p=this.state.imagePublishPreview;
        if (!p || this.state.detail?.id !== p.case_id) return;
        if (this.showPendingImagePublication(p.proposal_id)) return;
        if (this.state.imagePublishSelection && !this.imagePublishSelectionMatches()) return;
        if (p.target?.selected_variant_id && !this.state.imagePublishSkuConfirmed) return;
        const context={version:this.navigationVersion,case_id:p.case_id,revision:this.state.detail.revision};
        await this.perform(async () => {
            const args=[p.case_id,p.proposal_id,p.proposal_digest,p.digest];
            if (p.target?.selected_variant_id) args.push(p.target.selected_variant_id, true);
            if (p.image_indices) {
                if (!p.target?.selected_variant_id) args.push(null, false);
                args.push(p.image_indices);
            }
            let job;
            try {
                job = await this.rpc('workbench_image_publish_start', args);
            } catch (error) {
                if (this.contextMatches(context)) {
                    await this.load();
                    if (this.contextMatches(context) && this.showPendingImagePublication(p.proposal_id)) return;
                }
                throw error;
            }
            if (!this.contextMatches(context)) return;
            await this.runImagePublication(context,job.id);
        });
    }
    async resumeImagePublication(job) {
        const context={version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        await this.perform(async () => this.runImagePublication(context,job.id));
    }
    async reconcileImagePublication(job) {
        const context={version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        await this.perform(async () => {
            const result=await this.rpc('workbench_image_publish_reconcile',[context.case_id,job.id]);
            if (!this.contextMatches(context)) return;
            await this.load();
            const resumable = ['linking', 'updating'].includes(result.state);
            const message = result.message || (result.state === 'published' ? '平台图片已核验'
                : resumable ? '已核对平台结果，可继续发布' : '平台结果仍需核对');
            this.notification.add(message, {type: result.state === 'published' || resumable ? 'success' : 'warning'});
        });
    }
    async abandonImagePublication(job) {
        if (!globalThis.confirm('确认放弃本次未知上传？该图片未绑定到商品，已上传文件可能仍留在平台。')) return;
        const context={version:this.navigationVersion,case_id:this.state.detail.id,revision:this.state.detail.revision};
        await this.perform(async () => {
            await this.rpc('workbench_image_publish_abandon',[context.case_id,job.id]);
            if (!this.contextMatches(context)) return;
            await this.load();
            this.notification.add('已放弃本次上传，可以重新核验并发布', {type:'success'});
        });
    }
    async runImagePublication(context, jobId) {
        let result={id:jobId,state:'queued'};
        for (let i=0;i<200 && this.contextMatches(context);i++) {
            const step=await this.rpc('workbench_image_publish_reserve',[context.case_id,jobId]);
            if (!this.contextMatches(context)) return;
            if (!step.nonce) { result=step; break; }
            result=await this.rpc('workbench_image_publish_dispatch',[context.case_id,jobId,step.nonce]);
            if (['published','failed','reconciliation_required'].includes(result.state)) break;
        }
        if (!this.contextMatches(context)) return;
        this.state.imagePublishResult=result;
        this.state.modal=''; this.state.tab='proposals';
        await this.load();
        const message = result.state === 'published' ? '图片已发布并核验'
            : result.state === 'reconciliation_required' ? result.message || '发布结果待核对，请勿重复提交'
            : result.code === 'dispatch_in_progress' ? '平台请求处理中，请稍后查看' : '图片发布尚未完成，请查看记录';
        this.notification.add(message,{type:result.state === 'published' ? 'success' : 'warning'});
    }
    async confirm() {
        const p=this.state.preview;
        if (!p || this.disposed || this.state.detail?.id !== p.case_id || this.state.detail?.revision !== p.revision) return;
        const context={version:this.navigationVersion,case_id:p.case_id,revision:p.revision};
        await this.perform(async () => {
            await this.rpc('workbench_confirm',[p.case_id,p.id,p.digest]);
            if (!this.contextMatches(context)) return;
            this.state.modal=''; this.state.tab='proposals'; await this.load();
        }, '已确认确切方案；图片方案可继续核验平台发布范围');
    }
}
registry.category('actions').add('meli_optimization.workbench', OptimizationWorkbench);
