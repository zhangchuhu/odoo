"""Version 1 pure JSON body contracts (not worker transport envelopes).

All bodies require schema_version='1'. Unknown fields and null metric values
are retained; validators return the supplied object without normalization.
All references are opaque nonempty strings; evidence IDs have no fixed prefix.
Evidence is a list of {id, source, observed_at}; source is a nonempty origin
reference, observed_at an ISO-8601 aware UTC timestamp. Every claim carries a
nonempty evidence_ids list resolving into that body's evidence catalog. This
checks referential integrity, not external truth or artifact existence.

Inputs (required fields, all nonempty strings except where stated):
 product.facts: product_snapshot_id
 research.keywords: facts_artifact_id, site_id
 research.bestseller: facts_artifact_id, keywords_artifact_id, site_id
 gallery.collect: reference_item_id, selected_variant (nonempty object)
 title.generate: facts_artifact_id, keywords_artifact_id, language
 image.generate: source_artifact_ids (nonempty unique string list),
                 target_artifact_id, generation_plan_id
 image.qc: image_artifact_id, generation_plan_id

Results require evidence plus these fields:
 product.facts: facts [{name, value (any JSON incl null), evidence_ids}],
                uncertainties (list of nonempty strings)
 research.keywords: status, keywords [{text, evidence_ids}]
 research.bestseller: status, candidates [{platform, item_id, url, raw_url,
   query, position (integer >=1 or null), is_ad (bool or null), sold_display
   (string or null), sold_lower_bound/sold_upper_bound/review_count
   (integer >=0 or null), rating (number >=0 or null), image_url
   (string or null), visual_category (string or null), observed_at,
   selection_reason, evidence_ids}]
 Both research results: status complete/partial/empty; complete requires at
 least one item; partial requires at least one item and reason; empty requires
 zero items and reason. reason is a nonempty string. No sales count is inferred
 from display text. Bounds must be ordered when both known.
 title.generate: candidates [{text, evidence_ids}], exactly ten texts unique
   after casefold/whitespace folding; no unverified platform length limit.
 gallery.collect: reference_item_id, selected_variant (nonempty object),
   observed_at, gallery_manifest_hash (64 hex), completeness_status
   (complete/partial), images [{image_id, order (integer >=0), role,
   artifact_id, source, evidence_ids, mime_type (image/*), width/height
   (positive integers), sha256 (64 hex)}]. IDs/orders are unique; images are
   nonempty; partial requires reason. Role/source are opaque nonempty strings.
 image.generate: request_id, image (same image shape as gallery images)
 image.qc: image_artifact_id, status (passed/failed/review), checks
   [{name, status (passed/failed/unknown), evidence_ids}]. Nonempty checks;
   passed requires every check passed; failed requires at least one failed;
   review requires at least one unknown. Check names are unique.
"""
import hashlib
import json
import math
import re
from datetime import datetime, timedelta

from . import garment_length


class DomainError(ValueError):
    """Stable machine-readable code and human-readable message."""
    def __init__(self, code, message):
        self.code = code
        self.message = message
        super().__init__(message)


def _require(condition, code, message):
    if not condition:
        raise DomainError(code, message)


def _json(value, seen=None):
    seen = set() if seen is None else seen
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) in (dict, list):
        _require(id(value) not in seen, 'invalid_json', 'Cyclic JSON value')
        seen.add(id(value))
        if type(value) is dict:
            _require(all(type(k) is str for k in value), 'invalid_json', 'JSON keys must be strings')
            children = value.values()
        else:
            children = value
        for child in children:
            _json(child, seen)
        seen.remove(id(value))
        return
    raise DomainError('invalid_json', 'Expected finite JSON-compatible values')


def canonical_hash(value):
    """SHA-256 of UTF-8 JSON with sorted keys, no spaces, preserved Unicode.

    Array order and JSON numeric representations are significant. Rejects NaN,
    infinity, non-string keys, cycles and Python-only container/scalar types.
    """
    _json(value)
    try:
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(',', ':'), allow_nan=False).encode('utf-8')
    except UnicodeEncodeError as exc:
        raise DomainError('invalid_json', 'JSON contains invalid Unicode') from exc
    return hashlib.sha256(encoded).hexdigest()


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _integer(value, minimum=0):
    return type(value) is int and value >= minimum


def _utc(value):
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() == timedelta(0)


