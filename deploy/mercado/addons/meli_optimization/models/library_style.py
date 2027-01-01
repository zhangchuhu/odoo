"""Keep classification separate from the immutable gallery and its result hash."""
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..domain import canonical_hash, library_categories as styles
from .optimization import PREFIX


def enabled_companies(env):
    ids = env['ir.config_parameter'].sudo().get_param('meli_optimization.library_style_companies', '')
    return {int(i) for i in ids.split(',') if i.isdecimal() and len(i) <= 9}


def queued():
    return dict(source='queued', revision=0)


class LibraryStyle(models.Model):
    _inherit = PREFIX + 'library'

    style_review = fields.Json(readonly=True, copy=False)

    def _append(self, vals):
        companies = enabled_companies(self.env)

        def prepare(row):
            if row.get('company_id', self.env.company.id) not in companies:
                return row
            return dict(row, style_review=queued()) if (row.get('payload') or {}).get('images') else row
        return super()._append([prepare(row) for row in vals] if isinstance(vals, list) else prepare(vals))

    def _style_stamp(self):
        self.ensure_one()
        return canonical_hash([self.id, self.result_hash, self.gallery_state,
                               (self.payload or {}).get('images', []),
                               (self.style_review or {}).get('revision', 0)])

    def _apply_style_observation(self, stamp, observation):
        self.ensure_one()
        self._lock()
        if (self.collection_archived or self.case_id.collection_archived
                or self.company_id != self.env.company or self.case_id.company_id != self.company_id
                or self._style_stamp() != stamp):
            return False
        current = self.style_review or {}
        if current and current['source'] != 'queued':
            return False
        if observation is None:
            attempts = current.get('attempts', 0) + 1
            retry = fields.Datetime.now() + timedelta(minutes=min(360, 2 ** min(attempts, 9)))
            self._set({'style_review': dict(current or queued(), attempts=attempts, reason='retry',
                                            retry_at=fields.Datetime.to_string(retry))})
            return False
        result = styles.decide(self.payload.get('research_candidate') or {}, observation,
                               len(self.payload['images']))
        result.update(revision=current.get('revision', 0) + 1, at=fields.Datetime.to_string(fields.Datetime.now()))
        self._set({'style_review': result})
        return True


class LibraryStyleWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def workbench_library_set_style(self, library_id, stamp, category):
        self._authorize()
        if type(library_id) is not int or not isinstance(category, str) or category not in styles.CATEGORIES:
            raise ValidationError('请选择有效款式')
        entry = self.env[PREFIX + 'library'].search([
            ('company_id', '=', self.env.company.id), ('id', '=', library_id)])
        if not entry:
            raise AccessError('无法访问此图组')
        entry._authorize()
        entry._lock()
        if (entry.collection_archived or entry.case_id.collection_archived
                or entry.case_id.company_id != self.env.company or entry._style_stamp() != stamp):
            raise ValidationError('图组或款式已更新，请刷新后重新确认')
        previous = entry.style_review or {}
        change = dict(category=category, actor=self.env.uid, at=fields.Datetime.to_string(fields.Datetime.now()))
        review = dict(source='manual', revision=previous.get('revision', 0) + 1, category=category,
                      history=[*previous.get('history', []), change],
                      ai=previous if previous.get('source') == 'ai' else previous.get('ai'))
        entry._set({'style_review': review})
        return True
