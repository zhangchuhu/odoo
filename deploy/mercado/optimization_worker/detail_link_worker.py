"""Local single-consumer product-link worker. The OS lock is released on crash."""
import base64
import datetime
import fcntl
import hashlib
import io
import json
import logging
from pathlib import Path
import time

from PIL import Image
from .detail_link_codex import capture, Verification
from odoo.addons.meli_optimization.domain import canonical_hash
from odoo.addons.meli_optimization.domain.detail_link import parse_detail_link
from .direct_gallery import gallery_event
from .gallery_download import fetch_verified_source

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger(__name__)


class Cancelled(Exception):
    pass


def checkpoint(job):
    job.env.cr.execute('SELECT state FROM meli_optimization_detail_link WHERE id=%s FOR UPDATE', [job.id])
    if job.env.cr.fetchone()[0] not in ('queued', 'running'):
        raise Cancelled()
    job.invalidate_recordset()


def observe(job, private):
    target = job.target
    def check_active():
        checkpoint(job)
        job.env.cr.commit()
    data = capture(job, private, check_active)
    final = parse_detail_link(data['href'])
    if (final['platform'],final['item']) != (target['platform'],target['item']):
        raise ValueError('商品页身份已变化')
    if target['listing'] and data['listing'] != target['listing']:
        raise ValueError('指定刊登未匹配')
    if not isinstance(data['metadata'],dict) or not data['metadata'].get('title'):
        raise ValueError('商品标题不可核对')
    event = gallery_event(target['platform']+':'+target['item'], data['observation'])
    attrs = json.loads(data['observation']['variant'])[2]
    variant = {'listing':data['listing'],'options':attrs,'scope':'variant' if attrs else 'product'}
    return event['manifest']['images'], variant, data['metadata']


def collect(job, private):
    checkpoint(job)
    job.write({'state':'running','message':'Codex 正在操作原生 Chrome 核对详情页和款式'})
    job.env.cr.commit()
    sources, variant, metadata = observe(job, private)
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
        while True:
            env.invalidate_all()
            job = jobs.search([('state','in',['queued','running'])],order='id',limit=1)
            env.cr.commit()
            if not job:
                time.sleep(4)
                continue
            job = job.with_company(job.company_id)
            try:
                collect(job,directory/'optimization-codex-worker')
            except Exception as err:
                env.cr.rollback()
                try:
                    checkpoint(job)
                    job.write({'state':'waiting' if isinstance(err,Verification) else 'failed',
                               'message':str(err).splitlines()[0][:300] or '读取失败'})
                    env.cr.commit()
                except Cancelled:
                    env.cr.rollback()
                LOG.info('Detail link job %s: %s',job.id,type(err).__name__)
