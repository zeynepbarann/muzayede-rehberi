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

    def test_account_deletion(self):
        self.bid("u1", 50_000, **FIRST)
        self.assertEqual(self.c.delete("/market/me", headers=who("u1")).status_code, 400)      # leading an open lot
        self.bid("u2", 60_000, **FIRST)
        self.assertEqual(self.c.delete("/market/me", headers=who("u1")).status_code, 200)
        self.assertFalse(L.DB.collection("auction_bidders").document("u1").get().exists)


if __name__ == "__main__":
    unittest.main(verbosity=1)
