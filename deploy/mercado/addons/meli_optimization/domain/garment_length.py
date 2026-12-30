"""Shared observation vocabulary and garment length checks for automatic approval."""

LOWER = ('upper_thigh', 'mid_thigh', 'lower_thigh', 'above_knee', 'knee', 'below_knee',
         'upper_calf', 'mid_calf', 'lower_calf', 'above_ankle', 'ankle', 'below_ankle',
         'instep', 'floor', 'train')
UPPER = ('under_bust', 'above_waist', 'waist', 'high_hip', 'mid_hip', 'low_hip')
HEMS = {
    'dress': LOWER, 'skirt': LOWER, 'pants': LOWER,
    'top': UPPER + LOWER, 'jacket': UPPER + LOWER, 'coat': UPPER + LOWER,
    'undergarment': UPPER + LOWER, 'other': UPPER + LOWER,
}


def valid_lock(lock, selected):
    return (isinstance(lock, dict) and bool(lock)
            and all(piece in HEMS and isinstance(row, dict) and set(row) == {'source_id', 'hem'}
                    and row['source_id'] in selected and row['hem'] in HEMS[piece]
                    for piece, row in lock.items()))


def assess(lock, report):
    """A matching band alone is insufficient. Require a fresh proportional comparison."""
    for field in ('skill_report', 'comparison_report'):
        skill = report.get(field) or {}
        if (skill.get('primary_defect') == 'wrong_length'
                or 'wrong_length' in skill.get('critical_defects', [])):
            return 'failed'
    checks = report.get('length_checks')
    if not isinstance(checks, dict):
        return 'unknown'
    complete = checks.keys() == lock.keys()
    for piece, reference in lock.items():
        observation = checks.get(piece)
        if not isinstance(observation, dict):
            complete = False
            continue
        hem = observation.get('hem')
        known = hem in HEMS[piece]
        if observation.get('match') is False or (known and hem != reference['hem']):
            return 'failed'
        evidence = observation.get('evidence')
        if (not known or observation.get('match') is not True
                or not isinstance(evidence, str) or not evidence.strip()):
            complete = False
    return 'passed' if complete else 'unknown'
