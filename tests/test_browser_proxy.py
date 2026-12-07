"""Local proxy validation; no real addresses, accounts or network requests."""
import unittest
from emag_monitor.handoff import Browser, browser_network_options


class BrowserProxyTests(unittest.TestCase):
    def test_explicit_proxy_uses_remote_dns_without_direct_fallback(self):
        options=browser_network_options('socks5://10.0.2.2:1081')
        self.assertEqual(options['proxy'],{'server':'socks5://10.0.2.2:1081','bypass':'<-loopback>'})
        self.assertIn('--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 10.0.2.2',options['args'])
        self.assertIn('--disable-quic',options['args'])
        self.assertIn('--force-webrtc-ip-handling-policy=disable_non_proxied_udp',options['args'])
        self.assertNotIn('direct://',str(options))

    def test_invalid_proxy_never_silently_becomes_a_direct_connection(self):
        for value in ['',False,'http://proxy.example.test:1081','socks5://user:secret@127.0.0.1:1081',
                      'socks5://proxy.example.test:1081','socks5://127.0.0.1','socks5://127.0.0.1:1081/path',
                      'socks5://127.0.0.1:1081?x=1']:
            with self.subTest(value=value), self.assertRaises(ValueError):Browser('/tmp/synthetic-proxy',proxy_server=value)

    def test_unconfigured_browser_remains_supported(self):
        self.assertEqual(browser_network_options(None),{})
