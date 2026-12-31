"""Müzayede: works the site itself puts up for bidding, reached from Instagram (the light page l/index.html).

A PILOT: no money moves through the site, and the winner and the seller finish the sale themselves. The flow:

  1. A work sent for approval (market.py → status pending) becomes a live lot when an admin approves it with an opening
     price and a closing time: next lot number, starts now. Admins can also open it by hand from /l/?yonetim with full
     fields (commission, books, Instagram share). Approving on the site never posts to Instagram; if the listing
     already has a post, that permalink is copied onto the lot so pey comments can find it.
  2. Anyone can open the lot. To give a pey a visitor signs in and, the first time, gives their name and mobile number
     and accepts the rules. They are shown to others only as "Katılımcı 3" (a number per lot).
  3. The rules are auction_rules.py: every pey is an upper limit, the smallest step depends on the price, a pey in the
     last three minutes moves the closing time. The pey is decided inside one database transaction, so two people
     pressing at the same moment are put in order by the server, never by their phones.
  4. When the leader changes, the one who lost the lead gets an e-mail (mailer.py, when a mail account is set); the
     page says "Peyiniz geçildi" either way. At closing the winner and ADMIN_MAIL are told.
  5. Nobody decides the sale: with a pey the work is sold to the highest one; without, it is unsold and its listing goes back to
     its seller, its sale details cleared. The admin sees who won, with name, phone and e-mail.

Reading is cheap on purpose: what everyone sees of a lot is kept as a file in the bucket (kept.py), worked out again
only after a pey or every 30 seconds, and each instance remembers it for 2 seconds. A page that asks every few
seconds therefore costs no database reads.

  GET    /auction                         public: open lots and the ones that closed in the last two weeks
  GET    /auction/l/<id>                  public: one lot (price, last peys, closing time, details)
  GET    /auction/l/<id>/me               the signed-in visitor's own place in it (number, limit, leading or not)
  POST   /auction/l/<id>/bid              {amount, kind: single | max, name?, phone?, accept?}
  GET    /auction/admin                   admins: every lot
  GET    /auction/admin/lot/<id>          admins: one lot with every pey and the bidders' contact details
  POST   /auction/admin/lot               admins: open a lot {listing, no, start_price, starts, ends, …} or change one {id, …}
  POST   /auction/admin/lot/<id>/status   admins: {status: cancelled | sold | unsold}
  GET    /auction/mine                    the signed-in visitor's own page: works they follow and every lot they gave a pey in
  POST   /auction/follow/<listing>        {on: true | false}: follow a work (the heart), or stop
  POST   /auction/remind                  a timed job: the "closes within the hour" e-mail to a lot's followers, once a lot.
                                          Open to anyone on purpose: it takes nothing and can only send what is due, once.
  DELETE /market/me (account deletion) also removes the person's bidder record; refused while they lead an open lot.

withdraw_listing(listing_id): a work nobody gave a pey for leaves its auction (market.py, the seller or an admin);
with a pey nobody can delete the work or cancel its auction, admins neither, until an admin decides the sale.
open_from_listing(listing_id, listing_dict, by_uid, start_price, ends) — used by market.py when an admin
approves a work. No Instagram publish. sync_from_listing(listing_id, listing_dict): an open lot takes a change to its work.
"""
import os, re, secrets, time

from flask import jsonify, request

import auction_rules as rules
import mailer, market
from kept import Kept
from market import Bad, Gone, _money, _txt, needs_word, phone_tr, profile_of
from tech_names import full as full_tech

LOT = re.compile(r"^[0-9a-f]{6}$")
WORK = re.compile(r"^[0-9a-f]{16}$")
REMIND = 3600   # followers are told this many seconds before a lot closes
MAX_FOLLOWS = 300
SITE = "https://1622art.com"
ART = ("artist", "title", "year", "technique", "size", "signature", "edition", "condition", "description", "seller_name", "catalog")
SHOWN = ("no", "starts", "ends", "start_price", "cur", "n", "ext", "commission", "ig_url", "books", "past", "art",
         "listing", "photos", "videos", "extra", "status", "closed", "ig_status", "ig_post")
RULES = 2   # the version of the rules a bidder accepted; 2: %20 KDV is added to the winning pey. Bidders accept a new version with their next pey
_hooks = {"on_lot_open": None, "on_pey": None}
# Filled by register(): market.py calls this when a seller starts an auction.
open_from_listing = None
withdraw_listing = None
sync_from_listing = None
lot_list = None   # filled by register(): the kept list of lots, for the current pey on the selling page (market.py)


