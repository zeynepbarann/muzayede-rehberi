"""Görselle ara search service: a visitor's photo in, the archive pictures that show the same work out.

  POST /search  {"img": "<base64 jpeg/png/webp>", "keys": [optional: only these pictures], "exclude": [optional: not these]}
             →  {"hits": [{"k": "<16-hex picture name>", "s": 0.93, "v": 140, "same": true}, …], "sure": true, "n": index size}

The photo is turned into several crops (vis.views) and each into a DINOv2 vector; every archive picture gets the best
score over those crops. The closest pictures are then compared with the photo point by point (match.py): "v" is
how many spots agree, and a picture with at least match.SURE of them is the same work, put first ("sure"). The photo
is used for this one search and not stored. The index (state/vis/*.bin, filled by
embed_job.py) is loaded at start and reloaded when the job has added pictures. A picture the site asks about that the daily
job has not read yet (a book published today) is read and added here at once (add_missing).
"""
import base64, binascii, collections, concurrent.futures as cf, os, threading, time

import numpy as np
import torch
from flask import Flask, jsonify, request
from google.cloud import storage

import match, vis

BUCKET = os.environ.get("BUCKET", "16-22")
ORIGINS = {"https://1622art.com", "https://www.1622art.com", "https://zeynepbarann.github.io", "http://localhost:8765"}
TOP = 40
FIRST = 20   # how many of the closest pictures get the point-by-point check at first
CHECK = 120  # … and in the wider look (a small painting in a room photo can rank ~80th by likeness)
app = Flask(__name__)
IDX = {"keys": [], "pos": {}, "m": np.zeros((0, vis.DIM), np.float32), "sig": None, "at": 0}
_lock = threading.Lock()
torch.set_num_threads(os.cpu_count() or 2)


def load(force=False):
    """(Re)load the index when its files changed; checked at most every 10 minutes."""
    if not force and time.time() - IDX["at"] < 600:
        return
    IDX["at"] = time.time()
    blobs = [b for b in storage.Client().list_blobs(BUCKET, prefix="state/vis/") if b.name.endswith(".bin")]
    sig = tuple(sorted((b.name, b.generation) for b in blobs))
    if sig == IDX["sig"]:
        return
    rows = {}
    for b in blobs:
        rows.update(vis.unpack(b.download_as_bytes()))
    keys = sorted(rows)
    m = np.stack([rows[k] for k in keys]).astype(np.float32) if keys else np.zeros((0, vis.DIM), np.float32)
    with _lock:
        IDX.update(keys=keys, pos={k: i for i, k in enumerate(keys)}, m=m, sig=sig)
    print(f"index loaded: {len(keys)} pictures", flush=True)


_bucket = None
_feat = collections.OrderedDict()   # picture name → its spots, for the most recently checked pictures
_flock = threading.Lock()
_pool = cf.ThreadPoolExecutor(8)


def picture(k):
    """An archive picture's bytes from the bucket (i/<name>.jpg, or another extension); None if it is not there."""
    global _bucket
    if _bucket is None:
        _bucket = storage.Client().bucket(BUCKET)
    try:
        return _bucket.blob(f"i/{k}.jpg").download_as_bytes()
    except Exception:
        other = next(iter(_bucket.list_blobs(prefix=f"i/{k}.", max_results=1)), None)
        return other.download_as_bytes() if other else None


_add_lock = threading.Lock()
_missing = {}   # picture name → when it was last found unreadable, so it is not fetched on every search


def add_missing(ks):
    """Adds to the index the pictures among ks that the daily job has not read yet (a book published since its last run),
    so a new book can be searched at once. Kept in memory; the job's next run stores them for good."""
    now = time.time()
    with _lock:
        pos = IDX["pos"]
    new = [k for k in dict.fromkeys(ks) if k not in pos and now - _missing.get(k, 0) > 3600][:400]
    if not new:
        return
    with _add_lock:
        with _lock:
            pos = IDX["pos"]
        new = [k for k in new if k not in pos]
        if not new:
            return
        t0 = time.time()

        def read(k):
            try:
                data = picture(k)
                return vis.open_rgb(data) if data else None
            except Exception:
                return None
        ok = []
        for k, im in zip(new, _pool.map(read, new)):
            if im is None:
                _missing[k] = now
            else:
                ok.append((k, im))
        if not ok:
            return
        vs = np.concatenate([vis.embed([im for _, im in ok[i:i + 32]]) for i in range(0, len(ok), 32)]).astype(np.float16)
        with _lock:
            keys = IDX["keys"] + [k for k, _ in ok]
            IDX.update(keys=keys, pos={k: i for i, k in enumerate(keys)}, m=np.vstack([IDX["m"], vs.astype(np.float32)]))
        print(f"added {len(ok)} new pictures in {time.time() - t0:.1f}s ({len(new) - len(ok)} unreadable)", flush=True)


