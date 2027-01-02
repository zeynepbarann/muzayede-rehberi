"""The copies of videos for Instagram (video_ig.py) and how they reach a post. Real ffmpeg; nothing real is reached."""
import os, re, subprocess, tempfile, time, unittest
from unittest import mock

import auction_local as L
import ig_muzayede as igm
import test_ig_muzayede as T
import video_ig as V

VID = "abcdefabcdef0001"
VIDEO = f"market/{L.LISTING}/{VID}.video"


def clip(size, sec=1, sound=True):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "a.mp4")
        subprocess.run([V._ffmpeg(), "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10:duration={sec}"]
                       + (["-f", "lavfi", "-i", f"sine=duration={sec}"] if sound else []) + ["-c:v", "libx264", "-preset", "ultrafast", p], check=True)
        return open(p, "rb").read()


def info(raw):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "b.mp4")
        open(p, "wb").write(raw)
        return subprocess.run([V._ffmpeg(), "-hide_banner", "-i", p], capture_output=True, text=True).stderr


class Videos(T.IgMuzayede):
    def setUp(self):
        super().setUp()
        for p in (VIDEO, V.path(L.LISTING, VID), V.busy_path(L.LISTING, VID)):
            L.BUCKET.store.pop(p, None)
        L.DB.collection("market_listings").document(L.LISTING).update({"status": "auction", "videos": [{"id": VID, "type": "video/quicktime", "size": 1}]})

    def put(self, raw):
        L.BUCKET.blob(VIDEO).upload_from_string(raw, content_type="video/quicktime")

    def make(self):
        return V.make(L.BUCKET, L.LISTING, VID)

    def test_4k_becomes_what_instagram_takes(self):
        for size, want in (("3840x2160", "1920x1080"), ("2160x3840", "1080x1920"), ("1280x720", "1280x720")):
            L.BUCKET.store.pop(V.path(L.LISTING, VID), None)
            self.put(clip(size))
            self.assertEqual(self.make(), "ready")
            raw = L.BUCKET.blob(V.path(L.LISTING, VID)).download_as_bytes()
            e = info(raw)
            self.assertIn(want, e)
            self.assertRegex(e, r"h264.*yuv420p")
            self.assertIn("aac", e)
            self.assertLess(raw.find(b"moov"), raw.find(b"mdat"))   # Instagram wants the index first
            self.assertFalse(V.busy(L.BUCKET, L.LISTING, VID))

    def test_hdr_phone_video_is_labelled_as_ordinary(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "h.mp4")
            subprocess.run([V._ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=10:duration=1", "-vf",
                            "format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc",
                            "-c:v", "libx265", "-x265-params", "log-level=error", p], check=True)
            with open(p, "rb") as f:
                raw = f.read()
        self.assertIn("arib-std-b67", info(raw))
        self.put(raw)
        self.assertEqual(self.make(), "ready")
        e = info(L.BUCKET.blob(V.path(L.LISTING, VID)).download_as_bytes())
        self.assertIn("bt709", e)
        self.assertNotRegex(e, "arib|bt2020")

    def test_no_sound_and_bad_file(self):
        self.put(clip("640x480", sound=False))
        self.assertEqual(self.make(), "ready")
        L.BUCKET.store.pop(V.path(L.LISTING, VID))
        self.put(b"not a video")
        self.assertEqual(self.make(), "failed")
        self.assertFalse(V.busy(L.BUCKET, L.LISTING, VID))
        L.BUCKET.store.pop(VIDEO)
        self.assertEqual(self.make(), "failed")

    def test_one_at_a_time(self):
        self.put(b"x")
        L.BUCKET.blob(V.busy_path(L.LISTING, VID)).upload_from_string(str(time.time()).encode())
        self.assertEqual(self.make(), "busy")
        L.BUCKET.blob(V.busy_path(L.LISTING, VID)).upload_from_string(str(time.time() - 9999).encode())
        self.put(clip("320x240"))
        self.assertEqual(self.make(), "ready")   # a copy cut off long ago is begun again

    def test_size_always_fits_one_answer(self):
        for sec in (5, 16.5, 60, 600):
            c = V.command("x", "a", "b", sec, False)
            bits = int(c[c.index("-maxrate") + 1]) + 128_000
            self.assertLess(bits * min(sec, V.MAX_SEC) / 8, 30e6)

    def test_address_serves_copy_then_original(self):
        u = f"/market/vid/{L.LISTING}/{VID}"
        self.put(b"o" * 100)
        r = self.c.get(u + "?ig=1")
        self.assertEqual((r.data, r.mimetype), (b"o" * 100, "video/quicktime"))
        L.BUCKET.blob(V.path(L.LISTING, VID)).upload_from_string(b"copy")
        r = self.c.get(u + "?ig=1")
        self.assertEqual((r.data, r.mimetype, r.headers["Content-Length"]), (b"copy", "video/mp4", "4"))
        self.assertEqual(self.c.get(u).data, b"o" * 100)   # the site's own player keeps the original
        self.put(b"o" * (31 * 1024 * 1024))
        r = self.c.get(u)
        self.assertNotIn("Content-Length", r.headers)
        self.assertEqual(len(r.data), 31 * 1024 * 1024)

    def test_only_the_service_itself_may_start_a_copy(self):
        u = f"/ig/auto/video/{L.LISTING}/{VID}"
        self.assertEqual(self.c.post(u).status_code, 403)
        self.assertEqual(self.c.post(u, headers={igm.AUTO_HDR: igm._sign(L.LISTING)}).status_code, 403)
        with mock.patch.object(V, "make", return_value="ready") as m:
            self.assertEqual(self.c.post(u, headers={igm.AUTO_HDR: igm._sign(f"{L.LISTING}/{VID}")}).get_json(), {"state": "ready"})
            m.assert_called_once()
        self.assertEqual(self.c.post("/ig/auto/video/x/y").status_code, 404)

    def feed(self, state):
        g0, asked = self.fg.graph, []

        def graph(path, **kw):
            c = self.fg.containers.get(path.strip("/"), {})
            if "status_code" in kw.get("fields", ""):
                asked.append(path)
                if c.get("media_type") == "VIDEO":
                    return {"status_code": state, "status": "Error: 2207026"}
            return g0(path, **kw)
        raw = L.BUCKET.blob(f"market/{L.LISTING}/p2.jpg").download_as_bytes()
        with mock.patch.object(igm, "_graph", graph), mock.patch.object(igm.time, "sleep"):
            return igm.publish_feed([raw, raw], "c", video_urls=igm.video_links(L.LISTING, [{"id": VID}])), asked

    def test_post_with_video(self):
        r, asked = self.feed("FINISHED")
        self.assertEqual((r["count"], r["dropped"]), (3, 0))
        self.assertIn(f"{VID}?ig=1", [c["video_url"] for c in self.fg.containers.values() if c.get("video_url")][0])
        self.assertEqual(len(asked), 4)   # each part once, and the carousel

    def many(self, photos, videos):
        raw = L.BUCKET.blob(f"market/{L.LISTING}/p2.jpg").download_as_bytes()
        for i in range(photos):
            L.BUCKET.blob(f"market/{L.LISTING}/m{i}.jpg").upload_from_string(raw)
        vids = [{"id": f"abcdefabcdef1{i:03d}"} for i in range(videos)]
        for v in vids:
            L.BUCKET.blob(V.path(L.LISTING, v["id"])).upload_from_string(b"copy")
        ref = L.DB.collection("market_listings").document(L.LISTING)
        ref.update({"photos": [{"id": f"m{i}"} for i in range(photos)], "videos": vids})
        return ref, raw

    def sent(self):
        """(photos, videos) inside the last carousel made."""
        box = [c for c in self.fg.containers.values() if c.get("media_type") == "CAROUSEL"][-1]
        kids = [self.fg.containers[k] for k in box["children"].split(",")]
        return sum("image_url" in k for k in kids), sum("video_url" in k for k in kids)

    def test_every_kind_of_post_carries_everything(self):
        ref, raw = self.many(4, 2)
        link = "https://1622art.com/l/?abcdef"
        r = igm.share(L.LISTING, to=["post"], link=link, cover=raw)["post"]
        self.assertEqual((r["state"], r["dropped"], self.sent()), ("done", 0, (4, 2)))
        r = igm.share(L.LISTING, to=["post"], link=link, cover=raw, again=True)["post"]
        self.assertEqual((r["again"], r["dropped"], self.sent()), (True, 0, (4, 2)))
        ref.update({"status": "sold"})
        r = igm.share(L.LISTING, to=["post"], link=link, cover=raw)["post"]
        self.assertEqual((r["state"], r["dropped"], self.sent()), ("done", 0, (4, 2)))
        self.assertEqual(len(self.fg.published), 3)

    def test_over_ten_pieces_keeps_the_videos_and_says_so(self):
        ref, raw = self.many(12, 2)
        r = igm.share(L.LISTING, to=["post"], link="https://1622art.com/l/?abcdef", cover=raw)["post"]
        self.assertEqual((r["dropped"], self.sent()), (4, (8, 2)))

    def test_check_publishes_nothing(self):
        ref, raw = self.many(4, 2)
        before = ref.get().to_dict()
        self.assertEqual(igm.check_post(L.LISTING), {"state": "checked", "photos": 4, "videos": 2, "dropped": 0})
        self.assertEqual(self.fg.published, [])
        self.assertEqual(ref.get().to_dict(), before)

    def test_refused_or_slow_video_does_not_stop_the_post(self):
        for state in ("ERROR", "IN_PROGRESS"):
            r, asked = self.feed(state)
            self.assertEqual((r["count"], r["dropped"]), (2, 1))
        self.assertLess(len(asked), 42)   # only the unfinished part is asked about again


for n in [n for n in dir(T.IgMuzayede) if n.startswith("test_")]:
    setattr(Videos, n, None)   # those run in their own file
del T.IgMuzayede

if __name__ == "__main__":
    unittest.main()
