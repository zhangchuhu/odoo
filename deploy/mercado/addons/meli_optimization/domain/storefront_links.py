"""Public Mercado Libre México links for screening result rows."""
import base64
import re
import unicodedata
from urllib.parse import urlencode, urlsplit


def screening_storefront_url(item_id, payload=None, site_variant_ids=()):
    if not re.fullmatch(r'MLM[0-9]+', item_id):
        return False

    payload = payload or {}
    host = 'articulo.mercadolibre.com.mx'
    item_path = '/MLM-' + item_id[3:] + '-'
    try:
        permalink = urlsplit(payload.get('permalink') or '')
    except (ValueError, AttributeError):
        permalink = urlsplit('')
    if (permalink.scheme in ('http', 'https') and permalink.netloc == host
            and re.fullmatch(re.escape(item_path) + r'[A-Za-z0-9_%.-]*_JM', permalink.path)):
        path = permalink.path
    else:
        title = unicodedata.normalize('NFKD', payload.get('title') or '').encode('ascii', 'ignore').decode()
        slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')
        path = item_path + (slug + '-' if slug else '') + '_JM'

    url = 'https://' + host + path
    members = {str(variant_id) for variant_id in site_variant_ids}
    if not members:
        return url
    variations = {str(row.get('id')): row for row in payload.get('variations') or []}
    colors = set()
    for member in members:
        color_names = {
            attr['value_name'].strip()
            for attr in variations.get(member, {}).get('attribute_combinations') or []
            if attr.get('id') in ('COLOR_SECONDARY_COLOR', 'COLOR')
            and isinstance(attr.get('value_name'), str) and attr['value_name'].strip()
        }
        if len(color_names) != 1:
            return url
        colors.update(color_names)
    if len(colors) != 1:
        return url

    color = base64.b64encode(colors.pop().encode()).decode()
    return url + '?' + urlencode({'attributes': 'COLOR_SECONDARY_COLOR:' + color,
                                 'picker': 'true', 'quantity': 1})
