"""The open Sosyal Medya list (/ig/public): compressed, remembered, and never out of date. Nothing real is reached."""
import gzip, json, unittest
from unittest import mock

from google.api_core.exceptions import PreconditionFailed

import main
from kept import Kept

ORIGIN = {"Origin": "https://1622art.com"}


class Bucket:
    def __init__(self):
        self.gen, self.raw, self.reads = 0, None, 0

    def get_blob(self, path):
        return self.blob(path) if self.raw is not None else None

    def blob(self, path):
        b = mock.Mock(generation=self.gen)

        def down(if_generation_match=None):
            self.reads += 1
            return self.raw

        def up(raw, content_type=None, if_generation_match=None):
            if if_generation_match != self.gen:
                raise PreconditionFailed("changed")
            self.gen, self.raw = self.gen + 1, raw
        b.download_as_bytes, b.upload_from_string = down, up
        return b


def work(n, **k):
    return {"art": {"artist": "Ressam " + n, "medium": "", "title": "Çiçek"}, "src": "x", "ts": n, "img": n + ".jpg", "by": "secret-uid", **k}


class Public(unittest.TestCase):
    def setUp(self):
        self.b, self.rows, self.h = Bucket(), {"1": work("1"), "2": work("2")}, {"ev": "Müzayede Evi"}
        self.kept = Kept(lambda: self.b, "p.json", lambda: json.loads(json.dumps(self.rows)))
        main._PUB_OUT[:] = [None, b"", ""]
        for p in (mock.patch.object(main, "PUB", self.kept), mock.patch.object(main, "houses", lambda: dict(self.h))):
            p.start()
            self.addCleanup(p.stop)
        self.c = main.app.test_client()

    def get(self, **h):
        return self.c.get("/ig/public", headers={"Accept-Encoding": "gzip", **ORIGIN, **h})

    def items(self, r):
        return json.loads(gzip.decompress(r.data))

    def test_compressed_and_same_content(self):
        r = self.get()
        self.assertEqual((r.status_code, r.headers["Content-Encoding"], r.mimetype), (200, "gzip", "application/json"))
        d = self.items(r)
        self.assertEqual([x["id"] for x in d["items"]], ["2", "1"])   # newest first
        self.assertEqual((d["houses"], d["items"][0]["art"]["title"]), (self.h, "Çiçek"))
        self.assertNotIn(b"secret-uid", gzip.decompress(r.data))
        self.assertEqual(r.headers["Access-Control-Allow-Origin"], ORIGIN["Origin"])
        self.assertEqual({v.strip() for v in r.headers["Vary"].split(",")}, {"Origin", "Accept-Encoding"})
        self.assertEqual(r.headers["Cache-Control"], "no-cache")
        plain = self.c.get("/ig/public")
        self.assertNotIn("Content-Encoding", plain.headers)
        self.assertEqual(plain.get_json(), d)

    def test_unchanged_is_304_and_not_rebuilt(self):
        self.get()
        tag, reads = self.get().headers["ETag"], self.b.reads
        r = self.get(**{"If-None-Match": tag})
        self.assertEqual((r.status_code, r.data, self.b.reads), (304, b"", reads))
        self.assertEqual(r.headers["Access-Control-Allow-Origin"], ORIGIN["Origin"])

    def test_every_change_shows_at_once(self):
        self.get()
        tag = self.get().headers["ETag"]
        self.kept.change(lambda L: L.update({"3": work("3")}))
        r = self.get(**{"If-None-Match": tag})
        self.assertEqual([x["id"] for x in self.items(r)["items"]], ["3", "2", "1"])
        self.kept.change(lambda L: L.pop("2"))
        self.assertEqual([x["id"] for x in self.items(self.get())["items"]], ["3", "1"])
        self.h["yeni"] = "Yeni Ev"
        self.assertIn("yeni", self.items(self.get())["houses"])

    def test_marked_old_is_worked_out_again(self):
        self.get(); self.get()
        self.rows["9"] = work("9")
        self.kept.old()
        self.assertEqual(self.items(self.get())["items"][0]["id"], "9")

    def test_stale_answer_is_not_remembered(self):
        self.get(); self.get()
        self.kept.old()
        with mock.patch.object(self.kept, "build", side_effect=RuntimeError("quota")):
            self.assertEqual(len(self.items(self.get())["items"]), 2)
        self.rows["9"] = work("9")
        self.assertEqual(len(self.items(self.get())["items"]), 3)

    def test_other_answers_are_never_kept(self):
        self.assertEqual(self.c.get("/ig/nothing").headers["Cache-Control"], "no-store")


if __name__ == "__main__":
    unittest.main()
