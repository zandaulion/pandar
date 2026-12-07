"""Category-specific listing changes; the first complete scan establishes a baseline."""
from .history import product_identity


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS category_listings (
        watch TEXT, category TEXT, product_id TEXT, name TEXT, price REAL,
        PRIMARY KEY(watch,category,product_id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS category_baselines (
        watch TEXT, category TEXT, PRIMARY KEY(watch,category))''')


class ListingState:
    def __init__(self, db, watch, category):
        self.db, self.watch, self.category = db, watch, category

    def observe(self, cards):
        ready = self.db.execute('SELECT 1 FROM category_baselines WHERE watch=? AND category=?',
                                (self.watch,self.category)).fetchone() is not None
        new = [];changed = []
        for card in cards:
            key = (self.watch,self.category,product_identity(card['url']))
            previous = self.db.execute('SELECT name,price FROM category_listings WHERE watch=? AND category=? AND product_id=?',key).fetchone()
            value = (card['name'],card['listed_price_ron'])
            if previous is None:new.append(key[2])
            elif previous != value:changed.append(key[2])
            self.db.execute('INSERT OR REPLACE INTO category_listings VALUES (?,?,?,?,?)',(*key,*value))
        self.db.execute('INSERT OR IGNORE INTO category_baselines VALUES (?,?)',(self.watch,self.category))
        self.db.commit()
        return {'new_listings':len(new) if ready else None,'changed_listings':len(changed) if ready else None,
                'new_listing_ids':new if ready else [],'changed_listing_ids':changed if ready else [],
                'listing_baseline_created':not ready}
