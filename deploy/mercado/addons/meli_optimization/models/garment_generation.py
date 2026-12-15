"""Resolve a garment swap without creating plans, tasks or media."""
import re

from odoo import api, models
from odoo.exceptions import AccessError, ValidationError

from ..domain.garment_selection import color_name, merge_sources, target_color
from .optimization import PREFIX, bounded


def _id(value, minimum=1):
    return type(value) is int and minimum <= value <= 2147483647


def _ids(values, minimum=1):
    return (isinstance(values, list) and all(_id(v, minimum) for v in values)
            and len(values) == len(set(values)))


def _check_selection(selection):
    keys = {'case_id', 'snapshot_id', 'expected_revision', 'library_id'}
    if (not isinstance(selection, dict)
            or selection.keys() != keys | {'indices', 'snapshot_ids', 'garment', 'anchor_ref'}
            or not all(_id(selection[key]) for key in keys)
            or not _ids(selection['indices'], 0) or not _ids(selection['snapshot_ids'])
            or (selection['anchor_ref'] is not None and not isinstance(selection['anchor_ref'], str))):
        raise ValidationError('请选择有效的商品、快照和不重复的图片')
    group = selection['garment']
    if group is not None and (not isinstance(group, dict) or group.keys() != {'id', 'version_id', 'line_ids'}
                              or not _id(group['id']) or not _id(group['version_id'])
                              or not group['line_ids'] or not _ids(group['line_ids'])):
        raise ValidationError('请选择一条公司图库记录及其当前版本中不重复的图片')
    bounded(selection)


def _check_image(image, case, digest, mime):
    if (not image or image.case_id != case or image.company_id != case.env.company
            or case.company_id != case.env.company or image.mime_type != mime
            or mime not in ('image/jpeg', 'image/png', 'image/webp')
            or not re.fullmatch('[0-9a-f]{64}', digest or '') or image.digest != digest):
        raise ValidationError('图片归属、格式或摘要无效，请重新选择')


def _originals(snapshot, chosen):
    if not chosen:
        return []
    selected = {str(i) for i in chosen}
    refs = snapshot.payload.get('source_image_artifact_ids') or []
    order = [int(i) for i in refs if str(i) in selected]
    if len(order) != len(chosen) or set(order) != set(chosen):
        raise ValidationError('只能选择当前商品快照中的原图')
    records = snapshot.env[PREFIX + 'artifact'].browse(order).exists()
    if len(records) != len(order):
        raise ValidationError('所选原图不存在，请重新选择')
    records._authorize('worker')
    rows = []
    for image in records:
        _check_image(image, snapshot.case_id, image.digest, image.mime_type)
        rows.append(dict(ref=f'snapshot:{image.id}', artifact_id=str(image.id),
                         snapshot_id=snapshot.id, digest=image.digest))
    return rows


def _company_images(garment, group):
    version = garment.current_version_id
    if (version.id != group['version_id'] or version.garment_id != garment
            or version.company_id != garment.env.company):
        raise ValidationError('公司图库版本已变化，请刷新后重新选择')
    chosen = set(group['line_ids'])
    lines = version.line_ids.filtered(lambda line: line.id in chosen)
    if set(lines.ids) != chosen:
        raise ValidationError('请选择当前公司图库版本内的图片')
    lines._authorize('worker')
    lines.artifact_id._authorize('worker')
    rows = []
    for line in lines:
        if line.company_id != garment.company_id:
            raise AccessError('公司图库图片归属无效')
        case = garment.upload_case_id
        if line.origin == 'collect':
            # detail.link is internal. Only dereference the authorized version's job.
            job = line.job_id.sudo()
            if not job or job != garment.last_collect_id or job.company_id != garment.company_id:
                raise ValidationError('公司图库图片采集来源无效')
            case = job.case_id
        image = line.artifact_id
        _check_image(image, case, line.digest, image.mime_type)
        rows.append(dict(ref=f'garment:{line.id}', artifact_id=str(image.id), digest=line.digest,
                         garment_id=garment.id, version_id=version.id, line_id=line.id,
                         color_name=garment.color_name, origin=line.origin))
    return rows