def _timestamp(value):
    if not isinstance(value, str):
        return False
    try:
        return _utc(datetime.fromisoformat(value.replace('Z', '+00:00')))
    except ValueError:
        return False


def _body(value, code):
    _json(value)
    _require(isinstance(value, dict) and value.get('schema_version') == '1', code,
             'Expected object with schema_version=1')


def _strings(value, code):
    _require(isinstance(value, list) and bool(value) and all(_text(v) for v in value),
             code, 'Expected nonempty string list')
    _require(len(set(value)) == len(value), code, 'Duplicate references')


_INPUTS = {
    'product.facts': ('product_snapshot_id',),
    'research.keywords': ('facts_artifact_id', 'site_id'),
    'research.bestseller': ('facts_artifact_id', 'keywords_artifact_id', 'site_id'),
    'gallery.collect': ('reference_item_id', 'selected_variant'),
    'title.generate': ('facts_artifact_id', 'keywords_artifact_id', 'language'),
    'image.generate': ('source_artifact_ids', 'target_artifact_id', 'generation_plan_id'),
    'image.qc': ('image_artifact_id', 'generation_plan_id'),
}


def _task(task_type):
    _require(isinstance(task_type, str) and task_type in _INPUTS, 'unsupported_task', 'Unsupported task type')


def validate_input(task_type, payload):
    _task(task_type)
    _body(payload, 'invalid_input')
    for name in _INPUTS[task_type]:
        value = payload.get(name)
        if name == 'selected_variant':
            _require(isinstance(value, dict) and bool(value), 'invalid_input', 'selected_variant must identify a SKU')
        elif name == 'source_artifact_ids':
            _strings(value, 'invalid_input')
        else:
            _require(_text(value), 'invalid_input', 'Missing or invalid ' + name)
    return payload


def _evidence(result):
    _body(result, 'invalid_result')
    entries = result.get('evidence')
    _require(isinstance(entries, list), 'invalid_result', 'Evidence catalog required')
    ids = set()
    for entry in entries:
        _require(isinstance(entry, dict) and _text(entry.get('id')) and
                 _text(entry.get('source')) and _timestamp(entry.get('observed_at')),
                 'invalid_result', 'Invalid evidence metadata')
        _require(entry['id'] not in ids, 'invalid_result', 'Duplicate evidence ID')
        ids.add(entry['id'])
    return ids


def _refs(item, ids):
    _require(isinstance(item, dict), 'invalid_result', 'Expected claim object')
    refs = item.get('evidence_ids')
    _strings(refs, 'invalid_result')
    _require(all(ref in ids for ref in refs), 'invalid_result', 'Unresolved evidence reference')


def _items(value, label, nonempty=True):
    _require(isinstance(value, list) and (bool(value) or not nonempty) and
             all(isinstance(item, dict) for item in value), 'invalid_result', 'Invalid ' + label)
    return value


def validate_title_candidates(result):
    ids = _evidence(result)
    candidates = _items(result.get('candidates'), 'title candidates')
    _require(len(candidates) == 10, 'invalid_result', 'Exactly ten titles required')
    normalized = set()
    for item in candidates:
        _refs(item, ids)
        _require(_text(item.get('text')), 'invalid_result', 'Empty title')
        normalized.add(' '.join(item['text'].casefold().split()))
    _require(len(normalized) == 10, 'invalid_result', 'Titles must be unique')
    return result


def _research_status(result, items):
    status = result.get('status')
    _require(status in ('complete', 'partial', 'empty'), 'invalid_result', 'Explicit research status required')
    _require(bool(items) == (status != 'empty'), 'invalid_result', 'Research count contradicts status')
    if status != 'complete':
        _require(_text(result.get('reason')), 'invalid_result', 'Partial/empty reason required')


def card_v3_tier_valid(candidate, threshold, tier, *, allow_plus_hundred=False, platform='mercado-libre-mx', use_sales_lower_bound=False):
    if not isinstance(candidate,dict) or type(threshold) is not int or threshold<0 or tier not in ('threshold_met','supplemental') or platform not in ('mercado-libre-mx','shein-us'):
        return False
    sold=candidate.get('sold_lower_bound')
    text=candidate.get('sold_display')
    pattern=r'\s*(?:\+\s*100|100\s*\+)\s+sold\s*' if platform=='shein-us' else r'\s*\+\s*100\s+vendidos?\s*'
    plus=allow_plus_hundred and sold==100 and isinstance(text,str) and bool(re.fullmatch(pattern,text,re.IGNORECASE))
    effective=101 if plus and not use_sales_lower_bound else sold
    return (candidate.get('sales_tier')==tier and type(sold) is int and (sold>100 or plus)
            and (effective>=threshold if tier=='threshold_met' else effective<threshold))


