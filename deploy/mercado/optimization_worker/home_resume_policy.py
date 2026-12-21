"""Read-only identity checks before resuming saved collection progress."""
import re
from urllib.parse import urlsplit


def shein_gallery_checkpoint(record, step):
    """Identify verified progress independently of the observation or lease."""
    from .domain import canonical_hash
    if step.get('stage') not in ('manifest', 'image'):
        raise ValueError('No SHEIN browser gallery step')
    pending = record.get('collector_pending') or {}
    confirmed = {key: value.get('digest') for key,value in pending.get('candidate_uploads', {}).items()
                 if value.get('state') == 'confirmed'}
    return canonical_hash({'step': step, 'confirmed_images': confirmed})


def resume_page_matches(stage,expected,observed):
    if not isinstance(expected,dict) or not isinstance(observed,dict) or observed.get('blocked') is not False:return False
    raw=observed.get('url')
    if not isinstance(raw,str):return False
    try:url=urlsplit(raw);port=url.port
    except ValueError:return False
    if url.scheme!='https' or port or url.username or url.password:return False
    platform=expected.get('platform','mercado-libre-mx')
    if platform not in ('mercado-libre-mx','shein-us'):return False
    if stage=='search':
        query=expected.get('query');actual=observed.get('query')
        host='us.shein.com' if platform=='shein-us' else 'listado.mercadolibre.com.mx'
        return (url.hostname==host and (platform!='shein-us' or url.path.startswith('/pdsearch/')) and isinstance(query,str) and bool(query.strip())
                and isinstance(actual,str) and ' '.join(actual.casefold().split())==' '.join(query.casefold().split()))
    if stage in ('detail','gallery'):
        from .collector_import import _identity
        try:pid,_=_identity(raw,platform)
        except (TypeError,ValueError,AttributeError):return False
        if not isinstance(expected.get('product_id'),str) or pid!=expected['product_id'] or pid!=observed.get('product_id'):
            return False
        if stage=='gallery' and platform=='shein-us':
            checkpoint=expected.get('checkpoint')
            gallery=observed.get('gallery')
            return (isinstance(checkpoint,str) and bool(re.fullmatch(r'[a-f0-9]{64}',checkpoint))
                    and isinstance(gallery,dict) and set(gallery)=={'version','checkpoint','area','width','height'}
                    and type(gallery['version']) is int and gallery['version']==1
                    and gallery['checkpoint']==checkpoint and gallery['area']=='viewer'
                    and all(type(gallery[k]) is int and 0<gallery[k]<=100000 for k in ('width','height')))
        return True
    return False
