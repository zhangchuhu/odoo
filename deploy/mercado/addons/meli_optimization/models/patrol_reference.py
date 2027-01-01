"""Resolve clothing evidence before a patrol can reserve a composition."""
from datetime import timedelta

from odoo import fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError

from ..domain import gallery_image_identity, media_store
from ..domain.garment_selection import color_name, target_color
from . import optimization
from .garment_generation import _company_images, _id, _originals, _verified_source_data
from .optimization import PREFIX, bounded
from .patrol_policy import _identity
from .snapshot_gallery import SnapshotColorChanged


class _Pending(ValidationError):
    """Availability failures are retryable, never evidence of an empty gallery."""


def _reference(kind, reason='', **values):
    return dict(dict(kind=kind, binding_id=None, binding_rev=None, garment_id=None, version_id=None,
                     snapshot_id=None, line_ids=[], artifact_ids=[], digests=[], anchor_ref=None,
                     reason=reason, pending_archive=False), **values)


def _published(env, ids):
    ids = list(filter(None, ids))
    if not ids:
        return set()
    # Publication IDs survive CDN transcoding even where the byte digest changes.
    env[PREFIX + 'image.publication'].flush_model(['company_id', 'state', 'progress'])
    env[PREFIX + 'effect.observation'].flush_model(['company_id', 'publication_id', 'evidence'])
    env.cr.execute("""
        SELECT DISTINCT picture FROM meli_optimization_image_publication p
        LEFT JOIN meli_optimization_effect_observation o
          ON o.publication_id=p.id AND o.company_id=p.company_id,
        LATERAL jsonb_array_elements_text(
            (CASE WHEN jsonb_typeof(p.progress->'uploaded')='array' THEN p.progress->'uploaded' ELSE '[]' END)
            || (CASE WHEN jsonb_typeof(o.evidence->'after')='array' THEN o.evidence->'after' ELSE '[]' END)
        ) AS picture
        WHERE p.company_id=%s AND p.state='published' AND picture=ANY(%s)
    """, [env.company.id, ids])
    return {row[0] for row in env.cr.fetchall()}


def _picture_ids(garment):
    # The job is internal. Only read the current, verified job's receipt.
    ids = {}
    for photo in garment.last_collect_id.sudo().images or []:
        picture = photo.get('picture_id')
        if garment.platform == 'mercado-libre-mx' and photo.get('source'):
            try:
                identity = gallery_image_identity(photo['source'], garment.platform)
            except ValueError as exc:
                raise ValidationError('同源图库采集图片来源无效') from exc
            asset = identity.partition('/asset/')[2]
            if asset and picture and asset != picture:
                raise ValidationError('采集图片标识冲突')
            picture = asset or picture
        ids[str(photo['artifact_id'])] = picture
    return ids


def _trusted_rows(env, rows, picture_ids):
    """Keep charts alongside clothing, but never use charts alone or as anchors."""
    if not rows:
        return [], set()
    digests = [row['digest'] for row in rows]
    env[PREFIX + 'task'].flush_model(['company_id', 'task_type', 'result'])
    env[PREFIX + 'artifact'].flush_model(['company_id', 'digest'])
    env.cr.execute("""
        SELECT DISTINCT result #>> '{image,sha256}' FROM meli_optimization_task
         WHERE company_id=%s AND task_type='image.generate' AND result #>> '{image,sha256}'=ANY(%s)
        UNION
        SELECT a.digest FROM meli_optimization_artifact a
        JOIN meli_optimization_task t ON t.company_id=a.company_id
             AND t.result #>> '{image,artifact_id}'=a.id::text
         WHERE a.company_id=%s AND t.task_type='image.generate' AND a.digest=ANY(%s)
    """, [env.company.id, digests, env.company.id, digests])
    excluded = {row[0] for row in env.cr.fetchall()}
    published = _published(env, picture_ids.values())
    excluded.update(row['digest'] for row in rows if picture_ids.get(row['artifact_id']) in published)
    env.cr.execute("""
        SELECT DISTINCT a.digest FROM meli_optimization_task t,
             jsonb_each_text(CASE WHEN jsonb_typeof(t.result #> '{visual_qc,report,usage,excluded}')='object'
                                  THEN t.result #> '{visual_qc,report,usage,excluded}' END) AS e,
             meli_optimization_artifact a
        WHERE t.company_id=%s AND t.task_type='image.generate' AND e.value='size_chart'
          AND a.company_id=t.company_id AND a.case_id=t.case_id AND a.id::text=e.key AND a.digest=ANY(%s)
    """, [env.company.id, digests])
    charts = {row[0] for row in env.cr.fetchall()}
    unique = {}
    for row in rows:
        if row['digest'] not in excluded:
            unique.setdefault(row['digest'], row)
    return list(unique.values()) if unique.keys() - charts else [], charts


