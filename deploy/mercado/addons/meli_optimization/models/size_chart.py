"""Render a source chart in its original slot, with preview for manual corrections."""
import base64
import hashlib
from datetime import datetime, timezone
from io import BytesIO

from PIL import Image
from odoo import api, models
from odoo.exceptions import ValidationError
from odoo.tools import file_path

from ..domain import canonical_hash, validate_result
from ..domain.size_chart import chart_source_ids, is_size_chart, render_chart, verify_columns, verify_input
from .optimization import PREFIX


class SizeChartWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def workbench_size_chart(self, case_id, task_id, values, confirmed_digest=None):
        """Produce a preview, then save only the matching, explicitly reviewed rendering."""
        case = self._wb_case(case_id, True)
        case._lock()
        snapshot = self._wb_snapshot(case)
        task = self.env[PREFIX + 'task'].browse(task_id).exists()
        status = (task.status_detail or {}) if task else {}
        evidence = status.get('evidence') or {}
        chart = status.get('code') == 'size_chart_review_required' or (
            status.get('code') == 'reference_insufficient'
            and is_size_chart(row.get('replacement') for row in evidence.get('texts', []) if isinstance(row, dict)))
        if (not task or task.case_id != case or task.company_id != case.company_id or task.snapshot_id != snapshot
                or task.task_type != 'image.generate' or task.state != 'skipped' or not chart):
            raise ValidationError('请选择当前快照中等待补做的尺码表任务')
        return case._render_size_chart(task, values, evidence, confirmed_digest=confirmed_digest)

    def _render_size_chart(self, task, values, evidence, *, automatic=False, confirmed_digest=None):
        # Both callers hold the case lock. Only the fenced worker submission can
        # complete an existing running task, using its own validated evidence.
        case = self
        case.ensure_one()
        snapshot = case._wb_snapshot(case)
        if (task.case_id != case or task.company_id != case.company_id or task.snapshot_id != snapshot
                or task.task_type != 'image.generate' or task.state != ('running' if automatic else 'skipped')):
            raise ValidationError('当前任务或商品快照已变化')
        payload = task.payload
        slot = payload['target_artifact_id']
        artifacts = self.env[PREFIX + 'artifact'].with_context({}, allowed_company_ids=[case.company_id.id])
        plan = artifacts.browse(int(payload['generation_plan_id'])).exists()
        p = plan.payload if plan else {}
        if (not plan or plan.case_id != case or plan.company_id != case.company_id or plan.digest != canonical_hash(p)
                or p.get('operation') != 'garment_swap' or p.get('snapshot_id') != snapshot.id or p.get('case_id') != case.id
                or slot not in p.get('target_artifact_ids', []) or p.get('source_artifact_ids') != payload['source_artifact_ids']):
            raise ValidationError('原生成计划或快照已失效')
        try:
            verify_input(values, payload['source_artifact_ids'])
            if (values['reference_id'] in p['target_artifact_ids']
                    or values['reference_id'] not in chart_source_ids(p, payload['source_artifact_ids'])):
                raise ValueError('只能使用本次选中的原商品图片作为尺码依据')
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        def read_image(ref):
            artifact = artifacts.browse(int(ref)).exists()
            if not artifact or artifact.case_id != case or artifact.company_id != case.company_id or not artifact.data:
                raise ValidationError('参考图归属无效')
            raw = base64.b64decode(artifact.data, validate=True)
            if hashlib.sha256(raw).hexdigest() != artifact.digest or evidence.get('artifact_digests', {}).get(ref) != artifact.digest:
                raise ValidationError('参考图摘要已变化')
            return artifact, raw

        read_image(slot)
        source, _ = read_image(values['reference_id'])
        model = None
        try:
            report = verify_columns(values['sizes'], values['measurements'])
            font = file_path('web/static/fonts/lato/Lato-Reg-webfont.ttf')
            if values['model_id'] and not automatic:
                model, model_raw = read_image(values['model_id'])
                with Image.open(BytesIO(model_raw)) as image:
                    output = render_chart(report, image, unit=values['unit'], font_path=font)
            else:
                output = render_chart(report, unit=values['unit'], font_path=font)
        except (OSError, ValueError) as exc:
            raise ValidationError(str(exc)) from exc
        digest = hashlib.sha256(output).hexdigest()
        report.update(reference_id=source.id, reference_sha256=source.digest,
                      model_id=model.id if model else None, model_sha256=model.digest if model else None,
                      unit=values['unit'], renderer='size-chart-v1', mode='automatic' if automatic else 'manual')
        review_digest = canonical_hash({'task': task.id, 'report': report, 'image_sha256': digest})
        if not automatic and confirmed_digest is None:
            return {'preview': base64.b64encode(output).decode(), 'review_digest': review_digest, 'report': report}
        if not automatic and confirmed_digest != review_digest:
            raise ValidationError('确认内容已变化，请重新核对预览')
        siblings = self.env[PREFIX + 'task'].search([
            ('case_id', '=', case.id), ('snapshot_id', '=', snapshot.id), ('task_type', '=', 'image.generate')])
        for item in siblings:
            if item == task or item.payload.get('generation_plan_id') != payload['generation_plan_id'] or item.payload.get('target_artifact_id') != slot:
                continue
            existing = (item.result or {}).get('visual_qc', {}).get('report', {})
            if existing.get('size_chart_review_digest') == review_digest and item.state == 'succeeded':
                return {'task_id': item.id, 'artifact_id': int(item.result['image']['artifact_id'])}
            if item.state in ('queued', 'running', 'waiting', 'succeeded'):
                raise ValidationError('该位置已有有效图片或补做任务')
        replacement = task if automatic else case._create_image_tasks(snapshot, [payload])
        artifact = artifacts.create({'case_id': case.id, 'data': base64.b64encode(output),
                                     'digest': digest, 'mime_type': 'image/png'})
        request_id = 'size-chart-' + review_digest
        image = {'image_id': request_id, 'order': 0, 'role': 'size_chart',
                 'artifact_id': str(artifact.id), 'sha256': digest, 'mime_type': 'image/png',
                 'source': str(source.id), 'width': 1200, 'height': 1200, 'evidence_ids': ['chart']}
        report.update(size_chart_review_digest=review_digest, original_task_id=task.id)
        result = {'schema_version': '1', 'request_id': request_id, 'image': image,
                  'evidence': [{'id': 'chart', 'source': str(source.id),
                                'observed_at': datetime.now(timezone.utc).isoformat()}],
                  'visual_qc': {'status': 'passed', 'candidate_sha256': digest, 'report': report}}
        validate_result('image.generate', result)
        if automatic:
            task._transition('succeeded')
            task._set({'result': result, 'status_detail': None})
        else:
            replacement._set({'state': 'succeeded', 'result': result})
        receipt = {'task_id': replacement.id, 'artifact_id': artifact.id}
        self.env[PREFIX + 'event']._append({
            'task_id': replacement.id, 'company_id': case.company_id.id, 'worker_uid': self.env.uid,
            'submission_key': request_id, 'digest': canonical_hash(report), 'kind': 'size_chart_review',
            'payload': report, 'receipt': receipt})
        if not automatic and p.get('styling_mode', 'strict') != 'strict':
            # A later chart replacement has its own signed review. Add it to the
            # frozen candidates without sending a size chart to the stylist.
            job = case._styling_job(plan)
            job._lock()
            if job.candidates is not None and job.state in ('checking', 'comparing', 'reviewed', 'needs_review'):
                row = dict(id=str(artifact.id), digest=digest, target=slot, task_id=replacement.id,
                           chart=True, warnings=[])
                job._set(dict(candidates=[*(job.candidates or []), row], accepted=None,
                              review_revision=job.review_revision + 1))
        return receipt
