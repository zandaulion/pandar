"""Synthetic category grids, pagination and conservative detail validation."""
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from emag_monitor.categories import ListingPage, category_scope, clean_page, dry_category_scan, price_hint

ROOT=Path(__file__).resolve().parents[1]
CATEGORY='https://www.emag.ro/desktop-pc/filter/tip-sistem-f1,mini-pc-v1/sort-priceasc/c'
PAGE2=CATEGORY[:-2]+'/p2/c'
URL='https://www.emag.ro/mini-pc-synthetic-32gb-ram/pd/TEST32/'


def listing(url=URL,title='Mini PC Synthetic 32GB RAM',price='1.999',next_url=None):
    return ('<div class="js-product-data" data-name="Outside grid"><a href="/unrelated/pd/IGNORE/">Unrelated</a></div>'
            '<div id="card_grid"><div class="card-item js-product-data" data-name="'+title+'">'
            '<a class="card-v2-title" href="'+url+'">Product</a><p class="product-new-price">'+price+
            '<sup><small>,</small>99</sup> Lei</p></div></div>'+
            ('<link rel="next" href="'+next_url+'">' if next_url else ''))


def detail(price=2000,condition='NewCondition',stock='InStock'):
    data={'@type':'Product','name':'Mini PC Synthetic 32GB RAM','brand':{'name':'Synthetic'},
          'additionalProperty':[{'name':'Memorie RAM','value':'32 GB'}],
          'offers':{'price':price,'priceCurrency':'RON','availability':'https://schema.org/'+stock,
                    'itemCondition':'https://schema.org/'+condition,'seller':{'name':'Synthetic seller'}}}
    return '<script type="application/ld+json">'+json.dumps(data)+'</script>'


