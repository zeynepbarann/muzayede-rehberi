#!/usr/bin/env python3
"""Bring the catalogues admins published on 1622art.com (Hesabım → Katalog ekle) into data/books.

Run before build_archive.py (GitHub Actions, every 3 hours). Reads https://ig-1622-…/books/published and writes each
artist's books into data/books/<artist>.json, next to the hand-made ones: uploaded books carry "up": true and are
replaced on every run, so edits and unpublishing reach the site; hand-made books in the same file are never touched.
If the service cannot be reached, nothing changes.
"""
import glob, json, os, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BOOKS = os.path.join(HERE, "data", "books")
URL = "https://ig-1622-936085250839.europe-west3.run.app/books/published"


def main():
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "1622art-books-sync"}), timeout=60) as r:
            pub = json.load(r)["artists"]
    except Exception as e:
        print("books_sync: service unreachable, keeping data/books as it is:", e)
        return 0
    os.makedirs(BOOKS, exist_ok=True)
    seen, changed = set(), 0
    files = {os.path.basename(p)[:-5]: p for p in glob.glob(os.path.join(BOOKS, "*.json")) if os.path.basename(p) != "index.json"}
    for slug in sorted(set(files) | set(pub)):
        path = os.path.join(BOOKS, slug + ".json")
        cur = json.load(open(path, encoding="utf8")) if os.path.exists(path) else {"artist": pub[slug]["artist"], "books": [], "works": []}
        old_up = {b["id"] for b in cur["books"] if b.get("up")}
        books = [b for b in cur["books"] if not b.get("up")]
        works = [w for w in cur["works"] if w.get("b") not in old_up]
        new = pub.get(slug, {"books": [], "works": []})
        books += [{**b, "up": True} for b in new["books"]]
        works += new["works"]
        out = {"artist": cur["artist"], "books": books, "works": works}
        seen.add(slug)
        if not books:
            if os.path.exists(path):
                os.remove(path)
                changed += 1
            continue
        text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        if not os.path.exists(path) or open(path, encoding="utf8").read() != text:
            with open(path, "w", encoding="utf8") as f:
                f.write(text)
            changed += 1
    n = sum(len(a["books"]) for a in pub.values())
    print(f"books_sync: {n} published catalogue(s), {changed} file(s) changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
