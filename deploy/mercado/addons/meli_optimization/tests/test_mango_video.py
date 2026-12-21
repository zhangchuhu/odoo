import os
from unittest.mock import patch

import requests

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user

from .garment_common import GarmentCase
from .test_workbench_browser import _prepare_gallery_browser
from ..models import optimization
from ..models.optimization import PREFIX


@tagged('post_install', '-at_install')
class MangoVideoCase(GarmentCase, HttpCase):
    def setUp(self):
        super().setUp()
        self.version = self.collect(title='Dress')
        self.garment = self.version.garment_id
        self.selection = dict(garment_id=self.garment.id, version_id=self.version.id)
        self.enable_cos()
        self.startPatcher(patch.dict(
            os.environ, MANGO_GALLERY_TOKEN='test-key',
            MANGO_GALLERY_ACTORS=f'{self.editor.id}, {self.reader.id}',
            MANGO_SERVICE_URL='https://mango.test'))
        self.startPatcher(patch.object(optimization, '_image_mode', return_value='cos_direct'))

    def post(self, action, status=200, token='test-key', **values):
        data = dict({'company_id': 1, 'actor_id': self.editor.id}, **values)
        response = self.url_open('/mango/gallery/' + action, json=data,
                                 headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(response.status_code, status, response.content[:200])
        return response

    def deliver(self, key, source='automatic', status=200, sync_order=1797415200000000, **changes):
        metadata = dict(project_id='project', task_id=key, skill_id='skill', duration=12.5,
                        width=720, height=1280, sha256='a' * 64,
                        generated_at='2026-12-16T10:00:00Z', source=source)
        if sync_order is not None:
            metadata['sync_order'] = sync_order
        values = dict(self.selection, delivery_id=key, metadata=metadata)
        values.update(changes)
        return self.post('deliver', status, **values).json()


class TestMangoVideo(MangoVideoCase):
    def test_scope_and_permissions(self):
        self.post('list', 401, token='wrong')
        self.post('list', 403, company_id=self.other.id)
        self.post('list', 403, actor_id=1)
        self.post('list', 403, actor_id=True)
        with patch.dict(os.environ, MANGO_GALLERY_ACTORS=str(self.reader.id)):
            self.post('list', 403)
        self.reader.active = False
        self.post('list', 403, actor_id=self.reader.id)
        self.reader.active = True
        page = self.post('list', actor_id=self.reader.id, filters={'query': 'Dress'}, page=0).json()
        self.assertFalse(page['can_edit'])
        self.assertEqual(page['rows'][0]['id'], self.garment.id)
        detail = self.post('detail', **self.selection, write=True).json()
        self.assertTrue(detail['can_edit'])
        self.assertEqual(detail['title'], 'Dress')
        self.post('detail', 403, **self.selection, write=True, actor_id=self.reader.id)
        self.deliver('denied', status=403, actor_id=self.reader.id)
        self.deliver('denied', status=403, company_id=self.other.id)
        self.env['ir.config_parameter'].set_param('garment.enabled', '0')
        self.post('list', 403, filters={}, page=0)

    def test_wrong_company_membership_and_company_switch(self):
        other = new_test_user(self.env, 'mango_other', 'meli_optimization.group_editor',
                              company_id=self.other.id)
        with patch.dict(os.environ, MANGO_GALLERY_ACTORS=str(other.id)):
            self.post('list', 403, actor_id=other.id)
        self.deliver('mango')
        self.reader.write(dict(company_ids=[Command.link(self.other.id)]))
        switched = self.ui.with_user(self.reader).with_company(self.other)
        video = self.env[PREFIX + 'garment.video'].search([], limit=1)
        with self.assertRaises(AccessError):
            video.with_env(switched.env).check_access('read')
        with self.assertRaises(AccessError):
            switched.workbench_garment_video(self.garment.id, video.id)

    def test_version_and_image_scope(self):
        with patch.object(optimization, '_image_mode', return_value='database'):
            current = self.collect([2])
            self.identity = dict(self.identity, item_key='419690884')
            other = self.collect([3])
        self.post('detail', 409, **self.selection, write=False)
        self.post('check-delivery', 403, **self.selection, actor_id=self.reader.id)
        self.post('check-delivery', 409, garment_id=self.garment.id, version_id=other.id)
        self.post('check-delivery', 400, **self.selection, write=False)
        self.assertEqual(self.post('check-delivery', **self.selection).json(), {'ok': True})
        self.assertFalse(self.ui._garment_videos(self.garment))
        self.deliver('foreign', status=409, version_id=other.id)
        self.deliver('historical')
        detail = self.ui.with_user(self.reader).workbench_garment_detail(self.garment.id)
        self.assertEqual(detail['version_id'], current.id)
        self.assertEqual(detail['videos'][0]['version_id'], self.version.id)
        line = self.version.line_ids
        image = dict(self.selection, artifact_id=line.artifact_id.id, thumbnail=False)
        self.assertEqual(self.post('image', **image).content, self.png(1))
        self.post('image', 409, **dict(image, version_id=current.id))
        self.post('image', 409, **dict(image, thumbnail=True))
        thumb = dict(image, thumbnail=True, artifact_id=line.thumb_id.id)
        self.assertEqual(self.post('image', actor_id=self.reader.id, **thumb).content, self.png(1, 12))

    def test_late_delivery_keeps_newest_sync_as_default(self):
        self.deliver('v2', 'manual', sync_order=1000000000000000)
        self.deliver('v1', sync_order=999999999999999)
        self.deliver('v1', sync_order=999999999999999)
        self.deliver('v1', sync_order=1000000000000001, status=409)
        latest, older = self.ui.with_user(self.reader).workbench_garment_detail(self.garment.id)['videos']
        self.assertTrue(latest['is_default'])
        self.assertEqual(latest['source'], 'manual')
        self.assertFalse(older['is_default'])
        self.assertLess(latest['id'], older['id'])

    def test_sync_order_required(self):
        for value in (None, 0, -1, True, 1.5, '1', 2**63):
            with self.subTest(sync_order=value):
                self.deliver('invalid', status=400, sync_order=value)

    def test_delivery_replay_and_resolve(self):
        self.assertEqual(self.deliver('v1'), {'ok': True})
        self.deliver('v2', 'manual')
        self.deliver('v1')
        self.deliver('v1', 'manual', 409)
        self.deliver('bad', status=400, metadata={'url': 'https://untrusted.test/video.mp4'})
        ui = self.ui.with_user(self.reader)
        self.assertEqual(ui.workbench_garments({})['rows'][0]['video_count'], 2)
        latest, first = ui.workbench_garment_detail(self.garment.id)['videos']
        self.assertTrue(latest['is_default'])
        self.assertEqual(latest['source'], 'manual')
        self.assertFalse(first['is_default'])
        self.assertEqual(first['version_id'], self.version.id)
        video = self.env[PREFIX + 'garment.video'].browse(first['id'])
        with self.assertRaises(AccessError):
            video.with_user(self.editor).write({'delivery_id': 'other'})
        with patch('odoo.addons.meli_optimization.models.garment_video.requests.post') as resolve:
            resolve.return_value.status_code = 200
            resolve.return_value.json.return_value = dict(url='https://cdn.test/signed', cover_url='')
            with self.assertRaises(ValidationError):
                ui.workbench_garment_video(self.garment.id, -1)
            resolve.assert_not_called()
            result = ui.workbench_garment_video(self.garment.id, first['id'])
            self.assertEqual(result['url'], 'https://cdn.test/signed')
            self.assertEqual(resolve.call_args.kwargs['json'], dict(company_id=1, delivery_id='v1'))
            ui.workbench_garment_video(self.garment.id, first['id'], download=True)
            self.assertTrue(resolve.call_args.kwargs['json']['download'])
            resolve.return_value.json.return_value = dict(url='javascript:alert(1)')
            with self.assertRaises(ValidationError):
                ui.workbench_garment_video(self.garment.id, first['id'])
            resolve.side_effect = requests.Timeout()
            with self.assertRaises(ValidationError):
                ui.workbench_garment_video(self.garment.id, latest['id'])
        self.assertNotIn('signed', str(video.metadata))


@tagged('optimization_browser')
class TestMangoBrowser(MangoVideoCase):
    def test_video_history_and_unavailable_preview(self):
        self.deliver('v1')
        self.deliver('v2', 'manual')
        _prepare_gallery_browser(self)
        action = self.env.ref('meli_optimization.workbench_action').id
        with patch('odoo.addons.meli_optimization.models.garment_video.requests.post',
                   side_effect=requests.Timeout()) as resolve:
            self.browser_js(f'/odoo/action-{action}', """
                (async () => {
                    const wait = async fn => {
                        for (let n=0; n<120; n++) {
                            const result = fn();
                            if (result) return result;
                            await new Promise(resolve => setTimeout(resolve,100));
                        }
                        throw Error('Timeout ' + fn);
                    };
                    const click = async text => (await wait(() =>
                        [...document.querySelectorAll('.meli-workbench button')].find(b =>
                            b.innerText.includes(text) && b.getClientRects().length))).click();
                    await click('公司图库');
                    await click('视频 2 条');
                    const rows = await wait(() => document.querySelector('.mw-garment-videos'));
                    if (!rows.innerText.includes('默认') || !rows.innerText.includes('手动同步')
                            || !rows.innerText.includes('历史') || !rows.innerText.includes('自动生成'))
                        throw Error('Missing delivery history');
                    await click('预览');
                    await wait(() => document.body.innerText.includes('商品视频暂不可用'));
                    console.log('test successful');
                })().catch(error => console.error(error));
            """, login='admin', timeout=60)
            self.assertEqual(resolve.call_args.kwargs['json']['delivery_id'], 'v2')
