"""Satış: works offered for sale by verified sellers, with "Hemen Al" (buy now) and "Teklif ver" (make an offer).

A FRAMEWORK, to be settled later: no money moves through the site, and plans (subscriptions) are only recorded. The flow:

  1. A signed-in member applies to sell (POST /market/apply); an admin (custom claim "admin") approves or rejects them
     and sets their plan (POST /market/admin/seller/<uid>). Only approved sellers can publish.
  2. The seller adds a listing with photos, a buy-now price and/or "open to offers" (with an optional minimum), and
     publishes it. A plan limits how many listings may be on sale at once (PLANS).
  3. A signed-in visitor buys or makes an offer. They give their name, Turkish ID number (T.C. Kimlik No, checked with
     its check digits), address, mobile number and e-mail; the e-mail is their verified sign-in address. Phone (SMS) and
     an official identity check (NVİ) are marked as not done yet: they need a provider and a decision.
  4. The offer reaches the seller's page. Until the seller accepts, they see the buyer's name and city only, with the ID
     number and phone masked; on acceptance the full contact details are shown so they can arrange the sale. Buy-now
     reserves the work until the seller answers.

Privacy: everything lives in Firestore collections browsers cannot read (firestore.rules) and in the private bucket
under market/; this service decides what each person sees. A buyer's contact details go in full only to that one seller,
and only after acceptance. Admins see an offer to another seller with the buyer's name and city, if the buyer agreed. DELETE /market/me removes a person's listings, photos and offers (account deletion).

  GET    /market                         public: works on sale, in Müzayede and sold (newest first, sold ones last)
  GET    /market/l/<lid>                 public: one work (also reserved or sold ones, for shared links)
                                         Both leave every price out unless a member is signed in ("prices": true).
  GET    /market/img/<lid>/<fid>?s=t     public for a published work; else its seller or an admin
  GET    /market/me                      the member: seller record, plans, own listings, offers received and made
  POST   /market/pdf                     {ids?, title?, owner?, cover?, prices?} → application/pdf (the seller's works on sale, with prices)
  GET    /market/profile                 the member's own name, phone, city and address (asked for at sign-up)
  POST   /market/profile                 {name, phone, city, address}
  POST   /market/apply                   {name, about}   (phone, city and address come from the member's profile)
  POST   /market/listing                 {id?, artist, title, …, extra: [{k, v}], buy_price, offers, min_offer} → the listing (a draft at first)
  POST   /market/listing/<lid>/photo     body: a picture
  DELETE /market/listing/<lid>/photo/<fid>
  POST   /market/listing/<lid>/video?part=&of=&vid=   body: one piece of a video (8 MB each, 200 MB in all)
  DELETE /market/listing/<lid>/video/<vid>
  GET    /market/vid/<lid>/<vid>         a video, public like the photos; answers Range requests
  POST   /market/listing/<lid>/status    {status: active | withdrawn | sold}
  POST   /market/listing/<lid>/auction   {start_price, ends}: the seller puts their work up for auction until that time
  DELETE /market/listing/<lid>
  POST   /market/l/<lid>/offer           {kind: buy | offer, amount?, name, tc, address, city, phone, consent: true}
  POST   /market/offer/<oid>/decide      {decision: accept | decline}   (the seller)
  POST   /market/offer/<oid>/withdraw    (the buyer, while it waits)
  GET    /market/admin                   sellers by status (admins)
  GET    /market/admin/listings          every work of every seller, drafts included, and the offers other sellers got (admins)
  POST   /market/admin/deal/<lid>        {on}: mark a work as "Fırsat eseri", a tag on its card (admins)
  POST   /market/admin/seller/<uid>      {status?, plan?, note?} (admins)
  DELETE /market/me
"""
import datetime, io, re, secrets, time

from flask import Response, jsonify, request

from kept import Kept

ID = re.compile(r"^[0-9a-f]{16}$")
UID = re.compile(r"^[A-Za-z0-9]{10,128}$")
MAX_PHOTOS, MAX_BYTES = 20, 25 * 1024 * 1024
# videos come in pieces (a request to the service may carry 32 MB at most) and are joined in the bucket
MAX_VIDEOS, VID_PART, VID_PARTS = 3, 8 * 1024 * 1024, 25
VID = re.compile(r"^[0-9a-f]{16}$")
MAX_EXTRA = 20   # the seller's own details: any heading with any text
# plans: how many works a seller may have on sale at once. Prices and payment are to be decided; an admin sets the plan.
PLANS = {"free": {"name": "Başlangıç", "listings": 3}, "pro": {"name": "Profesyonel", "listings": 50}}
TEXT = {"artist": 120, "title": 200, "year": 40, "technique": 160, "size": 120, "signature": 160, "edition": 80,
        "condition": 300, "description": 4000, "city": 60}
PUBLIC = ("artist", "title", "year", "technique", "size", "signature", "edition", "condition", "description", "city", "catalog",
          "photos", "videos", "extra", "buy_price", "offers", "min_offer", "currency", "status", "seller_name", "published",
          "ig_post", "ig_url", "deal")
SELLER_STATES = ("pending", "verified", "rejected", "suspended")
# Wired from main.py / auction_local.py after auction.register.
_hooks = {"open_lot": None, "lots": None}   # open_lot(): auction.open_sale; lots(): Müzayede's own list, for the current pey of a work in auction
SHOWN = ("active", "reserved", "auction", "sold")   # what the public selling page lists
PRICES = ("buy_price", "min_offer")                 # for signed-in members only, like a lot's LOT_PRICES
LOT_PRICES = ("cur", "start_price", "n", "bids")


