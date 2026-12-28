import unittest
from pathlib import Path
from unittest.mock import patch

import guard


class GuardTest(unittest.TestCase):
    def test_address_and_staleness(self):
        for code, body, elapsed, expected in (
            (200, b"43.130.111.198\n", 1, True), (200, b"43.130.111.199", 1, False),
            (200, b"43.130.111.198", 12, False), (302, b"43.130.111.198", 1, False),
            (200, b"::1", 1, False), (200, b"", 1, False),
        ):
            with patch.object(guard, "HTTPSConnection") as conn, patch.object(
                    guard, "monotonic", side_effect=[0, elapsed]):
                reply = conn.return_value.getresponse.return_value
                reply.status = code
                reply.read.return_value = body
                self.assertEqual(guard.healthy("echo.example.org", "10.0.0.2"), expected)
                self.assertEqual(conn.call_args.kwargs["source_address"], ("10.0.0.2", 0))
                conn.return_value.close.assert_called_once()

    def test_stop_on_drift(self):
        with patch.object(guard, 'healthy', side_effect=[True, False]), patch.object(
                guard, 'Popen') as run, patch.object(guard, 'sleep'), patch.object(guard, 'notify'):
            run.return_value.poll.return_value = None
            with self.assertRaises(SystemExit):
                guard.supervise("echo.example.org", "10.0.0.2")
            run.return_value.kill.assert_called_once()

    def test_fail_before_start(self):
        with patch.object(guard, 'healthy', return_value=False), patch.object(guard, 'Popen') as run:
            with self.assertRaises(SystemExit):
                guard.supervise("echo.example.org", "10.0.0.2")
            run.assert_not_called()

    def test_private_listener(self):
        root = Path(__file__).parent
        squid = (root/'squid.conf.in').read_text().splitlines()
        self.assertEqual([s for s in squid if s.startswith('http_port')], ['http_port 10.88.0.1:3128'])
        self.assertEqual([s for s in squid if s.startswith('http_access')], [
            'http_access allow clients tunnel tls meli target', 'http_access deny all'])
        self.assertIn('acl meli dstdomain -n api.mercadolibre.com', squid)
        self.assertIn('acl clients src 10.88.0.1/32 10.88.0.3/32', squid)
        for name, address in [('server', '10.88.0.3'), ('replica', '10.88.0.1')]:
            config = (root/(name+'.conf.in')).read_text().splitlines()
            self.assertEqual([v for v in config if v.startswith('AllowedIPs')], ['AllowedIPs = '+address+'/32'])


if __name__ == "__main__":
    unittest.main()
