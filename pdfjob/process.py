#!/usr/bin/env python3
"""Turn an uploaded catalogue PDF into artworks (Cloud Run job pdf-1622, started by the ig-1622 service).

    python process.py <job id>

For the PDF at gs://16-22/uploads/<job id>.pdf:
  - page 1 becomes the cover picture
  - on every page the artworks are found as the busy blocks that stand out from the page colour (the same method used
    for the Mustafa Ayaz catalogues), cut out at full resolution and stored as i/<key>.jpg, where
    key = img_key("book:" + work id), the scheme the site and the image door already use for catalogue works
  - with a Claude key, each page is shown to Claude with the found blocks numbered; it says which are artworks and reads
    their caption (title, technique, size, year, artist when another artist's work is shown). Without a key the
    cut-outs are kept with empty details, for the admin to fill in.
The result is written to Firestore art1622-web/pdf_jobs/<job id> with status "review".
"""
import base64, io, json, os, re, sys, time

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
    "You read pages of Turkish art exhibition catalogues. Each picture you get is one catalogue page with numbered red "
    "boxes around the blocks found on it. For every box, say whether it shows an artwork (painting, drawing, print, "
    "sculpture, calligraphy, photograph of a work) or something else (a portrait photo of the artist, a logo, text, an "
    "installation view). For artworks, read the caption printed next to it: title, technique, size and year, and the "
    "artist only when it is not the catalogue's artist. Copy the words exactly as printed, Turkish characters included; "
    "never guess, use an empty string for anything not printed.")
SCHEMA = {
    "type": "object",
    "properties": {"boxes": {"type": "array", "items": {
        "type": "object",
        "properties": {"box": {"type": "integer"}, "is_artwork": {"type": "boolean"}, "title": {"type": "string"},
                       "technique": {"type": "string"}, "size": {"type": "string"}, "year": {"type": "string"},
                       "artist": {"type": "string"}},
        "required": ["box", "is_artwork", "title", "technique", "size", "year", "artist"], "additionalProperties": False}}},
    "required": ["boxes"], "additionalProperties": False,
}


def read_page(client, img, bx, text, artist, title):
    shown = img.copy()
    f = 1600 / max(shown.shape[:2])
    shown = cv2.resize(shown, None, fx=f, fy=f, interpolation=cv2.INTER_AREA) if f < 1 else shown
    k = shown.shape[1] / img.shape[1]
    for i, b in enumerate(bx):
        p = [int(v * k) for v in b]
        cv2.rectangle(shown, (p[0], p[1]), (p[2], p[3]), (0, 0, 255), 4)
        cv2.putText(shown, str(i + 1), (p[0] + 10, p[1] + 48), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 255), 4)
    msg = client.beta.messages.create(
        model=MODEL, max_tokens=8000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}}, system=SYSTEM,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(jpeg(shown, q=85)).decode()}},
            {"type": "text", "text": f"Catalogue: {title}\nCatalogue artist: {artist}\nBoxes on this page: {len(bx)}\n"
                                     f"Text found on the page (may be empty for scans):\n{text[:6000] or '(none)'}"}]}])
    if msg.stop_reason == "refusal":
        return {}
    t = next((b.text for b in msg.content if b.type == "text"), "")
    return {r["box"]: r for r in (json.loads(t).get("boxes", []) if t else [])}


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
        client = anthropic.Anthropic(api_key=secret("ANTHROPIC_API_KEY"))
    try:
        data = bucket.blob(f"uploads/{job_id}.pdf").download_as_bytes()
        doc = fitz.open(stream=data, filetype="pdf")
        year4 = (re.search(r"\d{4}", job.get("year", "")) or [""])[0]
        book_id = "-".join(x for x in (slug(job["artist"]), year4, job_id[:4]) if x)
        def up(name, body):
            blob = bucket.blob(name)
            blob.cache_control = "public, max-age=31536000, immutable"
            blob.upload_from_string(body, content_type="image/jpeg")
            thumb = bucket.blob(name.replace("i/", "t/", 1))   # a reprocessed page: drop the old small copy the image door made
            if thumb.exists():
                thumb.delete()

        cover = img_key("bookcover:" + book_id)
        up(f"i/{cover}.jpg", jpeg(render(doc[0], 1600), q=88))
        works, read_note = [], ""
        for pno in range(len(doc)):
            ref.update({"progress": f"Sayfa {pno + 1} / {len(doc)}"})
            page = doc[pno]
            img = render(page, MAX_SIDE)
            bg = page_colour(img)
            bx = [tighten(img, b, bg) for b in boxes(img)]
            if pno == 0 and len(bx) <= 1 and len(doc) > 1:
                continue   # the cover alone
            if not bx:
                continue
            info = {}
            if client:
                try:
                    info = read_page(client, img, bx, page.get_text("text"), job["artist"], job["title"])
                except Exception as e:   # the cut-outs are still kept; details can be typed in
                    read_note = "Bazı sayfaların açıklamaları okunamadı; bilgileri elle ekleyebilirsiniz."
            for i, b in enumerate(bx):
                r = info.get(i + 1)
                if r is not None and not r.get("is_artwork"):
                    continue
                wid = f"{book_id}-p{pno + 1:02d}-{i + 1}"
                pad = 4
                crop = img[max(0, b[1] + pad):max(0, b[3] - pad), max(0, b[0] + pad):max(0, b[2] - pad)]
                if crop.size == 0:
                    continue
                key = img_key("book:" + wid)
                up(f"i/{key}.jpg", jpeg(crop, side=2400, q=90))
                w = {"id": wid, "b": book_id, "p": pno + 1, "i": key}
                if r:
                    for src, dst in (("title", "t"), ("technique", "k"), ("size", "s"), ("year", "y"), ("artist", "a")):
                        v = re.sub(r"\s+", " ", r.get(src) or "").strip()[:200]
                        if v and not (dst == "a" and v.lower() == job["artist"].lower()):
                            w[dst] = v
                works.append(w)
        book = {"id": book_id, "t": job["title"], "y": job.get("year", ""), "pub": job.get("pub", ""), "pages": len(doc),
                "n": len(works), "mb": job.get("mb") or round(len(data) / 1048576, 1), "c": cover, "up": True}
        ref.update({"status": "review", "book": book, "works": works, "progress": "",
                    "error": read_note if client else "Eser tanıma henüz açık değil; eserler kesildi, bilgileri elle ekleyin.",
                    "processed": int(time.time())})
        print(f"{job_id}: {len(doc)} pages, {len(works)} works")
    except Exception as e:
        ref.update({"status": "error", "error": "PDF işlenemedi: " + str(e)[:200], "progress": ""})
        raise


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
