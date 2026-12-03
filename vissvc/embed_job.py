#!/usr/bin/env python3
"""Fills the Görselle ara picture index (see vis.py): reads every i/<name>.* in the bucket that is not indexed yet.

Run as a Cloud Run job with several tasks: task N of M indexes the pictures whose name falls to part N, so the first full
run is shared out; later daily runs only read what is new. Saves every few minutes, so a stopped run loses little.
Environment: BUCKET (default 16-22), VIS_MINUTES (default 300), VIS_WORKERS (download threads, default 16).
"""
import concurrent.futures as cf, os, re, time

import numpy as np
import torch
from google.cloud import storage

import vis

BUCKET = os.environ.get("BUCKET", "16-22")
MINUTES = float(os.environ.get("VIS_MINUTES", "300"))
WORKERS = int(os.environ.get("VIS_WORKERS", "16"))
PART = int(os.environ.get("CLOUD_RUN_TASK_INDEX", "0"))
PARTS = int(os.environ.get("CLOUD_RUN_TASK_COUNT", "1"))
NAME = re.compile(r"^i/([0-9a-f]{16})\.\w+$")
OBJECT = f"state/vis/{PARTS}-{PART}.bin"


def log(*a):
    print(time.strftime("%H:%M:%S"), f"[{PART}/{PARTS}]", *a, flush=True)


def main():
    torch.set_num_threads(os.cpu_count() or 2)
    stop = time.time() + MINUTES * 60
    bucket = storage.Client().bucket(BUCKET)
    blob = bucket.blob(OBJECT)
    rows = vis.unpack(blob.download_as_bytes()) if blob.exists() else {}
    names = {}
    for b in storage.Client().list_blobs(BUCKET, prefix="i/", fields="items(name),nextPageToken"):
        m = NAME.match(b.name)
        if m and int(m.group(1), 16) % PARTS == PART:
            names[m.group(1)] = b.name
    todo = [(k, n) for k, n in names.items() if k not in rows]
    log(f"{len(names)} pictures in this part, {len(rows)} indexed, {len(todo)} to read")
    vis.model()

    def fetch(t):
        k, n = t
        try:
            return k, vis.open_rgb(bucket.blob(n).download_as_bytes())
        except Exception:
            return k, None

    done = bad = 0
    last = t0 = time.time()
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for i in range(0, len(todo), 64):
            if time.time() > stop:
                log("time budget reached; the next run continues")
                break
            got = [(k, im) for k, im in ex.map(fetch, todo[i:i + 64])]
            ok = [(k, im) for k, im in got if im is not None]
            bad += len(got) - len(ok)
            if ok:
                for (k, _), v in zip(ok, vis.embed([im for _, im in ok])):
                    rows[k] = v.astype(np.float16)
            done += len(got)
            if time.time() - last > 300:
                blob.upload_from_string(vis.pack(rows), content_type="application/octet-stream")
                last = time.time()
                log(f"{done} read ({done / (last - t0):.1f}/s), {bad} unreadable, {len(rows)} indexed")
    blob.upload_from_string(vis.pack(rows), content_type="application/octet-stream")
    log(f"finished: {done} read, {bad} unreadable, {len(rows)} indexed")


if __name__ == "__main__":
    main()
