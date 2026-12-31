"""Admit only unoccupied, unambiguous picture groups to an optimization case."""
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_platform_adapter.transport import BffError

from ..domain import canonical_hash
from .optimization import PREFIX
from .patrol_policy import _identity, _utc
from .patrol_run import ACTIVE_LINES, LINE
from .patrol_scan import _apply_interval, _basic_screen, _mark_missed


def _identity_for(target, members):
    return canonical_hash(dict(company_id=target['company_id'], shop_id=target['shop_id'],
                               item_id=target['item_id'], members=members))


def _same_patrol_group(line, other, case):
    return (other.variant_key == line.variant_key
            or bool(set(line.members or []).intersection(other.members or []))
            or bool(set(line.site_members or []).intersection(other.site_members or []))
            or bool(case and other.case_id == case))


def _block(line, code, *, case_id=False):
    state = 'occupied' if code in ('patrol_active', 'manual_active', 'publication_active') else 'check'
    reasons = [code, *(line.reasons or [])]
    line._set(dict(state=state, reasons=reasons, case_id=case_id,
                   decision=dict(line.decision, eligible=False, reasons=reasons)))
    return dict(state=state, blocked=True, code=code, case_id=case_id)


# The case row is the existing image-QC concurrency fence. Merely locking it
# cannot expose a concurrent insert under PostgreSQL REPEATABLE READ. Bump the
# fence on admissions in either direction without invalidating the snapshot.
class PatrolImageProposal(models.Model):
    _inherit = PREFIX + 'proposal'

    @api.model_create_multi
    def create(self, vals_list):
        proposals = super().create(vals_list)
        images = proposals.filtered(lambda p: isinstance(p.payload, dict) and p.payload.get('action') == 'images')
        for case in images.case_id.filtered('variant_identity'):
            case._bump_qc_revision()
        return proposals


class PatrolImagePublication(models.Model):
    _inherit = PREFIX + 'image.publication'

    def _append(self, vals):
        publication = super()._append(vals)
        if publication.case_id.variant_identity:
            publication.case_id._bump_qc_revision()
        return publication


