"""Submit a verified, sealed homepage round once, preserving uncertain receipts."""


def submit_ready(store, record, c, step, *, client, ledger_path, require_live_guard, renew, submit_staged, round_event):
    from .shein_round_submit import classify_round, eligible_round, reserve_round
    request_id = record["request_id"]
    if not record.get('auto_round_version'):
        return step
    index = step['query_index']
    round_event(index, 'round_ready')
    round_event(index, 'submit_start')
    def outcome(value):
        round_event(index, 'round_outcome_' + value)
        return dict(step, round_submission=value)
    scoped = getattr(client, 'research_ledger_enabled', False) is True
    if not eligible_round(record, c, scoped=scoped):
        return outcome('blocked')
    require_live_guard()
    renew(c)
    from .client import APIError
    from .shein_round_submit import observation, HomepageExpired
    try:
        stamp = observation(ledger_path, record, c, step)
    except HomepageExpired:
        from .domain import global_pool
        shared = global_pool.active(record['collector_plan'].get('ranked_policy') or {})
        return dict(step,stage='paused',reason='homepage_pool_expired' if shared else 'homepage_evidence_expired')
    except ValueError:
        return outcome('blocked')
    reservation = reserve_round(store, request_id, c, step, stamp)
    try:
        submit_staged(c, {'observed_at': stamp}, reservation=reservation)
    except (APIError, OSError, ValueError):
        # The committed batch receipt is independent of the upload.
        # A second outage cannot authorize progress or another write.
        try:
            renew(c)
        except (APIError, OSError) as exc:
            if isinstance(exc, APIError) and not exc.transient:
                raise
            current = store.inspect(request_id)
            if current.get('auto_round') == reservation and current['state'] == 'collector_upload_unknown':
                return outcome('reconcile')
            return outcome('blocked')
        current = store.inspect(request_id)
        if current['state'] == 'prepared' and not current.get('completed_homepage_gallery'):
            return outcome('blocked')
    current = store.inspect(request_id)
    return outcome(classify_round(current, index))
