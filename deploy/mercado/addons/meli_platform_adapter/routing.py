"""Server-side routing policy. Local stores never use the legacy fallback."""
from dataclasses import dataclass
import os
import re

from .errors import PlatformError

MX_PROXY = 'http://10.88.0.1:3128'


@dataclass(frozen=True)
class Route:
    code: str

    @property
    def proxies(self):
        if self.code == 'global':
            return None
        if (self.code != 'mx_01' or os.getenv('MELI_MX_PROXY_URL') != MX_PROXY
                or os.getenv('MELI_MX_ENABLED') != '1'):
            raise PlatformError(503, '墨西哥网络出口未配置或已关闭')
        return {'https': MX_PROXY}


def require_node(role):
    if role not in ('source', 'replica') or os.getenv('MELI_NODE_ROLE') != role:
        raise PlatformError(403, '本节点未获准执行该操作')


def local_app_id():
    value = os.getenv('MELI_MX_CLIENT_ID', '')
    if not re.fullmatch('[1-9][0-9]{0,30}', value):
        raise PlatformError(503, '请配置本土应用 ID')
    return value


def local_app():
    require_node('source')
    secret = os.getenv('MELI_MX_CLIENT_SECRET')
    if not secret:
        raise PlatformError(503, '本土应用未配置')
    return local_app_id(), secret


def route_for_identity(identity):
    if identity.get('account_type') == 'global':
        return Route('global')
    if (identity.get('account_type') != 'local' or identity.get('company_id') != 1
            or identity.get('site') != 'MLM' or identity.get('egress_code') != 'mx_01'
            or identity.get('oauth_app_id') != local_app_id()):
        raise PlatformError(403, '墨西哥店铺身份不匹配')
    route = Route('mx_01')
    if not route.proxies:
        raise PlatformError(503, '墨西哥网络出口不可用')
    return route


def route_for(store):
    if store.account_type == 'global':
        return Route('global')
    pilot = os.getenv('MELI_MX_PILOT_STORE_IDS', '').split(',')
    if str(store.id) not in {s.strip() for s in pilot}:
        raise PlatformError(403, '本土店尚未启用')
    return route_for_identity(dict(account_type=store.account_type, company_id=store.company_id.id,
                                   site=store.site, oauth_app_id=store.oauth_app_id, egress_code=store.egress_code))
