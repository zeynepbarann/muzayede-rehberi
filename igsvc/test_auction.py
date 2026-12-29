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
        mailer.send = lambda to, subject, *a: self.sent.append((to, subject)) or True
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
            L.DB.collection("auction_bidders").document(f"u{i}").set({"name": "A B", "phone": "+905321112233", "rules": 1,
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

    def test_closing_tells_winner_and_admin_can_mark_sold(self):
        self.bid("u1", 50_000, **FIRST)
        L.DB.collection("auction_lots").document(self.lid).update({"ends": int(time.time()) - 1})
        self.assertEqual(self.bid("u2", 60_000, **FIRST).status_code, 400)
        a = self.c.get("/auction/admin", headers=who("boss", True)).get_json()
        self.assertEqual(a["lots"][0]["status"], "ended")
        self.assertIn(("u1@example.com", "Müzayedeyi kazandınız: Ertuğrul Ateş · Kız Kulesi"), self.sent)
        one = self.c.get(f"/auction/admin/lot/{self.lid}", headers=who("boss", True)).get_json()
        self.assertEqual([(p["name"], p["phone"], p["leader"]) for p in one["people"]], [("Ayşe Yılmaz", "+905321112233", True)])
        self.assertEqual(self.c.get(f"/auction/admin/lot/{self.lid}", headers=who("u1")).status_code, 403)
        r = self.c.post(f"/auction/admin/lot/{self.lid}/status", headers=who("boss", True), json={"status": "sold"})
        self.assertEqual(r.get_json()["lot"]["status"], "sold")
        self.assertEqual(L.DB.collection("market_listings").document(L.LISTING).get().to_dict()["status"], "sold")
        self.assertEqual(self.fresh()["status"], "sold")

    def test_page_sees_the_closing_without_waiting(self):
        self.bid("u1", 50_000, **FIRST)
        self.assertEqual(self.pub()["status"], "live")
        L.DB.collection("auction_lots").document(self.lid).update({"ends": int(time.time()) - 1})
        L.BUCKET.store.pop(f"state/auction/{self.lid}.json")          # as after an admin's change of the closing time
        self.assertEqual(self.fresh()["status"], "ended")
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
        self.assertEqual(self.fresh()["status"], "ended")               # … and is worked out again at once

    def test_listing_is_kept_while_in_auction_and_returned_on_cancel(self):
        ls = L.DB.collection("market_listings").document(L.LISTING)
        self.assertEqual(ls.get().to_dict()["status"], "auction")
        self.assertEqual(self.c.delete(f"/market/listing/{L.LISTING}", headers=who("seller")).status_code, 400)
        self.assertEqual(self.c.get(f"/market/img/{L.LISTING}/p1?s=t").status_code, 200)
        L.DB.collection("market_listings").document(L.LISTING).update({"buy_price": 90_000, "offers": True})
        it = self.c.get(f"/market/l/{L.LISTING}", headers=who("u1")).get_json()["item"]   # its Satış page: no buy now, the way to the lot
        self.assertEqual((it["status"], it["lot"], it["buy_price"], it["offers"]), ("auction", self.lid, None, False))
        r = self.c.post(f"/market/l/{L.LISTING}/offer", headers=who("u1"), json={"kind": "buy"})
        self.assertEqual(r.status_code, 400)                                     # and nobody can buy it past the auction
        r = self.c.post("/auction/admin/lot", headers=who("boss", True), json={"listing": L.LISTING, "no": "15", "start_price": 1000,
                                                                              "starts": 1_700_000_000, "ends": int(time.time()) + 600})
        self.assertEqual(r.status_code, 400)                                    # not twice
        r = self.c.post(f"/auction/admin/lot/{self.lid}/status", headers=who("boss", True), json={"status": "cancelled"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(ls.get().to_dict()["status"], "draft")
        self.assertEqual(self.c.get("/auction").get_json()["items"], [])

    def test_admin_checks(self):
        h = who("boss", True)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=who("u1"), json={}).status_code, 403)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json={"id": self.lid, "ig_url": "http://evil.example"}).status_code, 400)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json={"id": self.lid, "ends": int(time.time()) - 5}).status_code, 400)
        self.bid("u1", 50_000, **FIRST)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json={"id": self.lid, "start_price": 10}).status_code, 400)
        self.assertEqual(self.c.post("/auction/admin/lot", headers=h, json={"id": self.lid, "ends": int(time.time()) + 7200}).status_code, 200)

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
        self.assertEqual(self.c.post(url + "?part=0&of=2", headers=who("u1"), data=pieces[0]).status_code, 400)   # not theirs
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
        self.assertEqual(self.c.delete(f"/market/listing/{lid}/video/{vid}", headers=h).status_code, 400)          # kept while in auction
        self.c.post(f"/auction/admin/lot/{lot['id']}/status", headers=h, json={"status": "cancelled"})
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
        self.assertEqual(r3["lot"]["status"], "ended")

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
            {"status": "reserved", "buy_price": 77_000, "min_offer": 60_000, "offers": True})
        self.c.post("/market/apply", headers=who("x"), json={})   # any change makes the list fresh
        self.c.post(f"/auction/l/{self.lid}/bid", headers=who("u1"), json={"amount": 50_000, "kind": "single", **FIRST})
        ok, rows = self.shown()
        self.assertFalse(ok)
        self.assertEqual(set(rows), {L.LISTING, L.LISTING2})
        self.assertEqual(rows[L.LISTING]["auction"]["id"], self.lid)
        self.assertNotIn("books", self.keys(rows[L.LISTING]))
        self.assertFalse(self.PRICED & self.keys(list(rows.values())))
        ok, rows = self.shown("u2")
        self.assertTrue(ok)
        self.assertEqual((rows[L.LISTING2]["buy_price"], rows[L.LISTING2]["min_offer"]), (77_000, 60_000))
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
        uid = L.DB.collection("market_listings").document(L.LISTING).get().to_dict()["uid"]
        L.DB.collection("market_sellers").document(uid).set({"status": "verified", "name": "1622 art"})
        save = lambda v: self.c.post("/market/listing", headers=who(uid, True), json={"id": L.LISTING, "catalog": v})
        for given, kept in (("yes", "yes"), ("no", "no"), ("<b>", ""), ("yes", "yes")):
            self.assertEqual(save(given).status_code, 200)
            self.assertEqual(self.c.get(f"/market/l/{L.LISTING}").get_json()["item"]["catalog"], kept)
            self.assertEqual(self.shown()[1][L.LISTING]["catalog"], kept)
            self.assertEqual(L.DB.collection("auction_lots").document(self.lid).get().to_dict()["art"]["catalog"], kept)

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
        self.assertEqual(self.c.post(f"/auction/admin/lot/{self.lid}/status", headers=who("boss", True),
                                     json={"status": "sold"}).status_code, 200)
        self.assertEqual(self.shown()[1][L.LISTING]["status"], "sold")
        self.assertFalse(self.PRICED & self.keys(self.shown()[1][L.LISTING]))
        self.assertEqual(self.shown("u2")[1][L.LISTING]["auction"]["cur"], 50_000)
        # drafts and withdrawn works are never listed
        self.assertNotIn(L.LISTING2, self.shown("u2")[1])

    def test_public_market_exposes_previous_ig_links(self):
        doc = L.DB.collection("market_listings").document(L.LISTING2)
        doc.update({"status": "active", "ig_post": "https://www.instagram.com/p/OLDPOST1/", "ig_url": "-"})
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

    def test_publish_does_not_open_a_lot(self):
        h, lid = who("boss", True), L.LISTING2
        L.DB.collection("market_listings").document(lid).update({"status": "draft", "buy_price": 5000, "offers": True})
        n = len(list(L.DB.collection("auction_lots").stream()))
        r = self.c.post(f"/market/listing/{lid}/status", headers=h, json={"status": "active"})
        self.assertEqual((r.status_code, r.get_json()["item"]["status"]), (200, "active"))
        self.assertEqual(self.c.get(f"/market/l/{lid}").get_json()["item"]["status"], "active")   # nor does opening its page
        self.assertEqual(len(list(L.DB.collection("auction_lots").stream())), n)

    def test_seller_starts_an_auction_with_a_chosen_closing_time(self):
        import auction
        h, lid, ends = who("boss", True), L.LISTING2, int(time.time()) + 36 * 3600
        url = f"/market/listing/{lid}/auction"
        L.DB.collection("market_listings").document(lid).update({
            "status": "active", "buy_price": 5000, "ig_post": "https://www.instagram.com/p/ExistingSale/", "ig_media_id": "igmedia1"})
        opened, prev = [], auction._hooks.get("on_lot_open")
        auction._hooks["on_lot_open"] = lambda x: opened.append(x)
        try:
            for bad in ({"ends": ends}, {"start_price": "4.000"}, {"start_price": 4000, "ends": int(time.time()) - 60},
                        {"start_price": 4000, "ends": ends + 90 * 86400}):
                self.assertEqual(self.c.post(url, headers=h, json=bad).status_code, 400, bad)
            self.assertNotEqual(self.c.post(url, headers=who("u1"), json={"start_price": 1, "ends": ends}).status_code, 200)
            r = self.c.post(url, headers=h, json={"start_price": "4.000", "ends": ends})
        finally:
            auction._hooks["on_lot_open"] = prev
        self.assertEqual(r.status_code, 200, r.get_json())
        b = r.get_json()
        self.assertEqual((b["item"]["status"], b["item"]["lot"]), ("auction", b["lot"]))
        self.assertEqual(opened, [])   # not posted to Instagram from here
        lot = L.DB.collection("auction_lots").document(b["lot"]).get().to_dict()
        self.assertEqual((lot["start_price"], lot["ends"], lot["status"], lot["ig_post"], lot["ig_media_id"]),
                         (4000, ends, "live", "https://www.instagram.com/p/ExistingSale/", "igmedia1"))
        self.assertTrue(str(lot["no"]).isdigit())
        self.assertEqual(self.c.post(url, headers=h, json={"start_price": 4000, "ends": ends}).status_code, 400)

    def offer(self, **k):
        """A seller who is not an admin gets an offer on a published work."""
        lid = "00000000000000d4"
        L.DB.collection("market_listings").document(lid).set({"uid": "u9", "status": "active", "offers": True, "photos": [{"id": "p1"}],
                                                              "artist": "A", "title": "T", "seller_name": "Galeri"})
        r = self.c.post(f"/market/l/{lid}/offer", headers=who("u1"), json=dict({
            "kind": "offer", "amount": 900, "name": "Ayşe Yılmaz", "tc": "10000000146", "address": "Örnek Sokak 5, Kadıköy",
            "city": "İstanbul", "phone": "0532 111 22 33", "consent": True}, **k))
        self.assertEqual(r.status_code, 200, r.get_json())
        return lid, r.get_json()["id"]

    def inbox(self, oid):
        return next(o for o in self.c.get("/market/admin/listings", headers=who("boss", True)).get_json()["offers"] if o["id"] == oid)

    def test_admins_get_other_sellers_offers_without_contact_details(self):
        _, oid = self.offer(admins=True)
        o = self.inbox(oid)
        self.assertEqual((o["amount"], o["contact"]), (900, {"name": "Ayşe Yılmaz", "city": "İstanbul"}))
        _, old = self.offer_again()
        self.assertEqual(self.inbox(old)["contact"], {})   # agreed to the older wording: seller only

    def offer_again(self):
        for x in L.DB.collection("market_offers").stream():
            x.reference.update({"status": "withdrawn"})
        return self.offer()

    def test_admin_can_answer_an_offer_and_others_cannot(self):
        lid, oid = self.offer(admins=True)
        url = f"/market/offer/{oid}/decide"
        self.assertEqual(self.c.post(url, headers=who("u2"), json={"decision": "accept"}).status_code, 404)
        r = self.c.post(url, headers=who("boss", True), json={"decision": "accept"}).get_json()["offer"]
        self.assertEqual((r["status"], r["contact"]), ("accepted", {"name": "Ayşe Yılmaz", "city": "İstanbul"}))
        self.assertEqual(L.DB.collection("market_listings").document(lid).get().to_dict()["status"], "reserved")
        full = next(o for o in self.c.get("/market/me", headers=who("u9")).get_json()["offers"] if o["id"] == oid)
        self.assertEqual(full["contact"]["phone"], "+905321112233")   # the seller gets them

    def test_no_auction_while_an_offer_waits_and_no_accept_during_one(self):
        lid, oid = self.offer()
        L.DB.collection("market_sellers").document("u9").set({"status": "verified", "name": "Galeri"})
        go = lambda: self.c.post(f"/market/listing/{lid}/auction", headers=who("u9"), json={"start_price": 100, "ends": int(time.time()) + 3600})
        self.assertEqual(go().status_code, 400)
        L.DB.collection("market_listings").document(lid).update({"status": "auction"})
        self.assertEqual(self.c.post(f"/market/offer/{oid}/decide", headers=who("u9"), json={"decision": "accept"}).status_code, 400)
        L.DB.collection("market_listings").document(lid).update({"status": "active"})
        self.assertEqual(self.c.post(f"/market/offer/{oid}/decide", headers=who("u9"), json={"decision": "decline"}).status_code, 200)
        self.assertEqual(go().status_code, 200)

    def test_only_admins_mark_a_deal_and_visitors_see_the_tag(self):
        url = f"/market/admin/deal/{L.LISTING}"
        self.assertEqual(self.c.post(url, headers=who("u1"), json={"on": True}).status_code, 403)
        shown = lambda: next(i for i in self.c.get("/market").get_json()["items"] if i["id"] == L.LISTING).get("deal")
        for on in (True, False):
            self.assertEqual(self.c.post(url, headers=who("boss", True), json={"on": on}).status_code, 200)
            self.assertEqual(bool(shown()), on)

    # ---------- the details asked for at sign-up
    ME = {"name": "Ayşe Yılmaz", "phone": "0532 111 22 33", "city": "İstanbul", "address": "Örnek Sokak 5, Kadıköy"}

    def test_profile_is_checked_private_and_deleted(self):
        url, h = "/market/profile", who("u1")
        self.assertIsNone(self.c.get(url, headers=h).get_json()["profile"])
        self.assertEqual(self.c.get(url).status_code, 403)
        for bad in ({"name": "Ayşe"}, {"phone": "123"}, {"city": ""}, {"address": "kısa"}):
            self.assertEqual(self.c.post(url, headers=h, json=dict(self.ME, **bad)).status_code, 400, bad)
        self.assertEqual(self.c.post(url, headers=h, json=self.ME).status_code, 200)
        self.assertEqual(self.c.get(url, headers=h).get_json()["profile"], dict(self.ME, phone="+905321112233"))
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

    def test_becoming_a_seller_takes_phone_and_address_from_the_profile(self):
        go = lambda: self.c.post("/market/apply", headers=who("u1"), json={"name": "Galeri A"})
        self.assertEqual(go().status_code, 400)
        self.c.post("/market/profile", headers=who("u1"), json=self.ME)
        s = go().get_json()["seller"]
        self.assertEqual((s["status"], s["name"], s["phone"], s["address"]),
                         ("pending", "Galeri A", "+905321112233", self.ME["address"]))
        self.c.post("/market/profile", headers=who("u1"), json=dict(self.ME, city="Ankara"))
        s = L.DB.collection("market_sellers").document("u1").get().to_dict()
        self.assertEqual((s["city"], s["status"], s["name"]), ("Ankara", "pending", "Galeri A"))

    def test_admin_sees_every_work_and_members_do_not(self):
        self.assertEqual(self.c.get("/market/admin/listings", headers=who("u1")).status_code, 403)
        L.DB.collection("market_listings").document("00000000000000c3").set({"uid": "u9", "status": "draft", "photos": []})
        rows = {r["id"]: r for r in self.c.get("/market/admin/listings", headers=who("boss", True)).get_json()["items"]}
        self.assertEqual({L.LISTING, L.LISTING2, "00000000000000c3"} - set(rows), set())
        self.assertEqual((rows[L.LISTING]["lot"]["id"], rows["00000000000000c3"]["uid"]), (self.lid, "u9"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