def _check_availability(env, rows, preview):
    cos = env.company.id == 1 and optimization._image_mode(env.cr) in ('cos_direct', 'cos_only')
    if cos:
        env.cr.execute("SELECT to_regclass('mercado_cos_link'), to_regclass('mercado_cos_object')")
        if not all(env.cr.fetchone()):
            raise _Pending('图片存储尚未就绪')
        env.cr.execute('''
            SELECT l.artifact_id, l.digest
              FROM mercado_cos_link l JOIN mercado_cos_object o USING(company_id, digest, public)
             WHERE l.company_id=%s AND l.artifact_id=ANY(%s) AND o.bucket=%s
               AND o.verified_at IS NOT NULL AND o.size_bytes BETWEEN 1 AND %s
        ''', [env.company.id, [int(row['artifact_id']) for row in rows], media_store.BUCKET, media_store.MAX])
        verified = dict(env.cr.fetchall())
        if any(verified.get(int(row['artifact_id'])) != row['digest'] for row in rows):
            raise _Pending('参考图片正在等待 COS 同步或校验')
    if not preview:
        for row in rows:
            _verified_source_data(env[PREFIX + 'artifact'].browse(int(row['artifact_id'])), row['digest'])


def _verified_snapshot_source(snapshot, target):
    payload = snapshot.payload
    source = payload.get('source')
    if source == 'platform_variant':
        return True
    # Gallery archival copies the original screening source verbatim. Verify
    # both its immutable receipt and the variant that screening actually created.
    case = snapshot.case_id
    if (not isinstance(source, dict) or source.get('variant_groups_checked') is not True
            or not _id(payload.get('screening_id')) or payload.get('company_id') != snapshot.company_id.id
            or case.company_id != snapshot.company_id or case.shop_id.id != target['shop_id']
            or case.variant_item_id != target['item_id'] or payload.get('id') != target['item_id']):
        return False
    screening = snapshot.env[PREFIX + 'screening'].search([
        ('id', '=', payload['screening_id']), ('company_id', '=', snapshot.company_id.id),
        ('shop_id', '=', case.shop_id.id), ('seller_id', '=', target['marketplace_seller_id']),
        ('batch_id', '=', case.batch_id.id)])
    if (not screening or not screening.batch_id or screening.digest != payload.get('screening_digest')
            or screening.criteria != payload.get('screening_criteria') or not screening.outcome
            or screening.outcome.get('source') != source or case.id not in screening.outcome.get('case_ids', [])):
        return False
    original = snapshot.search([('case_id', '=', case.id)], order='id', limit=1)
    return (original.digest == bounded(original.payload) and original.payload.get('screening_id') == screening.id
            and original.payload.get('variant_scope') == payload.get('variant_scope'))