def validate_research_candidates(result):
    ids = _evidence(result)
    candidates = _items(result.get('candidates'), 'research candidates', nonempty=False)
    _research_status(result, candidates)
    supplemental = _items(result.get('supplemental_candidates', []), 'supplemental candidates', nonempty=False)
    identities = set()
    for item in candidates + supplemental:
        _refs(item, ids)
        for field in ('platform', 'item_id', 'url', 'raw_url', 'query', 'selection_reason'):
            _require(_text(item.get(field)), 'invalid_result', 'Invalid ' + field)
        key = (item['platform'], item['item_id'])
        _require(key not in identities, 'invalid_result', 'Duplicate research item')
        identities.add(key)
        _require(_timestamp(item.get('observed_at')), 'invalid_result', 'Invalid observed_at')
        if 'observation_time_scope' in item:
            _require(item['observation_time_scope'] in ('detail', 'batch'), 'invalid_result', 'Invalid observation time scope')
        for field in ('sold_lower_bound', 'sold_upper_bound', 'review_count', 'position'):
            if field == 'review_count' and item['platform'] == 'mercado-libre-mx' and field not in item:
                continue
            _require(field in item and (item[field] is None or _integer(item[field], 1 if field == 'position' else 0)),
                     'invalid_result', 'Invalid ' + field)
        if 'ranking' in item:
            from .visual_ranking import valid_ranked_item
            from . import homepage_selection as hp
            if hp.enabled(item['ranking']):
                valid_ranked_item = hp.valid_ranked_item
            _require(valid_ranked_item(item),
                     'invalid_result','Invalid dress score')
        lower, upper = item['sold_lower_bound'], item['sold_upper_bound']
        _require(lower is None or upper is None or lower <= upper, 'invalid_result', 'Contradictory sold bounds')
        for field in ('sold_display', 'image_url', 'visual_category'):
            _require(field in item and (item[field] is None or _text(item[field])), 'invalid_result', 'Invalid ' + field)
        _require('is_ad' in item and (item['is_ad'] is None or type(item['is_ad']) is bool), 'invalid_result', 'Invalid ad flag')
        rating = item.get('rating')
        _require(('rating' in item or item['platform'] == 'shein-us') and (rating is None or (type(rating) in (int, float) and rating >= 0)), 'invalid_result', 'Invalid rating')
    return result


def _hash(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-fA-F]{64}', value) is not None


def _image(item, ids):
    _refs(item, ids)
    for field in ('image_id', 'role', 'artifact_id', 'source'):
        _require(_text(item.get(field)), 'invalid_result', 'Invalid image ' + field)
    _require(_integer(item.get('order')), 'invalid_result', 'Invalid image order')
    for field in ('width', 'height'):
        _require(_integer(item.get(field), 1), 'invalid_result', 'Invalid image dimensions')
    mime = item.get('mime_type')
    _require(_text(mime) and mime.startswith('image/') and len(mime) > 6, 'invalid_result', 'Invalid image MIME type')
    _require(_hash(item.get('sha256')), 'invalid_result', 'Invalid image digest')


def validate_gallery(result):
    ids = _evidence(result)
    _require(_text(result.get('reference_item_id')) and isinstance(result.get('selected_variant'), dict)
             and bool(result['selected_variant']), 'invalid_result', 'Gallery SKU identity required')
    _require(_timestamp(result.get('observed_at')) and _hash(result.get('gallery_manifest_hash')),
             'invalid_result', 'Invalid gallery timestamp/digest')
    _require(result.get('completeness_status') in ('complete', 'partial'), 'invalid_result', 'Invalid gallery completeness')
    if result['completeness_status'] == 'partial':
        _require(_text(result.get('reason')), 'invalid_result', 'Partial gallery reason required')
    images = _items(result.get('images'), 'gallery images')
    for item in images:
        _image(item, ids)
    for field in ('image_id', 'order'):
        _require(len({item[field] for item in images}) == len(images), 'invalid_result', 'Duplicate gallery ' + field)
    return result


