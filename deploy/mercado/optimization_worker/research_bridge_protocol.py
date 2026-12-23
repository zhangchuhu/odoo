"""Bounded message adapter; transport and OS-level isolation are required.

This module does not authenticate callers and must not be exposed directly.
"""
import base64
import json

_MAX_MESSAGE = 23 * 1024 * 1024
_REJECT = b'{"accepted":false}'
_ACCEPT = b'{"accepted":true}'
_PROFILE_HINTS = (
    '按 visual_profile.py 的 STYLES、SCENES、SELLING_POINTS 逐项核对 style_codes、scene_codes、selling_point_codes 与本平台显示文本的顺序和拼写。',
    '检查 query_seeds 三条依次为品类或子类、构造或卖点、风格或场景。不得含颜色或尺码。',
    '按 visual_profile.py 的 _PROFILE_FIELDS 核对完整字段、品类及站点语言，清理首尾空格。',
    '按 visual_profile.py 的 _COLLECTION_LIMITS 核对各列表的数量、类型和去重。',
    '核对 category_code 和 query_seeds 首词是否与已登记品类及 anchor 完全一致。',
)


def _profile_hint(error):
    # Never forward raw exceptions, task data, or lease details to the collector.
    from .visual_profile import _COLLECTION_LIMITS
    if error=='profile code and value mapping mismatch':
        return _PROFILE_HINTS[0]
    if error.startswith(('query seed ', 'query_seeds ', 'every query seed ')):
        return _PROFILE_HINTS[1]
    if error in ('visual profile has missing fields','visual profile has unknown fields',
                 'Invalid source visual profile','unknown category code','query_language does not match the marketplace'):
        return _PROFILE_HINTS[2]
    if error.partition(' ')[0] in _COLLECTION_LIMITS:
        return _PROFILE_HINTS[3]
    if error=='Suggestion profile anchor mismatch':
        return _PROFILE_HINTS[4]
_PLAN_GUIDANCE = '检查 category 与 visual_profile.category_code 一致；主页策略提交已封存的搜索词原顺序，其他策略使用 query_seeds 原顺序，搜索词不能包含颜色尺码；校验其他字段及枚举。'
_PLAN_REJECT = json.dumps({'accepted':False,'code':'invalid_plan','guidance':_PLAN_GUIDANCE}, ensure_ascii=False, separators=(',',':')).encode()
_VISUAL_REJECTIONS={
    'Existing visual decision conflicts with current candidate':'visual_decision_conflict',
    'Visual decision conflict':'visual_decision_conflict',
    'Visual decision submission conflict':'visual_decision_conflict',
    'Unverified candidate photo':'visual_photo_unverified',
    'Visual review requires verified candidate photo':'visual_photo_mismatch',
    'Candidate detail differs from confirmed observation':'visual_detail_changed',
    'Candidate page evidence differs':'visual_detail_changed',
    'Visual page verification required':'visual_page_unverified',
    'Unexpected critical_conflict in SHEIN card-v3 verdict':'visual_unexpected_critical_conflict',
    'Invalid card-v3 verdict':'visual_invalid_input',
    'No pending candidate':'visual_not_pending',
}


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out: raise ValueError('Duplicate field')
        out[key] = value
    return out


def _valid_plan_input(data, *, bound=False, snapshot=None):
    """Validate only caller-controlled syntax, before any fenced operation."""
    from .collector_import import _CATEGORIES, disallowed_term
    from .visual_profile import matches_plan_queries, validate_profile
    if isinstance(data,dict) and 'ranked_source' in data:
        if not isinstance(data['ranked_source'],dict) or data.get('strategy') not in ('shein-home-v1','card-home-v4'):
            return False
        data={k:v for k,v in data.items() if k!='ranked_source'}
    if bound and isinstance(data,dict) and 'visual_rules_version' in data:
        from .skirt_set_visual import CATEGORY, VERSIONS
        if (data['visual_rules_version'] not in VERSIONS or data.get('category')!=CATEGORY
                or data.get('strategy') not in ('card-home-v4','shein-home-v1')):
            return False
        data={key:value for key,value in data.items() if key!='visual_rules_version'}
    required={'platform','queries','category','result_limit','source_artifact_id','viewed_source_sha256'}
    if set(data) not in (required,required | {'visual_profile'},required | {'visual_profile','strategy'},required | {'visual_profile','strategy','design_profile'}): return False
    if 'strategy' in data and not ((data['strategy'] in ('staged-v1','visual-v2','card-visual-v3','card-home-v4') and data.get('platform')=='mercado-libre-mx') or (data['strategy']=='shein-home-v1' and data.get('platform')=='shein-us')): return False
    if ('design_profile' in data)!=(data.get('strategy') in ('visual-v2','card-visual-v3','card-home-v4','shein-home-v1')): return False
    queries=data.get('queries')
    if (data.get('platform') not in ('shein-us','mercado-libre-mx') or data.get('category') not in _CATEGORIES
        or type(data.get('result_limit')) is not int or data['result_limit'] < 1
        or not isinstance(data.get('source_artifact_id'),str) or not isinstance(data.get('viewed_source_sha256'),str)
        or not isinstance(queries,list) or (not 1<=len(queries)<=4 if data.get('strategy') in ('shein-home-v1','card-home-v4') else len(queries)!=3)
        or any(not isinstance(q,str) or not q.strip() or len(q)>200 or disallowed_term(q) for q in queries) or len(set(queries))!=len(queries)):
        return False
    if 'visual_profile' in data:
        try: profile=validate_profile(data['visual_profile'],data['platform'])
        except (TypeError,ValueError,KeyError): return False
        if (profile != data['visual_profile'] or profile['category_code'] != data['category']
                or (data.get('strategy')!='card-home-v4' and len(queries)==3 and not matches_plan_queries(profile, data.get('strategy'), queries))): return False
    if data.get('strategy') in ('visual-v2','card-visual-v3','card-home-v4','shein-home-v1'):
        from .visual_v2_rules import validate_plan_design
        try: validate_plan_design(data, (snapshot or {}) if bound else None)
        except (TypeError,ValueError,KeyError): return False
    return True


