#!/usr/bin/env python3
"""Fresh bids for the works on sale, between the daily refreshes.

The daily refresh (scrape.py) reads every house once a morning, so a bid given during the day would not show until the
next morning. This reads the same public auction pages again, but keeps only what changes during a sale: the current
bid, the number of bids and the end time of each lot. It skips the slow parts (lot pages for descriptions, fees, the
database) and writes one small file:

  {"at": "2026-12-05 14:20", "b": {"<site>|<lot id>": [current bid or null, bid count, "end date"], ...}}

It must run where the houses answer: the MüzayedeApp houses refuse Google Cloud, so it runs every 20 minutes on the
machine that runs refresh.sh, from cron:
  */20 * * * * cd <this folder> && git pull -q --ff-only; timeout 18m python3 bids.py --upload >> bids.log 2>&1
--upload stores the file as bids/<time>.json in the bucket with the same uploader key as mirror_images.py (GCS_KEY),
which may only create objects, so every run writes a new name; the bucket deletes them after two days. The image door
serves the newest as /bids.json and the page lays it over data/lots.json. A house that fails this time is simply left
out, so the page keeps that house's figures from the morning.

Usage: python3 bids.py [out.json] [--upload]
"""
import datetime as dt, json, sys, time

import scrape

scrape.fill_descriptions = lambda lots, limit=300: None   # descriptions do not change; not needed here


def collect():
    out, ok, bad = {}, [], []

    def keep(lots):
        for l in lots:
            out[f"{l['site']}|{l['lot_id']}"] = [l.get("current_bid"), int(l.get("bid_count") or 0), l.get("end_date") or ""]

    jobs = [(h.replace("www.", ""), lambda h=h: scrape.scrape_muzayedeapp(h)) for h in scrape.MUZAYEDEAPP]
    jobs += [("sanatsalmuzayede.com", scrape.scrape_sanatsal), ("artam.com", scrape.scrape_artam)]
    for site, fn in jobs:
        t = time.time()
        try:
            lots, _ = fn()
            keep(lots)
            ok.append(site)
            print(f"{site:28} {len(lots):5} lots {time.time() - t:5.1f}s", flush=True)
        except Exception as e:
            bad.append(site)
            print(f"{site:28} FAIL {e}", flush=True)
    try:
        t = time.time()
        skip = {k.split("|", 1)[1] for k in out}
        for site, (lots, _) in scrape.scrape_mapp_portal(skip).items():
            keep(lots)
            ok.append(site)
        print(f"{'muzayedeapp.com':28} {time.time() - t:5.1f}s", flush=True)
    except Exception as e:
        bad.append("muzayedeapp.com")
        print(f"muzayedeapp.com portal FAIL {e}", flush=True)
    return {"at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "b": out, "ok": ok, "fail": bad}


def upload(body):
    import mirror_images as mi
    tok, _ = mi.access_token()
    name = "bids/" + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".json"
    mi.upload(name, body, "application/json", tok)
    print("uploaded", name, flush=True)


if __name__ == "__main__":
    t = time.time()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    d = collect()
    body = json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode()
    with open(args[0] if args else "bids.json", "wb") as f:
        f.write(body)
    print(f"{len(d['b'])} lots, {len(d['fail'])} houses failed, {time.time() - t:.0f}s", flush=True)
    if "--upload" in sys.argv:
        if len(d["b"]) < 500:
            sys.exit("too few lots this time; not uploaded (the page keeps the last good file)")
        upload(body)