def _baseline_rows(snapshot, target, identities):
    payload = snapshot.payload
    scope = payload.get('variant_scope') or {}
    members = scope.get('variant_ids')
    pictures = scope.get('picture_ids')
    refs = payload.get('source_image_artifact_ids')
    if (snapshot.company_id != snapshot.env.company or snapshot.digest != bounded(payload)
            or not _verified_snapshot_source(snapshot, target) or payload.get('item_id') != target['item_id']
            or payload.get('shop_id') != target['shop_id'] or payload.get('site_id') != target['site']
            or str(payload.get('parent_seller_id', target['seller_id'])) != target['seller_id']
            or str(payload.get('seller_id', target['marketplace_seller_id'])) != target['marketplace_seller_id']
            or scope.get('model') != 'traditional' or scope.get('parent_id') != target['parent_id']
            or (scope.get('attribute_signature') if members else 'default') != target['signature']
            or members not in identities or not pictures or len(pictures) != len(refs)
            or [p.get('id') for p in payload.get('pictures', [])] != pictures):
        raise ValidationError('历史快照与当前变体的归属或图片证据不符')
    if not members and (not target['color'] or target_color(payload, []) != color_name(target['color'])):
        raise ValidationError('历史快照缺少匹配的商品颜色证据')
    if members and payload.get('site_gallery') != dict(
            source='site_variations', item_id=target['item_id'], site_variant_ids=scope.get('site_variant_ids'),
            picture_ids=pictures):
        raise ValidationError('历史快照的站点图库无法核验')
    rows = _originals(snapshot, list(map(int, refs)))
    return _trusted_rows(snapshot.env, rows, dict(zip(map(str, refs), pictures)))[0]