def valid_step(step):
    if not isinstance(step, dict):
        return False
    if 'round_submission' not in step:
        return True
    return (step.get('stage') == 'round_end'
            and step['round_submission'] in ('continue', 'gallery', 'complete', 'blocked', 'reconcile'))


def staged_complete(operation, response):
    return (operation=='submit_staged' and isinstance(response,dict)
            and set(response)=={'accepted','complete'} and response['accepted'] is True and response['complete'] is True)


def valid_gallery_response(result):
    return (isinstance(result, dict) and set(result) == {'accepted','gallery'} and result['accepted'] is True
            and isinstance(result['gallery'], dict) and set(result['gallery']) == {'stage'}
            and result['gallery']['stage'] in ('manifest','worker','finish','complete','paused','prepared'))


def handle_message(bridge, raw):
    operation = None
    try:
        if type(raw) is not bytes or len(raw) > _MAX_MESSAGE:
            return _REJECT
        message = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(message,dict) or set(message)!={'operation','data'} or not isinstance(message['data'],dict):
            return _REJECT
        operation=message['operation']
        if operation not in ('gallery_advance','visual_batch_next','visual_batch_save','search_next','search_save','search_term_save','search_term_pending','direct_visual_unavailable','direct_visual_photo','direct_gallery_image','direct_gallery_manifest','detail_next','detail_save','candidate_failure','generate_search_terms','prepare_suggestions','record_suggestions','suggestions_unavailable','seal_suggestions','home_expansion_options','reserve_captcha_attempt','captcha_attempt_diagnostic','arm_home_verification','visual_candidate_status','submit_visual_verdict','window_blocked','page_blocked','binding_status','seal_expansion','prior_lease_status','plan','submit','submit_staged','manifest','image','image_saved','finish','reconcile_image','reconcile_evidence'):
            return _REJECT
        data=dict(message['data'])
        if operation == 'plan' and not _valid_plan_input(data): return _PLAN_REJECT
        for key in ('file','screenshot'):
            if key in data:
                if not isinstance(data[key],str) or len(data[key]) > 12*1024*1024: return _REJECT
                data[key]=base64.b64decode(data[key],validate=True)
                if not 0 < len(data[key]) <= 8*1024*1024: return _REJECT
        result=bridge.call(bridge.request_id,operation,data)
        if operation == 'gallery_advance':
            return json.dumps(result).encode() if valid_gallery_response(result) else _REJECT
        if staged_complete(operation,result):
            return b'{"accepted":true,"complete":true}'
        if operation=='candidate_failure' and isinstance(result,dict) and set(result)=={'accepted','failure'} and result['accepted'] is True and result['failure'] in ({'decision':'retry'},{'decision':'skipped'}):
            return json.dumps(result,separators=(',',':')).encode()
        if operation in ('seal_suggestions','generate_search_terms') and isinstance(result,dict) and result.get('accepted') is True and isinstance(result.get('selection'),dict):
            return json.dumps(result,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
        if operation=='home_expansion_options' and isinstance(result,dict) and result.get('accepted') is True and isinstance(result.get('expansion'),dict):
            return json.dumps(result,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
        if operation=='reserve_captcha_attempt' and isinstance(result,dict) and result.get('accepted') is True and isinstance(result.get('captcha'),dict):
            return json.dumps(result,separators=(',',':')).encode()
        if operation=='arm_home_verification' and isinstance(result,dict) and result.get('accepted') is True and isinstance(result.get('watch'),dict):
            return json.dumps(result,separators=(',',':')).encode()
        if operation=='prior_lease_status' and isinstance(result,dict) and set(result)=={'accepted','inactive'} and result['accepted'] is True and type(result['inactive']) is bool:
            return json.dumps(result,separators=(',',':')).encode()
        if operation in ('search_next','search_save','search_term_save','search_term_pending','detail_next','detail_save') and result.get('accepted') is True and valid_step(result.get('step')):
            return json.dumps(result,ensure_ascii=False,allow_nan=False).encode()
        if operation=='binding_status' and isinstance(result,dict) and result.get('accepted') is True and isinstance(result.get('binding'),dict):
            return json.dumps(result,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
        if operation in ('visual_batch_next','visual_batch_save','visual_candidate_status','submit_visual_verdict') and result.get('accepted') is True and isinstance(result.get('visual'),dict):
            return json.dumps(result,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
        return _ACCEPT if result == {'accepted':True} else _REJECT
    except Exception as exc:
        if operation in ('seal_suggestions','generate_search_terms') and isinstance(exc,(TypeError,ValueError)):
            hint=_profile_hint(str(exc))
            if hint:
                return json.dumps(dict(accepted=False,code='invalid_profile',guidance=hint),ensure_ascii=False).encode()
        if operation == 'window_blocked':
            bridge.window_blocker_rejected = True
        if operation=='submit_visual_verdict':
            code=_VISUAL_REJECTIONS.get(str(exc),'visual_unknown')
            return json.dumps({'accepted':False,'code':code},separators=(',',':')).encode()
        return _REJECT