def _when(v):
    try:
        t = int(v)
    except (TypeError, ValueError):
        raise Bad("Tarih ve saat okunamadı.")
    if not 1_600_000_000 < t < 4_000_000_000:
        raise Bad("Tarih ve saat okunamadı.")
    return t


def _pct(v):
    if v in (None, ""):
        return None
    try:
        p = round(float(str(v).replace(",", ".")), 2)
    except ValueError:
        raise Bad("Komisyon oranı okunamadı.")
    if not 0 <= p <= 50:
        raise Bad("Komisyon oranı 0 ile 50 arasında olmalı.")
    return p


def _ig(v):
    v = _txt(v, 300)
    if v and not re.match(r"^https://(www\.)?instagram\.com/[\w./?=&%-]+$", v):
        raise Bad("Instagram bağlantısı https://www.instagram.com/ ile başlamalı.")
    return v


def _books(v):
    out = []
    for b in (v or [])[:6]:
        if not isinstance(b, dict) or not re.fullmatch(r"[a-z0-9-]{3,60}", str(b.get("id") or "")):
            continue
        c = str(b.get("c") or "")
        try:
            p = max(0, min(5000, int(b.get("p") or 0)))
        except (TypeError, ValueError):
            p = 0
        out.append({"id": b["id"], "t": _txt(b.get("t"), 200), "pub": _txt(b.get("pub"), 120), "y": _txt(b.get("y"), 12),
                    "c": c if re.fullmatch(r"[0-9a-f]{16}", c) else "", "p": p})
    return out


def _past(v):
    out = []
    for r in (v or [])[:4]:
        if not isinstance(r, dict):
            continue
        img = _txt(r.get("img"), 500)
        out.append({"t": _txt(r.get("t"), 160), "s": _txt(r.get("s"), 160), "price": _money(r.get("price")),
                    "date": _txt(r.get("date"), 20), "img": img if img.startswith("https://") else ""})
    return [r for r in out if r["price"] and (r["t"] or r["s"])]


