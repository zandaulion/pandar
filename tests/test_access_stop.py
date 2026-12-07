"""Bounded offline tests for unattended access failure handling."""
import io
import json
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from emag_monitor.__main__ import AccessFailure, check_access, database, run_watch

ROOT = Path(__file__).resolve().parents[1]


class AccessStopTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / 'watchlist.example.json').read_text())
        self.args = SimpleNamespace(watch_id=None, html=None, limit=3, notify=False, backend='http')
        self.event_now = datetime(2026, 11, 6, 9, tzinfo=ZoneInfo('Europe/Bucharest'))

    def test_explicit_block_stops_watch_without_sleep_or_observations(self):
        for send_enabled in (False, True):
            self.args.notify = send_enabled
            with self.subTest(notify=send_enabled), closing(database(':memory:')) as db, patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.__main__.fetch', side_effect=AccessFailure('HTTP 511; CAPTCHA')) as fetch, patch('emag_monitor.__main__.time.sleep') as sleep, patch('emag_monitor.__main__.notify') as send, patch('sys.stderr', new=io.StringIO()):
                clock.now.return_value = self.event_now
                self.assertEqual(run_watch(self.config, db, self.args), 3)
                self.assertEqual(fetch.call_count, 1)
                sleep.assert_not_called()
                self.assertEqual(send.call_count, int(send_enabled))
                self.assertEqual(db.execute('SELECT COUNT(*) FROM observations').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM alerts').fetchone()[0], 0)

    def test_block_notification_failure_cannot_restart_scanning(self):
        self.args.notify = True
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.__main__.fetch', side_effect=AccessFailure('HTTP 410')) as fetch, patch('emag_monitor.__main__.notify', side_effect=ValueError('delivery failed')), patch('sys.stderr', new=io.StringIO()) as output:
            clock.now.return_value = self.event_now
            self.assertEqual(run_watch(self.config, db, self.args), 3)
            self.assertEqual(fetch.call_count, 1)
            self.assertIn('Operational notification failed', output.getvalue())

    def test_transient_errors_back_off_but_challenges_never_retry(self):
        for html, status, retryable in [('', 503, True), ('', 429, True), ('', 410, False), ('', 403, False), ('awswaf', 503, False), ('awswaf', 200, False)]:
            with self.subTest(status=status, html=html), self.assertRaises(AccessFailure) as error:
                check_access(html, status, 'http')
            self.assertEqual(error.exception.retryable, retryable)
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.__main__.fetch', side_effect=[AccessFailure('HTTP 503', retryable=True), KeyboardInterrupt]) as fetch, patch('emag_monitor.__main__.time.sleep') as sleep, patch('sys.stderr', new=io.StringIO()):
            clock.now.return_value = self.event_now
            with self.assertRaises(KeyboardInterrupt):
                run_watch(self.config, db, self.args)
            sleep.assert_called_once_with(360)
            self.assertEqual(fetch.call_count, 2)


class BrowserHandoffWatchTests(unittest.TestCase):
    def test_handoff_waits_locally_and_resumes_without_duplicate_notification(self):
        from emag_monitor.__main__ import AccessFailure, run_watch, database
        config=json.loads((ROOT/'watchlist.example.json').read_text())
        config['monitoring']['reopening_alert_enabled']=False
        args=SimpleNamespace(watch_id=None,html=None,limit=1,notify=True,backend='handoff')
        event=datetime(2026,11,6,9,tzinfo=ZoneInfo('Europe/Bucharest'))
        after=datetime(2026,11,7,0,tzinfo=ZoneInfo('Europe/Bucharest'))
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.handoff_client.ready',side_effect=[True,False,True]) as ready, patch('emag_monitor.__main__.scan',side_effect=[AccessFailure('Synthetic challenge'),0]) as scan, patch('emag_monitor.__main__.notify') as notify, patch('emag_monitor.__main__.time.sleep') as sleep, patch('builtins.print'):
            clock.now.side_effect=[event,event,event,after]
            run_watch(config,db,args)
            self.assertEqual(scan.call_count,2)
            self.assertEqual(ready.call_count,3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list],[10,180])
            notify.assert_not_called()

    def test_before_event_never_checks_or_navigates_browser(self):
        config=json.loads((ROOT/'watchlist.example.json').read_text())
        args=SimpleNamespace(watch_id=None,html=None,limit=1,notify=True,backend='handoff')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.handoff_client.ready') as ready, patch('emag_monitor.__main__.scan') as scan, patch('emag_monitor.__main__.time.sleep') as sleep, patch('builtins.print'):
            clock.now.side_effect=[datetime(2026,10,23,tzinfo=ZoneInfo('Europe/Bucharest')),datetime(2026,11,7,tzinfo=ZoneInfo('Europe/Bucharest'))]
            run_watch(config,db,args)
            ready.assert_not_called();scan.assert_not_called();sleep.assert_called_once_with(60)
