"""Tests of Müzayede: the rules alone (auction_rules.py), then the service (auction.py) on the in-memory stand-ins of
auction_local.py.   Run:  python igsvc/test_auction.py
"""
import threading, time, unittest

import auction_rules as R
import auction_local as L


def lot(**k):
    d = {"status": "live", "start_price": 50_000, "cur": None, "n": 0, "leader": None, "leader_max": None,
         "starts": 0, "ends": 10_000, "ext": 0}
    d.update(k)
    return d


def play(d, uid, amount, kind="single", now=100):
    ch, rows, outcome, lost = R.place(d, uid, amount, kind, now)
    d.update(ch)
    return rows, outcome, lost


class Rules(unittest.TestCase):
    def test_steps(self):
        self.assertEqual([R.step(p) for p in (500, 9_999, 10_000, 49_999, 50_000, 100_000, 250_000, 500_000, 9_000_000)],
                         [500, 500, 1_000, 1_000, 2_500, 5_000, 10_000, 25_000, 25_000])

    def test_first_pey_opens_at_start_price(self):
        d = lot()
        self.assertEqual(R.floor(d), 50_000)
        with self.assertRaises(R.Refused):
            play(d, "a", 49_999)
        rows, outcome, lost = play(d, "a", 50_000)
        self.assertEqual((rows, outcome, lost, d["cur"], d["n"], d["leader"]), ([("a", 50_000, False)], "lead", None, 50_000, 1, "a"))
        self.assertEqual(R.floor(d), 52_500)

    def test_single_pey_shows_whole_amount(self):
        d = lot()
        play(d, "a", 50_000)
        rows, outcome, lost = play(d, "b", 60_000)
        self.assertEqual((d["cur"], d["leader"], outcome, lost), (60_000, "b", "lead", "a"))

    def test_max_shows_only_what_is_needed(self):
        d = lot()
        play(d, "a", 90_000, "max")
        self.assertEqual((d["cur"], d["leader_max"]), (50_000, 90_000))
        rows, outcome, lost = play(d, "b", 60_000)                    # the limit answers by itself
        self.assertEqual(rows, [("b", 60_000, False), ("a", 62_500, True)])
        self.assertEqual((d["cur"], d["leader"], outcome, lost, d["n"]), (62_500, "a", "outbid", None, 3))

    def test_limit_never_shown_above_itself(self):
        d = lot()
        play(d, "a", 61_000, "max")
        play(d, "b", 60_000)
        self.assertEqual((d["cur"], d["leader"]), (61_000, "a"))      # 60.000 + step would pass a's limit

    def test_equal_limits_earlier_one_leads(self):
        d = lot()
        play(d, "a", 80_000, "max")
        rows, outcome, lost = play(d, "b", 80_000, "max")
        self.assertEqual((d["cur"], d["leader"], outcome), (80_000, "a", "outbid"))
        self.assertEqual(R.floor(d), 82_500)

    def test_higher_limit_takes_the_lead_one_step_above(self):
        d = lot()
        play(d, "a", 80_000, "max")
        rows, outcome, lost = play(d, "b", 200_000, "max")
        self.assertEqual(rows, [("a", 80_000, True), ("b", 82_500, False)])
        self.assertEqual((d["cur"], d["leader"], d["leader_max"], lost), (82_500, "b", 200_000, "a"))

    def test_leader_can_only_raise_own_limit(self):
        d = lot()
        play(d, "a", 60_000, "max")
        with self.assertRaises(R.Refused):
            play(d, "a", 60_000, "max")
        rows, outcome, lost = play(d, "a", 100_000, "max")
        self.assertEqual((rows, outcome, d["cur"], d["leader_max"], d["n"]), ([], "raised", 50_000, 100_000, 1))

    def test_typing_mistake_is_refused(self):
        d = lot()
        with self.assertRaises(R.Refused):
            play(d, "a", 5_000_000)

    def test_closed_and_not_started(self):
        with self.assertRaises(R.Refused):
            play(lot(), "a", 50_000, now=10_000)
        with self.assertRaises(R.Refused):
            play(lot(status="ended"), "a", 50_000)
        with self.assertRaises(R.Refused):
            play(lot(starts=500), "a", 50_000, now=100)

    def test_late_pey_moves_the_closing_time(self):
        d = lot()
        play(d, "a", 50_000, now=9_000)
        self.assertEqual((d["ends"], d["ext"]), (10_000, 0))
        play(d, "b", 52_500, now=9_900)
        self.assertEqual((d["ends"], d["ext"]), (9_900 + R.EXTEND, 1))
        play(d, "a", 55_000, now=10_050)                             # still open thanks to the extension
        self.assertEqual((d["ends"], d["ext"]), (10_050 + R.EXTEND, 2))

    def test_leader_raising_late_does_not_extend(self):
        d = lot()
        play(d, "a", 50_000, now=9_000)
        play(d, "a", 70_000, "max", now=9_950)
        self.assertEqual(d["ends"], 10_000)


def who(uid, admin=False):
    return {"Authorization": f"Bearer dev:{uid}" + (":admin" if admin else "")}


FIRST = {"name": "Ayşe Yılmaz", "phone": "0532 111 22 33", "accept": True}


