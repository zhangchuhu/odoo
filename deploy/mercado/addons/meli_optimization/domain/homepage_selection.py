"""Pure scoring and ordering shared by the research worker and Odoo."""
from fractions import Fraction

from . import visual_ranking as vr

VERSION = 'homepage-visual-v1'


def score(profile, source, candidate, level):
    if profile != 'dress.v1':
        raise ValueError('Unknown homepage profile')
    result = vr.score_dress(source, candidate, {}, level)
    result.pop('market')
    result.pop('total')
    return dict(result, version=VERSION, profile=profile)


def rank_key(row):
    value = row['score']
    return (-Fraction(value['matched_weight'], value['source_weight']),
            -value['comparable_weight'], -(row['metrics']['sold_lower_bound'] or 0),
            row['first_seen'], row['identity'])


def ordered_ids(rows):
    eligible = (row for row in rows if row['score']['eligibility'] == 'qualified')
    return [row['identity'] for row in sorted(eligible, key=rank_key)]
