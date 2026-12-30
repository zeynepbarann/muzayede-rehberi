"""Catalogue PDFs uploaded by admins (custom claim "admin"), for main.py.

  1. POST /pdf/new           the details and a 30-minute upload link: the browser sends the PDF straight to the private
                             bucket (uploads/<id>.pdf); the PDF never passes through this service or the website
  2. POST /pdf/<id>/done     checks it really is a PDF under the size limit, then starts the pdf-1622 job (pdfjob/)
  3. the job cuts out the artworks and, with Claude, reads their captions; status becomes "review"
  4. GET/POST /pdf/<id>...   the admin corrects details or removes wrong cut-outs
  Every admin sees and changes every published catalogue; one not published yet belongs only to whoever uploaded it
  (job "by" = their uid) and answers 404 to the others.
  5. POST /pdf/<id>/publish  status "published"; the PDF is copied to books/<book id>.pdf for the image door's /b/ route
  6. POST /books/<book id>/edit|delete   the ⋯ menu on a published book (admins)
     POST /books/<book id>/work          the ⋯ menu on one of its works: correct it, remove it, or remove a whole page
  7. GET /books/<book id>/pdf   a 30-minute direct link to books/<id>.pdf, for PDFs over Cloud Run's 32 MB answer limit
                             (the image door sends those here)
  8. GET /books/published    public: what books_sync.py (GitHub Actions, every 3 hours) writes into data/books, so the
                             catalogue joins Kitaplar, the artist pages and Arşiv like the hand-made ones
"""
import datetime, io, re, secrets, time
from concurrent.futures import ThreadPoolExecutor

import google.auth
import requests
from flask import Response, jsonify, redirect, request
from google.auth.transport import requests as greq

import booklist
from kept import Kept

MAX_MB = 300
JOB = "projects/gen-lang-client-0825727455/locations/europe-west3/jobs/pdf-1622"
FIELDS = ("t", "k", "s", "y", "a", "te", "ke")   # title, technique, size, year, artist (when not the book's), English title/technique
PUBLIC = ("id", "b", "p", "i", "t", "k", "s", "y", "a")   # what a published work carries; check flags stay private
STATUS = {"uploading", "queued", "processing", "review", "published", "error"}
TR = str.maketrans("çğıöşüÇĞİÖŞÜâîûÂÎÛ", "cgiosuCGIOSUaiuAIU")


def slug(s):
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").translate(TR).lower()).strip("-")
    return s[:40].strip("-") or "katalog"


def clean(v, n=300):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def fill(w, b):
    """Write the corrected details onto one work; an emptied field goes."""
    for k in FIELDS:
        if isinstance(b.get(k), str):
            v = clean(b[k], 200)
            if v:
                w[k] = v
            else:
                w.pop(k, None)


