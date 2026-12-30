"""Push a shipping plan (Full inbound) through the Mercado Libre seller-center.

The developer-platform endpoint (``/marketplace/fbm/inbounds``) only covers the
BTC/B2C inbound flow. CBT Local Fulfillment / FULL ships through the
seller-center web flow instead, so this module reproduces that frontend flow:

1.  GET /content                                    -> suggested inbound window
2.  POST /plan-validation                           -> validate (redirectUrl or popup)
2.5 POST /plan-create                               -> popup path: pass createPlanBody
3.  POST /plans/{planId}/preview/confirm-placements -> confirm (make it live)
5.  GET  /plans/{planId}/inbounds                   -> real inbound id

Login cookies live in the ``meli_cookies`` Supabase table and the CSRF token is
derived from the ``_csrf`` cookie field. See ``meli-shipment-plan-api.md``.
"""

import re

import requests

BASE_URL = 'https://sellers.mercadolibre.com'
CHROME_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
             '(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36')
TIMEOUT = 30


class ShipmentPushError(Exception):
    """Frontend shipment-plan push failure (optionally with HTTP status/plan id)."""

    def __init__(self, message, status=None, plan_id=None):
        super().__init__(message)
        self.status = status
        self.plan_id = plan_id


def get_cookie_from_supabase(supabase_url, service_role_key, seller_id, session=None):
    """Read the current login cookie for ``seller_id`` from the Supabase PostgREST API."""
    if not supabase_url or not service_role_key or not seller_id:
        raise ShipmentPushError('Supabase 配置不完整，无法获取美客多登录态')
    url = supabase_url.rstrip('/') + '/rest/v1/meli_cookies'
    headers = {'apikey': service_role_key, 'Authorization': 'Bearer ' + service_role_key}
    params = {'seller_id': 'eq.' + str(seller_id), 'select': 'cookie'}
    get = (session or requests).get
    try:
        response = get(url, params=params, headers=headers, timeout=TIMEOUT)
    except requests.RequestException:
        raise ShipmentPushError('Supabase 请求失败或超时') from None
    if response.status_code != 200:
        raise ShipmentPushError('Supabase 读取 Cookie 失败（HTTP %s）' % response.status_code,
                                status=response.status_code)
    try:
        rows = response.json()
    except ValueError:
        rows = None
    if (not isinstance(rows, list) or not rows or not isinstance(rows[0], dict)
            or not rows[0].get('cookie')):
        raise ShipmentPushError('Supabase 中不存在 seller_id=%s 的 Cookie' % seller_id)
    return rows[0]['cookie']


def get_csrf_token_from_cookie(cookie):
    """Extract the ``_csrf`` value that powers the frontend CSRF headers."""
    match = re.search(r'(?:^|;\s*)_csrf=([^;]+)', cookie or '')
    if not match or not match.group(1):
        raise ShipmentPushError('Cookie 中不存在 _csrf 字段')
    return match.group(1)


def _new_session():
    session = requests.Session()
    session.trust_env = False
    return session


def _headers(cookie, csrf_token, referer=None):
    return {
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9',
        'Content-Type': 'application/json',
        'Origin': BASE_URL,
        'Referer': referer or BASE_URL + '/listings/list/shipment_planning',
        'User-Agent': CHROME_UA,
        'csrf-token': csrf_token,
        'x-csrf-token': csrf_token,
        'Cookie': cookie,
    }


def _error_message(response):
    try:
        text = (response.text or '').strip()
    except Exception:
        text = ''
    if not text:
        return '美客多前端接口返回错误（HTTP %s）' % response.status_code
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        message = payload.get('message') or payload.get('error')
        if message:
            return '美客多前端接口返回错误（HTTP %s）：%s' % (response.status_code, message)
    return '美客多前端接口返回错误（HTTP %s）：%s' % (response.status_code, text[:200])


def _request(session, method, url, headers, json_body=None, params=None):
    try:
        response = session.request(method, url, headers=headers, json=json_body,
                                   params=params, timeout=TIMEOUT)
    except requests.RequestException:
        raise ShipmentPushError('美客多前端接口请求失败或超时') from None
    if response.status_code not in (200, 202):
        raise ShipmentPushError(_error_message(response), status=response.status_code)
    return response


def get_suggested_date(cookie, csrf_token, session=None):
    """Step 1: return the recommended inbound window id (e.g. ``20261221-20261227``)."""
    session = session or _new_session()
    response = _request(session, 'GET',
                        BASE_URL + '/stock-management/shipment-planning/api/main/content',
                        _headers(cookie, csrf_token), params={'viewType': 'custom'})
    try:
        data = response.json()
    except ValueError:
        raise ShipmentPushError('美客多发货时间窗口响应格式错误') from None
    inbound = data.get('inboundSuggestedDate') if isinstance(data, dict) else None
    date_id = inbound.get('inboundSuggestedDateId') if isinstance(inbound, dict) else None
    if not date_id:
        raise ShipmentPushError('美客多未返回推荐发货时间窗口')
    return str(date_id)


def _normalize_units(units):
    clean = []
    for unit in units or []:
        if not isinstance(unit, dict):
            continue
        inventory_id = str(unit.get('id') or '').strip()
        quantity = unit.get('shipmentUnits')
        if not inventory_id or type(quantity) is not int or quantity < 1:
            raise ShipmentPushError('发货计划商品明细无效（缺少 ML代码 或数量）')
        clean.append({
            'id': inventory_id,
            'shipmentUnits': quantity,
            'recommendedQuantity': None,
            'isStarProduct': False,
            'isSuper': False,
            'benefitId': '-',
            'stockLevel': '-',
            'fcVirtual': {'segment': 'totable'},
        })
    if not clean:
        raise ShipmentPushError('发货计划没有商品明细')
    return clean


