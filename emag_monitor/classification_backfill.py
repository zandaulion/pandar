"""Recover existing cached adjudications from complete, timestamp-aligned local logs."""
from collections import defaultdict
from datetime import datetime, timezone
from .history import product_identity


def restore(db, events):
    grouped=defaultdict(list)
    for timestamp, event in events:
        if event.get('status') in ('eligible','rejected') and event.get('url') and event.get('watch') and not event.get('event'):
            grouped[(event['watch'],product_identity(event['url']))].append((timestamp,event))
    updated=0
    rows=db.execute("SELECT watch,product_id,attempted FROM detail_checks WHERE outcome='readable' AND matches IS NULL").fetchall()
    for watch,code,attempted in rows:
        stamp=datetime.fromtimestamp(attempted,timezone.utc).isoformat()
        row=db.execute("SELECT observed FROM price_history WHERE source='product' AND product_id=? AND observed<=? ORDER BY id DESC LIMIT 1",(code,stamp)).fetchone()
        if not row:continue
        observed=datetime.fromisoformat(row[0]).timestamp()
        if attempted-observed>120:continue
        expected=db.execute("SELECT COUNT(*) FROM price_history WHERE source='product' AND product_id=? AND observed=?",(code,row[0])).fetchone()[0]
        candidates=[event for timestamp,event in grouped[(watch,code)] if observed<=timestamp<=attempted+1]
        unique={(e.get('seller'),e.get('price'),e.get('currency'),e.get('stock'),e.get('condition')):e for e in candidates}
        if not unique or len(unique)<expected:continue
        matches=any(e['status']=='eligible' for e in unique.values())
        db.execute('UPDATE detail_checks SET matches=? WHERE watch=? AND product_id=? AND matches IS NULL',(matches,watch,code))
        updated+=1
    db.commit()
    return updated