def register(app, member, db, bucket):
    _creds = {"c": None}

    def creds():
        c = _creds["c"]
        if c is None:
            c, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            _creds["c"] = c
        if not c.valid:
            c.refresh(greq.Request())
        return c

    def jobs():
        return db().collection("pdf_jobs")

    def get(job_id):
        if not re.fullmatch(r"[a-f0-9]{12}", job_id or ""):
            return None, None
        ref = jobs().document(job_id)
        snap = ref.get()
        return (ref, snap.to_dict()) if snap.exists else (ref, None)

    def mine(job_id, uid):
        """The job if this admin may work on it, else as if missing."""
        ref, d = get(job_id)
        return (ref, d) if d and allowed(d, uid) else (ref, None)

    def allowed(d, uid):
        """A published book belongs to every admin; one not published yet only to whoever uploaded it."""
        return d.get("status") == "published" or d.get("by") == uid

    def summary(i, d):
        return {"id": i, "artist": d.get("artist", ""), "title": d.get("title", ""), "year": d.get("year", ""),
                "status": d.get("status", ""), "error": d.get("error", ""), "at": d.get("at", 0), "byEmail": d.get("byEmail", ""),
                "pages": (d.get("book") or {}).get("pages", 0), "works": len(d.get("works") or []),
                "cover": (d.get("book") or {}).get("c", ""), "book": (d.get("book") or {}).get("id", ""), "pdf": bool(d.get("pdf", True)), "progress": d.get("progress", ""), "ai": bool(d.get("ai")),
                "check": sum(1 for w in d.get("works") or [] if w.get("q"))}

    @app.post("/pdf/new")
    def pdf_new():
        uid = member("admin")
        d = request.get_json(silent=True) or {}
        artist, title = clean(d.get("artist"), 120), clean(d.get("title"), 200)
        if not artist or not title:
            return jsonify(error="Sanatçı ve kitap adı gerekli."), 400
        if d.get("rights") is not True:
            return jsonify(error="Yayın izni onayı olmadan yüklenemez."), 400
        job_id = secrets.token_hex(6)
        email = clean(request.environ.get("member_email"), 120)
        jobs().document(job_id).set({"by": uid, "byEmail": email, "artist": artist, "title": title, "year": clean(d.get("year"), 20),
                                     "pub": clean(d.get("publisher"), 160), "pdf": d.get("pdfPublic") is not False,
                                     "status": "uploading", "at": int(time.time())})
        c = creds()
        url = bucket().blob(f"uploads/{job_id}.pdf").generate_signed_url(
            version="v4", method="PUT", expiration=datetime.timedelta(minutes=30), content_type="application/pdf",
            service_account_email=c.service_account_email, access_token=c.token)
        return jsonify(id=job_id, uploadUrl=url)

    @app.post("/pdf/list")
    def pdf_list():
        """{"books": [{artist, title, year, cover}]} → the book list as a PDF (booklist.py). The site sends the list, as
        it also holds the books that were not uploaded here."""
        member("admin")
        rows = (request.get_json(silent=True) or {}).get("books")
        rows = [{"artist": clean(b.get("artist"), 120), "title": clean(b.get("title"), 200), "year": clean(b.get("year"), 20),
                 "cover": str(b.get("cover") or "")} for b in (rows if isinstance(rows, list) else [])[:600] if isinstance(b, dict)]
        if not rows:
            return jsonify(error="Listede kitap yok."), 400

        def small(k):
            from PIL import Image
            blob = bucket().get_blob(f"i/{k}.jpg") if re.fullmatch(r"[0-9a-f]{16}", k) else None
            if not blob:
                return None
            im = Image.open(io.BytesIO(blob.download_as_bytes()))
            im.draft("RGB", (760, 900))
            im = im.convert("RGB")
            im.thumbnail((760, 900))
            j = io.BytesIO()
            im.save(j, "JPEG", quality=80)
            return j.getvalue()

        keys = list({b["cover"] for b in rows})
        with ThreadPoolExecutor(8) as pool:
            covers = dict(zip(keys, pool.map(small, keys)))
        return Response(booklist.build(rows, covers.get), mimetype="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="kitaplar.pdf"', "Cache-Control": "no-store"})

    @app.post("/pdf/<job_id>/done")
    def pdf_done(job_id):
        uid = member("admin")
        ref, d = mine(job_id, uid)
        if not d or d.get("status") != "uploading":
            return jsonify(error="Yükleme bulunamadı."), 404
        blob = bucket().get_blob(f"uploads/{job_id}.pdf")
        if not blob:
            return jsonify(error="PDF yüklenmedi; yeniden deneyin."), 400
        if blob.size > MAX_MB * 1024 * 1024 or blob.download_as_bytes(start=0, end=4)[:4] != b"%PDF":
            blob.delete()
            ref.update({"status": "error", "error": f"Dosya PDF değil ya da {MAX_MB} MB'tan büyük."})
            return jsonify(error=f"Dosya PDF değil ya da {MAX_MB} MB'tan büyük."), 400
        ref.update({"status": "queued", "mb": round(blob.size / 1048576, 1)})
        started = start_job(job_id)
        return jsonify(ok=True, started=started)

    def start_job(job_id):
        try:
            r = requests.post(f"https://run.googleapis.com/v2/{JOB}:run", timeout=30,
                              headers={"Authorization": "Bearer " + creds().token},
                              json={"overrides": {"containerOverrides": [{"args": [job_id]}]}})
            return r.status_code < 300
        except Exception:
            return False

    @app.get("/pdf/jobs")
    def pdf_jobs():
        uid = member("admin")
        ids = [i for i in request.args.get("ids", "").split(",") if re.fullmatch(r"[a-f0-9]{12}", i)][:20]
        if ids:   # how far the books being read have come: only those, not the whole list again every few seconds
            snaps = [s for s in db().get_all([jobs().document(i) for i in ids]) if s.exists and allowed(s.to_dict(), uid)]
            return jsonify(jobs=[summary(s.id, s.to_dict()) for s in snaps])
        rows = {s.id: s for q in (jobs().where("by", "==", uid), jobs().where("status", "==", "published")) for s in q.stream()}
        out = [summary(i, s.to_dict()) for i, s in rows.items()]
        out.sort(key=lambda x: x["at"], reverse=True)
        return jsonify(jobs=out[:1000])

    @app.get("/pdf/<job_id>")
    def pdf_one(job_id):
        uid = member("admin")
        _, d = mine(job_id, uid)
        if not d:
            return jsonify(error="Katalog bulunamadı."), 404
        return jsonify(job={**summary(job_id, d), "book": d.get("book") or {}, "works": d.get("works") or [], "pub": d.get("pub", ""), "pdf": d.get("pdf", True)})

    @app.post("/pdf/<job_id>/edit")
    def pdf_edit(job_id):
        uid = member("admin")
        ref, d = mine(job_id, uid)
        if not d or d.get("status") not in ("review", "published"):
            return jsonify(error="Bu katalog şu an düzenlenemez."), 400
        b = request.get_json(silent=True) or {}
        works = d.get("works") or []
        if b.get("work"):
            w = next((x for x in works if x.get("id") == b["work"]), None)
            if not w:
                return jsonify(error="Eser bulunamadı."), 404
            if b.get("remove"):
                works = [x for x in works if x is not w]
            else:
                fill(w, b)
                if b.get("ok") is True:   # the admin confirmed this work: the check flag goes
                    w.pop("q", None)
                    w.pop("n", None)
                    w["ok"] = 1
        book = d.get("book") or {}
        for k, src in (("t", "title"), ("y", "year"), ("pub", "publisher")):
            if isinstance(b.get(src), str):
                book[k] = clean(b[src], 200)
        upd = {"works": works, "book": {**book, "n": len(works)}}
        if isinstance(b.get("artist"), str) and clean(b["artist"], 120):
            upd["artist"] = clean(b["artist"], 120)
        ref.update(upd)
        return jsonify(ok=True)

    @app.post("/pdf/<job_id>/publish")
    def pdf_publish(job_id):
        uid = member("admin")
        ref, d = mine(job_id, uid)
        if not d or d.get("status") != "review":
            return jsonify(error="Yalnızca incelenen kataloglar yayınlanabilir."), 400
        book = d.get("book") or {}
        if not book.get("id") or not d.get("works"):
            return jsonify(error="Katalogda yayınlanacak eser yok."), 400
        if d.get("pdf", True):
            src = bucket().blob(f"uploads/{job_id}.pdf")
            bucket().copy_blob(src, bucket(), f"books/{book['id']}.pdf")
        ref.update({"status": "published", "published": int(time.time())})
        return jsonify(ok=True)

    @app.post("/pdf/<job_id>/unpublish")
    def pdf_unpublish(job_id):
        uid = member("admin")
        ref, d = mine(job_id, uid)
        if not d:
            return jsonify(error="Katalog bulunamadı."), 404
        if d.get("status") == "published":
            ref.update({"status": "review"})
        return jsonify(ok=True)

    @app.post("/pdf/<job_id>/retry")
    def pdf_retry(job_id):
        uid = member("admin")
        ref, d = mine(job_id, uid)
        if not d or d.get("status") not in ("error", "review", "queued"):
            return jsonify(error="Bu katalog yeniden işlenemez."), 400
        if not bucket().get_blob(f"uploads/{job_id}.pdf"):
            return jsonify(error="PDF bulunamadı; yeniden yükleyin."), 400
        ref.update({"status": "queued", "error": ""})
        return jsonify(ok=True, started=start_job(job_id))

    @app.post("/pdf/<job_id>/delete")
    def pdf_delete(job_id):
        uid = member("admin")
        ref, d = mine(job_id, uid)
        if not d:
            return jsonify(error="Katalog bulunamadı."), 404
        if d.get("status") == "published":
            return jsonify(error="Önce yayından kaldırın."), 400
        for name in (f"uploads/{job_id}.pdf",):
            b = bucket().get_blob(name)
            if b:
                b.delete()
        ref.delete()
        return jsonify(ok=True)

    # the ⋯ menu on a book in Kitaplar: the same book found by its public id, so the admin can fix it where they see it
    def by_book(book_id, uid):
        if not re.fullmatch(r"[a-z0-9-]{3,80}", book_id or ""):
            return None, None
        for s in jobs().where("book.id", "==", book_id).limit(1).stream():
            d = s.to_dict()
            return (s.reference, d) if allowed(d, uid) else (None, None)
        return None, None

    @app.post("/books/<book_id>/edit")
    def book_edit(book_id):
        uid = member("admin")
        ref, d = by_book(book_id, uid)
        if not d:
            return jsonify(error="Bu kitap buradan düzenlenemez."), 404
        b = request.get_json(silent=True) or {}
        book = dict(d.get("book") or {})
        upd = {}
        for k, src, top in (("t", "title", "title"), ("y", "year", "year"), ("pub", "publisher", None)):
            if isinstance(b.get(src), str):
                v = clean(b[src], 200)
                if k == "t" and not v:
                    return jsonify(error="Kitabın adı boş olamaz."), 400
                book[k] = v
                if top:
                    upd[top] = v
        if isinstance(b.get("artist"), str):
            v = clean(b["artist"], 120)
            if not v:
                return jsonify(error="Sanatçı adı boş olamaz."), 400
            upd["artist"] = v
        upd["book"] = book
        ref.update(upd)
        return jsonify(ok=True, book={k: book.get(k, "") for k in ("id", "t", "y", "pub")}, artist=upd.get("artist", d.get("artist", "")))

    @app.post("/books/<book_id>/work")
    def book_work(book_id):
        """One work of a published book: {work, t, k, s, y, a} corrects it, {work, remove} takes it out, {page, remove}
        takes out every work cut from that page. The catalogue PDF itself stays as it is."""
        uid = member("admin")
        ref, d = by_book(book_id, uid)
        if not d:
            return jsonify(error="Bu kitap buradan düzenlenemez."), 404
        b = request.get_json(silent=True) or {}
        works = d.get("works") or []
        if b.get("remove") is True and isinstance(b.get("page"), int):
            left = [w for w in works if w.get("p") != b["page"]]
        elif b.get("work"):
            w = next((x for x in works if x.get("id") == b["work"]), None)
            if b.get("remove") is True:
                left = [x for x in works if x is not w]
            else:
                left = works
                if w:
                    fill(w, b)
            if not w:
                return jsonify(error="Eser bulunamadı."), 404
        else:
            return jsonify(error="Eser seçilmedi."), 400
        if b.get("remove") is True and len(left) == len(works):
            return jsonify(error="Eser bulunamadı."), 404
        if not left:
            return jsonify(error="Kitapta en az bir eser kalmalı. Tamamını kaldırmak için kitabı silin."), 400
        ref.update({"works": left, "book": {**(d.get("book") or {}), "n": len(left)}})
        return jsonify(ok=True, works=len(left), removed=len(works) - len(left))

    @app.post("/books/<book_id>/delete")
    def book_delete(book_id):
        """Removes the book for good: its record, the uploaded PDF and the public copy. The site drops it at the next sync."""
        uid = member("admin")
        ref, d = by_book(book_id, uid)
        if not d:
            return jsonify(error="Bu kitap buradan silinemez."), 404
        for name in (f"uploads/{ref.id}.pdf", f"books/{book_id}.pdf"):
            blob = bucket().get_blob(name)
            if blob:
                blob.delete()
        ref.delete()
        return jsonify(ok=True)

    @app.get("/books/<book_id>/pdf")
    def book_pdf(book_id):
        """A published catalogue PDF straight from the bucket through a short-lived link: the image door cannot pass on an
        answer over 32 MB. Only books/ is reachable, which holds just the PDFs chosen to be public."""
        if not re.fullmatch(r"[a-z0-9-]{3,60}", book_id or ""):
            return jsonify(error="not found"), 404
        blob = bucket().get_blob(f"books/{book_id}.pdf")
        if not blob:
            return jsonify(error="not found"), 404
        c = creds()
        how = "attachment" if request.args.get("dl") == "1" else "inline"
        url = blob.generate_signed_url(version="v4", method="GET", expiration=datetime.timedelta(minutes=30),
                                       service_account_email=c.service_account_email, access_token=c.token,
                                       response_type="application/pdf", response_disposition=f'{how}; filename="{book_id}.pdf"')
        r = redirect(url, 302)
        r.headers["Cache-Control"] = "private, max-age=600"
        return r

    def published():
        """Every published catalogue, grouped by artist, in the data/books format."""
        out = {}
        for s in jobs().where("status", "==", "published").stream():
            d = s.to_dict()
            book = dict(d.get("book") or {})
            if not book.get("id"):
                continue
            book["pdf"] = bool(d.get("pdf", True))
            a = out.setdefault(slug(d["artist"]), {"artist": d["artist"], "books": [], "works": []})
            a["books"].append(book)
            a["works"] += [{k: w[k] for k in PUBLIC if w.get(k) not in ("", None)} for w in d.get("works") or []]
        return out

    PUBLISHED = Kept(bucket, "state/books-published.json", published, ttl=3600)

    @app.get("/books/published")
    def books_published():
        return jsonify(v=1, artists=PUBLISHED.read())

    @app.after_request
    def books_changed(resp):
        """Any change to a book that went through: the published list is worked out again for the next reader."""
        if request.method == "POST" and resp.status_code == 200 and re.match(r"/books/|/pdf/[a-f0-9]{12}/(edit|publish|unpublish|delete)$", request.path):
            PUBLISHED.old()
        return resp
