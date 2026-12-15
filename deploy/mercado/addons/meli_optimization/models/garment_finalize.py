"""Finish one persisted COS check in the caller's transaction."""
from datetime import timedelta
import logging
import re
import unicodedata

from psycopg2 import DataError, Error as DatabaseError, IntegrityError
from psycopg2.errors import LockNotAvailable

from odoo import api, fields, models
from odoo.exceptions import ConcurrencyError, ValidationError
from odoo.tools import SQL

from .optimization import PREFIX
from ..domain import canonical_hash, media_store
from ..domain.detail_link import parse_detail_link
from ..domain.garment_color import resolve_selection


_logger = logging.getLogger(__name__)
_DELAYS = (5, 10, 20, 40, 60)
_TIMEOUT = timedelta(minutes=30)
_EXT = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}


def _references(images):
    """Expand originals and thumbnails, retaining their expected digests and MIME."""
    refs = {}
    if not isinstance(images, list) or not images:
        raise ValueError
    for index, image in enumerate(images):
        if (not isinstance(image, dict) or image.get('order', index) != index
                or type(image.get('order', index)) is not int
                or image.get('sha256', image.get('digest')) != image.get('digest')):
            raise ValueError
        for key, digest_key, mime in (('artifact_id', 'digest', image.get('mime_type')),
                                      ('thumb_id', 'thumb_digest', 'image/webp')):
            aid, digest = image[key], image[digest_key]
            if isinstance(aid, str) and re.fullmatch('[1-9][0-9]{0,9}', aid):
                aid = int(aid)
            if (type(aid) is not int or not 0 < aid <= 2147483647 or aid in refs
                    or not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)):
                raise ValueError
            refs[aid] = (digest, mime)
    return refs


def _check_cos(case, images, company_id, *, retry=False):
    """Never read media on a normal poll. A retry can also check missing staging files."""
    if (not case or type(company_id) is not int or company_id != 1 or case.company_id.id != company_id
            or not case.collection or not case.collection_list_hidden):
        raise ValueError
    refs = _references(images)
    cr = case.env.cr
    cr.execute("""
        SELECT a.id, a.digest, a.mime_type, l.company_id, l.digest, l.public,
               o.bucket, o.object_key, o.size_bytes, o.verified_at, q.token
          FROM meli_optimization_artifact a
          LEFT JOIN mercado_cos_link l ON l.artifact_id = a.id
          LEFT JOIN mercado_cos_object o ON (o.company_id, o.digest, o.public) = (l.company_id, l.digest, l.public)
          LEFT JOIN mercado_cos_queue q ON q.artifact_id = a.id
         WHERE a.case_id = %s AND a.company_id = %s AND a.id = ANY(%s)
    """, [case.id, company_id, list(refs)])
    rows = cr.fetchall()
    if len(rows) != len(refs):
        raise ValueError
    pending = []
    for aid, digest, mime, company, linked, public, bucket, key, size, verified, token in rows:
        expected, expected_mime = refs[aid]
        if digest != expected or mime not in _EXT or (expected_mime and mime != expected_mime):
            raise ValueError
        if company is None:
            pending.append((token, digest))
            continue
        folder = 'originals' if public else 'private'
        original = f'production/companies/{company_id}/{folder}/{digest[:2]}/{digest}.{_EXT[mime]}'
        if (company != company_id or linked != digest or bucket != media_store.BUCKET
                or key != original or not verified or not size or not 0 < size <= media_store.MAX):
            raise ValueError
    if retry:
        for token, digest in pending:
            if not token or not re.fullmatch('[0-9a-f]{32}', token):
                return 'lost'
            try:
                media_store.checked((media_store.BASE / 'pending' / token).read_bytes(), digest)
            except (FileNotFoundError, ValueError):
                return 'lost'
    return 'pending' if pending else 'ready'


def _inputs(job, kind):
    if kind == 'upload':
        garment = job.garment_id
        if (garment.company_id != job.company_id or job.submitted_version_id.garment_id != garment
                or job.completed_version_id):
            raise ValueError
        image = dict(origin='upload', artifact_id=job.artifact_id.id, digest=job.digest,
                     thumb_id=job.thumb_id.id, thumb_digest=job.thumb_digest,
                     uploader_id=job.uploader_id.id, upload_seq=job.id)
        return garment.upload_case_id, garment._identity_values(), [image]

    target = parse_detail_link(job.url)
    photos = job.images
    requested = job.requested_garment_id
    if (job.destination != 'garment' or job.target != target or not job.submitted_by
            or job.garment_id != requested or not photos or len(photos) != job.expected_count
            or not job.manifest or (requested and requested.company_id != job.company_id)):
        raise ValueError
    sources = [photo['source'] for photo in photos]
    if not job.color_evidence:
        variant = job.observed_metadata['review_variant']
        listing = variant['listing']
        selectors = {}
        for key, value in target['selectors']:
            if selectors.setdefault(key.lower(), value) != value:
                raise ValueError
        if (job.observed_metadata.get('garment') is not None
                or selectors.get('top_gallery_url', sources[0]) != sources[0]
                or (target['listing'] and listing != target['listing'])
                or (target['platform'] == 'mercado-libre-mx' and not re.fullmatch(r'MLM[0-9]+', listing))
                or (target['platform'] != 'mercado-libre-mx' and listing != '')
                or job.manifest != canonical_hash([variant, sources])
                or job.cos_manifest_hash != canonical_hash([job.manifest, photos, target, requested.id])):
            raise ValueError
        selected = dict(platform=target['platform'], item_key=listing or target['item'], images=sources)
        if requested and (requested.platform != selected['platform'] or requested.item_key != selected['item_key']):
            raise ValueError
    else:
        selected = resolve_selection(target, job.color_evidence)
        if (job.observed_metadata['garment'] != selected or sources != selected['images']
                or (requested and any(selected[k] != value for k, value in requested._identity_values().items()))
                or canonical_hash([job.manifest, photos, selected]) != job.cos_manifest_hash):
            raise ValueError
    for photo in photos:
        if any(not isinstance(photo[key], str) for key in ('artifact_id', 'thumb_id')):
            raise ValueError
    return job.case_id, selected, photos


