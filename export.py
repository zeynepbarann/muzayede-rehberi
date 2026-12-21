#!/usr/bin/env python3
"""Build the site from auctions.db:
  index.html       small HTML shell (template.html + a tiny META block)
  data/lots.json   live lots (canonical artist names)
  data/past.json   every lot that is no longer live, with everything that was ever pulled about it (keep.py):
                   all images, lot number, category, estimate, last seen bid, and its price history
  data/artists.json  canonical artists + variants
  data/sources.json  user-added sources and their last-run status
Lebriz files (data/lebriz_*.json) are written by lebriz_export.py."""
import sqlite3, json, os, artists, fees, keep
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "data")
KEEP = ["site","lot_id","lot_no","artist","description","category","start_price","estimate","current_bid","bid_count","currency","auction","auction_type","end_date","images","url"]
OPTIONAL = ["title","artist_raw","lb_id","history"]
PAST_EXTRA = ["lot_no","title","category","estimate","current_bid","bid_count","currency","auction_type","first_seen"]   # kept on finished lots when known
LIVE = "(end_date IS NULL OR end_date > strftime('%Y-%m-%d %H:%M','now','localtime'))"
def squeeze(h):
    """Price history without runs of identical days: the first and last entry and every change stay."""
    return [e for i, e in enumerate(h) if i in (0, len(h) - 1) or e[1:] != h[i - 1][1:]]
def full_past(db, past, hist):
    """Put back on each finished lot what the scan knew about it. Nothing is dropped because a value is missing."""
    kept = keep.recall(db)
    for p in past:
        k = p["site"] + "|" + p["lot_id"]; a = kept.get(k) or {}
        for f in PAST_EXTRA:
            v = p.get(f) if p.get(f) not in (None, "") else a.get(f)
            if v in (None, "") or (f == "bid_count" and not v): p.pop(f, None)
            else: p[f] = v
        if p.get("title") in ((p.get("artist") or "") + " - " + (p.get("description") or ""), p.get("description")): p.pop("title", None)
        imgs = keep._images(a.get("images"))
        if p.get("image") and p["image"] not in imgs: imgs.insert(0, p["image"])
        if not p.get("image") and imgs: p["image"] = imgs[0]
        if len(imgs) > 1: p["images"] = imgs
        h = squeeze(hist.get(k) or [])
        if len(h) > 1: p["history"] = h
    return past
def dump(name, obj):
    os.makedirs(OUT, exist_ok=True); tmp = os.path.join(OUT, name + ".tmp")
    with open(tmp, "w", encoding="utf8") as f: json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, os.path.join(OUT, name))
def build(write_data=True):
    db = sqlite3.connect(os.path.join(HERE, "auctions.db")); db.row_factory = sqlite3.Row
    last = db.execute("SELECT max(at) FROM runs").fetchone()[0]
    runs = [dict(r) for r in db.execute("SELECT site,status,lots,detail FROM runs WHERE at=?", (last,))]
    count = None
    artist_stats = None
    sources = {"added": []}
    sp = os.path.join(HERE, "sources.json")
    if os.path.exists(sp):
        sources = json.load(open(sp, encoding="utf8"))
    if write_data:
        lots = []
        for r in db.execute("SELECT * FROM lots WHERE " + LIVE + " ORDER BY end_date IS NULL, end_date, site, CAST(lot_no AS INT)"):
            l = {k: r[k] for k in KEEP}; l["images"] = json.loads(l["images"] or "[]")
            if (r["title"] or "") not in ("", (r["artist"] or "") + " - " + (r["description"] or "")): l["title"] = r["title"]
            lots.append(l)
        hist = {}
        for r in db.execute("SELECT site||'|'||lot_id k, at, start_price, bid_count FROM price_history ORDER BY at"):
            hist.setdefault(r[0], []).append([r[1], r[2], r[3]])
        for l in lots:
            h = hist.get(l["site"] + "|" + l["lot_id"])
            if h: l["history"] = squeeze(h)
        past = [dict(r) for r in db.execute("""SELECT h.site,h.lot_id,h.artist,h.title,h.description,h.start_price,h.estimate,h.current_bid,h.bid_count,h.auction,h.end_date,h.url,h.image
            FROM price_history h JOIN (SELECT site,lot_id,max(at) m FROM price_history GROUP BY site,lot_id) x ON h.site=x.site AND h.lot_id=x.lot_id AND h.at=x.m
            WHERE NOT EXISTS (SELECT 1 FROM lots l WHERE l.site=h.site AND l.lot_id=h.lot_id AND """ + LIVE.replace("end_date", "l.end_date") + """)""")]
        # a lot stays in `lots` until its house is scanned again; if the house never answers again it would be in neither
        # list, so anything that is not live counts as finished
        past = full_past(db, past, hist)
        lb_artists = []
        lip = os.path.join(OUT, "lebriz_index.json")
        if os.path.exists(lip):
            lb_artists = json.load(open(lip, encoding="utf8")).get("artists") or []
        artist_stats, _ = artists.apply_to_lots(lots, past, lb_artists)
        dump("lots.json", {"updated": last, "lots": lots, "fees": fees.load()})
        dump("past.json", past)
        dump("artists.json", artist_stats)
        dump("sources.json", sources)
        count = len(lots)
        print(f"artists: {artist_stats['raw']} raw → {artist_stats['canon']} canonical ({artist_stats['merged']} merged)")
    meta = {"updated": last, "runs": runs, "v": (last or "").replace(" ", "T"), "count": count,
            "artists": {"raw": (artist_stats or {}).get("raw"), "canon": (artist_stats or {}).get("canon")},
            "sources": sources.get("added") or []}
    tpl = open(os.path.join(HERE, "template.html"), encoding="utf8").read()
    return tpl.replace("/*META*/null", json.dumps(meta, ensure_ascii=False).replace("</", "<\\/"))
if __name__ == "__main__":
    open(os.path.join(HERE, "index.html"), "w", encoding="utf8").write(build()); print("wrote index.html + data/{lots,past,artists,sources}.json")
