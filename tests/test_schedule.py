"""The compose scheduler: top-of-hour scans, an early scan after recovery, no duplicate after a scan."""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from emag_monitor import __main__ as monitor

ROOT = Path(__file__).resolve().parents[1]


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        handoff = Path(self.tmp.name) / 'handoff.json'
        handoff.write_text(json.dumps({'host_state_directory': self.tmp.name}))
        (Path(self.tmp.name) / 'handoff.sqlite3').touch()
        self.args = SimpleNamespace(config=str(ROOT / 'watchlist.example.json'), handoff_config=str(handoff),
                                    notify=True, html=None, backend='handoff', watch_id=None, limit=3)
        self.db = sqlite3.connect(':memory:')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_next_hour_follows_bucharest_time(self):
        now = datetime(2027, 1, 16, 10, 25, tzinfo=timezone.utc)  # 12:25 in Bucharest
        self.assertEqual(monitor.next_hour(now, 'Europe/Bucharest'), datetime(2027, 1, 16, 11, 0, tzinfo=timezone.utc))

    def run_once(self, times, recoveries):
        clock = iter(times)
        calls = []

        def dispatch(config, state, request_scan):
            calls.append(request_scan())
            return recoveries.pop(0) if recoveries else False
        with patch.object(monitor, 'run_hourly', return_value=0) as hourly, patch('builtins.print'):
            monitor.run_schedule(self.args, self.db, clock=lambda: next(clock), sleep=lambda s: None, dispatch=dispatch, forever=False)
        return hourly, calls

    def test_waits_for_the_top_of_the_hour(self):
        t = lambda m: datetime(2027, 1, 16, 10, m, tzinfo=timezone.utc)
        hourly, calls = self.run_once([t(58), t(59), t(59), datetime(2027, 1, 16, 11, 0, tzinfo=timezone.utc)], [])
        hourly.assert_called_once()
        # Two waits while polling, then the final recovery check after the scan (which must not request a scan).
        self.assertEqual(calls, [True, True, False])

    def test_recovery_starts_a_scan_early_and_is_not_repeated(self):
        t = lambda m: datetime(2027, 1, 16, 10, m, tzinfo=timezone.utc)
        hourly, calls = self.run_once([t(20), t(20)], [True])
        hourly.assert_called_once()
        self.assertEqual(calls, [True, False])
