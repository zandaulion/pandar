"""Private phone gateway tests use only synthetic identities and fake browsers."""
import asyncio
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from emag_monitor.handoff import COOKIE, Gateway, State


class HandoffTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(self.tmp.name)
        self.browser = AsyncMock()
        self.browser.inspect.return_value = (False, 'Synthetic challenge remains')
        self.browser.navigate.return_value = (False, 'Synthetic challenge')
        self.config = {'origin':'https://browser.example.test:8447', 'owner_login':'owner@example.test',
                       'product_url':'https://www.emag.ro/synthetic/pd/TEST/'}
        self.gateway = Gateway(self.config, self.browser, self.state)
        self.client = TestClient(TestServer(self.gateway.app()))
        await self.client.start_server()
        self.headers = {'Host':'browser.example.test:8447', 'Tailscale-User-Login':'owner@example.test'}
        response = await self.client.get('/', headers=self.headers)
        self.assertEqual(response.status, 200)
        self.token = response.cookies[COOKIE].value
        self.csrf = re.search(r'name="csrf" content="([^"]+)"', await response.text())[1]
        self.headers.update({'Cookie':COOKIE+'='+self.token,'Origin':self.config['origin'],'X-CSRF-Token':self.csrf})

    async def asyncTearDown(self):
        await self.client.close()
        self.state.close()
        self.tmp.cleanup()

    async def post(self, path, headers=None):
        return await self.client.post('/api/'+path, headers=headers or self.headers)

    async def test_owner_host_origin_and_csrf_are_required(self):
        for key, value in [('Tailscale-User-Login','other@example.test'), ('Host','attacker.example.test'), ('Origin','https://attacker.example.test'), ('X-CSRF-Token','wrong')]:
            headers={**self.headers,key:value}
            response=await self.post('control',headers)
            self.assertEqual(response.status,403,key)
        response=await self.client.get('/',headers={'Host':self.headers['Host']})
        self.assertEqual(response.status,403)
        self.browser.navigate.assert_not_called()

    async def test_control_never_navigates_and_navigation_requires_handoff_end(self):
        self.assertEqual((await self.post('control')).status,200)
        self.assertEqual(self.state.mode,'user_control')
        self.assertEqual((await self.post('navigate')).status,409)
        self.browser.navigate.assert_not_called()
        await self.post('close')
        self.assertEqual((await self.post('navigate')).status,200)
        self.browser.navigate.assert_awaited_once_with(self.config['product_url'])
        self.assertEqual(self.state.mode,'needs_attention')
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM events').fetchone()[0],1)
        await self.post('navigate')
        self.assertEqual(self.state.db.execute('SELECT count(*) FROM events').fetchone()[0],1)

    async def test_successful_check_revokes_control_without_enabling_monitor(self):
        await self.post('control')
        self.browser.inspect.return_value=(True,'Synthetic access passed')
        response=await self.post('check')
        self.assertTrue((await response.json())['ok'])
        self.assertEqual(self.state.mode,'idle')
        self.assertFalse(self.gateway.sessions[self.token].interactive)
        self.browser.navigate.assert_not_called()
        status=await (await self.client.get('/api/status',headers=self.headers)).json()
        self.assertFalse(status['monitoring_enabled'])
        self.assertTrue(status['setup_only'])

    async def test_session_expiry_closes_control_and_persists_pause(self):
        await self.post('control')
        self.gateway.sessions[self.token].expires=time.monotonic()-1
        await asyncio.sleep(1.1)
        self.assertEqual(self.state.mode,'needs_attention')
        self.assertEqual((await self.post('check')).status,401)
        self.browser.inspect.assert_not_called()

    async def test_websocket_origin_and_control_checks(self):
        from aiohttp import WSServerHandshakeError
        with self.assertRaises(WSServerHandshakeError) as error:
            await self.client.ws_connect('/ws',headers=self.headers)
        self.assertEqual(error.exception.status,403)
        await self.post('control')
        with self.assertRaises(WSServerHandshakeError) as error:
            await self.client.ws_connect('/ws',headers={**self.headers,'Origin':'https://attacker.example.test'})
        self.assertEqual(error.exception.status,403)

    async def test_active_vnc_connection_is_closed_on_check(self):
        async def vnc(reader,writer):
            writer.write(b'RFB 003.008\n');await writer.drain()
            await reader.read()
            writer.close();await writer.wait_closed()
        server=await asyncio.start_server(vnc,'127.0.0.1',0)
        self.config['vnc_port']=server.sockets[0].getsockname()[1]
        try:
            await self.post('control')
            ws=await self.client.ws_connect('/ws',headers=self.headers,protocols=['binary'])
            self.assertEqual((await ws.receive()).data,b'RFB 003.008\n')
            response=await self.post('check')
            self.assertEqual(response.status,200)
            self.assertEqual((await ws.receive()).type,WSMsgType.CLOSE)
            self.assertFalse(self.gateway.sessions[self.token].interactive)
            await ws.close()
        finally:
            server.close();await server.wait_closed()

    async def test_monitor_fetch_requires_validated_idle_session(self):
        response=await self.client.post('/api/fetch',headers=self.headers,json={'url':self.config['product_url']})
        self.assertEqual(response.status,423)
        self.browser.fetch.assert_not_called()
        self.browser.inspect.return_value=(True,'Synthetic access passed')
        await self.post('check')
        self.browser.fetch.return_value='<html>Synthetic offer</html>'
        response=await self.client.post('/api/fetch',headers=self.headers,json={'url':self.config['product_url']})
        self.assertEqual(response.status,200)
        self.assertIn('Synthetic offer',(await response.json())['html'])
        await self.post('control')
        response=await self.client.post('/api/fetch',headers=self.headers,json={'url':self.config['product_url']})
        self.assertEqual(response.status,423)
        self.assertEqual(self.browser.fetch.await_count,1)

    async def test_monitor_challenge_revokes_access_and_creates_attention(self):
        from emag_monitor.__main__ import AccessFailure
        self.gateway.access_validated=True
        self.state.set('idle','Synthetic ready')
        self.browser.fetch.side_effect=AccessFailure('Synthetic challenge')
        response=await self.client.post('/api/fetch',headers=self.headers,json={'url':self.config['product_url']})
        self.assertEqual(response.status,423)
        self.assertFalse(self.gateway.access_validated)
        self.assertEqual(self.state.mode,'needs_attention')
        response=await self.client.post('/api/fetch',headers=self.headers,json={'url':self.config['product_url']})
        self.assertEqual(response.status,423)
        self.assertEqual(self.browser.fetch.await_count,1)
        self.assertEqual(self.state.db.execute("SELECT count(*) FROM events WHERE kind='attention'").fetchone()[0],1)

    async def test_tunnel_failure_is_retryable_without_phone_attention(self):
        self.gateway.access_validated=True
        self.state.set('idle','Synthetic ready')
        self.browser.fetch.side_effect=RuntimeError('Page.goto: net::ERR_SOCKS_CONNECTION_FAILED')
        response=await self.client.post('/api/fetch',headers=self.headers,json={'url':self.config['product_url']})
        self.assertEqual(response.status,502)
        self.assertTrue((await response.json())['retryable'])
        self.assertTrue(self.gateway.access_validated)
        self.assertEqual(self.state.mode,'idle')
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM events').fetchone()[0],0)

    async def test_validated_gateway_accepts_public_category_pages(self):
        self.gateway.access_validated=True
        self.state.set('idle','Synthetic ready')
        self.browser.fetch.return_value='<html>Synthetic category listing</html>'
        url='https://www.emag.ro/desktop-pc/filter/tip-sistem-f1,mini-pc-v1/p2/c'
        response=await self.client.post('/api/fetch',headers=self.headers,json={'url':url})
        self.assertEqual(response.status,200)
        self.browser.fetch.assert_awaited_once_with(url)

    async def test_unreadable_product_does_not_claim_captcha_or_revoke_ready_session(self):
        from emag_monitor.errors import PageCoverageFailure
        self.gateway.access_validated=True
        self.state.set('idle','Synthetic ready')
        self.browser.fetch.side_effect=PageCoverageFailure('Synthetic missing offer')
        response=await self.client.post('/api/fetch',headers=self.headers,json={'url':self.config['product_url']})
        self.assertEqual(response.status,422)
        self.assertTrue(self.gateway.access_validated)
        self.assertEqual(self.state.mode,'idle')

    async def test_monitor_fetch_rejects_other_hosts_and_non_product_paths(self):
        self.gateway.access_validated=True
        self.state.set('idle','Synthetic ready')
        for url in ['https://example.test/product','http://www.emag.ro/synthetic/pd/TEST/','https://www.emag.ro/account/']:
            response=await self.client.post('/api/fetch',headers=self.headers,json={'url':url})
            self.assertEqual(response.status,400)
        self.browser.fetch.assert_not_called()


