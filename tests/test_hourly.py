"""Hourly scheduling, event handover and live-scan exclusion tests."""
import fcntl
import io
import json
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from emag_monitor.__main__ import AccessFailure, database, hourly_scan_due, main, run_hourly, scan

ROOT=Path(__file__).resolve().parents[1]


class HourlyTests(unittest.TestCase):
    def test_transient_connections_back_off_and_resume_without_manual_help(self):
        args=SimpleNamespace(notify=True,html=None,watch_id=None,limit=3,backend='handoff')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.handoff_client.ready',return_value=True), patch('emag_monitor.__main__.scan',side_effect=[AccessFailure('Synthetic connection failure',retryable=True),AccessFailure('Synthetic timeout',retryable=True),0]) as run, patch('emag_monitor.__main__.time.sleep') as sleep, patch('builtins.print'):
            clock.now.return_value=datetime(2026,10,23,18,tzinfo=timezone.utc)
            self.assertEqual(run_hourly(self.config,db,args),0)
            self.assertEqual([c.args[0] for c in sleep.call_args_list],[30,60])
            self.assertEqual(run.call_count,3)

    def setUp(self):
        self.config=json.loads((ROOT/'watchlist.example.json').read_text())
        self.config['monitoring'].pop('schedule', None)
        self.config['monitoring'].pop('category_overrides_file', None)
        self.config['monitoring'].update(enabled=True,pre_event_schedule='hourly')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_path = Path(self.tmp.name) / 'watchlist.json'
        self.config_path.write_text(json.dumps(self.config))

    def test_ongoing_hourly_schedule_has_no_event_or_year_cutoff(self):
        self.config['monitoring']['schedule'] = 'hourly'
        for now in (datetime(2026,11,6,tzinfo=timezone.utc),
                    datetime(2026,11,8,tzinfo=timezone.utc),
                    datetime(2027,1,1,tzinfo=timezone.utc)):
            with self.subTest(now=now):
                self.assertTrue(hourly_scan_due(self.config, now))
        self.config['monitoring']['enabled'] = False
        self.assertFalse(hourly_scan_due(self.config, now))

    def test_post_event_hourly_command_resumes_after_browser_validation(self):
        self.config['monitoring']['schedule'] = 'hourly'
        self.config_path.write_text(json.dumps(self.config))
        with patch('sys.argv',['emag_monitor','hourly-scan','--notify','--config',str(self.config_path),'--database',str(Path(self.tmp.name)/'test.sqlite3')]), patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.handoff_client.ready',side_effect=[False,True]), patch('emag_monitor.__main__.scan',return_value=0) as run, patch('emag_monitor.__main__.time.sleep') as sleep, patch('builtins.print'):
            clock.now.return_value=datetime(2026,11,8,12,tzinfo=timezone.utc)
            self.assertEqual(main(),0)
            sleep.assert_called_once_with(10)
            run.assert_called_once()
            self.assertTrue(run.call_args.args[2].notify)
            self.assertTrue(run.call_args.kwargs['stop_on_access_failure'])

    def test_pending_hourly_scan_loads_pwa_edits_before_resuming(self):
        from emag_monitor.configuration import CategoryStore
        self.config['monitoring'].update(schedule='hourly', category_overrides_file=str(Path(self.tmp.name)/'categories.json'))
        self.config_path.write_text(json.dumps(self.config))
        store = CategoryStore(self.config_path)
        args=SimpleNamespace(notify=True,html=None,watch_id=None,limit=3,backend='handoff',config=self.config_path)
        def edit_during_pause(_):
            store.change('mini-home-server', {'enabled': False}, store.read()['revision'])
        with closing(database(':memory:')) as db, patch('emag_monitor.handoff_client.ready',side_effect=[False,True]), patch('emag_monitor.__main__.scan',return_value=0) as run, patch('emag_monitor.__main__.time.sleep',side_effect=edit_during_pause), patch('builtins.print'):
            self.assertEqual(run_hourly(self.config,db,args),0)
            resumed_config=run.call_args.args[0]
            self.assertFalse(next(w for w in resumed_config['watches'] if w['id']=='mini-home-server')['enabled'])

    def test_hourly_stops_at_bucharest_midnight_on_event_date(self):
        self.assertTrue(hourly_scan_due(self.config,datetime(2026,11,5,21,59,59,tzinfo=timezone.utc)))
        self.assertFalse(hourly_scan_due(self.config,datetime(2026,11,5,22,0,0,tzinfo=timezone.utc)))
        self.assertFalse(hourly_scan_due(self.config,datetime(2026,11,6,9,tzinfo=timezone.utc)))
        self.config['monitoring']['enabled']=False
        self.assertFalse(hourly_scan_due(self.config,datetime(2026,10,23,tzinfo=timezone.utc)))

    def test_hourly_command_after_cutoff_does_not_touch_browser_or_database(self):
        with patch('sys.argv',['emag_monitor','hourly-scan','--notify','--config',str(self.config_path)]), patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.handoff_client.ready') as ready, patch('emag_monitor.__main__.database') as db, patch('builtins.print'):
            clock.now.return_value=datetime(2026,11,5,22,tzinfo=timezone.utc)
            self.assertEqual(main(),0)
            ready.assert_not_called();db.assert_not_called()

    def test_paused_hourly_scan_exits_at_event_cutoff_without_fetching(self):
        args=SimpleNamespace(notify=True,html=None,watch_id=None,limit=3,backend='handoff')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.handoff_client.ready',return_value=False), patch('emag_monitor.__main__.scan') as scan, patch('emag_monitor.__main__.time.sleep') as sleep, patch('builtins.print'):
            clock.now.side_effect=[datetime(2026,11,5,21,59,55,tzinfo=timezone.utc),datetime(2026,11,5,22,tzinfo=timezone.utc)]
            self.assertEqual(run_hourly(self.config,db,args),0)
            scan.assert_not_called();sleep.assert_called_once_with(10)

    def test_hourly_waits_for_validation_then_runs_once_immediately(self):
        args=SimpleNamespace(notify=True,html=None,watch_id=None,limit=3,backend='handoff')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.handoff_client.ready',side_effect=[False,False,True]) as ready, patch('emag_monitor.__main__.scan',return_value=0) as scan, patch('emag_monitor.__main__.notify') as notify, patch('emag_monitor.__main__.time.sleep') as sleep, patch('builtins.print'):
            clock.now.return_value=datetime(2026,10,23,18,tzinfo=timezone.utc)
            self.assertEqual(run_hourly(self.config,db,args),0)
            self.assertEqual(ready.call_count,3)
            self.assertEqual([c.args[0] for c in sleep.call_args_list],[10,10])
            scan.assert_called_once();notify.assert_not_called()
            self.assertTrue(scan.call_args.kwargs['stop_on_access_failure'])

    def test_midscan_challenge_keeps_scan_pending_until_recovery(self):
        args=SimpleNamespace(notify=True,html=None,watch_id=None,limit=3,backend='handoff')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.handoff_client.ready',side_effect=[True,False,True]), patch('emag_monitor.__main__.scan',side_effect=[AccessFailure('Synthetic challenge'),0]) as scan, patch('emag_monitor.__main__.time.sleep') as sleep, patch('builtins.print'):
            clock.now.return_value=datetime(2026,10,23,18,tzinfo=timezone.utc)
            self.assertEqual(run_hourly(self.config,db,args),0)
            self.assertEqual(scan.call_count,2);sleep.assert_called_once_with(10)

    def test_hourly_command_uses_the_shared_notifying_scan_path(self):
        with tempfile.TemporaryDirectory() as root, patch('sys.argv',['emag_monitor','hourly-scan','--notify','--config',str(self.config_path),'--database',str(Path(root)/'test.sqlite3')]), patch('emag_monitor.__main__.datetime') as clock, patch('emag_monitor.handoff_client.ready',return_value=True), patch('emag_monitor.__main__.scan',return_value=0) as run:
            clock.now.return_value=datetime(2026,10,23,18,tzinfo=timezone.utc)
            self.assertEqual(main(),0)
            args=run.call_args.args[2]
            self.assertTrue(args.notify);self.assertEqual(args.backend,'handoff')
            self.assertEqual(run.call_count,1)

    def test_live_scan_skips_while_another_notifier_holds_the_database_lock(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'test.sqlite3'
            args=SimpleNamespace(notify=True,html=None,watch_id=None,limit=3,backend='handoff')
            with closing(database(path)) as db, open(str(path)+'.scan.lock','a') as lock, patch('emag_monitor.__main__.scan_offers',return_value=0) as run, patch('sys.stderr',new=io.StringIO()) as errors:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                self.assertEqual(scan(self.config,db,args),0)
                run.assert_not_called()
                self.assertIn('another live scan',errors.getvalue())
                fcntl.flock(lock,fcntl.LOCK_UN)
                self.assertEqual(scan(self.config,db,args),0)
                run.assert_called_once()
