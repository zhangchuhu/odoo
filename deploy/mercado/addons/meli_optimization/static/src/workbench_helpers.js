/** @odoo-module **/
export function collectionSubmission(source) {
    const form = {...source};
    for (const key of ['min_sold','min_reviews','min_rating','result_limit']) form[key] = Number(form[key]);
    if ('visual_selection' in form) {
        form.selection_mode = form.visual_selection ? 'visual' : 'text_sales';
        delete form.visual_selection;
    }
    if (form.platform === 'shein-us') form.strategy = 'shein-home-v1';
    else delete form.strategy;
    if (!form.garment?.trim()) delete form.garment;
    if (!form.search_audience) delete form.search_audience;
    return form;
}
export function visibleCollectionTasks(tasks, detail) {
    if (!detail?.collection || detail.collection_started !== false) return tasks;
    const workflow = new Set(['product.facts', 'research.keywords', 'research.bestseller']);
    return tasks.filter(t => !workflow.has(t.task_type) || ['succeeded', 'cancelled'].includes(t.state));
}
// Collapse only explicitly audited retry edges; same snapshot alone is not proof.
export function groupResearchRetries(tasks, events) {
    const byId = new Map(tasks.map(t => [t.id, t]));
    const parent = new Map();
    for (const event of events || []) {
        if (event.kind !== 'unknown_research_retry') continue;
        const source = event.receipt?.source_task_id, target = event.receipt?.task_id;
        const a = byId.get(source), b = byId.get(target);
        if (a?.task_type === 'research.bestseller' && b?.task_type === a.task_type && a.snapshot_id === b.snapshot_id && source < target) parent.set(target, source);
    }
    const groups = new Map();
    for (const task of tasks) {
        let root = task.id;
        while (parent.has(root)) root = parent.get(root);
        if (!groups.has(root)) groups.set(root, []);
        groups.get(root).push(task);
    }
    return [...groups.values()].map(items => {
        items.sort((a,b) => a.id - b.id);
        const latest = items[items.length - 1];
        const attempts = items.flatMap(t => (t.attempts || []).map(a => ({...a, task_id: t.id})));
        return {...latest, ...(items.length > 1 ? {retry_history: items} : {}), ...(attempts.length ? {attempt_history: attempts} : {})};
    }).sort((a,b) => b.id - a.id);
}
export function displayValue(value) {
    if (typeof value === 'boolean') return value ? '是' : '否';
    return value === null || value === undefined ? '未知' : typeof value === 'object' ? JSON.stringify(value) : String(value);
}
export function candidateRows(result) {
    return result?.candidates || result?.facts || result?.keywords || result?.images || result?.checks || (result?.image ? [result.image] : []);
}
export function moveSelection(selection, index, delta) {
    const copy = [...selection];
    const target = index + delta;
    if (target >= 0 && target < copy.length) [copy[index], copy[target]] = [copy[target], copy[index]];
    return copy;
}

// Frozen library indices, not task IDs or completion times, determine the initial order.
export function imagePlanRows(plan, tasks) {
    const indices = plan?.selected_indices, targets = plan?.target_artifact_ids;
    if (!Array.isArray(indices) || !Array.isArray(targets) || !indices.length || indices.length !== targets.length
        || indices.some(i => !Number.isSafeInteger(i) || i < 0) || new Set(indices).size !== indices.length
        || targets.some(id => typeof id !== 'string' || !id) || new Set(targets).size !== targets.length) return null;
    const rows = indices.map((libraryIndex, i) => {
        const targetId = targets[i];
        const matches = (tasks || []).filter(t => String(t.target_artifact_id) === targetId && t.snapshot_id === plan.snapshot_id);
        const task = matches.sort((a,b) => b.id - a.id).find(t => t.state === 'succeeded') || matches[0] || null;
        return {libraryIndex, targetId, task};
    });
    // Mixed submissions preview the operator's order. Keep the original library order for old plans.
    return plan.selection_version === 2 ? rows : rows.sort((a,b) => a.libraryIndex - b.libraryIndex);
}

