"""Koleksiyonum: each signed-in person's own collection, private to their account.

A work has any number of photos (front, back, sides, signature, labels) and any number of documents (invoice,
certificate, receipt). Nothing here is public: the records live in Firestore under col/{uid}/items, which browsers cannot
reach (firestore.rules), and the files in the bucket under col/{uid}/, which the image door does not serve. Every request
carries the person's Firebase sign-in and only ever touches their own uid.

"Kataloğu paylaş" builds a PDF of the works in the order they were bought: photos and the details of each work, never
the documents, the price or the private notes.

  GET    /col                                  → {"meta": {...}, "items": [...]}
  POST   /col/meta      {"title", "owner", "source"}  → {"meta": {...}}
  POST   /col/cover     body: a picture       → {"meta": {...}}          (the catalogue's cover; GET ?s=t, DELETE)
  POST   /col/item      {"id"?, fields…}       → {"item": {...}}          (no id: a new work)
  DELETE /col/item/<id>                        → {"ok": true}             (with all its files)
  DELETE /col                                  → {"ok": true}             (everything: when the account is deleted)
  POST   /col/item/<id>/file?kind=photo|doc&name=…   body: the file      → {"item": {...}}
  GET    /col/file/<id>/<fid>?s=t              → the file (s=t: a small copy of a photo)
  DELETE /col/file/<id>/<fid>                  → {"item": {...}}
  POST   /col/pdf       {"ids"?: [...], "source": bool}   → application/pdf   (no ids: every work not sold)
"""
import datetime, io, os, re, secrets

from flask import Response, jsonify, request

ID = re.compile(r"^[0-9a-f]{16}$")
MAX_ITEMS, MAX_FILES, MAX_BYTES = 2000, 80, 25 * 1024 * 1024
DOC_TYPES = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp",
             "image/heic": "heic", "image/heif": "heif"}
TEXT = {  # field: longest length kept
    "artist": 120, "title": 200, "year": 40, "technique": 160, "size": 120, "signature": 160, "edition": 80,
    "description": 3000, "bought": 10, "bought_year": 4, "source": 200, "price": 40, "currency": 8, "notes": 4000,
    # a work that was sold stays in the account, under Satılanlar; everything about the sale is optional and private
    "sold": 1, "sold_date": 10, "sold_price": 40, "sold_currency": 8, "sold_to": 200,
}
class Missing(Exception):
    pass


FONTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")


def _clean(d):
    out = {}
    for k, n in TEXT.items():
        if k in d:
            out[k] = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(d.get(k) or "")).strip()[:n]
    if "bought" in out and out["bought"] and not re.match(r"^\d{4}-\d{2}-\d{2}$", out["bought"]):
        out["bought"] = ""
    if "bought_year" in out and out["bought_year"] and not re.match(r"^(1[6-9]|20)\d{2}$", out["bought_year"]):
        out["bought_year"] = ""
    if out.get("bought"):
        out["bought_year"] = out["bought"][:4]
    if "sold" in out:
        out["sold"] = "1" if out["sold"] in ("1", "true", "True") else ""
    if out.get("sold_date") and not re.match(r"^\d{4}-\d{2}-\d{2}$", out["sold_date"]):
        out["sold_date"] = ""
    return out


def _photo(data):
    """A photo at most 2400px and a 640px copy, both saved again as JPEG, so no camera location or other EXIF is kept."""
    from PIL import Image, ImageOps
    try:
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except Exception:
        return None, None, 0, 0
    im.thumbnail((2400, 2400))
    full = io.BytesIO()
    im.save(full, "JPEG", quality=88)
    w, h = im.size
    im.thumbnail((640, 640))
    small = io.BytesIO()
    im.save(small, "JPEG", quality=80)
    return full.getvalue(), small.getvalue(), w, h


_ABC = {c: i for i, c in enumerate("0123456789abcçdefgğhıijklmnoöprsştuüvwxyz")}
_PLAIN = str.maketrans("âîûêôÂÎÛÊÔ", "aiueoAIUEO")


def _abc(s):
    """A sort key in Turkish alphabetical order (ç after c, ı before i, ö after o …); leading marks ignored."""
    s = re.sub(r"^\W+", "", (s or "").translate(_PLAIN).replace("I", "ı").replace("İ", "i").lower())
    return [_ABC.get(c, 100 + ord(c)) for c in s]


