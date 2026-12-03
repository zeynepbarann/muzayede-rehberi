"""Görselle ara → "Yapay zekâyla bul": Claude finds the visitor's photo among the closest archive pictures.

When a signed-in visitor taps "Yapay zekâyla bul", a copy of their photo (at most 1568 px) is sent here with the names of
the closest archive pictures. It is passed to Claude and not stored.

  POST /ai/image   {"img": "<base64 jpeg/png/webp>", "cands": ["<16-hex picture name>", …]}  →  {"r": {...}, "left": n}

"cands" are the closest archive pictures the picture search found (at most 16); Claude says which of them, if any, is the
very same artwork, returned as that picture's name in "match" ("" for none). Claude also reads a legible signature
("artist"), so the page can search all of that artist's works and ask again.

Signed-in visitors only, AI_PER_USER calls a day each and AI_PER_DAY in all, so a public page cannot run up the bill.
"""
import base64, binascii, datetime, io, json, os, re
from concurrent.futures import ThreadPoolExecutor

from flask import jsonify, request

MODEL = "claude-opus-5-5"
PER_USER = int(os.environ.get("AI_PER_USER", "25"))
PER_DAY = int(os.environ.get("AI_PER_DAY", "1500"))

SYSTEM = (
    "A visitor of a Turkish art auction guide photographed an artwork (in a gallery, a catalogue, an app, on a wall) and "
    "wants to find that very work in the guide's archive. After their photo come numbered candidate pictures from the "
    "archive. Your job is to say which candidate, if any, shows the very same artwork.\n\n"
    "match: the number of the candidate that is the same work: the same composition, figures, shapes and details, not "
    "merely the same artist, subject or style. A phone photo of the same work often differs in light, colour, glare, "
    "sharpness, angle, crop and frame; those differences do not matter. An archive picture may also show the work smaller, "
    "on a catalogue page or with its frame. If none is the same work, or there are no candidates, match is 0.\n"
    "match_note: in short Turkish, why (\"Aynı kompozisyon, figürler ve imza\", \"Aynı sanatçı ama farklı eser\").\n"
    "artist: the artist's name only when you can actually read it, from a legible signature on the work or from a "
    "caption, label or page text in the photo; artist_basis \"signature\" or \"caption\". Otherwise \"\" and \"\". "
    "Never name an artist from style alone. The guide uses this to look through all of that artist's works.\n"
    "signature: the signature exactly as you read it, \"\" if none is legible.\n"
    "is_artwork: false if the photo does not show an artwork.\n"
    "note: in short Turkish, only if the visitor should retake the photo (too dark, only part of the work visible, "
    "signature hidden); otherwise \"\".")

SCHEMA = {
    "type": "object",
    "properties": {
        "is_artwork": {"type": "boolean"},
        "match": {"type": "integer"}, "match_note": {"type": "string"},
        "artist": {"type": "string"},
        "artist_basis": {"type": "string", "enum": ["signature", "caption", ""]},
        "signature": {"type": "string"},
        "note": {"type": "string"},
    },
    "required": ["is_artwork", "match", "match_note", "artist", "artist_basis", "signature", "note"],
    "additionalProperties": False,
}
MIME = {b"\xff\xd8\xff": "image/jpeg", b"\x89PN": "image/png", b"RIF": "image/webp"}


KEY = re.compile(r"^[0-9a-f]{16}$")


def small(data, side=640):
    """A candidate picture cut down for Claude: enough to compare, few tokens."""
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(data))
    im.draft("RGB", (side, side))
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((side, side))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=82)
    return b.getvalue()


def register(app, member, db, claude, bucket=None):
    @app.post("/ai/image")
    def ai_image():
        uid = member(None)
        if not claude:
            return jsonify(error="Yapay zekâ tanıma şu an kapalı."), 503
        d = request.get_json(silent=True) or {}
        try:
            img = base64.b64decode(str(d.get("img", "")).split(",")[-1], validate=True)
        except (binascii.Error, ValueError):
            img = b""
        mime = MIME.get(img[:3])
        if not mime or len(img) > 3_000_000 or len(img) < 2000:
            return jsonify(error="Görsel okunamadı. Başka bir görsel deneyin."), 400
        day = datetime.date.today().isoformat()
        mine = db().collection("ai_usage").document(f"{day}_{uid}")
        total = db().collection("ai_usage").document(day)
        used = (mine.get().to_dict() or {}).get("n", 0)
        if used >= PER_USER:
            return jsonify(error=f"Bugünkü {PER_USER} tanıma hakkınızı kullandınız. Yarın yeniden deneyin."), 429
        if (total.get().to_dict() or {}).get("n", 0) >= PER_DAY:
            return jsonify(error="Yapay zekâ tanıma bugün için yoğun. Yarın yeniden deneyin."), 429
        from google.cloud import firestore
        mine.set({"n": firestore.Increment(1)}, merge=True)
        total.set({"n": firestore.Increment(1)}, merge=True)
        cands = [k for k in (d.get("cands") or []) if isinstance(k, str) and KEY.match(k)][:16]
        pics = []
        if cands and bucket:
            def get(k):
                try:
                    return k, small(bucket().blob(f"i/{k}.jpg").download_as_bytes())
                except Exception:
                    return k, None
            with ThreadPoolExecutor(6) as ex:
                pics = [(k, b) for k, b in ex.map(get, cands) if b]
        content = [{"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.standard_b64encode(img).decode()}},
                   {"type": "text", "text": "Ziyaretçinin görseli yukarıda."}]
        for n, (k, b) in enumerate(pics, 1):
            content += [{"type": "text", "text": f"Aday {n}:"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(b).decode()}}]
        content.append({"type": "text", "text": f"{len(pics)} adaydan hangisi bu fotoğraftaki eserin ta kendisi?" if pics
                        else "Aday yok. İmzayı ya da yazıyı oku."})
        try:
            msg = claude.beta.messages.create(
                model=MODEL, max_tokens=1500, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
                system=SYSTEM,
                messages=[{"role": "user", "content": content}])
        except Exception as e:
            print("ai_image:", str(e)[:300], flush=True)
            return jsonify(error="Yapay zekâya ulaşılamadı. Biraz sonra yeniden deneyin."), 502
        text = next((b.text for b in msg.content if b.type == "text"), "")
        if msg.stop_reason in ("refusal", "max_tokens") or not text:
            return jsonify(error="Bu görsel tanımlanamadı."), 422
        r = json.loads(text)
        m = r.pop("match", 0) or 0
        r["match"] = pics[m - 1][0] if 0 < m <= len(pics) else ""
        return jsonify(r=r, left=max(0, PER_USER - used - 1))
