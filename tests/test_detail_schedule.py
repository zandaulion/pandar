import copy
import json
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from emag_monitor.__main__ import database, scan
from emag_monitor.categories import scan_category
from emag_monitor.detail_schedule import DetailSchedule
from emag_monitor.errors import AccessFailure, PageCoverageFailure
from test_categories import CATEGORY, URL, detail, listing

ROOT=Path(__file__).resolve().parents[1]


class DetailScheduleTests(unittest.TestCase):
    def setUp(self):
        self.config=json.loads((ROOT/'watchlist.example.json').read_text())
        self.watch=next(w for w in self.config['watches'] if w['id']=='mini-home-server')
        self.card=dict(url=URL,name='Mini PC Synthetic 32GB RAM',listed_price_ron=1999.99)
        self.now=100000

    def policy(self, db, **kwargs):
        return DetailSchedule(db,self.watch['id'],refresh_seconds=kwargs.pop('refresh_seconds',21600),
                              unreadable_retry_seconds=kwargs.pop('unreadable_retry_seconds',21600),clock=lambda:self.now,**kwargs)

    def run_category(self, fetch, policy, **kwargs):
        return scan_category(CATEGORY,self.watch,self.config,fetch,sleeper=lambda _:None,detail_schedule=policy,**kwargs)

    def test_unchanged_listing_saves_requests_but_still_records_hourly_listing_prices(self):
        records=Mock()
        with closing(database(':memory:')) as db:
            policy=self.policy(db)
            first=self.run_category(Mock(side_effect=[listing(),detail()]),policy,recorder=records)
            fetch=Mock(return_value=listing())
            self.now+=3600
            second=self.run_category(fetch,policy,recorder=records)
            self.assertEqual(first['page_fetches'],2)
            self.assertEqual(second['page_fetches'],1)
            self.assertEqual(second['unchanged_products_skipped'],1)
            self.assertEqual(second['pending_product_details'],0)
            self.assertEqual([c.args[1] for c in records.call_args_list],['listing','product','listing'])
            self.now+=21600
            third=self.run_category(Mock(side_effect=[listing(),detail()]),policy)
            self.assertEqual(third['product_details_checked'],1)

    def test_changed_price_title_or_filters_trigger_immediate_check(self):
        with closing(database(':memory:')) as db:
            policy=self.policy(db)
            policy.readable(self.card)
            for card in [{**self.card,'listed_price_ron':1900},{**self.card,'name':'Changed mini PC title'}]:
                self.assertIsNone(policy.decision(card)[0])
            self.assertIsNone(self.policy(db,context={'filters':'changed'}).decision(self.card)[0])
            self.assertIsNone(policy.decision({**self.card,'listed_price_ron':None})[0])
            missing_price={**self.card,'listed_price_ron':None}
            policy.unreadable(missing_price)
            self.assertEqual(policy.decision(missing_price)[0]['reason'],'unreadable cooldown')

    def test_periodic_event_interval_overrides_pre_event_expiry(self):
        with closing(database(':memory:')) as db:
            self.policy(db).readable(self.card)
            self.now+=180
            self.assertIsNotNone(self.policy(db).decision(self.card)[0])
            self.assertIsNone(self.policy(db,refresh_seconds=180).decision(self.card)[0])
            self.policy(db).unreadable(self.card)
            self.now+=3600
            self.assertIsNone(self.policy(db,unreadable_retry_seconds=3600).decision(self.card)[0])

    def test_known_unreadable_pages_do_not_keep_hiding_later_candidates(self):
        html=''.join(listing(url=URL.replace('TEST32','TEST'+str(i))) for i in range(4))
        with closing(database(':memory:')) as db:
            policy=self.policy(db)
            first=self.run_category(Mock(side_effect=[html,*[PageCoverageFailure('Synthetic gap') for _ in range(3)]]),policy)
            self.assertEqual(first['status'],'failed')
            self.assertEqual(first['pending_product_details'],1)
            second=self.run_category(Mock(side_effect=[html,detail()]),policy)
            self.assertEqual(second['unreadable_products_deferred'],3)
            self.assertEqual(second['product_details_checked'],1)
            self.assertEqual(second['eligible_offers'],1)
            self.assertEqual(second['pending_product_details'],0)
            self.now+=21600
            third=self.run_category(Mock(side_effect=[html,*[PageCoverageFailure('Known gap') for _ in range(3)],detail()]),policy)
            self.assertEqual(third['status'],'completed_with_unreadable_products')
            self.assertEqual(third['product_details_checked'],4)

    def test_detail_budget_counts_fetches_instead_of_cached_candidates(self):
        html=listing()+listing(url=URL.replace('TEST32','OTHER32'))
        with closing(database(':memory:')) as db:
            policy=self.policy(db);policy.readable(self.card)
            result=self.run_category(Mock(side_effect=[html,detail()]),policy,max_products=1)
            self.assertEqual(result['unchanged_products_skipped'],1)
            self.assertEqual(result['product_details_checked'],1)
            self.assertEqual(result['pending_product_details'],0)

    def test_captcha_never_becomes_a_cached_unreadable_product(self):
        with closing(database(':memory:')) as db:
            policy=self.policy(db)
            with self.assertRaises(AccessFailure):
                self.run_category(Mock(side_effect=[listing(),AccessFailure('Synthetic CAPTCHA')]),policy,stop_on_access_failure=True)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM detail_checks').fetchone()[0],0)

    def test_failed_notification_does_not_cache_a_success_and_suppress_retry(self):
        with closing(database(':memory:')) as db:
            policy=self.policy(db)
            result=self.run_category(Mock(side_effect=[listing(),detail()]),policy,offer_handler=Mock(side_effect=ValueError('Synthetic send failure')))
            self.assertEqual(result['status'],'failed')
            self.assertIsNone(policy.decision(self.card)[0])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM detail_checks').fetchone()[0],0)

    def test_schedule_persists_after_connection_reopens(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            path=str(Path(root)/'test.sqlite3')
            with closing(database(path)) as db:self.policy(db).readable(self.card)
            with closing(database(path)) as db:self.assertIsNotNone(self.policy(db).decision(self.card)[0])

    def test_non_notifying_scan_does_not_seed_cache_or_send(self):
        config=copy.deepcopy(self.config)
        config['watches']=[{**self.watch,'category_urls':[CATEGORY],'request_delay_seconds':0}]
        args=SimpleNamespace(notify=False,html=None,backend='handoff',limit=1,watch_id=None)
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.fetch',side_effect=[listing(),detail()]), patch('emag_monitor.__main__.notify') as send,patch('builtins.print'):
            self.assertEqual(scan(config,db,args),0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM detail_checks').fetchone()[0],0)
            send.assert_not_called()
