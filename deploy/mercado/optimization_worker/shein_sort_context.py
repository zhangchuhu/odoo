"""Protocol identity for user-selected, URL-marked SHEIN homepage rounds."""

MODE = 'marker-sort-v1'


def applies(record):
    payload = record.get('context', {}).get('snapshot', {}).get('payload', {})
    config = payload.get('collection_config') or {}
    return (payload.get('collection_mode') == 'card-only-v1' and payload.get('search_group_schema') == 5
            and config.get('platform') == 'shein-us' and config.get('strategy') == 'shein-home-v1'
            and config.get('full_homepage') and config.get('homepage_rounds')
            and bool(payload.get('homepage_selection')))


def current_task(claim, history):
    previous = [r for r in history if r['claim']['id'] == claim['id']]
    if not previous:
        return claim['lease_epoch'] == 1
    return all(r.get('sort_protocol') == MODE and
               all(r['claim'].get(k) == claim[k] for k in ('input_hash','company_id','snapshot_id'))
               for r in previous)
