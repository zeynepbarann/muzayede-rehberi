"""Müzayede on this computer, with nothing real behind it: a database and a bucket that live in memory, and sign-in
replaced by made-up tokens. For trying the lot page (l/index.html) and for the tests (test_auction.py). Not in the image.

  python igsvc/auction_local.py [photo.jpg]      → http://localhost:8790   (the site itself: python -m http.server 8765)
  open http://localhost:8765/l/?dev              → the page talks to this service; pick who you are at the bottom

A token is "dev:<uid>" or "dev:<uid>:admin". Nothing here can reach the real project.
"""
import copy, io, sys, threading, time

from flask import Flask, jsonify, request
from google.api_core.exceptions import AlreadyExists, PreconditionFailed

import auction, books, market


class Snap:
    def __init__(self, ref, data):
        self.reference, self.id, self._d = ref, ref.id, data
        self.exists = data is not None

    def to_dict(self):
        return copy.deepcopy(self._d)


class Ref:
    def __init__(self, col, id):
        self.col, self.id = col, id

    def collection(self, name):
        return DB.collection(f"{self.id}/{name}")

    def get(self, transaction=None):
        return Snap(self, self.col.rows.get(self.id))

    def set(self, d, merge=False):
        self.col.rows[self.id] = dict(self.col.rows.get(self.id) or {} if merge else {}, **copy.deepcopy(d))

    def create(self, d):
        if self.id in self.col.rows:
            raise AlreadyExists("exists")
        self.set(d)

    def update(self, d):
        row = self.col.rows[self.id]
        for k, v in d.items():   # ArrayUnion and ArrayRemove, as the real database applies them
            kind = type(v).__name__
            if kind == "ArrayUnion":
                row[k] = (row.get(k) or []) + [x for x in v.values if x not in (row.get(k) or [])]
            elif kind == "ArrayRemove":
                row[k] = [x for x in (row.get(k) or []) if x not in v.values]
            else:
                row[k] = copy.deepcopy(v)

    def delete(self):
        self.col.rows.pop(self.id, None)


def at(d, path):
    """A field, also one inside another ("book.id")."""
    for k in path.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d


class Col:
    def __init__(self, rows, tests=()):
        self.rows, self.tests = rows, tests

    def document(self, id):
        return Ref(self, id)

    def where(self, field, op, value):
        assert op == "=="
        return Col(self.rows, self.tests + ((field, value),))

    def limit(self, n):
        part = Col(self.rows, self.tests)
        part.stream = lambda: self.stream()[:n]
        return part

    def stream(self):
        return [Snap(Ref(self, k), v) for k, v in list(self.rows.items()) if all(at(v, f) == x for f, x in self.tests)]


class Tx:
    def set(self, ref, d):
        ref.set(d)

    def update(self, ref, d):
        ref.update(d)


class Db:
    def __init__(self):
        self.cols, self.lock = {}, threading.RLock()

    def collection(self, name):
        return Col(self.cols.setdefault(name, {}))

    def get_all(self, refs):
        return [r.get() for r in refs]

    def transaction(self):
        return Tx()


def transactional(fn):
    def run(tx):
        with DB.lock:   # one at a time, as a real transaction would order them
            return fn(tx)
    return run


class Blob:
    def __init__(self, store, path):
        self.store, self.path, self.name, self.cache_control = store, path, path, None
        self.generation = store.get(path, (0, b""))[0]
        self.content_type = TYPES.get(path)
        self.size = len(store[path][1]) if path in store else None

    def compose(self, parts):
        self.upload_from_string(b"".join(p.download_as_bytes() for p in parts), content_type=self.content_type)

    def exists(self):
        return self.path in self.store

    def download_as_bytes(self, if_generation_match=None, start=None, end=None):
        gen, raw = self.store[self.path]
        if if_generation_match is not None and gen != if_generation_match:
            raise PreconditionFailed("changed")
        return raw if start is None else raw[start:(end + 1 if end is not None else None)]

    def upload_from_string(self, raw, content_type=None, if_generation_match=None):
        with LOCK:
            gen = self.store.get(self.path, (0, b""))[0]
            if if_generation_match is not None and gen != if_generation_match:
                raise PreconditionFailed("changed")
            self.store[self.path] = (gen + 1, raw if isinstance(raw, bytes) else raw.encode())
            TYPES[self.path] = content_type

    def delete(self):
        self.store.pop(self.path, None)


class Bucket:
    def __init__(self):
        self.store = {}

    def blob(self, path):
        return Blob(self.store, path)

    def get_blob(self, path):
        return Blob(self.store, path) if path in self.store else None

    def list_blobs(self, prefix=""):
        return [Blob(self.store, p) for p in sorted(self.store) if p.startswith(prefix)]


LOCK, TYPES = threading.Lock(), {}
DB, BUCKET = Db(), Bucket()


