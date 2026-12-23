"""Select a rubric only from the immutable snapshot, never from a resumed process."""
from .domain import canonical_hash, homepage_selection as hp, visual_ranking as vr
from .visual_v2_rules import _value


SHEIN_BUDGET_SECONDS = 60 * 60
MERCADO_BUDGET_SECONDS = 30 * 60
GALLERY_RESERVE_SECONDS = 5 * 60
HOMEPAGE_RESUME_SECONDS = 30 * 60


class HomepageUnavailable(ValueError):
    """The immutable snapshot does not authorize this target category."""


def freeze_homepage_policy(record, claim, source):
    snapshot = record['context']['snapshot']['payload']
    settings = snapshot.get('homepage_selection')
    if settings is None:
        return None
    config = snapshot['collection_config']
    binding = record['collector_plan']
    plan = binding['plan']
    selection = record['suggestion_selection']
    platform = config['platform']
    if (not hp.enabled(settings) or settings['platform'] != platform or plan['platform'] != platform
            or settings['sorts'] != list(hp.required_sorts(platform)) or settings['batch'] not in (1, 5)
            or snapshot.get('collection_mode') != 'card-only-v1' or snapshot.get('search_mode') != 'continuous-v1'
            or not config.get('full_homepage') or not config.get('homepage_rounds')
            or config['strategy'] != plan['strategy']):
        raise ValueError('Invalid frozen homepage configuration')
    if hp.global_pool.active(settings) and (settings.get('k') != config['result_limit']
            or type(config['result_limit']) is not int):
        raise ValueError('Invalid frozen result limit')
    if hp.shortlist.active(settings):
        if (snapshot.get('search_group_schema') != 5 or snapshot.get('card_only_acceptance')
                or not 1 <= len(selection['search_tiers']) <= 4):
            raise ValueError('Shortlisting requires ordinary V5 searches')
        settings = dict(settings, term_count=len(selection['search_tiers']))
    if platform == 'mercado-libre-mx':
        from .mercado_homepage import validate_search
        validate_search(record, claim)
    elif (platform != 'shein-us' or plan['strategy'] != 'shein-home-v1'
            or selection.get('search_term_version') != 5 or snapshot.get('search_group_schema') != 5
            or not binding.get('search_group_digest')
            or binding['search_group_digest'] != selection.get('search_digest')):
        raise ValueError('Invalid frozen homepage search')
    profile = hp.profiles.resolve_profile(plan['category'], plan['design_profile']['primary'].get('components'))
    if profile not in settings['profiles']:
        if hp.global_pool.text_sales(settings) or hp.global_pool.active(settings) and profile in hp.global_pool.PROFILES:
            raise HomepageUnavailable('当前品类暂未开放全局择优')
        return None
    primary = plan['design_profile']['primary']
    if profile != 'dress.v1':
        normalized = hp.profiles.normalize_observation(profile, source or {})
        if normalized['category']['value'] != plan['category']:
            raise ValueError('source_review_required: category')
    elif not source or _value(primary.get('components')) not in (None, 'one_piece', 'single_dress', ['dress']):
        raise ValueError('source_review_required: 请补充单件裙原图特征')
    else:
        normalized = vr.normalize_features(source, role='source')
    policy = dict(settings, profile=profile)
    ignored = hp.ignored_set_fields(policy)
    for key in ignored:
        normalized[key] = dict(status='unknown', value=None)
    reasons = hp.source_review_reasons(policy, normalized if profile == 'dress.v1' else source or {})
    if reasons is not None:
        raise ValueError('source_review_required: ' + ', '.join(reasons))
    for field in (('category', 'length', 'sleeve_length') if profile == 'dress.v1' else ('sleeve_length',)):
        if field in ignored:
            continue
        value = vr.normalize_features({field:primary.get(field)}, role='source')[field]['value']
        if field in normalized and value and value != normalized[field]['value']:
            raise ValueError('source_review_required: ' + field)
    budget = SHEIN_BUDGET_SECONDS if platform == 'shein-us' else MERCADO_BUDGET_SECONDS
    return dict(settings, profile=profile, company=claim['company_id'], snapshot=claim['snapshot_id'],
                **({'rules_version': plan['visual_rules_version']} if plan.get('visual_rules_version') else {}),
                task=claim['id'], k=config['result_limit'], min_sold=config['min_sold'],
                source=normalized, design=plan['design_profile'], sha=plan['viewed_source_sha256'],
                terms=canonical_hash(selection['search_tiers']),
                soft=budget - GALLERY_RESERVE_SECONDS, budget=budget)
