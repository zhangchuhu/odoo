"""Advance one approved image publication checkpoint under the approver's identity."""
from datetime import timedelta
from functools import cache

from odoo import fields, models
from odoo.addons.meli_platform_adapter.transport import BffError
from odoo.exceptions import AccessError, ValidationError

from ..domain.image_batch_plan import plan_global_batches
from ..domain.image_publish import collect_preflight
from ..domain.patrol_target import verified_targets
from ..domain.variant_groups import bind_site_variations
from .image_publish import _PATROL_PUBLISH, _PATROL_RECOVERY, PatrolPublishPaused
from .optimization import PREFIX, bounded
from .patrol_policy import _identity


def _gallery(target):
    return dict(root=target['picture_ids'], variants={v['id']: v['picture_ids'] for v in target.get('variants', [])})


def _structure(target):
    # Keep all platform metadata except CDN links, image lists and local selection/planning fields.
    result = {k: v for k, v in target.items() if k not in (
        'picture_ids', 'pictures', 'allowed_variant_ids', 'selected_variant_id',
        'selected_group_variant_ids', 'batch_steps', 'picture_limit_policy')}
    for key in ('variants', 'picture_groups'):
        result[key] = [{k: v for k, v in row.items() if k != 'picture_ids'} for row in target.get(key, [])]
    return result


def _checkpoint(line, state, code, *, delay=0, verified_at=None):
    values = dict(state=state, reasons=[code] if delay or state in ('needs_review', 'unknown', 'failed') else [],
                  next_retry_at=fields.Datetime.now() + timedelta(seconds=delay) if delay else False)
    if state == 'published':
        values.update(last_verified_at=verified_at)
    line._set(values)
    return dict(state=state, publication_id=line.publication_id.id, code=code)


