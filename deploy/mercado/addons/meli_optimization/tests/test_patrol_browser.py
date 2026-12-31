"""Owl approval and recovery against a disposable database and synthetic marketplace."""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import HttpCase, tagged

from ..domain import image_publish, variant_groups
from ..models.optimization import PREFIX
from .test_patrol_allocation import lines
from .test_patrol_review import PatrolReviewCase
from .test_patrol_schedule import key
from .test_workbench_browser import _prepare_gallery_browser


@tagged('post_install', '-at_install', 'optimization_browser')
class TestPatrolBrowser(PatrolReviewCase, HttpCase):
    browser_size = '1440x1000'

    def _generate(self):
        _prepare_gallery_browser(self)
        # Keep the synthetic listing and its thumbnail on the disposable HTTP server.
        for module in (image_publish, variant_groups):
            self.enterContext(patch.object(module, 'validate_url', return_value='/web/static/img/favicon.ico'))
        line, usage = self.generated(partial=True)
        self.env['ir.config_parameter'].set_param('meli_optimization.store_scope_v2', '1')
        self.editor.password = self.editor.login
        return line, usage

    def _review_browser(self, code):
        self.calls = []
        review = type(self.api)._patrol_review_action

        def track(ui, action, *args, **kwargs):
            self.calls.append(action)
            return review(ui, action, *args, **kwargs)

        self.enterContext(patch.object(type(self.api), '_patrol_review_action', track))
        action = self.env.ref('meli_optimization.workbench_action').id
        self.browser_js(f'/odoo/action-{action}', """
            (async () => {
                const all = selector => [...document.querySelectorAll(selector)];
                const wait = async fn => {
                    for (let i = 0; i < 100; i++) {
                        const result = fn();
                        if (result) return result;
                        await new Promise(resolve => setTimeout(resolve, 100));
                    }
                    throw Error(String(fn) + ' ' + document.body.innerText.slice(-1100));
                };
                const click = async text => (await wait(() => all('.meli-workbench button')
                    .find(b => b.innerText.includes(text) && !b.disabled))).click();
                await wait(() => document.querySelector(".mw-main"));
                const header = await wait(() => document.querySelector('.o_meli_store_switcher button'));
                if (!header.innerText.includes('Patrol shop')) {
                    header.click();
                    (await wait(() => all('.dropdown-item').find(b => b.innerText.includes('Patrol shop')))).click();
                }
                await wait(() => document.querySelector(".mw-scope")?.innerText.includes("Patrol shop"));
                await click('换图审批');
        """ + code + """
                console.log('test successful');
            })().catch(e => console.error(e));
        """, login=self.editor.login, timeout=60)
        self.env.invalidate_all()

    def test_occupied_opens_archived_patrol_without_unarchiving(self):
        owner, _ = self._generate()
        blocked = lines(self.api, self.shop)
        self.assertEqual(self.api._patrol_prepare(blocked)['code'], 'patrol_active')
        self.env['ir.config_parameter'].set_param(
            f'meli_optimization.patrol_history_archived.{self.env.company.id}.{self.shop.id}', str(owner.run_id.id))
        self._review_browser(f"""
                await wait(()=>document.querySelector('.mw-review'));
                await click('自动换图巡检');
                await click('巡检历史');
                await click('查看明细');
                (await wait(()=>document.querySelector('.pt-lines summary'))).click();
                await click('查看已有巡检任务 · 批次 #{owner.run_id.id} · 明细 #{owner.id}');
                await wait(()=>document.querySelector('.pt-lines details[open]')?.innerText.includes('查看审批'));
                await click('巡检历史');
                await wait(()=>all('.mw-patrol article h2').some(h=>h.innerText.includes('#{blocked.run_id.id} ·')));
                if (all('.mw-patrol article h2').length !== 1) throw Error('Archive changed');
        """)
        self.assertEqual(self.calls, [])

    def test_synced_patrol_plan_preview_requires_explicit_handoff(self):
        _prepare_gallery_browser(self)
        for module in (image_publish, variant_groups):
            self.enterContext(patch.object(module, 'validate_url', return_value='/web/static/img/favicon.ico'))
        line, usage = self.reserve()
        self.api._patrol_generate_step(line)
        tasks = self.tasks.browse(usage.task_ids)
        for i, task in enumerate(tasks[:-1]):
            self.succeed(task, usage.plan_id, 81 + i)
        tasks[-1].claim(['image.generate'])
        tasks[-1]._set(dict(status_detail=dict(code='host_review_required'),
                            lease_expires_at=fields.Datetime.now() - timedelta(minutes=2)))
        self.api._patrol_collect(line)
        self.sync_first_gallery(line)
        self.env['ir.config_parameter'].set_param('meli_optimization.store_scope_v2', '1')
        self.editor.password = self.editor.login
        self._review_browser("""
                await wait(()=>document.querySelector('.mw-review'));
                await click('商品优化');
                await wait(()=>all('.mw-main button').some(b=>b.innerText.includes('同步本页价格') && !b.disabled));
                const row = await wait(()=>all('.mw-table tbody tr').find(r=>r.textContent.includes('MLM811902')));
                row.querySelector('.mw-link').click();
                await click('爆款复刻');
                await click('预览统一图片方案');
                const preview = await wait(()=>document.querySelector('.mw-modal .mw-preview'));
                const transfer = () => preview.querySelector('button');
                if (!transfer().disabled || preview.querySelectorAll('img').length !== 4)
                    throw Error('Expected three generated pictures and a chart, with handoff gated');
                preview.querySelector('input[type=checkbox]').click();
                await wait(()=>!transfer().disabled);
                transfer().click();
                await wait(()=>document.querySelectorAll('.mw-review .rv-detail [data-slot]').length === 4);
        """)
        self.assertEqual(line.state, 'review')
        self.assertFalse(line.proposal_id or line.confirmation_id or line.publication_id)
        self.send.assert_not_called()

    def test_composition_warning_follows_the_manual_image_only(self):
        line, usage = self._generate()
        second = line.decision['generation']['slots'][1]['artifact_id']
        self.enterContext(patch.object(type(self.api), '_patrol_manual_reviews',
                                       return_value={second: dict(composition_changed=True)}))
        self._review_browser("""
                const detail = await wait(() => document.querySelector('.mw-review .rv-detail'));
                const tiles = () => all('.mw-review [data-slot]');
                await wait(() => tiles().length === 4);
                if (!detail.innerText.includes('质检通过 2 张') || !detail.innerText.includes('人工确认 1 张')
                    || !tiles()[1].innerText.includes('构图偏差')) throw Error('Wrong manual QC counts or marker');
                tiles()[1].click();
                await wait(() => detail.innerText.includes('质检发现构图偏差'));
                tiles()[3].click();
                await wait(() => !detail.innerText.includes('质检发现构图偏差'));
        """)
        self.assertFalse(self.calls)
        self.send.assert_not_called()

    def test_skip_after_binding_change(self):
        line, usage = self._generate()
        self.api.workbench_garment_binding_unbind(usage.reference['binding_id'], usage.reference['binding_rev'], key())
        self._review_browser("""
                const detail = await wait(() => document.querySelector('.mw-review .rv-detail'));
                await wait(() => detail.innerText.includes('图库绑定已变化'));
                const approve = () => all('.mw-review button').find(b => b.innerText.includes('通过并发布到 Patrol shop'));
                if (!detail.innerText.includes('MLM811902') || !detail.innerText.includes('服装参考')
                    || detail.querySelectorAll('[data-slot]').length !== 4 || !approve()?.disabled)
                    throw Error('Expected the original images and a partial-result confirmation');
                detail.querySelector('input[type=checkbox]').click();
                await wait(() => !approve().disabled);
                await click('跳过本轮');
                await wait(() => detail.innerText.includes('已跳过本轮'));
        """)
        self.assertEqual(self.calls, ['skip'])
        self.assertEqual(line.state, 'skipped')
        self.assertEqual(usage.decision['action'], 'skip')
        self.assertFalse(line.proposal_id or line.confirmation_id or line.publication_id)
        self.send.assert_not_called()

    def test_reorder_and_approve_once(self):
        line, usage = self._generate()
        first, _, third, _ = usage.task_ids
        self._review_browser("""
                const tiles = () => all('.mw-review [data-slot]');
                const order = () => tiles().map(b => b.dataset.slot).join(',');
                await wait(() => tiles().length === 4);
                const [a,b,c,chart] = tiles().map(b => b.dataset.slot);
                const dataTransfer = new DataTransfer();
                const drag = type => new DragEvent(type, {dataTransfer,bubbles:true,cancelable:true});
                tiles()[2].dispatchEvent(drag('dragstart'));
                tiles()[0].dispatchEvent(drag('drop'));
                await wait(() => order() === [c,a,b,chart].join(','));
                tiles()[0].focus();
                const right = () => document.activeElement.dispatchEvent(
                    new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));
                right();
                await wait(() => order() === [a,c,b,chart].join(','));
                if (document.activeElement.dataset.slot !== c) throw Error('selection lost keyboard focus');
                right();
                await wait(() => order() === [a,b,c,chart].join(','));
                tiles()[1].click();
                await wait(() => tiles()[1].getAttribute('aria-pressed') === 'true');
                await click('设为主图');
                await wait(() => order() === [b,a,c,chart].join(','));
                await click('恢复默认');
                await wait(() => order() === [a,b,c,chart].join(','));
                tiles()[2].click();
                await click('设为主图');
                await wait(() => order() === [c,a,b,chart].join(','));
                for (const id of [chart,b]) {
                    tiles().find(el => el.dataset.slot === id).click();
                    await wait(() => tiles().some(el => el.dataset.slot === id && el.getAttribute('aria-pressed') === 'true'));
                    await click('移除');
                    await wait(() => !tiles().some(el => el.dataset.slot === id));
                }
                if (order() !== [c,a].join(',')) throw Error('wrong final order');
                const approve = () => all('.mw-review button').find(b => b.innerText.includes('通过并发布到 Patrol shop'));
                if (!approve().disabled) throw Error('partial approval without confirmation');
                document.querySelector('.mw-review input[type=checkbox]').click();
                const submit = await wait(() => !approve().disabled && approve());
                submit.click();
                submit.click();
                await wait(() => document.querySelector('.mw-review')?.innerText.includes('已批准，等待开启平台写入'));
                const filter = document.querySelector('.mw-review select');
                filter.value = 'approved';
                filter.dispatchEvent(new Event('change',{bubbles:true}));
                await wait(() => document.querySelector('.mw-review .rv-list button.active'));
                if (order() !== [c,a].join(',') || approve()) throw Error('incorrect approved history');
                await click('自动换图巡检');
                await wait(() => !document.querySelector('.mw-review'));
        """)
        self.assertEqual(self.calls, ['draft', 'approve'])
        self.assertEqual(line.proposal_id.payload['task_ids'], [third, first])
        self.assertEqual([s['kind'] for s in line.manifest['slots']], ['generated', 'generated'])
        self.assertTrue(usage.decision['accept_partial'])
        self.assertEqual(self.env[PREFIX + 'confirmation'].search_count([('proposal_id', '=', line.proposal_id.id)]), 1)
        self.assertFalse(line.publication_id)
        self.send.assert_not_called()

    def test_library_binding_form(self):
        _prepare_gallery_browser(self)
        self.env['ir.config_parameter'].set_param('meli_optimization.store_scope_v2', '1')
        self.editor.password = self.editor.login
        self._review_browser("""
                await click('爆款图库');
                await click('绑定商品 · 0');
                const select = await wait(() => document.querySelector('.mw-binding select'));
                const shop = [...select.options].find(option => option.innerText.includes('Patrol shop'));
                select.value = shop.value;
                select.dispatchEvent(new Event('change', {bubbles:true}));
                const text = document.querySelector('.mw-binding textarea');
                text.value = 'MLM811902';
                text.dispatchEvent(new Event('input', {bubbles:true}));
                await click('校验商品');
                await click('确认绑定');
                await wait(() => document.querySelector('.mw-binding')?.innerText.includes('已绑定 1 个商品'));
                await wait(() => all('.mw-binding-item').some(el => el.innerText.includes('未使用')));
                window.confirm = () => true;
                await click('解绑');
                await wait(() => document.querySelector('.mw-binding')?.innerText.includes('已解绑'));
        """)
