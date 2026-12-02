#!/usr/bin/env python3
"""Turn an uploaded catalogue PDF into artworks (Cloud Run job pdf-1622, started by the ig-1622 service).

    python process.py <job id>

For the PDF at gs://16-22/uploads/<job id>.pdf:
  - page 1 becomes the cover picture
  - on every page the artworks are found as the busy blocks that stand out from the page colour (the same method used
    for the Mustafa Ayaz catalogues), cut out at full resolution and stored as i/<key>.jpg, where
    key = img_key("book:" + work id), the scheme the site and the image door already use for catalogue works
  - with a Claude key, Claude reads every page (the whole page with the detector's blocks numbered, plus a zoomed view
    of its printed text). It decides which pictures are complete artworks, where each one is (snapped to the
    detector's exact edges when they agree) and copies its caption: title, technique, size, year, the artist when it is
    someone else, and the English versions of title and technique. Works it is unsure about get q=1 and a short
    Turkish reason in n, for the review screen. The first pages fill in the book's year and publisher when left blank.
    Without a key the detector's cut-outs are kept with empty details, for the admin to fill in.
The result is written to Firestore art1622-web/pdf_jobs/<job id> with status "review".
"""
import base64, io, json, os, re, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

import cv2
import pymupdf as fitz
import numpy as np
from google.cloud import firestore, storage

BUCKET = os.environ.get("BUCKET", "16-22")
MODEL = "claude-opus-5-5"
TR = str.maketrans("çğıöşüÇĞİÖŞÜâîûÂÎÛ", "cgiosuCGIOSUaiuAIU")
MAX_SIDE = 2600   # longest side of a page render for cutting


def secret(name):
    v = (os.environ.get(name) or "").strip()
    return "" if v in ("", "unset") else v


def img_key(url):
    out = []
    for seed in (0x811C9DC5, 0x01000193):
        h = seed
        for b in url.encode("utf8"):
            h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
        out.append("%08x" % h)
    return "".join(out)


def slug(s):
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").translate(TR).lower()).strip("-")
    return s[:40].strip("-") or "katalog"


