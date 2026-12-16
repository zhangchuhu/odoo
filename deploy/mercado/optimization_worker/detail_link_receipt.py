"""One-time native extension receipts, bound to the worker attempt and Chrome tab."""
from importlib import import_module
import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qs, parse_qsl, urlsplit

from .domain import _domain

parse_detail_link = import_module(_domain.__name__ + '.detail_link').parse_detail_link
resolve_color = import_module(_domain.__name__ + '.garment_color').resolve_color


def product_url(value, platform):
    parts = urlsplit(value)
    if platform != 'mercado-libre-mx':
        return value
    fragment = [(k, v) for k, v in parse_qsl(parts.fragment, keep_blank_values=True) if k not in ('gid', 'pid')]
    return parts._replace(fragment=''), fragment


def receive(private, message, platform):
    attempt = message.get('attempt')
    if not isinstance(attempt,str) or not re.fullmatch('[a-f0-9]{32}',attempt):
        return {'ok':False}
    from .detail_link_tabs import active_grant
    epoch = active_grant(Path(private),attempt,message.get('tab_id'),message.get('window_id'))
    if not epoch or (message.get('operation')=='detail_link_receipt' and message.get('epoch')!=epoch):
        return {'ok':False}
    directory = Path(private)/'detail-links'/epoch
    try:
        grant = json.loads((directory/'grant').read_text())
        # The mode comes only from the worker's per-attempt grant.
        garment = grant.pop('garment', False) is True
        href = message['href']
        target = parse_detail_link(href)
        # The coordinator extension also owns the Temu detail-only reader.
        if platform == 'mercado-libre-mx' and target['platform'] == 'temu':
            platform = 'temu'
        marker = parse_qs(urlsplit(href).fragment).get('odoo-detail-link')
        tab = message.get('tab_id')
        if (target != grant or platform != grant['platform'] or marker != [attempt]
                or type(tab) is not int or tab < 0):
            return {'ok':False}
        if message['operation']=='detail_link_target':
            try:
                with (directory/'tab').open('x') as out:
                    out.write(str(tab))
            except FileExistsError:
                pass
            if (directory/'tab').read_text() == str(tab):
                return {'ok':True,'target':dict(grant, garment=True) if garment else grant,'epoch':epoch}
        elif message['operation']=='detail_link_receipt' and (directory/'tab').read_text()==str(tab):
            data=message['data']
            if not isinstance(data,dict) or product_url(data['href'],platform)!=product_url(href,platform):
                return {'ok':False}
            if garment:
                data = dict(data)
                data.pop('color_evidence', None)
            elif 'color_evidence' in data:
                resolve_color(grant, data)
            with (directory/'pending').open('x') as out:
                json.dump(data,out)
            os.link(directory/'pending',directory/'receipt')
            return {'ok':True}
    except (ValueError,KeyError,TypeError,OSError):
        pass
    return {'ok':False}
