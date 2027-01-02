"""Koleksiyonum: each signed-in person's own collection, private to their account.

A work has any number of photos (front, back, sides, signature, labels) and any number of documents (invoice,
certificate, receipt). Nothing here is public: the records live in Firestore under col/{uid}/items, which browsers cannot
reach (firestore.rules), and the files in the bucket under col/{uid}/, which the image door does not serve. Every request
carries the person's Firebase sign-in and only ever touches their own uid.

"Kataloğu paylaş" builds a PDF of the works A–Z by artist: a cover, the list of works, then photos and the details of each work, never
the documents, the price or the private notes.

  GET    /col                                  → {"meta": {...}, "items": [...]}
  POST   /col/meta      {"title", "owner", "source", "cover_style"?}  → {"meta": {...}}   (cover_style: see cover_style())
  POST   /col/cover     body: a picture       → {"meta": {...}}          (the catalogue's cover; GET ?s=t, DELETE)
  POST   /col/item      {"id"?, fields…}       → {"item": {...}}          (no id: a new work)
  DELETE /col/item/<id>                        → {"ok": true}             (with all its files)
  DELETE /col                                  → {"ok": true}             (everything: when the account is deleted)
  POST   /col/item/<id>/file?kind=photo|doc&name=…   body: the file      → {"item": {...}}
  GET    /col/file/<id>/<fid>?s=t              → the file (s=t: a small copy of a photo)
  DELETE /col/file/<id>/<fid>                  → {"item": {...}}
  POST   /col/pdf       {"ids"?: [...], "source": bool, "cover"?: bool}   → application/pdf   (no ids: every work not sold; cover false: no cover page)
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
class Locked(Exception):
    pass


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

    def free(uid, iid, sale=None):
        """A work in auction or sold there keeps its record as it was: no change, no photo or document, no deletion. Only the sale itself
        (sale: the fields being written) is noted once, when the auction has sold it."""
        st = {x.to_dict().get("status") for x in db().collection("market_listings").where("col", "==", iid).stream() if x.to_dict().get("uid") == uid}
        if "auction" in st:
            raise Locked("Bu eser açık artırmada; bilgileri, fotoğrafları ve belgeleri değiştirilemez.")
        if "sold" in st and not sale:
            raise Locked("Bu eser açık artırmada satıldı; artık değiştirilemez.")

    @app.errorhandler(Locked)
    def locked(e):
        return jsonify(error=str(e)), 400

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
        if "cover_style" in d:
            meta["cover_style"] = cover_style(d["cover_style"])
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
            free(uid, ref.id, sale=not cur.get("sold") and "photo_order" not in d and all(k.startswith("sold") for k in f))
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
        free(uid, iid)
        for b in bucket().list_blobs(prefix=f"col/{uid}/{iid}/"):
            b.delete()
        ref.delete()
        return jsonify(ok=True)

    @app.post("/col/item/<iid>/file")
    def col_upload(iid):
        uid = member(None)
        ref, cur = own(uid, iid)
        free(uid, iid)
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
        free(uid, iid)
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

        style = cover_style(d["cover_style"] if isinstance(d.get("cover_style"), dict) else meta.get("cover_style"))
        pdf = build_pdf(rows, meta, photo, bool(d.get("source", meta.get("source"))), cover, d.get("cover", True) is not False, style)
        return Response(pdf, mimetype="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="koleksiyon.pdf"', "Cache-Control": "no-store"})


# ---------- the catalogue PDF ----------
MONTHS = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]


def _fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if "Serif" in pdfmetrics.getRegisteredFontNames():
        return
    for name, f in (("Serif", "serif.ttf"), ("SerifIt", "serif-italic.ttf"), ("Sans", "sans.ttf"),
                    ("Playfair", "playfair.ttf"), ("Bodoni", "bodoni.ttf"), ("Mont", "montserrat.ttf"),
                    ("Title", "title.ttf"), ("Text", "text.ttf"), ("TextIt", "text-italic.ttf")):
        pdfmetrics.registerFont(TTFont(name, os.path.join(FONTS, f)))


# ---------- how the cover looks: chosen on the site, kept in meta["cover_style"]
COVER_FONTS = {"serif": "Serif", "italic": "SerifIt", "playfair": "Playfair", "bodoni": "Bodoni", "sans": "Sans", "geo": "Mont"}
COVER_SIZES = {"s": 30, "m": 38, "l": 48}


def cover_style(d):
    """The cover's look, checked: background and text colour (#rrggbb; no text colour = chosen to suit the background),
    the title's typeface and size, the small line at the top, and whether the picture, its white mat, the hairline frame
    and the count-and-date line are shown."""
    d = d if isinstance(d, dict) else {}

    def colour(v, dflt):
        return v.lower() if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v) else dflt

    on = lambda k: d.get(k, True) is not False
    return {"bg": colour(d.get("bg"), "#f4efe7"), "ink": colour(d.get("ink"), ""),
            "font": d.get("font") if d.get("font") in COVER_FONTS else "serif",
            "size": d.get("size") if d.get("size") in COVER_SIZES else "m",
            "label": re.sub(r"\s+", " ", str(d.get("label", "Koleksiyon"))).strip()[:40],
            "pic": on("pic"), "mat": on("mat"), "frame": on("frame"), "info": on("info")}


def _rgb(h):
    return [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]


def _mix(a, b, t):
    """Colour a moved t of the way to colour b (both #rrggbb)."""
    from reportlab.lib.colors import Color
    return Color(*[x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b))])