class PatrolCase(models.Model):
    _inherit = PREFIX + 'case'

    def _check_image_task(self, snapshot_id, payload):
        result = super()._check_image_task(snapshot_id, payload)
        if self.variant_identity:
            self._bump_qc_revision()
        return result

    def _patrol_lineage(self, target: dict) -> dict:
        shop = self._patrol_shop(target['shop_id'])
        if (target['company_id'] != self.env.company.id or target['seller_id'] != shop.seller_id
                or target['site'] != shop.site):
            raise AccessError('巡检商品归属已变化')
        # Legacy, non-variant cases can still own manual plans or writes for
        # the listing. Their snapshots alone cannot prove a color assignment.
        self.flush_model(['shop_id', 'company_id', 'variant_item_id', 'collection'])
        self.env[PREFIX + 'snapshot'].flush_model(['case_id', 'payload'])
        # Site IDs can change independently of the parent-based case identity.
        # Include immutable snapshots from before such remaps, even when the
        # case never changed identity and therefore has no variant_history.
        self.env.cr.execute("""
            SELECT c.id, jsonb_agg(DISTINCT s.payload->'variant_scope'->'site_variant_ids')
            FROM meli_optimization_case c
            LEFT JOIN meli_optimization_snapshot s ON s.case_id=c.id
            WHERE c.company_id=%s AND c.shop_id=%s AND c.collection IS NOT TRUE
              AND (c.variant_item_id=%s OR (c.variant_item_id IS NULL
                   AND COALESCE(s.payload->>'item_id', s.payload->>'id')=%s))
            GROUP BY c.id
        """, [shop.company_id.id, shop.id, target['item_id'], target['item_id']])
        site_groups = dict(self.env.cr.fetchall())
        cases = self.browse(list(site_groups))
        latest = self._latest_snapshots_by_case(cases)
        matches, identities, legacy = [], set(), []
        members, site = set(target['members']), set(target['site_members'])
        historical, historical_site = set(), set()
        conflict = False
        for case in cases:
            snapshot = latest.get(case.id)
            payload = snapshot.payload if snapshot and isinstance(snapshot.payload, dict) else {}
            scope = payload.get('variant_scope') or {}
            if not case.variant_identity and not case.variant_item_id and not scope:
                # Unscoped cases do not own a color, but may still have in-flight work.
                legacy.append(case.id)
                continue
            if (not case.variant_identity or not isinstance(scope, dict)
                    or scope.get('model') != 'traditional' or scope.get('parent_id') != target['parent_id']
                    or scope.get('variant_ids') != case.variant_members
                    or case.variant_identity != _identity_for(target, case.variant_members)
                    or payload.get('item_id') != target['item_id'] or payload.get('shop_id') != shop.id
                    or payload.get('site_id') != shop.site
                    or str(payload.get('parent_seller_id', shop.seller_id)) != shop.seller_id
                    or str(payload.get('seller_id', shop.marketplace_seller_id)) != shop.marketplace_seller_id):
                conflict = True
                continue
            signature = scope.get('attribute_signature') if case.variant_members else 'default'
            previous = case.variant_history or []
            all_members = set(case.variant_members)
            for entry in previous:
                all_members.update(entry['members'])
            all_site = {sku for group in site_groups[case.id] for sku in (group or [])}
            if signature != target['signature']:
                if (not signature or not members or not case.variant_members or members & all_members
                        or site & all_site):
                    conflict = True
                continue
            if members and not members.intersection(case.variant_members):
                conflict = True
                continue
            matches.append(case.id)
            identities.add(case.variant_identity)
            identities.update(entry['identity'] for entry in previous)
            historical.update(all_members)
            historical_site.update(all_site)
        return dict(case_ids=matches, legacy_ids=legacy, identities=sorted(identities), members=sorted(historical),
                    site_members=sorted(historical_site), conflict=conflict or len(matches) > 1)

    def _patrol_last_change(self, target):
        # Earlier scans and historical callers may only have publication scope.
        if not target.get('signature'):
            return super()._patrol_last_change(target)
        return self._patrol_change_for_lineage(target, self._patrol_lineage(target))

    def _patrol_change_for_lineage(self, target, lineage):
        if lineage['conflict']:
            return dict(verified_at=None, unknown=True)
        members = sorted(set(target['members']).union(lineage['members']))
        return super()._patrol_last_change(dict(target, members=members))

    def _patrol_active_links(self, records):
        # Resolve old occupied rows as well. An archived scan can still own a live line.
        blocked = records.filtered(lambda l: l.state == 'occupied' and 'patrol_active' in (l.reasons or [])
                                   and l.run_id.state == 'complete')
        if not blocked:
            return {}
        active = self.env[LINE].sudo().search([
            ('company_id', '=', self.env.company.id), ('shop_id', 'in', blocked.shop_id.ids),
            ('item_id', 'in', blocked.mapped('item_id')), ('state', 'in', ACTIVE_LINES),
            ('run_id.company_id', '=', self.env.company.id), ('run_id.state', '=', 'complete'),
            ('run_id.mode', '!=', 'preview')], order='id desc')
        links = {}
        for line in blocked:
            for other in active:
                if (line.shop_id == other.shop_id and line.item_id == other.item_id
                        and _identity(line.run_id) == _identity(other.run_id)
                        and _same_patrol_group(line, other, line.case_id)):
                    links.setdefault(line.id, []).append(dict(run_id=other.run_id.id, line_id=other.id,
                                                              policy_id=other.run_id.policy_id.id or None))
        return links

    def _patrol_obstruction(self, line, lineage, siblings):
        parents, site = set(lineage['members']), set(lineage['site_members'])
        if lineage['conflict'] or any(parents.intersection(other['members']) or site.intersection(other['site_members'])
                                      for other in siblings):
            return _block(line, 'identity_review')
        case = self.browse(lineage['case_ids'])
        active = self.env[LINE].sudo().search([
            ('company_id', '=', line.company_id.id), ('shop_id', '=', line.shop_id.id),
            ('item_id', '=', line.item_id), ('state', 'in', ACTIVE_LINES)])
        if any(_same_patrol_group(line, other, case) for other in active):
            return _block(line, 'patrol_active', case_id=case.id)
        case_ids = lineage['case_ids'] + lineage.get('legacy_ids', [])
        if not case_ids:
            return
        domain = [('case_id', 'in', case_ids)]
        publications = self.env[PREFIX + 'image.publication'].sudo().search(domain)
        if any(row.state not in ('published', 'failed') for row in publications):
            return _block(line, 'publication_active', case_id=case.id)
        tasks = self.env[PREFIX + 'task'].sudo()
        requests = self.env[PREFIX + 'external.request'].sudo()
        kinds = ('image.generate', 'image.qc')
        if (tasks.search_count(domain + [('task_type', 'in', kinds), ('state', 'in', ('queued', 'running', 'waiting'))])
                or requests.search_count([('task_id.case_id', 'in', case_ids), ('task_id.task_type', 'in', kinds),
                                          ('state', 'in', ('unknown', 'dispatched')), ('retry_superseded', '=', False)])):
            return _block(line, 'manual_active', case_id=case.id)
        proposals = self.env[PREFIX + 'proposal'].sudo().search(domain).filtered(
            lambda proposal: proposal.input_revision == proposal.case_id.revision)
        pending = proposals - publications.proposal_id
        if pending:
            # A patrol approval can be closed before a publication exists.
            pending -= self.env[PREFIX + 'confirmation'].sudo().search([
                ('proposal_id', 'in', pending.ids), ('patrol_retired', '=', True)]).proposal_id
        if any(isinstance(p.payload, dict) and p.payload.get('action') == 'images' for p in pending):
            return _block(line, 'manual_active', case_id=case.id)

    def _patrol_decide(self, run, line, orders):
        super()._patrol_decide(run, line, orders)
        if not line.signature or line.state == 'missed':
            return
        lineage = self._patrol_lineage(line.decision['target'])
        siblings = line.search([('run_id', '=', run.id), ('item_id', '=', line.item_id), ('id', '!=', line.id)])
        if not self._patrol_obstruction(line, lineage, siblings) and line.state == 'preview':
            self._patrol_preview_reference(line)

    def _patrol_prepare(self, line) -> dict:
        line.ensure_one()
        run = line.run_id
        if (run.mode == 'preview' or run.state != 'complete' or line.state != 'eligible'
                or line.company_id != run.company_id or not (line.decision or {}).get('eligible')):
            raise ValidationError('仅可处理完整巡检中可执行的变体')
        shop = self._patrol_shop(line.shop_id.id, _identity(run))
        if self.env.uid != run.actor_id.id or self.env.company != run.company_id:
            raise AccessError('巡检执行人或公司不匹配')
        if not self._store_feature('patrol_enabled'):
            line._set(dict(next_retry_at=fields.Datetime.now() + timedelta(minutes=5)))
            return dict(blocked=True, code='patrol_disabled')
        # No product locks across a platform read. Require the exact group,
        # mapping and images observed by the finished scan.
        target = line.decision['target']
        try:
            groups = self._patrol_targets(shop.id, line.item_id)
        except (BffError, ValidationError):
            if line.retry_count >= 2:
                return _block(line, 'target_unverified')
            line._set(dict(retry_count=line.retry_count + 1,
                           next_retry_at=fields.Datetime.now() + timedelta(seconds=5 * 2**line.retry_count)))
            return dict(blocked=True, code='target_unverified')
        matches = [g for g in groups if not g['reason'] and g['target']['variant_key'] == line.variant_key]
        if (len(matches) != 1 or any(target[k] != matches[0]['target'][k] for k in (
                'company_id', 'shop_id', 'item_id', 'parent_id', 'site', 'seller_id', 'signature',
                'members', 'site_members', 'picture_ids', 'sizes', 'title', 'color', 'label'))
                or not isinstance(target['title'], str) or not target['title'].strip()
                or any(line[k] != target[k] for k in ('parent_id', 'signature', 'members', 'site_members'))
                or line.variant_identity != _identity_for(target, target['members'])):
            return _block(line, 'identity_review')

        qty, end = matches[0]['sku_qty'], _utc(run.started_at)
        current, state = _basic_screen(qty, line.orders, end, run.criteria)
        if state == 'missed':
            return _mark_missed(line, qty, current)
        if state:
            return _block(line, current['reasons'][0])

        self._variant_creation_lock(shop, line.item_id)
        line._lock()
        lineage = self._patrol_lineage(target)
        case = self.browse(lineage['case_ids'])
        if case and not lineage['conflict']:
            case = self._wb_case(case.id, True)
            case._lock()
        siblings = [g['target'] for g in groups if g is not matches[0]]
        blocked = self._patrol_obstruction(line, lineage, siblings)
        if blocked:
            return blocked
        current, verified, state = _apply_interval(
            current, self._patrol_change_for_lineage(target, lineage), end, run.criteria)
        if state == 'missed':
            return _mark_missed(line, qty, current, verified)
        if state:
            return _block(line, current['reasons'][0], case_id=case.id)

        snapshot = self._wb_snapshot(case) if case else None
        scope = snapshot.payload['variant_scope'] if snapshot else {}
        if (case and case.variant_identity == line.variant_identity
                and scope.get('site_variant_ids', []) == line.site_members
                and scope.get('picture_ids') == target['picture_ids']):
            case._bump_qc_revision()
            result = dict(case_id=case.id, snapshot_id=snapshot.id, revision=case.revision)
        else:
            batch = None if case else self.env[PREFIX + 'batch'].create(dict(name=run.criteria['name']))
            group = dict(variant_ids=line.members, site_variant_ids=line.site_members, label=target['label'],
                         stock=current['stock'], sizes=target['sizes'], picture_ids=target['picture_ids'],
                         key=canonical_hash(line.members) if line.members else 'default',
                         attribute_signature=line.signature if line.members else None)
            result = self._variant_record(shop, target, group, batch=batch, case=case)
        line._set(dict(case_id=result['case_id'], snapshot_id=result['snapshot_id'], state='preparing',
                       retry_count=0, next_retry_at=False))
        return result