def _order(it):
    """Alphabetical: by artist, then by title; works without an artist come last, oldest added first among equals."""
    a = it.get("artist") or ""
    return (not a, _abc(a), _abc(it.get("title")), it.get("created", ""))


def register(app, member, db, bucket):
    def items(uid):
        return db().collection("col").document(uid).collection("items")

    def own(uid, iid):
        if not ID.match(iid or ""):
            raise Missing
        ref = items(uid).document(iid)
        snap = ref.get()
        if not snap.exists:
            raise Missing
        return ref, snap.to_dict()

    def _meta(uid, change):
        """The catalogue settings with the given fields changed and the rest kept."""
        ref = db().collection("col").document(uid)
        meta = dict((ref.get().to_dict() or {}).get("meta", {}), **change)
        meta = {k: v for k, v in meta.items() if v is not None}
        ref.set({"meta": meta}, merge=["meta"])   # the whole field replaced, so a removed cover is really gone
        return meta

    def out(iid, d):
        return dict(d, id=iid)

    @app.errorhandler(Missing)
    def missing(e):
        return jsonify(error="Bu eser bulunamadı."), 404

    @app.get("/col")
    def col_list():
        uid = member(None)
        meta = (db().collection("col").document(uid).get().to_dict() or {}).get("meta", {})
        rows = [out(s.id, s.to_dict()) for s in items(uid).stream()]
        rows.sort(key=_order)
        return jsonify(meta=meta, items=rows)

    @app.post("/col/meta")
    def col_meta():
        uid = member(None)
        d = request.get_json(silent=True) or {}
        meta = {"title": str(d.get("title") or "").strip()[:120], "owner": str(d.get("owner") or "").strip()[:120],
                "source": bool(d.get("source"))}
        return jsonify(meta=_meta(uid, meta))

    @app.post("/col/cover")
    def col_cover():
        """The catalogue's cover picture (instead of the first work's photo)."""
        uid = member(None)
        data = request.get_data(cache=False)
        if not data or len(data) > MAX_BYTES:
            return jsonify(error="Görsel en fazla 25 MB olabilir."), 400
        full, small, w, h = _photo(data)
        if not full:
            return jsonify(error="Görsel okunamadı. JPEG ya da PNG deneyin."), 400
        bucket().blob(f"col/{uid}/cover.jpg").upload_from_string(full, content_type="image/jpeg")
        bucket().blob(f"col/{uid}/cover.t.jpg").upload_from_string(small, content_type="image/jpeg")
        return jsonify(meta=_meta(uid, {"cover": secrets.token_hex(4)}))

    @app.get("/col/cover")
    def col_cover_get():
        uid = member(None)
        b = bucket().blob(f"col/{uid}/cover{'.t' if request.args.get('s') == 't' else ''}.jpg")
        if not b.exists():
            raise Missing
        r = Response(b.download_as_bytes(), mimetype="image/jpeg")
        r.headers["Cache-Control"] = "private, max-age=3600"
        return r

    @app.delete("/col/cover")
    def col_cover_del():
        uid = member(None)
        for n in ("cover.jpg", "cover.t.jpg"):
            b = bucket().blob(f"col/{uid}/{n}")
            if b.exists():
                b.delete()
        return jsonify(meta=_meta(uid, {"cover": None}))

    @app.post("/col/item")
    def col_save():
        uid = member(None)
        d = request.get_json(silent=True) or {}
        now = datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"
        f = _clean(d)
        if d.get("id"):
            ref, cur = own(uid, d["id"])
            if isinstance(d.get("photo_order"), list):   # reorder photos; the first is the cover
                by = {p["id"]: p for p in cur.get("photos", [])}
                order = [by.pop(x) for x in d["photo_order"] if x in by]
                f["photos"] = order + list(by.values())
            f["updated"] = now
            ref.set(f, merge=True)
            return jsonify(item=out(ref.id, dict(cur, **f)))
        if sum(1 for _ in items(uid).select([]).limit(MAX_ITEMS).stream()) >= MAX_ITEMS:
            return jsonify(error=f"Koleksiyonda en fazla {MAX_ITEMS} eser olabilir."), 400
        iid = secrets.token_hex(8)
        rec = dict({k: "" for k in TEXT}, **f, photos=[], docs=[], created=now, updated=now)
        items(uid).document(iid).set(rec)
        return jsonify(item=out(iid, rec))

    @app.delete("/col")
    def col_wipe():
        """The whole collection, files included: called when the person deletes their account."""
        uid = member(None)
        for b in bucket().list_blobs(prefix=f"col/{uid}/"):
            b.delete()
        for snap in items(uid).stream():
            snap.reference.delete()
        db().collection("col").document(uid).delete()
        return jsonify(ok=True)

    @app.delete("/col/item/<iid>")
    def col_delete(iid):
        uid = member(None)
        ref, cur = own(uid, iid)
        for b in bucket().list_blobs(prefix=f"col/{uid}/{iid}/"):
            b.delete()
        ref.delete()
        return jsonify(ok=True)

    @app.post("/col/item/<iid>/file")
    def col_upload(iid):
        uid = member(None)
        ref, cur = own(uid, iid)
        kind = request.args.get("kind")
        if kind not in ("photo", "doc"):
            return jsonify(error="Dosya türü anlaşılamadı."), 400
        if len(cur.get("photos", [])) + len(cur.get("docs", [])) >= MAX_FILES:
            return jsonify(error=f"Bir esere en fazla {MAX_FILES} dosya eklenebilir."), 400
        data = request.get_data(cache=False)
        if not data or len(data) > MAX_BYTES:
            return jsonify(error="Dosya en fazla 25 MB olabilir."), 400
        name = re.sub(r"[\x00-\x1f/\\]", "", request.args.get("name", ""))[:140] or ("Fotoğraf" if kind == "photo" else "Belge")
        fid = secrets.token_hex(8)
        base = f"col/{uid}/{iid}/{fid}"
        if kind == "photo":
            full, small, w, h = _photo(data)
            if not full:
                return jsonify(error="Fotoğraf okunamadı. JPEG ya da PNG deneyin."), 400
            bucket().blob(base + ".jpg").upload_from_string(full, content_type="image/jpeg")
            bucket().blob(base + ".t.jpg").upload_from_string(small, content_type="image/jpeg")
            entry = {"id": fid, "name": name, "w": w, "h": h}
            field = "photos"
        else:
            ctype = (request.content_type or "").split(";")[0].strip().lower()
            sniff = "application/pdf" if data[:5] == b"%PDF-" else "image/jpeg" if data[:3] == b"\xff\xd8\xff" else \
                "image/png" if data[:4] == b"\x89PNG" else "image/webp" if data[8:12] == b"WEBP" else \
                ctype if ctype in ("image/heic", "image/heif") else ""
            if sniff not in DOC_TYPES:
                return jsonify(error="Belge PDF, JPEG, PNG ya da HEIC olabilir."), 400
            bucket().blob(base + "." + DOC_TYPES[sniff]).upload_from_string(data, content_type=sniff)
            entry = {"id": fid, "name": name, "type": sniff, "ext": DOC_TYPES[sniff], "bytes": len(data),
                     "at": datetime.date.today().isoformat()}
            field = "docs"
        from google.cloud import firestore
        ref.update({field: firestore.ArrayUnion([entry])})
        cur[field] = cur.get(field, []) + [entry]
        return jsonify(item=out(iid, cur))

    def find(cur, fid):
        for p in cur.get("photos", []):
            if p["id"] == fid:
                return "photos", p, "jpg"
        for p in cur.get("docs", []):
            if p["id"] == fid:
                return "docs", p, p["ext"]
        raise Missing

    @app.get("/col/file/<iid>/<fid>")
    def col_file(iid, fid):
        uid = member(None)
        _, cur = own(uid, iid)
        field, entry, ext = find(cur, fid)
        small = field == "photos" and request.args.get("s") == "t"
        blob = bucket().blob(f"col/{uid}/{iid}/{fid}" + (".t.jpg" if small else "." + ext))
        data = blob.download_as_bytes()
        r = Response(data, mimetype=entry.get("type", "image/jpeg"))
        r.headers["Cache-Control"] = "private, max-age=3600"
        return r

    @app.delete("/col/file/<iid>/<fid>")
    def col_unfile(iid, fid):
        uid = member(None)
        ref, cur = own(uid, iid)
        field, entry, ext = find(cur, fid)
        for name in ([f"{fid}.jpg", f"{fid}.t.jpg"] if field == "photos" else [f"{fid}.{ext}"]):
            b = bucket().blob(f"col/{uid}/{iid}/{name}")
            if b.exists():
                b.delete()
        cur[field] = [p for p in cur.get(field, []) if p["id"] != fid]
        ref.update({field: cur[field]})
        return jsonify(item=out(iid, cur))

    @app.post("/col/pdf")
    def col_pdf():
        uid = member(None)
        d = request.get_json(silent=True) or {}
        meta = (db().collection("col").document(uid).get().to_dict() or {}).get("meta", {})
        rows = [out(s.id, s.to_dict()) for s in items(uid).stream()]
        ids = d.get("ids")
        if isinstance(ids, list) and ids:
            rows = [r for r in rows if r["id"] in set(ids)]
        else:   # the whole collection: the works still owned
            rows = [r for r in rows if not r.get("sold")]
        rows.sort(key=_order)
        if not rows:
            return jsonify(error="Katalogda gösterilecek eser yok."), 400

        def photo(iid, fid, side):
            from PIL import Image
            im = Image.open(io.BytesIO(bucket().blob(f"col/{uid}/{iid}/{fid}.jpg").download_as_bytes())).convert("RGB")
            im.thumbnail((side, side))
            return im

        def cover(side):
            from PIL import Image
            b = bucket().blob(f"col/{uid}/cover.jpg")
            if not meta.get("cover") or not b.exists():
                return None
            im = Image.open(io.BytesIO(b.download_as_bytes())).convert("RGB")
            im.thumbnail((side, side))
            return im

        pdf = build_pdf(rows, meta, photo, bool(d.get("source", meta.get("source"))), cover)
        return Response(pdf, mimetype="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="koleksiyon.pdf"', "Cache-Control": "no-store"})


# ---------- the catalogue PDF ----------
MONTHS = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]


