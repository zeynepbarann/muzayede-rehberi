"""Tests for Müzayede → Instagram automation (ig_muzayede.py). All Graph calls are mocked; nothing reaches Meta."""
import io, sys, threading, time, unittest
from unittest import mock

from PIL import Image

import auction_local as L
import ig_muzayede as igm


def who(uid, admin=False):
    return {"Authorization": f"Bearer dev:{uid}" + (":admin" if admin else "")}


FIRST = {"name": "Ayşe Yılmaz", "phone": "0532 111 22 33", "accept": True}


class FakeGraph:
    """Stand-in for Instagram Graph: remembers containers and publishes without a network."""

    def __init__(self):
        self.containers, self.published, self.comments, self.n = {}, [], [], 0
        self.up, self.log, self.delete_error = {}, [], None   # comments still on the post; what happened, in order

    def gpost(self, path, **data):
        self.n += 1
        cid = f"c{self.n}"
        if path.endswith("/media"):
            self.containers[cid] = dict(data, status_code="FINISHED")
            return {"id": cid}
        if path.endswith("/media_publish"):
            mid = f"m{self.n}"
            self.published.append({"id": mid, "creation_id": data.get("creation_id"), "path": path})
            return {"id": mid}
        raise AssertionError(path)

    def graph(self, path, **params):
        if "permalink" in (params.get("fields") or ""):
            mid = path.strip("/")
            return {"permalink": f"https://www.instagram.com/p/{mid}/"}
        cid = path.strip("/")
        return {"status_code": self.containers.get(cid, {}).get("status_code", "FINISHED")}

    def http_post(self, url, data=None, timeout=30, headers=None):
        if "/comments" in url:
            self.comments.append({"url": url, "message": (data or {}).get("message", "")})
            r = mock.Mock()
            r.status_code = 200
            r.headers = {"content-type": "application/json"}
            cid = f"cm{len(self.comments)}"
            self.up[cid] = self.comments[-1]["message"]
            self.log.append(("post", cid))
            r.json.return_value = {"id": cid}
            return r
        raise AssertionError(url)

    def http_delete(self, url, params=None, timeout=30):
        cid = url.rsplit("/", 1)[1]
        r = mock.Mock()
        r.headers = {"content-type": "application/json"}
        if self.delete_error:
            r.status_code = 400
            r.json.return_value = {"error": self.delete_error}
            return r
        del self.up[cid]
        self.log.append(("delete", cid))
        r.status_code = 200
        r.json.return_value = {"success": True}
        return r


