"""Durable recovery triggers: no browser requests or real systemd calls."""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from emag_monitor.handoff import State
from emag_monitor.handoff_recovery import dispatch_once, request_hourly_scan

ROOT=Path(__file__).resolve().parents[1]
BEFORE=datetime(2026,10,23,18,tzinfo=timezone.utc)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.state=State(self.tmp.name)
        self.path=Path(self.tmp.name)/'handoff.sqlite3'
        self.config=json.loads((ROOT/'watchlist.example.json').read_text())
        self.config['monitoring'].pop('schedule', None)
        self.config['monitoring'].update(enabled=True,pre_event_schedule='hourly')
        self.request=Mock(return_value=True)

    def tearDown(self):
        self.state.close();self.tmp.cleanup()

    def dispatch(self,now=BEFORE):
        return dispatch_once(self.config,self.path,request_scan=self.request,now=now)

    def recover(self):
        self.state.attention('Synthetic challenge')
        self.state.restored('Synthetic validated recovery')

    def test_existing_recoveries_are_not_replayed_on_install(self):
        self.recover()
        self.assertEqual(self.dispatch(),0)
        self.request.assert_not_called()

    def test_new_recovery_queues_once_without_waiting_for_notification_delivery(self):
        self.dispatch();self.recover()
        self.assertEqual(self.state.db.execute('SELECT SUM(notified) FROM events').fetchone()[0],0)
        self.assertEqual(self.dispatch(),1)
        self.assertEqual(self.dispatch(),0)
        self.request.assert_called_once()

    def test_attention_alone_never_queues_a_scan(self):
        self.dispatch();self.state.attention('Synthetic unresolved challenge')
        self.assertEqual(self.dispatch(),0)
        self.request.assert_not_called()

    def test_multiple_validated_recoveries_coalesce_into_one_start(self):
        self.dispatch();self.recover();self.recover()
        self.assertEqual(self.dispatch(),1)
        self.assertEqual(self.dispatch(),0)
        self.request.assert_called_once()

    def test_dispatch_failure_remains_pending_for_retry(self):
        self.dispatch();self.recover()
        self.request.side_effect=OSError('Synthetic systemd unavailable')
        with self.assertRaises(OSError):self.dispatch()
        self.request.side_effect=None
        self.assertEqual(self.dispatch(),1)

    def test_no_extra_scan_on_event_date_or_when_disabled(self):
        self.dispatch();self.recover()
        self.assertEqual(self.dispatch(datetime(2026,11,5,22,tzinfo=timezone.utc)),0)
        self.request.assert_not_called()
        self.recover();self.config['monitoring']['enabled']=False
        self.assertEqual(self.dispatch(),0)
        self.request.assert_not_called()

    def test_ongoing_monitoring_recovers_after_event_cutoff(self):
        self.config['monitoring']['schedule'] = 'hourly'
        self.dispatch();self.recover()
        self.assertEqual(self.dispatch(datetime(2026,11,8,12,tzinfo=timezone.utc)),1)
        self.request.assert_called_once()
        self.assertEqual(self.dispatch(datetime(2026,11,8,12,tzinfo=timezone.utc)),0)

    def test_disabled_timer_prevents_recovery_jobs(self):
        with patch('emag_monitor.handoff_recovery.subprocess.run',return_value=SimpleNamespace(returncode=3)) as run:
            self.assertFalse(request_hourly_scan())
            run.assert_called_once()
        with patch('emag_monitor.handoff_recovery.subprocess.run',side_effect=[SimpleNamespace(returncode=0),SimpleNamespace(returncode=0)]) as run:
            self.assertTrue(request_hourly_scan())
            self.assertEqual(run.call_args_list[1].args[0],['systemctl','--user','start','--no-block','pandar-hourly.service'])