export function imagePlanGroups(tasks, artifacts, snapshotId, routes = {}) {
    return groupImageTasks((tasks || []).filter(t => t.task_type === 'image.generate' &&
        t.snapshot_id === (routes[t.generation_plan_id]?.snapshot_id ?? snapshotId)))
        .filter(group => group.isImage)
        .map(group => {
            const planId = group.tasks[0].generation_plan_id;
            const artifact = (artifacts || []).find(a => String(a.id) === String(planId));
            const payload = artifact?.payload;
            const route = routes[planId];
            const rows = payload?.operation === 'garment_swap' && payload.snapshot_id === (route?.snapshot_id ?? snapshotId)
                ? imagePlanRows(payload, group.tasks) : null;
            const selected = rows ? rows.map(row => row.task) : group.tasks;
            const total = selected.length;
            const completed = selected.filter(t => t?.state === 'succeeded').length;
            const skipped = selected.filter(t => t?.state === 'skipped' && !sizeChartReviewWaiting(t)).length;
            const failed = selected.filter(t => ['failed','cancelled'].includes(t?.state)).length;
            const done = completed + skipped + failed;
            const summary = done < total ? '处理中' : failed ? '部分失败' : completed ? '已完成' : '已结束，无可用图片';
            const references = rows && payload.selection_version === 2 && Array.isArray(payload.source_manifest)
                ? payload.source_manifest.map(row => ({
                    id:row.artifact_id,anchor:row.artifact_id === payload.anchor_artifact_id,
                    source:row.origins.map(origin => origin.snapshot_id ? '商品原图' : '公司图 ' + origin.color_name).join(' / '),
                })) : [];
            // Each composition assesses the same frozen sources. Keep one original per
            // reference, in garment selection order, even if its witness is deselected.
            const charts = [];
            for (const ref of references) {
                const witness = selected.find(t => t?.state === 'succeeded' && t.usage?.excluded?.[ref.id] === 'size_chart');
                if (witness) charts.push({key:'chart:' + ref.id, id:ref.id, taskId:witness.id});
            }
            const colors = new Set(selected.map(t => t?.usage?.target_color).filter(Boolean));
            const targetColor = colors.size === 1 ? [...colors][0] : colors.size > 1 ? '请核对各图颜色'
                : payload?.anchor_artifact_id ? '以同色依据图为准' : '由服装参考图确定';
            return {...group, planId, route, rows, total, completed, skipped, failed, done, summary,
                references, charts, targetColor};
        });
}

// Facts are observations from a completed task, never inferred from today's snapshot.
const factLabels = {
    shop:'店铺',site_id:'站点',item_id:'商品 ID',id:'ID',title:'原标题',
    seller_sku:'SKU',seller_custom_field:'卖家 SKU',available_quantity:'库存',
    sales_units:'窗口销量',sales_scope:'销量范围',value_status:'数据状态',source:'来源',variations:'SKU 明细',
    sku_size_evidence:'SKU / 尺码库存证据',sku_id:'SKU ID',size:'尺码',
    attribute_combinations:'规格',value_name:'显示值',value_id:'值 ID',
    screening_criteria:'筛选条件',observed_at:'采集时间',start:'开始',end:'结束',
    stock_min:'最低库存',sales_max:'最高销量',require_all_skus_in_stock:'全部 SKU 有库存',
    sales_policy:'销量口径',timezone:'时区',image_url:'商品图片 URL',
};
// Do not surface worker diagnostics or credential-bearing fields in this view.
const confidentialFact = key => /token|secret|password|authorization|cookie|credential|raw[_-]?(response|output)|prompt|lease|checkpoint/i.test(key);
const factLabel = key => Object.hasOwn(factLabels,key) ? factLabels[key] : key;

export function factValueRows(value) {
    const rows = [];
    const walk = (item, path, depth) => {
        if (rows.length >= 100) return;
        if (item !== null && typeof item === 'object') {
            if (depth >= 6) { rows.push({path,value:'层级较深，请核对来源记录'}); return; }
            const entries = Array.isArray(item) ? item.map((v,i)=>[String(i+1),v]) : Object.entries(item).filter(([key])=>!confidentialFact(key));
            if (!entries.length) { rows.push({path,value:Array.isArray(item)?'空列表':'空记录'}); return; }
            for (const [key, child] of entries) walk(child,[path,factLabel(key)].filter(Boolean).join(' · '),depth+1);
        } else {
            rows.push({path,value:path === '销量范围' && item === 'product' ? '商品总销量' : displayValue(item)});
        }
    };
    walk(value,'',0);
    if (rows.length >= 100) rows.push({path:'',value:'仅展示前 100 项，请核对完整来源记录'});
    return rows;
}

