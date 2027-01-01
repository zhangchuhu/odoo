"""Offline policy examples, independent of Odoo, live data, vision and image providers."""
from collections import Counter
from itertools import permutations
import unittest

MODES = ('strict', 'coordinate', 'restyle')
WEIGHTS = dict(category=20, style=20, palette=15, material=15, length=10, scene=10, market=10)


def switch(current, selected, stage):
    if current not in MODES or selected not in MODES:
        raise ValueError('invalid mode')
    if stage in ('generating', 'approved', 'publishing', 'published'):
        return 'locked'
    if current == selected:
        return 'no_change'
    return {'draft': 'refresh_preview', 'policy': 'next_run', 'review': 'new_plan_same_inputs'}[stage]


def auto_mode(requested, consent, adult_single, conflict, compatible_look, in_frame):
    if (requested == 'coordinate' and consent and adult_single and conflict
            and not compatible_look and in_frame):
        return 'restyle'
    return requested


def score(values):
    return sum(weight * values.get(field, 0) for field, weight in WEIGHTS.items())


def top_groups(rows):
    # Rows are authorized, same-category, latest versions, with normalized match values.
    selected, sources, images = [], set(), set()
    for row in sorted(rows, key=lambda r: (-score(r['features']), r['id'])):
        if row['source'] in sources or images.intersection(row['digests']) or score(row['features']) < 60:
            continue
        selected.append(row)
        images.update(row['digests'])
        sources.add(row['source'])
        if len(selected) == 20:
            break
    return selected


def vote(rows, field):
    counts = Counter(row[field] for row in rows if row.get(field) not in (None, 'unknown', 'off_frame'))
    n = sum(counts.values())
    if n < 3:
        return None, n, 'insufficient'
    value, seen = counts.most_common(1)[0]
    if seen * 5 < n * 3:
        return None, n, 'split'
    return value, n, 'normal' if n >= 10 else 'weak'


class StylingExamples(unittest.TestCase):
    def test_all_six_switches(self):
        for old, new in permutations(MODES, 2):
            self.assertEqual(switch(old, new, 'draft'), 'refresh_preview')
            self.assertEqual(switch(old, new, 'policy'), 'next_run')
            self.assertEqual(switch(old, new, 'review'), 'new_plan_same_inputs')
            for stage in ('generating', 'approved', 'publishing', 'published'):
                self.assertEqual(switch(old, new, stage), 'locked')

    def test_no_implicit_regeneration(self):
        self.assertEqual(switch('coordinate', 'coordinate', 'review'), 'no_change')
        with self.assertRaises(ValueError):
            switch('coordinate', 'anything', 'draft')

    def test_auto_requires_consent_and_all_conditions(self):
        good = [True, True, True, False, True]
        self.assertEqual(auto_mode('coordinate', *good), 'restyle')
        self.assertEqual(auto_mode('strict', *good), 'strict')
        for i in range(len(good)):
            changed = good.copy()
            changed[i] = not changed[i]
            self.assertEqual(auto_mode('coordinate', *changed), 'coordinate')

    def test_score_and_missing_data(self):
        self.assertEqual(sum(WEIGHTS.values()), 100)
        self.assertEqual(score(dict(category=1, style=1, palette=.5, material=1,
                                    length=1, scene=1, market=.5)), 87.5)
        self.assertEqual(score(dict(category=1, style=1)), 40)

    def test_rank_dedupe_and_limit(self):
        rows = [dict(id=i, source=i, digests=[i], features=dict.fromkeys(WEIGHTS, 1)) for i in range(1, 30)]
        rows[1]['source'] = 1
        rows[2]['digests'] = [1]
        rows[3]['features'] = {'category': 1}
        self.assertEqual([x['id'] for x in top_groups(rows[::-1])], [1, *range(5, 24)])

    def test_shoes_visible_denominator(self):
        rows = [{'shoe': x} for x in ['ivory']*6 + ['black']*4 + ['off_frame']*10]
        self.assertEqual(vote(rows, 'shoe'), ('ivory', 10, 'normal'))
        self.assertEqual(vote(rows[5:], 'shoe'), ('black', 5, 'weak'))
        self.assertEqual(vote(rows[8:], 'shoe'), (None, 2, 'insufficient'))
        self.assertEqual(vote(rows[2:], 'shoe'), (None, 8, 'split'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
