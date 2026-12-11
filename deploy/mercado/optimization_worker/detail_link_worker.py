"""Local single-consumer product-link worker. The OS lock is released on crash."""
import base64
import datetime
import fcntl
import hashlib
import io
import json
import logging
from urllib.parse import urlsplit
from pathlib import Path
import time

from PIL import Image
from playwright.sync_api import sync_playwright
from odoo.addons.meli_optimization.domain import canonical_hash
from odoo.addons.meli_optimization.domain.detail_link import parse_detail_link
from .direct_gallery import gallery_event
from .gallery_download import fetch_verified_source

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger(__name__)


class Cancelled(Exception):
    pass


class Verification(Exception):
    pass


def checkpoint(job):
    job.env.cr.execute('SELECT state FROM meli_optimization_detail_link WHERE id=%s FOR UPDATE', [job.id])
    if job.env.cr.fetchone()[0] not in ('queued', 'running'):
        raise Cancelled()
    job.invalidate_recordset()


def verification_page(page):
    path = urlsplit(page.url).path.lower()
    return any(part in path for part in ('captcha','challenge','verification')) or page.locator(
        'iframe[src*="captcha"]:visible, #captcha:visible, [id="challenge-running"]:visible').count() > 0


def observe(page, job):
    target = job.target
    page.goto(job.url, wait_until='domcontentloaded', timeout=45000)
    if verification_page(page):
        raise Verification('等待人工验证，请在采集窗口完成验证后点击重试')
    actual = parse_detail_link(page.url)
    if (actual['platform'],actual['item']) != (target['platform'],target['item']):
        raise ValueError('打开后的商品与提交链接不一致')
    folder = ROOT / ('shein_extension' if target['platform']=='shein-us' else 'chrome_extension')
    scripts = [folder/'gallery_visible.js', folder/'direct_gallery.js', ROOT/'detail_link_read.js']
    reader = '\n'.join(p.read_text() for p in scripts)
    data = page.evaluate('async target => {'+reader+'\nreturn await readDetailLink(target);}',target)
    final = parse_detail_link(data['href'])
    if (final['platform'],final['item']) != (target['platform'],target['item']):
        raise ValueError('商品页身份已变化')
    event = gallery_event(target['platform']+':'+target['item'], data['observation'])
    attrs = json.loads(data['observation']['variant'])[2]
    variant = {'listing':data['listing'],'options':attrs,'scope':'variant' if attrs else 'product'}
    return event['manifest']['images'], variant, data['metadata']


def collect(job, page):
    checkpoint(job)
    job.write({'state':'running','message':'正在核对详情页和款式'})
    job.env.cr.commit()
    sources, variant, metadata = observe(page, job)
    signature = canonical_hash([variant,sources])
    checkpoint(job)
    images = list(job.images or []) if job.manifest == signature else []
    job.write({'manifest':signature,'images':images,'message':f'正在保存原图 {len(images)}/{len(sources)}'})
    job.env.cr.commit()
    for index, source in enumerate(sources[len(images):],start=len(images)):
        raw = fetch_verified_source(source,job.target['platform'])
        with Image.open(io.BytesIO(raw)) as image:
            width,height=image.size
            mime=Image.MIME[image.format]
        checkpoint(job)
        artifact = job.case_id.workbench_upload_garment(job.case_id.id,base64.b64encode(raw).decode(),mime)
        images.append(dict(image_id=f'{job.target["item"]}:{index}',order=index,role='primary' if index==0 else 'gallery',
                           artifact_id=str(artifact),source=source,width=width,height=height,mime_type=mime,
                           sha256=hashlib.sha256(raw).hexdigest(),evidence_ids=['detail']))
        job.write({'images':images,'message':f'已保存原图 {len(images)}/{len(sources)}'})
        job.env.cr.commit()
    checkpoint(job)
    job._finish(variant,metadata,datetime.datetime.now(datetime.timezone.utc).isoformat())
    job.env.cr.commit()


def run(env, directory):
    directory = Path(directory)
    with (directory/'detail-link.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        jobs = env['meli.optimization.detail.link']
        context = api = None
        waiting_tabs = {}
        try:
            while True:
                env.invalidate_all()
                for job_id, tab in list(waiting_tabs.items()):
                    waiting_job = jobs.browse(job_id)
                    if tab.is_closed() or waiting_job.state != 'waiting':
                        if not tab.is_closed() and waiting_job.state != 'queued':
                            tab.close()
                        if waiting_job.state != 'queued' or tab.is_closed():
                            waiting_tabs.pop(job_id)
                    elif not verification_page(tab):
                        try:
                            actual = parse_detail_link(tab.url)
                        except ValueError:
                            continue
                        if actual['item'] == waiting_job.target['item']:
                            jobs.env.cr.execute("UPDATE meli_optimization_detail_link SET state='queued' WHERE id=%s AND state='waiting'",[job_id])
                job = jobs.search([('state','in',['queued','running'])],order='id',limit=1)
                env.cr.commit()
                if not job:
                    time.sleep(4)
                    continue
                job = job.with_company(job.company_id)
                page = None
                try:
                    if not context:
                        if not api:
                            api = sync_playwright().start()
                        context = api.chromium.launch_persistent_context(str(directory/'detail-link-browser'),
                            channel='chrome',headless=False,accept_downloads=False)
                    page = waiting_tabs.pop(job.id, None) or context.new_page()
                    collect(job,page)
                except Exception as err:
                    env.cr.rollback()
                    try:
                        checkpoint(job)
                        message = str(err).splitlines()[0][:300] or '读取失败'
                        job.write({'state':'waiting' if isinstance(err,Verification) else 'failed','message':message})
                        env.cr.commit()
                    except Cancelled:
                        env.cr.rollback()
                    LOG.info('Detail link job %s: %s',job.id,type(err).__name__)
                    if isinstance(err,Verification):
                        waiting_tabs[job.id] = page
                        page = None
                finally:
                    if page and not page.is_closed():
                        page.close()
                    if context and context.browser and not context.browser.is_connected():
                        context=None
        finally:
            if context:
                context.close()
            if api:
                api.stop()
