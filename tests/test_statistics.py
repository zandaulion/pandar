import copy
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from emag_monitor.categories import scan_category
from emag_monitor.errors import AccessFailure
from emag_monitor.statistics import deliver, enqueue, journal_reports, main, render, window
from test_categories import CATEGORY, detail, listing

ROOT=Path(__file__).resolve().parents[1]


class StatisticsTests(unittest.TestCase):
    def setUp(self):
        self.config=json.loads((ROOT/'watchlist.example.json').read_text())
        self.config['monitoring'].pop('category_overrides_file', None)
        self.config['monitoring']['hourly_statistics_enabled']=True
        self.now=datetime(2026,10,24,7,5,tzinfo=timezone.utc)
        self.slot,self.start,self.end,_=window(self.config,self.now)
        self.reports=[]
        for watch in [w for w in self.config['watches'] if w['enabled']]:
            self.reports.append(dict(event='category_scan',watch=watch['id'],category_url=watch['category_urls'][0],status='completed',
                page_fetches=2,listing_coverage_complete=True,unique_products_discovered=10,product_details_checked=1,
                pending_product_details=0,unchanged_products_skipped=8,notifications_sent=1,
                filter_matches=2,cached_filter_matches=1,filter_unverified=0,new_listings=1,changed_listings=1,
                new_listing_ids=['SYNTHETICNEW'],changed_listing_ids=['SYNTHETICCHANGED'],
                started_utc='2026-10-24T07:00:00+00:00',finished_utc='2026-10-24T07:00:10+00:00'))

    def test_completed_statistics_totals_and_latest_category_coverage(self):
        result=render(self.config,self.slot,self.start,self.end,self.reports,'idle',False,True)
        self.assertIn('Completed',result['body'])
        self.assertIn('Mini PCs',result['body'])
        self.assertIn('Dyson upright',result['body'])
        self.assertIn('Listings: 10 · Matches: 2',result['body'])
        self.assertIn('New: 1 · Changed: 1',result['body'])
        self.assertIn('Errors: none',result['body'])
        self.assertIn('recent verified checks',result['body'])
        self.assertNotIn('page requests',result['body'])

    def test_paused_running_missing_category_and_tunnel_states_are_candid(self):
        for mode,running,tunnel,expected in [('needs_attention',True,True,'access validation'),('user_control',True,True,'phone controls'),
                                             ('idle',True,True,'still running'),('idle',False,False,'tunnel unavailable')]:
            result=render(self.config,self.slot,self.start,self.end,[],mode,running,tunnel)
            self.assertIn(expected,result['body'])
            self.assertIn('Listings: — · Matches: —',result['body'])
        result=render(self.config,self.slot,self.start,self.end,self.reports[:1],'idle',False,True)
        self.assertIn('Partial scan',result['body'])

    def test_repeated_passes_deduplicate_changes_and_first_baseline_is_explicit(self):
        result=render(self.config,self.slot,self.start,self.end,self.reports+[self.reports[0]],'idle',False,True)
        self.assertEqual(result['body'].count('New: 1 · Changed: 1'),2)
        baseline={**self.reports[0],'new_listings':None,'changed_listings':None,'listing_baseline_created':True}
        result=render(self.config,self.slot,self.start,self.end,[baseline],'idle',False,True)
        self.assertIn('baseline established',result['body'])
        blocked={**baseline,'unique_products_discovered':0,'listing_coverage_complete':False,'access_blocked':True,'status':'failed'}
        result=render(self.config,self.slot,self.start,self.end,[blocked],'needs_attention',False,True)
        self.assertIn('Listings: — · Matches: —',result['body'])
        self.assertIn('access blocked',result['body'])

    def test_outbox_receipts_deduplicate_and_failed_delivery_retries_original_payload(self):
        payload={'title':'Synthetic statistics','body':'Synthetic counts'}
        with closing(sqlite3.connect(':memory:')) as db:
            enqueue(db,self.slot,payload)
            sender=Mock(side_effect=ValueError('Synthetic delivery failure'))
            with self.assertRaises(ValueError):deliver(self.config,db,sender)
            self.assertIsNone(db.execute('SELECT receipt FROM hourly_statistics').fetchone()[0])
            enqueue(db,self.slot,{'title':'Changed snapshot','body':'Later values'})
            sender=Mock(return_value='synthetic-receipt')
            self.assertEqual(deliver(self.config,db,sender),1)
            self.assertEqual(sender.call_args.args[1:],(payload['title'],payload['body']))
            self.assertEqual(deliver(self.config,db,sender),0)
            sender.assert_called_once()

    def test_windows_respect_hourly_grace_event_rolling_hour_and_dst(self):
        _,start,end,unit=window(self.config,self.now)
        self.assertEqual(start.minute,0);self.assertEqual(unit,'pandar-hourly.service')
        early=self.now.replace(minute=2)
        self.assertEqual(window(self.config,early)[1].hour,start.hour-1)
        event=datetime(2026,11,6,8,5,tzinfo=timezone.utc)
        _,start,end,unit=window(self.config,event)
        self.assertEqual(end-start,timedelta(hours=1));self.assertEqual(unit,'pandar-event-day.service')
        first=window(self.config,datetime(2026,10,25,0,10,tzinfo=timezone.utc))[0]
        second=window(self.config,datetime(2026,10,25,1,10,tzinfo=timezone.utc))[0]
        self.assertNotEqual(first,second)
        _,start,end,_=window(self.config,datetime(2026,10,25,1,2,tzinfo=timezone.utc))
        self.assertEqual(end.astimezone(timezone.utc),datetime(2026,10,25,1,tzinfo=timezone.utc))
        self.assertEqual(end.astimezone(timezone.utc)-start.astimezone(timezone.utc),timedelta(hours=1))

    def test_journal_parser_uses_only_structured_category_metrics(self):
        lines=[json.dumps({'MESSAGE':'Synthetic ordinary log'}),json.dumps({'MESSAGE':json.dumps(self.reports[0])}),
               json.dumps({'MESSAGE':json.dumps({'event':'unrelated'})}),'broken-json']
        with patch('emag_monitor.statistics.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout='\n'.join(lines))):
            self.assertEqual(journal_reports('synthetic.service',self.start,self.end),self.reports[:1])

    def test_interrupted_category_emits_partial_counters_before_propagating_captcha(self):
        watch=next(w for w in self.config['watches'] if w['id']=='mini-home-server')
        callback=Mock()
        with self.assertRaises(AccessFailure):
            scan_category(CATEGORY,watch,self.config,Mock(side_effect=[listing(),AccessFailure('Synthetic CAPTCHA')]),
                          sleeper=lambda _:None,report_callback=callback,stop_on_access_failure=True)
        result=callback.call_args.args[0]
        self.assertTrue(result['access_blocked'])
        self.assertEqual(result['page_fetches'],2)
        self.assertEqual(result['product_details_checked'],1)
        self.assertEqual(result['readable_product_details'],0)

    def test_statistics_outbox_preserves_product_history_and_alert_rows(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE alerts (watch TEXT,price REAL)')
            db.execute('INSERT INTO alerts VALUES (?,?)',('synthetic',100))
            enqueue(db,self.slot,{'title':'Synthetic','body':'Counts only'})
            deliver(self.config,db,Mock(return_value='synthetic-receipt'))
            self.assertEqual(db.execute('SELECT * FROM alerts').fetchall(),[('synthetic',100)])

    def test_preview_never_opens_database_or_publishes(self):
        with patch('sys.argv',['statistics','--database','/tmp/synthetic-unused.sqlite3','--handoff-config','/tmp/synthetic-unused.json','--preview']), \
             patch('emag_monitor.statistics.Path.read_text',return_value=json.dumps(self.config)), \
             patch('emag_monitor.statistics.datetime',wraps=datetime) as clock, \
             patch('emag_monitor.statistics.journal_reports',return_value=self.reports), \
             patch('emag_monitor.statistics.browser_mode',return_value='idle'), \
             patch('emag_monitor.statistics.unit_active',return_value=False), \
             patch('emag_monitor.statistics.sqlite3.connect') as connect, \
             patch('emag_monitor.statistics.deliver') as send,patch('builtins.print'):
            clock.now.return_value=self.now
            self.assertEqual(main(),0)
            connect.assert_not_called();send.assert_not_called()