class IgMuzayede(unittest.TestCase):
    def setUp(self):
        L.seed()
        # second photo so carousel has ≥2 pieces without a cover
        from PIL import Image as Im
        b = io.BytesIO()
        Im.new("RGB", (800, 900), (200, 180, 160)).save(b, "JPEG")
        L.BUCKET.blob(f"market/{L.LISTING}/p2.jpg").upload_from_string(b.getvalue())
        L.DB.collection("market_listings").document(L.LISTING).update({
            "photos": [{"id": "p1", "w": 1200, "h": 1400}, {"id": "p2", "w": 800, "h": 900}]})

        self.fg = FakeGraph()
        igm._http = mock.Mock()
        igm._http.post = self.fg.http_post
        igm._http.delete = self.fg.http_delete
        self.app = L.make_app()
        import auction
        auction._hooks["on_lot_open"] = igm.on_lot_open
        auction._hooks["on_pey"] = igm.on_pey
        auction._hooks["on_sold"] = igm.on_sold
        auction._hooks["on_last_day"] = igm.on_last_day
        igm.register(
            self.app, db=lambda: L.DB, bucket=lambda: L.BUCKET,
            site_conn=lambda: {"tok": "secret", "igId": "ig99", "igUser": "1622art.tr", "plain": "tok"},
            graph=self.fg.graph, gpost=self.fg.gpost, tok=lambda c: "tok",
            img_door="https://img.test", self_url="http://localhost:8790", auto_key="test-auto", kick=False)
        self.c = self.app.test_client()
        self._wait = igm.PEY_STORY_WAIT
        igm.PEY_STORY_WAIT = 0.15
        self._kick, self._self = igm._kick, igm._self_url

    def tearDown(self):
        igm.PEY_STORY_WAIT = self._wait
        igm._kick, igm._self_url = self._kick, self._self
        import auction
        auction._hooks["on_lot_open"] = None
        auction._hooks["on_pey"] = None
        auction._hooks["on_sold"] = None
        auction._hooks["on_last_day"] = None

    def open_lot(self, share=True, ig_url=""):
        now = int(time.time())
        r = self.c.post("/auction/admin/lot", headers=who("boss", True), json={
            "listing": L.LISTING, "no": "31", "start_price": 50000, "starts": now - 60, "ends": now + 3600,
            "ig_share": share, "ig_url": ig_url})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()["lot"]["id"]

    def wait_until(self, pred, timeout=3.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if pred():
                return True
            time.sleep(0.05)
        return pred()

    def test_lot_open_publishes_carousel_without_story(self):
        lid = self.open_lot(share=True)
        self.assertTrue(self.wait_until(
            lambda: (L.DB.collection("auction_lots").document(lid).get().to_dict() or {}).get("ig_open_story"), timeout=5))
        d = L.DB.collection("auction_lots").document(lid).get().to_dict()
        self.assertTrue(d.get("ig_post", "").startswith("https://www.instagram.com/"))
        self.assertTrue(d.get("ig_media_id", "").startswith("m"))
        self.assertEqual(d.get("ig_open_story"), "skipped")
        self.assertIn("paylaşıldı", d.get("ig_status", ""))
        self.assertNotIn("story", (d.get("ig_status") or "").lower())
        # feed only — no automatic opening story
        self.assertEqual(len(self.fg.published), 1)
        pub = self.c.get(f"/auction/l/{lid}").get_json()["lot"]
        self.assertEqual(pub["ig_post"], d["ig_post"])
        self.assertNotIn("Ayşe", str(pub))

    def test_ig_share_false_skips_instagram(self):
        lid = self.open_lot(share=False)
        time.sleep(0.3)
        d = L.DB.collection("auction_lots").document(lid).get().to_dict()
        self.assertFalse(d.get("ig_post"))
        self.assertEqual(self.fg.published, [])

    def test_pey_posts_comment_without_story(self):
        lid = self.open_lot(share=True)
        self.assertTrue(self.wait_until(
            lambda: (L.DB.collection("auction_lots").document(lid).get().to_dict() or {}).get("ig_post"), timeout=5))
        before = len(self.fg.published)
        self.assertEqual(self.c.post(f"/auction/l/{lid}/bid", headers=who("u1"),
                                     json={"amount": 50000, "kind": "single", **FIRST}).status_code, 200)
        self.assertEqual(self.c.post(f"/auction/l/{lid}/bid", headers=who("u2"),
                                     json={"amount": 52500, "kind": "single", **FIRST}).status_code, 200)
        self.assertEqual(self.c.post(f"/auction/l/{lid}/bid", headers=who("u1"),
                                     json={"amount": 55000, "kind": "single"}).status_code, 200)
        self.assertTrue(self.wait_until(lambda: len(self.fg.comments) >= 1))
        for cm in self.fg.comments:
            self.assertIn("Güncel pey", cm["message"])
            self.assertIn("Katılımcı", cm["message"])
            self.assertNotIn("Ayşe", cm["message"])
            self.assertNotIn("0532", cm["message"])
            self.assertNotIn("@example.com", cm["message"])
        # no pey story; feed publish count unchanged after bids
        time.sleep(0.4)
        self.assertEqual(len(self.fg.published), before)
        d = L.DB.collection("auction_lots").document(lid).get().to_dict()
        self.assertFalse(d.get("ig_pey_pending"))

    def lot_with_post(self):
        """A lot whose post is up, with the automatic hooks off so that each comment run is called by hand."""
        import auction
        lid = self.open_lot(share=False)
        auction._hooks["on_pey"] = None
        ref = L.DB.collection("auction_lots").document(lid)
        ref.update({"ig_media_id": "m1"})
        return lid, ref

    def pey(self, lid, uid, amount):
        r = self.c.post(f"/auction/l/{lid}/bid", headers=who(uid), json={"amount": amount, "kind": "single", **FIRST})
        self.assertEqual(r.status_code, 200)

    def test_each_pey_replaces_the_last_comment(self):
        lid, ref = self.lot_with_post()
        self.pey(lid, "u1", 50000)
        igm.run_pey_comment(lid)
        self.pey(lid, "u2", 52500)
        igm.run_pey_comment(lid)
        self.assertEqual(self.fg.up, {"cm2": "Güncel pey: 52.500 TL · Katılımcı 2"})
        self.assertEqual(self.fg.log, [("post", "cm1"), ("post", "cm2"), ("delete", "cm1")])   # new one up before the old goes
        self.assertEqual(ref.get().to_dict()["ig_comments"], [{"id": "cm2", "cur": 52500}])
        self.assertEqual(igm.run_pey_comment(lid).get("reason"), "already")
        self.assertNotIn("ig_comments", self.c.get(f"/auction/l/{lid}").get_json()["lot"])

    def test_comment_that_could_not_be_deleted_goes_at_the_next_pey(self):
        lid, ref = self.lot_with_post()
        self.pey(lid, "u1", 50000)
        igm.run_pey_comment(lid)
        self.fg.delete_error = {"code": 2, "message": "try later"}
        self.pey(lid, "u2", 52500)
        igm.run_pey_comment(lid)
        self.assertEqual(len(self.fg.up), 2)
        self.fg.delete_error = None
        self.pey(lid, "u1", 55000)
        igm.run_pey_comment(lid)
        self.assertEqual(list(self.fg.up), ["cm3"])
        self.fg.delete_error = {"code": 100, "error_subcode": 33, "message": "does not exist"}   # deleted by hand: forgotten
        self.pey(lid, "u2", 57500)
        igm.run_pey_comment(lid)
        self.assertEqual([c["id"] for c in ref.get().to_dict()["ig_comments"]], ["cm4"])

    def test_last_comment_stays_when_the_new_one_fails(self):
        lid, ref = self.lot_with_post()
        self.pey(lid, "u1", 50000)
        igm.run_pey_comment(lid)
        self.pey(lid, "u2", 52500)
        with mock.patch.object(igm, "publish_comment", side_effect=RuntimeError("down")):
            self.assertIn("error", igm.run_pey_comment(lid))
        self.assertEqual(list(self.fg.up), ["cm1"])
        igm.run_pey_comment(lid)
        self.assertEqual(list(self.fg.up), ["cm2"])

    def test_burst_leaves_only_the_highest_pey(self):
        lid, ref = self.lot_with_post()
        ts = []
        for i, amount in enumerate((50000, 52500, 55000, 57500)):
            self.pey(lid, f"u{i % 2}", amount)
            ts.append(threading.Thread(target=igm.run_pey_comment, args=(lid,)))
            ts[-1].start()
        [t.join() for t in ts]
        self.assertEqual([m.split(" ·")[0] for m in self.fg.up.values()], ["Güncel pey: 57.500 TL"])
        # another instance commented a lower pey at the same moment: the highest one stays
        ref.update({"ig_comments": ref.get().to_dict()["ig_comments"] + [{"id": "cmX", "cur": 100}]})
        self.fg.up["cmX"] = "Güncel pey: 100 TL"
        self.pey(lid, "u0", 60000)
        igm.run_pey_comment(lid)
        self.assertEqual([m.split(" ·")[0] for m in self.fg.up.values()], ["Güncel pey: 60.000 TL"])

    def test_lot_caption_points_to_the_comment(self):
        lid, ref = self.lot_with_post()
        cap = igm.lot_caption(lid, ref.get().to_dict())
        self.assertEqual(cap.split("\n")[0], f"Açık artırma: güncel pey yorumlarda ve 1622art.com/l/?{lid} adresinde.")
        self.assertIn("Açılış fiyatı: 50.000 TL", cap)

    def test_guncel_pey_on_public_lot_updates_after_bid(self):
        lid = self.open_lot(share=False)
        self.assertIsNone(self.c.get(f"/auction/l/{lid}").get_json()["lot"]["cur"])
        self.c.post(f"/auction/l/{lid}/bid", headers=who("u1"), json={"amount": 50000, "kind": "single", **FIRST})
        # clear 2s mem cache the way a later poll would
        time.sleep(2.1)
        lot = self.c.get(f"/auction/l/{lid}").get_json()["lot"]
        self.assertEqual(lot["cur"], 50000)
        self.assertEqual(lot["leader"], 1)
        self.assertEqual(lot["bids"][0]["amt"], 50000)
        self.assertNotIn("Yılmaz", str(lot))

    def test_story_image_includes_lot_url_and_pey(self):
        lid = self.open_lot(share=False)
        d = L.DB.collection("auction_lots").document(lid).get().to_dict()
        jpeg = igm.draw_story(d, lid, pey=75000, paddle=2)
        im = Image.open(io.BytesIO(jpeg))
        self.assertEqual(im.size, (1080, 1920))
        # opening story too
        jpeg2 = igm.draw_story(d, lid)
        self.assertEqual(Image.open(io.BytesIO(jpeg2)).size, (1080, 1920))

    def test_art_lines_short_clues_never_pey(self):
        self.assertEqual(igm.art_lines({
            "artist": "Ali", "title": "Deniz", "year": "1990",
            "technique": "Yağlı boya", "size": "50×70 cm", "cur": 99999}),
            ["Ali", "Deniz"])
        self.assertEqual(igm.art_lines({"artist": "Ali"}), ["Ali"])
        self.assertEqual(igm.art_lines({"title": "Deniz"}), ["Deniz"])
        self.assertEqual(igm.art_lines({}), [])
        self.assertNotIn("pey", " ".join(igm.art_lines({"pey": "999", "cur": 50000, "artist": "A"})).lower())

    def test_to_post_draws_short_band_without_pey(self):
        raw = io.BytesIO()
        Image.new("RGB", (900, 1100), (180, 120, 90)).save(raw, "JPEG")
        art = {"artist": "Zeynep Test", "title": "Bahçe", "year": "2018",
               "technique": "Tuval üzeri yağlı boya", "size": "80×100 cm"}
        jpeg = igm.to_post(raw.getvalue(), art)
        im = Image.open(io.BytesIO(jpeg))
        self.assertEqual(im.size, (1080, 1350))
        band = im.crop((40, 1150, 1040, 1340))
        dark = sum(1 for p in band.getdata() if p[0] < 80 and p[1] < 80 and p[2] < 80)
        self.assertGreater(dark, 80, "expected ‘1622 art’ / short clues in the bottom band")
        bare = Image.open(io.BytesIO(igm.to_post(raw.getvalue(), None)))
        self.assertEqual(bare.size, (1080, 1350))
        # short band: only brand (+ ≤2 clues), so more of the canvas stays image than with the old 4-line footer
        self.assertEqual(igm.art_lines(art), ["Zeynep Test", "Bahçe"])

    def test_raised_limit_does_not_trigger_pey_hooks(self):
        lid = self.open_lot(share=True)
        self.assertTrue(self.wait_until(lambda: (L.DB.collection("auction_lots").document(lid).get().to_dict() or {}).get("ig_media_id")))
        n_pub, n_cm = len(self.fg.published), len(self.fg.comments)
        self.c.post(f"/auction/l/{lid}/bid", headers=who("u1"), json={"amount": 90000, "kind": "max", **FIRST})
        # first pey changes cur → hooks fire
        self.assertTrue(self.wait_until(lambda: len(self.fg.comments) > n_cm))
        n_cm = len(self.fg.comments)
        # raise own limit: cur unchanged → no new comment/story
        self.c.post(f"/auction/l/{lid}/bid", headers=who("u1"), json={"amount": 120000, "kind": "max"})
        time.sleep(0.4)
        self.assertEqual(len(self.fg.comments), n_cm)

    def _story_jpeg(self):
        b = io.BytesIO()
        Image.new("RGB", (1080, 1920), (240, 240, 235)).save(b, "JPEG")
        return b.getvalue()

    def test_listing_share_publishes_feed_without_story(self):
        L.DB.collection("market_listings").document(L.LISTING).update({"buy_price": 120000, "status": "active"})
        before = len(self.fg.published)
        r = igm.share_listing(L.LISTING, kind="sale", show_price=True,
                              link=f"https://1622art.com/#satis={L.LISTING}", story_jpeg=self._story_jpeg())
        self.assertEqual(r["state"], "done", r)
        self.assertTrue(r["permalink"].startswith("https://www.instagram.com/"))
        self.assertFalse(r.get("story"))
        self.assertEqual(len(self.fg.published), before + 1)   # feed only; story_jpeg ignored
        d = L.DB.collection("market_listings").document(L.LISTING).get().to_dict()
        self.assertEqual(d["ig_post"], r["permalink"])
        caps = [c.get("caption", "") for c in self.fg.containers.values() if c.get("caption")]
        self.assertTrue(any("1622art.com/#satis=" in c and "120.000 TL" in c and "Satış" in c for c in caps), caps)

    def _sell(self, lid):
        """A pey, then the closing time passes and someone looks."""
        self.pey(lid, "u1", 50000)
        L.DB.collection("auction_lots").document(lid).update({"ends": int(time.time()) - 5})
        import auction
        auction.settle_lots()
        self.assertEqual(L.DB.collection("market_listings").document(L.LISTING).get().to_dict()["status"], "sold")

    def _marks(self):
        return [w for w in igm.PLACES if (L.DB.collection("ig_sold").document(f"{L.LISTING}_{w}").get().to_dict() or {}).get("id")]

    def test_sold_work_is_shared_again_where_it_was_ticked(self):
        lid = self.open_lot(share=False)
        r = igm.share(L.LISTING, to=["post", "story"], link=f"https://1622art.com/l/?{lid}", story=self._story_jpeg())
        self.assertEqual((r["post"]["state"], r["story"]["state"]), ("done", "done"), r)
        post = L.DB.collection("market_listings").document(L.LISTING).get().to_dict()["ig_post"]
        n = len(self.fg.published)
        self._sell(lid)
        self.assertTrue(self.wait_until(lambda: len(self._marks()) == 2, timeout=8), self._marks())
        self.assertEqual(len(self.fg.published), n + 2)
        d = L.DB.collection("market_listings").document(L.LISTING).get().to_dict()
        self.assertEqual(d["ig_post"], post)   # the auction's own post stays the one linked from the site
        new = list(self.fg.containers.values())[-2:]
        self.assertIn("Satıldı", new[0]["caption"])
        self.assertNotIn("TL", new[0]["caption"])
        self.assertEqual(new[1]["media_type"], "STORIES")
        igm.run_sold(lid)   # asked again: nothing more goes out
        self.assertEqual(len(self.fg.published), n + 2)
        self.assertEqual(igm.share_state(L.LISTING)["sold"], {"post": True, "story": True})

    def test_only_the_ticked_place_is_used_when_it_sells(self):
        lid = self.open_lot(share=False)
        igm.share(L.LISTING, to=["story"], link=f"https://1622art.com/l/?{lid}", story=self._story_jpeg())
        self._sell(lid)
        self.assertTrue(self.wait_until(lambda: self._marks() == ["story"], timeout=8))
        self.assertEqual([c.get("media_type") for c in self.fg.containers.values()], ["STORIES", "STORIES"])

    def test_unshared_work_stays_off_instagram_when_it_sells(self):
        self._sell(self.open_lot(share=False))
        time.sleep(.4)
        self.assertEqual((len(self.fg.published), self._marks()), (0, []))

    def test_a_failed_sold_share_can_be_tried_again(self):
        lid = self.open_lot(share=False)
        self._sell(lid)
        link = f"https://1622art.com/l/?{lid}"
        with mock.patch.object(igm, "publish_feed", side_effect=RuntimeError("Instagram yanıt vermedi")):
            r = igm.share(L.LISTING, to=["post", "story"], link=link)
        self.assertEqual((r["post"].get("error"), r["story"]["state"]), ("Instagram yanıt vermedi", "done"))
        r = igm.share(L.LISTING, to=["post", "story"], link=link)
        self.assertEqual((r["post"]["state"], r["story"]["state"]), ("done", "exists"))

    def test_post_made_as_the_lot_opened_is_not_made_twice(self):
        lid = self.open_lot(share=True)
        self.assertTrue(self.wait_until(
            lambda: (L.DB.collection("auction_lots").document(lid).get().to_dict() or {}).get("ig_post"), timeout=5))
        n = len(self.fg.published)
        r = igm.share(L.LISTING, to=["post"], link=f"https://1622art.com/l/?{lid}")
        self.assertEqual((r["post"]["state"], len(self.fg.published)), ("exists", n))

    def _three_days(self, left, to=("post", "story")):
        """A three-day auction shared two days ago, with this many seconds left."""
        lid, now = self.open_lot(share=False), int(time.time())
        if to:
            igm.share(L.LISTING, to=list(to), link=f"https://1622art.com/l/?{lid}", story=self._story_jpeg())
        L.DB.collection("auction_lots").document(lid).update({"starts": now + left - 3 * 86400, "ends": now + left})
        L.DB.collection("market_listings").document(L.LISTING).update(
            {k: now - 2 * 86400 for k in ("ig_story_at", "ig_shared_at")})
        return lid

    def test_last_day_story_goes_up_once(self):
        lid = self._three_days(80000)
        n = len(self.fg.published)
        self.assertEqual(igm.run_last_day(lid)["state"], "done")
        self.assertEqual(len(self.fg.published), n + 1)
        self.assertEqual(list(self.fg.containers.values())[-1]["media_type"], "STORIES")
        self.assertTrue(igm.run_last_day(lid)["skipped"])
        ref = L.DB.collection("auction_lots").document(lid)
        ref.update({"ends": ref.get().to_dict()["ends"] + 300})   # a late pey moved the closing time: not again
        L.DB.collection("market_listings").document(L.LISTING).update({"ig_story_at": 0})
        self.assertTrue(igm.run_last_day(lid)["skipped"])
        self.assertEqual(len(self.fg.published), n + 1)

    def test_last_day_story_waits_for_its_time_and_needs_a_shared_work(self):
        lid = self._three_days(90000)
        self.assertIsNone(igm.last_day_due(lid))   # 25 hours left
        L.seed()
        self.assertIsNone(igm.last_day_due(self._three_days(80000, to=())))   # never shared

    def test_last_day_story_is_left_out_when_shared_by_hand_or_in_a_short_auction(self):
        lid = self._three_days(80000)
        L.DB.collection("market_listings").document(L.LISTING).update({"ig_story_at": int(time.time())})
        self.assertIsNone(igm.last_day_due(lid))
        L.DB.collection("market_listings").document(L.LISTING).update({"ig_story_at": 0})
        self.assertIsNotNone(igm.last_day_due(lid))
        L.DB.collection("auction_lots").document(lid).update({"starts": int(time.time()) - 100})
        self.assertIsNone(igm.last_day_due(lid))

    def test_last_day_story_that_failed_is_tried_three_times(self):
        lid = self._three_days(80000)
        mark = L.DB.collection("ig_sold").document(f"{lid}_son24")
        with mock.patch.object(igm, "publish_story_jpeg", side_effect=RuntimeError("yok")) as p:
            for _ in range(5):
                igm.run_last_day(lid)
                mark.update({"at": 0})
            self.assertEqual(p.call_count, 3)

    def test_timed_job_sends_the_last_day_story(self):
        lid = self._three_days(80000)
        n = len(self.fg.published)
        with mock.patch.object(igm, "_schedule") as s:
            self.assertEqual(self.c.post("/auction/remind").status_code, 200)
        self.assertEqual([c.args[0] for c in s.call_args_list], [f"/ig/auto/last-day/{lid}"])
        self.assertEqual(self.c.post(f"/ig/auto/last-day/{lid}").status_code, 403)
        r = self.c.post(f"/ig/auto/last-day/{lid}", headers={igm.AUTO_HDR: igm._sign(lid)})
        self.assertEqual((r.status_code, len(self.fg.published)), (200, n + 1))

    def test_post_can_be_shared_again_to_show_the_time_left(self):
        lid = self._three_days(2 * 86400)
        link = f"https://1622art.com/l/?{lid}"
        first = L.DB.collection("market_listings").document(L.LISTING).get().to_dict()
        n = len(self.fg.published)
        r = igm.share(L.LISTING, to=["post"], link=link, cover=self._story_jpeg(), again=True)
        self.assertEqual((r["post"]["state"], r["post"]["again"], len(self.fg.published)), ("done", True, n + 1))
        d = L.DB.collection("market_listings").document(L.LISTING).get().to_dict()
        self.assertEqual((d["ig_post"], d["ig_media_id"]), (first["ig_post"], first["ig_media_id"]))   # peys stay under the first
        self.assertEqual(d["ig_to"], ["post", "story"])   # sharing one place again does not take the other off the closing share
        cap = list(self.fg.containers.values())[-1]["caption"]
        self.assertIn(link[8:], cap)
        self.assertNotIn("yorumlarda", cap)

    def test_listing_share_is_idempotent(self):
        r1 = igm.share_listing(L.LISTING, kind="sold", show_price=False,
                               link=f"https://1622art.com/#satis={L.LISTING}", story_jpeg=self._story_jpeg())
        n = len(self.fg.published)
        r2 = igm.share_listing(L.LISTING, kind="sale", show_price=True,
                               link=f"https://1622art.com/#satis={L.LISTING}", story_jpeg=self._story_jpeg())
        self.assertEqual(r2["state"], "exists")
        self.assertEqual(r2["permalink"], r1["permalink"])
        self.assertEqual(len(self.fg.published), n)   # no second feed

    def test_listing_share_recognizes_previous_ig_url(self):
        L.DB.collection("market_listings").document(L.LISTING).update({
            "ig_post": "", "ig_url": "https://www.instagram.com/p/PREV123/",
        })
        n = len(self.fg.published)
        r = igm.share_listing(L.LISTING, kind="sale", show_price=False,
                              link=f"https://1622art.com/#satis={L.LISTING}")
        self.assertEqual(r["state"], "exists")
        self.assertEqual(r["permalink"], "https://www.instagram.com/p/PREV123/")
        self.assertEqual(len(self.fg.published), n)

    def test_carousel_reuses_listing_ig_post_without_republishing(self):
        """Lot 423a28-style: permalink only on market_listings — do not publish a second carousel."""
        lid = self.open_lot(share=False)
        L.DB.collection("auction_lots").document(lid).update({"ig_post": "", "ig_url": ""})
        L.DB.collection("market_listings").document(L.LISTING).update({
            "ig_post": "https://www.instagram.com/p/DhONLYLISTING/", "ig_media_id": "media99"})
        n = len(self.fg.published)
        r = igm.step_carousel(lid)
        self.assertEqual(r["state"], "done", r)
        self.assertEqual(r["permalink"], "https://www.instagram.com/p/DhONLYLISTING/")
        self.assertEqual(len(self.fg.published), n)
        d = L.DB.collection("auction_lots").document(lid).get().to_dict()
        self.assertEqual(d["ig_post"], "https://www.instagram.com/p/DhONLYLISTING/")
        self.assertEqual(d.get("ig_media_id"), "media99")

    def test_listing_caption_respects_kind_and_auction_lot(self):
        listing = L.DB.collection("market_listings").document(L.LISTING).get().to_dict()
        listing["buy_price"] = 99000
        cap = igm.listing_caption(listing, "sale", True, "https://1622art.com/#satis=abc", lot=None)
        self.assertIn("Satış", cap)
        self.assertIn("99.000 TL", cap)
        self.assertIn("1622art.com/#satis=abc", cap)
        cap2 = igm.listing_caption(listing, "auction", False, "https://1622art.com/l/?abcdef",
                                   lot={"no": "7", "start_price": 50000, "ends": 1_800_000_000})
        self.assertIn("Müzayede · Lot 7", cap2)
        self.assertTrue(cap2.startswith("Açık artırma: güncel pey yorumlarda ve 1622art.com/l/?abcdef adresinde."))
        self.assertNotIn("yorumlarda", cap)
        self.assertIn("1622art.com/l/?abcdef", cap2)

    def test_lot_open_still_publishes_feed_when_self_url_missing(self):
        """Regression: missing SELF_URL must not skip the carousel."""
        igm._self_url = ""
        igm._kick = True   # production-like: would previously abort without publishing
        lid = self.open_lot(share=True)
        self.assertTrue(self.wait_until(
            lambda: (L.DB.collection("auction_lots").document(lid).get().to_dict() or {}).get("ig_post"), timeout=5))
        d = L.DB.collection("auction_lots").document(lid).get().to_dict()
        self.assertTrue(d.get("ig_post", "").startswith("https://www.instagram.com/"))
        self.assertEqual(d.get("ig_open_story"), "skipped")

    def test_pey_comment_uses_listing_media_id(self):
        """38bdc8-style: ig_media_id only on market_listings — comment still posts, no second feed."""
        lid = self.open_lot(share=False)
        L.DB.collection("auction_lots").document(lid).update({"ig_post": "", "ig_media_id": "", "ig_url": ""})
        L.DB.collection("market_listings").document(L.LISTING).update({
            "ig_post": "https://www.instagram.com/p/DhLISTINGONLY/", "ig_media_id": "mediaListing1"})
        n_pub = len(self.fg.published)
        self.assertEqual(self.c.post(f"/auction/l/{lid}/bid", headers=who("u1"),
                                     json={"amount": 50000, "kind": "single", **FIRST}).status_code, 200)
        self.assertTrue(self.wait_until(lambda: len(self.fg.comments) >= 1))
        cm = self.fg.comments[0]
        self.assertIn("Güncel pey", cm["message"])
        self.assertIn("Katılımcı", cm["message"])
        self.assertIn("mediaListing1", cm["url"])
        self.assertEqual(len(self.fg.published), n_pub)
        d = L.DB.collection("auction_lots").document(lid).get().to_dict()
        self.assertEqual(d.get("ig_media_id"), "mediaListing1")
        self.assertEqual(d.get("ig_post"), "https://www.instagram.com/p/DhLISTINGONLY/")
        self.assertFalse(d.get("ig_pey_pending"))

    def test_pey_comment_after_listing_post_saved(self):
        """Bid before the Satış Instagram post exists; comment once share_listing saves media id."""
        lid = self.open_lot(share=False)
        L.DB.collection("auction_lots").document(lid).update({"ig_post": "", "ig_media_id": "", "ig_url": ""})
        self.assertEqual(self.c.post(f"/auction/l/{lid}/bid", headers=who("u1"),
                                     json={"amount": 50000, "kind": "single", **FIRST}).status_code, 200)
        self.assertTrue(self.wait_until(
            lambda: bool((L.DB.collection("auction_lots").document(lid).get().to_dict() or {}).get("ig_pey_pending"))))
        self.assertEqual(len(self.fg.comments), 0)
        r = igm.share_listing(L.LISTING, kind="sale", show_price=False,
                              link=f"https://1622art.com/#satis={L.LISTING}")
        self.assertEqual(r["state"], "done", r)
        self.assertTrue(self.wait_until(lambda: len(self.fg.comments) >= 1))
        cm = self.fg.comments[0]
        self.assertIn("Güncel pey", cm["message"])
        self.assertIn("Katılımcı 1", cm["message"])
        self.assertIn(r["ig_media_id"], cm["url"])
        d = L.DB.collection("auction_lots").document(lid).get().to_dict()
        self.assertEqual(d.get("ig_media_id"), r["ig_media_id"])
        self.assertFalse(d.get("ig_pey_pending"))


if __name__ == "__main__":
    # auction_local imports market which needs the package path
    sys.path.insert(0, "igsvc")
    unittest.main(verbosity=2)
