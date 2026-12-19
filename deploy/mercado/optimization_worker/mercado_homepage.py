"""Bind Mercado Libre Mexico to its own sealed suggestion and source evidence."""
from .domain import canonical_hash, homepage_selection as hp

PLATFORM = 'mercado-libre-mx'


def valid_item(card):
    from urllib.parse import urlsplit
    from .collector_import import _identity
    try:
        pid, canonical = _identity(card['url'], PLATFORM)
        parts = urlsplit(canonical)
        return (pid == card['product_id'] and pid.startswith('MLM') and pid[3:].isascii()
                and pid[3:].isdigit() and parts.hostname in ('articulo.mercadolibre.com.mx', 'www.mercadolibre.com.mx')
                and not {'p', 'up'}.intersection(parts.path.casefold().split('/')))
    except (KeyError, TypeError, ValueError):
        return False


def validate_search(record, claim):
    snapshot = record['context']['snapshot']['payload']
    binding = record['collector_plan']
    plan = binding['plan']
    selection = record['suggestion_selection']
    terms = selection.get('search_tiers') or []
    if (snapshot.get('site_id') != 'MLM' or claim['payload'].get('site_id') != 'MLM'
            or plan['platform'] != PLATFORM or plan['strategy'] != 'card-home-v4'
            or selection['profile'] != plan['visual_profile']):
        raise ValueError('Invalid Mercado homepage search')
    if snapshot.get('search_group_schema') == 5:
        from .shein_four_groups import verify_binding
        if selection.get('search_term_version') != 5 or not binding.get('search_group_digest'):
            raise ValueError('Missing Mercado V5 binding')
        verify_binding(record, claim)
        return canonical_hash(terms)
    if (binding.get('search_group_digest') or selection.get('search_term_version') in (4,5)
            or not 3 <= len(terms) <= 9 or terms[:3] != selection['queries']
            or plan['queries'] != [row['text'] for row in terms[:3]]
            or any(not isinstance(row.get('text'),str) or not row['text'].strip() for row in terms)
            or len({row['text'].strip().casefold() for row in terms}) != len(terms)):
        raise ValueError('Invalid Mercado homepage search')
    return canonical_hash(terms)


def verify_round(record, claim, page):
    binding = record['collector_plan']
    policy = binding['ranked_policy']
    payload = record['context']['snapshot']['payload']
    settings = payload.get('homepage_selection')
    config = payload['collection_config']
    digest = validate_search(record, claim)
    index = page['query_index']
    if (not hp.enabled(policy) or not hp.enabled(settings)
            or settings['platform'] != PLATFORM or policy['platform'] != PLATFORM
            or policy['sorts'] != ['default'] or policy['sorts'] != settings['sorts']
            or policy['profile'] not in settings['profiles'] or config != binding['collection_config']
            or config['platform'] != PLATFORM or config['strategy'] != 'card-home-v4'
            or not config.get('homepage_rounds') or not config.get('full_homepage')
            or policy['terms'] != digest or policy['sha'] != binding['plan']['viewed_source_sha256']
            or policy['task'] != claim['id'] or policy['company'] != claim['company_id']
            or policy['snapshot'] != claim['snapshot_id'] or policy['k'] != config['result_limit']
            or policy['min_sold'] != config['min_sold']
            or type(index) is not int or not 0 <= index < len(record['suggestion_selection']['search_tiers'])):
        raise ValueError('Invalid Mercado homepage round')
    return dict(platform=PLATFORM, terms=digest, query_index=index)