def _update(job, kind, **values):
    if kind == 'collect':
        job.write(values)
    else:
        job._set(values)


def _reschedule(job, kind):
    now = fields.Datetime.now()
    deadline = job.cos_started_at + _TIMEOUT
    if now >= deadline:
        _fail(job, kind, 'timeout')
        return
    delay = _DELAYS[min(job.cos_checks, len(_DELAYS) - 1)]
    _update(job, kind, next_check_at=min(now + timedelta(seconds=delay), deadline),
            cos_checks=job.cos_checks + 1)


def _fail(job, kind, code):
    _logger.info('Garment %s %s failed: %s', kind, job.id, code)
    if kind == 'collect':
        message = '等待 COS 超时，请重试' if code == 'timeout' else '图片、选色或 COS 核验失败，请重试'
        job.write(dict(state='failed', next_check_at=False, message=message))
    else:
        job._set(dict(state='failed', next_check_at=False, error_code=code))


def finalize_transaction(ui, kind):
    """One worker transaction, retaining only the claimed ID across a rollback."""
    cr = ui.env.cr
    job_id = None

    def remember_claim(ident):
        nonlocal job_id
        job_id = ident

    try:
        cr.execute("SET LOCAL lock_timeout = '5s'")
        found = ui._garment_finalize_one(kind, on_claim=remember_claim)
        cr.commit()
        return found
    except Exception as exc:
        cr.rollback()
        code = getattr(exc, 'pgcode', None) or type(exc).__name__
        _logger.warning('Garment %s %s transaction rolled back: %s', kind, job_id, code)
        return False


