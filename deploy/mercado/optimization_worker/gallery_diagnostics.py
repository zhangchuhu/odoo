"""Structural diagnostics only. Never persist JS, URLs, page text or error strings."""
import re
import time


_ACTIONS = re.compile(
    r'\.\s*(getState|getApp|getBrowser|listApps|listBrowsers|listTabs|getTab|createBrowserTab|'
    r'getAXStateAndScreenshot|getAXState|getScreenshot|domSnapshot|screenshot|evaluate|claimTab|'
    r'goto|reload|click|pressKey|scroll|paste|'
    r'typeText|readText|writeText|close)\s*\('
)


def browser_event(kind, item, active):
    """Pair starts and ends within one CLI process. A multi-action script is ambiguous."""
    if (kind not in ('item.started', 'item.completed') or not isinstance(item, dict)
            or item.get('type') not in ('mcp_tool_call', 'tool_call')
            or item.get('server') not in ('cua_repl', 'mcp__cua_repl', 'computer-use', 'mcp__computer_use')
            or item.get('tool') not in ('js', 'js_reset')):
        return
    args = item.get('arguments')
    args = args if isinstance(args, dict) else {}
    code = args.get('code')
    names = set(_ACTIONS.findall(code[:8192])) if isinstance(code, str) else set()
    action = next(iter(names)) if len(names) == 1 else 'multiple' if names else item['tool']
    key = item.get('id')
    identified = isinstance(key, str) and 0 < len(key) <= 128
    now = time.monotonic()
    if kind == 'item.started':
        if identified:
            if len(active) >= 64:
                active.pop(next(iter(active)))
            active[key] = (action, now)
        timeout = args.get('timeout_ms')
        budget = timeout if type(timeout) is int and 0 < timeout <= 600000 else 'unspecified'
        return 'browser_start', f'{action}:{budget}'
    prior = active.pop(key, None) if identified else None
    duration = 'unknown'
    if prior:
        if action == 'js':
            action = prior[0]
        duration = int((now - prior[1]) * 1000)
    if tool_failed(item):
        status = 'failed'
    else:
        status = 'returned' if item.get('status') == 'completed' else 'unknown'
    return 'browser_end', f'{action}:{status}:{duration}'


def tool_failed(item):
    result = item.get('result')
    return (item.get('status') in ('failed', 'error') or item.get('error') is not None
            or isinstance(result, dict) and result.get('isError') is True)


def error_text(item):
    # Some tool versions put a generic wrapper first and the cause in a later block.
    error, result = item.get('error'), item.get('result')
    parts = [error.get('message') if isinstance(error, dict) else error]
    blocks = result.get('content') if isinstance(result, dict) else None
    if isinstance(blocks, list):
        parts.extend(b.get('text') for b in blocks[:8] if isinstance(b, dict) and b.get('type') == 'text')
    return '\n'.join(v[:4096] for v in parts if isinstance(v, str)).lower()


def browser_error(message):
    """Return fixed categories only. Do not guess the cause of a generic outage."""
    if 'kernel' in message and ('reset' in message or 'restarted' in message):
        return 'kernel_timeout' if 'timed out' in message or 'timeout' in message else 'kernel_reset'
    if 'timeoutreached' in message:
        return 'native_timeout'
    if 'execution timed out' in message:
        return 'execution_timeout'
    if 'transport closed' in message or 'broken pipe' in message:
        return 'transport_closed'
    if 'receiving end does not exist' in message or 'extension disconnected' in message:
        return 'extension_disconnected'
    if 'no tab with id' in message or 'tab not found' in message or 'tabnotfound' in message:
        return 'tab_not_found'
    if 'no browser' in message or 'browser not found' in message:
        return 'browser_not_found'
    if 'unavailable' in message:
        for word in ('kernel', 'extension', 'browser', 'tab', 'window', 'screenshot', 'server', 'tool'):
            if re.search(r'\b' + word + r'\b', message):
                return word + '_unavailable'
    return None


def bridge_detail(operation, message, response):
    """Record only approved response stages and confirmed classifications."""
    if response.get('accepted') is not True:
        return
    data, binding, failure = (message.get('data'), response.get('binding'), response.get('failure'))
    if operation == 'binding_status' and isinstance(binding, dict):
        context = binding.get('sort_context')
        if isinstance(context, dict):
            index, code = context.get('query_index'), context.get('sort_code')
            if type(index) is int and 0 <= index < 4 and code in ('popular', 'rated'):
                return f'sort_q{index}_{code}'
        step = binding.get('gallery_step')
        stage = step.get('stage') if isinstance(step, dict) else None
        if stage in ('worker', 'manifest', 'image', 'reconcile_image', 'import', 'reconcile_import', 'paused', 'finish', 'complete'):
            return 'gallery_' + stage
    if not isinstance(data, dict):
        return
    if operation == 'search_term_save':
        batches = data.get('batches')
        if isinstance(batches, list) and batches and isinstance(batches[0], dict):
            proof = batches[0].get('sort_proof')
            if isinstance(proof, dict):
                sort, refresh = proof.get('sort_code'), proof.get('refresh')
                if sort in ('popular', 'rated') and refresh in ('initial', 'loaded', 'changed', 'replaced'):
                    return f'sort_proof_{sort}_{refresh}'
    code = data.get('code')
    if operation == 'page_blocked' and code == 'page_unreadable':
        diagnostic = data.get('diagnostic')
        symptom = diagnostic.get('symptom') if isinstance(diagnostic, dict) else None
        if symptom in ('sort_binding_conflict','sort_focus_timeout','sort_target_changed',
                       'sort_native_unavailable','sort_native_menu_unopened','sort_action_unconfirmed',
                       'sort_unconfirmed','sort_refresh_unconfirmed','term_marker_mismatch','homepage_controls_missing'):
            return symptom
    if operation == 'page_blocked' and code in ('browser_unavailable', 'login_required', 'captcha_required', 'page_unreadable'):
        return code
    if (operation == 'candidate_failure' and code in ('gallery_not_available', 'gallery_navigation_failed',
            'product_not_available', 'gallery_image_failed') and isinstance(failure, dict)
            and failure.get('decision') in ('retry', 'skipped')):
        return code + ':' + failure['decision']