export function productFactsView(detail) {
    const snapshotId = detail?.snapshot?.id;
    const completed = (detail?.tasks || []).filter(t=>t.task_type==='product.facts' && t.state==='succeeded')
        .sort((a,b)=>b.id-a.id);
    const present = task => {
        const result = task.result || {};
        const evidence = Array.isArray(result.evidence) ? result.evidence : [];
        const facts=(Array.isArray(result.facts) ? result.facts : []).filter(f=>typeof f.name==='string' && !confidentialFact(f.name)).map(f=>({
                name:factLabel(f.name), category:f.category === 'visual' ? 'visual' : 'known', rows:factValueRows(f.name === 'sales_scope' && f.value === 'product' ? '商品总销量' : f.value),
                evidence:(Array.isArray(f.evidence_ids)?f.evidence_ids:[]).map(id=>{
                    const e=evidence.find(e=>e.id===id);
                    return {id,source:e?.source || '来源缺失',observed_at:e?.observed_at || '时间未知'};
                }),
            }));
        return {id:task.id,snapshot_id:task.snapshot_id, facts,
            knownFacts:facts.filter(f=>f.category==='known'), visualFacts:facts.filter(f=>f.category==='visual'),
            uncertainties:Array.isArray(result.uncertainties)?result.uncertainties.filter(v=>typeof v==='string'):[]};
    };
    const current = snapshotId ? completed.find(t=>t.snapshot_id===snapshotId) : null;
    return {status:!snapshotId?'no_snapshot':current?'current':completed.length?'stale':'missing',
        current:current?present(current):null,
        history:completed.filter(t=>t.snapshot_id!==snapshotId).map(present)};
}

export function filterLibraryRows(rows, filters = {}) {
    const query = (filters.query || '').trim().toLocaleLowerCase();
    return (rows || []).filter(row => {
        const haystack = [row.source_sku, row.title, row.url, row.visual_features].filter(Boolean).join(' ').toLocaleLowerCase();
        const date = typeof row.listed_at === 'string' ? row.listed_at.slice(0, 10) : '';
        return (!query || haystack.includes(query)) && (!filters.platform || row.platform === filters.platform) &&
            (!filters.dateFrom || (date && date >= filters.dateFrom)) && (!filters.dateTo || (date && date <= filters.dateTo));
    });
}

export function libraryGalleryLabel(state) {
    return ({primary_only:'仅主图', complete:'完整图库'})[state] || '';
}

