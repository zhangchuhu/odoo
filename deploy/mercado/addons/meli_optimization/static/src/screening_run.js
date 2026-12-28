/** @odoo-module **/
import { Component, onWillStart, onWillDestroy, useState } from '@odoo/owl';
import { useService } from '@web/core/utils/hooks';

const ACTIVE = ['running','queued','retry','cancelling'];
const LABELS = {
    preview:'待确认',queued:'排队中',running:'采集中',retry:'等待重试',succeeded:'完成',
    failed:'失败',partial:'部分成功',cancelling:'取消中',cancelled:'已取消',restricted:'不可访问',
    authorization:'核对授权',order_search:'查询订单',order_details:'读取订单',
    listing_search:'查询商品',parent_details:'核对母商品',product_details:'读取商品',
};

export class ScreeningRunPanel extends Component {
    static template = 'meli_optimization.ScreeningRunPanel';
    static props = ['stores','currentShopId','enabled','onOpenBatch','onClose','onActivity','runId?'];
    setup() {
        this.orm=useService('orm');
        this.state=useState({ids:this.props.stores.filter(s=>s.available && s.id===this.props.currentShopId).map(s=>s.id),
            stockOp:'gt',stock:'',salesOp:'lt',sales:'',window:'rolling_168h',allSizes:false,
            error:'',busy:false,run:null,history:[],page:0,more:false,dirty:false});
        this.sequence=0;
        onWillStart(()=>this.props.runId ? this.show(this.props.runId) : this.history(0));
        onWillDestroy(()=>{this.destroyed=true; this.sequence++; clearTimeout(this.timer); this.props.onActivity(false,false);});
    }
    label(value) { return LABELS[value] || value || '—'; }
    count(line,key) { return line.counts?.[key] ?? '—'; }
    active(run) { return ACTIVE.includes(run?.state); }
    get local() {
        return this.props.stores.some(shop => shop.account_type === 'local' && this.state.ids.includes(shop.id));
    }
    selectable(shop) {
        return shop.available && (!this.state.ids.length || (shop.account_type === 'local') === this.local);
    }
    get metrics() {
        if (this.state.run?.criteria.orders_max !== undefined) {
            return {evaluated:'已评估商品', matched:'清单商品', diagnostics:'异常'};
        }
        return {evaluated:'已评估链接',matched:'命中变体组',created:'新建',existing:'已有',unresolved:'待核对',diagnostics:'异常'};
    }
    change() {
        this.key=null;
        this.state.run=null;
        this.state.error='';
        this.state.dirty=true;
        this.props.onActivity(false,true);
    }
    toggle(id) {
        const ids=this.state.ids;
        this.state.ids=ids.includes(id) ? ids.filter(i=>i!==id) : [...ids,id];
        if (this.local && this.state.salesOp === 'off') this.state.salesOp = 'lt';
        this.change();
    }
    selectAll() {
        const eligible = this.props.stores.filter(s => s.available);
        const local = this.state.ids.length ? this.local : eligible[0]?.account_type === 'local';
        this.state.ids = eligible.filter(shop => (shop.account_type === 'local') === local).map(shop => shop.id);
        if (local && this.state.salesOp === 'off') this.state.salesOp = 'lt';
        this.change();
    }
    example() {
        Object.assign(this.state,{stockOp:'gt',stock:'15',salesOp:'lt',sales:this.local ? '5' : '3',window:'rolling_168h',allSizes:false});
        this.change();
    }
    async fetchRun(action,args,background=false) {
        const s=this.state;
        if (s.busy || this.destroyed) return;
        clearTimeout(this.timer);
        const sequence=++this.sequence;
        s.busy=!background;
        this.props.onActivity(s.busy,s.dirty);
        s.error='';
        try {
            const result=await this.orm.call('meli.optimization.case','workbench_screen_run'+action,args);
            if (this.sequence!==sequence) return;
            if (action==='s') {
                Object.assign(s,{history:result.rows,page:args[0],more:result.more,run:null});
            } else {
                s.run=result;
                if (result.state!=='preview') {
                    s.dirty=false;
                    this.key=null;
                }
            }
        } catch (error) {
            if (this.sequence===sequence) s.error=error.data?.message || error.message || '读取失败，请重试';
        } finally {
            if (this.sequence===sequence) {
                s.busy=false;
                this.props.onActivity(false,s.dirty);
                if (this.active(s.run)) this.timer=setTimeout(()=>this.show(s.run.run_id,true),5000);
            }
        }
    }
    history(page) { return this.fetchRun('s',[page]); }
    show(id,background=false) { return this.fetchRun('_status',[id],background); }
    preview() {
        const s=this.state;
        const filters = {stock_op:s.stockOp, stock_value:Number(s.stock)};
        if (this.local) {
            Object.assign(filters, {orders_op:s.salesOp, orders_value:Number(s.sales), window:'rolling_168h'});
        } else {
            Object.assign(filters, {sales_op:s.salesOp, require_all_skus_in_stock:s.allSizes});
            if (s.salesOp!=='off') Object.assign(filters,{sales_value:Number(s.sales),window:s.window});
        }
        this.key ||= crypto.randomUUID();
        return this.fetchRun('_preview',[[...s.ids],this.key,filters]);
    }
    confirm() { return this.fetchRun('_confirm',[this.state.run.run_id,this.state.run.digest]); }
    retry(line) {
        if (line.error_code==='checkpoint_expired' && !window.confirm('检查点已过期，重新采集原时间段？')) return;
        return this.fetchRun('_retry',[this.state.run.run_id,line.id]);
    }
    cancel() {
        if (window.confirm('停止尚未完成的店铺？已保存的批次将保留。')) {
            return this.fetchRun('_cancel',[this.state.run.run_id]);
        }
    }
}
