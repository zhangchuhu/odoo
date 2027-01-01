"""Render frozen, per-panel styling instructions without free text or observer notes."""
from .domain import contracts, replica_styling


def anchor_ids(styling):
    ref = (styling or {}).get('anchor_artifact_id')
    return [ref] if ref else []


def input_ids(usage):
    return [usage['target_artifact_id'], *usage['selected_reference_ids'], *anchor_ids(usage.get('styling'))]


# A combined look may describe features which the partial crop never shows.
# If a voted look lacks the observed attribute, preserve the original feature.
_PARTIAL = {
    'ivory_pointed': dict(color='ivory', toe='pointed'),
    'beige_strappy': dict(color='beige', shape='strappy'),
    'black_heel': dict(color='black', heel='heeled'),
    'champagne_heel': dict(color='champagne', heel='heeled'),
    'neutral_loafer': dict(color='neutral', shape='loafer'),
    'light_flat': dict(color='light', heel='flat'),
    'tan_sandal': dict(color='tan', shape='sandal'),
    'cream_sandal': dict(color='cream', shape='sandal'),
    'muted_sneaker': dict(color='muted', shape='sneaker'),
    'canvas_sneaker': dict(material='canvas', shape='sneaker'),
    'light_beige_small': dict(color='light beige', size='small'),
    'black_clutch': dict(color='black', shape='clutch'),
    'neutral_structured': dict(color='neutral', shape='structured'),
    'light_soft': dict(color='light', shape='soft'),
    'plain_woven': dict(material='woven'),
    'plain_crossbody': dict(shape='crossbody'),
}


def render_styling(styling, composition):
    lines = [
        'Keep Image 1 crop, viewpoint, aspect ratio, scene, lighting, shadows, pose, proportions, '
        'occlusion, person count and each subject position. Keep every original identity except explicit '
        'model replacements below. Do not merge roles, invent a face or reveal off-frame parts.',
        'Only change the listed visible features of existing non-product items. Preserve all unlisted '
        'details, item counts, placement and orientation. Keep skin texture and lighting natural.',
    ]
    for row in styling['panels']:
        if type(row['panel']) is not int or type(row['role']) is not int:
            raise ValueError('Invalid styling panel')
        if row['allowed'] and composition and (
                composition['framing'] in ('detail', 'macro') or composition['display'] not in (
                    {'person': 'model', 'flat': 'flat_lay', 'hanger': 'hanger'}.get(row['display']), 'mixed')):
            raise ValueError('Styling scope conflicts with the target composition')
        edits = []
        for slot in row['allowed']:
            if slot == 'model':
                if styling['mode'] != 'restyle' or styling['model_policy'] != 'replace':
                    raise ValueError('Replacement is not authorized')
                edits.append('match the adult model in the final styling reference' if anchor_ids(styling)
                             else 'replace with a single new adult model in the same role')
                continue
            value = styling['look'].get(slot)
            if not value:
                continue
            if slot not in replica_styling.LOOKS or value not in replica_styling.LOOKS[slot]:
                raise ValueError('Unknown styling instruction')
            if row['visibility'][slot] == 'partial':
                attrs = row['attributes'][slot]
                if not attrs or not all(a in replica_styling.ATTRIBUTES[slot] for a in attrs):
                    raise ValueError('Missing visible attribute')
                if slot in ('shoes', 'bag'):
                    features = _PARTIAL.get(value, {})
                    edits.extend(f'{slot} ({key} only) in {features[key]}' for key in attrs if key in features)
                else:
                    edits.append(f"{slot} ({attrs[0]} only) in the {value.replace('_', ' ')} style")
            else:
                edits.append(f"{slot} in the {value.replace('_', ' ')} style")
        if edits:
            lines.append(f"Panel {row['panel']}, role {row['role']}: " + ', '.join(edits) + '.')
    return ' '.join(lines)


def correction(styling, defect, defaults):
    if styling:
        if defect == 'accessory_changed':
            return 'Restore all unauthorized changes. Apply only the allowed visible accessory details by panel.'
        if defect == 'identity_changed' and 'model' in styling['allowed']:
            return ('Match the same adult model as the final styling reference, preserving the original pose and crop.'
                    if anchor_ids(styling) else 'Keep one natural adult replacement in the original pose and crop.')
    return defaults.get(defect, 'Match all visible garment details and color to the reference images.')


def targeted_correction(styling, checks):
    """Choose one observed, authorized mismatch. Other concerns need review."""
    for check in checks:
        if check['reason'] != 'look_conflict':
            continue
        relevant = contracts.STYLING_CHECKS[check['name']]
        for panel in styling['panels']:
            if (panel['panel'] == check['panel']
                    and any(slot in relevant and (slot in styling['look'] or slot == 'model')
                            for slot in panel['allowed'])):
                name = check['name'].replace('_', ' ')
                return f"Correct {name} in panel {panel['panel']} only within the authorized visible styling details."