export function libraryMetadataOrigin(origin) {
    return ({import_frozen:'采集时归档', legacy_backfill:'历史记录补显'})[origin] || '未知';
}
export function productSourceImages(value) {
    if (Array.isArray(value?.source_images)) return value.source_images.filter(x => x && (x.artifact_id || x.url));
    if (Array.isArray(value?.source_image_artifact_ids)) return value.source_image_artifact_ids.map(artifact_id => ({artifact_id}));
    return [];
}
export function groupImageTasks(tasks) {
    const groups = [], byKey = new Map();
    for (const task of tasks) {
        const plan = task.task_type === 'image.generate' && task.generation_plan_id;
        const key = plan && task.snapshot_id ? `image:${task.snapshot_id}:${plan}` : `task:${task.id}`;
        let group = byKey.get(key);
        if (!group) { group = {key, isImage: Boolean(plan && task.snapshot_id), tasks: []}; byKey.set(key, group); groups.push(group); }
        group.tasks.push(task);
    }
    for (const group of groups) {
        if (group.isImage) group.tasks.sort((a,b) => a.id - b.id);
        const current = new Map();
        for (const task of group.tasks) {
            const key = group.isImage && task.target_artifact_id ? String(task.target_artifact_id) : `task:${task.id}`;
            const old = current.get(key);
            if (!old || task.state === 'succeeded' || old.state !== 'succeeded') current.set(key, task);
        }
        const counted = [...current.values()];
        group.total = counted.length;
        group.completed = counted.filter(task => task.state === 'succeeded').length;
        group.skipped = counted.filter(task => task.state === 'skipped' && !sizeChartReviewWaiting(task)).length;
    }
    return groups;
}
export function imageReviewWaiting(task) {
    return task?.task_type === 'image.generate' && task.state === 'running' && task.status_detail?.code === 'host_review_required';
}
function sizeChartReviewWaiting(task) {
    return task.status_detail?.code === 'size_chart_review_required';
}
export function workbenchLocation(value) {
    value = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    const section = ['cases','batches','collections','keywords','library','shipping','garments','tokens'].includes(value.section) ? value.section : 'cases';
    const caseId = ['cases','collections'].includes(section) && Number.isSafeInteger(value.caseId) && value.caseId > 0 ? value.caseId : null;
    const tabs = ['snapshot','facts','tasks','titles','research','gallery','images','proposals','activity','effects','audit'];
    const tab = caseId && tabs.includes(value.tab) ? value.tab : 'snapshot';
    const scrollTop = Number.isFinite(value.scrollTop) && value.scrollTop >= 0 ? Math.min(value.scrollTop, 10000000) : 0;
    return {section,caseId,tab,scrollTop};
}
export function workbenchListPosition(value) {
    value = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    const text = key => typeof value[key] === 'string' ? value[key].slice(0, 200) : '';
    const batch = typeof value.batch === 'string' && /^[1-9][0-9]*$/.test(value.batch) ? Number(value.batch) : value.batch;
    return {query:text('query'),page:Number.isSafeInteger(value.page) && value.page >= 0 ? Math.min(value.page,100000) : 0,
        batch:Number.isSafeInteger(batch) && batch > 0 ? batch : '',
        status:text('status'),shop:text('shop'),site:text('site')};
}

export function garmentScope() {
    return {
        filters:{query:'', platform:'', dateFrom:'', dateTo:''}, applied:{},
        page:0, limit:20, total:0, rows:[], detail:null, selected:[], zoom:null,
    };
}
export function garmentPrice({price, currency}) {
    if (price == null || price === '') return '未知';
    return currency && /^[\d.,\s]+$/.test(price) ? `${price} ${currency}` : String(price);
}

// Display only. The original color strings remain the basis for all comparisons.
const qcColors = {
    black:'黑色', white:'白色', blue:'蓝色', red:'红色', green:'绿色', yellow:'黄色', pink:'粉色',
    purple:'紫色', orange:'橙色', grey:'灰色', gray:'灰色', brown:'棕色', beige:'米色', cream:'奶油色',
    ivory:'象牙白', khaki:'卡其色', navy:'藏青色', 'navy blue':'藏青色', 'light blue':'浅蓝色',
    'dark blue':'深蓝色', 'sky blue':'天蓝色', burgundy:'酒红色', 'wine red':'酒红色', gold:'金色',
    silver:'银色', multicolor:'多色', unknown:'未知',
};
function qcColorLabel(color) {
    const key = String(color || 'unknown').trim().toLowerCase();
    return Object.hasOwn(qcColors, key) ? qcColors[key] : color;
}

// Only case-local IDs from the frozen usage may be used for QC image requests.
export function garmentUsage(task) {
    const usage = task?.usage;
    if (!Array.isArray(usage?.selected_reference_ids)) return null;
    const report = task.result?.visual_qc?.report || task.status_detail?.review_evidence?.report;
    const color = report?.checks?.find(check => check.name === 'color_material');
    const wrongColor = [report?.comparison_report, report?.skill_report].some(row =>
        row?.primary_defect === 'wrong_color' || row?.critical_defects?.includes('wrong_color'));
    const roles = {structure_only:'仅结构与细节', color_anchor:'同色依据', same_color:'同色参考'};
    const reasons = {size_chart:'尺码表', unusable:'图片不可用', color_unknown:'服装颜色不清晰', limit:'超过上限', less_relevant:'构图匹配度较低'};
    return {
        used:usage.selected_reference_ids.map(id => ({id,role:roles[usage.roles[id]]})),
        excluded:Object.entries(usage.excluded).map(([id,reason]) =>
            ({id,reason:Object.hasOwn(reasons,reason) ? reasons[reason] : /[a-z]/i.test(reason) ? '未选作本次参考图' : reason})),
        lengthStatus:report?.length_status,
        target:usage.target_color, observed:color?.observed_color, status:color?.status || 'unknown', wrongColor,
        targetLabel:qcColorLabel(usage.target_color), observedLabel:qcColorLabel(color?.observed_color),
    };
}

