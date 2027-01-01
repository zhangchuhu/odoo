"""One immutable composition history across manual plans and patrol attempts."""
import re

from odoo import fields, models
from odoo.exceptions import AccessError, ValidationError

from .garment_generation import _id
from .library import platform_key
from .optimization import ExactJson, PREFIX, bounded
from .patrol_case import _identity_for
from .patrol_run import LINE


USAGE = PREFIX + 'patrol.usage'


class PatrolUsage(models.Model):
    _name = USAGE
    _inherit = PREFIX + 'protected'
    _description = 'Garment composition reservation and usage'
    _internal_only = True

    restyle_of_usage_id = fields.Many2one(USAGE, ondelete='restrict', index=True)
    line_id = fields.Many2one(LINE, ondelete='restrict', index=True)
    case_id = fields.Many2one(PREFIX + 'case', required=True, ondelete='restrict', index=True)
    shop_id = fields.Many2one('meli.independent.store', ondelete='restrict')
    item_id = fields.Char(index=True)
    variant_key = fields.Char()
    variant_identity = fields.Char()
    source_platform = fields.Char()
    source_item_id = fields.Char()
    library_id = fields.Many2one(PREFIX + 'library', ondelete='restrict')
    result_hash = fields.Char()
    group_key = fields.Char(index=True)
    indices = ExactJson()
    digests = ExactJson()
    attempt = fields.Integer()
    request_key = fields.Char()
    plan_id = fields.Many2one(PREFIX + 'artifact', ondelete='restrict')
    task_ids = ExactJson()
    origin = fields.Selection([(s, s) for s in ('library', 'garment', 'patrol')], required=True)
    state = fields.Selection([(s, s) for s in ('reserved', 'used', 'released')], required=True)
    used_at = fields.Datetime(index=True)
    unresolved = fields.Boolean()
    reference = ExactJson()
    decision = ExactJson()
    confirmation_id = fields.Many2one(PREFIX + 'confirmation', ondelete='restrict')

    _one_plan = models.Constraint('UNIQUE(plan_id)', '生成计划已登记')
    _one_attempt = models.Constraint('UNIQUE(line_id, attempt)', '本次尝试已登记')
    _one_request = models.Constraint('UNIQUE(company_id, request_key)', '生成请求已登记')

    def init(self):
        self.env.cr.execute("""
            CREATE TABLE IF NOT EXISTS meli_optimization_patrol_category (
                company_id integer REFERENCES res_company(id) ON DELETE CASCADE,
                code text NOT NULL, version bigint NOT NULL DEFAULT 1,
                PRIMARY KEY (company_id, code)
            );
            CREATE TABLE IF NOT EXISTS meli_optimization_patrol_backfill (
                company_id integer PRIMARY KEY REFERENCES res_company(id) ON DELETE CASCADE,
                cursor_id integer NOT NULL DEFAULT 0, done boolean NOT NULL DEFAULT false
            );
            CREATE INDEX IF NOT EXISTS meli_optimization_artifact_garment_plan
                ON meli_optimization_artifact(company_id, id)
                WHERE payload->>'operation' = 'garment_swap'
        """)


def _ref(value):
    if isinstance(value, str) and re.fullmatch('[1-9][0-9]{0,9}', value):
        value = int(value)
    return value if _id(value) else False


def _object(value):
    return value if isinstance(value, dict) else {}


def _plan_identity(case, snapshot):
    """Match the identity at submission, even after a size was added or dropped."""
    payload = _object(snapshot.payload)
    scope = _object(payload.get('variant_scope'))
    members = scope.get('variant_ids')
    item = case.variant_item_id or payload.get('item_id') or payload.get('id')
    values = dict(shop_id=case.shop_id.id, item_id=item if isinstance(item, str) else False)
    if (not case.shop_id or not item or snapshot.case_id != case or payload.get('shop_id') != case.shop_id.id
            or payload.get('item_id') != item or scope.get('model') != 'traditional'
            or not isinstance(members, list) or not all(isinstance(v, str) for v in members)
            or not scope.get('parent_id')):
        return values
    identity = _identity_for(dict(values, company_id=case.company_id.id), members)
    if identity == case.variant_identity or any(identity == v['identity'] for v in case.variant_history or []):
        signature = scope.get('attribute_signature') if members else 'default'
        if isinstance(signature, str) and signature:
            values.update(variant_key=signature, variant_identity=identity)
    return values