def register(app, member, db, bucket, transactional=None, hooks=None):
    if transactional is None:
        from google.cloud import firestore
        transactional = firestore.transactional
    if hooks:
        _hooks.update({k: hooks[k] for k in _hooks if k in hooks})

    lots = lambda: db().collection("auction_lots")
    bids = lambda: db().collection("auction_bids")
    bidders = lambda: db().collection("auction_bidders")
    listings = lambda: db().collection("market_listings")
    follows = lambda: db().collection("auction_follows")
    kept, mem = {}, {}

    def ref_of(lid):
        if not LOT.match(lid or ""):
            raise Gone
        return lots().document(lid)

    def _ig_link(*vals):
        for u in vals:
            if isinstance(u, str):
                s = u.strip()
                if re.match(r"^https://(www\.)?instagram\.com/", s, re.I):
                    return s
        return ""

    def public(lid, d):
        """What everyone may see of a lot: no uid, no upper limit."""
        out = {k: d.get(k) for k in SHOWN}
        if (out.get("art") or {}).get("technique"):   # TUYB is written out
            out["art"] = dict(out["art"], technique=full_tech(out["art"]["technique"]))
        if out.get("ig_post") in (None, "", "-"):
            out["ig_post"] = ""
        if out.get("ig_url") in (None, "", "-"):
            out["ig_url"] = ""
        out.update(id=lid, next=rules.floor(d), step=rules.step(d.get("cur") or d["start_price"]),
                   leader=(d.get("paddles") or {}).get(d.get("leader") or ""), bids=d.get("recent") or [])
        return out

    def mine(d, uid, profile=None):
        lead = d.get("leader") == uid
        return {"paddle": (d.get("paddles") or {}).get(uid), "leading": lead, "max": d.get("leader_max") if lead else None,
                "profile": bool(profile), "owner": d.get("owner") == uid}

    # ---------- what everyone sees, kept in the bucket
    def build(lid):
        snap = ref_of(lid).get()
        if not snap.exists:
            return None
        d = snap.to_dict()
        if over(d):
            d = close(lid)
        return public(lid, d)

    def state(lid):
        if not LOT.match(lid or ""):
            raise Gone
        at, v = mem.get(lid, (0, None))
        if time.time() - at > 2:
            if lid not in kept:
                kept[lid] = Kept(bucket, f"state/auction/{lid}.json", lambda: build(lid), ttl=30)
            v = kept[lid].read()
            if v and over(v):   # closing time has come: worked out again, which closes it
                kept[lid].old()
                v = kept[lid].read()
            mem[lid] = (time.time(), v)
        if not v:
            raise Gone
        return v

    def build_list():
        since, rows = time.time() - 14 * 86400, []
        for s in lots().stream():
            d = s.to_dict()
            if d.get("status") == "live" or (d.get("status") in ("ended", "sold", "unsold") and (d.get("closed") or 0) > since):
                rows.append({k: v for k, v in public(s.id, d).items() if k not in ("bids", "books", "past")})
        rows.sort(key=lambda r: (r["status"] != "live", r["ends"] if r["status"] == "live" else -r["ends"]))
        return rows

    LIST = Kept(bucket, "state/auction.json", build_list, ttl=60)
    global lot_list
    lot_list = LIST.read

    def changed(lid):
        mem.pop(lid, None)
        if lid in kept:
            kept[lid].old()
        else:
            kept[lid] = Kept(bucket, f"state/auction/{lid}.json", lambda: build(lid), ttl=30)
            kept[lid].old()
        LIST.old()

    def name_of(d):
        a = d.get("art") or {}
        return " · ".join(x for x in (a.get("artist"), a.get("title")) if x) or "Eser"

    def over(d):
        return d.get("status") == "ended" or d.get("status") == "live" and time.time() >= d["ends"]

    def settle():
        """Every lot whose time has passed is closed now, whoever is looking."""
        for st in ("live", "ended"):
            for s in lots().where("status", "==", st).stream():
                if over(s.to_dict()):
                    close(s.id)
                    changed(s.id)

    def close(lid):
        """Closing time has passed: the lot ends, once, and its work with it. With a pey it is sold to the highest one; without, it goes
        back to its seller as a draft with no price, and "unsold" says when. The winner, the seller and the admins are told.
        ("ended" is a lot closed before the service decided this itself.)"""
        ref = ref_of(lid)

        def run(tx):
            d = ref.get(transaction=tx).to_dict()
            if not over(d):
                return d, False
            lref = listings().document(d.get("listing") or "-")
            l, now = lref.get(transaction=tx).to_dict(), int(time.time())
            ch = {"status": "sold" if d.get("leader") else "unsold", "closed": int(d["ends"])}
            tx.update(ref, ch)
            if l and l.get("status") == "auction":
                tx.update(lref, {"status": "sold", "updated": now} if d.get("leader") else
                          {"status": "draft", "unsold": int(d["ends"]), "ask_price": None, "offer": None, "deal": False, "note": "", "updated": now})
            d.update(ch)
            return d, True

        d, did = transactional(run)(db().transaction())
        if did:
            LIST.old()
            market.list_old()
            link, what = f"{SITE}/l/?{lid}", name_of(d)
            if d.get("leader"):
                pay = (f"Alıcı komisyonu ve %{rules.KDV} KDV ayrıca eklenir. " if d.get("commission")
                       else f"%{rules.KDV} KDV ile toplam: {rules.tl(rules.with_kdv(d['cur']))}. ")
                w = bidders().document(d["leader"]).get().to_dict() or {}
                mailer.send(w.get("email"), f"Müzayedeyi kazandınız: {what}", "Müzayedeyi kazandınız",
                            f"{what} (Lot {d.get('no')}) için en yüksek pey sizin: {rules.tl(d['cur'])}. {pay}"
                            "Ödeme ve teslimat için sizinle iletişime geçeceğiz.", "Eser sayfasını aç", link)
            s = db().collection("market_sellers").document(d.get("owner") or "-").get().to_dict() or {}
            mailer.send(s.get("email"), f"{'Eseriniz satıldı' if d.get('leader') else 'Eseriniz satılmadı'}: {what}",
                        "Eseriniz satıldı" if d.get("leader") else "Eseriniz satılmadı",
                        f"{what}: " + (f"açık artırma {rules.tl(d['cur'])} ile kapandı. Ödeme ve teslimat için sizinle iletişime geçeceğiz."
                                       if d.get("leader") else "pey gelmedi. Eser koleksiyonunuza döndü; dilediğinizde yeniden satışa gönderebilirsiniz."),
                        "Satışlarımı aç", f"{SITE}/#satislarim")
            mailer.send((os.environ.get("ADMIN_MAIL") or "").strip(), f"Lot {d.get('no')} kapandı: {what}", "Lot kapandı",
                        f"{what}: " + (f"{rules.tl(d['cur'])}, {d.get('n')} pey." if d.get("leader") else "pey gelmedi."),
                        "Yönetimi aç", f"{SITE}/l/?yonetim")
        return d

    # ---------- public
    @app.get("/auction")
    def auction_list():
        return jsonify(items=LIST.read(), now=int(time.time()))

    @app.get("/auction/l/<lid>")
    def auction_one(lid):
        return jsonify(lot=state(lid), now=int(time.time()))

    @app.get("/auction/l/<lid>/me")
    def auction_me(lid):
        uid = member(None)
        snap = ref_of(lid).get()
        if not snap.exists:
            raise Gone
        d = snap.to_dict()
        if d.get("status") == "live" and time.time() >= d["ends"]:
            d = close(lid)
        p = bidders().document(uid).get().to_dict()
        known = p or profile_of(db, uid)   # to fill in the first pey's form
        return jsonify(me=mine(d, uid, p and p.get("rules") == RULES), lot=public(lid, d), now=int(time.time()),
                       name=known.get("name", ""), phone=known.get("phone", ""),
                       follow=bool(d.get("listing")) and follows().document(f"{d['listing']}-{uid}").get().exists,
                       admin=bool(request.environ.get("member_admin")))

    def profile(uid, d):
        """The bidder's record; made on their first pey from the name and phone they give with it."""
        ref = bidders().document(uid)
        p = ref.get().to_dict()
        if p and p.get("rules") == RULES:
            return p
        known = profile_of(db, uid) or p or {}   # given at sign-up, or with a pey under older rules
        name = _txt(d.get("name"), 120) or known.get("name", "")
        phone = phone_tr(d.get("phone") or known.get("phone"))
        if len(name.split()) < 2:
            raise Bad("Adınızı ve soyadınızı yazın.")
        if not phone:
            raise Bad("Cep telefonu numaranızı 05XX XXX XX XX biçiminde yazın.")
        if d.get("accept") is not True:
            raise Bad("Pey vermek için müzayede kurallarını kabul edin.")
        email = request.environ.get("member_email", "")
        if not email:
            raise Bad("Hesabınızda doğrulanmış bir e-posta adresi yok.")
        p = {"name": name, "phone": phone, "email": email, "rules": RULES, "at": int(time.time()),
             # what has been checked: only the sign-in e-mail. The phone is as typed until SMS sign-in is switched on.
             "checks": {"email": True, "phone_sms": False}}
        ref.set(p)
        return p

    @app.post("/auction/l/<lid>/bid")
    def auction_bid(lid):
        uid = member(None)
        d = request.get_json(silent=True) or {}
        amount, kind = _money(d.get("amount")), d.get("kind")
        if not amount:
            raise Bad("Pey tutarını seçin.")
        ref = ref_of(lid)
        prof = profile(uid, d)
        now = int(time.time())

        def run(tx):
            snap = ref.get(transaction=tx)
            if not snap.exists:
                raise Gone
            lot = snap.to_dict()
            if lot.get("owner") == uid:
                raise Bad("Kendi eserinize pey veremezsiniz.")
            try:
                ch, rows, outcome, lost = rules.place(lot, uid, amount, kind, now)
            except rules.Refused as e:
                raise Bad(str(e))
            paddles, recent, n = dict(lot.get("paddles") or {}), list(lot.get("recent") or []), lot.get("n") or 0
            paddles.setdefault(uid, len(paddles) + 1)
            for i, (who, amt, auto) in enumerate(rows):
                recent.insert(0, {"p": paddles[who], "amt": amt, "at": now, "auto": auto})
                tx.set(bids().document(f"{lid}-{n + i + 1:05d}"), {"lot": lid, "uid": who, "amount": amt, "auto": auto, "at": now})
            if not rows:   # the leader raised their own limit: kept in the record, shown to nobody
                tx.set(bids().document(f"{lid}-{n:05d}-{secrets.token_hex(3)}"),
                       {"lot": lid, "uid": uid, "amount": amount, "auto": False, "at": now, "limit": True})
            ch.update(paddles=paddles, recent=recent[:100], updated=now)
            tx.update(ref, ch)
            lot.update(ch)
            return lot, outcome, lost

        lot, outcome, lost = transactional(run)(db().transaction())
        changed(lid)
        if lost:
            w = bidders().document(lost).get().to_dict() or {}
            mailer.send(w.get("email"), f"Peyiniz geçildi: {name_of(lot)}", "Peyiniz geçildi",
                        f"{name_of(lot)} (Lot {lot.get('no')}) için güncel pey {rules.tl(lot['cur'])}. "
                        "Müzayede kapanmadan yeni bir pey verebilirsiniz.", "Yeni pey ver", f"{SITE}/l/?{lid}")
        # Instagram: a new visible pey → comment under the lot's post (no automatic story)
        if outcome != "raised" and lot.get("cur") and _hooks.get("on_pey"):
            try:
                _hooks["on_pey"](lid)
            except Exception as e:
                print("ig on_pey:", lid, str(e)[:200], flush=True)
        return jsonify(lot=public(lid, lot), me=mine(lot, uid, prof), result=outcome, now=now)

    # ---------- a member's own page: what they follow, where their peys stand
    @app.get("/auction/mine")
    def auction_mine():
        uid = member(None)
        settle()
        top = {}
        for s in bids().where("uid", "==", uid).stream():
            b = s.to_dict()
            top[b["lot"]] = max(top.get(b["lot"], 0), 0 if b.get("limit") else b.get("amount") or 0)
        rows = []
        for lid, amt in top.items():
            snap = ref_of(lid).get()
            if not snap.exists:
                continue
            d = snap.to_dict()
            work = listings().document(d.get("listing") or "-").get().to_dict() or {}
            lead, st = d.get("leader") == uid, d.get("status")
            if st == "live":
                state_ = "lead" if lead else "passed"
            elif st in ("ended", "sold"):
                state_ = "won" if lead else "lost"
            else:   # cancelled, or closed without a sale
                state_ = "off"
            a = d.get("art") or {}
            rows.append({"id": lid, "listing": d.get("listing") or "", "no": d.get("no"), "artist": a.get("artist", ""),
                         "title": a.get("title", ""), "photo": ((d.get("photos") or [{}])[0] or {}).get("id", "") if work.get("status") in market.SHOWN else "",
                         "status": st, "ends": d.get("ends"), "cur": d.get("cur"), "mine": amt, "state": state_,
                         "max": d.get("leader_max") if lead else None})   # their own upper limit, told to them alone
        rows.sort(key=lambda r: (r["status"] != "live", r["ends"] if r["status"] == "live" else -(r["ends"] or 0)))
        return jsonify(peys=rows, follows=[s.to_dict()["listing"] for s in follows().where("uid", "==", uid).stream()],
                       mail=mailer.ready(), now=int(time.time()))

    @app.post("/auction/follow/<work>")
    def auction_follow(work):
        uid = member(None)
        if not WORK.match(work or ""):
            raise Gone
        ref, on = follows().document(f"{work}-{uid}"), (request.get_json(silent=True) or {}).get("on") is True
        if not on:
            ref.delete()
            return jsonify(on=False, mail=mailer.ready())
        snap = listings().document(work).get()
        if not snap.exists or snap.to_dict().get("status") not in ("auction", "sold"):
            raise Gone
        if len(list(follows().where("uid", "==", uid).stream())) >= MAX_FOLLOWS:
            raise Bad(f"En fazla {MAX_FOLLOWS} eser takip edebilirsiniz.")
        ref.set({"uid": uid, "listing": work, "email": request.environ.get("member_email", ""), "at": int(time.time())})
        return jsonify(on=True, mail=mailer.ready())

    @app.post("/auction/remind")
    def auction_remind():
        now, sent = time.time(), 0
        for r in LIST.read():
            if r.get("status") == "live" and now >= r["ends"]:   # nobody was looking when it closed: the winner is told now
                state(r["id"])
                continue
            if r.get("status") != "live" or r["ends"] - now > REMIND or not mailer.ready():
                continue
            ref = ref_of(r["id"])

            def run(tx):   # one call only, however many arrive together
                d = ref.get(transaction=tx).to_dict()
                if d.get("status") != "live" or d.get("reminded") or not 0 < d["ends"] - time.time() <= REMIND:
                    return None
                tx.update(ref, {"reminded": int(time.time())})
                return d

            d = transactional(run)(db().transaction())
            if not d or not d.get("listing"):
                continue
            for s in follows().where("listing", "==", d["listing"]).stream():
                f = s.to_dict()
                sent += mailer.send(f.get("email"), f"Birazdan kapanıyor: {name_of(d)}", "Takip ettiğiniz eser birazdan kapanıyor",
                                    f"{name_of(d)} (Lot {d.get('no')}) bir saat içinde kapanıyor. Güncel fiyat: "
                                    f"{rules.tl(d.get('cur') or d['start_price'])}.", "Eseri aç", f"{SITE}/l/?{r['id']}")
        return jsonify(sent=sent)

    # ---------- admins
    @app.get("/auction/admin")
    def auction_admin():
        member("admin")
        settle()
        rows, listing_ig = [], {}
        for s in lots().stream():
            d = s.to_dict()
            row = dict(public(s.id, d), bidders=len(d.get("paddles") or {}))
            # Earlier Satış shares saved the permalink on market_listings only; surface it on the lot for Bağlantı ekle.
            if not _ig_link(row.get("ig_post"), row.get("ig_url")):
                lst = d.get("listing") or ""
                if lst and lst not in listing_ig:
                    snap = listings().document(lst).get()
                    ld = snap.to_dict() if snap.exists else {}
                    listing_ig[lst] = _ig_link(ld.get("ig_post"), ld.get("ig_url"))
                if listing_ig.get(lst):
                    row["ig_post"] = listing_ig[lst]
            rows.append(row)
        rows.sort(key=lambda r: -(r.get("ends") or 0))
        return jsonify(lots=rows, mail=mailer.ready(), now=int(time.time()))

    @app.get("/auction/admin/lot/<lid>")
    def auction_admin_one(lid):
        member("admin")
        snap = ref_of(lid).get()
        if not snap.exists:
            raise Gone
        d = snap.to_dict()
        paddles = d.get("paddles") or {}
        people = {}
        for uid, n in paddles.items():
            p = bidders().document(uid).get().to_dict() or {}
            people[uid] = {"paddle": n, "name": p.get("name", ""), "phone": p.get("phone", ""), "email": p.get("email", ""),
                           "leader": uid == d.get("leader")}
        rows = [x.to_dict() for x in bids().where("lot", "==", lid).stream()]
        rows.sort(key=lambda r: (r.get("at") or 0, r.get("amount") or 0), reverse=True)
        return jsonify(lot=public(lid, d), limit=d.get("leader_max"), people=sorted(people.values(), key=lambda p: p["paddle"]),
                       bids=[{"paddle": paddles.get(r.get("uid")), "amount": r.get("amount"), "auto": bool(r.get("auto")),
                              "limit": bool(r.get("limit")), "at": r.get("at")} for r in rows])

    def check(d, now):
        if not d.get("no"):
            raise Bad("Lot numarasını yazın.")
        if not d.get("start_price"):
            raise Bad("Açılış fiyatını yazın.")
        if not d.get("starts") or not d.get("ends") or d["ends"] <= d["starts"]:
            raise Bad("Kapanış, başlangıçtan sonra olmalı.")
        if d["ends"] <= now:
            raise Bad("Kapanış saati geçmiş olamaz.")
        if d["ends"] - d["starts"] > 60 * 86400:
            raise Bad("Bir müzayede en fazla 60 gün açık kalabilir.")

    def live_lot_id(listing_id):
        """Id of the live lot for this Satış listing, if any."""
        return next((x.id for x in lots().where("listing", "==", listing_id).stream()
                     if x.to_dict().get("status") == "live"), None)

    def next_lot_no():
        """Smallest unused positive integer among existing lot numbers (admin form default)."""
        used = set()
        for s in lots().stream():
            n = str(s.to_dict().get("no") or "").strip()
            if n.isdigit():
                used.add(int(n))
        n = 1
        while n in used:
            n += 1
        return str(n)

    def _copy_listing_ig(doc, l):
        """Keep the listing's Instagram post on the lot; never publish a second one from here."""
        post = (l.get("ig_post") or "").strip()
        url = (l.get("ig_url") or "").strip()
        media = (l.get("ig_media_id") or "").strip()
        if post in ("", "-"):
            post = ""
        if url in ("", "-"):
            url = ""
        if post:
            doc["ig_post"] = post
            doc["ig_url"] = url or post
        elif url:
            doc["ig_url"] = url
        if media:
            doc["ig_media_id"] = media

    def create_lot(lst, l, by_uid, fields, *, ig_share=False, copy_ig=False):
        """Write a live lot from a Satış listing and set the listing to status auction. Returns (lot_id, doc)."""
        if l.get("status") != "pending":
            raise Bad("Yalnızca onay bekleyen bir eser açık artırmaya konabilir.")
        if not l.get("photos"):
            raise Bad("Eserin en az bir fotoğrafı olmalı.")
        if not l.get("artist") and not l.get("title"):
            raise Bad("Eserin sanatçısı ya da adı yazılmalı.")
        now = int(time.time())
        doc = dict({"commission": None, "ig_url": "", "books": [], "past": []}, **fields)
        share = bool(ig_share) and not doc.get("ig_url")
        doc.update(listing=lst, owner=l.get("uid"), art={k: l.get(k, "") for k in ART}, photos=l.get("photos"),
                   videos=l.get("videos") or [], extra=l.get("extra") or [],
                   status="live", cur=None, n=0, ext=0, leader=None, leader_max=None, paddles={}, recent=[],
                   created=now, by=by_uid, listing_was=l.get("status"), updated=now,
                   ig_share=share, ig_status=("Instagram: paylaşım sıraya alındı…" if share else ""))
        if copy_ig:
            _copy_listing_ig(doc, l)
        check(doc, now)
        lid = secrets.token_hex(3)
        while lots().document(lid).get().exists:
            lid = secrets.token_hex(3)
        lots().document(lid).set(doc)
        listings().document(lst).update({"status": "auction", "updated": now})
        changed(lid)
        if share and _hooks.get("on_lot_open"):
            try:
                _hooks["on_lot_open"](lid)
            except Exception as e:
                print("ig on_lot_open:", lid, str(e)[:200], flush=True)
                doc["ig_status"] = "Instagram: " + str(e)[:240]
                lots().document(lid).update({"ig_status": doc["ig_status"]})
        return lid, doc

    def open_sale(listing_id, listing_d, by_uid, start_price, ends):
        """An admin approves a waiting work (market.py): the lot starts now and closes when they chose.
        Lot number = next unused. No Instagram publish. Returns the lot id; raises Bad when something is missing."""
        if live_lot_id(listing_id):
            raise Bad("Bu eser zaten açık artırmada.")
        lid, _ = create_lot(listing_id, listing_d, by_uid, {
            "no": next_lot_no(), "start_price": start_price, "starts": int(time.time()), "ends": _when(ends)}, copy_ig=True)
        return lid

    def sync(listing_id, l):
        """The open lot's own copy of the work's details, photos and videos follows the listing."""
        lid = live_lot_id(listing_id)
        if lid:
            lots().document(lid).update({"art": {k: l.get(k, "") for k in ART}, "photos": l.get("photos") or [],
                                         "videos": l.get("videos") or [], "extra": l.get("extra") or []})
            changed(lid)

    def withdraw(listing_id):
        """The work leaves its auction, only while nobody has given a pey; that holds for admins too. Decided in one transaction, so a pey that
        arrives at the same moment either comes first (and the work stays) or finds the lot closed."""
        rows = [x.id for x in lots().where("listing", "==", listing_id).stream() if x.to_dict().get("status") in ("live", "ended")]
        for lid in rows:
            ref = ref_of(lid)

            def run(tx):
                d = ref.get(transaction=tx).to_dict()
                if d.get("status") not in ("live", "ended"):
                    return
                if d.get("n") or d.get("leader"):
                    raise Bad("Bu esere pey verildi; satış tamamlanana kadar kaldırılamaz ve silinemez.")
                now = int(time.time())
                tx.update(ref, {"status": "cancelled", "closed": now, "updated": now})

            transactional(run)(db().transaction())
            changed(lid)

    global open_from_listing, sync_from_listing, withdraw_listing, settle_lots
    open_from_listing, sync_from_listing, withdraw_listing, settle_lots = open_sale, sync, withdraw, settle

    @app.post("/auction/admin/lot")
    def auction_admin_save():
        uid = member("admin")
        d = request.get_json(silent=True) or {}
        now, upd = int(time.time()), {}
        if "no" in d:
            upd["no"] = _txt(d.get("no"), 12)
        for k in ("starts", "ends"):
            if k in d:
                upd[k] = _when(d.get(k))
        if "start_price" in d:
            upd["start_price"] = _money(d.get("start_price"))
        if "commission" in d:
            upd["commission"] = _pct(d.get("commission"))
        if "ig_url" in d:
            upd["ig_url"] = _ig(d.get("ig_url"))
        if "books" in d:
            upd["books"] = _books(d.get("books"))
        if "past" in d:
            upd["past"] = _past(d.get("past"))
        upd["updated"] = now
        if d.get("id"):
            ref = ref_of(d["id"])
            snap = ref.get()
            if not snap.exists:
                raise Gone
            cur = snap.to_dict()
            if cur.get("status") != "live" or over(cur):
                raise Bad("Kapanmış bir lot değiştirilemez.")
            if cur.get("n") and any(k in upd and upd[k] != cur.get(k) for k in ("start_price", "starts", "commission")):
                raise Bad("Pey geldikten sonra açılış fiyatı, başlangıç ve komisyon değiştirilemez.")
            if (upd.get("start_price") or cur["start_price"]) < cur["start_price"] and cur.get("owner") != uid:
                raise Bad("Açılış fiyatı satıcının onayladığı fiyatın altına indirilemez.")
            new = dict(cur, **upd)
            check(new, now)
            if new["ends"] != cur.get("ends"):
                upd["reminded"] = None   # followers are reminded again before the new closing time
            ref.update(upd)
            changed(d["id"])
            return jsonify(lot=public(d["id"], new))
        lst = str(d.get("listing") or "")
        if not re.fullmatch(r"[0-9a-f]{16}", lst):
            raise Bad("Müzayedeye konacak eseri seçin.")
        lref = listings().document(lst)
        l = lref.get().to_dict()
        if not l:
            raise Gone
        if l.get("status") == "pending" and upd.get("start_price") and needs_word(l, uid, upd["start_price"]):
            raise Bad("Bu fiyat için satıcının onayı gerekir. Eseri Satış sayfasından onaylayın; fiyat satıcıya gönderilir.")
        # Manual "Lotu aç" may still ask Instagram to share; approving on the site never does.
        lid, doc = create_lot(lst, l, uid, upd, ig_share=bool(d.get("ig_share")), copy_ig=False)
        return jsonify(lot=public(lid, doc))

    @app.post("/auction/admin/lot/<lid>/status")
    def auction_admin_status(lid):
        member("admin")
        want = (request.get_json(silent=True) or {}).get("status")
        ref = ref_of(lid)
        snap = ref.get()
        if not snap.exists:
            raise Gone
        d = snap.to_dict()
        if over(d):
            d = close(lid)
        now = int(time.time())
        if want == "cancelled" and d.get("status") == "live":
            upd, back = {"status": "cancelled", "closed": now}, d.get("listing_was") or "withdrawn"
        else:   # sold or unsold is decided by the peys alone, at the closing time (close)
            raise Bad("Bu lot için bu işlem yapılamaz.")

        def run(tx):   # decided together with the peys: one that arrives at the same moment keeps the lot open
            x = ref.get(transaction=tx).to_dict()
            if x.get("status") != "live":
                raise Bad("Bu lot için bu işlem yapılamaz.")
            if x.get("n") or x.get("leader"):
                raise Bad("Bu esere pey verildi; açık artırma iptal edilemez.")
            tx.update(ref, dict(upd, updated=now))

        transactional(run)(db().transaction())
        lref = listings().document(d.get("listing") or "-")
        l = lref.get().to_dict()
        if l and l.get("status") == "auction":
            lref.update({"status": back, "updated": now})
        changed(lid)
        return jsonify(lot=public(lid, dict(d, **upd)))

    # ---------- account deletion (DELETE /market/me, which the site already calls): the bidder record goes too
    @app.before_request
    def auction_wipe():
        if request.method != "DELETE" or request.path != "/market/me":
            return None
        uid = member(None)
        for s in lots().where("leader", "==", uid).stream():
            if s.to_dict().get("status") == "live":
                raise Bad("Açık bir müzayedede en yüksek pey sizde. Hesabınızı müzayede kapandıktan sonra silebilirsiniz.")
        for s in lots().where("owner", "==", uid).stream():
            d = s.to_dict()
            if d.get("status") == "live":
                raise Bad("Bir eseriniz açık bir müzayedede. Hesabınızı müzayede kapandıktan sonra silebilirsiniz.")
            if d.get("status") == "ended" and d.get("leader"):   # its work has peys: nothing is deleted before an admin decides the sale
                raise Bad("Pey verilen bir eserinizin satışı tamamlanmadı. Hesabınızı satış tamamlandıktan sonra silebilirsiniz.")
        bidders().document(uid).delete()
        for s in follows().where("uid", "==", uid).stream():
            s.reference.delete()
        return None
