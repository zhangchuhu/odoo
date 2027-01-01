"""One-time native extension receipts, bound to the worker attempt and Chrome tab."""
import base64
from importlib import import_module
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qs, parse_qsl, urlsplit

from .domain import SHEIN_HOSTS, _domain, keyword_collection as keywords
from . import detail_link_diagnostics as diagnostics

parse_detail_link = import_module(_domain.__name__ + '.detail_link').parse_detail_link
resolve_color = import_module(_domain.__name__ + '.garment_color').resolve_color


def mercado_link_color(target):
    """Only a single named colour on a direct listing, never a variation or size ID."""
    if (target['platform'] != 'mercado-libre-mx' or target['item'] != target['listing']
            or len(target['selectors']) != 1):
        return None
    key, value = target['selectors'][0]
    if key.lower() != 'attributes' or not value.startswith('COLOR_SECONDARY_COLOR:'):
        return None
    try:
        raw = base64.b64decode(value.split(':', 1)[1], validate=True)
        name = raw.decode('utf-8').strip()
    except ValueError:
        return None
    return name if name and len(name) <= 80 and name.isprintable() else None


def identity(target):
    # A landing redirect may rewrite a colour hint. Never discard a mixed
    # attribute, size, SKU, variation ID, product or listing selector.
    def optional(pair):
        key, _ = pair
        if key.lower() in ('color', 'color_id', 'top_gallery_url'):
            return True
        return bool(mercado_link_color(dict(target, selectors=[pair])))
    return dict(target, selectors=[s for s in target['selectors'] if not optional(s)])


def reader_target(target, *, garment):
    # Chrome 0.2.5 calls its rendered colour + main gallery reader "garment".
    # Only the worker owns the destination. For encoded colours it must also
    # compare the visible label with the URL before downloading any images.
    if garment or mercado_link_color(target):
        return dict(target, garment=True)
    return target


def product_url(value, platform):
    parts = urlsplit(value)
    if platform != 'mercado-libre-mx':
        return value
    fragment = [(k, v) for k, v in parse_qsl(parts.fragment, keep_blank_values=True) if k not in ('gid', 'pid')]
    return parts._replace(fragment=''), fragment


def keyword_page(directory, message, grant, platform, epoch, owner):
    from .detail_link_tabs import database

    def outcome(reason, response=None):
        # Only fixed stage codes. Do not retain URLs, owner tokens or card data.
        command = 'keyword_target' if message['operation'] == 'detail_link_target' else 'keyword_receipt'
        try:
            with database(directory.parents[1]) as db:
                db.execute("""INSERT INTO events(job,number,command,result,win,tab,reason)
                    SELECT job,number,?,?,win,tab,? FROM tabs
                    WHERE owner=? AND attempt=?""",
                    (command, 'accepted' if response else 'rejected', reason, owner, epoch))
        except sqlite3.Error:
            pass
        return response or {'ok':False}

    href = message['href']
    code = grant['keyword_sort']
    if platform != grant['platform'] or code not in keywords.ROUNDS[platform]:
        return outcome('platform_mismatch')
    if not keywords.matches_page(grant, href):
        return outcome('search_mismatch')
    if parse_qs(urlsplit(href).fragment, keep_blank_values=True).get('odoo-detail-link') != [owner]:
        return outcome('marker_mismatch')
    binding = directory/'tab'
    if message['operation'] == 'detail_link_target':
        try:
            with binding.open('x') as out:
                out.write(href)
        except FileExistsError:
            if binding.read_text() != href:
                return outcome('page_changed')
        return outcome('marked_page_bound', {'ok':True, 'target':grant, 'epoch':epoch})
    data = message['data']
    if not binding.exists() or binding.read_text() != href:
        return outcome('page_changed')
    if isinstance(data, dict) and data.get('href') != href:
        return outcome('receipt_url_mismatch')
    if (message['operation'] != 'detail_link_receipt' or not isinstance(data,dict) or data.get('sort') != code
            or data.get('query') != grant['query'] or type(data.get('page')) is not int
            or data['page'] != 1 or data.get('complete') is not True):
        return outcome('receipt_invalid')
    cards = data.get('cards')
    if (not isinstance(cards,list) or (not cards and data.get('no_results') is not True)
            or (cards and data.get('no_results')) or any(not isinstance(c,dict) for c in cards)):
        return outcome('cards_invalid')
    with (directory/'pending').open('x') as out:
        json.dump(data,out)
    os.link(directory/'pending',directory/'receipt')
    return outcome('saved', {'ok':True})


