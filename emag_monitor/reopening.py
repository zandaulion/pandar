"""One event-day reopening alert through the existing saved browser and ntfy."""
from .errors import PageCoverageFailure


class ReopeningWatch:
    def __init__(self, config, db):
        self.config, self.db = config, db
        self.confirmations = 0
        self.event_date = config['monitoring']['event_date']
        self.url = next((url for watch in config['watches'] if watch.get('enabled')
                         for url in watch.get('category_urls', [])), None)
        if not self.url:
            raise ValueError('Reopening monitoring needs an enabled category watch')
        db.execute('''CREATE TABLE IF NOT EXISTS site_reopening_alerts
                      (event_date TEXT PRIMARY KEY, receipt TEXT NOT NULL)''')
        db.commit()

    def completed(self):
        return self.db.execute('SELECT 1 FROM site_reopening_alerts WHERE event_date=?',
                               (self.event_date,)).fetchone() is not None

    def check(self):
        """Return true after a confirmed alert; failed deliveries remain retryable."""
        from .handoff_client import fetch
        from .__main__ import check_access, notify, parse
        from .categories import ListingPage

        if self.completed():
            return True
        try:
            html = fetch(self.url)
            offers, _ = parse(html, self.url)
            listing = ListingPage(self.url)
            listing.feed(html)
            readable = bool(offers or any(card.get('name') and card.get('listed_price_ron', 0)
                                          for card in listing.cards))
            check_access(html, 200, 'reopening check', structured=readable)
            if not readable:
                raise PageCoverageFailure('Catalog data is not readable yet')
        except (ValueError, OSError):
            self.confirmations = 0
            print('Reopening check: catalog unavailable; waiting on the saved browser.', flush=True)
            return False
        self.confirmations += 1
        if self.confirmations < 2:
            print('Reopening check: catalog readable; waiting for a second confirmation.', flush=True)
            return False
        try:
            receipt = notify(self.config, 'eMAG is open!',
                             'The eMAG catalog is readable again. Confirmed twice using the saved price-watch browser.',
                             'https://www.emag.ro/', priority=5)
        except (ValueError, OSError):
            print('Reopening notification failed; delivery will be retried.', flush=True)
            return False
        self.db.execute('INSERT INTO site_reopening_alerts VALUES (?,?)', (self.event_date, receipt))
        self.db.commit()
        print('Reopening notification accepted by ntfy; continuing price monitoring.', flush=True)
        return True
