"""Pure structured visual-QC validation, acceptance, and selection policy."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Sequence


class VisionQCError(ValueError):
    """Raised when a visual-QC report does not match the fixed schema."""


class DefectCode(str, Enum):
    WRONG_COLLAR = "wrong_collar"
    OPEN_FRONT = "open_front"
    MISSING_SLEEVE = "missing_sleeve"
    WRONG_SKIRT_SHAPE = "wrong_skirt_shape"
    WRONG_LENGTH = "wrong_length"
    WRONG_COLOR = "wrong_color"
    ORIGINAL_CLOTHING_REMAINS = "original_clothing_remains"
    IDENTITY_CHANGED = "identity_changed"
    POSE_CHANGED = "pose_changed"
    ACCESSORY_CHANGED = "accessory_changed"
    BACKGROUND_CHANGED = "background_changed"
    BAD_OCCLUSION = "bad_occlusion"
    ANATOMY_DISTORTION = "anatomy_distortion"
    SECONDARY_GARMENT_DETAILS_CHANGED = "secondary_garment_details_changed"
    MISSING_INFOGRAPHIC_INSTANCE = "missing_infographic_instance"
    TEXT_CHANGED = "text_changed"
    LAYOUT_CHANGED = "layout_changed"


@dataclass(frozen=True)
class Scores:
    garment_construction: int
    color_material: int
    garment_details: int
    target_preservation: int
    text_layout: int | None


@dataclass(frozen=True)
class QCReport:
    candidate: str
    scores: Scores
    critical_defects: tuple[DefectCode, ...]
    primary_defect: DefectCode | None
    confidence: float
    decision: str
    exact_text: bool | None = None
    added_text: tuple[str, ...] | None = None
    missing_text: tuple[str, ...] | None = None
    instances_exact: bool | None = None
    panel_count_exact: bool | None = None
    panel_layout_exact: bool | None = None


@dataclass(frozen=True)
class ComparativeReport:
    reports: tuple[QCReport, ...]
    ranking: tuple[str, ...]
    selected_alias: str


def parse_comparative_report(
        raw: str, *, aliases: tuple[str, ...], infographic: bool,
) -> ComparativeReport:
    """Parse and locally verify one third-attempt comparative response."""
    try:
        payload = json.loads(raw, object_pairs_hook=_object_without_duplicate_keys)
    except (TypeError, ValueError) as exc:
        raise VisionQCError("comparative report must be strict JSON") from exc
    value = _require_exact_fields(
        payload, frozenset({"schema_version", "candidates", "ranking", "selected_alias"}),
        "comparative report",
    )
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise VisionQCError("unsupported comparative schema version")
    if not isinstance(value["candidates"], list):
        raise VisionQCError("comparative candidates must be an array")
    reports = tuple(parse_report(
        json.dumps(item, ensure_ascii=False), infographic=infographic,
    ) for item in value["candidates"])
    returned = tuple(report.candidate for report in reports)
    if set(returned) != set(aliases) or len(returned) != len(aliases):
        raise VisionQCError("comparative candidate alias set changed")
    ranking = value["ranking"]
    if (not isinstance(ranking, list) or tuple(ranking) != tuple(dict.fromkeys(ranking))
            or set(ranking) != set(aliases)):
        raise VisionQCError("comparative ranking alias set changed")
    try:
        attempts = {alias: int(alias.removeprefix("candidate_")) for alias in aliases}
    except ValueError as exc:
        raise VisionQCError("comparative aliases must encode attempt order") from exc
    if any(alias != f"candidate_{attempt}" or not 1 <= attempt <= 3
           for alias, attempt in attempts.items()):
        raise VisionQCError("comparative aliases must encode attempt order")
    remaining = list(reports)
    local: list[str] = []
    while remaining:
        chosen = select_best(remaining, attempts)
        local.append(chosen.candidate)
        remaining.remove(chosen)
    if tuple(ranking) != tuple(local) or value["selected_alias"] != local[0]:
        raise VisionQCError("comparative claimed order conflicts with local ranking")
    return ComparativeReport(reports, tuple(ranking), local[0])


_REPORT_FIELDS = frozenset({
    "schema_version", "candidate", "scores", "critical_defects",
    "primary_defect", "evidence", "confidence", "decision",
    "exact_text", "added_text", "missing_text", "instances_exact",
    "panel_count_exact", "panel_layout_exact",
})
_SCORE_FIELDS = frozenset({
    "garment_construction", "color_material", "garment_details",
    "target_preservation", "text_layout",
})
_DECISIONS = frozenset({"accept", "reject", "retry"})
_DEFECT_PRIORITY = (
    DefectCode.WRONG_COLLAR,
    DefectCode.OPEN_FRONT,
    DefectCode.MISSING_SLEEVE,
    DefectCode.WRONG_LENGTH,
    DefectCode.WRONG_SKIRT_SHAPE,
    DefectCode.ORIGINAL_CLOTHING_REMAINS,
    DefectCode.MISSING_INFOGRAPHIC_INSTANCE,
    DefectCode.TEXT_CHANGED,
    DefectCode.LAYOUT_CHANGED,
    DefectCode.IDENTITY_CHANGED,
    DefectCode.POSE_CHANGED,
    DefectCode.ACCESSORY_CHANGED,
    DefectCode.BACKGROUND_CHANGED,
    DefectCode.ANATOMY_DISTORTION,
    DefectCode.BAD_OCCLUSION,
    DefectCode.WRONG_COLOR,
    DefectCode.SECONDARY_GARMENT_DETAILS_CHANGED,
)
_DEFECT_RANK = {defect: index for index, defect in enumerate(_DEFECT_PRIORITY)}


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise VisionQCError(f"duplicate JSON field: {key}")
        value[key] = item
    return value


def _reject_nonstandard_json_number(_value: str) -> None:
    raise VisionQCError("non-standard JSON number")


def _require_exact_fields(value: Any, fields: frozenset[str], name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise VisionQCError(f"{name} fields do not match the fixed schema")
    return value


def _score(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 100:
        raise VisionQCError(f"{name} must be an integer from 0 through 100")
    return value


def _defect(value: Any, name: str) -> DefectCode:
    if not isinstance(value, str):
        raise VisionQCError(f"{name} must be a defect code")
    try:
        return DefectCode(value)
    except ValueError as exc:
        raise VisionQCError(f"unknown defect code: {value}") from exc


def parse_report(raw: str, *, infographic: bool) -> QCReport:
    """Parse the exact version-one visual-QC report schema without I/O."""
    if not isinstance(raw, str):
        raise VisionQCError("visual-QC report must be JSON text")
    try:
        payload = json.loads(
            raw,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=_reject_nonstandard_json_number,
        )
    except (json.JSONDecodeError, TypeError, VisionQCError) as exc:
        if isinstance(exc, VisionQCError):
            raise
        raise VisionQCError("visual-QC report must contain exactly one JSON value") from exc

    report = _require_exact_fields(payload, _REPORT_FIELDS, "report")
    if type(report["schema_version"]) is not int or report["schema_version"] != 1:
        raise VisionQCError("unsupported visual-QC schema version")
    candidate = report["candidate"]
    if not isinstance(candidate, str) or not candidate:
        raise VisionQCError("candidate must be a non-empty string")

    raw_scores = _require_exact_fields(report["scores"], _SCORE_FIELDS, "scores")
    text_layout = raw_scores["text_layout"]
    if infographic:
        text_layout = _score(text_layout, "text_layout")
    elif text_layout is not None:
        raise VisionQCError("text_layout must be null for an ordinary candidate")
    scores = Scores(
        garment_construction=_score(raw_scores["garment_construction"], "garment_construction"),
        color_material=_score(raw_scores["color_material"], "color_material"),
        garment_details=_score(raw_scores["garment_details"], "garment_details"),
        target_preservation=_score(raw_scores["target_preservation"], "target_preservation"),
        text_layout=text_layout,
    )

    raw_defects = report["critical_defects"]
    if not isinstance(raw_defects, list):
        raise VisionQCError("critical_defects must be a JSON array")
    defects = tuple(_defect(value, "critical_defects") for value in raw_defects)
    if len(set(defects)) != len(defects):
        raise VisionQCError("critical_defects must not contain duplicates")
    raw_primary = report["primary_defect"]
    if raw_primary is not None and not isinstance(raw_primary, str):
        raise VisionQCError("primary_defect must be a defect code or null")
    primary = None if raw_primary is None else _defect(raw_primary, "primary_defect")

    if (not isinstance(report["evidence"], list) or not report["evidence"]
            or not all(
                isinstance(item, str) and bool(item.strip())
                for item in report["evidence"]
            )):
        raise VisionQCError("evidence must be an array of non-empty strings")
    confidence = report["confidence"]
    if (not isinstance(confidence, (int, float)) or isinstance(confidence, bool)
            or not math.isfinite(confidence) or not 0 <= confidence <= 1):
        raise VisionQCError("confidence must be a finite number from 0 through 1")
    decision = report["decision"]
    if not isinstance(decision, str) or decision not in _DECISIONS:
        raise VisionQCError("decision must be accept, reject, or retry")
    gate_names = (
        "exact_text", "instances_exact", "panel_count_exact", "panel_layout_exact",
    )
    if infographic:
        if any(type(report[name]) is not bool for name in gate_names):
            raise VisionQCError("infographic exactness gates must be booleans")
        for name in ("added_text", "missing_text"):
            if (not isinstance(report[name], list)
                    or not all(isinstance(item, str) and item for item in report[name])):
                raise VisionQCError(f"{name} must be an array of literal strings")
    elif any(report[name] is not None for name in gate_names + ("added_text", "missing_text")):
        raise VisionQCError("ordinary exactness gates must be null")
    return QCReport(
        candidate=candidate,
        scores=scores,
        critical_defects=defects,
        primary_defect=primary,
        confidence=float(confidence),
        decision=decision,
        exact_text=report["exact_text"],
        added_text=None if report["added_text"] is None else tuple(report["added_text"]),
        missing_text=None if report["missing_text"] is None else tuple(report["missing_text"]),
        instances_exact=report["instances_exact"],
        panel_count_exact=report["panel_count_exact"],
        panel_layout_exact=report["panel_layout_exact"],
    )


def early_accept(
        report: QCReport, *, infographic: bool,
        text_exact: bool | None = None, panels_exact: bool | None = None,
) -> bool:
    """Return whether a first- or second-attempt report clears all gates."""
    scores = report.scores
    if not (
        scores.garment_construction >= 90
        and scores.color_material >= 88
        and scores.garment_details >= 88
        and scores.target_preservation >= 90
        and report.confidence >= 0.85
        and not report.critical_defects
    ):
        return False
    if not infographic:
        return scores.text_layout is None
    return (
        scores.text_layout is not None
        and scores.text_layout >= 95
        and (report.exact_text if text_exact is None else text_exact) is True
        and report.added_text == ()
        and report.missing_text == ()
        and report.instances_exact is True
        and report.panel_count_exact is True
        and (report.panel_layout_exact if panels_exact is None else panels_exact) is True
    )


def correction_for(report: QCReport) -> DefectCode | None:
    """Choose one correction target using the fixed policy priority order."""
    defects = set(report.critical_defects)
    if report.primary_defect is not None:
        defects.add(report.primary_defect)
    if not defects:
        return None
    return min(
        defects,
        key=lambda defect: (
            _DEFECT_RANK[defect],
            defect != report.primary_defect,
        ),
    )


def select_best(
        reports: Sequence[QCReport], attempt_by_candidate: Mapping[str, int],
) -> QCReport:
    """Select the third-attempt candidate lexicographically, garment first."""
    if not reports:
        raise VisionQCError("cannot select a candidate from no reports")
    candidates = [report.candidate for report in reports]
    if len(set(candidates)) != len(candidates):
        raise VisionQCError("candidate reports must be unique")

    def rank(report: QCReport) -> tuple[int, int, int, int, int, int]:
        attempt = attempt_by_candidate.get(report.candidate)
        if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt <= 0:
            raise VisionQCError(f"candidate has no valid attempt number: {report.candidate}")
        scores = report.scores
        return (
            scores.garment_construction,
            scores.color_material,
            scores.garment_details,
            scores.target_preservation,
            -1 if scores.text_layout is None else scores.text_layout,
            -attempt,
        )

    return max(reports, key=rank)


QualityError = VisionQCError


def validate_binding(expected, actual):
    """Verify original request, input, plan and candidate identity."""
    import re
    keys = {'request_id', 'input_digest', 'plan_digest', 'candidate_sha256'}
    if not isinstance(expected, dict) or not isinstance(actual, dict) or set(expected) != keys or actual != expected:
        raise QualityError('Request or digest binding differs')
    if not isinstance(expected['request_id'], str) or not expected['request_id'].strip():
        raise QualityError('Missing request identity')
    if any(not isinstance(expected[k], str) or not re.fullmatch(r'[0-9a-f]{64}', expected[k]) for k in keys - {'request_id'}):
        raise QualityError('Invalid digest')


def evaluate(value, alias, expected_sha256, actual_sha256, attempt, *, infographic=False):
    """Evaluate one explicitly bound report without invoking vision or deciding unknowns."""
    import re
    if (not isinstance(expected_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_sha256)
            or expected_sha256 != actual_sha256 or type(attempt) is not int or not 1 <= attempt <= 3
            or alias != f'candidate_{attempt}'):
        raise QualityError('Candidate binding or attempt invalid')
    parsed = parse_report(json.dumps(value, allow_nan=False), infographic=infographic)
    if parsed.candidate != alias:
        raise QualityError('Candidate alias does not match')
    if parsed.confidence < .85 or parsed.decision == 'retry':
        return 'review'
    if attempt < 3 and early_accept(parsed, infographic=infographic) and parsed.decision == 'accept':
        return 'early_qc_pass'
    return 'reject'


def select_comparison(values, attempt_by_candidate, *, infographic=False):
    """Select by garment-first policy; selection does not imply quality passed."""
    if not 1 <= len(values) <= 3:
        raise QualityError('At most three candidates')
    reports = [parse_report(json.dumps(value, allow_nan=False), infographic=infographic) for value in values]
    if any(r.confidence < .85 or r.decision == 'retry' for r in reports):
        raise QualityError('Comparison contains an unsettled report')
    if set(attempt_by_candidate) != {r.candidate for r in reports}:
        raise QualityError('Candidate bindings differ')
    for alias, attempt in attempt_by_candidate.items():
        if type(attempt) is not int or not 1 <= attempt <= 3 or alias != f'candidate_{attempt}':
            raise QualityError('Invalid attempt number')
    return select_best(reports, attempt_by_candidate).candidate, 'best_of_budget'


def enforce_garment_color(report, usage, *, prior_wrong=False):
    """Interpret only an explicit visual observation, never background color or translated labels."""
    color = next(c for c in report['checks'] if c['name'] == 'color_material')
    observed = color.get('observed_color')
    skill = report['skill_report']
    defects = skill.get('critical_defects')
    if not isinstance(defects, list):
        raise QualityError('Garment defects missing')
    comparison = report.get('comparison_report', {})
    if (prior_wrong or comparison.get('primary_defect') == 'wrong_color'
            or 'wrong_color' in comparison.get('critical_defects', [])
            or observed not in (None, '', 'unknown', usage['target_color'])
            or skill.get('primary_defect') == 'wrong_color' or 'wrong_color' in defects):
        if 'wrong_color' not in defects:
            defects.append('wrong_color')
        color['status'] = 'failed'
        skill.update(decision='reject', primary_defect='wrong_color')
    elif observed != usage['target_color'] and color['status'] == 'passed':
        color['status'] = 'unknown'


def enforce_garment_length(report, lock, *, prior_wrong=False):
    from .domain import garment_length
    skill = report.get('skill_report')
    comparison = report.get('comparison_report', {})
    if (not isinstance(skill, dict) or not isinstance(skill.get('critical_defects'), list)
            or not isinstance(comparison, dict) or not isinstance(comparison.get('critical_defects', []), list)):
        raise QualityError('Invalid garment length review')
    construction = next(c for c in report['checks'] if c['name'] == 'garment_construction')
    status = 'failed' if prior_wrong else garment_length.assess(lock, report)
    report['length_status'] = status
    if status == 'failed':
        if 'wrong_length' not in skill['critical_defects']:
            skill['critical_defects'].append('wrong_length')
        skill.update(decision='reject', primary_defect='wrong_length')
        construction['status'] = 'failed'
    elif status == 'unknown' and construction['status'] == 'passed':
        construction['status'] = 'unknown'
    return status


def enforce_styling(report, styling, *, prior=()):
    """An authorization changes the visual question, never an observed violation."""
    from .domain import contracts
    defects = contracts.styling_defects(styling, report.get('styling_checks'))
    skill = report['skill_report']
    comparison = report.get('comparison_report', {})
    mapping = {
        'identity_changed': 'identity_pose', 'pose_changed': 'identity_pose',
        'anatomy_distortion': 'identity_pose', 'accessory_changed': 'accessories',
        'layout_changed': 'scene_lighting_framing', 'background_changed': 'scene_lighting_framing',
    }
    for source in (skill, comparison):
        if not isinstance(source, dict) or not isinstance(source.get('critical_defects', []), list):
            raise QualityError('Invalid styling review')
        defects.extend(code for code in [source.get('primary_defect'), *source.get('critical_defects', [])]
                       if isinstance(code, str) and code in mapping)
    defects.extend(prior)
    if defects:
        for code in defects:
            if code not in skill['critical_defects']:
                skill['critical_defects'].append(code)
            next(row for row in report['checks'] if row['name'] == mapping[code])['status'] = 'failed'
        skill.update(decision='reject', primary_defect=skill.get('primary_defect') or defects[0])
    return list(dict.fromkeys(defects))
