#!/usr/bin/env python3
"""Pull artists' Lebriz catalogues ("Bütün Katalog") from lebriz.com itself, and add them to data/lebriz_catalog/<id>.json.

lebriz_pull.py reads the Internet Archive, which only kept some catalogue pages. The site itself still answers (plain HTTP)
and lists every work, three to a page, behind its own "next page" control. This script walks those pages the way a visitor
would: one request at a time, a pause between requests, a client name that says what it is.

Nothing already pulled is ever lost: an existing file is read first and the new works are merged into it.
  - a work that is only in the old file stays as it is,
  - a work in both keeps every value it had; only empty fields are filled,
  - the archive picture (i) is kept; the original picture address is stored next to it (il), and is used as the
    picture only where the archive had none.

It stops at once, without trying anything else, if the site answers with its browser check, an error page or a redirect
away from the catalogue. What was read up to then is already saved; the Internet Archive copy stays as the fallback.

  python3 lebriz_live.py --ids 96,13          # these artists
  python3 lebriz_live.py --all                # every artist in the Lebriz index, extra list and catalogue folder
  python3 lebriz_live.py --all --minutes 300  # stop after ~5 hours (finished artists are remembered; run again to continue)
  python3 lebriz_live.py --all --redo         # read artists again even if already complete
Environment: LEBRIZ_GAP seconds between requests (default 2.5).
Standard library only."""
import datetime as dt, html, http.cookiejar, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
import lebriz_pull as LP

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "lebriz_catalog")
STATE = os.path.join(HERE, "lebriz_cache", "live_state.json")      # lebriz_cache/ is not committed
BASE = "http://www.lebriz.com/pages/artist.aspx?section=130&lang=TR&artistID=%d&periodID=-1"
UA = "muzayede-rehberi-archive/1.0 (personal art archive; reads one page at a time)"
GAP = float(os.environ.get("LEBRIZ_GAP", "2.5"))
PAGER = "lebrizArtist$works$awv$pager%d$"
_last = [0.0]


class Stopped(Exception):
    """The site did not serve the catalogue page; the run ends here."""


def opener():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def fetch(op, url, data=None):
    err = None
    for i in range(3):
        wait = GAP - (time.time() - _last[0])
        if wait > 0: time.sleep(wait)
        _last[0] = time.time()
        try:
            body = urllib.parse.urlencode(data).encode("utf8") if data else None
            with op.open(urllib.request.Request(url, data=body, headers={"User-Agent": UA}), timeout=90) as r:
                final, b = r.geturl(), r.read()
            h = b.decode("utf8", "replace")
            if "artist.aspx" not in final or "bhawkTest" in h:
                raise Stopped("the site answered with something other than the catalogue page (%s, %d bytes)" % (final[:80], len(b)))
            if len(b) < 6000:            # a short page that is not the browser check: the server hiccuped; wait and ask again
                short = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)).strip()[:200]
                if i == 2: raise Stopped("the site kept answering with a short page instead of the catalogue (%d bytes: %s)" % (len(b), short))
                print("  short answer (%d bytes: %s); waiting" % (len(b), short), flush=True)
                time.sleep(60 * (i + 1)); continue
            return h
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 429, 503): raise Stopped("the site refused the request (HTTP %d)" % e.code)
            err = e
        except Stopped:
            raise
        except Exception as e:
            err = e
        time.sleep(10 * (i + 1))
    raise RuntimeError("fetch failed %s: %s" % (url, err))