class PatrolPublish(models.Model):
    _inherit = PREFIX + 'case'

    def _patrol_scope_matches(self, approved: dict, live: dict, verified: list[dict]) -> bool:
        """Replay only contiguous, read-back-confirmed changes to other whole groups."""
        try:
            if (approved['model'] != 'traditional' or len(approved['affected_sites']) != 1
                    or _structure(approved) != _structure(live)
                    or any(approved.get(k) != live.get(k) for k in (
                        'selected_variant_id', 'selected_group_variant_ids', 'allowed_variant_ids'))):
                return False
            expected = _gallery(approved)
            for evidence in verified:
                target, progress = evidence['target'], evidence['progress']
                batch = progress['batch']
                selected = target['selected_group_variant_ids']
                if (progress['phase'] != 'published' or batch['phase'] != 'published'
                        or batch['index'] != len(batch['plan']) or _structure(target) != _structure(approved)
                        or set(selected).intersection(approved['selected_group_variant_ids'])
                        or not any(g['variant_ids'] == selected for g in target['picture_groups'])
                        or batch['initial'] != _gallery(target)):
                    return False
                final = plan_global_batches(target['picture_ids'], target['variants'], selected,
                                            progress['uploaded'], min(50, target['picture_limit']),
                                            target['variant_picture_limit'],
                                            enforce_root_limit=target.get('picture_limit_policy') != 'variant_only_v1')[-1]
                if final != batch['plan'][-1]:
                    return False
                after = {key: final[key] for key in ('root', 'variants')}
                # Timestamps have second precision. Approval can already include
                # the last publication verified in that same second.
                if expected != batch['initial'] and expected != after:
                    return False
                expected = after
            return expected == _gallery(live)
        except (KeyError, IndexError, TypeError, ValueError):
            return False

    def _patrol_verified_siblings(self, line):
        rows = self.env[PREFIX + 'image.publication'].sudo().search([
            ('company_id', '=', line.company_id.id), ('case_id.shop_id', '=', line.shop_id.id),
            ('case_id.variant_item_id', '=', line.item_id), ('state', '=', 'published'),
            ('write_date', '>=', line.approved_at)], order='id')
        for row in rows:
            progress = row.progress or {}
            when = progress.get('reconciled_at') or progress.get('last_completed_at')
            if (when and fields.Datetime.to_datetime(when) >= line.approved_at
                    and row.preview.get('seller_id') == line.run_id.seller_id
                    and row.preview.get('shop_id') == line.shop_id.id):
                yield dict(target=row.preview['target'], progress=progress)

    def _patrol_authorize_publish(self, line):
        """Also called in the independent, fresh transaction which commits the dispatch marker."""
        if (line.approved_by.id != self.env.uid or self.env.companies.ids != [line.company_id.id]
                or self.env.context.get('meli_store_selection') != line.shop_id.id
                or line.state not in ('approved', 'publishing')):
            raise AccessError('巡检审批人或店铺范围不匹配')
        self._patrol_review_line(line.id, writer=True)
        usage = self._patrol_current_usage(line)
        self._patrol_check_attempt(line, usage)
        receipt = usage.decision or {}
        proposal = line.proposal_id.with_env(self.env)
        confirmation = line.confirmation_id.with_env(self.env)
        manifest = line.manifest or {}
        case = self._wb_case(line.case_id.id, True)
        if (not proposal or not confirmation or not line.approved_at or receipt.get('action') != 'approve'
                or receipt.get('actor_id') != self.env.uid or receipt.get('proposal_id') != proposal.id
                or receipt.get('proposal_digest') != proposal.digest or proposal.digest != bounded(proposal.payload)
                or proposal.case_id != case or confirmation.proposal_id != proposal or not confirmation.is_valid()
                or usage.confirmation_id != confirmation or not manifest or receipt.get('manifest') != manifest
                or line.manifest_revision != manifest['revision'] or case.collection or case.collection_archived
                or case.variant_identity != line.variant_identity or case.variant_members != line.members
                or self._patrol_manifest(line, usage, manifest['scope'], line.manifest_revision, editing=True) != manifest):
            raise ValidationError('审批清单、确认凭证或快照已变化')
        if ([(str(i['artifact_id']), i['sha256']) for i in proposal.payload['desired_value']]
                != [(s['artifact_id'], s['digest']) for s in manifest['slots']]):
            raise ValidationError('发布图序与批准清单不一致')
        row = line.publication_id
        if row and (row.case_id != case or row.proposal_id != proposal or row.actor_id.id != self.env.uid
                    or row.preview['seller_id'] != line.run_id.seller_id
                    or row.preview['target']['parent_id'] != line.parent_id
                    or row.preview['target']['item_id'] != line.item_id
                    or (line.members and row.progress.get('target') != row.preview['target'])
                    or row.preview['proposal_digest'] != proposal.digest or row.preview['shop_id'] != line.shop_id.id
                    or row.preview['snapshot_id'] != manifest.get('publication_snapshot_id', line.snapshot_id.id)
                    or row.preview.get('image_indices') is not None
                    or row.preview['desired_value'] != proposal.payload['desired_value']):
            raise ValidationError('发布单与批准清单不一致')
        case._validate_image_plan_proposal(proposal.payload)

    def _patrol_bind_site_groups(self, target, item):
        if target.get('picture_groups'):
            # Bind by exact ordered picture IDs. The scope comparison also needs
            # to catch a site SKU replacement that leaves the same group count.
            target['picture_groups'] = bind_site_variations(target['picture_groups'], item.get('variations'))
            for group in target['picture_groups']:
                group.pop('stock', None)

    def _patrol_current_gallery(self, line, row, shop):
        # All publication paths, including a manual recheck, require every
        # seller, site binding and group to match before comparing picture IDs.
        @cache
        def get(path):
            return self._image_publish_read(shop, path)

        target = row.preview['target']
        live = collect_preflight(get, line.item_id, shop.site, shop.seller_id, shop.marketplace_seller_id,
                                 shop.logistic_type, line.members[0] if line.members else None)
        item = get('/marketplace/items/' + line.item_id)
        evidence = self.env.context.get('_patrol_evidence')
        if self.env.context.get('_patrol_recovery') is _PATROL_RECOVERY and evidence is not None:
            # Persist the actual returned order even if SKU verification fails.
            evidence.update(readback=_gallery(live))
        self._patrol_bind_site_groups(live, item)
        if (_structure(target) != _structure(live)
                or sorted(live.get('selected_group_variant_ids', [])) != line.members):
            raise ValidationError('平台图片、类别或影响范围已变化')
        info = dict(_identity(shop), company_id=shop.company_id.id, shop_id=shop.id, account_type=shop.account_type)
        groups = verified_targets(info, item, get('/marketplace/items/' + live['parent_id']), live)
        approved = line.decision['target']
        matches = [g['target'] for g in groups if g['target']['variant_key'] == line.variant_key]
        if (any(g['reason'] for g in groups) or len(matches) != 1
                or any(matches[0].get(k) != v for k, v in approved.items() if k not in ('picture_ids', 'thumbnail'))):
            raise ValidationError('在售状态或站点规格已变化')
        return _gallery(live)

    def _patrol_dispatch_scope(self, line, row, shop, *, readback=False, initial=False):
        # Partial updates intentionally diverge from the archived images. Compare
        # with the last verified step before dispatch and the planned step after it.
        current = self._patrol_current_gallery(line, row, shop)
        target = row.preview['target']
        progress = row.progress
        expected = _gallery(target)
        batch = progress.get('batch')
        # On closure the original gallery must match, including every sibling.
        if not initial and batch and (readback or batch['index']):
            step = batch['plan'][batch['index'] if readback else batch['index'] - 1]
            expected = {key: step[key] for key in ('root', 'variants')}
        elif not initial and not line.members:
            if readback and progress.get('operation') == 'update':
                expected['root'] = progress['uploaded']
            else:
                expected['root'] = expected['root'] + progress['linked']
                if readback:
                    expected['root'].append(progress['uploaded'][progress['index']])
        if current != expected:
            raise ValidationError('平台图片已变化')
        return current if line.members else current['root']

    def _patrol_publish_start(self, line):
        if self._image_publish_parent_busy(line.run_id.seller_id, line.parent_id):
            return _checkpoint(line, 'approved', 'parent_busy', delay=30)
        live = self._patrol_scope(line)
        if not self._patrol_scope_matches(line.manifest['scope'], live, self._patrol_verified_siblings(line)):
            raise ValidationError('根图库或其他规格发生未核验的变化')
        proposal = line.proposal_id
        args = (line.case_id.id, proposal.id, proposal.digest)
        variant = line.members[0] if line.members else None
        preview = self.workbench_image_publish_preview(*args, variant)
        target = {k: v for k, v in preview['target'].items() if k not in ('batch_steps', 'picture_limit_policy')}
        if target != live or not preview['execution_available']:
            raise ValidationError('预览范围已变化或容量不足')
        started = self.workbench_image_publish_start(*args, preview['digest'], variant, bool(line.members))
        line._set(dict(publication_id=started['id']))
        return _checkpoint(line, 'publishing', 'started')

    def _patrol_publish_result(self, line, result):
        progress = result.get('progress') or line.publication_id.progress or {}
        if result['state'] == 'published':
            return _checkpoint(line, 'published', 'verified',
                               verified_at=progress.get('reconciled_at') or progress['last_completed_at'])
        if result['state'] == 'failed':
            return _checkpoint(line, 'failed', progress.get('code') or 'platform_write_rejected')
        if result['state'] == 'reconciliation_required' or progress.get('dispatched'):
            return _checkpoint(line, 'unknown', progress.get('code') or 'dispatch_in_progress')
        return _checkpoint(line, 'publishing', 'step_complete')

    def _patrol_publish_step(self, line) -> dict:
        line.ensure_one()
        row = line.publication_id
        if row and (row.state in ('published', 'failed', 'reconciliation_required') or row.progress.get('dispatched')):
            return self._patrol_reconcile(line)
        if not self._store_feature('patrol_publish_enabled'):
            return _checkpoint(line, line.state, 'publish_disabled', delay=60)
        ui = self.with_context(_patrol_publish=_PATROL_PUBLISH, _patrol_token=line.lease_id)
        try:
            with self.env.cr.savepoint():
                ui._patrol_authorize_publish(line)
                if not row:
                    return ui._patrol_publish_start(line)
                if row.progress['phase'] == 'ready':
                    ui.workbench_image_publish_reserve(line.case_id.id, row.id)
                    return _checkpoint(line, 'publishing', 'reserved')
                result = ui.workbench_image_publish_dispatch(line.case_id.id, row.id, row.progress['nonce'])
                return ui._patrol_publish_result(line, result)
        except (OSError, BffError):
            return _checkpoint(line, line.state, 'platform_unavailable', delay=60)
        except PatrolPublishPaused:
            return _checkpoint(line, line.state, 'publish_disabled', delay=60)
        except AccessError:
            line._set(dict(recovery_hold=True))
            return _checkpoint(line, 'unknown', 'authorization_or_identity', delay=300)
        except (ValidationError, ValueError) as exc:
            if 'COS' in str(exc) or 'HTTP 429' in str(exc) or 'HTTP 5' in str(exc):
                return _checkpoint(line, line.state, 'platform_unavailable', delay=60)
            return _checkpoint(line, 'unknown' if row else 'needs_review', 'publication_check_required')