const sortNames = {popular:'Most Popular', rated:'Top Rated', recommend:'Recommend', default:'默认排序'};
const partNames = {category:'类别',garment_kind:'款型',silhouette:'轮廓',fit:'版型',collar:'领型',length:'裙长',
    sleeve_length:'袖长',sleeve_shape:'袖型',closure:'门襟',texture:'面料纹理',cutout:'镂空',belt:'腰带',
    waist:'腰线',pattern:'图案',decoration:'装饰',style:'风格'};
const points = n => Number.isInteger(n) ? (n/10000).toFixed(2) : '未提供';

export function rankedTaskVisible(task, snapshotId) {
    return task.task_type === 'research.bestseller' && !!snapshotId && task.snapshot_id === snapshotId
        && !!(task.result?.ranked || task.status_detail?.ranking_progress);
}

export function rankingProgressText(p) {
    if (p.version === 'homepage-visual-v1') {
        if (p.selection_mode === 'text_sales') {
            const stage = p.phase === 'search' ? '第 '+p.term+' 词 · '+sortNames[p.sort] :
                p.phase === 'paused' ? '暂停待恢复' : '已按标题、销量和页面排名择优';
            return '快速采集 · '+stage+' · 候选 '+p.expected+'/'+p.pool_limit+' · 目标 '+p.k+' 件';
        }
        if (p.pool_limit === 50) {
            const prefix = '第 '+p.term+' 词 · ';
            if (p.phase === 'search') {
                const saved = p.sort === 'rated' && p.sort_count === 1 ? ' · 热门页已保存' : '';
                return prefix+sortNames[p.sort]+saved+' · 累计入围 '+p.expected+'/50 · 已保存 '+p.completed_terms+' 词';
            }
            const reason = p.pool_stop === 'pool_full' ? '候选已满' : '搜索词已用完';
            return reason+' · 曝光 '+p.exposures+' · 去重合格 '+p.shortlist_counts?.eligible+
                ' · 已处理 '+p.processed+'/'+p.expected+' · 已评分 '+p.evaluated_count+' · 图片不可用 '+p.unavailable+
                ' · 硬拒 '+p.rejected+' · 待复核 '+p.review+' · 常规合格 '+p.round_passed;
        }
        if (p.phase === 'search') {
            const prior = p.sort === 'rated' && p.sort_count === 1 ? 'Most Popular 已完成 · ' : '';
            return '第 '+p.term+' 词 · '+prior+sortNames[p.sort]+' 采集中 · 首页 '+p.sort_count+'/'+p.sort_total;
        }
        if (p.shortlist_counts) {
            const {eligible, by_sort: counts} = p.shortlist_counts;
            const prefix = '第 '+p.term+' 词 · 去重后合格 '+eligible+' 件 · ';
            if (!p.expected) return prefix+'本词无可评分商品';
            const sum = row => row.text + row.page;
            const sorts = counts.default ? '默认排序 '+sum(counts.default) :
                '热门 '+sum(counts.popular)+' / 高分 '+sum(counts.rated);
            const text = Object.values(counts).reduce((n,row) => n+row.text,0);
            const phase = {visual:'待评分完成后入库',gallery:'排名已确定',paused:'暂停待恢复'};
            return prefix+'入围 '+p.expected+' 件（'+sorts+'） · 文字择优 '+text+' / 排名补充 '+(p.expected-text)+
                ' · 已处理 '+p.processed+'/'+p.expected+' · 常规合格 '+p.round_passed+
                ' · 复核 '+p.review+' · 图片不可用 '+p.unavailable+' · '+phase[p.phase]+' · 目标 '+p.k+' 件';
        }
        const phase = {search:'采集首页', visual:'尚未录取', gallery:'排名已确定', paused:'暂停待恢复'};
        return '第 '+p.term+' 词 · '+sortNames[p.sort]+' · 首页 '+p.sort_count+'/'+p.sort_total+
            ' · 去重后已处理 '+p.processed+'/'+p.expected+' · 本轮合格 '+p.round_passed+
            ' · 复核 '+p.review+' · 图片不可用 '+p.unavailable+' · '+phase[p.phase];
    }
    const stage = p.phase === 'gallery' ? '名单已冻结' : '暂定入选';
    return '第 '+p.term+'/9 词 · '+sortNames[p.sort]+' · 去重达标 '+p.unique_count+' 件 · 已评 '+p.evaluated_count+
        '/100 · 未评 '+p.unreviewed_count+' · 合格 '+p.qualified_count+' · '+stage+' '+Math.min(p.qualified_count,p.k)+'/'+p.k+
        ' · 第 '+p.k+' 名视觉分 '+points(p.kth_visual)+' · 入选最低视觉分 '+points(p.min_selected_visual)+
        ' · 剩余 '+p.budget_seconds_left+' 秒';
}