def _upper(s):
    """Turkish capitals: i → İ, ı → I."""
    return s.replace("i", "İ").replace("ı", "I").upper()


def build_pdf(rows, meta, photo, source=False, cover=None, cover_page=True, style=None):
    """rows in alphabetical order (artist, then title); photo(item_id, photo_id, longest_side) -> PIL image; cover(longest_side) -> PIL image or None.
    cover_page False leaves out the cover: the book starts with the list of works (or, for one work, the work).
    Never shows documents, prices, notes, purchase dates or anything about a sale, except a work on sale's own
    asking price ("sale_price", set only by market.py's catalogue of a seller's works on sale).

    Every page is laid out on one centre line inside the same frame, an equal margin M on all four sides: pictures and
    text are centred, and each page's content is centred top to bottom, so the white around it is the same on the left
    and right and at the top and bottom. A running title sits in the top margin and the page number in the bottom one,
    the same distance from the frame. The list of works gives each work's page, so the book is laid out twice: once to
    count pages, once to draw."""
    _fonts()
    cache = {}

    def pic(iid, fid, side):
        k = (iid, fid, side)
        if k not in cache:
            cache[k] = photo(iid, fid, side)
        return cache[k]

    cov = [None, False]

    def cover_pic(side):
        if not cov[1]:
            cov[:] = [cover(side) if cover else None, True]
        return cov[0]

    style = style or cover_style({})
    first = _render(rows, meta, pic, source, cover_pic, None, cover_page, style)
    return _render(rows, meta, pic, source, cover_pic, first, cover_page, style)


