"""Search batches share the detail queue, tab coordinator and full-gallery writer."""
import uuid
from collections import Counter

from odoo import api, models
from odoo.exceptions import ValidationError

from .optimization import PREFIX
from ..domain.keyword_collection import ROUNDS, search_url, settings, shortlist, sort_label


class KeywordBatch(models.Model):
    _inherit = PREFIX + 'detail.link'

    @api.model
    def _next_collectable(self):
        """Keep one verification tab per company and platform for keyword imports."""
        pending = [('state', 'in', ['queued', 'running'])]
        kinds = ('keyword', 'keyword_item')
        job = self.search(pending, order='id', limit=1)
        if not job or job.destination not in kinds:
            return job
        waiting = self.search_fetch([('state', '=', 'waiting'), ('destination', 'in', kinds)],
                                    ['company_id', 'target'])
        blocked = {(j.company_id.id, j.target['platform']) for j in waiting}
        if (job.company_id.id, job.target['platform']) not in blocked:
            return job
        for other in self.search_fetch(pending + [('id', '>', job.id)],
                                       ['company_id', 'destination', 'target'], order='id'):
            if other.destination not in kinds or (other.company_id.id, other.target['platform']) not in blocked:
                return other
        return self.browse()

    def _keyword_next(self):
        self.ensure_one()
        pages = (self.observed_metadata or {}).get('pages', {})
        return next((code for code in ROUNDS[self.target['platform']] if code not in pages), None)

    def _keyword_page(self, code, cards):
        """The worker holds the parent lock. Commit each page and fan out only on the last."""
        self.ensure_one()
        if (self.destination != 'keyword' or self.state not in ('running', 'queued') or
                not code or code != self._keyword_next() or not isinstance(cards, list)):
            raise ValidationError('采集任务状态或首页排序不匹配')
        pages = dict((self.observed_metadata or {}).get('pages', {}))
        pages[code] = cards
        counts = {name: len(rows) for name, rows in pages.items()}
        if len(pages) < len(ROUNDS[self.target['platform']]):
            self.write(dict(observed_metadata=dict(pages=pages, counts=counts),
                            message=f"{sort_label(self.target['platform'], code)} 已读取 {len(cards)} 件，等待下一排序"))
            return
        selected, duplicates, invalid = shortlist(self.target, pages)
        ui = self.env[PREFIX + 'case'].with_user(self.submitted_by).with_company(self.company_id)
        ui._authorize()
        ids, summaries = [], {}
        for card in selected:
            key = str(uuid.uuid5(uuid.UUID(self.request_key), card['product_id']))
            job_id = ui._detail_submit('keyword_item', card['url'], key, card=card)
            ids.append(job_id)
            summaries[str(job_id)] = {k: card[k] for k in ('title', 'sales_text', 'sort')}
        self.write(dict(state='done', message=f'首页采集完成，符合条件 {len(ids)} 件',
                        observed_metadata=dict(counts=counts, duplicates=duplicates, invalid=invalid, ids=ids, summaries=summaries)))


class KeywordWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def workbench_keyword_submit(self, config, request_key):
        self._authorize()
        try:
            target = settings(config)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        return self._detail_submit('keyword', search_url(target), request_key, keyword=target)

    @api.model
    def workbench_keyword_jobs(self):
        self._authorize('worker')
        parents = self._detail_jobs('keyword')
        ids = [i for p in parents for i in (p.observed_metadata or {}).get('ids', [])]
        jobs = self.env[PREFIX + 'detail.link'].sudo().search_fetch([
            ('id', 'in', ids), ('company_id', '=', self.env.company.id), ('destination', '=', 'keyword_item')],
            ['target', 'state', 'message', 'library_id', 'url'])
        items = {j.id: dict(id=j.id, target=j.target, state=j.state, message=j.message,
                            library_id=j.library_id.id, url=j.url) for j in jobs}
        rows = []
        for parent in parents:
            meta = parent.observed_metadata or {}
            summaries = meta.get('summaries', {})
            children = [dict(items[i], **summaries.get(str(i), {})) for i in meta.get('ids', []) if i in items]
            states = Counter(item['state'] for item in children)
            state, message = parent.state, parent.message
            if state == 'done' and children:
                state = ('waiting' if states['waiting'] else
                         'running' if states['queued'] or states['running'] else 'failed' if states['failed'] else
                         'cancelled' if states['cancelled'] else 'done')
                message = (f"已入库 {states['done']} / {len(children)} 件 · 等待验证 {states['waiting']} 件"
                           f" · 失败 {states['failed']} 件 · 取消 {states['cancelled']} 件")
            rows.append(dict(id=parent.id, target=parent.target, state=state, message=message,
                             counts=meta.get('counts', {}), duplicates=meta.get('duplicates', 0),
                             invalid=meta.get('invalid', 0), failed_count=states['failed'], items=children))
        return rows

    @api.model
    def workbench_keyword_action(self, job_id, action):
        self._authorize()
        if type(job_id) is not int or job_id <= 0:
            raise ValidationError('采集任务编号无效')
        job = self.env[PREFIX + 'detail.link'].sudo().search([
            ('company_id', '=', self.env.company.id), ('id', '=', job_id),
            ('destination', 'in', ['keyword', 'keyword_item'])], limit=1)
        if not job:
            raise ValidationError('搜索词任务不存在')
        if action == 'retry_failed':
            # The parent completes when it creates the item jobs. The displayed
            # batch can still be running or waiting for platform verification.
            if job.destination != 'keyword' or job.state != 'done':
                raise ValidationError('请选择已完成首页采集的搜索词批次')
            failed = job.search([
                ('company_id', '=', self.env.company.id), ('destination', '=', 'keyword_item'),
                ('id', 'in', (job.observed_metadata or {}).get('ids', [])), ('state', '=', 'failed'),
            ], order='id')
            failed._queue_detail_retry()
            return len(failed)
        if job.destination == 'keyword' and job.state == 'done' and action == 'cancel':
            children = job.search([('company_id', '=', self.env.company.id), ('destination', '=', 'keyword_item'),
                                   ('id', 'in', job.observed_metadata['ids']),
                                   ('state', 'in', ['queued','running','waiting','failed'])], order='id')
            for child in children:
                self._detail_action('keyword_item', child.id, action)
            return True
        return self._detail_action(job.destination, job_id, action)
