"""Route a SHEIN collection using its immutable snapshot policy."""

def is_direct_collection(record):
    payload = record.get('context', {}).get('snapshot', {}).get('payload', {})
    config = payload.get('collection_config') or {}
    return (payload.get('collection_mode') == 'shein-codex-v1'
            and config.get('strategy') == 'shein-home-v1' and config.get('platform') == 'shein-us')


def uses_continuous_search(record):
    payload = record.get('context', {}).get('snapshot', {}).get('payload', {})
    return is_direct_collection(record) and payload.get('search_mode') == 'continuous-v1'
