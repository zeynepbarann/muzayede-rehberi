"""Görselle ara search service: a visitor's photo in, the archive pictures that show the same work out.

  POST /search  {"img": "<base64 jpeg/png/webp>", "keys": [optional: only these pictures]}  →  {"hits": [{"k": "<16-hex picture name>", "s": 0.93}, …], "n": index size}

The photo is turned into several crops (vis.views) and each into a DINOv2 vector; every archive picture gets the best
score over those crops. The photo is used for this one search and not stored. The index (state/vis/*.bin, filled by
embed_job.py) is loaded at start and reloaded when the job has added pictures.
"""
import base64, binascii, os, threading, time

import numpy as np
import torch
from flask import Flask, jsonify, request
from google.cloud import storage

import vis

BUCKET = os.environ.get("BUCKET", "16-22")
ORIGINS = {"https://1622art.com", "https://www.1622art.com", "https://zeynepbarann.github.io", "http://localhost:8765"}
TOP = 40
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
    q = vis.embed(vis.views(im))
    with _lock:
        keys, pos, m = IDX["keys"], IDX["pos"], IDX["m"]
    if not keys:
        return jsonify(hits=[], n=0)
    only = d.get("keys")
    if isinstance(only, list):   # e.g. every work of the artist whose signature the AI read
        rows = sorted({pos[k] for k in only[:20000] if isinstance(k, str) and k in pos})
        if not rows:
            return jsonify(hits=[], n=len(keys))
        keys, m = [keys[i] for i in rows], m[rows]
    s = (m @ q.T).max(1)
    top = np.argpartition(-s, min(TOP, len(s) - 1))[:TOP]
    top = top[np.argsort(-s[top])]
    return jsonify(hits=[{"k": keys[i], "s": round(float(s[i]), 4)} for i in top], n=len(keys))


@app.get("/")
def health():
    load()
    return jsonify(ok=True, n=len(IDX["keys"]))


load(force=True)
