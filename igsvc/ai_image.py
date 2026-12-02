"""Görselle ara → "Yapay zekâyla tanı": Claude looks at a picture a visitor chose and says what it shows.

The exact-match image search runs in the visitor's browser and never uploads anything. Only when a signed-in visitor taps
"Yapay zekâyla tanı" is a small copy of the picture (at most 1568 px) sent here. It is passed to Claude and not stored.

  POST /ai/image   {"img": "<base64 jpeg/png/webp>"}  →  {"r": {...what Claude saw...}, "left": n}

Signed-in visitors only, AI_PER_USER calls a day each and AI_PER_DAY in all, so a public page cannot run up the bill.
"""
import base64, binascii, datetime, json, os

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
    "If the picture does not show an artwork, set is_artwork false and explain in note.")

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
    },
    "required": ["is_artwork", "kind", "artist", "artist_basis", "signature", "resembles", "title", "technique", "size",
                 "year", "subject", "style", "period", "description", "terms", "note"],
    "additionalProperties": False,
}
MIME = {b"\xff\xd8\xff": "image/jpeg", b"\x89PN": "image/png", b"RIF": "image/webp"}


def register(app, member, db, claude):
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
        try:
            msg = claude.beta.messages.create(
                model=MODEL, max_tokens=4000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
                system=SYSTEM,
                messages=[{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.standard_b64encode(img).decode()}},
                    {"type": "text", "text": "Bu görseldeki eseri tanımla."}]}])
        except Exception as e:
            print("ai_image:", str(e)[:300], flush=True)
            return jsonify(error="Yapay zekâya ulaşılamadı. Biraz sonra yeniden deneyin."), 502
        text = next((b.text for b in msg.content if b.type == "text"), "")
        if msg.stop_reason in ("refusal", "max_tokens") or not text:
            return jsonify(error="Bu görsel tanımlanamadı."), 422
        r = json.loads(text)
        r["resembles"] = [s for s in r.get("resembles", []) if s.strip()][:3]
        r["terms"] = [s for s in r.get("terms", []) if s.strip()][:5]
        return jsonify(r=r, left=max(0, PER_USER - used - 1))