class Denied(Exception):
    pass


def member(role="ig", unconfirmed=False):
    h = request.headers.get("Authorization", "")
    if not h.startswith("Bearer dev:"):
        raise Denied("Giriş yapın.")
    uid, _, flag = h[11:].partition(":")
    if role and flag != "admin":
        raise Denied("Bu özellik hesabınız için açık değil.")
    import auth_mail
    oauth = flag in ("google", "apple")
    held = oauth and auth_mail.is_held(uid)
    if (flag == "new" or held) and not unconfirmed:   # password or OAuth still waiting for confirm
        raise Denied("Önce e-posta adresinizi doğrulayın.")
    request.environ["member_unconfirmed"] = flag == "new" or held
    request.environ["member_email"] = uid + "@example.com"
    request.environ["member_admin"] = flag == "admin"
    # flag "google" / "apple" simulates a social sign-in
    request.environ["member_provider"] = "google.com" if flag == "google" else ("apple.com" if flag == "apple" else "password")
    request.environ["member_name"] = uid.replace("-", " ").title()
    return uid


def make_app():
    app = Flask(__name__)

    @app.errorhandler(Denied)
    def denied(e):
        return jsonify(error=str(e)), 403

    @app.after_request
    def cors(resp):
        resp.headers["Access-Control-Allow-Origin"] = request.headers.get("Origin") or "*"
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/<path:_>", methods=["OPTIONS"])
    def preflight(_):
        return ("", 204)

    market.register(app, member, lambda: DB, lambda: BUCKET)
    auction.register(app, member, lambda: DB, lambda: BUCKET, transactional)
    market.set_hooks(settle=auction.settle_lots, open_lot=auction.open_from_listing, lots=auction.lot_list, sync_lot=auction.sync_from_listing,
                     cancel_lots=auction.cancel_lots)
    books.register(app, member, lambda: DB, lambda: BUCKET)
    import auth_mail
    auth_mail.register(app, member, lambda: DB)
    return app


LISTING, LISTING2 = "00000000000000a1", "00000000000000b2"


def seed(photo=None):
    """One work of a made-up seller, ready to be turned into a lot."""
    DB.cols.clear()
    BUCKET.store.clear()
    if photo is None:
        from PIL import Image
        b = io.BytesIO()
        Image.new("RGB", (1200, 1400), (182, 196, 205)).save(b, "JPEG")
        photo = b.getvalue()
    for n in ("p1.jpg", "p1.t.jpg"):
        BUCKET.blob(f"market/{LISTING}/{n}").upload_from_string(photo)
    DB.collection("market_listings").document(LISTING).set({
        "uid": "seller", "status": "pending", "photos": [{"id": "p1", "w": 1200, "h": 1400}],
        "artist": "Ertuğrul Ateş", "title": "Kız Kulesi", "year": "2013", "technique": "Tuval üzerine yağlı boya",
        "size": "120 × 140 cm", "signature": "Sağ altta imzalı", "condition": "Çok iyi",
        "description": "Sanatçının “Evvel Zaman İçinde” sergisinde yer almıştır.", "seller_name": "1622 art", "ask_price": 1000})
    for n in ("p1.jpg", "p1.t.jpg"):
        BUCKET.blob(f"market/{LISTING2}/{n}").upload_from_string(photo)
    DB.collection("market_sellers").document("boss").set({"status": "verified", "name": "1622 art"})
    DB.collection("market_listings").document(LISTING2).set({   # one of the admin's own, to try "Yeni lot" with
        "uid": "boss", "status": "pending", "photos": [{"id": "p1", "w": 1200, "h": 1400}],
        "artist": "Ertuğrul Ateş", "title": "Köy", "year": "2012", "technique": "Tuval üzerine yağlı boya", "size": "100 × 100 cm"})


def sample_lot(app, minutes=45):
    now = int(time.time())
    r = app.test_client().post("/auction/admin/lot", headers={"Authorization": "Bearer dev:boss:admin"}, json={
        "listing": LISTING, "no": "14", "start_price": 50000, "starts": now - 3600, "ends": now + minutes * 60,
        "commission": 10, "ig_url": "https://www.instagram.com/1622art/",
        "books": [{"id": "ertugrul-ates-2013-615e", "t": "Evvel Zaman İçinde", "pub": "Mabeyn", "y": "2013",
                   "c": "447be1b8ac6d87b2", "p": 39}],
        "past": [{"t": "Köy", "s": "Örnek Müzayede", "price": 140000, "date": "2026-11-02", "img": ""}]})
    return r.get_json()["lot"]["id"]


if __name__ == "__main__":
    seed(open(sys.argv[1], "rb").read() if len(sys.argv) > 1 else None)
    app = make_app()
    print("lot:", sample_lot(app), flush=True)
    app.run(port=8790, threaded=True)