class StateTests(unittest.TestCase):
    def test_exclusive_browser_owner_and_restart_pause(self):
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            state.set('user_control','Synthetic session')
            with self.assertRaisesRegex(ValueError,'already running'):
                State(root)
            state.close()
            restored=State(root)
            self.assertEqual(restored.mode,'needs_attention')
            restored.close()
    def test_new_challenge_after_recovery_gets_a_new_incident(self):
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            state.attention('Synthetic challenge')
            state.attention('Same unresolved challenge')
            self.assertEqual(state.db.execute('SELECT count(*) FROM events').fetchone()[0],1)
            state.restored('Synthetic recovery')
            state.attention('New challenge')
            self.assertEqual(state.db.execute("SELECT count(*) FROM events WHERE kind='attention'").fetchone()[0],2)
            self.assertEqual(state.db.execute("SELECT count(*) FROM events WHERE kind='restored'").fetchone()[0],1)
            state.close()


class NotificationRelayTests(unittest.TestCase):
    def test_resolved_before_delivery_does_not_send_stale_help_or_recovery(self):
        from unittest.mock import patch
        from emag_monitor.handoff_notifications import deliver_once
        with tempfile.TemporaryDirectory() as root:
            state=State(root);state.attention('Synthetic restart',reason='restart');state.restored('Synthetic recovery')
            with patch('emag_monitor.handoff_notifications.notify') as send:
                self.assertEqual(deliver_once({},Path(root)/'handoff.sqlite3','https://browser.example.test'),2)
                send.assert_not_called()
            state.close()

    def test_verification_message_does_not_claim_visible_captcha(self):
        from unittest.mock import patch
        from emag_monitor.handoff_notifications import deliver_once
        with tempfile.TemporaryDirectory() as root:
            state=State(root);state.attention('Synthetic verification',reason='verification')
            with patch('emag_monitor.handoff_notifications.notify') as send:
                deliver_once({},Path(root)/'handoff.sqlite3','https://browser.example.test')
                self.assertEqual(send.call_args.args[1],'eMAG access verification paused')
                self.assertIn('may not be present',send.call_args.args[2])
            state.close()

    def test_successful_attention_send_is_deduplicated(self):
        from unittest.mock import patch
        from emag_monitor.handoff_notifications import deliver_once
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            state.attention('Synthetic challenge')
            with patch('emag_monitor.handoff_notifications.notify') as send:
                self.assertEqual(deliver_once({},Path(root)/'handoff.sqlite3','https://browser.example.test'),1)
                self.assertEqual(deliver_once({},Path(root)/'handoff.sqlite3','https://browser.example.test'),0)
                send.assert_called_once()
            state.close()

    def test_failed_attention_send_remains_pending(self):
        from unittest.mock import patch
        from emag_monitor.handoff_notifications import deliver_once
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            state.attention('Synthetic challenge')
            with patch('emag_monitor.handoff_notifications.notify',side_effect=ValueError('Synthetic failure')):
                with self.assertRaises(ValueError):
                    deliver_once({},Path(root)/'handoff.sqlite3','https://browser.example.test')
            self.assertEqual(state.db.execute('SELECT notified FROM events').fetchone()[0],0)
            state.close()
