import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from emag_monitor.unit_status import MAX_AGE, read, write
from emag_monitor.web import health

NOW = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)


class UnitStatusTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'units.json'

    def test_written_states_are_read_back_and_failures_stay_unknown(self):
        states = {'a.service': True, 'b.timer': False}
        def active(unit):
            if unit == 'c.service':
                raise ValueError
            return states[unit]
        with patch('emag_monitor.statistics.unit_active', side_effect=active):
            write(self.path, ('a.service', 'b.timer', 'c.service'), NOW)
        self.assertEqual(read(self.path, NOW), states)
        self.assertFalse(self.path.with_name('units.json.tmp').exists())

    def test_stale_missing_and_malformed_files_give_nothing(self):
        self.assertEqual(read(self.path, NOW), {})
        self.path.write_text('not json')
        self.assertEqual(read(self.path, NOW), {})
        self.path.write_text(json.dumps({'written_utc': NOW.isoformat(), 'units': {'a.service': True}}))
        self.assertEqual(read(self.path, NOW + MAX_AGE + timedelta(seconds=1)), {})

    def test_health_uses_the_file_instead_of_systemd(self):
        self.path.write_text(json.dumps({'written_utc': NOW.isoformat(), 'units': {'pandar-hourly.timer': True, 'pandar-egress.service': False}}))
        with patch('emag_monitor.statistics.unit_active', side_effect=AssertionError), \
             patch('emag_monitor.statistics.browser_mode', side_effect=OSError), \
             patch('emag_monitor.statistics.journal_reports', return_value=[]):
            result = health({'watches': []}, 'synthetic.json', NOW, unit_status_path=self.path)
        self.assertEqual(result['services'], {'hourly_schedule': True, 'event_monitor': None, 'scan_running': None, 'connection': False})


if __name__ == '__main__':
    unittest.main()