def validate_internal_image_qc(result, *, allow_legacy=False):
    """Verify the host's pass marker refers to the exact result image."""
    image = result.get('image') if isinstance(result, dict) else None
    qc = result.get('visual_qc') if isinstance(result, dict) else None
    _require(isinstance(image, dict) and _hash(image.get('sha256')), 'invalid_result', 'Invalid generated image digest')
    if allow_legacy and isinstance(qc, dict) and 'status' not in qc:
        checks = qc.get('checks')
        names = {'garment_construction', 'color_material', 'garment_details', 'identity_pose',
                 'accessories', 'scene_lighting_framing', 'text_layout'}
        _require(isinstance(checks, list) and len(checks) == len(names)
                 and all(isinstance(c, dict) and c.get('status') == 'passed' for c in checks)
                 and {c.get('name') for c in checks} == names
                 and isinstance(qc.get('skill_report'), dict) and qc['skill_report'].get('decision') == 'accept'
                 and isinstance(qc.get('quality_binding'), dict)
                 and qc['quality_binding'].get('candidate_sha256') == image['sha256'],
                 'invalid_result', 'Legacy internal image QC missing or mismatched')
        return result
    _require(isinstance(qc, dict) and qc.get('status') in ('passed', 'manual_accepted') and isinstance(qc.get('report'), dict) and bool(qc['report'])
             and qc.get('candidate_sha256') == image['sha256']
             and (qc['status'] != 'manual_accepted' or _integer(qc.get('decision_event_id'), 1)),
             'invalid_result', 'Internal image QC missing or mismatched')
    return result


def validate_result(task_type, result):
    _task(task_type)
    if task_type == 'title.generate':
        return validate_title_candidates(result)
    if task_type == 'research.bestseller':
        return validate_research_candidates(result)
    if task_type == 'gallery.collect':
        return validate_gallery(result)
    ids = _evidence(result)
    if task_type == 'product.facts':
        for item in _items(result.get('facts'), 'facts'):
            _refs(item, ids)
            _require(_text(item.get('name')) and 'value' in item, 'invalid_result', 'Invalid fact')
        unknown = result.get('uncertainties')
        _require(isinstance(unknown, list) and all(_text(v) for v in unknown), 'invalid_result', 'Invalid uncertainties')
    elif task_type == 'research.keywords':
        items = _items(result.get('keywords'), 'keywords', nonempty=False)
        _research_status(result, items)
        for item in items:
            _refs(item, ids)
            _require(_text(item.get('text')), 'invalid_result', 'Invalid keyword')
    elif task_type == 'image.generate':
        _require(_text(result.get('request_id')), 'invalid_result', 'Request identity required')
        _image(result.get('image'), ids)
        validate_internal_image_qc(result)
    elif task_type == 'image.qc':
        _require(_text(result.get('image_artifact_id')), 'invalid_result', 'Image reference required')
        checks = _items(result.get('checks'), 'checks')
        for check in checks:
            _refs(check, ids)
            _require(_text(check.get('name')) and check.get('status') in ('passed', 'failed', 'unknown'), 'invalid_result', 'Invalid QC check')
        _require(len({check['name'] for check in checks}) == len(checks), 'invalid_result', 'Duplicate QC checks')
        statuses = [check['status'] for check in checks]
        status = result.get('status')
        _require((status == 'passed' and all(s == 'passed' for s in statuses)) or
                 (status == 'failed' and 'failed' in statuses) or
                 (status == 'review' and 'unknown' in statuses), 'invalid_result', 'QC outcome contradicts checks')
    return result


STYLING_USAGE = ('mode', 'version', 'look_digest', 'anchor_artifact_id', 'anchor_digest')
STYLING_CHECKS = {
    'footwear': ('shoes',), 'accessories': ('bag', 'jewelry'), 'hair_makeup': ('hair', 'makeup'),
    'identity_policy': ('model',), 'skin_lighting': ('model',), 'natural_pose': ('model',),
}
_STYLING_FAILURES = {
    'footwear': ('accessory_changed', 'look_conflict'),
    'accessories': ('accessory_changed', 'look_conflict'),
    'hair_makeup': ('accessory_changed', 'look_conflict'),
    'identity_policy': ('identity_changed',),
    'skin_lighting': ('look_conflict',),
    'natural_pose': ('pose_changed', 'anatomy_distortion'),
}


