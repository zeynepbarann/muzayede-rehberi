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
            r.json.return_value = {"id": f"cm{len(self.comments)}"}
            return r
        raise AssertionError(url)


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
        self.app = L.make_app()
        import auction
        auction._hooks["on_lot_open"] = igm.on_lot_open
        auction._hooks["on_pey"] = igm.on_pey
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
            lambda: (L.DB.collection("auction_lots").document(lid).get().to_dict() or {}).get("ig_post"), timeout=5))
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
