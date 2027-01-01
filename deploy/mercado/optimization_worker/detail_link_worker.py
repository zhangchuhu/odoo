"""Local single-consumer product-link worker. The OS lock is released on crash."""
import base64
import datetime
import fcntl
import hashlib
import io
import json
import logging
import re
from pathlib import Path
import time

from PIL import Image
from . import detail_link_tabs as tabs
from .detail_link_codex import capture, Verification, WindowUnavailable
from .domain import SHEIN_HOSTS, canonical_hash, keyword_collection
from .detail_link_receipt import identity, mercado_link_color, parse_detail_link
from .collector_progress import CollectorProgressError
from .direct_gallery import gallery_event
from .gallery_download import fetch_verified_source, supported_url

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger(__name__)


class Cancelled(Exception):
    pass


def checkpoint(job):
    job.env.cr.execute('SELECT state FROM meli_optimization_detail_link WHERE id=%s FOR UPDATE', [job.id])
    if job.env.cr.fetchone()[0] not in ('queued', 'running'):
        raise Cancelled()
    job.invalidate_recordset()


def gallery_metadata(metadata, target, attrs):
    # Never infer a displayed colour from URL options, a size or a cover.
    names = [metadata.pop('color_name', None)]
    for label in attrs:
        match = re.fullmatch(r'(?:Colou?r\s*[:：]|Botón \d+ de \d+, Seleccionado,)\s*(.{1,80})', label, re.I)
        if match:
            names.append(match[1])
    def clean(value):
        if isinstance(value, str) and value.strip() and len(value) <= 80 and value.isprintable():
            return value.strip()
    observed = {name.casefold(): name for value in names if (name := clean(value))}
    hints = set()
    for pair in target['selectors']:
        key, value = pair
        name = clean(value) if key.lower() == 'color' else mercado_link_color(dict(target, selectors=[pair]))
        if name:
            hints.add(name)
    metadata.pop('requested_color', None)
    metadata.update(capture_mode='current_gallery', color_status='unknown')
    if len(hints) == 1:
        metadata['requested_color'] = next(iter(hints))
    if len(observed) == 1:
        metadata.update(color_name=next(iter(observed.values())), color_status='observed')
        if len(hints) == 1 and metadata['requested_color'].casefold() not in observed:
            metadata['color_status'] = 'mismatch'


def observe(job, private, *, resume_verification=False):
    target = job.target
    def check_active():
        checkpoint(job)
        job.env.cr.commit()
    try:
        data = capture(job, private, check_active, resume_verification=resume_verification)
    except WindowUnavailable:
        check_active()
        LOG.info('detail_link job=%s refocus bound tab once', job.id)
        data = capture(job, private, check_active)
    final = parse_detail_link(data['href'])
    if (final['platform'],final['item']) != (target['platform'],target['item']):
        raise ValueError('商品页身份已变化')
    if target['listing'] and data['listing'] != target['listing']:
        raise ValueError('指定刊登未匹配')
    if not isinstance(data['metadata'],dict) or not data['metadata'].get('title'):
        raise ValueError('商品标题不可核对')
    metadata = dict(data['metadata'])
    metadata.pop('garment', None)
    garment = job.destination == 'garment'
    current = job.destination in ('bestseller', 'keyword_item')
    matches = identity(final) == identity(target) if current else final == target
    if not matches or (target['platform'] != 'mercado-libre-mx' and data['listing']):
        raise ValueError('商品或链接参数已变化，请重新核对链接')
    if garment:
        requested = job.requested_garment_id
        if requested:
            keys = requested._identity_values()
            if keys['platform'] != target['platform'] or keys['item_key'] != (data['listing'] or target['item']):
                raise ValueError('重采商品与指定记录不符')
        # Colour is only a display hint and never affects job identity.
        hint = metadata.pop('color_name', None)
        if isinstance(hint, str) and hint.strip() and len(hint) <= 80 and hint.isprintable():
            metadata['color_name'] = hint.strip()
    if target['platform'] == 'temu':
        observation = data['observation']
        sources = observation['images']
        if (observation['item'] != target['item']
                or observation['selectors'] != final['selectors']
                or not isinstance(sources, list) or not 1 <= len(sources) <= 100
                or not all(supported_url(src, 'temu') for src in sources)
                or len(set(sources)) != len(sources)):
            raise ValueError('Temu 商品、规格或原图清单不匹配')
        attrs = [f'{k}={v}' for k,v in target['selectors'] if k != 'top_gallery_url']
    else:
        event = gallery_event(target['platform']+':'+target['item'], data['observation'])
        sources = event['manifest']['images']
        attrs = json.loads(data['observation']['variant'])[2]
    if current:
        gallery_metadata(metadata, target, attrs)
        attrs = []
    if garment and 'color_name' not in metadata:
        for label in attrs:
            match = re.fullmatch(r'(?:Colou?r\s*[:：]|Botón \d+ de \d+, Seleccionado,)\s*(.{1,80})', label, re.I)
            if match and match[1].strip():
                metadata['color_name'] = match[1].strip()
                break
    variant = {'listing':data['listing'],'options':attrs,'scope':'variant' if attrs else 'product'}
    return sources, variant, metadata


