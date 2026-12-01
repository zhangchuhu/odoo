"""Read visible MLM suggestions in a disposable Chrome window on the Mac host."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .domain import PLURAL_WORDS
from .home_suggestions import _normalized

ROOT = Path(__file__).resolve().parent


def read_suggestions(action, prefixes, *, fence):
    if action.get('task_type') != 'research.keywords' or not action.get('request_id'):
        raise ValueError('Expected scoped keyword request')
    claim = action.get('context', {}).get('title_claim', {})
    fields = ('id', 'company_id', 'snapshot_id', 'lease_epoch')
    if (any(type(claim.get(key)) is not int or claim[key] <= 0 for key in fields)
            or claim.get('task_type') != 'research.keywords' or not claim.get('input_hash')):
        raise ValueError('Incomplete keyword observation scope')
    identity = [action['request_id'], *(claim[key] for key in fields), claim['input_hash']]
    fence()
    try:
        budget = max(1, min(60, int(os.getenv('OPTIMIZATION_TITLE_SUGGESTION_SECONDS', '20'))))
    except ValueError:
        budget = 20
    deadline = time.monotonic() + budget
    prefixes = list(dict.fromkeys(prefixes))[:2]
    reads = []
    observations = []
    reason = 'no_suggestions'
    for index, prefix in enumerate(prefixes):
        normalized = [PLURAL_WORDS.get(w, w) for w in _normalized(prefix).split()]
        report = {'prefix': prefix, 'observed_at': datetime.now(timezone.utc).isoformat(), 'state': 'browser_timeout'}
        reads.append(report)
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            reason = 'browser_timeout'
            break
        fence()
        try:
            response = subprocess.run(
                [sys.executable, '-m', 'optimization_worker.title_browser_read', prefix, str(max(.1, remaining / (len(prefixes) - index) - 1))],
                cwd=ROOT.parent, check=True, text=True, capture_output=True, timeout=remaining)
            body = json.loads(response.stdout)
        except subprocess.TimeoutExpired:
            reason = 'browser_timeout'
            break
        except (OSError, subprocess.CalledProcessError, ValueError):
            reason = 'browser_unavailable'
            report['state'] = reason
            break
        fence()
        report['state'] = body.get('state', 'unavailable')
        if body.get('state') != 'observed':
            if body.get('state') in ('browser_timeout', 'page_unavailable'):
                reason = body['state']
            continue
        stamp = datetime.now(timezone.utc).isoformat()
        for row in body['suggestions'][:20]:
            try:
                term = _normalized(row.get('text'))
            except ValueError:
                continue
            if type(row.get('position')) is not int or row['position'] < 1 or [PLURAL_WORDS.get(w, w) for w in term.split()[:len(normalized)]] != normalized:
                continue
            evidence = dict(prefix=prefix, text=row['text'], position=row['position'], observed_at=stamp)
            digest = hashlib.sha256(json.dumps([identity, evidence], sort_keys=True).encode()).hexdigest()
            observations.append(dict(evidence, id='suggestion:' + digest[:24], evidence_sha256=digest))
    fence()
    return {'reads': reads, 'observations': observations, 'fallback_reason': '' if observations else reason}