export function rankingDetails(row) {
    const score = row.ranking;
    if (!score) return {summary:'未评分'};
    if (score.selection_mode === 'text_sales') {
        return {
            summary:'排名 '+row.original_rank+' · 综合分 '+points(score.total),
            details:'标题匹配 '+score.title_points+' · 销量下限 '+score.sold+' · 页面排名 '+score.page_position,
        };
    }
    const groups = {match:[],difference:[],unknown:[]};
    for (const [key,part] of Object.entries(score.parts)) {
        if (partNames[key]) groups[part.status]?.push(partNames[key]);
    }
    const replaced = row.import_order && row.import_order < row.original_rank;
    return {
        summary:(row.admission === 'reserve' ? '择优递补 · ' : '')+'排名 '+row.original_rank+' · 视觉 '+points(score.visual)+(score.total == null ? '' : ' · 综合 '+points(score.total))+
            (row.import_order ? ' · '+(replaced?'递补':'入选')+'第 '+row.import_order+' 件' : ''),
        details:['首次命中第 '+(row.query_index+1)+' 词 · '+sortNames[row.sort_code],
            '销量下限 '+(row.sold_lower_bound ?? '未提供')+' · 评论下限 '+(row.review_lower_bound ?? '未提供'),
            '匹配 '+(groups.match.join('、')||'无'),'差异 '+(groups.difference.join('、')||'无'),
            '未知 '+(groups.unknown.join('、')||'无'),replaced?'前序商品已跳过，按原排名顺延。':''].filter(Boolean).join(' · ')
    };
}

export function searchGroupRows(data) {
    if (data?.version !== 5 || !Array.isArray(data.rows)) return [];
    const names = {exact:"精准", similar:"相似款", expand:"扩展", fallback:"兜底"};
    const states = {not_generated:"未生成", not_run:"未执行", active:"采集中", completed:"已完成"};
    const reasons = {missing_core:"缺少核心特征", insufficient_features:"特征不足",
        missing_style:"缺少可靠风格", missing_audience:"缺少适用人群", duplicate:"搜索词重复", early_stop:"已提前结束"};
    return data.rows.map(row => ({...row, name:names[row.group],
        label:[states[row.status], reasons[row.reason]].filter(Boolean).join(" · ")}));
}

export function makeLibraryList() {
    const draft = {query:'', platform:'', style:'', dateFrom:'', dateTo:''};
    return {
        draft, applied:{...draft}, facets:{styles:[], platforms:[]}, page:0,
        pageSize:20, rows:[], total:0, requestId:0,
        get pageCount() { return Math.ceil(this.total / this.pageSize); },
        get pages() {
            const first = Math.max(0, Math.min(this.page - 2, this.pageCount - 5));
            return Array.from({length: Math.min(5, this.pageCount)}, (_, i) => first + i);
        },
    };
}

export const garmentCategories = {
    dress:'连衣裙', formal_gown:'礼服裙', jumpsuit:'连体裤', overalls:'背带裤', womens_suit:'女式西装',
    womens_pants_set:'长裤套装', womens_shorts_set:'短裤套装', womens_skirt_set:'半裙套装',
    top:'上衣', blouse:'女式衬衫', shirt:'衬衫', vest:'背心', blazer:'西装外套', jacket:'夹克',
    coat:'大衣', sweater:'毛衣', cardigan:'开衫', pants:'长裤', shorts:'短裤', skirt:'半身裙', shoes:'鞋',
};

