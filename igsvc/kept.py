"""Ready-made lists in the bucket, so that opening a page does not read the whole database.

Firestore gives 50,000 free reads a day and every record in a list is one read; a file in the bucket has no such limit.
A list is worked out from Firestore once, written to state/ as JSON, and then changed in place whenever a record changes.
Every write names the version it started from (if_generation_match), so two instances of the service can never undo each
other's change, and a list worked out before a change can never overwrite the list after it.
"""
import json, random, time

from google.api_core.exceptions import NotFound, PreconditionFailed


class Kept:
    def __init__(self, bucket, path, build, ttl=0):
        """build(): the list straight from Firestore. ttl: worked out again after this many seconds (0: never)."""
        self.bucket, self.path, self.build, self.ttl = bucket, path, build, ttl
        self._mem = (0, b"")   # the last version seen here, so an unchanged file is not downloaded again

    def _load(self):
        """(version, {"at", "changed", "data"}), or (0, None) when there is no file yet."""
        for _ in range(4):
            blob = self.bucket().get_blob(self.path)
            if not blob:
                return 0, None
            gen, raw = self._mem
            if gen != blob.generation:
                try:
                    raw = blob.download_as_bytes(if_generation_match=blob.generation)
                except (NotFound, PreconditionFailed):
                    continue   # changed while it was being read
                gen = blob.generation
                self._mem = (gen, raw)
            return gen, json.loads(raw)
        raise RuntimeError("list kept changing: " + self.path)

    def _save(self, gen, at, data):
        raw = json.dumps({"at": at, "changed": int(time.time()), "data": data}, ensure_ascii=False).encode()
        blob = self.bucket().blob(self.path)
        blob.cache_control = "no-store"
        blob.upload_from_string(raw, content_type="application/json", if_generation_match=gen)

    def read(self):
        return self.read_v()[1]

    def version(self):
        """The version of the file now, without downloading it (0: no file yet)."""
        blob = self.bucket().get_blob(self.path)
        return blob.generation if blob else 0

    def read_v(self):
        """(version, data). Version 0: worked out just now or marked as old, so nothing may be remembered under it."""
        gen, d = self._load()
        if d and d["at"] and (not self.ttl or time.time() - d["at"] < self.ttl):
            return gen, d["data"]
        return 0, self._rebuild(gen, d)

    def _rebuild(self, gen, d):
        try:
            data = self.build()
        except Exception as e:
            if d and d["data"] is not None:   # the database does not answer: the list as it was is better than none
                print("kept:", self.path, "served as it was:", str(e)[:120], flush=True)
                return d["data"]
            raise
        try:
            self._save(gen, int(time.time()), data)
        except PreconditionFailed:
            pass   # someone changed it meanwhile; the next reader takes theirs
        return data

    def change(self, fn):
        """fn(data) corrects the list in place, after the same change went into Firestore. Never raises: at worst the list
        is marked as old and worked out again."""
        try:
            for i in range(10):
                gen, d = self._load()
                data = d["data"] if d else None
                if data is not None:
                    fn(data)
                try:
                    return self._save(gen, d["at"] if d else 0, data)   # no list yet: a mark, so a build begun earlier is not kept
                except PreconditionFailed:
                    time.sleep(random.uniform(.05, .3) * (i + 1))
            raise RuntimeError("too many changes at once")
        except Exception as e:
            print("kept:", self.path, "change lost:", str(e)[:200], flush=True)
            self.old()

    def old(self):
        """Marks the list as out of date: the next reader works it out again."""
        for i in range(5):
            try:
                gen, d = self._load()
                return self._save(gen, 0, d["data"] if d else None)
            except PreconditionFailed:
                time.sleep(random.uniform(.05, .3) * (i + 1))
            except Exception as e:
                print("kept:", self.path, "not marked:", str(e)[:200], flush=True)
                return

    def check(self, count):
        """count: how many records Firestore has. A different number means a change was lost (an instance stopped halfway):
        worked out again, unless the list changed just now and the count may simply be older."""
        gen, d = self._load()
        if d and d["at"] and d["data"] is not None and len(d["data"]) != count and time.time() - d["changed"] > 120:
            return self._rebuild(gen, d)
        return None