class PatrolPlanHistory(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_next_attempt(self, line):
        # The caller owns the line lock. The selected attempt can be an older one.
        last = self.env[USAGE].sudo().search([('line_id', '=', line.id)], order='attempt desc', limit=1)
        return (last.attempt or 0) + 1

    def _styling_root(self, usage):
        usage.ensure_one()
        while parent := usage.restyle_of_usage_id:
            if (parent.id >= usage.id or parent.company_id != usage.company_id
                    or parent.case_id != usage.case_id or parent.line_id != usage.line_id):
                raise ValidationError('生成版本关联无效')
            usage = parent
        return usage

    def _styling_family(self, usage):
        root = self._styling_root(usage)
        rows = self.env[USAGE].sudo().search([
            ('company_id', '=', self.env.company.id), ('case_id', '=', root.case_id.id),
            ('line_id', '=', root.line_id.id), ('id', '>=', root.id), ('state', '=', 'used')], order='id')
        family = {root.id}
        for row in rows:
            if row.restyle_of_usage_id.id in family:
                family.add(row.id)
        return rows.filtered(lambda row: row.id in family)

    def _patrol_group(self, library):
        """The source identity survives a recollect, a new gallery ID and reordering."""
        library.ensure_one()
        if library.company_id != self.env.company:
            raise AccessError('图库公司不匹配')
        payload = _object(library.payload)
        candidate = _object(payload.get('research_candidate'))
        platform = platform_key(candidate.get('platform'))
        item = str(candidate.get('item_id') or payload.get('reference_item_id') or '').strip()
        selected = _object(payload.get('selected_variant'))
        # Recollections carry the previous gallery ID instead of its variant.
        while _ref(selected.get('library_id')):
            previous_id = _ref(selected['library_id'])
            previous = library.browse(previous_id).exists()
            if (not previous or previous.id >= library.id or previous.company_id != library.company_id
                    or previous.case_id != library.case_id or previous.snapshot_id != library.snapshot_id
                    or _object(previous.payload).get('reference_item_id') != item):
                return {}
            library = previous
            selected = _object(library.payload.get('selected_variant'))
        if not platform or not item:
            return {}
        variant = (selected.get('variant_key') or selected.get('seller_sku') or selected.get('sku')
                   or selected.get('color_id') or str(selected.get('color') or '').strip().casefold())
        return dict(source_platform=platform, source_item_id=item, group_key=bounded([platform, item, variant]))

    def _patrol_plan_targets(self, plan, library):
        """Only target clones identify compositions. Never traverse QC charts or source images."""
        payload = plan.payload
        refs = payload.get('target_artifact_ids')
        indices = payload.get('selected_indices')
        if (not library or not isinstance(refs, list) or not refs or not all(map(_ref, refs))
                or not isinstance(indices, list) or len(indices) != len(refs)
                or not all(_id(index, 0) for index in indices)
                or payload.get('target_count', len(refs)) != len(refs)):
            return []
        clones = plan.browse(list(map(_ref, refs))).exists()
        if len(clones) != len(refs):
            return []
        for clone in clones:
            original = clone.library_artifact_id
            if (clone.case_id != plan.case_id or clone.company_id != plan.company_id
                    or clone.library_origin_id != library or not original or original.case_id != library.case_id
                    or original.company_id != plan.company_id or original.digest != clone.digest
                    or not re.fullmatch('[0-9a-f]{64}', clone.digest)
                    or ('target_digests' in payload
                        and _object(payload['target_digests']).get(str(clone.id)) != clone.digest)):
                return []
        return clones.mapped('digest')

    def _patrol_plan_tasks(self, plan):
        """Include replacement tasks for the same frozen plan, in creation order."""
        self.env[PREFIX + 'task'].flush_model(['company_id', 'case_id', 'task_type', 'payload'])
        self.env.cr.execute("""
            SELECT id FROM meli_optimization_task
            WHERE company_id=%s AND case_id=%s AND task_type='image.generate'
              AND payload->>'generation_plan_id'=%s ORDER BY id
        """, [self.env.company.id, plan.case_id.id, str(plan.id)])
        return self.env[PREFIX + 'task'].browse([r[0] for r in self.env.cr.fetchall()])

    def _patrol_record_plan(self, plan, usage_id: int | None = None) -> int:
        plan.ensure_one()
        plan = plan.sudo()
        case = plan.case_id
        payload = _object(plan.payload)
        if (plan.company_id != self.env.company or case.company_id != plan.company_id
                or payload.get('operation') != 'garment_swap'):
            raise AccessError('生成计划归属无效')
        company = plan.company_id.id
        usages = self.env[USAGE].with_context({}, allowed_company_ids=[company]).sudo()
        existing = usages.search([('plan_id', '=', plan.id)], limit=1)
        if existing:
            if usage_id is not None and existing.id != usage_id:
                raise ValidationError('该计划已关联其他尝试')
            return existing.id

        def linked(model, field):
            return self.env[PREFIX + model].sudo().search([
                ('company_id', '=', company), ('id', '=', _ref(payload.get(field)))], limit=1)

        snapshot = linked('snapshot', 'snapshot_id')
        library = linked('library', 'library_id')
        identity = _plan_identity(case, snapshot)
        group = self._patrol_group(library) if library else {}
        digests = self._patrol_plan_targets(plan, library)
        unresolved = not (identity.get('variant_key') and group and digests and payload.get('case_id') == case.id)
        request = self.env[PREFIX + 'garment.request'].sudo().search([
            ('company_id', '=', company), ('plan_id', '=', plan.id), ('case_id', '=', case.id)], limit=1)
        values = dict(plan_id=plan.id, used_at=plan.create_date, state='used',
                      task_ids=self._patrol_plan_tasks(plan).ids, unresolved=unresolved)
        if usage_id is not None:
            usage = usages.browse(usage_id).exists()
            if not usage or usage.company_id != plan.company_id:
                raise ValidationError('预占不存在')
            usage._lock()
            if (unresolved or usage.state != 'reserved' or usage.origin != 'patrol' or usage.plan_id
                    or usage.case_id != case or usage.line_id.case_id != case or usage.line_id.snapshot_id != snapshot
                    or usage.line_id.attempt != usage.attempt or usage.variant_identity != identity['variant_identity']
                    or usage.variant_key != identity['variant_key'] or usage.library_id != library
                    or usage.group_key != group['group_key'] or usage.result_hash != payload.get('library_result_hash')
                    or usage.indices != payload['selected_indices'] or usage.digests != digests
                    or not request or usage.request_key != request.request_key):
                raise ValidationError('生成计划与本次巡检预占不一致')
            usage._set(values)
            return usage.id
        source_ids = payload.get('source_artifact_ids')
        sources = plan.browse(list(map(_ref, source_ids))).exists() if (
            isinstance(source_ids, list) and all(map(_ref, source_ids))) else plan.browse()
        reference = dict(snapshot_id=snapshot.id, artifact_ids=source_ids, manifest=payload.get('source_manifest'),
                         digests=[s.digest for s in sources if s.company_id == plan.company_id and s.case_id == case])
        values.update(company_id=company, case_id=case.id, library_id=library.id, request_key=request.request_key,
                      origin='garment' if request else 'library', indices=payload.get('selected_indices'),
                      result_hash=payload.get('library_result_hash'), digests=digests,
                      reference=reference, **identity, **group)
        return usages._append(values).id

    def _patrol_backfill(self, after_id: int, limit: int = 200) -> dict:
        """Advance the durable company cursor only across contiguous, committed pages."""
        if not _id(after_id, 0) or not _id(limit):
            raise ValidationError('回填范围无效')
        company = self.env.company.id
        cr = self.env.cr
        cr.execute("""INSERT INTO meli_optimization_patrol_backfill (company_id)
                      VALUES (%s) ON CONFLICT DO NOTHING""", [company])
        cr.execute("""SELECT cursor_id FROM meli_optimization_patrol_backfill
                      WHERE company_id=%s FOR UPDATE""", [company])
        previous, = cr.fetchone()
        artifacts = self.env[PREFIX + 'artifact'].sudo()
        artifacts.flush_model(['company_id', 'payload'])
        cr.execute("""SELECT id FROM meli_optimization_artifact
                      WHERE company_id=%s AND id>%s AND payload->>'operation'='garment_swap'
                      ORDER BY id LIMIT %s""", [company, after_id, limit + 1])
        ids = [row[0] for row in cr.fetchall()]
        page = artifacts.browse(ids[:limit])
        cursor = page[-1].id if page else after_id
        done = len(ids) <= limit
        usages = self.env[USAGE].sudo().browse([self._patrol_record_plan(plan) for plan in page])
        if after_id <= previous <= cursor:
            cr.execute("""UPDATE meli_optimization_patrol_backfill SET cursor_id=%s, done=%s
                          WHERE company_id=%s""", [cursor, done, company])
        return dict(cursor=cursor, done=done, unresolved=usages.filtered('unresolved').plan_id.ids)

    def _patrol_backfill_step(self):
        self.env.cr.execute("""SELECT cursor_id, done FROM meli_optimization_patrol_backfill
                               WHERE company_id=%s""", [self.env.company.id])
        cursor, done = self.env.cr.fetchone() or (0, False)
        if not done:
            return self._patrol_backfill(cursor)

    def _patrol_history(self, target: dict) -> dict:
        lineage = self._patrol_lineage(target)
        usages = self.env[USAGE].sudo().search([
            ('company_id', '=', self.env.company.id), ('state', 'in', ('used', 'reserved')),
            '|', ('case_id', 'in', lineage['case_ids']),
            '&', ('item_id', '=', target['item_id']), ('shop_id', 'in', [False, target['shop_id']])])
        unresolved = lineage['conflict']
        reserved = False
        groups, digests = set(), set()
        for usage in usages:
            # Uncertain ownership blocks the listing. Missing target evidence
            # on an identified color does not invalidate its siblings.
            if not usage.variant_key:
                unresolved = True
                continue
            if (usage.case_id.id in lineage['case_ids'] or usage.variant_identity in lineage['identities']
                    or usage.variant_key == target['variant_key']):
                reserved |= usage.state == 'reserved'
                if (usage.unresolved or usage.variant_key != target['variant_key']
                        or usage.variant_identity not in lineage['identities']):
                    unresolved = True
                if usage.group_key:
                    groups.add(usage.group_key)
                digests.update(usage.digests or [])
        return dict(groups=sorted(groups), digests=sorted(digests), unresolved=unresolved, reserved=reserved)