def receive(private, message, platform):
    attempt = message.get('attempt')
    if not isinstance(attempt,str) or not re.fullmatch('[a-f0-9]{32}',attempt):
        return {'ok':False}
    from .detail_link_tabs import active_grant
    epoch = active_grant(Path(private),attempt,message.get('tab_id'),message.get('window_id'))
    op = message.get('operation')
    if not epoch or (op in ('detail_link_receipt','detail_link_diagnostic') and message.get('epoch')!=epoch):
        return {'ok':False}
    directory = Path(private)/'detail-links'/epoch
    trace = False

    def outcome(reason, response=None):
        if trace:
            command = 'detail_target' if op == 'detail_link_target' else 'detail_receipt'
            diagnostics.record(Path(private), epoch, command, 'accepted' if response else 'rejected', reason)
        return response or {'ok':False}

    try:
        grant = json.loads((directory/'grant').read_text())
        # One SHEIN extension serves both sites. Only the worker grant sets
        # the site, and both readers must still match the exact granted URL.
        if platform == 'shein':
            platform = grant['platform']
            if platform not in SHEIN_HOSTS:
                return {'ok':False}
        if op == 'detail_link_diagnostic':
            if (platform not in SHEIN_HOSTS or grant.get('platform') != platform or 'keyword_sort' in grant
                    or not (directory/'tab').is_file()):
                return {'ok':False}
            return {'ok':diagnostics.step(Path(private), epoch, message.get('data'))}
        if 'keyword_sort' in grant:
            return keyword_page(directory, message, grant, platform, epoch, attempt)
        # The mode comes only from the worker's per-attempt grant.
        garment = grant.pop('garment', False) is True
        current = grant.pop('capture_mode', None) == 'current_gallery' and not garment
        trace = (platform == grant['platform'] in SHEIN_HOSTS and op in ('detail_link_target','detail_link_receipt'))
        href = message['href']
        target = parse_detail_link(href)
        # The coordinator extension also owns the Temu detail-only reader.
        if platform == 'mercado-libre-mx' and target['platform'] == 'temu':
            platform = 'temu'
        marker = parse_qs(urlsplit(href).fragment).get('odoo-detail-link')
        tab = message.get('tab_id')
        matches = identity(target) == identity(grant) if current else target == grant
        if not matches or platform != grant['platform']:
            return outcome('item_mismatch')
        if marker != [attempt] or type(tab) is not int or tab < 0:
            return outcome('marker_mismatch')
        # Lock the landed URL for this attempt. Only the initial redirect
        # may have rewritten colour hints. PhotoSwipe changes gid/pid.
        if message['operation']=='detail_link_target':
            try:
                with (directory/'tab').open('x') as out:
                    out.write(json.dumps([tab, href]) if current else str(tab))
            except FileExistsError:
                pass
            if current:
                if json.loads((directory/'tab').read_text()) != [tab, href]:
                    return outcome('landed_url_changed')
                reader = dict(target, capture_mode='current_gallery')
                # Previously loaded tabs call their product-level reader
                # 'garment'. This affects only rendering, never the grant.
                if message.get('reader_version') != 2:
                    reader['garment'] = True
                return outcome('bound', {'ok':True, 'target':reader, 'epoch':epoch})
            if (directory/'tab').read_text() == str(tab):
                return outcome('bound', {'ok':True,'target':reader_target(grant, garment=garment),'epoch':epoch})
        elif message['operation']=='detail_link_receipt':
            binding = (directory/'tab').read_text()
            if current:
                bound_tab, initial = json.loads(binding)
                if tab != bound_tab or product_url(initial,platform) != product_url(href,platform):
                    return outcome('landed_url_changed')
            elif binding != str(tab):
                return outcome('tab_mismatch')
            data=message['data']
            if not isinstance(data,dict) or product_url(data['href'],platform)!=product_url(href,platform):
                return outcome('receipt_url_mismatch')
            if garment or current:
                data = dict(data)
                data.pop('color_evidence', None)
            elif 'color_evidence' in data:
                resolve_color(grant, data)
            with (directory/'pending').open('x') as out:
                json.dump(data,out)
            os.link(directory/'pending',directory/'receipt')
            return outcome('saved', {'ok':True})
    except FileExistsError:
        return outcome('duplicate_receipt')
    except OSError:
        return outcome('receipt_io_error')
    except (ValueError,KeyError,TypeError):
        return outcome('invalid_payload')
    return outcome('tab_mismatch')
