"""Görselle ara → "Yapay zekâyla tanı": Claude looks at a picture a visitor chose and says what it shows.

The exact-match image search runs in the visitor's browser and never uploads anything. Only when a signed-in visitor taps
"Yapay zekâyla tanı" is a small copy of the picture (at most 1568 px) sent here. It is passed to Claude and not stored.

  POST /ai/image   {"img": "<base64 jpeg/png/webp>", "cands": ["<16-hex picture name>", …]}  →  {"r": {...}, "left": n}

"cands" are the best archive pictures the picture search found (at most 12); Claude says which of them, if any, is the
very same artwork ("match", 1-based; 0 for none), so a photo that is too dark, tilted or glared for the search alone is still
found.

Signed-in visitors only, AI_PER_USER calls a day each and AI_PER_DAY in all, so a public page cannot run up the bill.
"""
import base64, binascii, datetime, io, json, os, re
from concurrent.futures import ThreadPoolExecutor

from flask import jsonify, request

MODEL = "claude-opus-5-5"
PER_USER = int(os.environ.get("AI_PER_USER", "25"))
PER_DAY = int(os.environ.get("AI_PER_DAY", "1500"))

SYSTEM = (
    "You help visitors of a Turkish art auction guide identify an artwork from a photo or screenshot they took (in a "
    "gallery, an auction catalogue, an app, a friend's wall). Describe what you see, in Turkish.\n\n"
    "artist: the artist's name only when you can actually read it, from a legible signature on the work or from a "
    "caption, label or page text visible in the picture; set artist_basis to \"signature\" or \"caption\". Otherwise "
    "leave artist \"\" and artist_basis \"\". Never name an artist from style alone in this field.\n"
    "signature: the signature or monogram exactly as you read it (\"İ. Çallı\", \"Bedri Rahmi 1961\"), \"\" if none is "
    "legible.\n"
    "resembles: up to 3 artists whose style the work closely and specifically resembles (Turkish artists first when they "
    "fit), only when the resemblance is strong; otherwise an empty list. These are shown to the visitor as \"üslubu "
    "benziyor\", not as an attribution.\n"
    "title, technique, size, year: only as printed in a caption or label in the picture; technique may also be what the "
    "work plainly is (\"Tuval üzerine yağlıboya\", \"Kâğıt üzerine suluboya\", \"Bronz heykel\", \"Serigrafi\"), "
    "written in standard Turkish.\n"
    "subject: what is depicted, a few words (\"Boğaz manzarası\", \"Natürmort, çiçekler\", \"Soyut kompozisyon\").\n"
    "style: movement or manner (\"Soyut dışavurumculuk\", \"Empresyonizm\", \"Halk sanatı motifleri\").\n"
    "period: a cautious estimate of when it was made (\"1950'ler-60'lar\", \"20. yüzyıl başı\"), \"\" if you cannot tell.\n"
    "description: two or three plain Turkish sentences a collector would find useful: what it is, how it is made, what "
    "stands out.\n"
    "terms: 2 to 5 short Turkish search words for finding similar works in the guide (subject, technique, style).\n"
    "note: in short Turkish, anything the visitor should know (the photo is blurry, only part of the work is visible, it "
    "may be a print of a painting, the signature is partly hidden). \"\" if nothing.\n"
    "If the picture does not show an artwork, set is_artwork false and explain in note.\n\n"
    "After the visitor's picture there may be numbered candidate pictures from the guide's archive. If one of them shows "
    "the very same artwork (the same composition, figures and details; not merely the same artist, subject or style), put "
    "its number in match, and use what you know from it. A phone photo of the same work often differs in light, colour, "
    "glare, sharpness, angle, crop and frame: those differences do not matter. If none is the same work, match is 0. "
    "match_note says in short Turkish why (\"Aynı kompozisyon ve imza\", \"Benzer üslup ama farklı eser\").")

SCHEMA = {
    "type": "object",
    "properties": {
        "is_artwork": {"type": "boolean"},
        "kind": {"type": "string", "enum": ["painting", "work_on_paper", "print", "sculpture", "ceramic", "photograph",
                                            "calligraphy", "textile", "object", "other", "not_art"]},
        "artist": {"type": "string"},
        "artist_basis": {"type": "string", "enum": ["signature", "caption", ""]},
        "signature": {"type": "string"},
        "resembles": {"type": "array", "items": {"type": "string"}},
        "title": {"type": "string"}, "technique": {"type": "string"}, "size": {"type": "string"}, "year": {"type": "string"},
        "subject": {"type": "string"}, "style": {"type": "string"}, "period": {"type": "string"},
        "description": {"type": "string"},
        "terms": {"type": "array", "items": {"type": "string"}},
        "note": {"type": "string"},
        "match": {"type": "integer"}, "match_note": {"type": "string"},
    },
    "required": ["is_artwork", "kind", "artist", "artist_basis", "signature", "resembles", "title", "technique", "size",
                 "year", "subject", "style", "period", "description", "terms", "note", "match", "match_note"],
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
        cands = [k for k in (d.get("cands") or []) if isinstance(k, str) and KEY.match(k)][:12]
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
        content.append({"type": "text", "text": "Bu görseldeki eseri tanımla" + (f"; {len(pics)} adaydan hangisi aynı eser?" if pics else ".")})
        try:
            msg = claude.beta.messages.create(
                model=MODEL, max_tokens=4000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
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
        r["resembles"] = [s for s in r.get("resembles", []) if s.strip()][:3]
        r["terms"] = [s for s in r.get("terms", []) if s.strip()][:5]
        m = r.pop("match", 0) or 0
        r["match"] = pics[m - 1][0] if 0 < m <= len(pics) else ""
        return jsonify(r=r, left=max(0, PER_USER - used - 1))
