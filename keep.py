#!/usr/bin/env python3
"""Keep everything that was ever pulled about a lot.

The `lots` table is rewritten on every scan and `price_history` only has a few columns, so on their own they forget a lot's
number, category, currency, sale type and every image but the first once the auction house takes the lot down.
`lot_archive` holds one row per lot with the full record as JSON. Rows are only ever added or widened:
a later scan can add or update a value, but an empty value never replaces one that was seen before, and images are
accumulated. Nothing in this table is deleted by any script.

  remember(db, lot, now)   call for every scanned lot (scrape.py, add_sources.py)
  recall(db)               {"site|lot_id": record}  (export.py)
"""
import json

SCHEMA = "CREATE TABLE IF NOT EXISTS lot_archive(site,lot_id,first_seen,last_seen,data, PRIMARY KEY(site,lot_id))"
SKIP = ("scraped_at",)


def ensure(db):
    db.execute(SCHEMA)


def _images(v):
    if isinstance(v, str):
        try: v = json.loads(v or "[]")
        except ValueError: v = [v] if v else []
    return [x for x in (v or []) if x]


def merge(old, new):
    """New values win, but a missing or empty new value keeps the old one; image lists are joined (new order first)."""
    out = dict(old or {})
    for k, v in (new or {}).items():
        if k in SKIP: continue
        if k == "images":
            imgs = _images(v)
            out["images"] = imgs + [x for x in _images(out.get("images")) if x not in imgs]
        elif v is not None and v != "":
            out[k] = v
        else:
            out.setdefault(k, v)
    return out


def remember(db, lot, now):
    row = db.execute("SELECT data FROM lot_archive WHERE site=? AND lot_id=?", (lot["site"], lot["lot_id"])).fetchone()
    data = json.dumps(merge(json.loads(row[0]) if row else None, lot), ensure_ascii=False, separators=(",", ":"))
    if row:
        db.execute("UPDATE lot_archive SET last_seen=?, data=? WHERE site=? AND lot_id=?", (now, data, lot["site"], lot["lot_id"]))
    else:
        db.execute("INSERT INTO lot_archive VALUES(?,?,?,?,?)", (lot["site"], lot["lot_id"], now, now, data))


def recall(db):
    ensure(db)
    out = {}
    for site, lot_id, first, last, data in db.execute("SELECT site,lot_id,first_seen,last_seen,data FROM lot_archive"):
        d = json.loads(data); d["first_seen"] = first; d["last_seen"] = last
        out["%s|%s" % (site, lot_id)] = d
    return out