def _fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if "Serif" in pdfmetrics.getRegisteredFontNames():
        return
    for name, f in (("Serif", "serif.ttf"), ("SerifIt", "serif-italic.ttf"), ("Sans", "sans.ttf"), ("SansB", "sans-bold.ttf")):
        pdfmetrics.registerFont(TTFont(name, os.path.join(FONTS, f)))


def build_pdf(rows, meta, photo, source=False, cover=None):
    """rows in alphabetical order (artist, then title); photo(item_id, photo_id, longest_side) -> PIL image; cover(longest_side) -> PIL image or None.
    Never shows documents, prices, notes, purchase dates or anything about a sale."""
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Paragraph
    from xml.sax.saxutils import escape

    _fonts()
    W, H = A4
    M = 20 * mm
    ink, muted, line = HexColor("#1c1a17"), HexColor("#77706a"), HexColor("#d9d3cb")
    title = meta.get("title") or "Koleksiyon"
    owner = meta.get("owner") or ""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(title)
    c.setAuthor(owner or "1622art.com")
    c.setCreator("16/22 Müzayede Rehberi · 1622art.com")
    today = datetime.date.today()
    page = [0]

    def foot():
        page[0] += 1
        c.setFont("Sans", 7.5)
        c.setFillColor(muted)
        c.drawString(M, 11 * mm, title + (" · " + owner if owner else ""))
        c.drawRightString(W - M, 11 * mm, str(page[0]))

    def fit(im, x, y, w, h):
        """Draw a picture as large as fits in the box, centred, keeping its shape; returns the drawn box."""
        r = min(w / im.width, h / im.height)
        dw, dh = im.width * r, im.height * r
        dx, dy = x + (w - dw) / 2, y + (h - dh) / 2
        j = io.BytesIO()
        im.save(j, "JPEG", quality=84)   # embedded as JPEG, so a catalogue stays a few MB
        j.seek(0)
        c.drawImage(ImageReader(j), dx, dy, dw, dh)
        return dx, dy, dw, dh

    def para(text, style, x, y, w):
        p = Paragraph(text, style)
        _, ph = p.wrap(w, H)
        p.drawOn(c, x, y - ph)
        return ph

    def lines(text, size, width, font="Sans"):
        from reportlab.pdfbase.pdfmetrics import stringWidth
        out, cur = [], ""
        for word in text.split():
            t = (cur + " " + word).strip()
            if stringWidth(t, font, size) <= width or not cur:
                cur = t
            else:
                out.append(cur)
                cur = word
        return out + ([cur] if cur else [])

    # cover: the chosen cover picture, else the first work's photo; the title, the owner
    pic = cover(1800) if cover else None
    first = next((r for r in rows if r.get("photos")), None)
    if pic is None and first:
        pic = photo(first["id"], first["photos"][0]["id"], 1800)
    if pic is not None:
        fit(pic, M, H * .36, W - 2 * M, H * .5)
    c.setFillColor(ink)
    c.setFont("Serif", 40)
    y = H * .36 - 22 * mm
    for ln in lines(title, 40, W - 2 * M, "Serif")[:2]:
        c.drawString(M, y, ln)
        y -= 15 * mm
    c.setFont("Sans", 10)
    c.setFillColor(muted)
    sub = [s for s in (owner, f"{len(rows)} eser", f"{MONTHS[today.month - 1]} {today.year}") if s]
    c.drawString(M, y + 4 * mm, " · ".join(sub))
    c.setStrokeColor(line)
    c.line(M, 30 * mm, W - M, 30 * mm)
    c.showPage()

    # list of works
    if len(rows) > 1:
        c.setFillColor(ink)
        c.setFont("Serif", 24)
        c.drawString(M, H - M - 10 * mm, "Eserler")
        y = H - M - 24 * mm
        for n, it in enumerate(rows, 1):
            if y < 25 * mm:
                foot()
                c.showPage()
                y = H - M - 10 * mm
            c.setFont("Sans", 8)
            c.setFillColor(muted)
            c.drawString(M, y, f"{n:02d}")
            c.setFillColor(ink)
            c.setFont("Serif", 13)
            c.drawString(M + 12 * mm, y, (it.get("artist") or "Sanatçı belirtilmemiş")[:60])
            c.setFont("SerifIt", 12)
            c.setFillColor(muted)
            c.drawString(M + 80 * mm, y, (it.get("title") or "")[:48])
            y -= 9 * mm
        foot()
        c.showPage()

    body = ParagraphStyle("b", fontName="Sans", fontSize=9, leading=13.5, textColor=ink)
    for n, it in enumerate(rows, 1):
        photos = it.get("photos", [])
        top = H - M
        if photos:
            box_h = H * .5 if len(photos) > 1 else H * .58
            fit(photo(it["id"], photos[0]["id"], 2000), M, top - box_h, W - 2 * M, box_h)
            top -= box_h + 6 * mm
            more = photos[1:9]
            if more:
                tw = (W - 2 * M - 3 * 4 * mm) / 4
                th = tw * .8
                for row in range(0, len(more), 4):
                    for j, p in enumerate(more[row:row + 4]):
                        fit(photo(it["id"], p["id"], 700), M + j * (tw + 4 * mm), top - th, tw, th)
                    top -= th + 4 * mm
                    if row == 0 and len(more) > 4 and top - th < 70 * mm:
                        break
                top -= 2 * mm
        c.setFont("Sans", 8)
        c.setFillColor(muted)
        c.drawString(M, top - 4 * mm, f"{n:02d}")
        c.setFillColor(ink)
        c.setFont("Serif", 22)
        top -= 4 * mm
        for ln in lines(it.get("artist") or "Sanatçı belirtilmemiş", 22, W - 2 * M - 14 * mm, "Serif")[:2]:
            c.drawString(M + 12 * mm, top, ln)
            top -= 8.5 * mm
        if it.get("title"):
            c.setFont("SerifIt", 15)
            for ln in lines(it["title"], 15, W - 2 * M - 14 * mm, "SerifIt")[:2]:
                c.drawString(M + 12 * mm, top, ln)
                top -= 6.5 * mm
        top -= 2 * mm
        facts = [("Tarih", it.get("year")), ("Teknik", it.get("technique")), ("Ölçü", it.get("size")),
                 ("Baskı", it.get("edition")), ("İmza", it.get("signature")),
                 ("Kaynak", it.get("source") if source else "")]
        for k, v in facts:
            if not v:
                continue
            c.setFont("Sans", 8)
            c.setFillColor(muted)
            c.drawString(M + 12 * mm, top, k)
            c.setFillColor(ink)
            c.setFont("Sans", 9)
            for ln in lines(v, 9, W - 2 * M - 42 * mm)[:3]:
                c.drawString(M + 40 * mm, top, ln)
                top -= 5 * mm
            top -= .5 * mm
        if it.get("description") and top > 30 * mm:
            top -= 3 * mm
            text = escape(it["description"]).replace("\n", "<br/>")
            p = Paragraph(text, body)
            _, ph = p.wrap(W - 2 * M - 12 * mm, H)
            if ph > top - 22 * mm:   # long text: continue on a page of its own
                foot()
                c.showPage()
                top = H - M
            para(text, body, M + 12 * mm, top, W - 2 * M - 12 * mm)
        foot()
        c.showPage()
    c.save()
    return buf.getvalue()