def usage_code(usage):
    if not isinstance(usage, dict):
        return
    counts = [usage.get(name) for name in ('input_tokens','cached_input_tokens','output_tokens')]
    if all(type(n) is int and 0 <= n < 10**12 for n in counts) and counts[1] <= counts[0]:
        return ':'.join(map(str, counts))


def usage_summary(db, request, confirmed):
    """Use the final counters of each invocation. Never turn missing data into a saving."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='invocation_telemetry'").fetchone():
        return None
    requests = [request] if isinstance(request,str) else list(dict.fromkeys(request))
    calls, modes, prompts = [], set(), []
    from collections import Counter
    bridge = Counter()
    incomplete = not requests
    for req in requests:
        current = None
        rows = db.execute("""SELECT stage,code FROM invocation_telemetry WHERE request_id=?
            AND stage IN ('gallery_mode','gallery_stage','prompt_chars','process','usage_tokens',
                          'codex_event','bridge') ORDER BY id""", (req,))
        for stage, code in rows:
            if stage == 'process' and code == 'started':
                current = dict(status=None, usage=None, turns=0, gallery=None)
                calls.append(current)
            elif stage == 'bridge':
                bridge[code] += 1
            elif current is None:
                incomplete = True
            elif stage == 'process':
                current['status'] = code
            elif stage == 'gallery_mode' and code in ('legacy','compact','worker','worker_auto'):
                modes.add(code)
            elif stage == 'gallery_stage':
                current['gallery'] = code != 'not_gallery'
            elif stage == 'prompt_chars' and re.fullmatch('[0-9]{1,12}',code):
                prompts.append(int(code))
            elif stage == 'codex_event' and code == 'turn_completed':
                current['turns'] += 1
            elif stage == 'usage_tokens' and re.fullmatch('[0-9]{1,12}(:[0-9]{1,12}){2}',code):
                counts = list(map(int,code.split(':')))
                if counts[1] <= counts[0]:
                    current['usage'] = counts
        if current is None:
            incomplete = True
    incomplete |= any(c['status'] != 'ok' or c['turns'] != 1 or not c['usage'] for c in calls)
    samples = [c['usage'] for c in calls if c['usage']]
    inp, cached, out = map(sum,zip(*samples)) if samples else (0,0,0)
    def receipts(suffix):
        return sum(n for k,n in bridge.items() if k.startswith('candidate_failure:') and k.endswith(suffix))
    return dict(modes=sorted(modes), launches=len(calls), completed_turns=sum(c['turns'] for c in calls),
                usage_samples=len(samples), missing_samples=len(calls)-len(samples), incomplete=incomplete,
                timeouts=sum(c['status']=='timeout' for c in calls),
                gallery_launches=sum(c['gallery'] is True for c in calls),
                search_launches=sum(c['gallery'] is False for c in calls),
                binding_queries=bridge['binding_status:ok']+bridge['binding_status:rejected'],
                advance_calls=bridge['gallery_advance:ok']+bridge['gallery_advance:rejected'],
                image_calls=bridge['direct_gallery_image:ok']+bridge['direct_gallery_image:rejected'],
                max_prompt_chars=max(prompts,default=None), retry_receipts=receipts(':retry:ok'),
                skip_receipts=receipts(':skipped:ok'), input_tokens=inp if samples else None,
                cached_input_tokens=cached if samples else None, uncached_input_tokens=inp-cached if samples else None,
                output_tokens=out if samples else None, known_total_tokens=inp+out if samples else None,
                tokens_per_item=round((inp+out)/confirmed,1) if confirmed > 0 and not incomplete else None)


def handoff_times(db, request):
    """Separate overlapping intervals. Keep gaps within a single lease only."""
    from collections import defaultdict
    from datetime import datetime
    spans = defaultdict(list)
    last = {}
    def gap(name, start, end):
        stamp = last.pop(start,None)
        if stamp and end >= stamp:
            spans[name].append(round((end-stamp).total_seconds()*1000))
    for ts, stage, code, elapsed in db.execute("""SELECT timestamp,stage,code,elapsed_ms
            FROM invocation_telemetry WHERE request_id=? AND stage IN ('bridge','process','gallery_host')
            ORDER BY id""",(request,)):
        now = datetime.fromisoformat(ts)
        if stage == 'bridge' and code == 'direct_gallery_manifest:ok':
            last['manifest'] = now
        elif stage == 'process':
            if code == 'started':
                gap('import_to_start','import',now)
                last['browser'] = now
            else:
                gap('manifest_to_exit','manifest',now)
                last['exit'] = now
                spans['browser'].append(elapsed)
        elif stage == 'gallery_host':
            if code == 'local_start':
                gap('exit_to_local','exit',now)
            elif code == 'imported':
                gap('item','browser',now)
                last['import'] = now
            elif code in ('probe','transfer','reconcile'):
                spans[code].append(elapsed)
    return dict(spans)