def create_plan(cookie, csrf_token, units, estimated_date_id, session=None):
    """Step 2: create the shipping plan; returns the raw JSON (holds ``redirectUrl``)."""
    session = session or _new_session()
    payload = {
        'planType': 'custom',
        'units': _normalize_units(units),
        'estimatedDateId': estimated_date_id,
    }
    response = _request(session, 'POST',
                        BASE_URL + '/stock-management/shipment-planning/api/main/plan-validation',
                        _headers(cookie, csrf_token), json_body=payload)
    try:
        data = response.json()
    except ValueError:
        raise ShipmentPushError('美客多创建发货计划响应格式错误') from None
    if not isinstance(data, dict):
        raise ShipmentPushError('美客多创建发货计划响应格式错误')
    return data


def plan_create(cookie, csrf_token, create_body, session=None):
    """Step 2.5 (popup path): create the plan by passing ``createPlanBody`` verbatim."""
    session = session or _new_session()
    response = _request(session, 'POST',
                        BASE_URL + '/stock-management/shipment-planning/api/main/plan-create',
                        _headers(cookie, csrf_token), json_body=create_body)
    try:
        data = response.json()
    except ValueError:
        raise ShipmentPushError('美客多创建发货计划响应格式错误') from None
    if not isinstance(data, dict):
        raise ShipmentPushError('美客多创建发货计划响应格式错误')
    return data


def _extract_plan_id(create_result):
    redirect_url = create_result.get('redirectUrl') if isinstance(create_result, dict) else None
    match = re.search(r'/plans/(\d+)/', str(redirect_url or ''))
    if not match:
        raise ShipmentPushError('美客多创建发货计划未返回 planId')
    return match.group(1)


def confirm_placements(cookie, csrf_token, plan_id, session=None):
    """Step 3: confirm the inbound placements, making the plan effective."""
    session = session or _new_session()
    referer = '%s/shipping/plans/%s/inbounds' % (BASE_URL, plan_id)
    _request(session, 'POST',
             BASE_URL + '/api/shipping/plans/%s/preview/confirm-placements' % plan_id,
             _headers(cookie, csrf_token, referer))
    return plan_id


def get_inbounds(cookie, csrf_token, plan_id, session=None):
    """Step 5: read the real inbound id (and warehouse) for a confirmed plan."""
    session = session or _new_session()
    referer = '%s/shipping/plans/%s/inbounds' % (BASE_URL, plan_id)
    response = _request(session, 'GET',
                        BASE_URL + '/api/shipping/plans/%s/inbounds' % plan_id,
                        _headers(cookie, csrf_token, referer))
    try:
        data = response.json()
    except ValueError:
        raise ShipmentPushError('美客多入库信息响应格式错误') from None
    if isinstance(data, list) and data and isinstance(data[0], dict):
        inbound_id = data[0].get('inbound_id')
        if inbound_id is not None:
            return str(inbound_id)
    raise ShipmentPushError('美客多未返回入库单号（inbound_id）')


def download_inbound_labels(cookie, csrf_token, inbound_id, inventory_ids, session=None):
    """Download the inbound product-label PDF for ``inventory_ids``.

    Reuses the same seller-center frontend flow as the plan push: the login
    cookie and CSRF token are the only credentials.  Returns the raw PDF bytes.
    """
    session = session or _new_session()
    url = '%s/api/shipping/inbounds/%s/labeling/inventories' % (BASE_URL, inbound_id)
    referer = '%s/shipping/inbounds/%s/labeling' % (BASE_URL, inbound_id)
    payload = {
        'print_options': {
            'printer_type': 'pdf',
            'label_size': '6_x_4',
            'label_type': 'required',
            'columns': 1,
            'source': 'front',
            'restock': False,
        },
        'inventory_ids': [str(i) for i in (inventory_ids or []) if str(i).strip()],
    }
    response = _request(session, 'POST', url, _headers(cookie, csrf_token, referer),
                        json_body=payload)
    return response.content


def push_shipment_plan(supabase_url, service_role_key, seller_id, units, session=None):
    """One-shot: read the login cookie and run date -> create -> confirm -> inbound.

    ``plan-validation`` may return a ``createPlanBody`` (star-products popup)
    instead of a ``redirectUrl``; in that case pass the body verbatim to
    ``plan-create``. The real inbound id is read from the ``inbounds`` API
    instead of guessing ``plan_id + 1``.
    """
    cookie = get_cookie_from_supabase(supabase_url, service_role_key, seller_id, session=session)
    csrf_token = get_csrf_token_from_cookie(cookie)
    session = session or _new_session()
    estimated_date_id = get_suggested_date(cookie, csrf_token, session=session)
    create_result = create_plan(cookie, csrf_token, units, estimated_date_id, session=session)
    if 'redirectUrl' in create_result:
        plan_id = _extract_plan_id(create_result)
    else:
        create_body = create_result.get('createPlanBody')
        if not isinstance(create_body, dict):
            raise ShipmentPushError('美客多创建发货计划返回异常（缺少 createPlanBody）')
        create_result = plan_create(cookie, csrf_token, create_body, session=session)
        plan_id = _extract_plan_id(create_result)
    confirm_placements(cookie, csrf_token, plan_id, session=session)
    inbound_id = get_inbounds(cookie, csrf_token, plan_id, session=session)
    return {'plan_id': plan_id, 'inbound_id': inbound_id, 'estimated_date_id': estimated_date_id}
