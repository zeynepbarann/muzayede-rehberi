"""Satış: works people ask to sell, which go up for auction once an admin approves them.

No money moves through the site. The flow:

  0. A signed-in member who has given their phone and address applies to sell (POST /market/apply); an admin approves or
     rejects them. Until then they cannot prepare or send a work. Admins need no approval as sellers.
  1. An approved seller prepares a work (from Koleksiyonum on the site) and sends it for approval (status "pending"). They write the opening price they want, never the time. Admins' own works go the same way.
  2. An admin approves it with an opening price and a closing time, which opens the lot (auction.py), or sends it back
     with a note (status "draft" again). While it waits, its seller cannot change it. In auction they cannot
     either; they can take it off sale or delete it only until the first pey. An admin can change any work at any time, and
     take any off sale before its first pey. In auction nobody edits a work.
  3. The lot closes (auction.close): with a pey the work is sold and nobody changes it any more; without, it is a draft again.

  Statuses: draft, pending, auction, sold, withdrawn. "active" and "reserved" are from the time works were also sold at
  a fixed price or for offers; they are no longer public and can be sent for approval. The offers made then are still in
  market_offers and are only read when an account is deleted.

Privacy: everything lives in Firestore collections browsers cannot read (firestore.rules) and in the private bucket
under market/; this service decides what each person sees. DELETE /market/me removes a person's listings, photos and
offers (account deletion).

  GET    /market                         public: works in auction and sold (newest first, sold ones last)
  GET    /market/l/<lid>                 public: one work. Both leave every price out unless a member is signed in ("prices": true).
  GET    /market/img/<lid>/<fid>?s=t     public for a published work; else its seller or an admin
  GET    /market/me                      the member: seller record, plan, own listings, questions received and sent
  POST   /market/pdf                     {ids?, title?, owner?, cover?, prices?} → application/pdf (own works; admins: any)
  GET    /market/profile                 the member's own name, phone, city and address (asked for at sign-up)
  POST   /market/profile                 {name, phone, city, address}
  POST   /market/username                {username}: the name at the top of their page; no two members have the same one
  POST   /market/apply                   {name, about}: ask to become a seller
  POST   /market/listing                 {id?, artist, title, …, extra: [{k, v}]} → the listing (a draft at first)
  POST   /market/listing/<lid>/photo     body: a picture
  DELETE /market/listing/<lid>/photo/<fid>
  POST   /market/listing/<lid>/video?part=&of=&vid=   body: one piece of a video (8 MB each, 200 MB in all)
  DELETE /market/listing/<lid>/video/<vid>
  GET    /market/vid/<lid>/<vid>         a video, public like the photos; answers Range requests
  POST   /market/listing/<lid>/status    {status: pending | draft}: ask for approval, or take the request back
  POST   /market/listing/<lid>/offer     {accept, price}: the seller answers the opening price an admin offered (below)
  DELETE /market/listing/<lid>           its seller, never once its auction has started; an admin any time: its auction is cancelled first
  GET    /market/admin                   sellers (admins)
  GET    /market/admin/members           everyone with an account (admins)
  GET    /market/admin/listings          every work of every seller, drafts included, and who has applied to sell (admins)
  POST   /market/admin/approve/<lid>     {start_price, ends}: approve a waiting work (admins). The seller wrote the opening
                                         price they want (ask_price): at that price or above the lot opens at once; below it
                                         the price goes to the seller as an offer, and the lot opens when they accept
  POST   /market/admin/return/<lid>      {note}: send it back to its seller (admins)
  POST   /market/admin/deal/<lid>        {on}: mark a work as "Fırsat eseri", a tag on its card (admins)
  POST   /market/admin/seller/<uid>      {status?, plan?, note?} (admins). Status "verified" also e-mails the seller
                                         (mailer.seller_approved) when SMTP is set; a failed mail never undoes the approval.
  POST   /market/hello                   notes a new account for the admins' member list, also before its e-mail is confirmed
  DELETE /market/me
"""
import datetime, io, re, secrets, time

from flask import Response, jsonify, request

import mailer
import video_ig
from kept import Kept

ID = re.compile(r"^[0-9a-f]{16}$")
UID = re.compile(r"^[A-Za-z0-9]{10,128}$")
MAX_PHOTOS, MAX_BYTES = 20, 25 * 1024 * 1024
# videos come in pieces (a request to the service may carry 32 MB at most) and are joined in the bucket
MAX_VIDEOS, VID_PART, VID_PARTS = 3, 8 * 1024 * 1024, 25
VID = re.compile(r"^[0-9a-f]{16}$")
# a username: small letters, digits, dot and underscore. Names that look like the site's own are for admins
UNAME = re.compile(r"^(?=.*[a-z0-9])[a-z0-9._]{3,20}$")
UNAME_OURS = re.compile(r"^(1622.*|admin.*|yonetici|yonetim|destek)$")
MAX_EXTRA = 20   # the seller's own details: any heading with any text
# plans: how many works a seller may have waiting or in auction at once. An admin sets the plan.
PLANS = {"free": {"name": "Başlangıç", "listings": 3}, "pro": {"name": "Profesyonel", "listings": 50}}
TEXT = {"artist": 120, "title": 200, "year": 40, "technique": 160, "size": 120, "signature": 160, "edition": 80,
        "condition": 300, "description": 4000, "city": 60, "seller_name": 120}