def _styling_binding(selection, styling):
    requested = selection.get('styling_mode')
    scope = selection.get('styling_context') or styling
    effective = styling.get('mode')
    reason = scope.get('switch_reason') if isinstance(scope, dict) else None
    reduced = (effective == 'strict' or (effective == 'coordinate' and requested == 'restyle')) and (
        reason == 'manual_' + effective or
        (selection.get('allow_fallback') is True and reason == 'fallback_' + effective))
    anchor = styling.get('anchor_artifact_id')
    _require(requested in ('coordinate', 'restyle')
             and (reduced or effective == requested or (
                 requested == 'coordinate' and selection.get('allow_restyle') is True
                 and styling.get('mode') == 'restyle'))
             and _integer(selection.get('styling_version')) and _integer(styling.get('version'))
             and selection['styling_version'] == styling['version'] == 1
             and _hash(styling.get('look_digest')) and all(k in styling for k in STYLING_USAGE)
             and ((anchor is None and styling['anchor_digest'] is None) or (
                 styling['mode'] == 'restyle' and _text(anchor) and re.fullmatch('[1-9][0-9]*', anchor)
                 and anchor not in selection['source_artifact_ids'] + selection['target_artifact_ids']
                 and anchor != selection['generation_plan_id'] and _hash(styling['anchor_digest'])
                 and styling['anchor_digest'] not in selection['target_digests'].values()
                 and all(styling['anchor_digest'] != r['digest'] for r in selection['source_manifest']))),
             'invalid_result', '搭配模式、版本或首张依据不符')


def validate_styling_context(selection, target, styling):
    """Check the server-issued scope before resolving any extra pixels."""
    if selection.get('styling_mode', 'strict') == 'strict':
        _require(styling is None, 'invalid_image_input', '严格复刻不接受搭配指令')
        return
    from .replica_styling import ATTRIBUTES, DISPLAY, FOCUS, FRAMING, LOOKS, SLOTS, VISIBILITY
    code = 'invalid_image_input'
    _require(isinstance(styling, dict) and styling.get('target_artifact_id') == target
             and _hash(styling.get('plan_digest')) and styling['plan_digest'] == selection.get('plan_digest')
             and isinstance(styling.get('look'), dict)
             and all(k in LOOKS and v in LOOKS[k] for k, v in styling['look'].items())
             and isinstance(styling.get('panels'), list) and styling['panels']
             and isinstance(styling.get('allowed'), list)
             and all(slot in SLOTS for slot in styling['allowed']), code, '构图搭配依据无效')
    _styling_binding(selection, styling)
    _require(styling['mode'] != 'strict' or (not styling['look'] and not styling['allowed']),
             code, '严格复刻不能修改造型')
    anchor = styling.get('anchor_target_id')
    replace = styling.get('model_policy') == 'replace'
    _require((replace and styling['mode'] == 'restyle' and anchor in selection['target_artifact_ids'])
             or (styling.get('model_policy') == 'keep' and anchor is None), code, '模特策略无效')
    seen, allowed = set(), set()
    for row in styling['panels']:
        _require(isinstance(row, dict) and _integer(row.get('panel')) and _integer(row.get('role'))
                 and row.get('display') in DISPLAY and row.get('framing') in FRAMING and row.get('focus') in FOCUS
                 and (row['display'] == 'person') == bool(row['role'])
                 and (row['panel'], row['role']) not in seen
                 and isinstance(row.get('allowed'), list) and isinstance(row.get('visibility'), dict)
                 and all(k in SLOTS and v in VISIBILITY for k, v in row['visibility'].items())
                 and isinstance(row.get('attributes'), dict)
                 and all(k in SLOTS and isinstance(attrs, list) and all(a in ATTRIBUTES[k] for a in attrs)
                         for k, attrs in row['attributes'].items()), code, '分格搭配依据无效')
        seen.add((row['panel'], row['role']))
        for slot in row['allowed']:
            person = row.get('display') == 'person'
            _require(slot in SLOTS and (person or (row.get('display') in ('hanger', 'flat')
                                                   and slot in ('shoes', 'bag')))
                     and row['focus'] == 'outfit' and row['framing'] != 'unknown'
                     and not (person and (row['framing'] == 'partial'
                              or (slot == 'shoes' and row['framing'] == 'half')
                              or (slot == 'makeup' and row['framing'] == 'back')))
                     and (slot != 'model' or replace)
                     and row['visibility'].get(slot) in ('visible', 'partial') and row['attributes'].get(slot),
                     code, '搭配超出可见区域或允许范围')
            allowed.add(slot)
    _require(allowed == set(styling['allowed'])
             and ('model' not in allowed or len(seen) == len({i for i, _ in seen}))
             and bool(styling['anchor_artifact_id']) == ('model' in allowed and target != anchor),
             code, '搭配授权与首张依赖不符')