def render(page, side):
    r = page.rect
    z = min(4.0, side / max(r.width, r.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
    return cv2.cvtColor(np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3), cv2.COLOR_RGB2BGR)


def boxes(img):
    """Blocks that differ from the page colour: pictures. Reading order, top to bottom then left to right."""
    h, w = img.shape[:2]
    s = 900 / max(h, w)
    small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32)
    border = np.concatenate([lab[:12].reshape(-1, 3), lab[-12:].reshape(-1, 3), lab[:, :12].reshape(-1, 3), lab[:, -12:].reshape(-1, 3)])
    bg = np.median(border, axis=0)
    mask = (np.sqrt(((lab - bg) ** 2).sum(axis=2)) > 22).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((13, 13), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(mask, 8)
    H, W = small.shape[:2]
    out = []
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        if bw * bh < 0.035 * W * H or min(bw, bh) < 0.1 * min(W, H) or area / (bw * bh) < 0.45:
            continue
        if bw > 0.985 * W and bh > 0.985 * H:   # a full-page picture: take the page itself
            return [[0, 0, w, h]]
        out.append([int(x / s), int(y / s), int((x + bw) / s), int((y + bh) / s)])
    return sorted(out, key=lambda b: (b[1] // max(1, h // 8), b[0]))


def page_colour(img):
    edge = np.concatenate([img[:10].reshape(-1, 3), img[-10:].reshape(-1, 3), img[:, :10].reshape(-1, 3), img[:, -10:].reshape(-1, 3)])
    return np.median(edge, axis=0).astype(np.float32)


def tighten(img, b, bg):
    """Trim a found block to the picture itself: captions printed under or beside it are mostly page colour with a few
    letters, while a picture row is mostly colour. Keeps the longest run of picture rows, then of picture columns."""
    x0, y0, x1, y1 = b
    part = img[y0:y1, x0:x1].astype(np.float32)
    if part.size == 0:
        return b
    on = np.sqrt(((part - bg) ** 2).sum(axis=2)) > 30

    def run(frac, gap):
        best, start, last = (0, len(frac)), None, -1
        best_len = 0
        for i, f in enumerate(list(frac) + [0]):
            if i < len(frac) and f > 0.5:
                if start is None:
                    start = i
                last = i
            elif start is not None and i - last > gap:
                if last - start + 1 > best_len:
                    best_len, best = last - start + 1, (start, last + 1)
                start = None
        return best

    r0, r1 = run(on.mean(axis=1), max(2, on.shape[0] // 100))
    c0, c1 = run(on[r0:r1].mean(axis=0), max(2, on.shape[1] // 100))
    if (r1 - r0) < 0.4 * on.shape[0] or (c1 - c0) < 0.4 * on.shape[1]:
        return b   # nothing sensible to trim to
    return [x0 + c0, y0 + r0, x0 + c1, y0 + r1]


def jpeg(img, side=None, q=90):
    if side and max(img.shape[:2]) > side:
        f = side / max(img.shape[:2])
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])[1].tobytes()


SYSTEM = (
    "You catalogue Turkish art exhibition catalogues for an art archive. You get one catalogue page at a time as two "
    "pictures: (1) the whole page, with thin numbered red boxes around blocks an image detector found there (they can "
    "be wrong: a box may miss a work, hold two works, include the caption, or frame a non-artwork); (2) a zoomed view "
    "of the strips just below and above each red box, with faint print darkened, so small captions can be read.\n\n"
    "List every complete artwork shown on the page: paintings, drawings, prints, sculptures, ceramics, calligraphy, "
    "photographs of works. Leave out the artist's portrait, people at the opening, installation or gallery views, "
    "logos, and decorative elements. A close-up of a work that is shown complete elsewhere is kind \"detail\".\n\n"
    "For each artwork give its box as [left, top, right, bottom] in thousandths of the page picture's width and height "
    "(0-1000), covering the picture only, never its caption. If one of the numbered red boxes frames exactly that "
    "picture, also give its number; otherwise give 0.\n\n"
    "Read the caption that belongs to each artwork. Captions are often bilingual, as in \"İSİMSİZ / UNTITLED\" or "
    "\"Tuval üzerine yağlıboya / Oil on canvas\": put the Turkish part in title and technique and the English part in "
    "title_en and technique_en. Write size as printed, normalised to the form \"150 x 120 cm\". year is the year the "
    "work was made. artist only when the caption names someone other than the catalogue's artist. Copy words exactly "
    "as printed with Turkish characters (ı, İ, ş, ğ, ç, ö, ü); fix only obvious letter case, so \"İSİMSİZ\" becomes "
    "\"İsimsiz\". Never invent: use \"\" for anything not printed.\n\n"
    "Set sure to false when you could not read part of the caption, when the caption may belong to another work, "
    "when the caption seems to be on another page or in a list, or when you are unsure the picture is a complete "
    "artwork; say why in note, in short Turkish (e.g. \"Ölçü okunamadı\"). Otherwise sure is true and note is \"\".")

WORK = {
    "type": "object",
    "properties": {
        "box": {"type": "array", "items": {"type": "integer"}},
        "red_box": {"type": "integer"},
        "kind": {"type": "string", "enum": ["artwork", "detail"]},
        "title": {"type": "string"}, "title_en": {"type": "string"},
        "technique": {"type": "string"}, "technique_en": {"type": "string"},
        "size": {"type": "string"}, "year": {"type": "string"}, "artist": {"type": "string"},
        "sure": {"type": "boolean"}, "note": {"type": "string"},
    },
    "required": ["box", "red_box", "kind", "title", "title_en", "technique", "technique_en", "size", "year", "artist", "sure", "note"],
    "additionalProperties": False,
}
SCHEMA = {"type": "object", "properties": {"works": {"type": "array", "items": WORK}}, "required": ["works"], "additionalProperties": False}

BOOK_SYSTEM = (
    "You get the first pages and the last pages of a Turkish art exhibition catalogue, each labelled. Read what is "
    "printed about the catalogue itself: the artist, the exhibition or book title, the year, and the gallery, museum "
    "or publisher that put out this catalogue. That is usually on the title page, the imprint or the back cover; a "
    "gallery that is only mentioned in a biography or essay (an earlier show, a collection) is not the publisher. "
    "Copy exactly as printed, Turkish characters included; use \"\" for anything not printed.")
BOOK_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in ("artist", "title", "year", "publisher")},
    "required": ["artist", "title", "year", "publisher"], "additionalProperties": False,
}


def b64(img, side, q=85):
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.standard_b64encode(jpeg(img, side=side, q=q)).decode()}}


def ask(client, system, schema, content):
    """One structured Claude call. Returns the parsed JSON, or None when it declined or the answer was cut off."""
    msg = client.beta.messages.create(
        model=MODEL, max_tokens=16000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": schema}},
        system=system, messages=[{"role": "user", "content": content}])
    if msg.stop_reason in ("refusal", "max_tokens"):
        return None
    t = next((b.text for b in msg.content if b.type == "text"), "")
    return json.loads(t) if t else None


def text_view(img, bx):
    """Zoomed strips just below and above each found picture, where captions are printed, with faint grey print turned
    dark. Each strip is labelled with its red box number. None when nothing was found on the page."""
    if not bx:
        return None
    bg = page_colour(img)
    h, w = img.shape[:2]
    strips = []
    for i, (x0, y0, x1, y1) in enumerate(bx):
        sx0, sx1 = max(0, x0 - int(0.06 * w)), min(w, x1 + int(0.06 * w))
        for top, bot, where in ((y1, min(h, y1 + int(0.17 * h)), "below"), (max(0, y0 - int(0.09 * h)), y0, "above")):
            if bot - top < 0.02 * h:
                continue
            part = img[top:bot, sx0:sx1].astype(np.float32)
            dist = np.sqrt(((part - bg) ** 2).sum(axis=2))
            if (dist > 12).mean() < 0.002:
                continue   # nothing printed there
            dark = cv2.cvtColor(255 - np.clip(dist * 5, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)
            label = np.full((54, dark.shape[1], 3), 235, np.uint8)
            cv2.putText(label, f"{where} box {i + 1}", (10, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 200), 3)
            strips.append(np.vstack([label, dark]))
    if not strips:
        return None
    wmax = max(x.shape[1] for x in strips)
    strips = [np.hstack([x, np.full((x.shape[0], wmax - x.shape[1], 3), 255, np.uint8)]) for x in strips]
    return np.vstack(strips)


def iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u else 0


def read_page(client, img, bx, text, artist, title):
    """Claude decides what the artworks on the page are, where they are and what their captions say. Its boxes are
    snapped to the detector's exact edges when they agree, otherwise trimmed to the picture."""
    shown = img.copy()
    f = 1568 / max(shown.shape[:2])
    if f < 1:
        shown = cv2.resize(shown, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    k = shown.shape[1] / img.shape[1]
    for i, b in enumerate(bx):
        p = [int(v * k) for v in b]
        cv2.rectangle(shown, (p[0], p[1]), (p[2], p[3]), (0, 0, 230), 2)
        cv2.putText(shown, str(i + 1), (p[0] + 8, p[1] + 34), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 230), 3)
    content = [b64(shown, 1568)]
    tv = text_view(img, bx)
    if tv is not None:
        content.append(b64(tv, 1568, q=90))
    content.append({"type": "text", "text": f"Catalogue: {title}\nCatalogue artist: {artist}\nRed boxes on this page: {len(bx)}\n"
                                            f"Second picture: {'zoomed caption strips' if tv is not None else 'none'}\n"
                                            f"Text layer of the PDF (empty for scans):\n{text[:6000] or '(none)'}"})
    r = ask(client, SYSTEM, SCHEMA, content)
    if r is None:
        return None
    h, w = img.shape[:2]
    out = []
    for a in r.get("works", []):
        if a.get("kind") != "artwork" or len(a.get("box") or []) != 4:
            continue
        x0, y0, x1, y1 = [min(1000, max(0, int(v))) for v in a["box"]]
        cb = [x0 * w // 1000, y0 * h // 1000, x1 * w // 1000, y1 * h // 1000]
        if cb[2] - cb[0] < 0.05 * w or cb[3] - cb[1] < 0.05 * h:
            continue
        n = a.get("red_box") or 0
        best = max(bx, key=lambda b: iou(b, cb), default=None)
        if 0 < n <= len(bx) and iou(bx[n - 1], cb) > 0.3:
            box = bx[n - 1]
        elif best is not None and iou(best, cb) > 0.6:
            box = best
        else:
            m = int(0.01 * max(h, w))   # Claude's box is close but not pixel exact: allow a margin, then trim to the picture
            box = tighten(img, [max(0, cb[0] - m), max(0, cb[1] - m), min(w, cb[2] + m), min(h, cb[3] + m)], page_colour(img))
        if any(iou(box, o["box"]) > 0.7 for o in out):
            continue
        out.append({**a, "box": box})
    return out


def read_book(client, doc):
    n = len(doc)
    content = []
    for i in sorted(set(range(min(3, n))) | set(range(max(0, n - 2), n))):
        content += [{"type": "text", "text": f"Page {i + 1} of {n}:"}, b64(render(doc[i], 1568), 1568)]
    return ask(client, BOOK_SYSTEM, BOOK_SCHEMA, content + [{"type": "text", "text": "Read the catalogue details."}]) or {}


def main(job_id):
    if not re.fullmatch(r"[a-f0-9]{12}", job_id):
        sys.exit("bad job id")
    db = firestore.Client(project="art1622-web")
    ref = db.collection("pdf_jobs").document(job_id)
    job = ref.get().to_dict()
    if not job:
        sys.exit("no such job")
    ref.update({"status": "processing", "error": "", "progress": "PDF okunuyor"})
    bucket = storage.Client().bucket(BUCKET)
    client = None
    if secret("ANTHROPIC_API_KEY"):
        import anthropic
        client = anthropic.Anthropic(api_key=secret("ANTHROPIC_API_KEY"), max_retries=4)
    try:
        data = bucket.blob(f"uploads/{job_id}.pdf").download_as_bytes()
        doc = fitz.open(stream=data, filetype="pdf")
        year4 = (re.search(r"\d{4}", job.get("year", "")) or [""])[0]
        book_id = "-".join(x for x in (slug(job["artist"]), year4, job_id[:4]) if x)
        lock = threading.Lock()

        def up(name, body):
            blob = bucket.blob(name)
            blob.cache_control = "public, max-age=31536000, immutable"
            blob.upload_from_string(body, content_type="image/jpeg")
            thumb = bucket.blob(name.replace("i/", "t/", 1))   # a reprocessed page: drop the old small copy the image door made
            if thumb.exists():
                thumb.delete()

        cover = img_key("bookcover:" + book_id)
        up(f"i/{cover}.jpg", jpeg(render(doc[0], 1600), q=88))
        found = {}
        if client:
            try:
                found = read_book(client, doc)
            except Exception:
                found = {}
        pages = [(pno, doc[pno].get_text("text")) for pno in range(len(doc))]
        done = [0]
        failed = [0]

        def one(pno, text):
            with lock:   # pymupdf documents are not safe to render from several threads at once
                img = render(doc[pno], MAX_SIDE)
            bg = page_colour(img)
            bx = [tighten(img, b, bg) for b in boxes(img)]
            out = []
            ai = None
            if client:
                try:
                    ai = read_page(client, img, bx, text, job["artist"], job["title"])
                except Exception as e:
                    print(f"page {pno + 1}: {e}", flush=True)
                if ai is None:
                    failed[0] += 1
            if ai is None:   # no Claude, or it failed on this page: keep the detector's cut-outs for the admin to fill in
                if pno == 0 and len(bx) <= 1 and len(doc) > 1:
                    bx = []   # the cover alone
                ai = [{"box": b, "sure": False, "note": "Bilgiler okunamadı" if client else ""} for b in bx]
            for i, a in enumerate(ai):
                b = a["box"]
                wid = f"{book_id}-p{pno + 1:02d}-{i + 1}"
                pad = 4
                crop = img[max(0, b[1] + pad):max(0, b[3] - pad), max(0, b[0] + pad):max(0, b[2] - pad)]
                if crop.size == 0:
                    continue
                key = img_key("book:" + wid)
                up(f"i/{key}.jpg", jpeg(crop, side=2400, q=90))
                w = {"id": wid, "b": book_id, "p": pno + 1, "i": key}
                for src, dst in (("title", "t"), ("technique", "k"), ("size", "s"), ("year", "y"), ("artist", "a"),
                                 ("title_en", "te"), ("technique_en", "ke")):
                    v = re.sub(r"\s+", " ", a.get(src) or "").strip()[:200]
                    if v and not (dst == "a" and v.lower() == job["artist"].lower()):
                        w[dst] = v
                if client and not w.get("t") and w.get("te"):
                    w["t"] = w["te"]
                if client and (not a.get("sure") or not w.get("t")):
                    w["q"] = 1
                    w["n"] = (a.get("note") or "Eser adı okunamadı")[:120]
                out.append(w)
            with lock:
                done[0] += 1
                ref.update({"progress": f"Sayfa {done[0]} / {len(doc)} okundu"})
            return out

        with ThreadPoolExecutor(max_workers=4 if client else 2) as pool:
            results = list(pool.map(lambda pt: one(*pt), pages))
        works = [w for r in results for w in r]
        book = {"id": book_id, "t": job["title"], "y": job.get("year", "") or (re.search(r"\d{4}", found.get("year", "")) or [""])[0],
                "pub": job.get("pub", "") or found.get("publisher", "")[:160], "pages": len(doc),
                "n": len(works), "mb": job.get("mb") or round(len(data) / 1048576, 1), "c": cover, "up": True}
        if not client:
            note = "Yapay zekâ tanıma açık değil; eserler kesildi, bilgileri elle ekleyin."
        elif failed[0]:
            note = f"{failed[0]} sayfa okunamadı; o sayfalardaki eserlerin bilgilerini kontrol edin."
        else:
            note = ""
        ref.update({"status": "review", "book": book, "works": works, "progress": "", "error": note,
                    "ai": bool(client), "processed": int(time.time())})
        print(f"{job_id}: {len(doc)} pages, {len(works)} works, {sum(1 for w in works if w.get('q'))} to check, {failed[0]} pages failed")
    except Exception as e:
        ref.update({"status": "error", "error": "PDF işlenemedi: " + str(e)[:200], "progress": ""})
        raise


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
