"""Deterministic V5 query selection. No network or model calls."""
from fractions import Fraction
from itertools import combinations
import os
import re

from .domain import canonical_hash
from .mercado_group_terms import concepts as spanish_concepts
from .home_suggestions import rank_shein_suggestions
from .shein_group_features import normalize_group_features
from .shein_research_terms import verified_archives

GROUPS = ('exact','similar','expand','fallback')
ORDER = ('sleeve','closure','waist','cut','texture','pattern','length','detail','neck','shape','slit','subtype')


class MissingSearchEvidence(ValueError):
    """A new snapshot with product information is needed."""


def eligible(payload):
    cfg = payload.get('collection_config') or {}
    return (payload.get('search_group_schema') == 5
            and (payload.get('site_id'),cfg.get('platform'),cfg.get('strategy')) in (
                ('SHEIN_US','shein-us','shein-home-v1'), ('MLM','mercado-libre-mx','card-home-v4'))
            and payload.get('collection_mode') == 'card-only-v1' and cfg.get('full_homepage') is True
            and cfg.get('homepage_rounds') is True)


def enabled(record):
    payload = record['context']['snapshot']['payload']
    return eligible(payload) and (payload['site_id'] == 'MLM' or os.environ.get('SHEIN_FOUR_GROUP_SNAPSHOTS') == 'all')


SOURCE_ONLY = 'source_only_v1'
PLATFORM = 'platform_suggestions'
MODE_ENV = 'OPTIMIZATION_SEARCH_TERM_MODE'


def configured_mode():
    mode = os.environ.get(MODE_ENV, PLATFORM)
    if mode not in (SOURCE_ONLY, PLATFORM):
        raise ValueError('Invalid search term mode')
    return mode


def source_only(record):
    """Existing selections and partially prepared legacy requests keep their protocol."""
    selection = record.get('suggestion_selection')
    if selection:
        return selection.get('generation_mode') == SOURCE_ONLY
    if any(record.get(k) for k in ('collector_plan', 'suggestion_bootstrap', 'suggestion_unavailable')):
        return False
    return configured_mode() == SOURCE_ONLY and enabled(record)


def concepts(text):
    text = re.sub(r'[-_\s]+', ' ', text.casefold())
    text = re.sub(r'\bbutton down\b', 'button front', text)
    aliases = {'dresses':'dress','sleeves':'sleeve','sets':'set','belt':'belted','trousers':'pants'}
    return frozenset(aliases.get(w,w) for w in text.split())


def _choices(f, available, sizes, suggestions, tokens):
    core, category = f['core'], f['category']
    if not core:
        return []
    mx = f.get('language') == 'es-MX'
    required = tokens(core['phrase']+' '+category)
    observed = [tokens(s) for s in suggestions or []]
    maximum = sum(sorted((a['weight'] for a in f['features']), reverse=True)[:max(sizes)])
    ranked = []
    for size in sizes:
        for combo in combinations(available, size):
            parts = sorted([core,*combo], key=lambda a: ORDER.index(a['axis']))
            if mx:
                parts = [core, *(a for a in parts if a is not core)]
            phrases = [a['phrase'] for a in parts]
            text = ' '.join([category,*phrases] if mx else [*phrases,category])
            words = len(text.split())
            if words > 8:
                continue
            key = tokens(text)
            evidence = Fraction(sum(40 if a['dual'] else 32 for a in parts),len(parts))
            coverage = Fraction(20*sum(a['weight'] for a in combo),maximum)
            match = max((25 if key == s else 15 if required <= s < key else 0 for s in observed), default=0)
            brevity = 5 if words <= 6 else 3
            # Only controlled marketplace templates are rendered.
            score = (evidence+coverage+match+10+brevity)*Fraction(100,75 if suggestions is None else 100)
            detail = dict(text=text, score=round(float(score),2), codes=sorted(a['code'] for a in combo),
                          evidence_ids=sorted({ref for a in parts for ref in a['source_ids']}),
                          points=dict(evidence=round(float(evidence),2), coverage=round(float(coverage),2),
                                      suggestion=None if suggestions is None else match, brevity=brevity,
                                      **{("spanish" if mx else "english"):10}))
            ranked.append(((-score,-evidence,-coverage,words,text),detail))
    return [r for _,r in sorted(ranked,key=lambda pair:pair[0])[:5]]