def styling_defects(styling, checks):
    """Return hard violations only. Aesthetic uncertainty is reviewed separately."""
    panels = {}
    for row in styling['panels']:
        panels.setdefault(row['panel'], []).append(row)
    expected = {(i, name) for i in panels for name in STYLING_CHECKS}
    error = '搭配质检必须逐格检查可见部位并提供有效原因'
    _require(isinstance(checks, list) and len(checks) == len(expected), 'invalid_result', error)
    hard = []
    for row in checks:
        _require(isinstance(row, dict) and set(row) == {'name', 'panel', 'status', 'reason'}
                 and _integer(row['panel']) and _text(row['name'])
                 and (row['panel'], row['name']) in expected, 'invalid_result', error)
        i, name, status, reason = (row[k] for k in ('panel', 'name', 'status', 'reason'))
        expected.remove((i, name))
        visible = any(p['visibility'].get(slot) in ('visible', 'partial')
                      for p in panels[i] for slot in STYLING_CHECKS[name])
        _require((status == 'pass' and reason == 'ok')
                 or (status == 'unknown' and reason == 'uncertain')
                 or (status == 'not_visible' and reason == 'off_frame' and not visible)
                 or (status == 'fail' and reason in _STYLING_FAILURES[name]), 'invalid_result', error)
        if status == 'fail' and reason != 'look_conflict':
            hard.append(reason)
    return hard


def styling_hard_failure(report):
    """Block automatic acceptance, leaving the original findings for the operator."""
    for source in (report['skill_report'], report.get('comparison_report', {})):
        if any(defect not in (None, 'wrong_length')
               for defect in [source.get('primary_defect'), *source.get('critical_defects', [])]):
            return True
    for check in report['checks']:
        if check['status'] == 'failed' and not (
                check['name'] == 'garment_construction' and report.get('length_status') == 'failed'):
            return True
    return any(row['status'] == 'fail' and row['reason'] != 'look_conflict'
               for row in report['styling_checks'])


def valid_color_policy(selection):
    if 'color_policy' not in selection:
        return _text(selection.get('target_color'))  # Immutable plans predating reference-based color.
    return selection['color_policy'] in ('reference-v1', 'reference-v2') and selection.get('target_color') is None


def garment_color_sources(selection):
    """Frozen priority, independent of target angle, host ranking and source aliases."""
    if selection.get('anchor_artifact_id'):
        return [selection['anchor_artifact_id']]
    rows = selection['source_manifest']
    company = [r['artifact_id'] for r in rows if any(
        'garment_id' in origin for origin in r.get('origins', []))]
    return company or [r['artifact_id'] for r in rows]


def observed_garment_color(value):
    """Normalize a short visual label. Never trust an unrecognized/uncertain label as evidence."""
    if not isinstance(value, str) or len(value) > 64 or not value.isprintable():
        return None
    label = ' '.join(value.casefold().split())
    if (label in ('unknown', 'uncertain', 'unclear', 'none', 'n/a', 'null', '未知', '不确定', '无法确认')
            or not any(c.isalpha() for c in label)
            or any(not (c.isalpha() or c in ' -_/') for c in label)):
        return None
    return label