def spots(k):
    """The archive picture's spots for match.agree."""
    with _flock:
        if k in _feat:
            _feat.move_to_end(k)
            return _feat[k]
    try:
        data = picture(k)
        f = match.features(vis.open_rgb(data, draft=900), 900) if data else None
    except Exception:
        f = None
    with _flock:
        _feat[k] = f
        while len(_feat) > 250:
            _feat.popitem(last=False)
    return f


@app.after_request
def cors(resp):
    o = request.headers.get("Origin", "")
    if o in ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = o
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/search", methods=["OPTIONS"])
def pre():
    return "", 204


@app.post("/search")
def search():
    d = request.get_json(silent=True) or {}
    try:
        data = base64.b64decode(str(d.get("img", "")).split(",")[-1], validate=True)
        if not 2000 < len(data) < 6_000_000:
            raise ValueError
        im = vis.open_rgb(data, draft=1200)
    except (binascii.Error, ValueError, OSError):
        return jsonify(error="Görsel okunamadı. Başka bir görsel deneyin."), 400
    load()
    t0 = time.time()
    qf = _pool.submit(match.features, im)   # the photo's spots, worked out while the model looks
    only = d.get("keys")
    if isinstance(only, list):
        add_missing([k for k in only[:20000] if isinstance(k, str) and len(k) == 16 and all(c in "0123456789abcdef" for c in k)])
    with _lock:
        keys, pos, m = IDX["keys"], IDX["pos"], IDX["m"]
    if not keys:
        return jsonify(hits=[], n=0)
    if isinstance(only, list):   # e.g. every work of the artist whose signature the AI read
        rows = sorted({pos[k] for k in only[:20000] if isinstance(k, str) and k in pos})
        if not rows:
            return jsonify(hits=[], n=len(keys))
        keys, m = [keys[i] for i in rows], m[rows]
    skip = d.get("exclude")
    if isinstance(skip, list) and skip:   # e.g. "only auctions": every book picture left out
        gone = {k for k in skip[:20000] if isinstance(k, str)}
        rows = [i for i, k in enumerate(keys) if k not in gone]
        keys, m = [keys[i] for i in rows], m[rows]
    ag = {}

    def check(s, n):
        """The n closest by likeness, each not yet checked compared point by point; True once the same work is found."""
        top = np.argpartition(-s, min(n, len(s) - 1))[:n]
        todo = [int(i) for i in top if int(i) not in ag]
        f = qf.result()
        ag.update(zip(todo, _pool.map(lambda i: match.agree(f, spots(keys[i])), todo)))
        return any(v >= match.SURE for v in ag.values())

    # first look: the photo as it is, levelled and colour-corrected, and the closest FIRST pictures checked; most
    # photos end here. Otherwise a wider look: turned, small windows, and CHECK pictures checked.
    s = (m @ vis.embed(vis.views(im)).T).max(1)
    t1 = time.time()
    found = check(s, FIRST)
    t2 = time.time()
    if not found:
        s = np.maximum(s, (m @ vis.embed(vis.more_views(im)).T).max(1))
        check(s, CHECK)
    print(f"search: look {t1 - t0:.2f}s, check {t2 - t1:.2f}s, {'found' if found else f'wider look {time.time() - t2:.2f}s'}", flush=True)
    top = np.argpartition(-s, min(TOP, len(s) - 1))[:TOP]
    top = list({*map(int, top), *ag})
    # the same work first (most agreeing spots), then the rest by likeness
    top.sort(key=lambda i: (-(ag.get(i, 0) >= match.SURE), -ag.get(i, 0) if ag.get(i, 0) >= match.SURE else 0, -s[i]))
    hits = [{"k": keys[i], "s": round(float(s[i]), 4), **({"v": ag[i]} if i in ag else {}), **({"same": True} if ag.get(i, 0) >= match.SURE else {})} for i in top[:TOP]]
    return jsonify(hits=hits, sure=bool(hits) and hits[0].get("v", 0) >= match.SURE, n=len(keys))


@app.get("/")
def health():
    load()
    return jsonify(ok=True, n=len(IDX["keys"]))


load(force=True)
