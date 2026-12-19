"""Shared, deterministic selection rules for ordinary V5 snapshots."""
from .contracts import canonical_hash

VERSION = 'global-pool-v2'
ADMISSION = 'global-fill-v2'
WEIGHTS = 'structure-v2'
LIMIT = 50
PROFILES = ('dress.v1', 'pants_set.v1', 'skirt_set.v1')


def policy(platform):
    from .homepage_selection import required_sorts
    return dict(version=VERSION, limit=LIMIT, sorts=list(required_sorts(platform)),
                text_share=80, weights_version=WEIGHTS)


def active(data):
    return (data.get('shortlist') or {}).get('version') == VERSION


def validate(data):
    if (data.get('admission') != ADMISSION or canonical_hash(data['shortlist']) != canonical_hash(policy(data['platform']))
            or data.get('sorts') != data['shortlist']['sorts'] or type(data.get('batch')) is not int
            or data['batch'] != 1 or type(data.get('k')) is not int or not 1 <= data['k'] <= LIMIT
            or data.get('threshold') != 75 or not set(data.get('profiles', ())).issubset(PROFILES)
            or data.get('profile', PROFILES[0]) not in PROFILES):
        raise ValueError('Invalid frozen global pool')


def retired(payload, current):
    old = payload.get('homepage_selection') or {}
    return (current == VERSION and payload.get('search_group_schema') == 5
            and not payload.get('card_only_acceptance') and not active(old)
            and bool(set(old.get('profiles', ())).intersection(PROFILES)))