def _render(rows, meta, photo, source, cover, pages_of, cover_page=True, style=None):
    from reportlab.lib.colors import HexColor, white
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Paragraph
    from xml.sax.saxutils import escape

    dry = pages_of is None   # the first pass only counts pages
    W, H = A4
    M = 20 * mm               # the same margin on every side
    CX = W / 2
    FW, FH = W - 2 * M, H - 2 * M
    ink, muted, line = HexColor("#1c1a17"), HexColor("#7a7269"), HexColor("#cdc4b7")
    paper = HexColor("#f4efe7")
    title = meta.get("title") or "Koleksiyon"
    owner = meta.get("owner") or ""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(title)
    c.setAuthor(owner or "1622art.com")
    c.setCreator("16/22 Müzayede Rehberi · 1622art.com")
    today = datetime.date.today()
    page = [1]
    found = {}

    def spaced(text, y, font, size, color, cs=1.6, x=None, right=False):
        """A line of letter-spaced capitals, centred on x (default: the page's centre line)."""
        w = stringWidth(text, font, size) + cs * max(0, len(text) - 1)
        x0 = (CX if x is None else x) - (w if right else w / 2)
        c.saveState()   # the letter spacing must not carry over to what is drawn next
        t = c.beginText(x0, y)
        t.setFont(font, size)
        t.setCharSpace(cs)
        t.setFillColor(color)
        t.textOut(text)
        c.drawText(t)
        c.restoreState()

    def centred(text, y, font, size, color):
        c.setFont(font, size)
        c.setFillColor(color)
        c.drawCentredString(CX, y, text)

    def turn():
        """Ends a page: the running title in the top margin and the page number in the bottom one."""
        spaced(_upper(title)[:70], H - M / 2 - 1.2 * mm, "Text", 6.5, muted, 1.4)
        c.setFont("Text", 7.5)
        c.setFillColor(muted)
        c.drawCentredString(CX, M / 2 - 1.2 * mm, str(page[0]))
        c.showPage()
        page[0] += 1

    def scale(im, w, h):
        r = min(w / im.width, h / im.height)
        return im.width * r, im.height * r

    def draw(im, x, y, w, h):
        if dry:
            return
        j = io.BytesIO()
        im.save(j, "JPEG", quality=84)   # embedded as JPEG, so a catalogue stays a few MB
        j.seek(0)
        c.drawImage(ImageReader(j), x, y, w, h)

    def lines(text, size, width, font="Text"):
        out, cur = [], ""
        for word in text.split():
            t = (cur + " " + word).strip()
            if stringWidth(t, font, size) <= width or not cur:
                cur = t
            else:
                out.append(cur)
                cur = word
        return out + ([cur] if cur else [])

    def clip(text, font, size, width):
        if stringWidth(text, font, size) <= width:
            return text
        while text and stringWidth(text + "…", font, size) > width:
            text = text[:-1]
        return text.rstrip() + "…"

    # ---------- cover: by default warm paper, a hairline frame, the picture in a white mat, then title, owner, count and
    # date; the colours, the title's typeface and size and each of these parts follow the chosen style
    if cover_page:
        st = style or cover_style({})
        bg = st["bg"]
        dark = sum(w * x for w, x in zip((.2126, .7152, .0722), _rgb(bg))) < .5
        fg = st["ink"] or ("#f4efe7" if dark else "#1c1a17")
        cink, cmuted, cline = HexColor(fg), _mix(fg, bg, .42), _mix(fg, bg, .72)
        tf, ts = COVER_FONTS[st["font"]], COVER_SIZES[st["size"]]
        step = ts * .355 * mm
        of = "SerifIt" if tf in ("Serif", "SerifIt", "Playfair", "Bodoni") else tf
        c.setFillColor(HexColor(bg))
        c.rect(0, 0, W, H, stroke=0, fill=1)
        if st["frame"]:
            c.setStrokeColor(cline)
            c.setLineWidth(.5)
            c.rect(M / 2, M / 2, W - M, H - M, stroke=1, fill=0)
        im = cover(1800) if st["pic"] else None
        lead = next((r for r in rows if r.get("photos")), None)
        if im is None and lead and st["pic"]:
            im = photo(lead["id"], lead["photos"][0]["id"], 1800)
        tl = lines(title, ts, FW - 16 * mm, tf)[:2]
        meta_line = _upper(" · ".join(s for s in (f"{len(rows)} eser", f"{MONTHS[today.month - 1]} {today.year}")))
        text_h = 9 * mm + step * len(tl) + 9 * mm + (8 * mm if owner else 0) + (7 * mm if st["info"] else 0)
        mat = 4.5 * mm if st["mat"] else 0
        if im is not None:
            iw, ih = scale(im, FW - 24 * mm, FH - text_h - 34 * mm)
            group = ih + 2 * mat + 14 * mm + text_h
        else:
            iw = ih = 0
            group = text_h
        top = H - M - (FH - group) / 2 - 5 * mm      # the line at the top takes the top of the frame
        if st["label"]:
            spaced(_upper(st["label"]), H - M - 4 * mm, "Text", 6.5, cmuted, 3)
        if im is not None:
            if mat:
                c.setFillColor(white)
                c.setStrokeColor(cline)
                c.rect(CX - iw / 2 - mat, top - ih - 2 * mat, iw + 2 * mat, ih + 2 * mat, stroke=1, fill=1)
            draw(im, CX - iw / 2, top - ih - mat, iw, ih)
            top -= ih + 2 * mat + 14 * mm
        y = top - 9 * mm
        for ln in tl:
            centred(ln, y, tf, ts, cink)
            y -= step
        c.setStrokeColor(cmuted)
        c.setLineWidth(.6)
        c.line(CX - 9 * mm, y + 6.5 * mm, CX + 9 * mm, y + 6.5 * mm)
        y -= 3 * mm
        if owner:
            centred(owner, y, of, 16, cink)
            y -= 8 * mm
        if st["info"]:
            spaced(meta_line, y, "Text", 6.5, cmuted, 2)
        c.showPage()
        page[0] += 1

    # ---------- the list of works: number, artist and title, dotted to the work's page, edge to edge in the frame
    if len(rows) > 1:
        y = H - M - 8 * mm
        centred("Eserler", y, "Title", 20, ink)
        y -= 16 * mm
        for n, it in enumerate(rows, 1):
            if y < M + 4 * mm:
                turn()
                y = H - M - 4 * mm
            c.setFont("Text", 7.5)
            c.setFillColor(muted)
            c.drawString(M, y, f"{n:02d}")
            pg = str(pages_of.get(n, "")) if pages_of else ""
            c.setFont("Text", 8.5)
            c.drawRightString(W - M, y, pg)
            room = FW - 10 * mm - 14 * mm
            a = clip(it.get("artist") or "Sanatçı belirtilmemiş", "Title", 11, room)
            c.setFillColor(ink)
            c.setFont("Title", 11)
            c.drawString(M + 10 * mm, y, a)
            x = M + 10 * mm + stringWidth(a, "Title", 11)
            if it.get("title"):
                t = clip(it["title"], "TextIt", 9.5, room - stringWidth(a, "Title", 11) - 4 * mm)
                if t and t != "…":
                    c.setFont("TextIt", 9.5)
                    c.setFillColor(muted)
                    c.drawString(x + 3 * mm, y, t)
                    x += 3 * mm + stringWidth(t, "TextIt", 9.5)
            c.setFillColor(line)
            c.setFont("Text", 8)
            dot = stringWidth(". ", "Text", 8)
            d0, d1 = x + 3 * mm, W - M - 8 * mm
            if d1 - d0 > dot * 2:
                c.drawString(d0, y, ". " * int((d1 - d0) / dot))
            y -= 9 * mm
        turn()

    # ---------- one page per work: the picture, its other photos, then the details, all on the centre line and the
    # whole group centred top to bottom
    body = ParagraphStyle("b", fontName="Text", fontSize=8.5, leading=13.5, textColor=ink, alignment=TA_JUSTIFY)
    short = ParagraphStyle("s", parent=body, alignment=TA_CENTER)
    LW = W / 2 - M - 4 * mm       # width of a detail's value, right of the centre line
    for n, it in enumerate(rows, 1):
        found[n] = page[0]
        photos = it.get("photos", [])
        artist = lines(it.get("artist") or "Sanatçı belirtilmemiş", 18, FW, "Title")[:2]
        ttl = lines(it.get("title") or "", 12, FW, "TextIt")[:2]
        facts = [(k, lines(v, 8.5, LW)[:3]) for k, v in (
            ("Tarih", it.get("year")), ("Teknik", it.get("technique")), ("Ölçü", it.get("size")),
            ("Baskı", it.get("edition")), ("İmza", it.get("signature")), ("Kaynak", it.get("source") if source else ""),
            ("Fiyat", it.get("sale_price"))) if v]   # sale_price: only works on sale (market.py) carry it, never a collection's
        desc = escape(it.get("description") or "").replace("\n", "<br/>")
        p = None
        if desc:
            p = Paragraph(desc, body if len(desc) > 160 else short)
            _, ph = p.wrap(min(FW, 125 * mm), H)
        cap = 7 * mm + 8.5 * mm * len(artist) + 6.5 * mm * len(ttl) + (10 * mm if facts else 0) + \
            sum(4.8 * mm * len(v) + 1.2 * mm for _, v in facts)
        more = photos[1:9]
        tw, th, tg = 30 * mm, 24 * mm, 4 * mm
        trows = (len(more) + 3) // 4
        thumbs = trows * th + (trows - 1) * tg + 6 * mm if more else 0
        room = FH - cap - thumbs - 10 * mm
        own_page = p is not None and room - (ph + 6 * mm) < FH * .4   # a long text goes on the next page
        if p is not None and not own_page:
            cap += ph + 6 * mm
            room -= ph + 6 * mm
        im = None
        if photos:
            im = photo(it["id"], photos[0]["id"], 2000)
            iw, ih = scale(im, FW, min(room, FH * .62))
        else:
            iw = ih = 0
        group = (ih + 10 * mm if im else 0) + thumbs + cap
        top = H - M - (FH - group) / 2
        if im:
            draw(im, CX - iw / 2, top - ih, iw, ih)
            top -= ih + 10 * mm
        if more:
            for r in range(trows):
                part = more[r * 4:r * 4 + 4]
                x = CX - (len(part) * tw + (len(part) - 1) * tg) / 2
                for q in part:
                    t = photo(it["id"], q["id"], 700)
                    sw, sh = scale(t, tw, th)
                    draw(t, x + (tw - sw) / 2, top - th + (th - sh) / 2, sw, sh)
                    x += tw + tg
                top -= th + tg
            top -= 6 * mm - tg
        spaced(f"{n:02d}", top - 3 * mm, "Text", 7, muted, 1.5)
        top -= 7 * mm
        for ln in artist:
            top -= 6.5 * mm
            centred(ln, top, "Title", 18, ink)
            top -= 2 * mm
        for ln in ttl:
            top -= 5.5 * mm
            centred(ln, top, "TextIt", 12, muted)
            top -= 1 * mm
        if facts:
            top -= 4 * mm
            c.setStrokeColor(line)
            c.setLineWidth(.5)
            c.line(CX - 8 * mm, top, CX + 8 * mm, top)
            top -= 6 * mm
            for k, v in facts:
                spaced(_upper(k), top + .3 * mm, "Text", 6.5, muted, 1.2, x=CX - 4 * mm, right=True)
                c.setFillColor(ink)
                c.setFont("Text", 8.5)
                for ln in v:
                    c.drawString(CX + 4 * mm, top, ln)
                    top -= 4.8 * mm
                top -= 1.2 * mm
        if p is not None and not own_page:
            top -= 6 * mm
            p.drawOn(c, CX - min(FW, 125 * mm) / 2, top - ph)
        if own_page:
            turn()
            pw = min(FW, 125 * mm)
            _, ph = p.wrap(pw, FH)
            p.drawOn(c, CX - pw / 2, H - M - (FH - ph) / 2 - ph)
        turn()
    c.save()
    return found if dry else buf.getvalue()