class CategoryTests(unittest.TestCase):
    def setUp(self):
        self.config=json.loads((ROOT/'watchlist.example.json').read_text())
        self.watch=next(w for w in self.config['watches'] if w['id']=='mini-home-server')

    def test_grid_only_and_decimal_cents(self):
        page=ListingPage(CATEGORY);page.feed(listing(next_url=PAGE2))
        self.assertEqual(len(page.cards),1)
        self.assertEqual(page.cards[0]['url'],URL)
        self.assertEqual(page.cards[0]['listed_price_ron'],1999.99)
        self.assertEqual(page.pages,{PAGE2})
        self.assertEqual(price_hint('2.499,50 Lei'),2499.5)

    def test_dyson_category_prioritizes_gen5_and_accepts_other_vacuums(self):
        watch=next(w for w in self.config['watches'] if w['id']=='dyson-upright')
        gen5=URL.replace('TEST32','GEN5')
        html=listing(title='Aspirator vertical Dyson V15',price='1.999')+listing(url=gen5,title='Aspirator vertical Dyson Gen5',price='2.999')
        fetch=Mock(side_effect=[html,detail().replace('Mini PC Synthetic 32GB RAM','Aspirator vertical Dyson Gen5'),detail().replace('Mini PC Synthetic 32GB RAM','Aspirator vertical Dyson V15')])
        result=dry_category_scan(CATEGORY,watch,self.config,fetch,sleeper=lambda _:None)
        self.assertEqual(fetch.call_args_list[1].args[0],gen5)
        self.assertEqual(result['eligible_offers'],2)

    def test_pagination_keeps_filter_scope_and_removes_tracking(self):
        page=ListingPage(CATEGORY)
        page.feed(listing(next_url=PAGE2+'?ref=synthetic')+'<a href="/desktop-pc/c">Wrong category scope</a>')
        self.assertEqual(page.pages,{PAGE2})
        self.assertEqual(category_scope(PAGE2),category_scope(CATEGORY))
        self.assertEqual(clean_page(CATEGORY+'?ref=synthetic'),CATEGORY)

    def test_pagination_deduplicates_products_and_checks_actual_offer(self):
        fetch=Mock(side_effect=[listing(next_url=PAGE2),listing(next_url=CATEGORY),detail()])
        result=dry_category_scan(CATEGORY,self.watch,self.config,fetch,sleeper=lambda _:None)
        self.assertEqual(result['status'],'completed')
        self.assertEqual(len(result['pages']),2)
        self.assertEqual(result['unique_products_discovered'],1)
        self.assertEqual(result['eligible_offers'],1)
        self.assertEqual(result['product_details_checked'],1)
        self.assertEqual(result['notifications_sent'],0)
        self.assertTrue(result['listing_coverage_complete'])
        self.assertEqual(fetch.call_count,3)

    def test_page_limit_is_reported_as_incomplete(self):
        result=dry_category_scan(CATEGORY,self.watch,self.config,Mock(side_effect=[listing(next_url=PAGE2),detail()]),max_pages=1,sleeper=lambda _:None)
        self.assertFalse(result['listing_coverage_complete'])
        self.assertEqual(result['remaining_listing_pages'],1)

    def test_listing_price_never_overrides_detail_budget_condition_or_stock(self):
        for product in [detail(price=6000),detail(condition='UsedCondition'),detail(stock='OutOfStock')]:
            result=dry_category_scan(CATEGORY,self.watch,self.config,Mock(side_effect=[listing(),product]),sleeper=lambda _:None)
            self.assertEqual(result['eligible_offers'],0)
            self.assertEqual(result['offers'][0]['status'],'rejected')

    def test_detail_limit_and_listing_rejections_are_explicit(self):
        html=listing(title='Mini PC Synthetic 8GB RAM')
        result=dry_category_scan(CATEGORY,self.watch,self.config,Mock(return_value=html),sleeper=lambda _:None)
        self.assertEqual(result['listing_skip_reasons'],{'listing installed RAM below minimum':1})
        self.assertEqual(result['product_details_checked'],0)
        html=listing()+listing(url=URL.replace('TEST32','SECOND32'))
        result=dry_category_scan(CATEGORY,self.watch,self.config,Mock(side_effect=[html,detail()]),max_products=1,sleeper=lambda _:None)
        self.assertEqual(result['pending_product_details'],1)

    def test_access_failure_stops_without_retrying(self):
        fetch=Mock(side_effect=ValueError('Synthetic CAPTCHA'))
        result=dry_category_scan(CATEGORY,self.watch,self.config,fetch,sleeper=lambda _:None)
        self.assertEqual(result['status'],'failed')
        self.assertEqual(fetch.call_count,1)
        self.assertEqual(result['product_details_checked'],0)

    def test_one_unreadable_product_is_reported_and_next_product_checked(self):
        from emag_monitor.errors import PageCoverageFailure
        html=listing()+listing(url=URL.replace('TEST32','OTHER32'))
        fetch=Mock(side_effect=[html,PageCoverageFailure('Synthetic unreadable offer'),detail()])
        result=dry_category_scan(CATEGORY,self.watch,self.config,fetch,sleeper=lambda _:None)
        self.assertEqual(result['status'],'completed_with_unreadable_products')
        self.assertEqual(result['product_details_checked'],2)
        self.assertEqual(result['readable_product_details'],1)
        self.assertEqual(len(result['unreadable_products']),1)
        self.assertEqual(result['eligible_offers'],1)

    def test_three_consecutive_unreadable_products_stop_the_test(self):
        from emag_monitor.errors import PageCoverageFailure
        html=''.join(listing(url=URL.replace('TEST32','TEST'+str(i))) for i in range(4))
        fetch=Mock(side_effect=[html,*[PageCoverageFailure('Synthetic unreadable offer') for _ in range(3)]])
        result=dry_category_scan(CATEGORY,self.watch,self.config,fetch,sleeper=lambda _:None)
        self.assertEqual(result['status'],'failed')
        self.assertEqual(len(result['unreadable_products']),3)
        self.assertEqual(fetch.call_count,4)