def _targets(library, indices):
    library._authorize('worker')
    case = library.case_id
    if (library.company_id != library.env.company or case.company_id != library.env.company
            or library.snapshot_id.case_id != case or library.snapshot_id.company_id != library.company_id):
        raise AccessError('爆款图库归属无效')
    if library.collection_archived or case.collection_archived:
        raise ValidationError('爆款图库已归档，请重新选择')
    images = library.payload.get('images') or []
    if any(i >= len(images) for i in indices):
        raise ValidationError('请选择有效的爆款构图')
    rows = [images[i] for i in indices]
    refs = [str(row.get('artifact_id')) for row in rows]
    if any(not re.fullmatch('[1-9][0-9]{0,9}', ref) or not _id(int(ref)) for ref in refs):
        raise ValidationError('爆款构图缺少有效图片')
    records = library.env[PREFIX + 'artifact'].browse(list(map(int, refs))).exists()
    records._authorize('worker')
    by_id = {str(image.id): image for image in records}
    for row, ref in zip(rows, refs):
        _check_image(by_id.get(ref), case, row.get('sha256'), row.get('mime_type'))
    return [dict(index=i, artifact_id=ref, digest=row['sha256']) for i, ref, row in zip(indices, refs, rows)]


class GarmentGeneration(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def workbench_garment_preview(self, selection: dict) -> dict:
        return self._garment_resolve(selection)

    @api.model
    def _garment_resolve(self, selection: dict) -> dict:
        """Metadata checks only. Submission must lock, resolve again and verify bytes."""
        self._garment_access()
        _check_selection(selection)
        case = self._wb_case(selection['case_id'])
        if case.company_id != self.env.company or case.collection or case.collection_archived:
            raise AccessError('请选择当前公司的待优化商品')
        snapshot = self._wb_snapshot(case)
        if (case.revision != selection['expected_revision'] or snapshot.id != selection['snapshot_id']
                or snapshot.company_id != self.env.company):
            raise ValidationError('商品快照已变化，请刷新后重新选择')
        library = self.env[PREFIX + 'library'].browse(selection['library_id']).exists()
        if not library:
            raise ValidationError('爆款图库不存在')
        blockers = []
        indices = selection['indices']
        if not indices:
            blockers.append('请至少选择一张目标构图')
        if len(indices) > 100:
            blockers.append('目标构图最多 100 张，请精简后重试')
        targets = _targets(library, indices if len(indices) <= 100 else [])
        originals = _originals(snapshot, selection['snapshot_ids'])
        group = selection['garment']
        company = _company_images(self._garment_for_edit(group['id']), group) if group else []
        sources = merge_sources(originals, company)
        if not sources:
            blockers.append('请至少选择一张服装参考图')
        if len(sources) > 100:
            blockers.append('去重后服装参考图最多 100 张，请精简后重试')

        color = target_color(snapshot.payload, case.variant_members if case.variant_identity else None)
        if not color:
            blockers.append('无法确定唯一目标色，请核对当前商品颜色和规格')
        needs_anchor = any(row['origin'] == 'upload' or color_name(row['color_name']) != color for row in company)
        # The operator confirms a selected photo, never a replacement colour.
        # Observed clothing colour is independently checked at generation time.
        aliases = {alias: row['ref'] for row in sources for alias in row['aliases']}
        anchor = aliases.get(selection['anchor_ref'])
        if not anchor and (needs_anchor or selection['anchor_ref'] is not None):
            blockers.append('请从已选图片中确认一张与目标商品同色的服装图作为颜色依据')
        result = dict(sources=sources, targets=targets, target_color=color, needs_anchor=needs_anchor,
                      anchor_ref=anchor, task_count=len(targets), max_per_target=min(9, len(sources)),
                      blockers=blockers)
        try:
            bounded(result)
        except ValidationError:
            blockers.append('选图清单超过任务大小限制，请精简后重试')
        return result
