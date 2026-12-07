"""Scoped category discovery with optional history and offer processing hooks."""
import re
import time
from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlparse, urlunsplit

from .errors import AccessFailure, PageCoverageFailure
from .__main__ import emag_url, evaluate, installed_ram_title, parse

VOID={'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}


def clean_page(url):
    if not emag_url(url):
        raise ValueError('Only HTTPS eMAG category URLs are accepted')
    p=urlparse(url)
    path=re.sub(r'/p1(?=/)', '', unquote(p.path)).rstrip('/')
    query=sorted((k,v) for k,v in parse_qsl(p.query) if k!='ref' and not (k in ('p','page') and v=='1'))
    return urlunsplit(('https','www.emag.ro',path,urlencode(query),''))


def category_scope(url):
    p=urlparse(clean_page(url))
    path=re.sub(r'/p\d+(?=/)', '', p.path)
    query=sorted((k,v) for k,v in parse_qsl(p.query) if k not in ('p','page'))
    return path,urlencode(query)


def page_number(url):
    p=urlparse(url);match=re.search(r'/p(\d+)(?:/|$)',p.path)
    if match:return int(match[1])
    for key,value in parse_qsl(p.query):
        if key in ('p','page') and value.isdigit():return int(value)
    return 1


def price_hint(text, fraction=''):
    # Listing hints may prune a clearly over-budget candidate, never authorize a push.
    text=text.replace('\xa0',' ').strip()
    match=re.search(r'\d[\d. ]*(?:,\d{1,2})?',text)
    if not match:return None
    value=match[0].replace(' ','').replace('.','').replace(',','.')
    cents=re.sub(r'\D','',fraction)
    if cents and len(cents)<=2 and '.' not in value:value+='.'+cents
    try:return float(value)
    except ValueError:return None


class ListingPage(HTMLParser):
    def __init__(self, source):
        super().__init__();self.source=clean_page(source);self.scope=category_scope(source)
        self.stack=[];self.grid=None;self.card=None;self.card_depth=None
        self.price_depth=None;self.sup_depth=None;self.price_text='';self.fraction=''
        self.label_depth=None;self.pagination_label=''
        self.cards=[];self.pages=set();self.grid_found=False

    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag not in VOID:self.stack.append(tag)
        depth=len(self.stack);classes=attrs.get('class','').split()
        if attrs.get('id')=='card_grid':self.grid=depth;self.grid_found=True
        if self.grid is not None and 'js-product-data' in classes:
            self.card={'name':attrs.get('data-name',''),'url':None,'listed_price_ron':None}
            self.card_depth=depth
        if self.card is not None:
            href=attrs.get('href','')
            if tag=='a' and '/pd/' in href:
                url=urljoin(self.source,href)
                if emag_url(url) and (self.card['url'] is None or 'card-v2-title' in classes):
                    p=urlparse(url);self.card['url']=urlunsplit((p.scheme,p.netloc,p.path,'',''))
            if 'product-new-price' in classes:
                self.price_depth=depth;self.price_text='';self.fraction=''
            if tag=='sup' and self.price_depth is not None:self.sup_depth=depth
        if 'js-listing-pagination' in classes:self.label_depth=depth
        if tag in ('a','link') and attrs.get('href'):
            target=urljoin(self.source,attrs['href'])
            if emag_url(target) and urlparse(target).path.rstrip('/').endswith('/c') and category_scope(target)==self.scope:
                target=clean_page(target)
                if target!=self.source:self.pages.add(target)

    def handle_data(self, text):
        if self.price_depth is not None:
            if self.sup_depth is not None:self.fraction+=text
            else:self.price_text+=text
        if self.label_depth is not None:self.pagination_label+=text

    def handle_endtag(self, tag):
        depth=len(self.stack)
        if self.sup_depth==depth:self.sup_depth=None
        if self.price_depth==depth:
            self.card['listed_price_ron']=price_hint(self.price_text,self.fraction)
            self.price_depth=None
        if self.card_depth==depth:
            if self.card and self.card['url']:self.cards.append(self.card)
            self.card=None;self.card_depth=None
        if self.label_depth==depth:self.label_depth=None
        if self.grid==depth:self.grid=None
        if self.stack and self.stack[-1]==tag:self.stack.pop()


def listing_rejection(card, watch, config):
    title=card['name'].lower();filters=watch['filters']
    ceiling=watch.get('max_price_ron')
    if ceiling is None:ceiling=config['defaults'].get('max_price_ron')
    if ceiling is not None and card['listed_price_ron'] is not None and card['listed_price_ron']>ceiling:
        return 'listing price above budget'
    if filters.get('product_type')=='computer':
        if not filters.get('allow_barebones',False) and 'barebone' in title:return 'barebones in listing title'
        ram=installed_ram_title(title)
        if ram is not None and ram<filters.get('minimum_installed_ram_gb',0):
            return 'listing installed RAM below minimum'
    return None


def scan_category(url,watch,config,fetcher,*,max_pages=3,max_products=20,sleeper=time.sleep,recorder=None,
                  offer_handler=None,stop_on_access_failure=False,detail_schedule=None,request_delay=2,report_callback=None,listing_state=None):
    if not emag_url(url) or not urlparse(url).path.rstrip('/').endswith('/c'):
        raise ValueError('Provide an HTTPS eMAG category URL ending in /c')
    if not 1<=max_pages<=50 or not 1<=max_products<=200:raise ValueError('Category test limits exceed allowed bounds')
    if not 0 <= request_delay <= 60:raise ValueError('Request delay must be between 0 and 60 seconds')
    report={'started_utc':datetime.now(timezone.utc).isoformat(),'category_url':clean_page(url),'watch':watch['id'],
            'max_pages':max_pages,'max_product_details':max_products,'pages':[],'listing_skips':[],
            'offers':[],'unreadable_products':[],'deferred_products':[],'page_fetches':0,'notifications_sent':0,'status':'running'}
    queue=[clean_page(url)];visited=set();cards={};all_candidates=[];checked=0;readable=0;listing_finished=False;access_error=None
    matched=set();verified=set();cached_matched=set()
    report.update(new_listings=None,changed_listings=None)
    def load(target):
        if report['page_fetches']:sleeper(request_delay)
        report['page_fetches']+=1
        report['last_requested_url']=target
        return fetcher(target)
    try:
        while queue and len(visited)<max_pages:
            target=queue.pop(0)
            if target in visited:continue
            page=ListingPage(target);page.feed(load(target))
            if not page.grid_found or not page.cards:raise ValueError('Category product grid is missing or empty; inspect access or markup')
            if recorder:
                recorder([{'url':card['url'],'name':card['name'],'price':card['listed_price_ron'],
                           'currency':'RON'} for card in page.cards], 'listing')
            visited.add(target)
            report['pages'].append({'url':target,'cards':len(page.cards),'pagination_label':page.pagination_label.strip()})
            for card in page.cards:
                match=re.search(r'/pd/([^/]+)',card['url']);key=match[1] if match else card['url']
                cards.setdefault(key,card)
            for candidate in sorted(page.pages,key=page_number):
                if candidate not in visited and candidate not in queue:queue.append(candidate)
        listing_finished=not queue
        if listing_state and listing_finished:report.update(listing_state.observe(cards.values()))
        # Resolve scope before any details; every card comes from card_grid only.
        for card in cards.values():
            reason=listing_rejection(card,watch,config)
            if reason:report['listing_skips'].append({**card,'reason':reason})
            else:all_candidates.append(card)
        def rank(card):
            known_ram=bool(re.search(r'\b\d+\s*gb\s+(?:ram|ddr[345])\b',card['name'],re.I))
            preferred=watch.get('preferred_model_families', [])
            model_rank=next((i for i,model in enumerate(preferred) if model.lower() in card['name'].lower()),len(preferred))
            return model_rank,not known_ram,card['listed_price_ron'] if card['listed_price_ron'] is not None else float('inf')
        all_candidates.sort(key=rank)
        consecutive_unreadable=0
        for card in all_candidates:
            known_unreadable=False
            if detail_schedule:
                deferred,known_unreadable=detail_schedule.decision(card)
                if deferred:
                    report['deferred_products'].append({'url':card['url'], **deferred})
                    if deferred.get('matches') is not None:
                        verified.add(card['url'])
                        if deferred['matches']:
                            matched.add(card['url']);cached_matched.add(card['url'])
                    continue
            if checked>=max_products:continue
            checked+=1
            try:
                offers,_=parse(load(card['url']),card['url'])
                if not offers:raise PageCoverageFailure('No structured offers on selected product')
                readable+=1
                if recorder:recorder(offers, 'product')
            except PageCoverageFailure as exc:
                report['unreadable_products'].append({'url':card['url'],'name':card['name'],'reason':str(exc)})
                if detail_schedule:detail_schedule.unreadable(card)
                # Known gaps must not repeatedly hide all later candidates.
                if not known_unreadable:consecutive_unreadable+=1
                if consecutive_unreadable>=3:
                    raise ValueError('Three consecutive newly unreadable products; stopped for markup/access inspection')
                continue
            consecutive_unreadable=0
            product_matches=False
            for offer in offers:
                if offer_handler:
                    reason,sent=offer_handler(offer)
                    report['notifications_sent']+=int(sent)
                else:
                    reason=evaluate(offer,watch,config)
                if reason is None:product_matches=True
                report['offers'].append({k:offer.get(k) for k in ['name','price','currency','seller','stock','condition','installed_ram_gb','url']} | {'status':'rejected' if reason else 'eligible','reason':reason})
            verified.add(card['url'])
            if product_matches:matched.add(card['url'])
            if detail_schedule:detail_schedule.readable(card,product_matches)
        report['status']='completed_with_unreadable_products' if report['unreadable_products'] or any(p['reason']=='unreadable cooldown' for p in report['deferred_products']) else 'completed'
    except AccessFailure as exc:
        if stop_on_access_failure:access_error=exc
        report['status']='failed'
        report['error']=str(exc)
        report['access_blocked']=not exc.retryable
        report['failure_kind']='connection' if exc.retryable else exc.kind
    except (ValueError,OSError) as exc:
        report['status']='failed'
        report['error']=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
    report.update(unique_products_discovered=len(cards),listing_candidates=len(all_candidates),
                  product_details_checked=checked,readable_product_details=readable,pending_product_details=max(0,len(all_candidates)-checked-len(report['deferred_products'])),
                  unchanged_products_skipped=sum(p['reason'].startswith('unchanged') for p in report['deferred_products']),
                  unreadable_products_deferred=sum(p['reason']=='unreadable cooldown' for p in report['deferred_products']),
                  remaining_listing_pages=len([p for p in queue if p not in visited]),
                  listing_coverage_complete=listing_finished,
                  eligible_offers=sum(o['status']=='eligible' for o in report['offers']),
                  filter_matches=len(matched),cached_filter_matches=len(cached_matched),
                  filter_unverified=max(0,len(all_candidates)-len(verified)),
                  finished_utc=datetime.now(timezone.utc).isoformat())
    report['listing_skip_reasons']=dict(Counter(c['reason'] for c in report['listing_skips']))
    if report_callback:report_callback(report)
    if access_error:raise access_error
    return report


# The standalone CLI remains a non-notifying category test.
dry_category_scan = scan_category