class GarmentFinalize(models.Model):
    _inherit = PREFIX + 'case'

    def _garment_ready(self, images: list[dict], company_id: int) -> bool:
        """Bound to the originating hidden case, so a matching foreign digest cannot pass."""
        try:
            return _check_cos(self, images, company_id) == 'ready'
        except (KeyError, TypeError, ValueError):
            return False

    @api.model
    def _garment_retry_cos(self, job, kind):
        # The caller has authorized the action and locked the failed task.
        try:
            case, _, images = _inputs(job, kind)
            status = _check_cos(case, images, job.company_id.id, retry=True)
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise ValidationError('图片、选色或 COS 核验失败，请核对后重试') from exc
        if status == 'lost':
            if kind == 'upload':
                raise ValidationError('图片暂存已失效，请重新选择文件')
            job.write(dict(state='queued', message='重新下载原图', manifest=False, images=False,
                           observed_metadata=False, color_evidence=False, expected_count=0,
                           cos_manifest_hash=False, next_check_at=False, cos_started_at=False, cos_checks=0))
            return
        now = fields.Datetime.now()
        extra = dict(message='等待 COS 核验') if kind == 'collect' else dict(error_code=False)
        _update(job, kind, state='waiting_cos', next_check_at=now, cos_started_at=now, cos_checks=0, **extra)

    @api.model
    def _garment_check_locked(self, job, kind):
        now = fields.Datetime.now()
        if not job.cos_started_at or now >= job.cos_started_at + _TIMEOUT:
            _fail(job, kind, 'timeout')
            return
        case, identity, images = _inputs(job, kind)
        if _check_cos(case, images, job.company_id.id) == 'pending':
            _reschedule(job, kind)
            return

        if kind == 'collect' and not job.color_evidence:
            job.write(dict(state='waiting_color', next_check_at=False,
                           message=f'已保存 {len(images)} 张，请核对图片并确认颜色'))
            return

        # Acquire the identity and current row only for a complete, verified batch.
        garment = self._garment_lock(identity)
        if fields.Datetime.now() >= job.cos_started_at + _TIMEOUT:
            _fail(job, kind, 'timeout')
            return
        if kind == 'upload':
            if garment != job.garment_id:
                raise ValueError
            version = self._garment_apply(identity, kind, images, job.uploader_id.id)
            job._set(dict(state='done', next_check_at=False, completed_version_id=version))
        else:
            self._publish_collection(job, garment, identity, images, job.submitted_by.id)

    def _publish_collection(self, job, garment, identity, images, actor_id):
        if garment.last_collect_id.id > job.id:
            job.write(dict(state='superseded', garment_id=garment.id, next_check_at=False,
                           message='已有更新的采集结果'))
            return
        pairs = [dict(image, artifact_id=int(image['artifact_id']), thumb_id=int(image['thumb_id']))
                 for image in images]
        version = self._garment_apply(identity, 'collect', pairs, actor_id,
                                     job_id=job.id, metadata=job.observed_metadata)
        garment = self.env[PREFIX + 'garment.version'].browse(version).garment_id
        job.write(dict(state='done', garment_id=garment.id, next_check_at=False,
                       message=f'已入库 · {len(images)} 张'))

    @api.model
    def workbench_garment_confirm_color(self, job_id, review_key, color):
        self._garment_access(write=True)
        job = self._locked_detail_job('garment', job_id)
        if job.state != 'waiting_color' or job.color_evidence or not review_key or review_key != job.cos_manifest_hash:
            raise ValidationError('采集批次已变化，请刷新后查看')
        name = unicodedata.normalize('NFC', color.strip()) if isinstance(color, str) else ''
        if not name or len(name) > 80 or not name.isprintable():
            raise ValidationError('请填写 1 至 80 个字符的颜色名称')
        try:
            case, selected, photos = _inputs(job, 'collect')
            if not case._garment_ready(photos, job.company_id.id):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError('采集图片或商品已变化，请重新核对') from exc

        ui = self.with_context({}, allowed_company_ids=[job.company_id.id]).sudo()
        existing = ui.env[PREFIX + 'garment'].search([
            ('company_id', '=', job.company_id.id), ('platform', '=', selected['platform']),
            ('item_key', '=', selected['item_key'])])
        matches = existing.filtered(lambda g: unicodedata.normalize('NFC', g.color_name.strip()).casefold() == name.casefold())
        if len(matches) > 1 or (job.requested_garment_id and matches != job.requested_garment_id):
            raise ValidationError('请核对商品颜色，不能覆盖其他颜色的记录')
        selectors = {k.lower(): v for k, v in job.target['selectors']}
        if selectors.get('color', name).strip().casefold() != name.casefold():
            raise ValidationError('颜色与链接指定的颜色不符')
        color_key = matches.color_key or 'value:' + name
        if selectors.get('color_id'):
            color_key = 'id:' + selectors['color_id']
            if matches and matches.color_key != color_key:
                raise ValidationError('颜色与链接指定的颜色编号不符')
        evidence = dict(selected_name=name, confirmed_by=self.env.uid, review_key=review_key,
                        confirmed_at=fields.Datetime.to_string(fields.Datetime.now()))
        selected.update(color_key=color_key, color_name=name, sku='', evidence=evidence)
        garment = ui._garment_lock(selected)
        if garment != matches:
            raise ValidationError('该颜色已关联其他记录，请核对后重试')
        job.write(dict(color_evidence=evidence, observed_metadata=dict(job.observed_metadata, garment=selected)))
        ui._publish_collection(job, garment, selected, photos, self.env.uid)
        return True

    @api.model
    def _garment_finalize_one(self, kind: str, *, on_claim=None) -> bool:
        if kind not in ('collect', 'upload'):
            raise ValueError('Invalid garment task kind')
        ui = self.sudo().with_context({}, allowed_company_ids=[1])
        jobs = ui.env[PREFIX + ('detail.link' if kind == 'collect' else 'garment.upload')]
        jobs.flush_model()
        now = fields.Datetime.now()
        self.env.cr.execute(SQL("""
            SELECT id FROM %s
            WHERE company_id = 1 AND state = 'waiting_cos' AND next_check_at <= %s %s
            ORDER BY next_check_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
        """, SQL.identifier(jobs._table), now, SQL("AND destination = 'garment'") if kind == 'collect' else SQL()))
        row = self.env.cr.fetchone()
        if not row:
            return False
        if on_claim:
            on_claim(row[0])
        job = jobs.browse(row[0])
        job.invalidate_recordset()
        if job.state != 'waiting_cos' or not job.next_check_at or job.next_check_at > now:
            return False
        try:
            with self.env.cr.savepoint():
                ui._garment_check_locked(job, kind)
        except LockNotAvailable:
            # The business row is busy. The task lock predates the rolled-back savepoint.
            _logger.info('Garment %s %s rollback: lock_timeout', kind, job.id)
            _reschedule(job, kind)
        except (DataError, IntegrityError) as exc:
            _fail(job, kind, exc.pgcode or 'finalize_failed')
        except (ConcurrencyError, DatabaseError):
            # A fresh snapshot is required. Leave the task due for the next transaction.
            raise
        except (KeyError, ValueError, TypeError, ValidationError):
            _fail(job, kind, 'invalid_manifest_or_cos')
        except Exception as exc:
            # Roll back the attempted switch and isolate a broken record from the queue.
            _logger.warning('Garment %s %s rollback: %s', kind, job.id, type(exc).__name__)
            _fail(job, kind, 'finalize_failed')
        return True
