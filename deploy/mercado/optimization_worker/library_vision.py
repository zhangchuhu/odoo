"""Observe one gallery at a time. No URLs, free text or credentials in the prompt."""
import base64
from .styling_observer import read_batch

CODES = ('dress', 'womens_skirt_set', 'womens_pants_set', 'womens_shorts_set',
         'top', 'pants', 'shorts', 'skirt', 'jumpsuit', 'outerwear', 'unknown')
SCHEMA = dict(type='object', additionalProperties=False, required=['category', 'certainty', 'evidence'],
              properties=dict(category=dict(type='string', enum=list(CODES)),
                              certainty=dict(type='string', enum=['clear', 'uncertain', 'conflicting']),
                              evidence=dict(type='array', items=dict(type='integer'))))
PROMPT = """
Classify the principal garment sold in this single product gallery by visual construction.
Use 1-based photo positions for evidence, only those with visible supporting construction.
Distinguish a connected one-piece dress or jumpsuit from a separate matching top and
skirt/trousers/shorts. Inspect the waist, separate hems, crotch, panels and alternate angles.
Do not count a styling accessory or unrelated layer as a sold piece. A coordinated set with
short bottoms is womens_shorts_set. A dress with a matching overlay remains dress.
Ignore charts, text and decorative inserts. Use clear only for reliable identification,
uncertain if visibility, the sold pieces or construction are unclear, conflicting for
incompatible outfits, and unknown for unsupported styles. Do not guess from styling.
"""


def inspect_gallery(entry, *, previous=None):
    from odoo.addons.meli_optimization.models.garment_generation import _targets, _verified_source_data
    count = len(entry.payload['images'])
    if not 1 <= count <= 100:
        raise ValueError('invalid gallery size')
    indices = sorted({round(i * (count - 1) / 4) for i in range(5)})
    if previous:
        remaining = [i for i in range(count) if i not in previous]
        if not remaining:
            return None
        indices = [0, *remaining[:4]]
    refs = _targets(entry, indices)
    batch = []
    for ref in refs:
        image = entry.env['meli.optimization.artifact'].browse(int(ref['artifact_id']))
        raw = base64.b64decode(_verified_source_data(image, ref['digest']), validate=True)
        batch.append(dict(raw=raw, digest=ref['digest']))
    return batch, refs


def observe(batch, refs, reader=read_batch):
    result = reader(batch, PROMPT, schema=SCHEMA)
    if (not isinstance(result, dict) or set(result) != set(SCHEMA['required'])
            or result['category'] not in CODES
            or result['certainty'] not in SCHEMA['properties']['certainty']['enum']
            or not isinstance(result['evidence'], list)
            or not all(type(i) is int and 1 <= i <= len(refs) for i in result['evidence'])
            or len(set(result['evidence'])) != len(result['evidence'])
            or (result['certainty'] == 'clear' and not result['evidence'])):
        raise ValueError('invalid gallery observation')
    return dict(category=result['category'], certainty=result['certainty'],
                evidence=[refs[i-1]['index'] for i in result['evidence']])


def reconcile(first, second):
    if first['certainty'] == 'conflicting' or second['certainty'] == 'conflicting':
        return dict(first, certainty='conflicting')
    if first['category'] != second['category'] and 'unknown' not in (first['category'], second['category']):
        return dict(first, certainty='conflicting')
    if (first['certainty'] == 'uncertain' and second['certainty'] == 'clear'
            and set(second['evidence']) - set(first['evidence'])):
        return second
    return first
