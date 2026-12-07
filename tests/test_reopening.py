"""Reopening checks use synthetic pages and the saved browser only."""
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from datetime import datetime
from zoneinfo import ZoneInfo

from emag_monitor.reopening import ReopeningWatch
from emag_monitor.handoff_client import BrowserUnavailable
from emag_monitor.__main__ import notify, run_watch


URL = 'https://www.emag.ro/synthetic/c'
PAGE = '''<div id="card_grid"><div class="js-product-data" data-name="Synthetic product">
<a href="/synthetic-product/pd/TEST/">Synthetic product</a>
<p class="product-new-price">100<sup>00</sup></p></div></div>'''


class ReopeningTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.config = {'timezone': 'Europe/Bucharest',
                       'monitoring': {'event_date': '2026-11-06', 'reopening_alert_enabled': True,
                                      'poll_interval_seconds': 180},
                       'watches': [{'enabled': True, 'category_urls': [URL]}]}
        self.watch = ReopeningWatch(self.config, self.db)

    def test_two_readable_checks_send_once_and_survive_restart(self):
        with patch('emag_monitor.handoff_client.fetch', return_value=PAGE) as fetch, \
                patch('emag_monitor.__main__.notify', return_value='synthetic-receipt') as send:
            self.assertFalse(self.watch.check())
            send.assert_not_called()
            self.assertTrue(self.watch.check())
            self.assertTrue(ReopeningWatch(self.config, self.db).check())
            self.assertEqual(fetch.call_count, 2)
            fetch.assert_called_with(URL)
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs['priority'], 5)
            self.assertEqual(send.call_args.args[3], 'https://www.emag.ro/')

    def test_unavailable_and_maintenance_pages_reset_confirmation(self):
        for failure in [BrowserUnavailable('Synthetic HTTP 503', retryable=True),
                        '<title>Preparing Black Friday</title>',
                        '<title>Preparing</title><a href="/synthetic/pd/TEST/">Preview</a>',
                        '<title>eMAG Captcha</title>' + PAGE]:
            with self.subTest(failure=type(failure).__name__), \
                    patch('emag_monitor.handoff_client.fetch', side_effect=[PAGE, failure, PAGE, PAGE]), \
                    patch('emag_monitor.__main__.notify', return_value='synthetic-receipt') as send:
                self.db.execute('DELETE FROM site_reopening_alerts')
                self.db.commit()
                self.watch.confirmations = 0
                self.assertFalse(self.watch.check())
                self.assertFalse(self.watch.check())
                self.assertFalse(self.watch.check())
                send.assert_not_called()
                self.assertTrue(self.watch.check())

    def test_failed_notification_is_retried_without_marking_sent(self):
        with patch('emag_monitor.handoff_client.fetch', return_value=PAGE), \
                patch('emag_monitor.__main__.notify', side_effect=[OSError('Synthetic outage'), 'synthetic-receipt']) as send:
            self.assertFalse(self.watch.check())
            self.assertFalse(self.watch.check())
            self.assertFalse(self.watch.completed())
            self.assertTrue(self.watch.check())
            self.assertEqual(send.call_count, 2)

    def test_run_watch_checks_every_30_seconds_then_resumes_price_scan(self):
        event = datetime(2026, 11, 6, 9, tzinfo=ZoneInfo('Europe/Bucharest'))
        after = datetime(2026, 11, 7, tzinfo=ZoneInfo('Europe/Bucharest'))
        args = SimpleNamespace(backend='handoff', notify=True, html=None)
        with patch('emag_monitor.__main__.datetime') as clock, \
                patch('emag_monitor.handoff_client.ready', side_effect=[True, False, True, True]), \
                patch('emag_monitor.handoff_client.fetch', return_value=PAGE) as fetch, \
                patch('emag_monitor.__main__.notify', return_value='synthetic-receipt') as send, \
                patch('emag_monitor.__main__.scan', return_value=0) as scan, \
                patch('emag_monitor.__main__.time.sleep') as sleep:
            clock.now.side_effect = [event, event, event, event, after]
            run_watch(self.config, self.db, args)
            self.assertEqual(fetch.call_count, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [30, 10, 30, 180])
            send.assert_called_once()
            scan.assert_called_once()

    def test_new_event_date_can_alert_again(self):
        self.db.execute('INSERT INTO site_reopening_alerts VALUES (?,?)', ('2025-11-07', 'old-synthetic'))
        self.db.commit()
        self.assertFalse(self.watch.completed())

    def test_ntfy_payload_carries_urgent_priority_and_requires_a_receipt(self):
        config = {'notifications': {'server': 'https://ntfy.example.test',
                                   'topic_env': 'SYNTHETIC_TOPIC', 'token_env': 'SYNTHETIC_TOKEN'}}
        from unittest.mock import MagicMock
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = b'{"event":"message","topic":"synthetic","id":"synthetic-receipt"}'
        with patch.dict('os.environ', {'SYNTHETIC_TOPIC': 'synthetic', 'SYNTHETIC_TOKEN': 'synthetic-token'}), \
                patch('emag_monitor.__main__.urlopen', return_value=response) as publish:
            self.assertEqual(notify(config, 'Synthetic title', 'Synthetic body', priority=5), 'synthetic-receipt')
            self.assertEqual(json.loads(publish.call_args.args[0].data)['priority'], 5)