PUBLIC = ("artist", "title", "year", "technique", "size", "signature", "edition", "condition", "description", "city", "catalog",
          "photos", "videos", "extra", "status", "seller_name", "published",
          "ig_post", "ig_url", "deal", "unsold")
SELLER_STATES = ("pending", "verified", "rejected", "suspended")
# Wired from main.py / auction_local.py after auction.register.
# open_lot(): auction.open_sale; lots(): the auction's own list, for the current pey; sync_lot(): the open lot takes the work's changes;
# (needs_word below: whether a price needs the seller's word first)
_hooks = {"open_lot": None, "lots": None, "sync_lot": None, "settle": None, "cancel_lots": None, "video": None}
list_old = lambda: None   # set in register(): the list everyone reads is worked out again (auction.py calls it when a lot closes)
SHOWN = ("auction", "sold")                        # what everyone sees
LOT_PRICES = ("cur", "start_price", "n", "bids")   # for signed-in members only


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


def needs_word(d, by, price):
    """Whether opening this work at this price needs its seller's word first: below the price they want, or they wrote none.
    An admin's own work never does."""
    return d.get("uid") != by and not (d.get("ask_price") and (price or 0) >= d["ask_price"])


def _money(v):
    """A positive whole amount in TL from "125.000", "125000", 125000 …; None when empty or not a number."""
    if v in (None, ""):
        return None
    s = re.sub(r"[^\d]", "", str(v).split(",")[0])
    return int(s) if s and 0 < int(s) < 10 ** 12 else None


def phone_tr(p):
    """A Turkish mobile number as +905XXXXXXXXX, or None."""
    s = re.sub(r"[^\d]", "", p or "")
    s = s[2:] if s.startswith("90") and len(s) == 12 else s[1:] if s.startswith("0") and len(s) == 11 else s
    return "+90" + s if re.fullmatch(r"5\d{9}", s) else None