const stylingModes = {strict:'严格复刻',coordinate:'智能穿搭',restyle:'智能造型'};
const stylingIssues = {
    analysis_failed:'搭配分析失败', checking_failed:'组内核对失败',
    anchor_failed:'首张造型未通过，请复核首张或重新生成', capacity:'输入图片容量不足',
    product_invalid:'商品分析结果无效', scene_invalid:'构图分析结果无效',
    observation_invalid:'搭配分析结果未通过校验', network:'分析服务连接异常',
    source_unverified:'无法核实商品参考图，请人工核对来源', inputs:'输入图片无法核实，请人工核对选图',
};
const stylingSwitches = {
    conflict_needs_review:'搭配冲突，已保留原模特，请人工核对',
    series_identity_conflict:'原组模特不一致，按授权切换到智能造型',
    styling_role_conflict:'主题造型冲突，按授权切换到智能造型',
    fallback_coordinate:'未找到可靠的首张造型依据，已自动降级为智能穿搭',
    fallback_strict:'构图分析多次失败，已自动降级为严格复刻',
    manual_coordinate:'已手动切换为智能穿搭', manual_strict:'已手动切换为严格复刻',
};

// The server owns the stage and eligibility. A queued image is not proof that generation can start.
export function stylingStatus(report, modes=[]) {
    const {state,issue,diagnostic,mode,switch_reason:reason,failures=0} = report;
    const requested = report.requested_mode || report.requested || mode;
    const fallback = ['fallback_coordinate','fallback_strict'].includes(reason);
    const manual = ['source_unverified','inputs'].includes(issue);
    const pending = ['pending','checking'].includes(state) && failures > 0;
    const waiting = !manual && (pending || (['pending','analyzing','checking','comparing'].includes(state)
        && issue === 'retry_wait'));
    const anchor = state === 'needs_review' && diagnostic === 'anchor_failed';
    const retry = !anchor && (state === 'needs_review' || pending) && report.can_retry !== false;
    const switches = report.can_switch === true && !manual && (state === 'needs_review' || state === 'pending')
        && !anchor && diagnostic !== 'checking_failed'
        ? (mode === 'restyle' ? ['coordinate','strict'] : mode === 'coordinate' ? ['strict'] : [])
            .filter(m => modes?.includes(m)) : [];
    let stage = {
        pending:'等待搭配分析', analyzing:'正在分析搭配', anchor_pending:'等待首张造型通过质检',
        ready:'逐图生成与质检', checking:'等待组内核对', comparing:'正在核对组内一致性',
        reviewed:'组内核对完成', needs_review:'需人工复核', abandoned:'已放弃',
    }[state] || '';
    if (manual && ['pending','analyzing','needs_review'].includes(state)) stage = '需人工核对输入';
    else if (waiting) stage = ['checking','comparing'].includes(state) ? '组内核对等待重试' : '搭配分析等待重试';
    else if (state === 'analyzing' && issue === 'correcting') stage = '正在纠正搭配分析结果';
    else if (state === 'comparing' && issue === 'correcting') stage = '正在纠正组内核对结果';
    const label = fallback ? '已降级为' + stylingModes[mode] + (stage ? ' · ' + stage : '') : stage;
    const issueText = [...new Set([diagnostic,issue].map(key => stylingIssues[key]).filter(Boolean))].join(' · ');
    const tone = state === 'needs_review' || manual ? 'failed' : waiting || fallback ? 'waiting'
        : state === 'reviewed' ? 'succeeded' : '';
    let next = '';
    if (waiting && report.next_at) {
        const utc = String(report.next_at).replace(' ', 'T');
        const date = new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(utc) ? utc : utc+'Z');
        if (Number.isFinite(date.getTime())) next = date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
    }
    return {stage,label,tone,requested,issueText,next,retry,anchor,switches,fallback,manual,
        switchText:stylingSwitches[reason] || ''};
}

export function confirmStylingSwitch(planId, report, mode, modes) {
    if (!stylingStatus(report,modes).switches.includes(mode)) return false;
    return window.confirm('确认将计划 #'+planId+' 切换为'+stylingModes[mode]+'？保留原构图、商品款式、颜色和长度，'
        +'在同一计划中继续生成。仍需质检和人工审批，本次切换不会自动发布。');
}
