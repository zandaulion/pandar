import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from emag_monitor.__main__ import database
from emag_monitor.categories import scan_category
from emag_monitor.detail_schedule import DetailSchedule
from emag_monitor.listing_state import ListingState
from test_categories import CATEGORY, URL, detail, listing

ROOT=Path(__file__).resolve().parents[1]


class CategoryCountTests(unittest.TestCase):
    def setUp(self):
        self.config=json.loads((ROOT/'watchlist.example.json').read_text())
        self.watch=next(w for w in self.config['watches'] if w['id']=='mini-home-server')
        self.card=dict(url=URL,name='Mini PC Synthetic 32GB RAM',listed_price_ron=1999.99)

    def test_new_changed_counts_have_a_baseline_and_category_scope(self):
        with closing(database(':memory:')) as db:
            state=ListingState(db,self.watch['id'],CATEGORY)
            result=state.observe([self.card])
            self.assertIsNone(result['new_listings']);self.assertTrue(result['listing_baseline_created'])
            result=state.observe([self.card,{**self.card,'url':URL.replace('TEST32','NEW')}])
            self.assertEqual(result['new_listings'],1);self.assertEqual(result['changed_listings'],0)
            result=state.observe([{**self.card,'listed_price_ron':1900}])
            self.assertEqual(result['changed_listings'],1)
            result=state.observe([{**self.card,'listed_price_ron':1900,'name':'Changed title'}])
            self.assertEqual(result['changed_listings'],1)
            other=ListingState(db,self.watch['id'],CATEGORY+'?synthetic=other')
            self.assertIsNone(other.observe([self.card])['new_listings'])

    def test_warm_scan_counts_cached_matches_and_reports_price_changes(self):
        with closing(database(':memory:')) as db:
            policy=DetailSchedule(db,self.watch['id'],refresh_seconds=21600,unreadable_retry_seconds=21600)
            state=ListingState(db,self.watch['id'],CATEGORY)
            def run(documents):
                return scan_category(CATEGORY,self.watch,self.config,Mock(side_effect=documents),sleeper=lambda _:None,
                                     detail_schedule=policy,listing_state=state)
            first=run([listing(),detail()])
            self.assertEqual(first['filter_matches'],1)
            self.assertEqual(first['filter_unverified'],0)
            self.assertTrue(first['listing_baseline_created'])
            second=run([listing()])
            self.assertEqual(second['product_details_checked'],0)
            self.assertEqual(second['filter_matches'],1)
            self.assertEqual(second['cached_filter_matches'],1)
            self.assertEqual(second['new_listings'],0);self.assertEqual(second['changed_listings'],0)
            third=run([listing(price='1.899'),detail(price=1900)])
            self.assertEqual(third['changed_listings'],1)
            self.assertEqual(third['filter_matches'],1)

    def test_unreadable_and_legacy_unknown_cache_never_become_matches(self):
        from emag_monitor.errors import PageCoverageFailure
        with closing(database(':memory:')) as db:
            policy=DetailSchedule(db,self.watch['id'],refresh_seconds=21600,unreadable_retry_seconds=21600)
            policy.readable(self.card)
            result=scan_category(CATEGORY,self.watch,self.config,Mock(return_value=listing()),sleeper=lambda _:None,detail_schedule=policy)
            self.assertEqual(result['filter_matches'],0);self.assertEqual(result['filter_unverified'],1)
            policy.unreadable(self.card)
            result=scan_category(CATEGORY,self.watch,self.config,Mock(return_value=listing()),sleeper=lambda _:None,detail_schedule=policy)
            self.assertEqual(result['filter_matches'],0);self.assertEqual(result['filter_unverified'],1)
            self.assertEqual(result['unreadable_products_deferred'],1)

    def test_partial_listing_does_not_establish_or_overwrite_baseline(self):
        page2=CATEGORY[:-2]+'/p2/c'
        with closing(database(':memory:')) as db:
            state=ListingState(db,self.watch['id'],CATEGORY)
            result=scan_category(CATEGORY,self.watch,self.config,Mock(side_effect=[listing(next_url=page2),detail()]),
                                 sleeper=lambda _:None,listing_state=state,max_pages=1)
            self.assertFalse(result['listing_coverage_complete'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM category_baselines').fetchone()[0],0)

    def test_restore_requires_complete_logs_for_the_exact_recorded_read(self):
        from emag_monitor.classification_backfill import restore
        from emag_monitor.history import record
        from datetime import datetime,timezone
        with closing(database(':memory:')) as db:
            offer=dict(url=URL,name=self.card['name'],price=2000,currency='RON',seller='Synthetic A',stock='InStock',condition='NewCondition')
            record(db,[offer,{**offer,'seller':'Synthetic B'}],observed=datetime.fromtimestamp(100,timezone.utc).isoformat())
            policy=DetailSchedule(db,self.watch['id'],refresh_seconds=21600,unreadable_retry_seconds=21600,clock=lambda:110)
            policy.readable(self.card)
            first=(101,{**offer,'watch':self.watch['id'],'status':'eligible'})
            second=(102,{**offer,'seller':'Synthetic B','watch':self.watch['id'],'status':'rejected'})
            self.assertEqual(restore(db,[first]),0)
            self.assertEqual(restore(db,[first,second]),1)
            self.assertTrue(policy.decision(self.card)[0]['matches'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM price_history').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM alerts').fetchone()[0],0)

    def test_existing_scheduling_schema_preserves_rows_with_unknown_matches(self):
        from emag_monitor.detail_schedule import initialize
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE detail_checks (watch TEXT, product_id TEXT, signature TEXT, attempted REAL, outcome TEXT, next_check REAL, PRIMARY KEY(watch,product_id))')
            db.execute('INSERT INTO detail_checks VALUES (?,?,?,?,?,?)',('synthetic','SYNTHETIC','signature',100,'readable',200))
            initialize(db)
            row=db.execute('SELECT * FROM detail_checks').fetchone()
            self.assertEqual(row,('synthetic','SYNTHETIC','signature',100,'readable',200,None))