def profile_of(db, uid):
    """What the member told us about themselves at sign-up, or {}: name, phone, city, address. Never public."""
    return db().collection("market_members").document(uid).get().to_dict() or {}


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

    def editable(uid, lid):
        """The listing, if this member may change it now: an admin any work, a seller their own until it is sent for approval. In auction and
        after it nobody does, admins neither."""
        adm = _is_admin()
        ref, d = listing(lid) if adm else own_listing(uid, lid)
        if d.get("status") == "auction" and time.time() >= ((lot_of(lid) or {}).get("ends") or 9e12):
            _hooks["settle"]()
            _, d = listing(lid)
        if d.get("status") == "sold":
            raise Bad("Açık artırma kapandı ve eser satıldı; artık değiştirilemez.")
        if d.get("status") == "auction":
            raise Bad("Bu eser açık artırmada; bilgileri, fotoğrafları ve videoları değiştirilemez.")
        if not adm:
            can_sell(uid)
            if d.get("status") == "pending":
                raise Bad("Eser onay bekliyor. Değiştirmek için önce isteği geri çekin.")
        return ref, d

    def changed(lid, d):
        """An open lot keeps its own copy of the work: it takes the change too."""
        if d.get("status") == "auction" and _hooks.get("sync_lot"):
            _hooks["sync_lot"](lid, d)

    def not_in_auction(d):
        """A work in auction keeps its place until the lot is closed."""
        if d.get("status") == "auction":
            raise Bad("Bu eser açık artırmada. Başlayan açık artırma bağlayıcıdır; kapatılamaz, geri çekilemez ve silinemez.")

    def public(lid, d):
        out = dict({k: d[k] for k in PUBLIC if k in d}, id=lid)
        if d.get("status") == "pending":   # only its seller and the admins are shown a waiting work
            out.update(ask_price=d.get("ask_price"), offer=d.get("offer"))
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
        out = dict(item)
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
        return item

    def ended_unsold(lid, d):
        """A work whose last auction closed without a pey, as everyone sees it among the finished ones: the lot's own copy of the work,
        so what its seller changes afterwards stays private. None when it was not so, or the work is on sale again or sold."""
        if not d or d.get("status") in SHOWN:
            return None
        rows = [(x.id, x.to_dict()) for x in db().collection("auction_lots").where("listing", "==", lid).stream()]
        rows = [r for r in rows if r[1].get("status") != "cancelled"]
        i, lot = max(rows, key=lambda r: r[1].get("ends") or 0) if rows else ("", {})
        if lot.get("status") != "unsold":
            return None
        item = {k: v for k, v in (lot.get("art") or {}).items() if k in PUBLIC}
        for k in ("photos", "videos", "extra"):   # a photo or video its seller has since deleted is gone here too
            has = {x.get("id") for x in d.get(k) or []}
            item[k] = [x for x in lot.get(k) or [] if k == "extra" or x.get("id") in has]
        item.update(id=lid, status="unsold", unsold=lot.get("ends"), published=d.get("published") or 0, ig_post="", ig_url="",
                    auction=dict({k: lot.get(k) for k in ("no", "starts", "ends", "status") + LOT_PRICES}, id=i, bids=[]))
        return item

    def open_file(lid, d, kind, fid):
        """A photo or video everyone may see: its work is on sale, sold, or among the finished auctions."""
        return d.get("status") in SHOWN or any(x.get("id") == fid for x in (ended_unsold(lid, d) or {}).get(kind, []))

    @app.get("/market")
    def market_list():
        ok, now = signed_in(), {}
        rows = ON_SALE.read()
        if any(r["status"] == "auction" and time.time() >= ((r.get("auction") or {}).get("ends") or 9e12) for r in rows):
            _hooks["settle"]()   # a closing time has passed: decided before anyone sees it
            ON_SALE.old()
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
        past = {x.to_dict().get("listing") for x in db().collection("auction_lots").where("status", "==", "unsold").stream()}
        rows += [r for r in (ended_unsold(i, listings().document(i).get().to_dict()) for i in past if i) if r]
        rows.sort(key=lambda r: (r["status"] == "auction", r.get("published", 0)), reverse=True)
        return rows

    # v6: works in auction, sold ones, and those that closed without a pey. A new path forces a rebuild on deploy, and the version of the service
    # before it keeps reading its own file.
    ON_SALE = Kept(bucket, "state/market.v6.json", on_sale, ttl=3600)
    global list_old
    list_old = ON_SALE.old

    @app.after_request
    def market_changed(resp):
        """Anything a seller or admin changed: the list of works is worked out again for the next reader."""
        if request.method in ("POST", "DELETE") and resp.status_code == 200 and (
                (request.path.startswith("/market/") and request.path not in ("/market/pdf", "/market/profile", "/market/username"))
                or request.path.startswith(("/ig/listing/", "/auction/admin/lot"))):   # opening or closing a lot moves the work
            ON_SALE.old()
        return resp

    def live_lot(lid):
        return next((x.id for x in db().collection("auction_lots").where("listing", "==", lid).stream()
                     if x.to_dict().get("status") == "live"), None)

    @app.get("/market/l/<lid>")
    def market_one(lid):
        _, d = listing(lid)
        if d.get("status") == "auction" and time.time() >= ((lot_of(lid) or {}).get("ends") or 9e12):
            _hooks["settle"]()
            _, d = listing(lid)
        if d.get("status") not in SHOWN:
            try:
                uid, adm = who()
            except Exception:   # a visitor
                uid, adm = None, False
            if d.get("uid") != uid and not adm:
                past = ended_unsold(lid, d)
                if not past:
                    raise Gone
                ok = signed_in()
                return jsonify(item=priced(past, ok), prices=ok)
        item = public(lid, d)
        if d.get("status") == "auction":
            item["lot"] = live_lot(lid)
        ok = signed_in()
        return jsonify(item=priced(with_lot(lid, d, item, books=True), ok), prices=ok)

    @app.get("/market/img/<lid>/<fid>")
    def market_img(lid, fid):
        _, d = listing(lid)
        if not any(p["id"] == fid for p in d.get("photos", [])):
            raise Gone
        open_ = open_file(lid, d, "photos", fid)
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
    met_on = {}   # uid -> the day already noted here

    def met(uid):
        """Notes that this member was here, once a day: with the forms they filled in, it is what the admins' member list is made of."""
        now = int(time.time())
        if met_on.get(uid) == now // 86400:
            return
        since = request.args.get("since", "")      # when the account was opened, as their sign-in says
        d = {"email": request.environ.get("member_email", ""), "admin": _is_admin(), "last": now, "unconfirmed": False}
        if since.isdigit() and 1_600_000_000 < int(since) <= now + 300:
            d["first"] = int(since)
        db().collection("market_seen").document(uid).set(d, merge=True)
        met_on[uid] = now // 86400

    @app.post("/market/hello")
    def market_hello():
        """Someone signed up. Until their e-mail is confirmed this only puts them on the admins' member list, marked so; it opens nothing."""
        uid = member(None, unconfirmed=True)
        provider = request.environ.get("member_provider") or ""
        ref, now, since = db().collection("market_seen").document(uid), int(time.time()), request.args.get("since", "")
        old = ref.get().to_dict() or {}
        # Google/Apple: member() is not "unconfirmed" until oauth_pending exists. A concurrent wait-screen
        # hello must not call met() (unconfirmed:false) before /auth/oauth-verify, or the verify call
        # would see an "existing" row and skip the hold. Established social members still use met().
        if provider in ("google.com", "apple.com") and not request.environ.get("member_unconfirmed"):
            import auth_mail
            if auth_mail.existing_oauth_member(old) or old.get("oauth_confirmed") or old.get("welcome_sent"):
                met_on.pop(uid, None)
                met(uid)
                return jsonify(ok=True)
            if (old.get("last") or 0) // 86400 != now // 86400:
                d = {"email": request.environ.get("member_email", ""), "last": now, "unconfirmed": True}
                if since.isdigit() and 1_600_000_000 < int(since) <= now + 300:
                    d["first"] = int(since)
                ref.set(d, merge=True)
            return jsonify(ok=True)
        if not request.environ.get("member_unconfirmed"):
            met_on.pop(uid, None)   # just confirmed: noted now, not tomorrow
            met(uid)
            return jsonify(ok=True)
        if (old.get("last") or 0) // 86400 != now // 86400:   # once a day
            d = {"email": request.environ.get("member_email", ""), "last": now, "unconfirmed": True}
            if since.isdigit() and 1_600_000_000 < int(since) <= now + 300:
                d["first"] = int(since)
            ref.set(d, merge=True)
        return jsonify(ok=True)

    @app.get("/market/me")
    def market_me():
        uid = member(None)
        met(uid)
        _hooks["settle"]()
        s = seller_of(uid)
        mine_l = []
        for x in listings().where("uid", "==", uid).stream():
            row = with_lot(x.id, x.to_dict(), mine(x.id, x.to_dict()))
            if row.get("status") == "auction":
                a = row.get("auction") or {}
                row["lot"] = a.get("id") if a.get("status") == "live" else None
            mine_l.append(row)
        mine_l.sort(key=lambda r: r.get("updated", 0), reverse=True)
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
                       questions=asked, sent=sent[:50], email=request.environ.get("member_email", ""))

    @app.post("/market/pdf")
    def market_pdf():
        """A catalogue of works, built like a collection's (collection.build_pdf) but with each work's price: {ids?, title?,
        owner?, cover?, prices?}. ids: any of the member's listings with photos, for an admin anyone's. No ids: every
        own work in auction or sold."""
        from collection import build_pdf, cover_style, _order
        uid = member(None)
        d = request.get_json(silent=True) or {}
        ids = d.get("ids")
        q = listings() if ids and _is_admin() else listings().where("uid", "==", uid)
        rows = [mine(x.id, x.to_dict()) for x in q.stream()]
        if isinstance(ids, list) and ids:
            rows = [r for r in rows if r["id"] in set(map(str, ids))]
        else:
            rows = [r for r in rows if r.get("status") in SHOWN]
        rows = [r for r in rows if r.get("photos")]
        if not rows:
            return jsonify(error="Katalogda gösterilecek, fotoğraflı bir eser yok."), 400
        prices = d.get("prices", True) is not False
        for r in rows:
            lot = (with_lot(r["id"], r, {}).get("auction") or {}) if prices else {}
            n = lot.get("cur") or (lot.get("start_price") if r.get("status") == "auction" else None)
            r["sale_price"] = " · ".join(x for x in ("Satıldı" if r.get("status") == "sold" else "",
                                                     f"{n:,} TL".replace(",", ".") if n else "") if x) if prices else ""
            r.pop("source", None)
        rows.sort(key=_order)
        s = seller_of(uid)
        meta = {"title": _txt(d.get("title"), 120) or "Eserler", "owner": _txt(d.get("owner"), 120) if "owner" in d else s.get("name", "")}

        def photo(lid, fid, side):
            from PIL import Image
            im = Image.open(io.BytesIO(bucket().blob(f"market/{lid}/{fid}.jpg").download_as_bytes())).convert("RGB")
            im.thumbnail((side, side))
            return im

        pdf = build_pdf(rows, meta, photo, False, None, d.get("cover", True) is not False, cover_style({"label": "Eserler"}))
        return Response(pdf, mimetype="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="eserler.pdf"', "Cache-Control": "no-store"})

    # ---------- the member's own details, asked for once at sign-up
    def shown_profile(uid):
        p = profile_of(db, uid)
        return {k: p.get(k, "") for k in ("name", "phone", "city", "address", "username")} if p else None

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
            "email": request.environ.get("member_email", "")}, merge=True)   # the username stays
        if seller_of(uid):   # a seller's record keeps the same contact details
            sellers().document(uid).update({"phone": phone, "city": city, "address": address})
        return jsonify(profile=shown_profile(uid))

    usernames = lambda: db().collection("market_usernames")   # username -> whose it is

    @app.post("/market/username")
    def market_username():
        from google.api_core.exceptions import AlreadyExists
        uid = member(None)
        name = _txt((request.get_json(silent=True) or {}).get("username"), 60).lower()
        if not UNAME.match(name):
            raise Bad("Kullanıcı adı 3–20 karakter olmalı; harf, rakam, nokta ve alt çizgi kullanabilirsiniz.")
        if UNAME_OURS.match(re.sub(r"[._]", "", name)) and not _is_admin():
            raise Bad("Bu kullanıcı adı alınamaz. Başka bir ad deneyin.")
        try:   # create() refuses a name that is there already, so two people can never get the same one
            usernames().document(name).create({"uid": uid, "at": int(time.time())})
        except AlreadyExists:
            if (usernames().document(name).get().to_dict() or {}).get("uid") != uid:
                raise Bad("Bu kullanıcı adı alınmış. Başka bir ad deneyin.")
        db().collection("market_members").document(uid).set({"username": name}, merge=True)
        for x in usernames().where("uid", "==", uid).stream():   # the one they had before is free again
            if x.id != name:
                x.reference.delete()
        return jsonify(profile=shown_profile(uid))

    # ---------- listings
    def new_seller(p, **k):
        # their own name is not put on the site: "shown" is what they choose to be called there, empty until they do
        return dict({"name": p.get("name", ""), "shown": "", "phone": p.get("phone", ""), "city": p.get("city", ""),
                     "address": p.get("address", ""), "about": "", "email": request.environ.get("member_email", ""),
                     "plan": "free", "applied": int(time.time())}, **k)

    def can_sell(uid):
        """The member's seller record, once an admin has approved them. An admin needs no approval as a seller."""
        s = seller_of(uid)
        if s.get("status") == "verified":
            return s
        if _is_admin():
            s = dict(new_seller(profile_of(db, uid)), **s)
            s["status"] = "verified"
            sellers().document(uid).set(s)
            return s
        raise Bad({"pending": "Satıcı başvurunuz inceleniyor. Onaylandığında eser gönderebilirsiniz.",
                   "suspended": "Satış isteği gönderemezsiniz. Ayrıntı için 16/22 ekibine yazın."}.get(
                       s.get("status"), "Eser satmak için önce satıcı olarak onaylanmanız gerekiyor. Satış sayfasından başvurun."))

    @app.post("/market/apply")
    def market_apply():
        """A member asks to become a seller; someone turned down may ask again."""
        uid = member(None)
        d = request.get_json(silent=True) or {}
        cur = seller_of(uid)
        if cur.get("status") in ("verified", "suspended"):
            raise Bad("Satıcı kaydınız zaten var.")
        name = _txt(d.get("name"), 120)
        if not name:
            raise Bad("Adınızı ya da galerinizin adını yazın.")
        p = profile_of(db, uid)
        if not p.get("phone"):
            raise Bad("Önce Ayarlar’da telefonunuzu ve adresinizi ekleyin.")
        sellers().document(uid).set(new_seller(p, status="pending", name=name, about=_txt(d.get("about"), 1000), note="",
                                               plan=cur.get("plan") or "free", shown=cur.get("shown", "")), merge=True)
        return jsonify(seller=seller_of(uid))

    @app.post("/market/listing")
    def market_save():
        uid = member(None)
        d = request.get_json(silent=True) or {}
        upd = {k: _txt(d.get(k), n) for k, n in TEXT.items() if k in d}
        if "extra" in d:
            upd["extra"] = _extra(d.get("extra"))
        if "catalog" in d:   # is the work in a catalogue or book: yes, no, or not said
            upd["catalog"] = d["catalog"] if d["catalog"] in ("yes", "no") else ""
        if ID.match(str(d.get("col") or "")):   # the work in the member's own Koleksiyonum it was made from; never public
            upd["col"] = d["col"]
        if "ask_price" in d:   # the opening price the seller wants; admins and the seller see it, buyers never
            upd["ask_price"] = _money(d.get("ask_price"))
        upd["updated"] = int(time.time())
        lid = d.get("id")
        if lid:
            ref, cur = editable(uid, lid)
            if cur.get("uid") != uid:
                upd.pop("col", None)
            if cur.get("uid") != uid or cur.get("status") in SHOWN:   # the seller's own word: nobody else changes it
                upd.pop("ask_price", None)
            if cur.get("status") in SHOWN + ("pending",) and not upd.get("artist", cur.get("artist")) and not upd.get("title", cur.get("title")):
                raise Bad("Sanatçıyı ya da eserin adını yazın.")
            if cur.get("uid") == uid and upd.get("seller_name", cur.get("seller_name")) != cur.get("seller_name"):
                sellers().document(uid).set({"shown": upd["seller_name"]}, merge=True)   # the next work starts with it
            ref.update(upd)
            cur.update(upd)
            changed(lid, cur)
            return jsonify(item=mine(lid, cur))
        s = can_sell(uid)
        lid = secrets.token_hex(8)
        doc = dict({"seller_name": s.get("shown", s.get("name", ""))}, **upd)
        doc.update(uid=uid, status="draft", photos=[], created=int(time.time()))
        listings().document(lid).set(doc)
        return jsonify(item=mine(lid, doc))

    @app.post("/market/listing/<lid>/photo")
    def market_photo(lid):
        uid = member(None)
        ref, cur = editable(uid, lid)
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
        changed(lid, cur)
        return jsonify(item=mine(lid, cur))

    @app.delete("/market/listing/<lid>/photo/<fid>")
    def market_unphoto(lid, fid):
        uid = member(None)
        ref, cur = editable(uid, lid)
        left = [p for p in cur.get("photos", []) if p["id"] != fid]
        if len(left) == len(cur.get("photos", [])):
            raise Gone
        if not left and cur.get("status") in SHOWN + ("pending",):
            raise Bad("Eserin en az bir fotoğrafı olmalı. Önce yenisini ekleyin.")
        cur["photos"] = left
        ref.update({"photos": left})
        changed(lid, cur)
        for n in (f"{fid}.jpg", f"{fid}.t.jpg"):
            b = bucket().blob(f"market/{lid}/{n}")
            if b.exists():
                b.delete()
        return jsonify(item=mine(lid, cur))

    # ---------- videos: sent in pieces of VID_PART, joined in the bucket when the last one arrives
    def vparts(lid, vid):
        return [b for b in bucket().list_blobs(prefix=f"market/{lid}/v/{vid}.")]

    @app.post("/market/listing/<lid>/video")
    def market_video(lid):
        """?part=<n>&of=<how many>[&vid=<id from the first answer>], body: that piece of the file."""
        uid = member(None)
        ref, cur = editable(uid, lid)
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
        changed(lid, cur)
        if _hooks.get("video"):
            _hooks["video"](lid, vid)   # the copy for Instagram is made in the background
        return jsonify(vid=vid, item=mine(lid, cur))

    def drop_video(lid, vid):
        for b in [bucket().blob(p) for p in (f"market/{lid}/{vid}.video", video_ig.path(lid, vid), video_ig.busy_path(lid, vid))] + vparts(lid, vid):
            if b.exists():
                b.delete()

    @app.delete("/market/listing/<lid>/video/<vid>")
    def market_unvideo(lid, vid):
        uid = member(None)
        ref, cur = editable(uid, lid)
        if not VID.match(vid):
            raise Gone
        cur["videos"] = [v for v in cur.get("videos", []) if v["id"] != vid]
        ref.update({"videos": cur["videos"]})
        changed(lid, cur)
        drop_video(lid, vid)
        return jsonify(item=mine(lid, cur))

    @app.get("/market/vid/<lid>/<vid>")
    def market_vid(lid, vid):
        """A video, in the pieces the player asks for (Range): phones will not play one that cannot be asked for in pieces.
        ?ig=1: the copy for Instagram (video_ig.py) when there is one."""
        _, d = listing(lid)
        v = next((v for v in d.get("videos", []) if v["id"] == vid), None)
        if not v:
            raise Gone
        if not open_file(lid, d, "videos", vid):
            uid, adm = who()
            if d.get("uid") != uid and not adm:
                raise Gone
        blob = bucket().get_blob(video_ig.path(lid, vid)) if request.args.get("ig") else None
        kind = "video/mp4" if blob else v["type"]
        blob = blob or bucket().get_blob(f"market/{lid}/{vid}.video")
        if not blob:
            raise Gone
        size, step = blob.size, 4 * 1024 * 1024
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            a = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2)))
            b = min(int(m.group(2)) if m.group(1) and m.group(2) else size - 1, size - 1, a + step - 1)
            if a >= size:
                return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
            r = Response(blob.download_as_bytes(start=a, end=b), status=206, mimetype=kind)
            r.headers["Content-Range"] = f"bytes {a}-{b}/{size}"
        else:
            r = Response((blob.download_as_bytes(start=a, end=min(a + step, size) - 1) for a in range(0, size, step)), mimetype=kind)
            if size < 30 * 1024 * 1024:   # Cloud Run refuses a longer answer that names its length; without it, it is streamed
                r.headers["Content-Length"] = str(size)
        r.headers["Accept-Ranges"] = "bytes"
        return r

    @app.post("/market/listing/<lid>/status")
    def market_status(lid):
        """The seller sends their work for approval, or takes the request back. Admins' own works wait too."""
        uid = member(None)
        s = can_sell(uid)
        ref, cur = own_listing(uid, lid)
        want = (request.get_json(silent=True) or {}).get("status")
        now = int(time.time())
        if want == "pending":
            if cur.get("status") == "pending":
                return jsonify(item=mine(lid, cur))
            not_in_auction(cur)
            if cur.get("status") == "sold":
                raise Bad("Bu eser satılmış.")
            if not cur.get("photos"):
                raise Bad("Onaya göndermeden önce en az bir fotoğraf ekleyin.")
            if not cur.get("videos"):
                raise Bad("Eserin ve imzanın yakın çekim videosunu ekleyin.")
            if not cur.get("artist") and not cur.get("title"):
                raise Bad("Sanatçıyı ya da eserin adını yazın.")
            if not cur.get("ask_price") and not _is_admin():
                raise Bad("İstediğiniz başlangıç fiyatını yazın.")
            limit = PLANS.get(s.get("plan") or "free", PLANS["free"])["listings"]
            busy = sum(1 for x in listings().where("uid", "==", uid).stream()
                       if x.id != lid and x.to_dict().get("status") in ("pending", "auction"))
            if busy >= limit and not _is_admin():
                raise Bad(f"Aynı anda en fazla {limit} eseriniz onayda ya da açık artırmada olabilir.")
            upd = {"status": "pending", "asked": now, "note": "", "offer": None, "unsold": None, "updated": now}
        elif want == "draft":
            if cur.get("status") != "pending":
                raise Bad("Bu eser onay beklemiyor.")
            upd = {"status": "draft", "offer": None, "updated": now}
        else:
            raise Bad("Geçersiz durum.")
        ref.update(upd)
        cur.update(upd)
        return jsonify(item=mine(lid, cur))

    @app.post("/market/listing/<lid>/offer")
    def market_offer(lid):
        """The seller answers the opening price an admin offered. Accepted: the lot opens now, closing at the hour the admin chose
        (days later if they answered late, so that it is open for a day at least). Declined: the work goes back to the admins."""
        uid = member(None)
        can_sell(uid)
        ref, cur = own_listing(uid, lid)
        d, o, now = request.get_json(silent=True) or {}, cur.get("offer") or {}, int(time.time())
        if cur.get("status") != "pending" or not o or o.get("declined"):
            raise Bad("Bu eser için bekleyen bir fiyat önerisi yok.")
        if _money(d.get("price")) != o["price"]:   # changed while they were reading
            raise Bad("Fiyat önerisi değişti. Sayfayı yenileyip yeni fiyata bakın.")
        if d.get("accept") is True:
            ends, least = o["ends"], min(o["ends"] - o["at"], 86400)
            while ends - now < least:
                ends += 86400
            lot = _hooks["open_lot"](lid, cur, o["by"], o["price"], ends)
            ref.update({"published": now, "note": "", "offer": None})
            _, cur = listing(lid)
            return jsonify(item=mine(lid, cur), lot=lot)
        ref.update({"offer": dict(o, declined=now), "updated": now})
        return jsonify(item=mine(lid, dict(cur, offer=dict(o, declined=now))))

    @app.delete("/market/listing/<lid>")
    def market_delete(lid):
        uid = member(None)
        adm = _is_admin()
        ref, cur = listing(lid) if adm else own_listing(uid, lid)
        if not adm:   # an auction that has started is binding: its seller neither closes nor deletes it
            not_in_auction(cur)
            if cur.get("status") == "sold":
                raise Bad("Açık artırmada satılan eser silinemez.")
        elif cur.get("status") in SHOWN:   # its auction goes first, so that no pey can reach a work that is gone; the peys stay on record
            _hooks["cancel_lots"](lid, uid)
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

    # ---------- admins
    @app.get("/market/admin")
    def market_admin():
        member("admin")
        rows = [dict(x.to_dict(), uid=x.id) for x in sellers().stream()]
        rows.sort(key=lambda r: (r.get("status") != "pending", -(r.get("applied") or 0)))
        return jsonify(sellers=rows, plans=PLANS)

    @app.get("/market/admin/members")
    def market_admin_members():
        """Everyone with an account, newest first: what they filled in, whether they sell, and when they were here. An account that has
        not been back since market_seen began is known by its favourites or its forms alone, and may have no e-mail here."""
        member("admin")
        rows = {}
        for name in ("users", "auction_bidders", "market_sellers", "market_members", "market_seen"):   # the later one's word counts
            for x in db().collection(name).stream():
                d, r = x.to_dict(), rows.setdefault(x.id, {"uid": x.id, "last": 0})
                r.update({k: d[k] for k in ("name", "username", "email", "phone", "city", "address", "first", "admin") if d.get(k)})
                r["last"] = max(r["last"], int(d.get("last") or 0), int((d.get("at") or 0) / 1000) if name == "users" else 0)
                if name == "market_seen":
                    r["unconfirmed"] = d.get("unconfirmed") is True
                if name == "market_sellers":
                    r["seller"] = d.get("status") or ""
        out = sorted(rows.values(), key=lambda r: (r.get("first") or 0, r["last"]), reverse=True)
        return jsonify(members=out)

    @app.get("/market/admin/listings")
    def market_admin_listings():
        """Every seller's works, newest change first, each with the lot it is or was last in."""
        member("admin")
        _hooks["settle"]()
        cur = {}
        for x in db().collection("auction_lots").stream():
            d = x.to_dict()
            if d.get("status") == "cancelled":
                continue
            row = dict({k: d.get(k) for k in ("no", "ends", "status", "n", "cur", "start_price")}, id=x.id)
            old = cur.get(d.get("listing"))
            if not old or (row["status"] == "live", row["ends"] or 0) > (old["status"] == "live", old["ends"] or 0):
                cur[d.get("listing")] = row
        people = {x.id: x.to_dict() for x in sellers().stream()}
        names = {k: v.get("name", "") for k, v in people.items()}
        rows = []
        for x in listings().stream():
            d = x.to_dict()
            rows.append(dict(public(x.id, d), uid=d.get("uid"), by=names.get(d.get("uid"), ""), updated=d.get("updated") or d.get("created") or 0,
                             asked=d.get("asked") or 0, note=d.get("note", ""),
                             lot=cur.get(x.id) if d.get("status") in SHOWN else None))
        rows.sort(key=lambda r: r["updated"], reverse=True)
        return jsonify(items=rows, applied=[{"uid": k, "name": v.get("name", ""), "at": v.get("applied") or 0}
                                            for k, v in people.items() if v.get("status") == "pending"])

    def waiting(lid):
        ref, cur = listing(lid)
        if cur.get("status") != "pending":
            raise Bad("Bu eser onay beklemiyor.")
        return ref, cur

    @app.post("/market/admin/approve/<lid>")
    def market_admin_approve(lid):
        """An admin approves a waiting work with an opening price and a closing time: its lot opens at once, unless the price is
        below what its seller wants (or the seller wrote none): then it is sent to them, and opens when they accept.
        No Instagram post is made here; a post the listing already has is kept on the lot."""
        uid = member("admin")
        ref, cur = waiting(lid)
        if seller_of(cur.get("uid")).get("status") != "verified":
            raise Bad("Önce bu eserin satıcısını onaylayın.")
        d = request.get_json(silent=True) or {}
        price, now = _money(d.get("start_price")), int(time.time())
        if needs_word(cur, uid, price):
            try:
                ends = int(d.get("ends"))
            except (TypeError, ValueError):
                raise Bad("Tarih ve saat okunamadı.")
            if not price:
                raise Bad("Açılış fiyatını yazın.")
            if not now < ends <= now + 60 * 86400:
                raise Bad("Kapanış saati geçmiş olamaz ve en fazla 60 gün sonra olabilir.")
            offer = {"price": price, "ends": ends, "at": now, "by": uid}
            ref.update({"offer": offer, "updated": now})
            return jsonify(item=dict(public(lid, dict(cur, offer=offer)), uid=cur.get("uid")), sent=True)
        lot = _hooks["open_lot"](lid, cur, uid, price, d.get("ends"))
        ref.update({"published": now, "note": "", "offer": None})
        _, cur = listing(lid)
        return jsonify(item=dict(public(lid, cur), uid=cur.get("uid"), lot=lot), lot=lot)

    @app.post("/market/admin/return/<lid>")
    def market_admin_return(lid):
        member("admin")
        ref, _ = waiting(lid)
        note = _txt((request.get_json(silent=True) or {}).get("note"), 500)
        ref.update({"status": "draft", "note": note or "Eser onaylanmadı.", "offer": None, "updated": int(time.time())})
        return jsonify(ok=True)

    @app.post("/market/admin/deal/<lid>")
    def market_admin_deal(lid):
        member("admin")
        ref, cur = listing(lid)
        if cur.get("status") in SHOWN:
            raise Bad("Açık artırma başladıktan sonra etiket değiştirilemez.")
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
        cur = ref.get()
        if not cur.exists:
            raise Gone
        was = cur.to_dict() or {}
        upd = {"decided": int(time.time()), "decided_by": request.environ.get("member_email", "")}
        if d.get("status") in SELLER_STATES:
            upd["status"] = d["status"]
        if d.get("plan") in PLANS:
            upd["plan"] = d["plan"]
        if "note" in d:
            upd["note"] = _txt(d.get("note"), 500)
        ref.update(upd)
        if upd.get("status") in ("rejected", "suspended"):   # their waiting works leave the queue
            for x in listings().where("uid", "==", uid).stream():
                if x.to_dict().get("status") in ("active", "reserved", "pending"):
                    x.reference.update({"status": "withdrawn", "updated": int(time.time())})
        if upd.get("status") == "verified" and was.get("status") != "verified":
            # best-effort: no SMTP / send failure must not undo the approval
            try:
                p = profile_of(db, uid)
                to = (was.get("email") or p.get("email") or "").strip()
                mailer.seller_approved(to, was.get("name") or p.get("name") or "")
            except Exception as e:
                print("seller approval mail not sent:", str(e)[:200], flush=True)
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
        if cur.get("status") != "auction":
            raise Bad("Bu eser şu an açık artırmada değil.")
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
        for name in ("market_members", "market_seen"):
            db().collection(name).document(uid).delete()
        for x in usernames().where("uid", "==", uid).stream():
            x.reference.delete()
        met_on.pop(uid, None)
        return jsonify(ok=True)
