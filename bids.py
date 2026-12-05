#!/usr/bin/env python3
"""Fresh bids for the works on sale, between the daily refreshes.

The daily refresh (scrape.py) reads every house once a morning, so a bid given during the day would not show until the
next morning. This reads the same public auction pages again, but keeps only what changes during a sale: the current
bid, the number of bids and the end time of each lot. It skips the slow parts (lot pages for descriptions, fees, the
database) and writes one small file:

  {"at": "2026-12-05 14:20", "b": {"<site>|<lot id>": [current bid or null, bid count, "end date"], ...}}

The cloud job (cloudjob/, JOB_MODE=bids) runs this every 20 minutes and puts the file in the bucket (state/bids.json);
the image door serves it as /bids.json and the page lays it over data/lots.json. A house that fails this time is simply
left out, so the page keeps that house's figures from the morning.

Usage: python3 bids.py [out.json]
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


if __name__ == "__main__":
    t = time.time()
    d = collect()
    path = sys.argv[1] if len(sys.argv) > 1 else "bids.json"
    with open(path, "w", encoding="utf8") as f:
        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(d['b'])} lots, {len(d['fail'])} houses failed, {time.time() - t:.0f}s", flush=True)