def set_hooks(**h):
    _hooks.update({k: h[k] for k in _hooks if k in h})


class Gone(Exception):
    pass


class Bad(Exception):
    pass


def _txt(v, n):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(v or "")).strip()[:n]


def _extra(v):
    """The seller's own details as [{k: heading, v: text}], empty rows dropped."""
    out = []
    for r in (v if isinstance(v, list) else [])[:MAX_EXTRA * 2]:
        if isinstance(r, dict):
            k, t = _txt(r.get("k"), 60), _txt(r.get("v"), 500)
            if k or t:
                out.append({"k": k, "v": t})
    return out[:MAX_EXTRA]


def _video_type(head):
    """The kind of video a file's first bytes say it is, or None."""
    if head[4:8] == b"ftyp":
        return "video/quicktime" if head[8:12] == b"qt  " else "video/mp4"
    return "video/webm" if head[:4] == b"\x1a\x45\xdf\xa3" else None


def _money(v):
    """A positive whole amount in TL from "125.000", "125000", 125000 …; None when empty or not a number."""
    if v in (None, ""):
        return None
    s = re.sub(r"[^\d]", "", str(v).split(",")[0])
    return int(s) if s and 0 < int(s) < 10 ** 12 else None


def tc_ok(tc):
    """T.C. Kimlik No check digits: 11 digits, not starting with 0; digit 10 = (7 × sum of odd places − sum of even
    places) mod 10, digit 11 = sum of the first ten mod 10. Catches typos; it does not prove the number is the person's."""
    if not re.fullmatch(r"[1-9]\d{10}", tc or ""):
        return False
    d = [int(c) for c in tc]
    return (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10 == d[9] and sum(d[:10]) % 10 == d[10]


def phone_tr(p):
    """A Turkish mobile number as +905XXXXXXXXX, or None."""
    s = re.sub(r"[^\d]", "", p or "")
    s = s[2:] if s.startswith("90") and len(s) == 12 else s[1:] if s.startswith("0") and len(s) == 11 else s
    return "+90" + s if re.fullmatch(r"5\d{9}", s) else None


def profile_of(db, uid):
    """What the member told us about themselves at sign-up, or {}: name, phone, city, address. Never public."""
    return db().collection("market_members").document(uid).get().to_dict() or {}


def _mask(s, keep=4):
    return "•" * max(0, len(s) - keep) + s[-keep:] if s else ""


def _photo(data):
    from collection import _photo as p
    return p(data)


def register(app, member, db, bucket):
    from google.cloud import firestore

    sellers = lambda: db().collection("market_sellers")
    listings = lambda: db().collection("market_listings")
    offers = lambda: db().collection("market_offers")
    questions = lambda: db().collection("market_questions")

    def who():
        """(uid, is admin) of the signed-in member, or None for a visitor."""
        if not request.headers.get("Authorization", "").startswith("Bearer "):
            return None, False
        uid = member(None)
        return uid, _is_admin()

    def _is_admin():
        try:
            member("admin")
            return True
        except Exception:
            return False

    def seller_of(uid):
        return sellers().document(uid).get().to_dict() or {}

    def listing(lid):
        if not ID.match(lid or ""):
            raise Gone
        ref = listings().document(lid)
        snap = ref.get()
        if not snap.exists:
            raise Gone
        return ref, snap.to_dict()

    def own_listing(uid, lid):
        ref, d = listing(lid)
        if d.get("uid") != uid:
            raise Gone
        return ref, d

    def not_in_auction(d):
        """A work that is a lot in Müzayede (auction.py) keeps its photos and its place until the lot is closed."""
        if d.get("status") == "auction":
            raise Bad("Bu eser açık artırmada. Açık artırma kapanmadan silinemez ya da durumu değiştirilemez.")

    def public(lid, d):
        out = dict({k: d[k] for k in PUBLIC if k in d}, id=lid)
        if out.get("ig_post") in (None, "", "-"):
            out["ig_post"] = ""
        if out.get("ig_url") in (None, "", "-"):
            out["ig_url"] = ""
        return out

    def mine(lid, d):
        return dict(d, id=lid)

    @app.errorhandler(Gone)
    def gone(e):
        return jsonify(error="Bu kayıt bulunamadı."), 404

    @app.errorhandler(Bad)
    def bad(e):
        return jsonify(error=str(e)), 400

    # ---------- public
    def signed_in():
        """Prices are for members. A missing, expired or unverified sign-in is simply a visitor here, not an error."""
        try:
            return bool(who()[0])
        except Exception:
            return False

    def priced(item, ok):
        """The item as this reader may see it: without a member's sign-in no price leaves the service."""
        if ok:
            return item
        out = {k: v for k, v in item.items() if k not in PRICES}
        if out.get("auction"):
            out["auction"] = {k: v for k, v in out["auction"].items() if k not in LOT_PRICES}
        return out

    def lot_of(lid):
        """The lot this work is (or was last) in: the live one, else the newest that was not cancelled."""
        rows = [(x.id, x.to_dict()) for x in db().collection("auction_lots").where("listing", "==", lid).stream()]
        rows = [r for r in rows if r[1].get("status") != "cancelled"]
        if not rows:
            return None
        i, d = max(rows, key=lambda r: (r[1].get("status") == "live", r[1].get("ends") or 0))
        return dict({k: d.get(k) for k in ("no", "starts", "ends", "status", "books") + LOT_PRICES}, id=i,
                    bids=[{"amt": b.get("amt"), "at": b.get("at")} for b in d.get("recent") or []])   # whose they are stays here

    def with_lot(lid, d, item, books=False):
        if d.get("status") in ("auction", "sold"):
            lot = lot_of(lid)
            in_books = (lot or {}).pop("books", None)
            if lot and not books:   # the list does not need every pey
                lot.pop("bids", None)
            if books and in_books:   # the books an admin ticked for this work when the lot was opened
                item["books"] = in_books
            if lot and (d["status"] == "auction" or lot["status"] == "sold"):
                item["auction"] = lot
        if d.get("status") == "auction":   # the asking price is the opening price now; "Hemen Al" is off
            item.update(buy_price=None, offers=False, min_offer=None)
        return item

    @app.get("/market")
    def market_list():
        ok, now = signed_in(), {}
        rows = ON_SALE.read()
        if any((r.get("auction") or {}).get("status") == "live" for r in rows) and _hooks.get("lots"):
            try:   # the pey and closing time move while this list is kept
                now = {x["id"]: x for x in _hooks["lots"]()}
            except Exception as e:
                print("market lots:", str(e)[:200], flush=True)
        out = []
        for r in rows:
            a = r.get("auction")
            if a and a["id"] in now:
                r = dict(r, auction=dict(a, **{k: now[a["id"]].get(k) for k in a if k in now[a["id"]]}))
            out.append(priced(r, ok))
        return jsonify(items=out, plans=PLANS, prices=ok)

    def on_sale():
        rows = [with_lot(s.id, s.to_dict(), public(s.id, s.to_dict()))
                for st in SHOWN for s in listings().where("status", "==", st).stream()]
        rows.sort(key=lambda r: (r["status"] != "sold", r.get("published", 0)), reverse=True)
        return rows

    # v3: works in Müzayede and sold works joined the list. A new path forces a rebuild on deploy, and the version of the
    # service before it keeps reading its own file.
    ON_SALE = Kept(bucket, "state/market.v3.json", on_sale, ttl=3600)

    @app.after_request
    def market_changed(resp):
        """Anything a seller, buyer or admin changed: the list of works on sale is worked out again for the next reader."""
        if request.method in ("POST", "DELETE") and resp.status_code == 200 and (
                (request.path.startswith("/market/") and request.path not in ("/market/pdf", "/market/profile"))
                or request.path.startswith(("/ig/listing/", "/auction/admin/lot"))):   # opening or closing a lot moves the work
            ON_SALE.old()
        return resp

    def live_lot(lid):
        return next((x.id for x in db().collection("auction_lots").where("listing", "==", lid).stream()
                     if x.to_dict().get("status") == "live"), None)

    @app.get("/market/l/<lid>")
    def market_one(lid):
        _, d = listing(lid)
        if d.get("status") not in ("active", "reserved", "sold", "auction"):
            uid, adm = who()
            if d.get("uid") != uid and not adm:
                raise Gone
        item = public(lid, d)
        if d.get("status") == "auction":   # no "Hemen Al" while it is a lot in Müzayede: the page sends people to give a pey
            item["lot"] = live_lot(lid)
        elif item.get("status") == "active":
            # Migration window: a live lot already exists but listing status was not flipped yet
            lot = live_lot(lid)
            if lot:
                item["lot"] = lot
        ok = signed_in()
        return jsonify(item=priced(with_lot(lid, d, item, books=True), ok), prices=ok)

    @app.get("/market/img/<lid>/<fid>")
    def market_img(lid, fid):
        _, d = listing(lid)
        if not any(p["id"] == fid for p in d.get("photos", [])):
            raise Gone
        open_ = d.get("status") in ("active", "reserved", "sold", "auction")
        if not open_:
            uid, adm = who()
            if d.get("uid") != uid and not adm:
                raise Gone
        small = request.args.get("s") == "t"
        data = bucket().blob(f"market/{lid}/{fid}" + (".t.jpg" if small else ".jpg")).download_as_bytes()
        r = Response(data, mimetype="image/jpeg")
        r.headers["Cache-Control"] = ("public, max-age=86400" if open_ else "private, max-age=600")
        return r

    # ---------- the member's own page
    @app.get("/market/me")
    def market_me():
        uid = member(None)
        s = seller_of(uid)
        mine_l = []
        for x in listings().where("uid", "==", uid).stream():
            row = mine(x.id, x.to_dict())
            if row.get("status") == "auction":
                row["lot"] = live_lot(x.id)
            mine_l.append(row)
        mine_l.sort(key=lambda r: r.get("updated", 0), reverse=True)
        got = []
        for x in offers().where("seller", "==", uid).stream():
            o = x.to_dict()
            got.append(for_seller(x.id, o))
        got.sort(key=lambda r: r.get("at", 0), reverse=True)
        made = []
        for x in offers().where("buyer", "==", uid).stream():
            o = x.to_dict()
            made.append({k: o.get(k) for k in ("lid", "kind", "amount", "status", "at", "title", "artist")} | {"id": x.id})
        made.sort(key=lambda r: r.get("at", 0), reverse=True)
        asked = [{k: x.to_dict().get(k) for k in ("lid", "text", "email", "at", "title", "artist")} | {"id": x.id}
                 for x in questions().where("seller", "==", uid).stream()]
        asked.sort(key=lambda r: r.get("at") or 0, reverse=True)
        sent = [{k: x.to_dict().get(k) for k in ("lid", "text", "at", "title", "artist")} | {"id": x.id}
                for x in questions().where("asker", "==", uid).stream()]
        sent.sort(key=lambda r: r.get("at") or 0, reverse=True)
        plan = PLANS.get(s.get("plan") or "free", PLANS["free"])
        plan = dict(plan, id=s.get("plan") or "free")
        if _is_admin():
            plan = dict(plan, listings=None)   # the site's own admins have no limit
        return jsonify(seller=s or None, plan=plan, plans=PLANS, listings=mine_l,
                       offers=got, mine=made, questions=asked, sent=sent[:50], email=request.environ.get("member_email", ""))

    @app.post("/market/pdf")
    def market_pdf():
        """The seller's own catalogue of their works on sale, built like a collection's (collection.build_pdf) but with
        each work's price: {ids?, title?, owner?, cover?, prices?}. ids: any of the seller's listings with photos, drafts and
        sold works too (a sold one shows "Satıldı" for its price). No ids: every work on sale or reserved."""
        from collection import build_pdf, cover_style, _order
        uid = member(None)
        d = request.get_json(silent=True) or {}
        rows = [mine(x.id, x.to_dict()) for x in listings().where("uid", "==", uid).stream()]
        ids = d.get("ids")
        if isinstance(ids, list) and ids:
            rows = [r for r in rows if r["id"] in set(map(str, ids))]
        else:
            rows = [r for r in rows if r.get("status") in ("active", "reserved")]
        rows = [r for r in rows if r.get("photos")]
        if not rows:
            return jsonify(error="Katalogda gösterilecek eser yok: satışta, fotoğraflı bir eser olmalı."), 400
        prices = d.get("prices", True) is not False
        for r in rows:
            p = f"{r['buy_price']:,} TL".replace(",", ".") if r.get("buy_price") else "Teklife açık" if r.get("offers") else ""
            r["sale_price"] = ("Satıldı" if r.get("status") == "sold" else
                               p + (" · Rezerve" if r.get("status") == "reserved" and p else "")) if prices else ""
            r.pop("source", None)
        rows.sort(key=_order)
        s = seller_of(uid)
        meta = {"title": _txt(d.get("title"), 120) or "Satıştaki eserler", "owner": _txt(d.get("owner"), 120) if "owner" in d else s.get("name", "")}

        def photo(lid, fid, side):
            from PIL import Image
            im = Image.open(io.BytesIO(bucket().blob(f"market/{lid}/{fid}.jpg").download_as_bytes())).convert("RGB")
            im.thumbnail((side, side))
            return im

        pdf = build_pdf(rows, meta, photo, False, None, d.get("cover", True) is not False, cover_style({"label": "Satışta"}))
        return Response(pdf, mimetype="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="satistaki-eserler.pdf"', "Cache-Control": "no-store"})

    def for_admin(oid, o):
        """Another seller's offer in the admins' inbox: never the full contact details, and the name and city only
        when the buyer agreed to the wording that names the admins too."""
        c = o.get("contact") or {}
        seen = {"name": c.get("name", ""), "city": c.get("city", "")} if o.get("admins") else {}
        return dict({k: o.get(k) for k in ("lid", "kind", "amount", "status", "at", "title", "artist")}, id=oid,
                    contact=seen, checks=o.get("checks", {}), full=False, other=True)

    def for_seller(oid, o):
        """An offer as its seller sees it: full contact details only once they have accepted it."""
        c = o.get("contact") or {}
        full = o.get("status") == "accepted"
        contact = dict(c) if full else {"name": c.get("name", ""), "city": c.get("city", ""),
                                         "tc": _mask(c.get("tc", "")), "phone": _mask(c.get("phone", ""))}
        return {"id": oid, "lid": o.get("lid"), "kind": o.get("kind"), "amount": o.get("amount"), "status": o.get("status"),
                "at": o.get("at"), "title": o.get("title"), "artist": o.get("artist"), "contact": contact,
                "checks": o.get("checks", {}), "full": full}

    # ---------- the member's own details, asked for once at sign-up
    def shown_profile(uid):
        p = profile_of(db, uid)
        return {k: p.get(k, "") for k in ("name", "phone", "city", "address")} if p else None

    @app.get("/market/profile")
    def market_profile():
        return jsonify(profile=shown_profile(member(None)))

    @app.post("/market/profile")
    def market_profile_save():
        uid = member(None)
        d = request.get_json(silent=True) or {}
        name, city, address = _txt(d.get("name"), 120), _txt(d.get("city"), 60), _txt(d.get("address"), 500)
        phone = phone_tr(d.get("phone"))
        if len(name.split()) < 2:
            raise Bad("Adınızı ve soyadınızı yazın.")
        if not phone:
            raise Bad("Cep telefonu numaranızı 05XX XXX XX XX biçiminde yazın.")
        if not city or len(address) < 10:
            raise Bad("Şehrinizi ve açık adresinizi yazın.")
        db().collection("market_members").document(uid).set({
            "name": name, "phone": phone, "city": city, "address": address, "at": int(time.time()),
            "email": request.environ.get("member_email", "")})
        if seller_of(uid):   # a seller's record keeps the same contact details
            sellers().document(uid).update({"phone": phone, "city": city, "address": address})
        return jsonify(profile=shown_profile(uid))

    @app.post("/market/apply")
    def market_apply():
        uid = member(None)
        d = request.get_json(silent=True) or {}
        cur = seller_of(uid)
        if cur.get("status") in ("verified", "suspended"):
            raise Bad("Satıcı kaydınız zaten var.")
        p = profile_of(db, uid)
        name, about = _txt(d.get("name"), 120), _txt(d.get("about"), 1000)
        if not name:
            raise Bad("Adınızı ya da galerinizin adını yazın.")
        if not p:
            raise Bad("Önce Hesabım’da telefonunuzu ve adresinizi ekleyin.")
        sellers().document(uid).set({"status": "pending", "name": name, "phone": p.get("phone", ""),
                                     "city": p.get("city", ""), "address": p.get("address", ""), "about": about,
                                     "email": request.environ.get("member_email", ""), "plan": cur.get("plan") or "free",
                                     "applied": int(time.time())}, merge=True)
        return jsonify(seller=seller_of(uid))

    # ---------- listings
    def verified(uid):
        s = seller_of(uid)
        if s.get("status") != "verified":
            raise Bad("Satış yapabilmek için hesabınızın onaylanması gerekiyor.")
        return s

    @app.post("/market/listing")
    def market_save():
        uid = member(None)
        s = verified(uid)
        d = request.get_json(silent=True) or {}
        upd = {k: _txt(d.get(k), n) for k, n in TEXT.items() if k in d}
        if "buy_price" in d:
            upd["buy_price"] = _money(d.get("buy_price"))
        if "offers" in d:
            upd["offers"] = bool(d.get("offers"))
        if "min_offer" in d:
            upd["min_offer"] = _money(d.get("min_offer"))
        if "extra" in d:
            upd["extra"] = _extra(d.get("extra"))
        if "catalog" in d:   # is the work in a catalogue or book: yes, no, or not said
            upd["catalog"] = d["catalog"] if d["catalog"] in ("yes", "no") else ""
        upd.update(updated=int(time.time()), seller_name=s.get("name", ""), currency="TL")
        lid = d.get("id")
        if lid:
            ref, cur = own_listing(uid, lid)
            if cur.get("status") == "sold":
                raise Bad("Satılmış bir eser değiştirilemez.")
            ref.update(upd)
            lot = cur.get("status") == "auction" and upd.get("catalog", cur.get("catalog")) != cur.get("catalog") and live_lot(lid)
            if lot:   # an open lot has its own copy of the work's details
                r = db().collection("auction_lots").document(lot)
                r.update({"art": dict(r.get().to_dict().get("art") or {}, catalog=upd["catalog"])})
            cur.update(upd)
            return jsonify(item=mine(lid, cur))
        lid = secrets.token_hex(8)
        doc = dict(upd, uid=uid, status="draft", photos=[], created=int(time.time()))
        listings().document(lid).set(doc)
        return jsonify(item=mine(lid, doc))

    @app.post("/market/listing/<lid>/photo")
    def market_photo(lid):
        uid = member(None)
        verified(uid)
        ref, cur = own_listing(uid, lid)
        if len(cur.get("photos", [])) >= MAX_PHOTOS:
            raise Bad(f"Bir esere en fazla {MAX_PHOTOS} fotoğraf eklenebilir.")
        data = request.get_data(cache=False)
        if not data or len(data) > MAX_BYTES:
            raise Bad("Fotoğraf en fazla 25 MB olabilir.")
        full, small, w, h = _photo(data)
        if not full:
            raise Bad("Fotoğraf okunamadı. JPEG ya da PNG deneyin.")
        fid = secrets.token_hex(8)
        bucket().blob(f"market/{lid}/{fid}.jpg").upload_from_string(full, content_type="image/jpeg")
        bucket().blob(f"market/{lid}/{fid}.t.jpg").upload_from_string(small, content_type="image/jpeg")
        entry = {"id": fid, "w": w, "h": h}
        ref.update({"photos": firestore.ArrayUnion([entry]), "updated": int(time.time())})
        cur["photos"] = cur.get("photos", []) + [entry]
        return jsonify(item=mine(lid, cur))

    @app.delete("/market/listing/<lid>/photo/<fid>")
    def market_unphoto(lid, fid):
        uid = member(None)
        ref, cur = own_listing(uid, lid)
        not_in_auction(cur)
        for n in (f"{fid}.jpg", f"{fid}.t.jpg"):
            b = bucket().blob(f"market/{lid}/{n}")
            if b.exists():
                b.delete()
        cur["photos"] = [p for p in cur.get("photos", []) if p["id"] != fid]
        ref.update({"photos": cur["photos"]})
        return jsonify(item=mine(lid, cur))

    # ---------- videos: sent in pieces of VID_PART, joined in the bucket when the last one arrives
    def vparts(lid, vid):
        return [b for b in bucket().list_blobs(prefix=f"market/{lid}/v/{vid}.")]

    @app.post("/market/listing/<lid>/video")
    def market_video(lid):
        """?part=<n>&of=<how many>[&vid=<id from the first answer>], body: that piece of the file."""
        uid = member(None)
        verified(uid)
        ref, cur = own_listing(uid, lid)
        try:
            part, of = int(request.args.get("part", "")), int(request.args.get("of", ""))
        except ValueError:
            raise Bad("Video okunamadı.")
        if not 1 <= of <= VID_PARTS or not 0 <= part < of:
            raise Bad(f"Bir video en fazla {VID_PART * VID_PARTS // (1024 * 1024)} MB olabilir.")
        data = request.get_data(cache=False)
        if not data or len(data) > VID_PART or (part < of - 1 and len(data) != VID_PART):
            raise Bad("Video okunamadı. Yeniden deneyin.")
        if part == 0:
            if len(cur.get("videos", [])) >= MAX_VIDEOS:
                raise Bad(f"Bir esere en fazla {MAX_VIDEOS} video eklenebilir.")
            kind = _video_type(data[:16])
            if not kind:
                raise Bad("Bu dosya bir video gibi görünmüyor. MP4 ya da MOV deneyin.")
            vid = secrets.token_hex(8)
        else:
            vid = request.args.get("vid", "")
            first = bucket().get_blob(f"market/{lid}/v/{vid}.000") if VID.match(vid) else None
            if not first:
                raise Bad("Video yüklemesi bulunamadı. Yeniden deneyin.")
            kind = first.content_type
        bucket().blob(f"market/{lid}/v/{vid}.{part:03d}").upload_from_string(data, content_type=kind)
        if part < of - 1:
            return jsonify(vid=vid)
        parts = sorted(vparts(lid, vid), key=lambda b: b.name)
        if [b.name.rsplit(".", 1)[1] for b in parts] != [f"{i:03d}" for i in range(of)]:
            raise Bad("Videonun bir parçası eksik. Yeniden yükleyin.")
        whole = bucket().blob(f"market/{lid}/{vid}.video")
        whole.content_type = kind
        whole.compose(parts)
        for b in parts:
            b.delete()
        entry = {"id": vid, "type": kind, "size": sum(b.size or 0 for b in parts)}
        ref.update({"videos": firestore.ArrayUnion([entry]), "updated": int(time.time())})
        cur["videos"] = cur.get("videos", []) + [entry]
        return jsonify(vid=vid, item=mine(lid, cur))

    def drop_video(lid, vid):
        for b in [bucket().blob(f"market/{lid}/{vid}.video")] + vparts(lid, vid):
            if b.exists():
                b.delete()

    @app.delete("/market/listing/<lid>/video/<vid>")
    def market_unvideo(lid, vid):
        uid = member(None)
        ref, cur = own_listing(uid, lid)
        not_in_auction(cur)
        if not VID.match(vid):
            raise Gone
        drop_video(lid, vid)
        cur["videos"] = [v for v in cur.get("videos", []) if v["id"] != vid]
        ref.update({"videos": cur["videos"]})
        return jsonify(item=mine(lid, cur))

    @app.get("/market/vid/<lid>/<vid>")
    def market_vid(lid, vid):
        """A video, in the pieces the player asks for (Range): phones will not play one that cannot be asked for in pieces."""
        _, d = listing(lid)
        v = next((v for v in d.get("videos", []) if v["id"] == vid), None)
        if not v:
            raise Gone
        if d.get("status") not in ("active", "reserved", "sold", "auction"):
            uid, adm = who()
            if d.get("uid") != uid and not adm:
                raise Gone
        blob = bucket().get_blob(f"market/{lid}/{vid}.video")
        if not blob:
            raise Gone
        size, step = blob.size, 4 * 1024 * 1024
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            a = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2)))
            b = min(int(m.group(2)) if m.group(1) and m.group(2) else size - 1, size - 1, a + step - 1)
            if a >= size:
                return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
            r = Response(blob.download_as_bytes(start=a, end=b), status=206, mimetype=v["type"])
            r.headers["Content-Range"] = f"bytes {a}-{b}/{size}"
        else:
            r = Response((blob.download_as_bytes(start=a, end=min(a + step, size) - 1) for a in range(0, size, step)), mimetype=v["type"])
            r.headers["Content-Length"] = str(size)
        r.headers["Accept-Ranges"] = "bytes"
        return r

    @app.post("/market/listing/<lid>/status")
    def market_status(lid):
        uid = member(None)
        ref, cur = own_listing(uid, lid)
        not_in_auction(cur)
        want = (request.get_json(silent=True) or {}).get("status")
        if want not in ("active", "withdrawn", "sold"):
            raise Bad("Geçersiz durum.")
        upd = {"status": want, "updated": int(time.time())}
        if want == "active":
            s = verified(uid)
            if not cur.get("photos"):
                raise Bad("Yayınlamadan önce en az bir fotoğraf ekleyin.")
            if not cur.get("artist") and not cur.get("title"):
                raise Bad("Sanatçıyı ya da eserin adını yazın.")
            if not cur.get("buy_price") and not cur.get("offers"):
                raise Bad("Bir “Hemen Al” fiyatı girin ya da teklife açın.")
            limit = PLANS.get(s.get("plan") or "free", PLANS["free"])["listings"]
            live = sum(1 for x in listings().where("uid", "==", uid).stream()
                       if x.id != lid and x.to_dict().get("status") in ("active", "reserved"))
            if live >= limit and not _is_admin():
                raise Bad(f"Planınızla aynı anda en fazla {limit} eser satışta olabilir.")
            if cur.get("status") != "active":
                upd["published"] = int(time.time())
        ref.update(upd)
        cur.update(upd)
        return jsonify(item=mine(lid, cur))

    @app.post("/market/listing/<lid>/auction")
    def market_auction(lid):
        """The seller starts an auction for their own work, choosing the opening price and the closing time.
        No Instagram post is made here; a post the listing already has is kept on the lot."""
        uid = member(None)
        verified(uid)
        _, cur = own_listing(uid, lid)
        not_in_auction(cur)
        if any(x.to_dict().get("status") == "pending" for x in offers().where("lid", "==", lid).stream()):
            raise Bad("Bu eserin yanıt bekleyen teklifi var. Önce teklifi yanıtlayın.")
        d = request.get_json(silent=True) or {}
        lot = _hooks["open_lot"](lid, cur, uid, _money(d.get("start_price")), d.get("ends"))
        _, cur = listing(lid)
        return jsonify(item=dict(mine(lid, cur), lot=lot), lot=lot)

    @app.delete("/market/listing/<lid>")
    def market_delete(lid):
        uid = member(None)
        ref, cur = own_listing(uid, lid)
        not_in_auction(cur)
        drop_listing(lid, cur, ref)
        return jsonify(ok=True)

    def drop_listing(lid, cur, ref):
        for b in bucket().list_blobs(prefix=f"market/{lid}/v/"):   # pieces of a video that never finished
            b.delete()
        for v in cur.get("videos", []):
            drop_video(lid, v["id"])
        for p in cur.get("photos", []):
            for n in (f"{p['id']}.jpg", f"{p['id']}.t.jpg"):
                b = bucket().blob(f"market/{lid}/{n}")
                if b.exists():
                    b.delete()
        for x in offers().where("lid", "==", lid).stream():
            if x.to_dict().get("status") == "pending":
                x.reference.update({"status": "expired", "decided": int(time.time())})
        ref.delete()

    # ---------- buying and offers
    @app.post("/market/l/<lid>/offer")
    def market_offer(lid):
        uid = member(None)
        ref, cur = listing(lid)
        if cur.get("uid") == uid:
            raise Bad("Kendi eserinize teklif veremezsiniz.")
        if cur.get("status") != "active":
            raise Bad("Bu eser şu an satışta değil.")
        d = request.get_json(silent=True) or {}
        kind = d.get("kind")
        if kind == "buy":
            if not cur.get("buy_price"):
                raise Bad("Bu eserin “Hemen Al” fiyatı yok.")
            amount = cur["buy_price"]
        elif kind == "offer":
            if not cur.get("offers"):
                raise Bad("Bu eser teklife açık değil.")
            amount = _money(d.get("amount"))
            if not amount:
                raise Bad("Teklif tutarını yazın.")
            if cur.get("min_offer") and amount < cur["min_offer"]:
                raise Bad(f"En düşük teklif {cur['min_offer']:,} TL.".replace(",", "."))
            if cur.get("buy_price") and amount >= cur["buy_price"]:
                raise Bad("Bu tutarla “Hemen Al” seçeneğini kullanın.")
        else:
            raise Bad("Teklif türü anlaşılamadı.")
        name, address, city = _txt(d.get("name"), 120), _txt(d.get("address"), 500), _txt(d.get("city"), 60)
        tc, phone = re.sub(r"\D", "", str(d.get("tc") or "")), phone_tr(d.get("phone"))
        email = request.environ.get("member_email", "")
        if len(name.split()) < 2:
            raise Bad("Adınızı ve soyadınızı yazın.")
        if not tc_ok(tc):
            raise Bad("T.C. Kimlik numarası geçerli değil.")
        if len(address) < 10 or not city:
            raise Bad("Açık adresinizi ve şehrinizi yazın.")
        if not phone:
            raise Bad("Cep telefonu numaranızı 05XX XXX XX XX biçiminde yazın.")
        if not email:
            raise Bad("Hesabınızda doğrulanmış bir e-posta adresi yok.")
        if d.get("consent") is not True:
            raise Bad("Bilgilerinizin satıcıyla paylaşılmasını onaylayın.")
        waiting = [x for x in offers().where("buyer", "==", uid).stream() if x.to_dict().get("status") == "pending"]
        if any(x.to_dict().get("lid") == lid for x in waiting):
            raise Bad("Bu eser için yanıt bekleyen bir teklifiniz var.")
        if len(waiting) >= 10:
            raise Bad("Yanıt bekleyen en fazla 10 teklifiniz olabilir.")
        oid = secrets.token_hex(8)
        offers().document(oid).set({
            "lid": lid, "seller": cur["uid"], "buyer": uid, "kind": kind, "amount": amount, "status": "pending",
            "at": int(time.time()), "title": cur.get("title", ""), "artist": cur.get("artist", ""),
            "admins": d.get("admins") is True,   # the form's wording said the site's admins see the offer as well
            "contact": {"name": name, "tc": tc, "address": address, "city": city, "phone": phone, "email": email},
            # what has been checked: the ID number's check digits and the verified sign-in e-mail. SMS and the official
            # identity check (NVİ, name + birth year + ID number) are to be decided.
            "checks": {"tc_digits": True, "email": True, "phone_sms": False, "identity": False},
        })
        if kind == "buy":   # reserved for this buyer until the seller answers
            ref.update({"status": "reserved", "updated": int(time.time())})
        return jsonify(ok=True, id=oid)

    def offer_of(oid):
        if not ID.match(oid or ""):
            raise Gone
        ref = offers().document(oid)
        snap = ref.get()
        if not snap.exists:
            raise Gone
        return ref, snap.to_dict()

    @app.post("/market/offer/<oid>/decide")
    def market_decide(oid):
        uid = member(None)
        ref, o = offer_of(oid)
        own = o.get("seller") == uid
        if not own and not _is_admin():
            raise Gone
        if o.get("status") != "pending":
            raise Bad("Bu teklif artık yanıt beklemiyor.")
        yes = (request.get_json(silent=True) or {}).get("decision") == "accept"
        if yes and listing(o["lid"])[1].get("status") not in ("active", "reserved"):
            raise Bad("Bu eser şu an satışta değil; teklif kabul edilemez.")
        ref.update({"status": "accepted" if yes else "declined", "decided": int(time.time()), "decided_by": uid})
        try:
            lref, l = listing(o["lid"])
            if yes:   # the work is kept for this buyer; the seller marks it sold once the sale is done
                lref.update({"status": "reserved", "updated": int(time.time())})
                for x in offers().where("lid", "==", o["lid"]).stream():
                    if x.id != oid and x.to_dict().get("status") == "pending":
                        x.reference.update({"status": "declined", "decided": int(time.time())})
            elif o.get("kind") == "buy" and l.get("status") == "reserved":
                lref.update({"status": "active", "updated": int(time.time())})
        except Gone:
            pass
        o.update(status="accepted" if yes else "declined")
        return jsonify(offer=for_seller(oid, o) if own else for_admin(oid, o))

    @app.post("/market/offer/<oid>/withdraw")
    def market_withdraw(oid):
        uid = member(None)
        ref, o = offer_of(oid)
        if o.get("buyer") != uid:
            raise Gone
        if o.get("status") != "pending":
            raise Bad("Bu teklif artık geri çekilemez.")
        ref.update({"status": "withdrawn", "decided": int(time.time())})
        if o.get("kind") == "buy":
            try:
                lref, l = listing(o["lid"])
                if l.get("status") == "reserved":
                    lref.update({"status": "active", "updated": int(time.time())})
            except Gone:
                pass
        return jsonify(ok=True)

    # ---------- admins
    @app.get("/market/admin")
    def market_admin():
        member("admin")
        rows = [dict(x.to_dict(), uid=x.id) for x in sellers().stream()]
        rows.sort(key=lambda r: (r.get("status") != "pending", -(r.get("applied") or 0)))
        return jsonify(sellers=rows, plans=PLANS)

    @app.get("/market/admin/listings")
    def market_admin_listings():
        """Every seller's works, newest change first, to look at; only the work's own seller can change it. And the
        offers other sellers got, which an admin can answer too."""
        uid = member("admin")
        cur = {}
        for x in db().collection("auction_lots").where("status", "==", "live").stream():
            d = x.to_dict()
            cur[d.get("listing")] = {"id": x.id, "ends": d.get("ends"), "cur": d.get("cur") or d.get("start_price")}
        rows = []
        for x in listings().stream():
            d = x.to_dict()
            rows.append(dict(public(x.id, d), uid=d.get("uid"), updated=d.get("updated") or d.get("created") or 0,
                             lot=cur.get(x.id)))
        rows.sort(key=lambda r: r["updated"], reverse=True)
        got = [for_admin(x.id, x.to_dict()) for x in offers().stream() if x.to_dict().get("seller") != uid]
        got.sort(key=lambda r: r.get("at") or 0, reverse=True)
        return jsonify(items=rows, offers=got)

    @app.post("/market/admin/deal/<lid>")
    def market_admin_deal(lid):
        member("admin")
        ref, _ = listing(lid)
        on = (request.get_json(silent=True) or {}).get("on") is True
        ref.update({"deal": on})
        return jsonify(ok=True, deal=on)

    @app.post("/market/admin/seller/<uid>")
    def market_admin_set(uid):
        member("admin")
        if not UID.match(uid or ""):
            raise Gone
        d = request.get_json(silent=True) or {}
        ref = sellers().document(uid)
        if not ref.get().exists:
            raise Gone
        upd = {"decided": int(time.time()), "decided_by": request.environ.get("member_email", "")}
        if d.get("status") in SELLER_STATES:
            upd["status"] = d["status"]
        if d.get("plan") in PLANS:
            upd["plan"] = d["plan"]
        if "note" in d:
            upd["note"] = _txt(d.get("note"), 500)
        ref.update(upd)
        if upd.get("status") in ("rejected", "suspended"):   # their works leave the sale
            for x in listings().where("uid", "==", uid).stream():
                if x.to_dict().get("status") in ("active", "reserved"):
                    x.reference.update({"status": "withdrawn", "updated": int(time.time())})
        return jsonify(seller=dict(ref.get().to_dict(), uid=uid))

    # ---------- questions to the seller
    @app.post("/market/l/<lid>/ask")
    def market_ask(lid):
        """A signed-in member asks the seller about a work. The seller sees the question with the asker's verified
        e-mail address (the form says so) and answers by e-mail."""
        uid = member(None)
        ref, cur = listing(lid)
        if cur.get("uid") == uid:
            raise Bad("Kendi eseriniz için soru gönderemezsiniz.")
        if cur.get("status") not in ("active", "reserved"):
            raise Bad("Bu eser şu an satışta değil.")
        text = _txt((request.get_json(silent=True) or {}).get("text"), 1000)
        if len(text) < 5:
            raise Bad("Sorunuzu yazın.")
        email = request.environ.get("member_email", "")
        if not email:
            raise Bad("Hesabınızda doğrulanmış bir e-posta adresi yok.")
        since = int(time.time()) - 86400
        recent = [x for x in questions().where("asker", "==", uid).stream() if (x.to_dict().get("at") or 0) > since]
        if len(recent) >= 20:
            raise Bad("Bir günde en fazla 20 soru gönderebilirsiniz.")
        qid = secrets.token_hex(8)
        questions().document(qid).set({"lid": lid, "seller": cur["uid"], "asker": uid, "email": email, "text": text,
                                       "at": int(time.time()), "title": cur.get("title", ""), "artist": cur.get("artist", "")})
        return jsonify(ok=True, id=qid)

    @app.post("/market/q/<qid>/delete")
    def market_question_delete(qid):
        uid = member(None)
        ref = questions().document(qid)
        q = ref.get().to_dict()
        if not q or q.get("seller") != uid:
            raise Gone("Soru bulunamadı.")
        ref.delete()
        return jsonify(ok=True)

    @app.delete("/market/me")
    def market_wipe():
        """Account deletion: the person's listings (with photos), their seller record, and the offers they made."""
        uid = member(None)
        for x in listings().where("uid", "==", uid).stream():
            drop_listing(x.id, x.to_dict(), x.reference)
        for x in offers().where("buyer", "==", uid).stream():
            o = x.to_dict()
            if o.get("status") == "pending" and o.get("kind") == "buy":
                try:
                    lref, l = listing(o["lid"])
                    if l.get("status") == "reserved":
                        lref.update({"status": "active"})
                except Gone:
                    pass
            x.reference.delete()
        for field in ("asker", "seller"):       # the questions they asked, and the ones they received
            for x in questions().where(field, "==", uid).stream():
                x.reference.delete()
        sellers().document(uid).delete()
        db().collection("market_members").document(uid).delete()
        return jsonify(ok=True)
