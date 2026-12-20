"""Shared immutable rank and ordered business receipt validation."""
from .contracts import canonical_hash
from . import homepage_selection as hp


def history_source(sealed, observed, proposed=None):
    sources = set(observed)
    if sealed:
        sources.add(sealed)
    if len(sources)>1 or None in sources:
        raise ValueError('Conflicting final gallery sources')
    return next(iter(sources),proposed)


def fingerprint(manifest, plan):
    return canonical_hash([manifest,plan])


def replay(manifest, history):
    confirmed, failures, skips = [], {}, []
    ordered = [manifest['platform']+':'+item[5] for item in manifest['order']]
    for kind, item in history:
        identity = item['identity']
        if not hp.valid_slot(manifest,confirmed,skips,identity,registered=failures):
            raise ValueError('rank_order_conflict')
        if kind == 'candidate_import':
            confirmed.append(identity)
        elif kind == 'homepage_failure':
            attempts = failures.setdefault(identity,[])
            if item['attempt_id'] in attempts:
                raise ValueError('Duplicate gallery failure')
            attempts.append(item['attempt_id'])
            if len(attempts)==2:
                skips.append(dict(identity=identity,attempts=attempts,reason='retry_exhausted'))
        else:
            raise ValueError('Invalid event kind')
    excluded = set(confirmed) | {s['identity'] for s in skips}
    current = next((i for i in ordered if i not in excluded),None) if len(confirmed)<manifest['k'] else None
    return dict(confirmed=confirmed,failures=failures,skips=skips,next=current)