class PatrolReference(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_preview_reference(self, line):
        ref = self._patrol_reference(line, preview=True)
        decision = dict(line.decision, reference=ref)
        if ref['kind'] == 'blocked' or (not ref.get('anchor_ref') and not color_name(decision['target'].get('color'))):
            reasons = ['reference_blocked']
            line._set(dict(state='check', reasons=reasons, decision=dict(decision, eligible=False, reasons=reasons)))
        else:
            line._set(dict(decision=decision))

    def _patrol_reference_step(self, line):
        if not self._store_feature('patrol_enabled'):
            line._set(dict(next_retry_at=fields.Datetime.now() + timedelta(minutes=5)))
            return dict(blocked=True, code='patrol_disabled')
        ref = self._patrol_reference(line, preview=False)
        decision = dict(line.decision, reference=ref)
        changes = dict(decision=decision, state='ready', next_retry_at=False, retry_count=0, reasons=[])
        if ref['kind'] == 'blocked':
            if ref.get('retryable') and line.retry_count < 3:
                changes.update(state='preparing', retry_count=line.retry_count + 1,
                               next_retry_at=fields.Datetime.now() + timedelta(seconds=30 * 2**line.retry_count))
            else:
                changes.update(state='check', reasons=['reference_blocked'])
                decision.update(eligible=False, reasons=changes['reasons'])
        line._set(changes)
        return dict(state=line.state, reference=ref)

    def _patrol_reference(self, line, *, preview: bool) -> dict:
        try:
            return self._patrol_choose_reference(line, preview=preview)[0]
        except AccessError:
            return _reference('blocked', '巡检执行人无权访问参考资料')
        except _Pending as exc:
            return _reference('blocked', str(exc), retryable=True)
        except (BffError, OSError):
            return _reference('blocked', '参考图片读取失败', retryable=True)
        except ValidationError as exc:
            return _reference('blocked', str(exc), retryable='COS' in str(exc))

    def _patrol_resolve_inputs(self, line, ref: dict) -> dict:
        """Rebuild all origins internally. Never accept a baseline ID from an RPC selection."""
        current, resolved = self._patrol_choose_reference(line, preview=False, archive=False)
        if not resolved or current != ref:
            raise ValidationError('服装来源已变化，请重新核验')
        return resolved

    def _patrol_choose_reference(self, line, *, preview, archive=True):
        line.ensure_one()
        run = line.run_id
        target = line.decision['target']
        self._patrol_shop(line.shop_id.id, _identity(run))
        if (self.env.su or run.actor_id.id != self.env.uid or line.company_id != self.env.company
                or run.company_id != self.env.company or target['shop_id'] != line.shop_id.id
                or any(target[k] != line[k] for k in ('item_id', 'parent_id', 'variant_key', 'signature',
                                                       'members', 'site_members'))):
            raise AccessError('巡检执行人或商品不匹配')
        lineage = self._patrol_lineage(target)
        if lineage['conflict']:
            raise ValidationError('变体历史冲突，请人工核对')
        case = self._wb_case(lineage['case_ids'][0], not preview) if lineage['case_ids'] else self.browse()
        current = self._wb_snapshot(case) if case else None
        if not preview and (run.mode == 'preview' or run.state != 'complete' or not case
                            or line.case_id != case or line.snapshot_id != current
                            or case.variant_identity != line.variant_identity
                            or current.payload['variant_scope'].get('site_variant_ids', []) != line.site_members
                            or current.payload['variant_scope']['picture_ids'] != target['picture_ids']):
            raise ValidationError('当前商品快照或发布范围已变化')
        color = color_name(target.get('color'))
        lookup = self._patrol_binding(target)
        if lookup['reason']:
            raise ValidationError(lookup['reason'])
        bound = lookup['binding']
        # Listing color helps identify unbound variants only. A verified binding
        # with an explicit image supplies its own color evidence.
        if not (bound and bound.anchor_digest):
            if not preview and not color:
                raise ValidationError('缺少已核验的商品颜色')
            if current and not line.members:
                previous = target_color(current.payload, [])
                if previous and previous != color:
                    raise ValidationError('当前快照的商品颜色已变化，请人工核对')
            if not preview and line.members:
                label = target_color(current.payload, line.members)
                if not label or label not in (color, color_name(target['label'])):
                    raise ValidationError('当前快照的颜色与目标变体不符')

        def observed(result):
            # A fallback may use other images while this target still has a binding.
            ref, inputs = result
            ref.update(target_binding_id=bound.id if bound else None,
                       target_binding_rev=bound.revision if bound else None)
            return ref, inputs

        excluded = list(lookup['excluded_garment_ids'])
        reason = ''
        if bound:
            # Never inherit elevated binding access for gallery, case or media reads.
            garment = self._garment_for_edit(bound.garment_id.id)
            result = self._patrol_garment_reference(garment, bound, preview, reason)
            if result:
                return observed(result)
            excluded.append(garment.id)
            reason = '绑定图库没有可用服装图'
        candidates = self.env[PREFIX + 'garment'].search([
            ('company_id', '=', self.env.company.id), ('platform', '=', 'mercado-libre-mx'),
            ('item_key', '=', line.item_id), ('id', 'not in', excluded),
            ('upload_case_id.collection_archived', '=', False)])
        matches = candidates.filtered(lambda g: color and color_name(g.color_name) == color)
        if matches:
            siblings = line.search([('run_id', '=', run.id), ('item_id', '=', line.item_id), ('id', '!=', line.id)])
            if len(matches) > 1 or any(color_name(other.decision['target'].get('color')) in (None, color)
                                       for other in siblings):
                raise ValidationError('同源图库颜色或花型不唯一，请明确绑定')
            result = self._patrol_garment_reference(matches, None, preview, reason)
            if result:
                return observed(result)
        pending = self.env[PREFIX + 'detail.link'].sudo().search([
            ('company_id', '=', self.env.company.id), ('destination', '=', 'garment'),
            ('state', '=', 'waiting_cos'), ('garment_id', '=', False)])
        for job in pending:
            metadata = job.observed_metadata or {}
            listing = (job.target.get('listing') or (metadata.get('review_variant') or {}).get('listing')
                       or (metadata.get('garment') or {}).get('item_key'))
            if (listing == line.item_id and job.target.get('platform') == 'mercado-libre-mx'
                    and color_name(metadata.get('color_name')) in (None, color)):
                raise _Pending('同源图库正在等待 COS 同步')
        reason = reason or '没有可用的同源图库服装图'
        return observed(self._patrol_snapshot_reference(line, case, target, color, reason, preview, archive))

    def _patrol_garment_reference(self, garment, binding, preview, reason):
        garment._authorize('worker')
        version = garment.current_version_id
        if not version or garment.upload_case_id.company_id != self.env.company:
            raise ValidationError('公司图库归属或版本无效')
        group = dict(version_id=version.id, line_ids=version.line_ids.ids)
        if any(row.artifact_id == row.thumb_id for row in version.line_ids):
            raise ValidationError('公司图库原图和缩略图不独立')
        rows = _company_images(garment, group)
        rows, charts = _trusted_rows(self.env, rows, _picture_ids(garment))
        anchor = None
        if binding and binding.anchor_digest:
            anchor = next((r['ref'] for r in rows if r['digest'] == binding.anchor_digest
                           and r['digest'] not in charts), None)
            if not anchor:
                raise ValidationError('已确认的同色服装图不在当前版本，请核对绑定')
        if not rows:
            domain = [('company_id', '=', self.env.company.id), ('garment_id', '=', garment.id),
                      ('state', '=', 'waiting_cos')]
            if any(self.env[PREFIX + model].sudo().search_count(domain, limit=1)
                   for model in ('garment.upload', 'detail.link')):
                raise _Pending('公司图库正在等待 COS 同步')
            return
        ref = _reference('bound' if binding else 'same_source', reason, garment_id=garment.id,
                         binding_id=binding.id if binding else None, binding_rev=binding.revision if binding else None,
                         version_id=version.id, line_ids=[r['line_id'] for r in rows], anchor_ref=anchor)
        return self._patrol_inputs(ref, rows, preview)

    def _patrol_snapshot_reference(self, line, case, target, color, reason, preview, archive):
        snapshots = self.env[PREFIX + 'snapshot']
        if case:
            members = [case.variant_members, *(entry['members'] for entry in case.variant_history or [])]
            history = snapshots.search([('case_id', '=', case.id)], order='id')
            archives = history.filtered(lambda snap: snap.payload.get('source_image_artifact_ids'))
            for snap in archives:
                rows = _baseline_rows(snap, target, members)
                if rows:
                    return self._patrol_inputs(_reference('snapshot', reason, snapshot_id=snap.id), rows, preview)
            if archives:
                raise ValidationError('历史快照中缺少可信的服装原图')
        if _published(self.env, target['picture_ids']):
            raise ValidationError('在售图片已由生成结果替换，缺少可信原图')
        if preview:
            reason += '，待归档商品原图' if color else '，待归档，缺少已核验的商品颜色'
            return _reference('snapshot', reason, pending_archive=True), None
        if not archive or line.state != 'preparing':
            raise ValidationError('缺少可信的商品快照原图')
        try:
            with self.env.cr.savepoint():
                self.workbench_archive_snapshot_gallery(case.id, case.revision)
                snap = self._wb_snapshot(case)
                if snap.payload['variant_scope']['picture_ids'] != target['picture_ids']:
                    raise ValidationError('在售图片已变化')
                rows = _baseline_rows(snap, target, members)
                line._set(dict(snapshot_id=snap.id))
        except SnapshotColorChanged:
            raise
        except ValidationError as exc:
            raise _Pending('商品原图归档失败，请核对站点图库') from exc
        if not rows:
            raise ValidationError('商品快照没有可信的服装原图')
        return self._patrol_inputs(_reference('snapshot', reason, snapshot_id=snap.id), rows, preview)

    def _patrol_inputs(self, ref, rows, preview):
        originals, company = (rows, []) if ref['kind'] == 'snapshot' else ([], rows)
        resolved = self._resolve_garment_sources(originals, company, ref['anchor_ref'], [], [])
        if resolved['blockers']:
            raise ValidationError('；'.join(resolved['blockers']))
        _check_availability(self.env, rows, preview)
        ref.update(artifact_ids=[int(r['artifact_id']) for r in rows], digests=[r['digest'] for r in rows])
        return ref, resolved
