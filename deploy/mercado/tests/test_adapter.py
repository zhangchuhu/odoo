import sys
from pathlib import Path
import unittest
import os
from unittest.mock import patch, MagicMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons'))
from meli_platform_adapter import api, oauth
from meli_platform_adapter.errors import PlatformError

class AdapterTests(unittest.TestCase):
 def test_explicit_proxy_is_used_without_environment_trust(self):
  with patch.dict(os.environ, {'MERCADO_API_HTTPS_PROXY':'http://127.0.0.1:7890'}), patch.object(api.requests,'Session') as factory:
   session=factory.return_value.__enter__.return_value
   api.request('GET','/users/me',token='secret')
   self.assertFalse(session.trust_env)
   self.assertEqual(session.request.call_args.kwargs['proxies'], {'https':'http://127.0.0.1:7890'})
 def test_proxy_with_credentials_is_rejected(self):
  with patch.dict(os.environ, {'MERCADO_API_HTTPS_PROXY':'http://user:password@127.0.0.1:7890'}):
   with self.assertRaises(PlatformError): api.request('GET','/users/me')
 def test_fixed_origin_and_no_redirect_or_environment_credentials(self):
  with patch.object(api.requests,'Session') as factory:
   session=factory.return_value.__enter__.return_value
   api.request('POST','/global/items',token='secret',json={'title':'lamp'})
   self.assertFalse(session.trust_env)
   args,kw=session.request.call_args
   self.assertEqual(args,('POST','https://api.mercadolibre.com/global/items'))
   self.assertEqual(kw['headers']['Authorization'],'Bearer secret')
   self.assertFalse(kw['allow_redirects'])
   self.assertEqual(session.request.call_count,1)
 def test_reject_arbitrary_origin_and_identity_override(self):
  for path in ('https://evil.test','//evil.test','/items/../oauth/token','/items?access_token=x'):
   with self.assertRaises(PlatformError): api.request('GET',path,token='secret')
 def test_network_error_is_redacted_and_not_retried(self):
  with patch.object(api.requests,'Session') as factory:
   session=factory.return_value.__enter__.return_value
   session.request.side_effect=api.requests.Timeout('secret')
   with self.assertRaises(api.requests.RequestException) as ctx: api.request('POST','/global/items',token='secret')
   self.assertNotIn('secret',str(ctx.exception));self.assertEqual(session.request.call_count,1)
 def test_oauth_exchange_uses_adapter(self):
  with patch.object(oauth.api,'request') as req:
   oauth.exchange({'grant_type':'authorization_code','code':'test'})
   self.assertEqual(req.call_args.args,('POST','/oauth/token'))
   self.assertEqual(req.call_args.kwargs['data']['code'],'test')

class LocalRouteTests(unittest.TestCase):
 def setUp(self):
  from types import SimpleNamespace
  from meli_platform_adapter import routing
  self.routing = routing
  self.shop = SimpleNamespace(id=10, account_type='local', company_id=SimpleNamespace(id=1),
                              site='MLM', oauth_app_id='123', egress_code='mx_01')
  env = patch.dict(os.environ, MELI_MX_ENABLED='1', MELI_MX_CLIENT_ID='123',
                   MELI_NODE_ROLE='replica', MELI_MX_PILOT_STORE_IDS='10',
                   MELI_MX_PROXY_URL='http://10.88.0.1:3128', MERCADO_API_HTTPS_PROXY='http://127.0.0.1:7897')
  env.start()
  self.addCleanup(env.stop)

 def test_local_requires_mx_route(self):
  for key, value in [('MELI_MX_ENABLED','0'), ('MELI_MX_PILOT_STORE_IDS','110'), ('MELI_MX_CLIENT_ID','456'),
                     ('MELI_MX_PROXY_URL',''), ('MELI_MX_PROXY_URL','http://127.0.0.1:7897')]:
   with self.subTest(key=key), patch.dict(os.environ,{key:value}), self.assertRaises(PlatformError):
    self.routing.route_for(self.shop)

 def test_local_connect_does_not_fallback(self):
  from meli_platform_adapter import transport
  route = self.routing.route_for(self.shop)
  with patch.object(transport.http.client, 'HTTPSConnection') as connect:
   connect.return_value.connect.side_effect = OSError('down')
   with self.assertRaises(PlatformError):
    transport.send('GET','/users/me',token='test',route=route)
   connect.assert_called_once_with('10.88.0.1',3128,timeout=15)
   connect.return_value.set_tunnel.assert_called_once_with('api.mercadolibre.com',443)
   connect.return_value.request.assert_not_called()

 def test_concurrent_local_and_global_sessions_are_isolated(self):
  from concurrent.futures import ThreadPoolExecutor
  from threading import Barrier
  route = self.routing.route_for(self.shop)
  gate = Barrier(2)
  def call(session,method,url,**kwargs):
   gate.wait(timeout=3)
   self.assertFalse(session.trust_env)
   self.assertFalse(kwargs['allow_redirects'])
   self.assertEqual(url,'https://api.mercadolibre.com/users/me')
   return kwargs['proxies']['https']
  with patch.object(api.requests.Session, 'request', call), ThreadPoolExecutor(max_workers=2) as executor:
   futures = [executor.submit(api.request,'GET','/users/me',route=r) for r in (route,None)]
   self.assertEqual([f.result() for f in futures], ['http://10.88.0.1:3128','http://127.0.0.1:7897'])

 def test_global_proxy_unchanged(self):
  route = self.routing.route_for(self.shop)
  with patch.object(api.requests, 'Session') as factory:
   request = factory.return_value.__enter__.return_value.request
   oauth.exchange({},route=route)
   self.assertEqual(request.call_args.kwargs['proxies'],{'https':'http://10.88.0.1:3128'})
   oauth.exchange({})
   self.assertEqual(request.call_args.kwargs['proxies'],{'https':'http://127.0.0.1:7897'})

if __name__=='__main__': unittest.main()
