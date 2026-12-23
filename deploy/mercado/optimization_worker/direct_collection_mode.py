"""Route a SHEIN collection using its immutable snapshot policy."""

def is_direct_collection(record):
    payload = record.get('context', {}).get('snapshot', {}).get('payload', {})
    config = payload.get('collection_config') or {}
    if payload.get('collection_mode') == 'card-only-v1':
        return (config.get('platform'),config.get('strategy')) in (
            ('shein-us','shein-home-v1'),('mercado-libre-mx','card-home-v4'))
    return (payload.get('collection_mode') == 'shein-codex-v1'
            and config.get('strategy') == 'shein-home-v1' and config.get('platform') == 'shein-us')


def uses_continuous_search(record):
    payload = record.get('context', {}).get('snapshot', {}).get('payload', {})
    return is_direct_collection(record) and (payload.get('search_mode') == 'continuous-v1' or payload.get('collection_mode') == 'card-only-v1')


def is_shein_quick(record):
    if record.get('task_type') != 'research.bestseller' or not is_direct_collection(record):
        return False
    payload = record['context']['snapshot']['payload']
    return (payload.get('collection_mode') == 'card-only-v1'
            and payload['collection_config']['platform'] == 'shein-us'
            and (payload.get('homepage_selection') or {}).get('selection_mode') == 'text_sales')


def is_shein_quick_gallery(record):
    return record.get('state') == 'candidate_images_pending' and is_shein_quick(record)


def gallery_mode(record):
    import os
    mode = os.environ.get('OPTIMIZATION_SHEIN_GALLERY_MODE', 'legacy')
    return mode if mode in ('compact', 'worker') and is_shein_quick(record) else 'legacy'


def resume_without_source(record):
    return is_shein_quick_gallery(record) and gallery_mode(record) != 'legacy'