def hidden(h):
    return {n: html.unescape(v) for n, v in re.findall(r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"', h)}


def page_no(h):
    m = re.search(r"Sayfa :&nbsp<b>(\d+)/(\d+)</b>", h)
    return (int(m.group(1)), int(m.group(2))) if m else (1, 1)


def big(src):
    """The same picture at the size the site's own large view uses."""
    return re.sub(r"iResizeAmount=\d+", "iResizeAmount=600", re.sub(r"iSize=\d+", "iSize=2", src))


def works_on(h, url):
    out = []
    for tag in re.findall(r'<input[^>]*type="image"[^>]*>', h, re.I):
        attr = lambda a: html.unescape((re.search(r'\b%s="([^"]*)"' % a, tag, re.I | re.S) or [None, ""])[1])
        txt = attr("title").replace("Detaylı bilgi ve büyük resim için tıklayın", "").strip()
        c = re.match(r"Eser kodu\s*:\s*(\S+)\s*(.*)", txt, re.S)
        src = attr("src")
        if not c or "imageHandler" not in src: continue
        w = LP.clean({"c": c.group(1), "t": c.group(2)})
        w.update(il=big(src), pl=url)
        out.append(w)
    return out


def merge(old, new_works, total, pages, complete):
    """Add what the site lists to what the file already has. Nothing in `old` is removed or overwritten."""
    rec = dict(old or {})
    works = {w["c"]: dict(w) for w in rec.get("works") or []}
    added = filled = 0
    for w in new_works:
        o = works.get(w["c"])
        if o is None:
            works[w["c"]] = dict(w, i="", p=""); added += 1; continue
        for k, v in w.items():
            if v not in (None, "") and o.get(k) in (None, ""):
                o[k] = v; filled += k in ("t", "k", "s", "y")
    for w in works.values():                 # a work with no archived picture shows the original one
        if not w.get("i") and w.get("il"): w["i"], w["z"] = w["il"], 600
    rec["works"] = list(works.values())
    if total: rec["total"] = max(int(total), int(rec.get("total") or 0))
    rec["with_images"] = sum(1 for w in rec["works"] if w.get("i") or w.get("il"))
    rec["live"] = {"at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "pages": pages, "listed": total, "complete": complete,
                   "added": added + int(((old or {}).get("live") or {}).get("added") or 0)}
    return rec, added, filled


def save(aid, rec):
    os.makedirs(OUT, exist_ok=True)
    p = os.path.join(OUT, "%d.json" % aid); tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf8") as f: json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
    for i in range(6):                   # OneDrive can hold the file for a moment while it syncs
        try: os.replace(tmp, p); break
        except PermissionError:
            if i == 5: raise
            time.sleep(2 * (i + 1))


def load(aid):
    p = os.path.join(OUT, "%d.json" % aid)
    if not os.path.exists(p): return None
    with open(p, encoding="utf8") as f: return json.load(f)


def pull(aid, deadline=None):
    """Read one artist's whole catalogue. Returns (record, added, complete)."""
    op, url = opener(), BASE % aid
    h = fetch(op, url)
    m = re.search(r"Toplam eser sayısı :&nbsp<b>(\d+)</b>", h)
    total = int(m.group(1)) if m else 0
    name = LP.page_name(h)
    found, seen_pages, complete = [], 0, False
    old = load(aid)                      # what the file holds before this run; every save merges into this
    while True:
        cur, last = page_no(h)
        found += works_on(h, url); seen_pages += 1
        if cur >= last: complete = True; break
        if deadline and time.time() > deadline: break
        if seen_pages % 10 == 0:
            rec, added, _ = merge(old, found, total, seen_pages, False)   # keep what was read so far
            rec.setdefault("id", aid); rec["name"] = rec.get("name") or name
            save(aid, rec)
            print("  %d: page %d/%d, %d works read" % (aid, cur, last, len(found)), flush=True)
        d = hidden(h)
        d.update({"__EVENTTARGET": "", "__EVENTARGUMENT": "", PAGER % 1 + "drpPage": str(cur), PAGER % 2 + "drpPage": str(cur),
                  PAGER % 1 + "butRight.x": "5", PAGER % 1 + "butRight.y": "5"})          # the page's own "next" arrow
        h = fetch(op, url, d)
        if page_no(h)[0] != cur + 1:
            raise Stopped("the next-page control did not advance (artist %d, page %d)" % (aid, cur))
    rec, added, filled = merge(old, found, total, seen_pages, complete)
    rec.setdefault("id", aid)
    rec["name"] = rec.get("name") or LP.lebriz_name(aid) or name
    for k, v in (("series", {}), ("pages_archived", 0), ("pages_read", 0), ("partial", False)): rec.setdefault(k, v)
    rec.setdefault("pulled_at", rec["live"]["at"])
    save(aid, rec)
    return rec, added, filled, complete, (len(old.get("works") or []) if old else 0)


def all_ids():
    ids = set()
    for name in ("lebriz_index.json", "lebriz_extra.json"):
        try:
            with open(os.path.join(HERE, "data", name), encoding="utf8") as f: d = json.load(f)
            ids |= {int(a["id"]) for a in (d.get("artists") if isinstance(d, dict) else d) or []}
        except Exception:
            pass
    if os.path.isdir(OUT):
        ids |= {int(f[:-5]) for f in os.listdir(OUT) if f[:-5].isdigit() and f.endswith(".json")}
    return sorted(ids)


def main():
    a = sys.argv[1:]
    ids = [int(x) for x in re.findall(r"\d+", a[a.index("--ids") + 1])] if "--ids" in a else (all_ids() if "--all" in a else [])
    if not ids: print(__doc__); return 1
    deadline = time.time() + float(a[a.index("--minutes") + 1]) * 60 if "--minutes" in a else None
    state = {}
    if os.path.exists(STATE):
        with open(STATE, encoding="utf8") as f: state = json.load(f)
    todo = [i for i in ids if "--redo" in a or not state.get(str(i), {}).get("complete")]
    print("artists: %d asked, %d to read, %.1f s between requests" % (len(ids), len(todo), GAP), flush=True)
    done = new = 0
    for n, aid in enumerate(todo):
        if deadline and time.time() > deadline: print("time budget used; run again to continue", flush=True); break
        try:
            rec, added, filled, complete, had = pull(aid, deadline)
        except Stopped as e:
            print("STOPPED at artist %d: %s. Nothing was changed for it beyond what was already saved." % (aid, e), flush=True)
            return 3
        except Exception as e:
            print("FAIL %d: %s" % (aid, e), flush=True); continue
        assert len(rec["works"]) >= had, "merge lost works"       # the file can only grow
        state[str(aid)] = {"complete": complete, "at": rec["live"]["at"], "works": len(rec["works"]), "listed": rec["live"]["listed"]}
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE, "w", encoding="utf8") as f: json.dump(state, f)
        done += 1; new += added
        print("[%d/%d] %d %s: site lists %s, file had %d, now %d (+%d new, %d details filled)%s" % (
            n + 1, len(todo), aid, rec.get("name") or "", rec["live"]["listed"], had, len(rec["works"]), added, filled,
            "" if complete else " — not finished"), flush=True)
    print("done: %d artists read, %d works added" % (done, new), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