class Service(unittest.TestCase):
    def setUp(self):
        L.seed()
        self.app = L.make_app()
        self.c = self.app.test_client()
        self.sent = []
        import mailer
        self._send = mailer.send
        mailer.send = lambda to, subject, *a, **k: self.sent.append((to, subject)) or True
        self.lid = L.sample_lot(self.app)

    def tearDown(self):
        import mailer
        mailer.send = self._send

    def bid(self, uid, amount, kind="single", **extra):
        return self.c.post(f"/auction/l/{self.lid}/bid", headers=who(uid), json=dict({"amount": amount, "kind": kind}, **extra))

    def pub(self):
        self.app.view_functions  # (keeps the app alive)
        import auction
        return self.c.get(f"/auction/l/{self.lid}").get_json()["lot"]

    def fresh(self):
        """The public state without the 2-second memory."""
        time.sleep(2.1)
        return self.pub()

    def test_public_state_hides_people_and_limits(self):
        self.assertEqual(self.bid("u1", 90_000, "max", **FIRST).status_code, 200)
        p = self.pub()
        text = str(p)
        self.assertNotIn("u1", text)
        self.assertNotIn("90000", text)
        self.assertNotIn("leader_max", p)
        self.assertEqual((p["cur"], p["next"], p["leader"], p["n"], p["art"]["artist"]), (50_000, 52_500, 1, 1, "Ertuğrul Ateş"))
        self.assertEqual(p["bids"][0]["p"], 1)

    def test_first_pey_needs_sign_in_name_phone_and_rules(self):
        self.assertEqual(self.c.post(f"/auction/l/{self.lid}/bid", json={"amount": 50_000, "kind": "single"}).status_code, 403)
        self.assertEqual(self.bid("u1", 50_000).status_code, 400)
        self.assertEqual(self.bid("u1", 50_000, name="Ayşe", phone="0532 111 22 33", accept=True).status_code, 400)
        self.assertEqual(self.bid("u1", 50_000, name="Ayşe Yılmaz", phone="123", accept=True).status_code, 400)
        self.assertEqual(self.bid("u1", 50_000, name="Ayşe Yılmaz", phone="0532 111 22 33").status_code, 400)
        self.assertEqual(self.bid("u1", 50_000, **FIRST).status_code, 200)
        self.assertEqual(self.bid("u1", 60_000, "max").status_code, 200)       # asked only once

    def test_outbid_flow_and_mail(self):
        self.bid("u1", 50_000, **FIRST)
        r = self.bid("u2", 52_500, **FIRST).get_json()
        self.assertEqual((r["result"], r["me"]["leading"], r["me"]["paddle"]), ("lead", True, 2))
        self.assertEqual(self.sent, [("u1@example.com", "Peyiniz geçildi: Ertuğrul Ateş · Kız Kulesi")])
        me = self.c.get(f"/auction/l/{self.lid}/me", headers=who("u1")).get_json()["me"]
        self.assertEqual((me["leading"], me["paddle"], me["max"]), (False, 1, None))
        r = self.bid("u1", 52_500)
        self.assertEqual(r.status_code, 400)
        self.assertIn("55.000 TL", r.get_json()["error"])

    def test_seller_cannot_bid_on_own_work(self):
        self.assertEqual(self.bid("seller", 50_000, **FIRST).status_code, 400)

    def test_many_at_once_are_put_in_order(self):
        for i in range(8):
            L.DB.collection("auction_bidders").document(f"u{i}").set({"name": "A B", "phone": "+905321112233", "rules": 2,
                                                                    "email": f"u{i}@example.com"})
        out = []

        def go(i):
            with self.app.test_client() as c:
                out.append(c.post(f"/auction/l/{self.lid}/bid", headers=who(f"u{i}"), json={"amount": 50_000, "kind": "single"}).status_code)

        ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(out), [200] + [400] * 7)                     # one opening pey, the rest are told the new floor
        d = L.DB.collection("auction_lots").document(self.lid).get().to_dict()
        self.assertEqual((d["cur"], d["n"], len(d["recent"])), (50_000, 1, 1))
        self.assertEqual(len(L.DB.collection("auction_bids").stream()), 1)

    def test_closing_sells_to_the_highest_pey_and_tells_them(self):
        self.bid("u1", 50_000, **FIRST)
        L.DB.collection("auction_lots").document(self.lid).update({"ends": int(time.time()) - 1})
        self.assertEqual(self.bid("u2", 60_000, **FIRST).status_code, 400)
        a = self.c.get("/auction/admin", headers=who("boss", True)).get_json()
        self.assertEqual(a["lots"][0]["status"], "sold")
        self.assertIn(("u1@example.com", "Müzayedeyi kazandınız: Ertuğrul Ateş · Kız Kulesi"), self.sent)
        one = self.c.get(f"/auction/admin/lot/{self.lid}", headers=who("boss", True)).get_json()
        self.assertEqual([(p["name"], p["phone"], p["leader"]) for p in one["people"]], [("Ayşe Yılmaz", "+905321112233", True)])
        self.assertEqual(self.c.get(f"/auction/admin/lot/{self.lid}", headers=who("u1")).status_code, 403)
        won = self.c.get("/auction/mine", headers=who("u1")).get_json()["peys"][0]
        self.assertEqual((won["state"], won["status"], won["photo"]), ("won", "sold", "p1"))
        self.assertEqual(L.DB.collection("market_listings").document(L.LISTING).get().to_dict()["status"], "sold")
        self.assertEqual(self.fresh()["status"], "sold")

    def test_page_sees_the_closing_without_waiting(self):
        self.bid("u1", 50_000, **FIRST)
        self.assertEqual(self.pub()["status"], "live")
        L.DB.collection("auction_lots").document(self.lid).update({"ends": int(time.time()) - 1})
        L.BUCKET.store.pop(f"state/auction/{self.lid}.json")          # as after an admin's change of the closing time
        self.assertEqual(self.fresh()["status"], "sold")
        self.assertIn(("u1@example.com", "Müzayedeyi kazandınız: Ertuğrul Ateş · Kız Kulesi"), self.sent)

    def test_kept_copy_that_passed_its_closing_time_is_not_served_as_open(self):
        self.bid("u1", 50_000, **FIRST)
        p = self.fresh()
        self.assertEqual(p["status"], "live")
        import json
        gen, raw = L.BUCKET.store[f"state/auction/{self.lid}.json"]
        d = json.loads(raw)
        d["data"]["ends"] = int(time.time()) - 1                       # the copy everyone reads is still "live" …
        L.BUCKET.store[f"state/auction/{self.lid}.json"] = (gen + 1, json.dumps(d).encode())
        L.DB.collection("auction_lots").document(self.lid).update({"ends": int(time.time()) - 1})
        self.assertEqual(self.fresh()["status"], "sold")               # … and is worked out again at once

    def test_listing_is_kept_while_in_auction(self):
        ls = L.DB.collection("market_listings").document(L.LISTING)
        self.assertEqual(ls.get().to_dict()["status"], "auction")
        self.assertEqual(self.c.delete(f"/market/listing/{L.LISTING}", headers=who("u1")).status_code, 404)
        self.assertEqual(self.c.get(f"/market/img/{L.LISTING}/p1?s=t").status_code, 200)
        L.DB.collection("market_listings").document(L.LISTING).update({"buy_price": 90_000, "offers": True})
        it = self.c.get(f"/market/l/{L.LISTING}", headers=who("u1")).get_json()["item"]   # its Satış page: no buy now, the way to the lot
        self.assertEqual((it["status"], it["lot"]), ("auction", self.lid))
        r = self.c.post("/auction/admin/lot", headers=who("boss", True), json={"listing": L.LISTING, "no": "15", "start_price": 1000,
                                                                              "starts": 1_700_000_000, "ends": int(time.time()) + 600})
        self.assertEqual(r.status_code, 400)                                    # not twice
        r = self.c.post(f"/auction/admin/lot/{self.lid}/status", headers=who("boss", True), json={"status": "cancelled"})
        self.assertIn(r.status_code, (404, 405))                                # there is no way to cancel it
        self.assertEqual((ls.get().to_dict()["status"], self.fresh()["status"]), ("auction", "live"))

    def test_admin_checks(self):
        h = who("boss", True)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=who("u1"), json={}).status_code, 403)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json={"id": self.lid, "ig_url": "http://evil.example"}).status_code, 400)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json={"id": self.lid, "ends": int(time.time()) - 5}).status_code, 400)
        self.bid("u1", 50_000, **FIRST)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json={"id": self.lid, "start_price": 10}).status_code, 400)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json={"id": self.lid, "ends": int(time.time()) + 7200}).status_code, 200)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json={"id": self.lid, "ig_url": "https://www.instagram.com/p/Abc123/"}).status_code, 200)

    def test_videos_and_own_details(self):
        import market
        h, lid = who("boss", True), L.LISTING2
        r = self.c.post("/market/listing", headers=h, json={"id": lid, "extra": [{"k": "Sergi", "v": "İstanbul Modern, 2014"}, {"k": "", "v": ""},
                                                                              {"k": "Sertifika", "v": "Var"}]})
        self.assertEqual(r.get_json()["item"]["extra"], [{"k": "Sergi", "v": "İstanbul Modern, 2014"}, {"k": "Sertifika", "v": "Var"}])
        size = market.VID_PART
        whole = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * ((size + 5000) // 256)
        pieces = [whole[i:i + size] for i in range(0, len(whole), size)]
        self.assertEqual(len(pieces), 2)
        url = f"/market/listing/{lid}/video"
        self.assertEqual(self.c.post(url + "?part=0&of=1", headers=h, data=b"not a video at all").status_code, 400)
        self.assertEqual(self.c.post(url + "?part=0&of=2", headers=who("u1"), data=pieces[0]).status_code, 404)   # not theirs
        vid = self.c.post(url + "?part=0&of=2", headers=h, data=pieces[0]).get_json()["vid"]
        r = self.c.post(url + f"?part=1&of=2&vid={vid}", headers=h, data=pieces[1]).get_json()
        self.assertEqual(r["item"]["videos"], [{"id": vid, "type": "video/mp4", "size": len(whole)}])
        self.assertEqual(L.BUCKET.list_blobs(prefix=f"market/{lid}/v/"), [])                 # the pieces are gone
        self.assertEqual(self.c.get(f"/market/vid/{lid}/{vid}").status_code, 404)              # a draft: not for visitors
        r = self.c.get(f"/market/vid/{lid}/{vid}", headers=h)
        self.assertEqual((r.status_code, r.data == whole, r.headers["Content-Type"]), (200, True, "video/mp4"))
        r = self.c.get(f"/market/vid/{lid}/{vid}", headers=dict(h, Range="bytes=100-199"))
        self.assertEqual((r.status_code, r.data, r.headers["Content-Range"]), (206, whole[100:200], f"bytes 100-199/{len(whole)}"))
        r = self.c.get(f"/market/vid/{lid}/{vid}", headers=dict(h, Range="bytes=-10"))
        self.assertEqual((r.status_code, r.data), (206, whole[-10:]))
        now = int(time.time())                                                                # as a lot: videos and details come along
        lot = self.c.post("/auction/admin/lot", headers=h, json={"listing": lid, "no": "20", "start_price": 1000, "starts": now - 5,
                                                                 "ends": now + 600}).get_json()["lot"]
        self.assertEqual((lot["videos"][0]["id"], lot["extra"][0]["k"]), (vid, "Sergi"))
        self.assertEqual(self.c.get(f"/market/vid/{lid}/{vid}", headers={"Range": "bytes=0-"}).status_code, 206)   # public now
        self.assertEqual(self.c.delete(f"/market/listing/{lid}/video/{vid}", headers=h).status_code, 400)   # in auction: nobody
        self.assertTrue(L.BUCKET.blob(f"market/{lid}/{vid}.video").exists())
        L.DB.collection("market_listings").document(lid).update({"status": "draft"})
        self.assertEqual(self.c.delete(f"/market/listing/{lid}/video/{vid}", headers=h).get_json()["item"]["videos"], [])
        self.assertFalse(L.BUCKET.blob(f"market/{lid}/{vid}.video").exists())

    def test_account_deletion(self):
        self.bid("u1", 50_000, **FIRST)
        self.assertEqual(self.c.delete("/market/me", headers=who("u1")).status_code, 400)      # leading an open lot
        self.bid("u2", 60_000, **FIRST)
        self.assertEqual(self.c.delete("/market/me", headers=who("u1")).status_code, 200)
        self.assertFalse(L.DB.collection("auction_bidders").document("u1").get().exists)

    def test_me_returns_synced_lot_and_leader_can_raise_top_limit(self):
        self.assertEqual(self.bid("u1", 50_000, kind="single", **FIRST).status_code, 200)
        r = self.c.get(f"/auction/l/{self.lid}/me", headers=who("u1")).get_json()
        self.assertTrue(r["me"]["leading"])
        self.assertEqual(r["me"]["max"], 50_000)
        self.assertEqual((r["lot"]["cur"], r["lot"]["n"], r["lot"]["status"]), (50_000, 1, "live"))
        self.assertIsInstance(r["now"], int)
        # leader raises their top limit twice
        for top in (80_000, 120_000):
            rb = self.bid("u1", top, kind="max")
            self.assertEqual(rb.status_code, 200)
            jb = rb.get_json()
            self.assertTrue(jb["me"]["leading"])
            self.assertEqual(jb["me"]["max"], top)
            self.assertEqual(jb["lot"]["cur"], 50_000)
        r2 = self.c.get(f"/auction/l/{self.lid}/me", headers=who("u1")).get_json()
        self.assertTrue(r2["me"]["leading"])
        self.assertEqual(r2["me"]["max"], 120_000)
        self.assertEqual(r2["lot"]["cur"], 50_000)
        # expired lot closes consistently on /me too
        L.DB.collection("auction_lots").document(self.lid).update({"ends": int(time.time()) - 1})
        r3 = self.c.get(f"/auction/l/{self.lid}/me", headers=who("u1")).get_json()
        self.assertEqual(r3["lot"]["status"], "sold")

    PRICED = {"buy_price", "min_offer", "cur", "start_price", "n"}

    def shown(self, uid=None):
        d = self.c.get("/market", headers=who(uid) if uid else {}).get_json()
        return d["prices"], {i["id"]: i for i in d["items"]}

    def keys(self, v):
        """Every field name anywhere in what the service sent."""
        if isinstance(v, dict):
            return set(v) | {k for x in v.values() for k in self.keys(x)}
        return {k for x in v for k in self.keys(x)} if isinstance(v, list) else set()

    def test_selling_page_shows_works_to_everyone_and_prices_to_members(self):
        L.DB.collection("market_listings").document(L.LISTING2).update(
            {"status": "sold", "buy_price": 77_000, "min_offer": 60_000, "offers": True})
        self.c.post(f"/market/admin/deal/{L.LISTING}", headers=who("boss", True), json={"on": True})   # any change makes the list fresh
        self.c.post(f"/auction/l/{self.lid}/bid", headers=who("u1"), json={"amount": 50_000, "kind": "single", **FIRST})
        ok, rows = self.shown()
        self.assertFalse(ok)
        self.assertEqual(set(rows), {L.LISTING, L.LISTING2})
        self.assertEqual(rows[L.LISTING]["auction"]["id"], self.lid)
        self.assertNotIn("books", self.keys(rows[L.LISTING]))
        self.assertFalse(self.PRICED & self.keys(list(rows.values())))
        ok, rows = self.shown("u2")
        self.assertTrue(ok)
        self.assertFalse({"buy_price", "min_offer"} & self.keys(list(rows.values())))   # the old asking prices are not shown
        self.assertEqual(rows[L.LISTING]["auction"]["cur"], 50_000)
        # a new pey shows although the list itself is kept
        self.c.post(f"/auction/l/{self.lid}/bid", headers=who("u2"), json={"amount": 60_000, "kind": "single", **FIRST})
        self.assertEqual(self.shown("u2")[1][L.LISTING]["auction"]["cur"], 60_000)
        for lid in (L.LISTING, L.LISTING2):
            one = self.c.get(f"/market/l/{lid}").get_json()
            self.assertFalse(one["prices"])
            self.assertEqual("books" in one["item"], lid == L.LISTING)   # the work's own page has the books it is in
            self.assertFalse(self.PRICED & self.keys(one["item"]))
            self.assertTrue(self.c.get(f"/market/l/{lid}", headers=who("u1")).get_json()["prices"])
        # members see every pey with its time on the work's page, and nothing about who gave it
        lot = self.c.get(f"/market/l/{L.LISTING}", headers=who("u2")).get_json()["item"]["auction"]
        self.assertEqual([b["amt"] for b in lot["bids"]], [60_000, 50_000])
        self.assertEqual({k for b in lot["bids"] for k in b}, {"amt", "at"})
        self.assertNotIn("bids", self.shown("u2")[1][L.LISTING]["auction"])
        self.assertNotIn("bids", self.keys(self.c.get(f"/market/l/{L.LISTING}").get_json()["item"]))
        # a sign-in that no longer holds is a visitor, not an error
        r = self.c.get("/market", headers={"Authorization": "Bearer expired"})
        self.assertEqual((r.status_code, r.get_json()["prices"]), (200, False))

    def test_seller_says_whether_the_work_is_in_a_catalogue(self):
        h, lid = self.ask()
        save = lambda v: self.c.post("/market/listing", headers=h, json={"id": lid, "catalog": v})
        for given, kept in (("yes", "yes"), ("no", "no"), ("<b>", ""), ("yes", "yes")):
            self.assertEqual(save(given).status_code, 200)
            self.assertEqual(L.DB.collection("market_listings").document(lid).get().to_dict()["catalog"], kept)
        self.c.post(f"/market/listing/{lid}/status", headers=h, json={"status": "pending"})
        lot = self.c.post(f"/market/admin/approve/{lid}", headers=who("boss", True), json={"start_price": 9000, "ends": int(time.time()) + 3600}).get_json()["lot"]
        self.assertEqual(self.c.get(f"/market/l/{lid}").get_json()["item"]["catalog"], "yes")
        self.assertEqual(L.DB.collection("auction_lots").document(lot).get().to_dict()["art"]["catalog"], "yes")

    def test_follow_and_my_peys(self):
        mine = lambda u: self.c.get("/auction/mine", headers=who(u)).get_json()
        fol = lambda u, on: self.c.post(f"/auction/follow/{L.LISTING}", headers=who(u), json={"on": on})
        self.assertEqual(self.c.get("/auction/mine").status_code, 403)
        self.assertEqual(self.c.post(f"/auction/follow/{L.LISTING}", json={"on": True}).status_code, 403)
        self.assertEqual(self.c.post("/auction/follow/ffffffffffffffff", headers=who("a"), json={"on": True}).status_code, 404)
        self.assertEqual(fol("a", True).get_json()["on"], True)
        fol("a", True)
        self.assertEqual(mine("a")["follows"], [L.LISTING])
        self.assertEqual((mine("b")["follows"], mine("b")["peys"]), ([], []))
        fol("a", False)
        self.assertEqual(mine("a")["follows"], [])
        self.bid("a", 50_000, **FIRST)
        self.assertEqual([(p["state"], p["mine"], p["listing"]) for p in mine("a")["peys"]], [("lead", 50_000, L.LISTING)])
        self.bid("b", 60_000, **FIRST)
        self.assertEqual([mine(u)["peys"][0]["state"] for u in "ab"], ["passed", "lead"])
        self.assertNotIn("leader", mine("a")["peys"][0])
        L.DB.collection("auction_lots").document(self.lid).update({"ends": int(time.time()) - 5})
        self.assertEqual([mine(u)["peys"][0]["state"] for u in "ab"], ["lost", "won"])

    def test_reminder_goes_once_to_followers_in_the_last_hour(self):
        import mailer
        self.c.post(f"/auction/follow/{L.LISTING}", headers=who("a"), json={"on": True})
        lot = L.DB.collection("auction_lots").document(self.lid)
        got, was = [], (mailer.ready, mailer.send)
        run = lambda: (L.BUCKET.store.pop("state/auction.json", None), self.c.post("/auction/remind").get_json()["sent"])[1]
        try:
            mailer.send = lambda to, *a: got.append(to) or True
            mailer.ready = lambda: True
            lot.update({"ends": int(time.time()) + 7200})
            self.assertEqual(run(), 0)
            lot.update({"ends": int(time.time()) + 3000})
            mailer.ready = lambda: False          # no mail account yet: nothing is marked as sent
            self.assertEqual(run(), 0)
            self.assertFalse(lot.get().to_dict().get("reminded"))
            mailer.ready = lambda: True
            self.assertEqual((run(), run(), got), (1, 0, ["a@example.com"]))
        finally:
            mailer.ready, mailer.send = was

    def test_sold_works_stay_on_the_selling_page(self):
        self.c.post(f"/auction/l/{self.lid}/bid", headers=who("u1"), json={"amount": 50_000, "kind": "single", **FIRST})
        self.shown()
        L.DB.collection("auction_lots").document(self.lid).update({"ends": int(time.time()) - 1})
        L.BUCKET.store.pop("state/market.v6.json")
        self.assertEqual(self.shown()[1][L.LISTING]["status"], "sold")
        self.assertFalse(self.PRICED & self.keys(self.shown()[1][L.LISTING]))
        self.assertEqual(self.shown("u2")[1][L.LISTING]["auction"]["cur"], 50_000)
        # drafts and withdrawn works are never listed
        self.assertNotIn(L.LISTING2, self.shown("u2")[1])

    def test_public_market_exposes_previous_ig_links(self):
        doc = L.DB.collection("market_listings").document(L.LISTING2)
        doc.update({"status": "sold", "ig_post": "https://www.instagram.com/p/OLDPOST1/", "ig_url": "-"})
        one = self.c.get(f"/market/l/{L.LISTING2}").get_json()["item"]
        self.assertEqual((one["ig_post"], one["ig_url"]), ("https://www.instagram.com/p/OLDPOST1/", ""))
        rows = self.c.get("/market").get_json()["items"]
        hit = next(i for i in rows if i["id"] == L.LISTING2)
        self.assertEqual((hit["ig_post"], hit["ig_url"]), ("https://www.instagram.com/p/OLDPOST1/", ""))
        # earlier record that stored its permalink in ig_url instead of ig_post
        doc.update({"ig_post": "-", "ig_url": "https://instagram.com/p/LEGACY1/"})
        one2 = self.c.get(f"/market/l/{L.LISTING2}").get_json()["item"]
        self.assertEqual((one2["ig_post"], one2["ig_url"]), ("", "https://instagram.com/p/LEGACY1/"))

    def test_admin_lots_surface_listing_ig_post(self):
        """Lot has no ig_post/ig_url, but the linked Satış listing does — admin UI must show Bağlantı ekle."""
        L.DB.collection("auction_lots").document(self.lid).update({"ig_url": "", "ig_post": ""})
        L.DB.collection("market_listings").document(L.LISTING).update({
            "ig_post": "https://www.instagram.com/p/LISTINGONLY/", "ig_share_kind": "auction"})
        rows = self.c.get("/auction/admin", headers=who("boss", True)).get_json()["lots"]
        hit = next(r for r in rows if r["id"] == self.lid)
        self.assertEqual(hit["ig_post"], "https://www.instagram.com/p/LISTINGONLY/")
        self.assertEqual(hit.get("ig_url") or "", "")
        # public lot page still hides nothing extra; listing permalink is an admin convenience
        pub = self.c.get(f"/auction/l/{self.lid}").get_json()["lot"]
        self.assertEqual(pub.get("ig_post") or "", "")

    def ask(self, uid="u1", photos=True, profile=True, approved=True):
        """A member prepares a work of their own."""
        h = who(uid)
        if profile:
            self.c.post("/market/profile", headers=h, json=self.ME)
            if approved and not L.DB.collection("market_sellers").document(uid).get().exists:
                L.DB.collection("market_sellers").document(uid).set({"status": "verified", "name": self.ME["name"], "plan": "free", "shown": ""})
        r = self.c.post("/market/listing", headers=h, json={"artist": "Nuri İyem", "title": "Portre", "ask_price": "1.000"})
        if r.status_code != 200:
            return h, None
        lid = r.get_json()["item"]["id"]
        if photos:
            L.DB.collection("market_listings").document(lid).update({"photos": [{"id": "p1", "w": 1, "h": 1}, {"id": "p2", "w": 1, "h": 1}], "videos": [{"id": "v1", "size": 9}]})
        return h, lid

    def status(self, lid):
        return L.DB.collection("market_listings").document(lid).get().to_dict()["status"]

    def test_member_asks_and_only_an_admin_approves(self):
        import auction
        h, lid = self.ask()
        st = f"/market/listing/{lid}/status"
        for bad in ("active", "sold", "auction", None):
            self.assertEqual(self.c.post(st, headers=h, json={"status": bad}).status_code, 400, bad)
        self.assertEqual(self.c.post(st, headers=who("u2"), json={"status": "pending"}).status_code, 400)   # no profile
        self.assertEqual(self.c.post(f"/market/admin/approve/{lid}", headers=who("boss", True), json={}).status_code, 400)
        r = self.c.post(st, headers=h, json={"status": "pending"})
        self.assertEqual(r.get_json()["item"]["status"], "pending")
        self.assertEqual(self.c.get(f"/market/l/{lid}").status_code, 404)   # not public yet
        self.assertNotIn(lid, self.shown()[1])
        url, ends = f"/market/admin/approve/{lid}", int(time.time()) + 36 * 3600
        ok = {"start_price": "4.000", "ends": ends}
        self.assertEqual(self.c.post(url, headers=h, json=ok).status_code, 403)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json=dict(ok, listing=lid)).status_code, 403)
        for bad in ({"ends": ends}, {"start_price": 4000}, {"start_price": 4000, "ends": ends - 40 * 3600},
                    {"start_price": 4000, "ends": ends + 90 * 86400}):
            self.assertEqual(self.c.post(url, headers=who("boss", True), json=bad).status_code, 400, bad)
        L.DB.collection("market_listings").document(lid).update({"ig_post": "https://www.instagram.com/p/Existing/", "ig_media_id": "m1"})
        opened, prev = [], auction._hooks.get("on_lot_open")
        auction._hooks["on_lot_open"] = lambda x: opened.append(x)
        try:
            b = self.c.post(url, headers=who("boss", True), json=ok).get_json()
        finally:
            auction._hooks["on_lot_open"] = prev
        self.assertEqual((b["item"]["status"], opened), ("auction", []))
        lot = L.DB.collection("auction_lots").document(b["lot"]).get().to_dict()
        self.assertEqual((lot["start_price"], lot["ends"], lot["status"], lot["owner"], lot["ig_media_id"]), (4000, ends, "live", "u1", "m1"))
        self.assertEqual(self.c.post(url, headers=who("boss", True), json=ok).status_code, 400)
        self.assertIn(lid, self.shown()[1])
        # in auction nobody changes anything, admins neither, and nobody closes or deletes it
        self.assertEqual(self.c.post("/market/listing", headers=h, json={"id": lid, "title": "Portre II"}).status_code, 400)
        self.assertEqual(self.c.delete(f"/market/listing/{lid}/photo/p2", headers=h).status_code, 400)
        self.assertEqual(self.c.post(f"/market/listing/{lid}/photo", headers=h, data=b"x").get_json()["error"][:7], "Bu eser")
        self.assertEqual(self.c.post("/market/listing", headers=who("boss", True), json={"id": lid, "title": "Portre II"}).status_code, 400)
        self.assertEqual(self.c.get(f"/auction/l/{b['lot']}").get_json()["lot"]["art"]["title"], "Portre")
        for u in (h, who("boss", True)):   # before the first pey too
            self.assertIn(self.c.post(f"/market/listing/{lid}/withdraw", headers=u).status_code, (404, 405))
        self.assertEqual(self.c.delete(f"/market/listing/{lid}", headers=h).status_code, 400)
        r = self.c.post(f"/auction/l/{b['lot']}/bid", headers=who("u3"), json=dict(FIRST, amount=4000, kind="single"))
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.status(lid), "auction")
        self.assertEqual(self.c.post("/market/listing", headers=h, json={"id": lid, "title": "X"}).status_code, 400)
        self.assertEqual(self.c.delete(f"/market/listing/{lid}", headers=h).status_code, 400)
        self.assertEqual(self.c.delete(f"/market/listing/{lid}", headers=who("u2")).status_code, 404)
        # when it closes it is sold to the highest pey, and nobody edits it
        boss, lot = who("boss", True), L.DB.collection("auction_lots").document(b["lot"])
        lot.update({"ends": int(time.time()) - 30 * 86400})
        self.c.get("/auction/admin", headers=boss)
        self.c.post("/auction/remind")
        self.assertEqual((lot.get().to_dict()["status"], self.status(lid)), ("sold", "sold"))
        for u in (h, boss):
            self.assertEqual(self.c.post("/market/listing", headers=u, json={"id": lid, "title": "X"}).status_code, 400)
            self.assertEqual(self.c.post(f"/market/listing/{lid}/photo", headers=u, data=b"x").status_code, 400)
            self.assertEqual(self.c.post(f"/market/listing/{lid}/video?part=0&of=1&vid={'a' * 16}", headers=u, data=b"x").status_code, 400)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=boss, json={"id": b["lot"], "ends": int(time.time()) + 9000}).status_code, 400)
        self.assertEqual(self.c.delete(f"/market/listing/{lid}", headers=h).status_code, 400)   # sold: its seller cannot delete it
        self.assertTrue(L.DB.collection("market_listings").document(lid).get().exists)
        self.assertEqual(lot.get().to_dict()["status"], "sold")
        self.assertEqual(self.c.post(f"/auction/l/{b['lot']}/bid", headers=who("u2"), json=dict(FIRST, amount=9000, kind="single")).status_code, 400)

    def test_an_admin_deletes_an_auctioned_work_and_its_lot_is_cancelled(self):
        boss, D = who("boss", True), L.DB
        for sold in (False, True):
            h, lid = self.ask()
            self.assertEqual(self.c.post(f"/market/listing/{lid}/status", headers=who("u1"), json={"status": "pending"}).status_code, 200)
            r = self.c.post(f"/market/admin/approve/{lid}", headers=boss, json={"start_price": 4000, "ends": int(time.time()) + 86400})
            self.assertEqual(r.status_code, 200, r.get_json())
            no = next(s.id for s in D.collection("auction_lots").stream() if s.to_dict().get("listing") == lid)
            pey = lambda a: self.c.post(f"/auction/l/{no}/bid", headers=who("u3"), json=dict(FIRST, amount=a, kind="single"))
            self.assertEqual(pey(4000).status_code, 200)
            if sold:
                D.collection("auction_lots").document(no).update({"ends": int(time.time()) - 9})
                self.c.post("/auction/remind")
                self.assertEqual(self.status(lid), "sold")
            n = len(list(D.collection("auction_bids").where("lot", "==", no).stream()))
            self.assertIn(self.c.delete(f"/market/listing/{lid}", headers=who("u1")).status_code, (400, 404))
            self.assertEqual(self.c.delete(f"/market/listing/{lid}", headers=boss).status_code, 200)
            self.assertFalse(D.collection("market_listings").document(lid).get().exists)
            self.assertEqual(self.c.get(f"/auction/l/{no}").get_json()["lot"]["status"], "cancelled")
            self.assertEqual(pey(9000).status_code, 400)
            self.assertEqual(len(list(D.collection("auction_bids").where("lot", "==", no).stream())), n)   # the record is kept
            self.assertNotIn(lid, self.shown()[1])
            self.assertNotIn(no, [x["id"] for x in self.c.get("/auction").get_json()["items"]])
            self.assertEqual(self.c.post("/auction/remind").status_code, 200)
            self.assertEqual(self.c.get("/auction/mine", headers=who("u3")).status_code, 200)
            self.assertEqual(self.c.get("/market/admin/listings", headers=boss).status_code, 200)

    def test_the_collection_work_is_kept_for_its_seller_alone(self):
        h, lid = self.ask()
        col = "c" * 16
        self.assertEqual(self.c.post("/market/listing", headers=h, json={"id": lid, "col": col}).get_json()["item"]["col"], col)
        self.c.post("/market/listing", headers=who("boss", True), json={"id": lid, "col": "d" * 16})
        row = next(x for x in self.c.get("/market/me", headers=h).get_json()["listings"] if x["id"] == lid)
        self.assertEqual(row["col"], col)
        row = next(x for x in self.c.get("/market/admin/listings", headers=who("boss", True)).get_json()["items"] if x["id"] == lid)
        self.assertNotIn("col", row)

    def test_a_bidder_accepts_new_rules_with_their_next_pey(self):
        old = {"name": "Eski Üye", "phone": "+905321112233", "email": "u8@example.com", "rules": 1}
        L.DB.collection("auction_bidders").document("u8").set(old)
        me = self.c.get(f"/auction/l/{self.lid}/me", headers=who("u8")).get_json()
        self.assertEqual((me["me"]["profile"], me["name"]), (False, "Eski Üye"))
        self.assertEqual(self.bid("u8", 50_000).status_code, 400)
        self.assertEqual(self.bid("u8", 50_000, accept=True).status_code, 200)
        self.assertTrue(self.c.get(f"/auction/l/{self.lid}/me", headers=who("u8")).get_json()["me"]["profile"])

    def test_a_published_book_belongs_to_every_admin(self):
        col, boss, other = L.DB.collection("pdf_jobs"), who("boss", True), who("other", True)
        for i, st in (("a" * 12, "published"), ("b" * 12, "review")):
            col.document(i).set({"by": "boss", "status": st, "artist": "A", "title": "T " + st, "at": 1, "book": {"id": "a-" + st, "t": "T"},
                                 "works": [{"id": "w1", "b": "a-" + st, "p": 1, "i": "x"}, {"id": "w2", "b": "a-" + st, "p": 2, "i": "y"}]})

        def jobs(h):
            return {j["title"]: j["book"] for j in self.c.get("/pdf/jobs", headers=h).get_json()["jobs"]}
        self.assertEqual(jobs(boss), {"T published": "a-published", "T review": "a-review"})
        self.assertEqual(jobs(other), {"T published": "a-published"})
        self.assertEqual(self.c.get("/pdf/" + "b" * 12, headers=other).status_code, 404)
        self.assertEqual(self.c.get("/pdf/" + "a" * 12, headers=other).get_json()["job"]["book"]["id"], "a-published")
        self.assertEqual(self.c.post("/pdf/" + "a" * 12 + "/edit", headers=other, json={"work": "w1", "t": "Yeni"}).status_code, 200)
        self.assertEqual(self.c.post("/books/a-published/work", headers=other, json={"work": "w2", "remove": True}).status_code, 200)
        self.assertEqual([(w["id"], w.get("t")) for w in col.document("a" * 12).get().to_dict()["works"]], [("w1", "Yeni")])
        for h, b, want in ((other, "a-review", 404), (who("u1"), "a-published", 403), (other, "a-published", 200)):
            self.assertEqual(self.c.post(f"/books/{b}/delete", headers=h).status_code, want)
        self.assertFalse(col.document("a" * 12).get().exists)

    def test_book_list_pdf_is_for_admins(self):
        self.assertEqual(self.c.post("/pdf/list", headers=who("u1"), json={"books": [{"artist": "A"}]}).status_code, 403)
        self.assertEqual(self.c.post("/pdf/list", headers=who("boss", True), json={"books": []}).status_code, 400)

    def test_a_price_below_the_sellers_needs_their_word(self):
        boss, other = who("boss", True), who("other", True)
        h, lid = self.ask()
        doc, now = L.DB.collection("market_listings").document(lid), int(time.time())
        save = lambda who_, v: self.c.post("/market/listing", headers=who_, json={"id": lid, "ask_price": v})
        send = lambda: self.c.post(f"/market/listing/{lid}/status", headers=h, json={"status": "pending"})
        say = lambda who_=h, **k: self.c.post(f"/market/listing/{lid}/offer", headers=who_, json=k)
        ok = lambda p, ends=now + 3 * 86400: self.c.post(f"/market/admin/approve/{lid}", headers=boss, json={"start_price": p, "ends": ends})
        save(h, "")
        self.assertEqual(send().status_code, 400)                       # the price they want comes first
        self.assertEqual(save(h, "50.000").get_json()["item"]["ask_price"], 50_000)
        save(boss, "1")                                                 # only the seller says what they want
        self.assertEqual(send().status_code, 200)
        self.assertEqual(doc.get().to_dict()["ask_price"], 50_000)
        row = next(x for x in self.c.get("/market/admin/listings", headers=boss).get_json()["items"] if x["id"] == lid)
        self.assertEqual((row["ask_price"], row["offer"]), (50_000, None))
        self.assertEqual(self.c.post("/auction/admin/lot", headers=boss, json={"listing": lid, "no": "77", "start_price": 40_000,
                                     "starts": now, "ends": now + 86400}).status_code, 400)   # nor by the other way
        self.assertEqual((ok(None).status_code, ok(40_000, now - 5).status_code, ok(40_000, now + 90 * 86400).status_code), (400, 400, 400))
        self.assertIs(ok(40_000).get_json()["sent"], True)
        self.assertEqual((self.status(lid), lid in self.shown()[1]), ("pending", False))
        self.assertEqual((say(other, accept=True, price=40_000).status_code, say(accept=True, price=45_000).status_code), (404, 400))
        self.assertTrue(say(accept=False, price=40_000).get_json()["item"]["offer"]["declined"])
        self.assertEqual((self.status(lid), say(accept=True, price=40_000).status_code), ("pending", 400))
        ok(45_000)
        doc.update({"offer": dict(doc.get().to_dict()["offer"], at=now - 5 * 86400, ends=now - 2 * 86400 + 600)})   # answered two days late
        lot = L.DB.collection("auction_lots").document(say(accept=True, price=45_000).get_json()["lot"]).get().to_dict()
        self.assertEqual((self.status(lid), lot["start_price"], lot["ends"], lot["by"]), ("auction", 45_000, now + 86400 + 600, "boss"))
        self.assertIsNone(doc.get().to_dict()["offer"])
        pub = self.c.get(f"/market/l/{lid}", headers=who("u3")).get_json()["item"]
        self.assertFalse({"ask_price", "offer"} & set(pub))
        lid2 = next(x.id for x in L.DB.collection("auction_lots").stream() if x.to_dict()["listing"] == lid)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=boss, json={"id": lid2, "start_price": 100}).status_code, 400)
        h, lid = self.ask()                                             # at the seller's price or above it opens at once
        send()
        self.assertEqual((ok(1_000).status_code, self.status(lid)), (200, "auction"))

    def test_without_a_pey_the_work_goes_back_to_its_seller(self):
        h, lid = self.ask()
        boss, doc = who("boss", True), L.DB.collection("market_listings").document(lid)
        send = lambda: self.c.post(f"/market/listing/{lid}/status", headers=h, json={"status": "pending"}).status_code
        self.assertEqual(send(), 200)
        lot = self.c.post(f"/market/admin/approve/{lid}", headers=boss, json={"start_price": 2000, "ends": int(time.time()) + 3600}).get_json()["lot"]
        self.assertIn(lid, self.shown()[1])
        L.DB.collection("auction_lots").document(lot).update({"ends": int(time.time()) - 5})
        L.BUCKET.store.pop("state/market.v6.json")
        self.assertEqual(self.shown()[1][lid]["status"], "unsold")      # whoever looks first settles it
        d = doc.get().to_dict()
        self.assertEqual((d["status"], d["ask_price"], d["offer"], bool(d["unsold"])), ("draft", None, None, True))
        self.assertEqual(L.DB.collection("auction_lots").document(lot).get().to_dict()["status"], "unsold")
        self.assertIn("Eseriniz satılmadı: Nuri İyem · Portre", [x[1] for x in self.sent])
        me = next(x for x in self.c.get("/market/me", headers=h).get_json()["listings"] if x["id"] == lid)
        self.assertEqual((me["status"], bool(me["unsold"])), ("draft", True))
        # everyone finds it among the finished auctions as not sold, in the form it was offered; changes made later stay private
        pub = lambda: self.shown()[1].get(lid)
        self.assertEqual((pub()["status"], pub()["auction"]["status"], pub()["title"]), ("unsold", "unsold", "Portre"))
        self.assertFalse(self.PRICED & self.keys(pub()))
        for p in ("p1", "p9"):
            L.BUCKET.blob(f"market/{lid}/{p}.jpg").upload_from_string(b"x", content_type="image/jpeg")
        doc.update({"photos": doc.get().to_dict()["photos"] + [{"id": "p9", "w": 1, "h": 1}]})   # added after the auction
        img = lambda p, u={}: self.c.get(f"/market/img/{lid}/{p}", headers=u).status_code
        self.assertEqual((img("p1"), img("p9", h)), (200, 200))
        self.assertNotEqual(img("p9"), 200)
        self.c.post("/market/listing", headers=h, json={"id": lid, "title": "Yeni ad"})
        for u in ({}, who("u3")):
            r = self.c.get(f"/market/l/{lid}", headers=u)
            self.assertEqual((r.status_code, r.get_json()["item"]["status"], r.get_json()["item"]["title"]), (200, "unsold", "Portre"))
            self.assertFalse({"ask_price", "offer", "uid"} & set(r.get_json()["item"]))
        self.assertEqual(self.c.get(f"/market/l/{lid}", headers=h).get_json()["item"]["status"], "draft")
        self.assertEqual(send(), 400)                                   # a new price first
        self.c.post("/market/listing", headers=h, json={"id": lid, "ask_price": 1500})
        self.assertEqual((send(), doc.get().to_dict()["unsold"]), (200, None))
        self.assertEqual(pub()["status"], "unsold")                     # until it is in auction again
        r = self.c.post(f"/market/admin/approve/{lid}", headers=who("boss", True), json={"start_price": 1500, "ends": int(time.time()) + 3600})
        self.assertEqual((r.status_code, pub()["status"]), (200, "auction"))
        self.assertEqual(self.c.delete(f"/market/listing/{lid}", headers=who("boss", True)).status_code, 200)
        self.assertIsNone(pub())

    def test_a_seller_must_add_a_video(self):
        h, lid = self.ask()
        L.DB.collection("market_listings").document(lid).update({"videos": []})
        r = self.c.post(f"/market/listing/{lid}/status", headers=h, json={"status": "pending"})
        self.assertEqual((r.status_code, "video" in r.get_json()["error"]), (400, True))

    def test_admins_see_every_member(self):
        h, _ = self.ask()
        self.c.get("/market/me?since=1700000100", headers=who("u5"))
        L.DB.collection("users").document("old").set({"fav": [], "at": 1_700_000_000_000})
        self.assertEqual(self.c.get("/market/admin/members", headers=h).status_code, 403)
        rows = {r["uid"]: r for r in self.c.get("/market/admin/members", headers=who("boss", True)).get_json()["members"]}
        self.assertEqual(rows["u5"]["first"], 1_700_000_100)
        self.assertEqual((rows["u5"]["email"], rows["u1"]["name"], rows["u1"]["seller"], rows["old"]["last"]),
                         ("u5@example.com", self.ME["name"], "verified", 1_700_000_000))
        self.c.delete("/market/me", headers=who("u5"))
        rows = {r["uid"] for r in self.c.get("/market/admin/members", headers=who("boss", True)).get_json()["members"]}
        self.assertNotIn("u5", rows)

    def test_a_new_account_shows_before_its_email_is_confirmed(self):
        new, boss = {"Authorization": "Bearer dev:u6:new"}, who("boss", True)
        row = lambda: {r["uid"]: r for r in self.c.get("/market/admin/members", headers=boss).get_json()["members"]}.get("u6")
        self.assertEqual(self.c.post("/market/hello").status_code, 403)
        self.assertEqual(self.c.post("/market/hello?since=1700000100", headers=new).status_code, 200)
        self.assertEqual((row()["email"], row()["first"], row()["unconfirmed"]), ("u6@example.com", 1_700_000_100, True))
        for path in ("/market/me", "/market/admin/members"):       # it opens nothing
            self.assertEqual(self.c.get(path, headers=new).status_code, 403)
        self.assertFalse(self.c.get("/market", headers=new).get_json()["prices"])
        self.assertEqual(self.c.post("/market/hello", headers=who("u6")).status_code, 200)
        self.assertEqual((row()["first"], row()["unconfirmed"]), (1_700_000_100, False))

    def test_a_book_row_holds_one_artist(self):
        import booklist
        rows = booklist.rows_of([{"artist": a, "title": str(i), "year": i} for a, n in (("B", 1), ("A", 4), ("C", 3)) for i in range(n)])
        self.assertEqual([(r[0]["artist"], len(r), more) for r, more in rows], [("A", 3, False), ("A", 1, True), ("B", 1, False), ("C", 3, False)])

    def test_kdv(self):
        self.assertEqual([R.with_kdv(n) for n in (10_000, 1, 37_500)], [12_000, 1, 45_000])

    def test_sellers_are_approved_before_their_works(self):
        me, boss = "member000009", who("boss", True)
        h = who(me)
        ap = lambda **k: self.c.post("/market/apply", headers=h, json=k)
        self.assertEqual(ap(name="Galeri").status_code, 400)   # details first
        self.c.post("/market/profile", headers=h, json=self.ME)
        work = lambda: self.c.post("/market/listing", headers=h, json={"artist": "A", "title": "B"}).status_code
        self.assertEqual(work(), 400)
        self.assertEqual(ap(name="").status_code, 400)
        self.assertEqual(ap(name="Galeri").get_json()["seller"]["status"], "pending")
        self.assertEqual(work(), 400)
        self.assertIn(me, [x["uid"] for x in self.c.get("/market/admin/listings", headers=boss).get_json()["applied"]])
        turn = lambda st, by=boss, **k: self.c.post(f"/market/admin/seller/{me}", headers=by, json=dict(k, status=st)).status_code
        self.assertEqual(turn("verified", h), 403)
        self.sent.clear()
        self.assertEqual(turn("rejected", note="Eksik bilgi"), 200)
        self.assertEqual(self.sent, [])   # reject does not e-mail
        self.assertEqual(work(), 400)
        self.assertEqual(ap(name="Galeri").status_code, 200)   # may ask again
        self.sent.clear()
        self.assertEqual(turn("verified"), 200)
        self.assertEqual(self.sent, [(f"{me}@example.com", "Satıcı başvurunuz onaylandı")])
        self.assertEqual(work(), 200)
        self.sent.clear()
        self.assertEqual(turn("verified", plan="pro"), 200)   # already verified: no second mail
        self.assertEqual(self.sent, [])
        self.assertEqual(ap(name="Galeri").status_code, 400)
        # a work left waiting by someone who is no longer an approved seller cannot be approved
        lid = "00000000000000f9"
        L.DB.collection("market_listings").document(lid).set({"uid": "u-none", "status": "pending", "artist": "A", "photos": [{"id": "p1"}]})
        r = self.c.post(f"/market/admin/approve/{lid}", headers=boss, json={"start_price": 1000, "ends": int(time.time()) + 3600})
        self.assertEqual(r.status_code, 400)
        L.DB.collection("market_listings").document(lid).delete()

    def test_seller_approval_mail_failure_does_not_undo_approval(self):
        import mailer
        me, boss, h = "member000012", who("boss", True), who("member000012")
        self.c.post("/market/profile", headers=h, json=self.ME)
        self.c.post("/market/apply", headers=h, json={"name": "Atölye"})
        was = mailer.seller_approved
        mailer.seller_approved = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("smtp down"))
        try:
            r = self.c.post(f"/market/admin/seller/{me}", headers=boss, json={"status": "verified"})
            self.assertEqual((r.status_code, r.get_json()["seller"]["status"]), (200, "verified"))
        finally:
            mailer.seller_approved = was
        # SMTP unset: real send() returns False; approval still sticks and nothing is recorded
        self.c.post(f"/market/admin/seller/{me}", headers=boss, json={"status": "pending"})
        ready_was, send_was = mailer.ready, mailer.send
        mailer.ready, mailer.send = (lambda: False), self._send
        self.sent.clear()
        try:
            r = self.c.post(f"/market/admin/seller/{me}", headers=boss, json={"status": "verified"})
            self.assertEqual((r.status_code, r.get_json()["seller"]["status"]), (200, "verified"))
            self.assertEqual(self.sent, [])
        finally:
            mailer.ready, mailer.send = ready_was, send_was

    def test_branded_verify_email_is_sent_by_the_service(self):
        import auth_mail, mailer
        new = {"Authorization": "Bearer dev:newbie:new"}   # unconfirmed password account
        # already verified: no mail, honest response
        r = self.c.post("/auth/verify-email", headers=who("u1"), json={})
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True, "sent": False, "already": True}))
        # SMTP off: must not claim success
        ready_was, oob_was = mailer.ready, auth_mail.oob_link
        mailer.ready = lambda: False
        try:
            r = self.c.post("/auth/verify-email", headers=new, json={"continueUrl": "https://1622art.com/"})
            self.assertEqual(r.status_code, 400)
            self.assertIn("gönderilemiyor", r.get_json()["error"])
        finally:
            mailer.ready = ready_was
        # SMTP on + minted link: branded verify mail goes out once
        auth_mail._LAST.clear()
        mailer.ready = lambda: True
        auth_mail.oob_link = lambda *a, **k: "https://1622art.com/?mode=verifyEmail&oobCode=test"
        self.sent.clear()
        try:
            r = self.c.post("/auth/verify-email", headers=new, json={"continueUrl": "https://evil.example/"})
            self.assertEqual((r.status_code, r.get_json()), (200, {"ok": True, "sent": True}))
            self.assertEqual(self.sent, [("newbie@example.com", "E-posta adresinizi doğrulayın")])
            # continueUrl must stay on 1622art.com
            got = []
            auth_mail.oob_link = lambda kind, email, cont: got.append(cont) or "https://1622art.com/?mode=verifyEmail&oobCode=x"
            auth_mail._LAST.clear()
            self.c.post("/auth/verify-email", headers=new, json={"continueUrl": "https://evil.example/phish"})
            self.assertEqual(got, ["https://1622art.com/"])
            # throttle: immediate resend fails without a second mail
            self.sent.clear()
            r = self.c.post("/auth/verify-email", headers=new, json={})
            self.assertEqual(r.status_code, 400)
            self.assertEqual(self.sent, [])
        finally:
            mailer.ready, auth_mail.oob_link = ready_was, oob_was
            auth_mail._LAST.clear()

    def test_oauth_held_for_branded_confirm_not_welcome(self):
        """New Google/Apple memberships are held until the branded confirm link; existing members stay open."""
        import auth_mail, mailer
        g = {"Authorization": "Bearer dev:guser:google"}
        # password member: skipped (they get verify-email instead)
        r = self.c.post("/auth/oauth-verify", headers=who("u1"), json={})
        self.assertEqual(r.get_json().get("skipped"), "not_oauth")
        self.assertEqual(self.sent, [])
        ready_was = mailer.ready
        mailer.ready = lambda: True
        auth_mail._LAST.clear()
        self.sent.clear()
        try:
            r = self.c.post("/auth/oauth-verify", headers=g, json={"continueUrl": "https://1622art.com/l/?abcdef"})
            self.assertEqual(r.status_code, 200)
            body = r.get_json()
            self.assertEqual((body.get("ok"), body.get("sent"), body.get("pending")), (True, True, True))
            self.assertEqual(self.sent, [("guser@example.com", "E-posta adresinizi doğrulayın")])
            row = L.DB.collection("market_seen").document("guser").get().to_dict()
            self.assertTrue(row.get("oauth_pending"))
            self.assertFalse(row.get("welcome_sent"))
            # held: bidding-style calls without unconfirmed are denied; status reports pending from Firestore
            self.assertEqual(self.c.get(f"/auction/l/{self.lid}/me", headers=g).status_code, 403)
            self.assertEqual(self.c.get("/auth/status", headers=g).get_json(), {"pending": True})
            self.assertTrue(auth_mail.is_held("guser"))
            # confirm link opens the membership; is_held follows Firestore (no process cache)
            code = auth_mail.sign_confirm("guser", "guser@example.com")
            r = self.c.post("/auth/confirm", json={"code": code})
            self.assertEqual((r.status_code, r.get_json().get("ok")), (200, True))
            row = L.DB.collection("market_seen").document("guser").get().to_dict()
            self.assertFalse(row.get("oauth_pending"))
            self.assertTrue(row.get("oauth_confirmed"))
            self.assertFalse(auth_mail.is_held("guser"))
            self.assertEqual(self.c.get("/auth/status", headers=g).get_json(), {"pending": False})
            # existing member with welcome_sent: never locked, no new mail
            L.DB.collection("market_seen").document("oldg").set({"welcome_sent": 1_700_000_000, "email": "oldg@example.com"})
            self.sent.clear()
            old = {"Authorization": "Bearer dev:oldg:google"}
            r = self.c.post("/auth/oauth-verify", headers=old, json={})
            self.assertEqual(r.get_json(), {"ok": True, "sent": False, "pending": False, "already": True})
            self.assertEqual(self.sent, [])
            self.assertEqual(self.c.get("/auth/status", headers=old).get_json(), {"pending": False})
            # existing Google member like zeynepbaraninfo: hello markers, no welcome_sent — still never locked
            # (welcome was sent outside /auth/welcome). Resend / mistaken oauth-verify must not set pending.
            L.DB.collection("market_seen").document("zeyg").set({
                "email": "zeynepbaraninfo@gmail.com", "first": 1_700_000_100, "last": 1_700_000_200,
                "unconfirmed": False, "admin": False,
            })
            self.sent.clear()
            z = {"Authorization": "Bearer dev:zeyg:google"}
            r = self.c.post("/auth/oauth-verify", headers=z, json={})
            self.assertEqual(r.get_json(), {"ok": True, "sent": False, "pending": False, "already": True})
            self.assertEqual(self.sent, [])
            self.assertFalse(auth_mail.is_held("zeyg"))
            self.assertNotIn("oauth_pending", L.DB.collection("market_seen").document("zeyg").get().to_dict() or {})
            self.assertEqual(self.c.get("/auth/status", headers=z).get_json(), {"pending": False})
            # Signup race: /market/hello lands before /auth/oauth-verify and would have written
            # unconfirmed:false + first via met(). Hello must not do that for new Google accounts, and
            # even a fresh met-shaped row must not skip the hold.
            race = {"Authorization": "Bearer dev:raceg:google"}
            auth_mail._LAST.clear()
            self.sent.clear()
            now = int(time.time())
            r = self.c.post(f"/market/hello?since={now}", headers=race)
            self.assertEqual(r.status_code, 200)
            hello_row = L.DB.collection("market_seen").document("raceg").get().to_dict() or {}
            self.assertEqual(hello_row.get("unconfirmed"), True)
            self.assertNotEqual(hello_row.get("oauth_pending"), True)
            r = self.c.post("/auth/oauth-verify", headers=race, json={"continueUrl": "https://1622art.com/"})
            self.assertEqual((r.status_code, r.get_json().get("pending"), r.get_json().get("sent")), (200, True, True))
            self.assertEqual(self.sent, [("raceg@example.com", "E-posta adresinizi doğrulayın")])
            self.assertTrue(L.DB.collection("market_seen").document("raceg").get().to_dict().get("oauth_pending"))
            # Same race if an older client/path already wrote met()-shaped markers seconds ago
            auth_mail._LAST.clear()
            self.sent.clear()
            fresh = now
            L.DB.collection("market_seen").document("race2").set({
                "email": "race2@example.com", "first": fresh, "last": fresh, "unconfirmed": False, "admin": False,
            })
            r2 = {"Authorization": "Bearer dev:race2:google"}
            self.assertFalse(auth_mail.existing_oauth_member(L.DB.collection("market_seen").document("race2").get().to_dict()))
            r = self.c.post("/auth/oauth-verify", headers=r2, json={})
            self.assertEqual((r.get_json().get("pending"), r.get_json().get("sent")), (True, True))
            self.assertTrue(L.DB.collection("market_seen").document("race2").get().to_dict().get("oauth_pending"))
            # Apple path holds the same way; /auth/welcome still routes here for old clients
            a = {"Authorization": "Bearer dev:auser:apple"}
            auth_mail._LAST.clear()
            self.sent.clear()
            r = self.c.post("/auth/welcome", headers=a, json={})
            self.assertEqual(r.get_json().get("pending"), True)
            self.assertEqual(self.sent, [("auser@example.com", "E-posta adresinizi doğrulayın")])
            self.assertTrue(L.DB.collection("market_seen").document("auser").get().to_dict().get("oauth_pending"))
            # resend while held is allowed after cooldown window is cleared
            auth_mail._LAST.clear()
            self.sent.clear()
            r = self.c.post("/auth/oauth-verify", headers=a, json={})
            self.assertEqual((r.status_code, r.get_json().get("pending"), r.get_json().get("sent")), (200, True, True))
            self.assertEqual(self.sent, [("auser@example.com", "E-posta adresinizi doğrulayın")])
        finally:
            mailer.ready = ready_was
            auth_mail._LAST.clear()

    def test_admins_own_work_waits_too(self):
        h, lid = who("boss", True), L.LISTING2
        doc = L.DB.collection("market_listings").document(lid)
        doc.update({"status": "draft"})
        n = {"start_price": 1000, "ends": int(time.time()) + 3600}
        self.assertEqual(self.c.post(f"/market/admin/approve/{lid}", headers=h, json=n).status_code, 400)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json=dict(n, no="9", starts=int(time.time()), listing=lid)).status_code, 400)
        L.DB.collection("market_listings").document(lid).update({"videos": [{"id": "v1", "size": 9}]})
        self.assertEqual(self.c.post(f"/market/listing/{lid}/status", headers=h, json={"status": "pending"}).status_code, 200)
        self.assertEqual(self.c.post(f"/market/admin/approve/{lid}", headers=h, json=n).status_code, 200)

    def test_sent_back_with_a_note_and_taken_back(self):
        h, lid = self.ask()
        st, back = f"/market/listing/{lid}/status", f"/market/admin/return/{lid}"
        self.c.post(st, headers=h, json={"status": "pending"})
        self.assertEqual(self.c.post("/market/listing", headers=h, json={"id": lid, "title": "X"}).status_code, 400)   # locked while it waits
        self.assertEqual(self.c.delete(f"/market/listing/{lid}/photo/p1", headers=h).status_code, 400)
        self.assertEqual(self.c.post(back, headers=h, json={}).status_code, 403)
        self.assertEqual(self.c.post(back, headers=who("boss", True), json={"note": "Arka yüzün fotoğrafını ekleyin."}).status_code, 200)
        it = next(x for x in self.c.get("/market/me", headers=h).get_json()["listings"] if x["id"] == lid)
        self.assertEqual((it["status"], it["note"]), ("draft", "Arka yüzün fotoğrafını ekleyin."))
        self.assertEqual(self.c.post("/market/listing", headers=h, json={"id": lid, "title": "X"}).status_code, 200)
        it = self.c.post(st, headers=h, json={"status": "pending"}).get_json()["item"]
        self.assertEqual((it["status"], it["note"]), ("pending", ""))
        self.assertEqual(self.c.post(st, headers=h, json={"status": "draft"}).get_json()["item"]["status"], "draft")

    def test_asking_needs_details_a_photo_and_an_open_account(self):
        self.assertIsNone(self.ask("u2", profile=False)[1])
        me = "member000001"
        h, lid = self.ask(me, photos=False)
        go = lambda i: self.c.post(f"/market/listing/{i}/status", headers=h, json={"status": "pending"}).status_code
        self.assertEqual(go(lid), 400)
        ids = [self.ask(me)[1] for _ in range(4)]
        self.assertEqual([go(i) for i in ids], [200, 200, 200, 400])   # three at once
        self.c.post(f"/market/admin/seller/{me}", headers=who("boss", True), json={"status": "suspended"})
        self.assertEqual(self.status(ids[0]), "withdrawn")
        self.assertEqual(go(ids[0]), 400)
        self.assertIsNone(self.ask(me)[1])

    def test_a_members_own_name_is_not_shown_unless_they_choose(self):
        h, lid = self.ask()
        doc = lambda i: L.DB.collection("market_listings").document(i).get().to_dict()
        self.assertEqual(doc(lid)["seller_name"], "")
        row = next(x for x in self.c.get("/market/admin/listings", headers=who("boss", True)).get_json()["items"] if x["id"] == lid)
        self.assertEqual(row["by"], "Ayşe Yılmaz")
        self.c.post("/market/listing", headers=h, json={"id": lid, "seller_name": "Galeri A"})
        self.assertEqual(doc(self.ask()[1])["seller_name"], "Galeri A")

    def test_nobody_edits_a_work_in_auction(self):
        h, url, doc = who("boss", True), f"/market/listing/{L.LISTING}", L.DB.collection("market_listings").document(L.LISTING)
        was, jpg = doc.get().to_dict(), L.BUCKET.blob(f"market/{L.LISTING}/p1.jpg").download_as_bytes()
        for r in (self.c.post("/market/listing", headers=h, json={"id": L.LISTING, "title": "Yeni ad"}), self.c.post(url + "/photo", headers=h, data=jpg),
                  self.c.delete(url + "/photo/p1", headers=h), self.c.post(url + "/video?part=0&of=1", headers=h, data=b"x")):
            self.assertEqual(r.status_code, 400)
        self.assertEqual(doc.get().to_dict(), was)
        lot = lambda **k: self.c.post("/auction/admin/lot", headers=h, json=dict(k, id=self.lid)).status_code
        self.assertEqual((lot(start_price=900_000), lot(no="99"), lot(commission=5), lot(books=[{"id": "b", "t": "x"}])), (400,) * 4)
        L.DB.collection("auction_lots").document(self.lid).update({"reminded": 5})
        self.bid("u1", 50_000, **FIRST)
        for ends in (int(time.time()) + 5 * 86400, int(time.time()) + 900):   # only the closing time moves, by an admin: later, and sooner
            self.assertEqual((lot(ends=ends), self.fresh()["ends"]), (200, ends))
        self.assertFalse(L.DB.collection("auction_lots").document(self.lid).get().to_dict()["reminded"])
        self.assertEqual((lot(ends=int(time.time()) - 5), lot(ends=ends, start_price=5)), (400, 400))
        self.assertEqual(self.c.post("/auction/admin/lot", headers=who("u1"), json={"id": self.lid, "ends": ends + 60}).status_code, 403)
        self.assertEqual(self.c.post(f"/market/admin/deal/{L.LISTING}", headers=h, json={"on": True}).status_code, 400)

    def test_the_collection_record_is_locked_with_its_auction(self):
        import collection
        app = L.make_app()
        collection.register(app, L.member, lambda: L.DB, lambda: L.BUCKET)
        c, h, iid = app.test_client(), who("u1"), "c" * 16
        L.DB.collection("col").document("u1").collection("items").document(iid).set({"title": "Portre", "photos": [], "docs": [{"id": "d" * 16, "name": "Fatura", "ext": "pdf"}]})
        ls = L.DB.collection("market_listings").document("e" * 16)
        edit = lambda **k: c.post("/col/item", headers=h, json=dict(k, id=iid)).status_code
        doc = lambda: c.post(f"/col/item/{iid}/file?kind=doc&name=x", headers=h, data=b"%PDF-1.4").status_code
        cut = lambda: c.delete(f"/col/file/{iid}/{'d' * 16}", headers=h).status_code
        gone = lambda: c.delete(f"/col/item/{iid}", headers=h).status_code
        ls.set({"uid": "u1", "col": iid, "status": "pending"})   # before the auction everything may change
        self.assertEqual((edit(title="Portre 2"), doc()), (200, 200))
        ls.update({"status": "auction"})
        self.assertEqual((edit(title="X"), edit(photo_order=[]), edit(sold="1"), doc(), cut(), gone()), (400,) * 6)
        ls.update({"status": "sold"})
        self.assertEqual((edit(title="X"), edit(sold="1", title="X"), edit(sold="1", sold_price="5"), edit(sold=""), doc(), cut(), gone()),
                         (400, 400, 200, 400, 400, 400, 400))   # the sale itself is noted, once
        ls.update({"status": "draft"})                              # unsold: it is theirs again
        self.assertEqual((edit(title="Y"), cut(), gone()), (200, 200, 200))

    def test_offers_and_fixed_price_sales_are_gone(self):
        self.assertIn(self.c.post(f"/market/l/{L.LISTING}/offer", headers=who("u1"), json={"kind": "buy"}).status_code, (404, 405))
        L.DB.collection("market_listings").document(L.LISTING2).update({"status": "active", "buy_price": 5000})
        self.assertEqual(self.c.get(f"/market/l/{L.LISTING2}").status_code, 404)
        self.assertNotIn("offers", self.c.get("/market/me", headers=who("u1")).get_json())

    def test_question_about_a_work_in_auction_reaches_its_seller(self):
        r = self.c.post(f"/market/l/{L.LISTING}/ask", headers=who("u1"), json={"text": "Belgesi var mı?"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.c.get("/market/me", headers=who("seller")).get_json()["questions"][0]["text"], "Belgesi var mı?")

    def test_only_admins_mark_a_deal_and_visitors_see_the_tag(self):
        url, doc = f"/market/admin/deal/{L.LISTING}", L.DB.collection("market_listings").document(L.LISTING)
        self.assertEqual(self.c.post(url, headers=who("u1"), json={"on": True}).status_code, 403)
        shown = lambda: next(i for i in self.c.get("/market").get_json()["items"] if i["id"] == L.LISTING).get("deal")
        for on in (True, False):   # chosen before the auction, seen in it
            doc.update({"status": "pending"})
            self.assertEqual(self.c.post(url, headers=who("boss", True), json={"on": on}).status_code, 200)
            doc.update({"status": "auction"})
            self.assertEqual(bool(shown()), on)

    # ---------- the details asked for at sign-up
    ME = {"name": "Ayşe Yılmaz", "phone": "0532 111 22 33", "city": "İstanbul", "address": "Örnek Sokak 5, Kadıköy"}

    def test_a_username_belongs_to_one_member(self):
        url, h, h2 = "/market/username", who("u1"), who("u2")
        post = lambda n, w: self.c.post(url, headers=w, json={"username": n})
        for bad in ("", "ab", "a" * 21, "ayşe", "a b c", "...", "admin", "1622.art", "16_22"):
            self.assertEqual(post(bad, h).status_code, 400, bad)
        self.assertEqual(self.c.post(url, json={"username": "ayse"}).status_code, 403)
        self.assertEqual(post("Ayse", h).get_json()["profile"]["username"], "ayse")
        self.assertEqual((post("ayse", h).status_code, post("ayse", h2).status_code), (200, 400))
        self.c.post("/market/profile", headers=h, json=self.ME)                # saving the details keeps it
        self.assertEqual(self.c.get("/market/profile", headers=h).get_json()["profile"]["username"], "ayse")
        self.assertEqual(post("ayse.y", h).status_code, 200)                   # changed: the old one is free
        self.assertEqual(post("ayse", h2).status_code, 200)
        self.assertEqual(self.c.delete("/market/me", headers=h2).status_code, 200)
        self.assertEqual(post("ayse", h).status_code, 200)
        self.assertEqual(post("1622art", who("boss", True)).status_code, 200)

    def test_profile_is_checked_private_and_deleted(self):
        url, h = "/market/profile", who("u1")
        self.assertIsNone(self.c.get(url, headers=h).get_json()["profile"])
        self.assertEqual(self.c.get(url).status_code, 403)
        for bad in ({"name": "Ayşe"}, {"phone": "123"}, {"city": ""}, {"address": "kısa"}):
            self.assertEqual(self.c.post(url, headers=h, json=dict(self.ME, **bad)).status_code, 400, bad)
        self.assertEqual(self.c.post(url, headers=h, json=self.ME).status_code, 200)
        self.assertEqual(self.c.get(url, headers=h).get_json()["profile"], dict(self.ME, phone="+905321112233", username=""))
        self.assertIsNone(self.c.get(url, headers=who("u2")).get_json()["profile"])
        self.assertEqual(self.c.delete("/market/me", headers=h).status_code, 200)
        self.assertIsNone(self.c.get(url, headers=h).get_json()["profile"])

    def test_first_pey_uses_the_profile_but_still_needs_the_rules(self):
        self.c.post("/market/profile", headers=who("u1"), json=self.ME)
        r = self.c.get(f"/auction/l/{self.lid}/me", headers=who("u1")).get_json()
        self.assertFalse(r["me"]["profile"])
        self.assertEqual((r["name"], r["phone"]), ("Ayşe Yılmaz", "+905321112233"))
        self.assertEqual(self.bid("u1", 50_000).status_code, 400)
        self.assertEqual(self.bid("u1", 50_000, accept=True).status_code, 200)

    def test_admin_sees_every_work_and_members_do_not(self):
        self.assertEqual(self.c.get("/market/admin/listings", headers=who("u1")).status_code, 403)
        L.DB.collection("market_listings").document("00000000000000c3").set({"uid": "u9", "status": "draft", "photos": []})
        rows = {r["id"]: r for r in self.c.get("/market/admin/listings", headers=who("boss", True)).get_json()["items"]}
        self.assertEqual({L.LISTING, L.LISTING2, "00000000000000c3"} - set(rows), set())
        self.assertEqual((rows[L.LISTING]["lot"]["id"], rows["00000000000000c3"]["uid"]), (self.lid, "u9"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