def validate_garment_usage(selection: dict, usage: dict, target_id: str) -> None:
    """Bind an ordered per-composition subset to a frozen plan and its local ID."""
    code = 'invalid_result'
    keys = {'generation_plan_id', 'target_artifact_id', 'selected_reference_ids', 'digests',
            'excluded', 'roles', 'target_color', 'anchor_artifact_id'}
    # Existing completed plans keep their original signed usage. Replaying an old
    # plan through the new worker adds visual evidence without changing the plan.
    if ((isinstance(selection, dict) and 'color_policy' in selection)
            or (isinstance(usage, dict) and 'color_evidence' in usage)):
        keys.add('color_evidence')
    if isinstance(selection, dict) and selection.get('styling_mode', 'strict') != 'strict':
        keys.add('styling')
    # Old immutable plans can still be reviewed with their original usage digest.
    if (isinstance(usage, dict) and 'length_lock' in usage) or (
            isinstance(selection, dict) and selection.get('length_policy') == 'source-v1'):
        keys.add('length_lock')
    _require(isinstance(selection, dict) and selection.get('selection_version') == 2
             and isinstance(usage, dict) and set(usage) == keys, code, '缺少实际用图记录')
    sources = selection.get('source_artifact_ids')
    _strings(sources, code)
    rows = selection.get('source_manifest')
    _require(isinstance(rows, list) and len(rows) == len(sources)
             and all(isinstance(row, dict) and row.get('artifact_id') == ref and row.get('order') == i
                     and _hash(row.get('digest')) for i, (ref, row) in enumerate(zip(sources, rows))),
             code, '服装候选图清单无效')
    manifest = {row['artifact_id']: row['digest'] for row in rows}
    selected = usage['selected_reference_ids']
    _strings(selected, code)
    anchor = usage['anchor_artifact_id']
    # Historical reports with no designated image used unanimous color evidence.
    automatic = selection.get('anchor_artifact_id') is None and anchor is not None
    if automatic:
        _require('color_evidence' in usage and anchor in garment_color_sources(selection),
                 code, '自动取色图不属于本次服装参考图')
    else:
        _require(anchor == selection.get('anchor_artifact_id') and
                 (anchor is not None or selection.get('color_policy') != 'reference-v2'),
                 code, '实际取色图与指定的同色依据不符')
    _require(_text(selection.get('generation_plan_id')) and usage['generation_plan_id'] == selection['generation_plan_id']
             and isinstance(selection.get('target_artifact_ids'), list)
             and target_id in selection['target_artifact_ids'] and usage['target_artifact_id'] == target_id
             and valid_color_policy(selection)
             and (anchor is None or anchor in selected)
             and len(selected) <= 9 and set(selected) <= set(sources)
             and usage['digests'] == {ref: manifest[ref] for ref in selected}
             and len(set(usage['digests'].values())) == len(selected), code, '实际用图、构图或目标颜色与计划不符')
    if 'styling' in usage:
        style = usage['styling']
        _require(isinstance(style, dict) and set(style) == set(STYLING_USAGE), code, '缺少搭配用图记录')
        _styling_binding(selection, style)
        scope = selection.get('styling_context')
        validate_styling_context(selection, target_id, scope)
        _require(all(style[k] == scope[k] for k in STYLING_USAGE), code, '搭配用图记录已变化')
        _require(len(selected) + bool(style['anchor_artifact_id']) <= 4, code, '搭配参考图数量超限')
    if 'length_lock' in usage:
        _require(garment_length.valid_lock(usage['length_lock'], selected), code, '服装长度依据必须来自实际选中的原图')
    excluded, roles = usage['excluded'], usage['roles']
    _require(isinstance(excluded, dict) and set(excluded) == set(sources) - set(selected)
             and all(_text(reason) for reason in excluded.values())
             and isinstance(roles, dict) and set(roles) == set(selected)
             and all(role == 'color_anchor' if ref == anchor else
                     role == 'same_color' or (anchor is not None and role == 'structure_only')
                     for ref, role in roles.items()), code, '参考图用途或排除原因不完整')
    color = usage['target_color']
    if 'color_evidence' in usage:
        evidence = usage['color_evidence']
        _require(isinstance(evidence, dict) and set(evidence) == set(selected)
                 and color and observed_garment_color(color) == color
                 and all((value == 'unknown' or (value and observed_garment_color(value) == value))
                         and (value == color if roles[ref] != 'structure_only' else value != color)
                         for ref, value in evidence.items()), code, '目标色与实际同色依据不符')
        if automatic:
            candidates = garment_color_sources(selection)
            _require(all(evidence.get(ref) == 'unknown' or excluded.get(ref) in ('size_chart', 'unusable', 'color_unknown')
                         for ref in candidates[:candidates.index(anchor)]),
                     code, '未按参考图顺序选择第一张可辨色的服装图')
    else:
        _require(color == selection['target_color'], code, '历史用图颜色与原计划不符')