def build_groups(features: dict, suggestions: list[str] | None) -> list[dict]:
    f = features
    tokens = spanish_concepts if f.get('language') == 'es-MX' else concepts
    rows, seen = [], set()
    for group in GROUPS:
        candidates, reason = [], None
        if group in ('exact','similar'):
            options = f['features']
            if group == 'similar' and rows[0]['text']:
                options = [a for a in options if a['code'] in rows[0]['candidates'][0]['codes']]
            candidates = _choices(f,options,(2,3) if group=='exact' else (1,),suggestions,tokens)
            if not candidates:
                reason = 'missing_core' if not f['core'] else 'insufficient_features'
        elif not f['audience']:
            reason = 'missing_audience'
        elif group == 'expand' and not f['style']:
            reason = 'missing_style'
        else:
            values = [f['category'],f['audience']]
            if group == 'expand':
                values.append(f['style'])
            candidates = [dict(text=' '.join(values), score=None, evidence_ids=['category','audience']+
                               (['style'] if group=='expand' else []))]
        row = dict(group=group,text=None,query_index=None,score=None,evidence_ids=[],candidates=candidates)
        for candidate in candidates:
            key = tokens(candidate['text'])
            if key not in seen:
                row.update(text=candidate['text'],score=candidate['score'],query_index=len(seen),
                           evidence_ids=candidate['evidence_ids'])
                seen.add(key)
                break
        row['reason'] = None if row['text'] else reason or 'duplicate'
        rows.append(row)
    return rows


def observed_texts(profile, rows):
    if profile.get('query_language') == 'es-MX':
        from .home_suggestions import rank_suggestions
        return [r['text'] for r in rank_suggestions(profile['category_code'], rows,
                profile['construction']+profile['selling_points']+profile['style'], match_spanish_plurals=True)]
    # Canonicalize for category filtering only. Retain the observed wording.
    normalized = [dict(r,text=re.sub(r'\bdresses\b','dress',r['text'],flags=re.I)) for r in rows]
    originals = {(n['position'],n['text'].strip()):r['text'].strip() for r,n in zip(rows,normalized)}
    return [originals[r['position'],r['text']] for r in rank_shein_suggestions(profile['category_code'], normalized,
            profile['construction']+profile['selling_points']+profile['style'])]


def seal(record, claim, profile, suggestions, *, generation_mode=None):
    if generation_mode is not None and (generation_mode != SOURCE_ONLY or suggestions is not None):
        raise ValueError('Invalid source-only generation inputs')
    ctx = record['context']
    snap = ctx['snapshot']['payload']
    if not eligible(snap) or claim.get('task_type') != 'research.bestseller':
        raise ValueError('V5 source snapshot required')
    if profile.get('query_language') != ('es-MX' if snap['site_id']=='MLM' else 'en-US'):
        raise ValueError('Search language does not match snapshot')
    facts, words, _ = verified_archives(record,claim,snap['site_id'])
    try:
        features = normalize_group_features(snapshot=snap, profile=profile,
            facts=facts['payload'], keywords=words['payload'])
    except ValueError as exc:
        raise MissingSearchEvidence('请核对商品类别、套装和人群后创建新快照') from exc
    groups = build_groups(features,suggestions)
    queries = [dict(text=r['text'],source='category_anchor' if r['group']=='fallback' else
                    'platform_suggestion' if r['text'] in (suggestions or []) else 'image_fallback') for r in groups if r['text']]
    if not queries:
        raise MissingSearchEvidence('缺少可用设计特征和适用人群，请补充人群后创建新快照')
    meta = dict(revision=1, task=claim['id'], company=claim['company_id'], snapshot=claim['snapshot_id'],
                input_hash=claim['input_hash'], facts=facts['digest'], keywords=words['digest'],
                facts_id=claim['payload']['facts_artifact_id'],keywords_id=claim['payload']['keywords_artifact_id'],
                snapshot_digest=canonical_hash(snap), suggestion_digest=canonical_hash(suggestions))
    result = dict(search_term_version=5, profile=profile, groups=groups, queries=queries,
                  search_tiers=queries, suggestions=suggestions, features=features, research_meta=meta)
    if generation_mode == SOURCE_ONLY:
        result['generation_mode'] = SOURCE_ONLY
    return dict(result, search_digest=canonical_hash(result))


def validate_v5_selection(selection: dict, record: dict, claim: dict) -> None:
    if selection != seal(record,claim,selection['profile'],selection['suggestions'],
                         generation_mode=selection.get('generation_mode')):
        raise ValueError('V5 selection changed')


def verified_queries(record: dict, claim: dict) -> tuple[str, ...]:
    selection = record['suggestion_selection']
    validate_v5_selection(selection, record, claim)
    return tuple(r['text'] for r in selection['queries'])


def verify_binding(record,claim):
    binding = record['collector_plan']
    if (tuple(binding['plan']['queries']) != verified_queries(record,claim)
            or binding['search_group_digest'] != record['suggestion_selection']['search_digest']):
        raise ValueError('V5 binding changed')
