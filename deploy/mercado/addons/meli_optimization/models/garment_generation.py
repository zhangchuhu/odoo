"""Resolve and freeze selected garment references for one task per composition."""
import base64
import hashlib
import re
import uuid

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError, ValidationError

from ..domain.garment_selection import color_name, merge_sources, target_color
from .library import verified_image
from .optimization import ExactJson, PREFIX, bounded


_GARMENT_GUARD = object()


class GarmentRequest(models.Model):
    _name = PREFIX + 'garment.request'
    _inherit = PREFIX + 'protected'
    _description = 'Frozen garment generation request'
    _internal_only = True

    request_key = fields.Char(required=True)
    request_hash = fields.Char(required=True)
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    case_id = fields.Many2one(PREFIX + 'case', required=True, ondelete='restrict')
    plan_id = fields.Many2one(PREFIX + 'artifact', required=True, ondelete='restrict')
    response = ExactJson()

    _unique_request = models.Constraint('UNIQUE(company_id, request_key)', '重复提交')
    _unique_plan = models.Constraint('UNIQUE(plan_id)', '生成计划已关联请求')


def _id(value, minimum=1):
    return type(value) is int and minimum <= value <= 2147483647


def _ids(values, minimum=1):
    return (isinstance(values, list) and all(_id(v, minimum) for v in values)
            and len(values) == len(set(values)))


STYLING_MODES = ('strict', 'coordinate', 'restyle')


def _styling_options(values):
    mode = values.get('styling_mode', 'strict')
    allow = values.get('allow_restyle', False)
    if mode not in STYLING_MODES or type(allow) is not bool or (allow and mode != 'coordinate'):
        raise ValidationError('请核对生成模式和换人授权')
    fallback = values.get('allow_fallback', False)
    if type(fallback) is not bool or (fallback and mode == 'strict'):
        raise ValidationError('仅智能模式可授权自动降级')
    return dict(styling_mode=mode, allow_restyle=allow, allow_fallback=fallback)


def _check_selection(selection):
    keys = {'case_id', 'snapshot_id', 'expected_revision', 'library_id'}
    optional = {'styling_mode', 'allow_restyle', 'allow_fallback'}
    if (not isinstance(selection, dict)
            or (selection.keys() - optional) != keys | {'indices', 'snapshot_ids', 'garment', 'anchor_ref'}
            or not all(_id(selection[key]) for key in keys)
            or not _ids(selection['indices'], 0) or not _ids(selection['snapshot_ids'])
            or (selection['anchor_ref'] is not None and not isinstance(selection['anchor_ref'], str))):
        raise ValidationError('请选择有效的商品、快照和不重复的图片')
    _styling_options(selection)
    group = selection['garment']
    if group is not None and (not isinstance(group, dict) or group.keys() != {'id', 'version_id', 'line_ids'}
                              or not _id(group['id']) or not _id(group['version_id'])
                              or not group['line_ids'] or not _ids(group['line_ids'])):
        raise ValidationError('请选择一条公司图库记录及其当前版本中不重复的图片')
    bounded(selection)


def _check_image(image, case, digest, mime):
    if (not image or image.garment_role or image.case_id != case or image.company_id != case.env.company
            or case.company_id != case.env.company or image.mime_type != mime
            or mime not in ('image/jpeg', 'image/png', 'image/webp')
            or not re.fullmatch('[0-9a-f]{64}', digest or '') or image.digest != digest):
        raise ValidationError('图片归属、格式或摘要无效，请重新选择')