def validate_garment_report(selection, report, target, candidate, digest, request_id, status):
    """Recompute the generation input binding without relying on host-local file names."""
    code = 'invalid_result'
    _require(isinstance(report, dict), code, '缺少质检证据')
    usage = report.get('usage')
    validate_garment_usage(selection, usage, target)
    binding = report.get('quality_binding')
    views = report.get('viewed_digests')
    expected = [target, *usage['selected_reference_ids'], candidate]
    viewed = {selection['target_digests'][target], *usage['digests'].values(), digest}
    if 'styling' in usage:
        scope = selection.get('styling_context')
        styling_defects(scope, report.get('styling_checks'))
        if scope['anchor_artifact_id']:
            _require(candidate != scope['anchor_artifact_id'], code, '候选图与造型首张重复')
            expected.insert(-1, scope['anchor_artifact_id'])
            viewed.add(scope['anchor_digest'])
    else:
        _require('styling_checks' not in report, code, '严格复刻不接受搭配质检')
    _require(isinstance(binding, dict) and _text(request_id) and binding.get('request_id') == request_id
             and binding.get('candidate_sha256') == digest and _hash(binding.get('plan_digest'))
             and binding.get('input_digest') == canonical_hash(dict(usage=usage, plan_digest=selection['plan_digest']))
             and report.get('review_image_ids') == expected and isinstance(views, dict)
             and all(_hash(value) for value in views.values())
             and set(views.values()) == viewed,
             code, '质检证据与实际输入或候选图不符')
    names = {'garment_construction', 'color_material', 'garment_details', 'identity_pose',
             'accessories', 'scene_lighting_framing', 'text_layout'}
    checks, skill = report.get('checks'), report.get('skill_report')
    _require(isinstance(checks, list) and len(checks) == len(names)
             and all(isinstance(c, dict) and _text(c.get('name')) and c['name'] in names
                     and c.get('status') in ('passed', 'failed', 'unknown')
                     and (c.get('evidence') or c.get('evidence_ids')) for c in checks)
             and {c['name'] for c in checks} == names and isinstance(skill, dict)
             and isinstance(skill.get('critical_defects'), list), code, '质检项不完整')
    color = next(c for c in checks if c['name'] == 'color_material')
    observed = color.get('observed_color')
    comparison = report.get('comparison_report', {})
    _require(isinstance(comparison, dict) and (not comparison or (
        comparison.get('candidate') == skill.get('candidate')
        and isinstance(comparison.get('critical_defects'), list))), code, '优选报告与质检候选不符')
    if 'styling' in usage and status == 'passed':
        _require(not styling_hard_failure(report), code, '自动质检发现差异，请由运营人员复核')
    if 'length_lock' in usage:
        length = garment_length.assess(usage['length_lock'], report)
        construction = next(c for c in checks if c['name'] == 'garment_construction')
        _require(report.get('length_status') == length and (
            length == 'passed' or (status != 'passed'
                                   and construction['status'] != 'passed')),
            code, '服装长度与原图不符或未核实，请核对每件衣服的下摆和裤脚')
    wrong = (comparison.get('primary_defect') == 'wrong_color'
             or 'wrong_color' in comparison.get('critical_defects', [])
             or observed not in (None, '', 'unknown', usage['target_color'])
             or 'wrong_color' in skill['critical_defects'] or skill.get('primary_defect') == 'wrong_color')
    # A manual acceptance retains the failed color check. Odoo also verifies
    # the operator's decision event against the exact image and report.
    _require((not wrong or (color['status'] == 'failed' and 'wrong_color' in skill['critical_defects']
                            and status != 'passed'))
             and (color['status'] != 'passed' or observed == usage['target_color']),
             code, '服装颜色与目标颜色不符或未核实')
    if status == 'passed':
        scores = skill.get('scores')
        thresholds = dict(garment_construction=90, color_material=88, garment_details=88, target_preservation=90)
        _require(all(c['status'] == 'passed' for c in checks) and skill.get('decision') == 'accept'
                 and not skill['critical_defects'] and skill.get('primary_defect') is None
                 and type(skill.get('confidence')) in (float, int) and .85 <= skill['confidence'] <= 1
                 and isinstance(scores, dict) and all(_integer(scores.get(k), v) and scores[k] <= 100
                                                      for k, v in thresholds.items()),
                 code, '服装质检未通过')
        if scores.get('text_layout') is not None:
            _require(_integer(scores['text_layout'], 95) and scores['text_layout'] <= 100
                     and all(skill.get(key) is True for key in ('exact_text', 'instances_exact',
                                                                'panel_count_exact', 'panel_layout_exact'))
                     and skill.get('added_text') == [] and skill.get('missing_text') == [],
                     code, '图文排版质检未通过')
