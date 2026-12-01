"""Shared input evidence checks for MLM autocomplete title batches."""
import hashlib
import json
import re
import unicodedata
from datetime import datetime

STRATEGY = 'mlm-suggestions-v1'


def refs(value, valid, required=False):
    if (not isinstance(value, list) or (required and not value)
            or any(not isinstance(v, str) or v not in valid for v in value)
            or len(set(value)) != len(value)):
        raise ValueError('标题引用缺失、重复或不属于本轮输入')
    return value


def index_rows(rows):
    if not isinstance(rows, list) or any(not isinstance(r, dict) or
            not isinstance(r.get('id'), str) or not r['id'] for r in rows):
        raise ValueError('来源清单无效')
    result = {r['id']: r for r in rows}
    if len(result) != len(rows):
        raise ValueError('来源标识重复')
    return result


def observation_digest(identity, observation):
    evidence = {key: observation[key] for key in ('prefix', 'text', 'position', 'observed_at')}
    return hashlib.sha256(json.dumps([identity, evidence], sort_keys=True).encode()).hexdigest()


def validate_keywords(body, artifact, *, observation_identity=None):
    facts = index_rows(body.get('visual_facts', []))
    observations = index_rows(body.get('observations', []))
    if not facts and body.get('status') != 'empty':
        raise ValueError('缺少可核实的商品事实')
    evidence = {r['id'] for r in artifact.get('evidence', [])
                if re.fullmatch(r'image:([1-9][0-9]*)', r.get('id', '')) and
                re.fullmatch('artifact:' + r['id'][6:] + ':sha256:[0-9a-f]{64}', r.get('source', ''))}
    verified = [(f.get('name'), f.get('value')) for f in artifact.get('facts', [])
                if f.get('category') == 'visual' and f.get('evidence_ids')
                and all(ref in evidence for ref in f['evidence_ids'])]
    for fact in facts.values():
        if (fact.get('name'), fact.get('value')) not in verified:
            raise ValueError('标题商品事实与当前快照图片证据不符')
    for obs in observations.values():
        if (not all(isinstance(obs.get(k), str) and obs[k].strip() for k in ('text','prefix','observed_at'))
                or not re.fullmatch('[0-9a-f]{64}', str(obs.get('evidence_sha256')))
                or type(obs.get('position')) is not int or obs['position'] < 1
                or datetime.fromisoformat(obs['observed_at']).tzinfo is None):
            raise ValueError('平台联想观察缺少有效来源')
        digest = obs['evidence_sha256']
        if (obs['id'] != 'suggestion:' + digest[:24] or
                (observation_identity is not None and observation_digest(observation_identity, obs) != digest)):
            raise ValueError('平台联想观察与本次任务请求不匹配')
    accepted = set(refs(body.get('accepted_ids', []), observations))
    if 'rejected_suggestions' in body:
        rejected = index_rows(body['rejected_suggestions'])
        if (set(rejected) != set(observations) - accepted
                or any(not isinstance(r.get('reason'), str) or not 0 < len(r['reason'].strip()) <= 240
                       for r in rejected.values())):
            raise ValueError('未采用的联想缺少有效的逐条排除原因')
    cited = set()
    for word in body.get('keywords', []):
        for ref in word.get('evidence_ids', []):
            if ref.startswith('suggestion:') or ref in observations:
                if ref not in accepted or word.get('text') != observations[ref]['text']:
                    raise ValueError('关键词与已采用的联想原文不符')
                cited.add(ref)
    if cited != accepted or accepted.intersection(facts):
        raise ValueError('联想引用与已采用的关键词清单不一致')


# Explicit category and component inflections used for es-MX title research.
PLURAL_WORDS = dict(pair.split(':') for pair in (
    'vestidos:vestido conjuntos:conjunto trajes:traje faldas:falda pantalones:pantalon '
    'shorts:short blusas:blusa camisas:camisa abrigos:abrigo zapatos:zapato mujeres:mujer '
    'monos:mono overoles:overol tops:top chalecos:chaleco blazers:blazer chaquetas:chaqueta '
    'sueteres:sueter cardiganes:cardigan sacos:saco piezas:pieza').split())


def meaningful_words(text):
    folded = unicodedata.normalize('NFKD', text.casefold())
    plain = ''.join(c for c in folded if not unicodedata.combining(c))
    stops = {'con', 'para', 'sin', 'del', 'las', 'los', 'una', 'uno', 'por'}
    def stem(word):
        word = PLURAL_WORDS.get(word, word)
        if word.endswith('ces'):
            return word[:-3] + 'z'
        if word.endswith(('nes', 'res', 'les')):
            word = word[:-2]
        elif word.endswith('s'):
            word = word[:-1]
        return word[:-1] if len(word) > 3 and word.endswith(('a', 'o')) else word
    return {stem(word) for word in re.findall(r'[a-z0-9]+', plain)
            if len(word) > 2 and word not in stops}


def validate_candidate(row, keywords, limit):
    if not isinstance(row, dict) or not isinstance(row.get('text'), str):
        raise ValueError('候选标题无效')
    text = unicodedata.normalize('NFC', row['text'].strip())
    if type(limit) is not int or not 0 < len(text) <= limit:
        raise ValueError('标题为空或超过当前类目字符上限')
    refs(row.get('fact_refs'), index_rows(keywords.get('visual_facts')), required=True)
    observed = index_rows(keywords.get('observations'))
    accepted = refs(keywords.get('accepted_ids'), observed)
    tokens = meaningful_words(text)
    for ref in refs(row.get('suggestion_refs'), accepted):
        source = meaningful_words(observed[ref]['text'])
        distinctive = source - meaningful_words(observed[ref].get('prefix', ''))
        if (not source or len(tokens & source) < min(2, len(source))
                or not distinctive.issubset(tokens)):
            raise ValueError('候选标题与引用的联想词不相符')
    if set(row.get('evidence_ids', [])) != set(row['fact_refs'] + row['suggestion_refs']):
        raise ValueError('标题与证据清单引用不一致')
    return dict(row, text=text)