def _verified_source_data(original, digest):
    data = original.data
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValidationError('服装图片编码无效') from exc
    verified_image(raw, original.mime_type)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValidationError('服装图片摘要不匹配')
    return data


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

    def _styling_modes(self, shop_id):
        setting = self.env['ir.config_parameter'].sudo().get_param('meli_optimization.styling_shop_ids', '')
        ids = [v.strip() for v in setting.split(',')]
        if shop_id and all(re.fullmatch('[1-9][0-9]*', v) for v in ids) and str(shop_id) in ids:
            return list(STYLING_MODES)
        return ['strict']

    def _check_styling_options(self, shop_id, values):
        options = _styling_options(values)
        if options['styling_mode'] not in self._styling_modes(shop_id):
            raise ValidationError('此店铺尚未启用智能搭配，请选择严格复刻')
        return options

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
        color = target_color(snapshot.payload, case.variant_members if case.variant_identity else None)
        result = self._resolve_garment_sources(originals, company, color, selection['anchor_ref'], targets, blockers)
        if 'styling_mode' in selection:
            result.update(self._check_styling_options(case.shop_id.id, selection))
            result['max_per_target'] = min(4, result['max_per_target'])
        return result

    @api.model
    def _resolve_garment_sources(self, originals, company, color, anchor_ref, targets, blockers):
        sources = merge_sources(originals, company)
        if not sources:
            blockers.append('请至少选择一张服装参考图')
        if len(sources) > 100:
            blockers.append('去重后服装参考图最多 100 张，请精简后重试')

        if not color:
            blockers.append('无法确定唯一目标色，请核对当前商品颜色和规格')
        needs_anchor = any(row['origin'] == 'upload' or color_name(row['color_name']) != color for row in company)
        # The operator confirms a selected photo, never a replacement colour.
        # Observed clothing colour is independently checked at generation time.
        aliases = {alias: row['ref'] for row in sources for alias in row['aliases']}
        anchor = aliases.get(anchor_ref)
        if not anchor and (needs_anchor or anchor_ref is not None):
            blockers.append('请从已选图片中确认一张与目标商品同色的服装图作为颜色依据')
        result = dict(sources=sources, targets=targets, target_color=color, needs_anchor=needs_anchor,
                      anchor_ref=anchor, task_count=len(targets), max_per_target=min(9, len(sources)),
                      blockers=blockers)
        try:
            bounded(result)
        except ValidationError:
            blockers.append('选图清单超过任务大小限制，请精简后重试')
        return result

    @api.model
    def workbench_garment_generate(self, selection: dict, request_key: str) -> dict:
        ui = self.with_context({}, allowed_company_ids=[self.env.company.id])
        ui._authorize('editor')
        _check_selection(selection)
        case = ui._wb_case(selection['case_id'], True)
        if case.company_id != ui.env.company:
            raise AccessError('请选择当前公司的商品')
        try:
            request_key = str(uuid.UUID(request_key))
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValidationError('生成请求标识无效') from exc
        requests = ui.env[PREFIX + 'garment.request']
        digest = bounded(selection)
        previous = requests.search([('company_id', '=', case.company_id.id), ('request_key', '=', request_key)], limit=1)
        if previous:
            if previous.request_hash != digest or previous.case_id != case:
                raise ValidationError('请求标识已用于其他选图，请重新提交')
            return dict(previous.response)

        ui._garment_access(write=True)
        try:
            with self.env.cr.savepoint():
                ui._patrol_guard_manual(case)
                case._lock()
                library = ui.env[PREFIX + 'library'].browse(selection['library_id']).exists()
                if not library:
                    raise ValidationError('爆款图库不存在')
                library._authorize('worker')
                library._lock()
                if selection['garment']:
                    ui._garment_for_edit(selection['garment']['id'])._lock()
                resolved = ui._garment_resolve(selection)
                if resolved['blockers']:
                    raise ValidationError('；'.join(resolved['blockers']))
                return case._submit_garment_plan(library, selection['indices'], resolved, request_key, digest)
        except UniqueViolation as exc:
            if exc.diag.constraint_name != requests._unique_request.full_name(requests):
                raise
            # A concurrent winner is invisible in our REPEATABLE READ snapshot.
            raise ConcurrencyError('生成请求已同时提交，请重试') from exc
        except OSError as exc:
            raise ValidationError('图片暂存失败，请重试') from exc

    def _submit_garment_plan(self, library, indices, resolved, request_key, digest, *, usage_id=None):
        """Atomically freeze the checked selection and enqueue exactly one task per target."""
        plan = self._freeze_garment_plan(library, indices, resolved)
        if plan.payload.get('styling_mode', 'strict') != 'strict':
            self._create_styling_job(plan, manual=not usage_id)
        request = self.env[PREFIX + 'garment.request'].sudo()._append(dict(
            company_id=self.company_id.id, case_id=self.id, actor_id=self.env.uid,
            request_key=request_key, request_hash=digest, plan_id=plan.id))
        payloads = [dict(schema_version='1', generation_plan_id=str(plan.id),
                         target_artifact_id=ref, source_artifact_ids=plan.payload['source_artifact_ids'])
                    for ref in plan.payload['target_artifact_ids']]
        tasks = self._create_image_tasks(self._wb_snapshot(self), payloads)
        response = dict(generation_plan_id=plan.id, task_ids=tasks.ids, target_count=len(tasks))
        request._set(dict(response=response))
        self._patrol_record_plan(plan, usage_id)
        return response

    def _freeze_garment_plan(self, library, indices, resolved):
        self.ensure_one()
        artifacts = self.env[PREFIX + 'artifact']
        manifest = []
        anchor = None
        for order, source in enumerate(resolved['sources']):
            # Every alias was selected. Verify even duplicates before reusing the first image.
            for index, origin in enumerate(source['origins']):
                original = artifacts.browse(int(origin['artifact_id']))
                data = _verified_source_data(original, source['digest'])
                if index == 0:
                    local = original
                    if 'garment_id' in origin:
                        local = artifacts._append(dict(company_id=self.company_id.id, case_id=self.id,
                            data=data, mime_type=original.mime_type, digest=source['digest'], garment_role='source'))
            manifest.append(dict(source, artifact_id=str(local.id), order=order))
            if source['ref'] == resolved['anchor_ref']:
                anchor = str(local.id)
        clones = self._clone_library_targets(self, library, indices, garment=True)
        payload = self._library_plan_payload(self, library, indices, [r['artifact_id'] for r in manifest], clones)
        payload.update(selection_version=2, length_policy='source-v1', actor_id=self.env.uid, source_manifest=manifest,
                       target_digests={str(a.id): a.digest for a in clones},
                       target_color=resolved['target_color'], anchor_artifact_id=anchor)
        if 'styling_mode' in resolved:
            payload.update(self._check_styling_options(self.shop_id.id, resolved), styling_version=1, rules_version=1)
        return artifacts.create(dict(case_id=self.id, payload=payload, digest=bounded(payload)))

    def _create_image_tasks(self, snapshot, payloads):
        """Only called during submission or after a verified skipped-slot chart review."""
        self.ensure_one()
        # A chart confirmation can carry arbitrary RPC defaults. Never propagate
        # a caller's relational commands under the internal creation guard.
        tasks = self.env[PREFIX + 'task'].with_context(
            {}, allowed_company_ids=[self.company_id.id], _garment_guard=_GARMENT_GUARD)
        return tasks.create([dict(case_id=self.id, snapshot_id=snapshot.id, task_type='image.generate',
                                  payload=payload, dependency_ids=[]) for payload in payloads]).with_env(self.env)

    def _check_image_task(self, snapshot_id, payload):
        """Shared by workbench_task and ORM creation after resolving effective defaults."""
        self.ensure_one()
        plan_id = payload['generation_plan_id']
        sources = payload['source_artifact_ids']
        target = payload['target_artifact_id']
        refs = [plan_id, target, *sources]
        if (any(not re.fullmatch('[1-9][0-9]{0,9}', ref) or not _id(int(ref)) for ref in refs)
                or not _id(snapshot_id) or self._wb_snapshot(self).id != snapshot_id):
            raise ValidationError('生成任务的图片或快照无效')
        artifacts = self.env[PREFIX + 'artifact'].browse(list(map(int, dict.fromkeys(refs)))).exists()
        artifacts._authorize('worker')
        by_id = {str(a.id): a for a in artifacts}
        if (set(by_id) != set(refs) or any(a.case_id != self or a.company_id != self.company_id for a in artifacts)):
            raise ValidationError('生成输入不属于当前商品')
        plan = by_id[plan_id]
        p = plan.payload
        if (not isinstance(p, dict) or plan.digest != bounded(p)
                or p.get('case_id') != self.id or p.get('snapshot_id') != snapshot_id
                or p.get('source_artifact_ids') != sources or not isinstance(p.get('target_artifact_ids'), list)
                or target not in p['target_artifact_ids']
                or any(by_id[ref].mime_type not in ('image/png', 'image/jpeg', 'image/webp') for ref in refs[1:])):
            raise ValidationError('生成计划、快照、选图顺序或构图不匹配')
        if 'selection_version' not in p:
            if 'source_manifest' in p or any(a.garment_role for a in artifacts):
                raise ValidationError('公司图库选图不能在其他计划中使用')
            return
        if self.env.context.get('_garment_guard') is not _GARMENT_GUARD:
            raise ValidationError('公司图库计划仅允许从选图提交或原任务重试')
        request = self.env[PREFIX + 'garment.request'].sudo().search([('plan_id', '=', plan.id)], limit=1)
        image = by_id[target]
        if (not request or request.case_id != self or request.company_id != self.company_id
                or request.actor_id.id != p.get('actor_id') or p['selection_version'] != 2
                or p.get('operation') != 'garment_swap' or image.garment_role != 'target'
                or image.library_origin_id.id != p['library_id'] or image.digest != p['target_digests'][target]
                or [(s['artifact_id'], s['digest']) for s in p['source_manifest']]
                != [(ref, by_id[ref].digest) for ref in sources]):
            raise ValidationError('公司图库计划来源或图片摘要无效')