def collect_keyword(job, private):
    def check_active():
        checkpoint(job)
        job.env.cr.commit()

    checkpoint(job)
    code = job._keyword_next()
    label = keyword_collection.sort_label(job.target['platform'], code)
    job.write({'state':'running', 'message':f'正在采集 {label} · 等待首页完整回传'})
    job.env.cr.commit()
    data = capture(job, private, check_active, keyword_sort=code)
    checkpoint(job)
    job._keyword_page(code, data['cards'])
    job.env.cr.commit()


def collect(job, private):
    if job.destination == 'keyword':
        return collect_keyword(job, private)
    checkpoint(job)
    # Only a workbench retry may leave a retained SHEIN challenge. A worker
    # restart or an automatic window refocus must not navigate it.
    resume = (job.destination == 'keyword_item' and job.target['platform'] in SHEIN_HOSTS
              and job.state == 'queued' and job.message == '等待重试')
    job.write({'state':'running','message':'Codex 正在操作原生 Chrome 读取商品详情与主图库'})
    job.env.cr.commit()
    sources, variant, metadata = observe(job, private, resume_verification=resume)
    signature = canonical_hash([variant, sources])
    checkpoint(job)
    images = list(job.images or []) if job.manifest == signature else []
    job.write({'manifest':signature,'images':images,'message':f'正在保存原图 {len(images)}/{len(sources)}'})
    job.env.cr.commit()
    for index, source in enumerate(sources[len(images):],start=len(images)):
        for attempt in range(3):
            try:
                raw = fetch_verified_source(source,job.target['platform'])
                break
            except CollectorProgressError as error:
                if attempt == 2 or error.code not in ('visual_photo_source_timeout','visual_photo_source_transport'):
                    raise
                time.sleep(2 ** attempt)
                checkpoint(job)
                job.env.cr.commit()
        with Image.open(io.BytesIO(raw)) as image:
            width,height=image.size
            mime=Image.MIME[image.format]
        checkpoint(job)
        if job.destination == 'garment':
            pair = job.case_id._garment_stage(raw, mime)
            refs = dict(pair, artifact_id=str(pair['artifact_id']), thumb_id=str(pair['thumb_id']))
            digest = pair['digest']
        else:
            artifact = job.case_id.workbench_upload_garment(job.case_id.id,base64.b64encode(raw).decode(),mime)
            refs = dict(artifact_id=str(artifact))
            digest = hashlib.sha256(raw).hexdigest()
        images.append(dict(refs, image_id=f'{job.target["item"]}:{index}',order=index,role='primary' if index==0 else 'gallery',
                           source=source,width=width,height=height,mime_type=mime,
                           sha256=digest,evidence_ids=['detail']))
        job.write({'images':images,'message':f'已保存原图 {len(images)}/{len(sources)}'})
        job.env.cr.commit()
    checkpoint(job)
    job._finish(variant,metadata,datetime.datetime.now(datetime.timezone.utc).isoformat())
    job.env.cr.commit()


def reconcile_tabs(jobs, private, next_job=None):
    recipient = next_job if next_job and next_job.destination == 'keyword_item' else None
    for job in jobs.browse(tabs.tracked(private)).exists():
        binding = tabs.row(private,job.id)
        release = (job.state in ('done', 'cancelled', 'waiting_cos', 'waiting_color', 'superseded')
                   or (job.state == 'failed' and job.destination == 'keyword_item'))
        if binding.get('command') and (not release or binding['command'] == 'close'):
            continue
        if release:
            if (recipient and job.destination == 'keyword_item' and job.id != recipient.id
                    and job.company_id.id == recipient.company_id.id
                    and job.target['platform'] == recipient.target['platform']
                    and binding['result'] in ('created', 'reused') and not binding['attempt']
                    and binding['session'] and binding['win'] and binding['tab']):
                tabs.offer_keyword_tab(private, binding, recipient)
                recipient = None
                continue
            if binding['result'] in ('closed','released'):
                if not job.message.endswith(binding['reason']):
                    job.write({'message':job.message.removesuffix(' · 采集页待清理')+' · '+binding['reason']})
                job.env.cr.commit()
                with tabs.database(private) as db:
                    db.execute("UPDATE tabs SET result='finalized' WHERE job=? AND ticket=?", (job.id,binding['ticket']))
            else:
                if binding['result']=='error' and not job.message.endswith('采集页待清理'):
                    job.write({'message':job.message+' · 采集页待清理'})
                tabs.request(private,job,'close')
        elif job.state=='waiting' and job.message=='请求打开验证页':
            tabs.request(private,job,'focus')
            job.write({'message':'正在定位原验证页'})
        elif job.state=='waiting' and job.message=='正在定位原验证页' and binding.get('result'):
            job.write({'message':'已打开原验证页' if binding['result']=='focused' else '原验证页无法定位，请重试'})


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
            job = jobs._next_collectable()
            reconcile_tabs(jobs, directory/'optimization-codex-worker', job)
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
