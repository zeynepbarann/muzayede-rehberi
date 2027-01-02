"""Instagram for Müzayede on the 16/22 account (@1622art.tr): feed carousel when a lot opens,
and one live “Güncel pey” comment when the visible pey changes. No automatic stories.

An app cannot change a published caption, so the caption points to the comments, and each new pey's comment
replaces the bot's last one.

Uses only the official Graph API. Never edits a published post (Instagram does not allow that).
Cloud Run only gives CPU while a request is open, so long work is done inside /ig/auto/… requests that the
service starts on itself (a short-lived thread only kicks the HTTP call).
Apps share a daily publish limit (about 50); comments do not count as posts.
"""
import math, datetime, hashlib, hmac, io, os, re, threading, time, zoneinfo

import requests
from flask import jsonify, request
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import auction_rules as rules
import video_ig

SITE = "https://1622art.com"
GRAPH = "https://graph.facebook.com/v23.0"
AYLAR = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık")
CAROUSEL_MAX = 10
PEY_STORY_WAIT = 60          # kept for the unused pey-story endpoint (no longer scheduled)
AUTO_HDR = "X-1622-Auto"
LOT_RE = re.compile(r"^[0-9a-f]{6}$")

_db = _bucket = _site_conn = _graph = _gpost = _tok = None
_img_door = _self_url = _auto_key = ""
_kick = True                 # False in tests: run work in-process, no HTTP to self
_http = requests             # replace in tests
_pey_lock = threading.Lock()
_comment_lock = threading.Lock()


def register(app, *, db, bucket, site_conn, graph, gpost, tok, img_door, self_url, auto_key, kick=True):
    """Wire Graph helpers from main.py. auto_key signs the self-calls that finish carousel videos and pey comments."""
    global _db, _bucket, _site_conn, _graph, _gpost, _tok, _img_door, _self_url, _auto_key, _kick
    _db, _bucket, _site_conn = db, bucket, site_conn
    _graph, _gpost, _tok = graph, gpost, tok
    _img_door, _self_url, _auto_key = img_door, (self_url or "").rstrip("/"), auto_key or ""
    _kick = kick

    @app.post("/ig/auto/lot/<lid>")
    def auto_lot(lid):
        if err := _check_auto(lid):
            return err
        return jsonify(run_lot_open(lid))

    @app.post("/ig/auto/pey-story/<lid>")
    def auto_pey_story(lid):
        """Kept for old timers already in flight; no longer schedules new pey stories."""
        if err := _check_auto(lid):
            return err
        try:
            at = float(request.args.get("at") or 0)
        except ValueError:
            at = 0.0
        return jsonify(run_pey_story(lid, at))

    @app.post("/ig/auto/pey-comment/<lid>")
    def auto_pey_comment(lid):
        if err := _check_auto(lid):
            return err
        return jsonify(run_pey_comment(lid))

    @app.post("/ig/auto/sold/<lid>")
    def auto_sold(lid):
        if err := _check_auto(lid):
            return err
        return jsonify(run_sold(lid))


    @app.post("/ig/auto/video/<lid>/<vid>")
    def auto_video(lid, vid):
        if not re.fullmatch(r"[0-9a-f]{16}", lid) or not re.fullmatch(r"[0-9a-f]{16}", vid):
            return jsonify(error="Video bulunamadı."), 404
        if not _auto_key or request.headers.get(AUTO_HDR) != _sign(f"{lid}/{vid}"):
            return jsonify(error="Yetkisiz."), 403
        return jsonify(state=video_ig.make(_bucket(), lid, vid))

    @app.post("/ig/auto/last-day/<lid>")
    def auto_last_day(lid):
        if err := _check_auto(lid):
            return err
        return jsonify(run_last_day(lid))


def _check_auto(lid):
    if not LOT_RE.fullmatch(lid or ""):
        return jsonify(error="Lot bulunamadı."), 404
    if not _auto_key or request.headers.get(AUTO_HDR) != _sign(lid):
        return jsonify(error="Yetkisiz."), 403
    return None


def _sign(lid):
    return hmac.new(_auto_key.encode(), lid.encode(), hashlib.sha256).hexdigest()


def on_lot_open(lid):
    """Called from auction.py right after a lot is created with ig_share. Starts the feed carousel only (no story)."""
    _status(lid, "Instagram: carousel hazırlanıyor…")
    _schedule(f"/ig/auto/lot/{lid}", lid, delay=0)


def on_pey(lid):
    """Called from auction.py when the visible pey (cur) changed. Posts a “Güncel pey” comment under the feed post."""
    snap = _db().collection("auction_lots").document(lid).get()
    d = snap.to_dict() if snap.exists else None
    if not d or not d.get("cur"):
        return
    paddle = (d.get("paddles") or {}).get(d.get("leader") or "")
    pending = {"cur": d["cur"], "paddle": paddle, "n": d.get("n") or 0, "at": time.time()}
    _db().collection("auction_lots").document(lid).update({"ig_pey_pending": pending})
    _schedule(f"/ig/auto/pey-comment/{lid}", lid, delay=0)
    # no automatic pey story


def on_sold(lid):
    """Called from auction.py once, when a lot closes with a winner. Shares the work again, with SATILDI on it, where the
    admin had ticked when sharing it (ig_to on the listing). A work nobody shared from the sheet stays off Instagram."""
    _schedule(f"/ig/auto/sold/{lid}", lid, delay=0)


def on_last_day(lid):
    """Called from auction.py's timed job for each lot in its last 24 hours. Shares the “SON 24 SAAT” story, once."""
    if last_day_due(lid):
        _schedule(f"/ig/auto/last-day/{lid}", lid, delay=0)


def on_video(lid, vid):
    """Called from market.py when a video is uploaded: its copy for Instagram is made in a request of its own."""
    def run():
        try:
            if _kick and _self_url and _auto_key:
                _http.post(f"{_self_url}/ig/auto/video/{lid}/{vid}", headers={AUTO_HDR: _sign(f"{lid}/{vid}")}, timeout=1750)
            elif _kick:
                video_ig.make(_bucket(), lid, vid)
        except Exception as e:
            print("ig video:", lid, vid, str(e)[:200], flush=True)

    threading.Thread(target=run, daemon=True).start()


def video_links(lid, videos, wait=0):
    """Addresses Instagram can take the videos from. A copy that is missing is begun now and waited for up to wait seconds;
    after that the original is offered."""
    vids = [v["id"] for v in videos if v.get("id")]
    try:
        todo = [v for v in vids if not video_ig.ready(_bucket(), lid, v)]
        for v in todo:
            if not video_ig.busy(_bucket(), lid, v):
                on_video(lid, v)
        end = time.time() + (wait if _kick else 0)
        while todo and time.time() < end:
            time.sleep(3)
            todo = [v for v in todo if not video_ig.ready(_bucket(), lid, v)]
    except Exception as e:
        print("ig video:", lid, str(e)[:200], flush=True)
    return [f"{_self_url or SITE}/market/vid/{lid}/{v}?ig=1" for v in vids]


def _run_auto_path(path, lid):
    if path.startswith("/ig/auto/lot/"):
        run_lot_open(lid)
    elif path.startswith("/ig/auto/pey-comment/"):
        run_pey_comment(lid)
    elif path.startswith("/ig/auto/sold/"):
        run_sold(lid)
    elif path.startswith("/ig/auto/last-day/"):
        run_last_day(lid)
    elif path.startswith("/ig/auto/pey-story/"):
        at = 0.0
        if "?at=" in path:
            try:
                at = float(path.split("?at=", 1)[1])
            except ValueError:
                at = 0.0
        run_pey_story(lid, at)


def _schedule(path, lid, delay=0):
    """Kick work on a Cloud Run request (self-HTTP). Without SELF_URL, fall back in-process so a missing
    env var does not silently skip the feed post on lot open."""
    use_http = _kick and _self_url and _auto_key

    def run():
        if delay:
            time.sleep(delay)
        if use_http:
            try:
                _http.post(f"{_self_url}{path}", headers={AUTO_HDR: _sign(lid)}, timeout=280)
            except Exception as e:
                print("ig auto:", path, str(e)[:200], flush=True)
                # last resort: finish in this instance (photos usually fit; long videos may be cut short)
                try:
                    _run_auto_path(path, lid)
                except Exception as e2:
                    print("ig auto fallback:", path, str(e2)[:200], flush=True)
        else:
            if _kick and (not _self_url or not _auto_key):
                print("ig auto: SELF_URL/auto_key missing; running in-process", path, flush=True)
            _run_auto_path(path, lid)

    threading.Thread(target=run, daemon=True).start()


def _status(lid, msg):
    try:
        _db().collection("auction_lots").document(lid).update({"ig_status": msg[:300]})
    except Exception:
        pass


def _conn():
    c = _site_conn() or {}
    if not c.get("tok") or not c.get("igId"):
        raise RuntimeError("16/22’nin Instagram hesabı bağlı değil (Yönetim → Instagram).")
    return c


def lot_caption(lid, d):
    a = d.get("art") or {}
    tr = datetime.datetime.fromtimestamp(d["ends"], zoneinfo.ZoneInfo("Europe/Istanbul"))
    # the caption can never be changed by an app: it says where the current pey is, not what it is
    lines = [f"Açık artırma: güncel pey yorumlarda ve 1622art.com/l/?{lid} adresinde.", "",
             a.get("artist") or "", ", ".join(x for x in (a.get("title"), a.get("year")) if x),
             " · ".join(x for x in (a.get("technique"), a.get("size")) if x), "",
             f"Müzayede · Lot {d.get('no')}", f"Açılış fiyatı: {int(d['start_price']):,} TL".replace(",", "."),
             f"Kapanış: {tr.day} {AYLAR[tr.month - 1]} {tr:%H.%M}", "",
             f"Pey vermek için profildeki bağlantıya dokunun: 1622art.com/l/?{lid}"]
    out = "\n".join(lines).strip()
    while "\n\n\n" in out:
        out = out.replace("\n\n\n", "\n\n")
    return out[:2200]


def art_lines(art):
    """Short feed clues under “1622 art”: artist and/or title only (at most two). Never pey, year, technique, size."""
    a = art or {}
    lines = []
    artist = (a.get("artist") or "").strip()
    title = (a.get("title") or "").strip()
    if artist:
        lines.append(artist)
    if title:
        lines.append(title)
    return lines[:2]


def to_post(data, art=None):
    """A photo as Instagram takes it in a carousel: 1080×1350 (4:5). The work stays whole (never cropped);
    the logo and at most two short clues sit in a bottom band. No pey / bid amount on the image."""
    im = Image.open(io.BytesIO(data)).convert("RGB")
    page = Image.new("RGB", (1080, 1350), PAPER)
    g = ImageDraw.Draw(page)
    lines = art_lines(art)
    im.thumbnail((1000, 1130))
    page.paste(im, ((1080 - im.width) // 2, 30 + (1130 - im.height) // 2))
    g.rectangle((60, 1190, 1020, 1192), fill=INK)
    logo = _asset("logo-light").convert("RGBA")
    logo = logo.resize((190, round(logo.height * 190 / logo.width)), Image.LANCZOS)
    page.paste(logo, (1020 - 190, 1212), logo)
    y = 1262 if len(lines) > 1 else 1284
    for i, line in enumerate(lines):
        font = _bfont(30, "sans") if i else _bfont(44)
        g.text((60, y), _fit(g, line, font, 720), font=font, fill="#555555" if i else INK, anchor="ls")
        y += 50
    out = io.BytesIO()
    page.save(out, "JPEG", quality=92)
    return out.getvalue()


def _font(size, bold=False):
    for path in (("fonts/sans-bold.ttf" if bold else "fonts/sans.ttf"),
                 ("/app/fonts/sans-bold.ttf" if bold else "/app/fonts/sans.ttf")):
        if os.path.isfile(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _fit(draw, text, font, max_w):
    t = text or ""
    while t and draw.textlength(t, font=font) > max_w and len(t) > 4:
        t = t[:-2].rstrip() + "…"
    return t


def draw_story(d, lid, *, pey=None, paddle=None):
    """1080×1920 JPEG for a story. Lot address is written on the picture (apps cannot add link stickers)."""
    a = d.get("art") or {}
    page = Image.new("RGB", (1080, 1920), "white")
    g = ImageDraw.Draw(page)
    bold44, reg34, bold60, reg38, reg32 = _font(44, True), _font(34), _font(60, True), _font(38), _font(32)
    bold56, reg30, bold34 = _font(56, True), _font(30), _font(34, True)
    g.text((80, 270), "1622 art", font=bold44, fill="#111111")
    lab = f"Müzayede · Lot {d.get('no')}"
    g.text((1080 - 80 - g.textlength(lab, font=reg34), 270), lab, font=reg34, fill="#666666")
    bx, by, bw, bh = 80, 320, 920, 720
    g.rounded_rectangle((bx, by, bx + bw, by + bh), radius=40, fill="#F5F5F3")
    photos = d.get("photos") or []
    if photos:
        try:
            raw = _bucket().blob(f"market/{d['listing']}/{photos[0]['id']}.jpg").download_as_bytes()
            im = Image.open(io.BytesIO(raw)).convert("RGB")
            im.thumbnail((bw - 40, bh - 40))
            page.paste(im, (bx + (bw - im.width) // 2, by + (bh - im.height) // 2))
        except Exception:
            pass
    y = by + bh + 90
    g.text((bx, y), _fit(g, a.get("artist") or a.get("title") or "", bold60, bw), font=bold60, fill="#111111")
    if a.get("artist") and a.get("title"):
        y += 58
        g.text((bx, y), _fit(g, ", ".join(x for x in (a.get("title"), a.get("year")) if x), reg38, bw),
               font=reg38, fill="#666666")
    if a.get("technique") or a.get("size"):
        y += 52
        g.text((bx, y), _fit(g, " · ".join(x for x in (a.get("technique"), a.get("size")) if x), reg32, bw),
               font=reg32, fill="#666666")
    if pey is None:
        y += 70
        g.rounded_rectangle((bx, y, bx + bw, y + 190), radius=36, fill="#F5F5F3")
        g.text((bx + 40, y + 40), "Açılış fiyatı", font=reg30, fill="#666666")
        g.text((bx + bw - 40 - g.textlength("Kapanış", font=reg30), y + 40), "Kapanış", font=reg30, fill="#666666")
        g.text((bx + 40, y + 100), rules.tl(d["start_price"]), font=bold56, fill="#111111")
        tr = datetime.datetime.fromtimestamp(d["ends"], zoneinfo.ZoneInfo("Europe/Istanbul"))
        when = f"{tr.day} {AYLAR[tr.month - 1]} {tr:%H.%M}"
        g.text((bx + bw - 40 - g.textlength(when, font=reg38), y + 108), when, font=reg38, fill="#111111")
        tip, tip_y = "Pey vermek için adresi yazın veya profildeki bağlantıya dokunun", y + 270
    else:
        y += 70
        g.rounded_rectangle((bx, y, bx + bw, y + 220), radius=36, fill="#F5F5F3")
        g.text((bx + 40, y + 40), "Güncel pey", font=reg30, fill="#666666")
        who = f"Katılımcı {paddle}" if paddle else ""
        if who:
            g.text((bx + bw - 40 - g.textlength(who, font=reg30), y + 40), who, font=reg30, fill="#666666")
        g.text((bx + 40, y + 110), rules.tl(pey), font=bold56, fill="#111111")
        tip, tip_y = "Pey vermek için: 1622art.com/l/?" + lid, y + 300
    g.text((540 - g.textlength(tip, font=bold34) / 2, tip_y), tip, font=bold34, fill="#111111")
    url = f"1622art.com/l/?{lid}"
    g.text((540 - g.textlength(url, font=reg32) / 2, 1840), url, font=reg32, fill="#666666")
    out = io.BytesIO()
    page.save(out, "JPEG", quality=92)
    return out.getvalue()


GOLD, INK, PAPER = "#C8962B", "#0B0B0B", "#F7F6F2"   # the brand sheet: gold, black, off-white


def ig_stage(ends=None, *, starts=None, sold=False, now=None):
    """What a picture says, from where the auction is: (headline, badge line 1, badge line 2, call). The page has the same
    (igStage in template.html)."""
    if sold:
        return "MÜZAYEDE SONA ERDİ", "MÜZAYEDE", "KAPANDI", ""
    now = now or time.time()
    left = (ends or now + 9e9) - now
    if left <= 86400:
        k = f"{max(1, math.ceil(left / 60))} DAKİKA" if left < 3600 else f"{math.ceil(left / 3600)} SAAT"
        return "MÜZAYEDE DEVAM EDİYOR", "SON", k, "PEY VER"
    if starts and now - starts > 86400:
        return "MÜZAYEDE DEVAM EDİYOR", "SON", f"{math.ceil(left / 86400)} GÜN", "PEY VER"
    return "YENİ MÜZAYEDE", "PEY VERMEYE", "AÇILDI", "PEY VER"


def _asset(name):
    for root in ("brand", "/app/brand", os.path.join(os.path.dirname(os.path.abspath(__file__)), "brand")):
        if os.path.isfile(f"{root}/{name}.webp"):
            return Image.open(f"{root}/{name}.webp")
    raise RuntimeError("Instagram görseli hazırlanamadı.")


def _bfont(size, kind="serif"):
    """The brand's typefaces: Playfair Display for headings, Montserrat for the rest."""
    name = {"serif": "playfair-bold", "sans": "montserrat", "sans-bold": "montserrat-bold"}[kind]
    for root in ("fonts", "/app/fonts"):
        if os.path.isfile(f"{root}/{name}.ttf"):
            return ImageFont.truetype(f"{root}/{name}.ttf", size)
    return ImageFont.load_default(size)


def draw_card(data, art=None, *, stage, story=False, dark=False):
    """A work on 16/22's own design, for a post (1080×1350) or a story (1080×1920), light or dark. The page draws the same
    picture (satIgDraw in template.html) with the same numbers; change both together. No price."""
    head, b1, b2, call = stage
    W, H = 1080, 1920 if story else 1350
    ink = "#FFFFFF" if dark else INK
    page = _asset("koyu-story" if story else "koyu-gonderi").convert("RGB") if dark else Image.new("RGB", (W, H), PAPER)
    g = ImageDraw.Draw(page)

    def size(t, kind, px, room):
        while px > 18 and g.textlength(t, font=_bfont(px, kind)) > room:
            px -= 2
        return _bfont(px, kind)

    def put(t, x, y, font, fill, anchor="ms"):
        g.text((x, y), t, font=font, fill=fill, anchor=anchor)

    def wide(t, y, font, fill, gap):   # letters set apart, centred; returns the width
        ws = [g.textlength(ch, font=font) for ch in t]
        w = sum(ws) + gap * (len(t) - 1)
        x = (W - w) / 2
        for ch, cw in zip(t, ws):
            g.text((x, y), ch, font=font, fill=fill, anchor="ls")
            x += cw + gap
        return w

    def arrow(x, y, s, fill, w):
        g.line((x, y, x + s, y), fill=fill, width=w)
        g.line((x + s * .66, y - s * .3, x + s, y, x + s * .66, y + s * .3), fill=fill, width=w, joint="curve")

    def line(x0, x1, y, fill, w):
        g.rectangle((x0, y, x1, y + w - 1), fill=fill)

    name = ((art or {}).get("artist") or (art or {}).get("title") or "").strip()
    lw, ly, hy, hs = ((320, 180, 486, 100) if story else (235, 12, 250, 92)) if dark else \
                     ((290, 180, 480, 104) if story else (215, 18, 262, 96))
    logo = _asset("logo-dark" if dark else "logo-light").convert("RGBA")
    logo = logo.resize((lw, round(logo.height * lw / logo.width)), Image.LANCZOS)
    page.paste(logo, ((W - lw) // 2, ly), logo)
    put(head.replace("YENİ MÜZAYEDE", "MÜZAYEDE BAŞLADI") if dark else head, W // 2, hy,
        size(head.replace("YENİ MÜZAYEDE", "MÜZAYEDE BAŞLADI") if dark else head, "serif", hs, 940), "#DDB233" if dark else ink)
    if dark:
        w = wide(f"{b1} {b2}", hy + 56, _bfont(32, "sans"), "#FFFFFF", 5)
        for s in (-1, 1):
            x = W / 2 + s * (w / 2 + 28)
            line(min(x, x + s * 150), max(x, x + s * 150), hy + 43, "#DDB233", 3)
    else:
        line(W / 2 - 165, W / 2 + 165, hy + 30, GOLD, 5)
    y0, y1 = ((580, 1310) if story else (334, 1116)) if dark else ((564, 1300) if story else (330, 1092))
    im = Image.open(io.BytesIO(data)).convert("RGB")
    s = min(860 / im.width, (y1 - y0) / im.height)
    im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
    x, y = (W - im.width) // 2, (y0 + y1 - im.height) // 2
    if not dark:
        sh = Image.new("L", (W, H), 0)
        ImageDraw.Draw(sh).rectangle((x, y + 12, x + im.width, y + 12 + im.height), fill=64)
        page.paste("#000000", (0, 0), sh.filter(ImageFilter.GaussianBlur(14)))
    page.paste(im, (x, y))
    if not dark:   # the round badge on the work's upper corner
        R = 132
        cx, cy = min(x + im.width - 20, W - 26 - R), y + 88
        big = Image.new("L", (R * 8, R * 8), 0)
        ImageDraw.Draw(big).ellipse((0, 0, R * 8 - 1, R * 8 - 1), fill=255)
        page.paste(GOLD, (cx - R, cy - R), big.resize((R * 2, R * 2), Image.LANCZOS))
        page.paste("#000000", (cx - R + 6, cy - R + 6), big.resize((R * 2 - 12, R * 2 - 12), Image.LANCZOS))
        put(b1, cx, cy - 14, size(b1, "serif", 42 if b1 == "SON" else 30, 2 * R - 44), "#FFFFFF")
        put(b2, cx, cy + 42, size(b2, "sans-bold" if b2[0].isdigit() else "serif", 40 if b2[0].isdigit() else 48, 2 * R - 44), "#FFFFFF")
        b = 1346 if story else 1124
        line(60, W - 60, b, INK, 3)
        put(name, W // 2, b + 62, size(name, "serif", 52, W - 120), ink)
        t = call or "İLGİNİZ İÇİN TEŞEKKÜRLER"
        f = size(t, "serif", 46, W - 200)
        w = g.textlength(t, font=f) + (70 if call else 0)
        put(t, (W - w) / 2, b + 128, f, GOLD, "ls")
        if call:
            arrow((W + w) / 2 - 50, b + 113, 50, GOLD, 4)
        line((W - w) / 2 - 8, (W + w) / 2 + 8, b + 143, GOLD, 4)
        wide("1622art.com", b + 196, _bfont(34, "sans"), ink, 3)
    else:
        b = 1360 if story else 1156
        line(52, 54, b, "#DDB233", 78)
        put(name, 80, b + 54, size(name, "serif", 48, 456), "#FFFFFF", "ls")
        g.rectangle((566, b, 1036, b + 83), fill="#DDB233")
        t = "HEMEN PEY VER" if call else "TEŞEKKÜRLER"
        f = _bfont(38, "sans-bold")
        w = g.textlength(t, font=f) + (66 if call else 0)
        put(t, 801 - w / 2, b + 55, f, "#000000", "ls")
        if call:
            arrow(801 + w / 2 - 46, b + 42, 46, "#000000", 5)
        w = wide("1622art.com", b + 142, _bfont(32, "sans"), "#FFFFFF", 4)
        line(52, W / 2 - w / 2 - 32, b + 130, "#DDB233", 3)
        line(W / 2 + w / 2 + 32, W - 52, b + 130, "#DDB233", 3)
    out = io.BytesIO()
    page.save(out, "JPEG", quality=92)
    return out.getvalue()


def draw_sold(data, art=None, *, story=False, dark=False):
    """The closing picture, shared by itself when a work sells."""
    return draw_card(data, art, stage=ig_stage(sold=True), story=story, dark=dark)


def publish_story_jpeg(data):
    """Upload a 9:16 JPEG and publish it as a story. Returns the published media id."""
    c = _conn()
    t, ig = _tok(c), c["igId"]
    key = f"i/{os.urandom(8).hex()}.jpg"
    blob = _bucket().blob(key)
    blob.upload_from_string(data, content_type="image/jpeg")
    try:
        made = _gpost(f"/{ig}/media", image_url=f"{_img_door}/{key}", media_type="STORIES", access_token=t)["id"]
        for _ in range(20):
            st = _graph(f"/{made}", fields="status_code", access_token=t).get("status_code")
            if st == "FINISHED":
                break
            if st in ("ERROR", "EXPIRED"):
                raise RuntimeError("Instagram görseli işleyemedi. Yeniden deneyin.")
            time.sleep(1.5)
        done = _gpost(f"/{ig}/media_publish", creation_id=made, access_token=t)
    finally:
        try:
            blob.delete()
        except Exception:
            pass
    return done.get("id", "")


def publish_comment(media_id, message):
    c = _conn()
    t = _tok(c)
    r = _http.post(f"{GRAPH}/{media_id}/comments", data={"message": message[:300], "access_token": t}, timeout=30)
    d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or "error" in d:
        e = d.get("error") or {}
        if e.get("code") in (10, 200) or "permission" in str(e.get("message", "")).lower():
            raise RuntimeError("Yorum izni yok. Meta uygulamasına instagram_manage_comments eklenmeli.")
        raise RuntimeError(e.get("error_user_msg") or e.get("message") or f"Instagram yorumu yazamadı ({r.status_code}).")
    return d.get("id", "")


def delete_comment(comment_id):
    """Removes one of the bot's own comments from the account's own post. True also when it is already gone."""
    r = _http.delete(f"{GRAPH}/{comment_id}", params={"access_token": _tok(_conn())}, timeout=30)
    d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    e = d.get("error") or {}
    if r.status_code == 200 and not e:
        return True
    if e.get("code") == 100 and e.get("error_subcode") == 33:   # no such comment (someone deleted it by hand)
        return True
    print("ig comment not deleted:", comment_id, str(e.get("message") or r.status_code)[:200], flush=True)
    return False


KIND_TR = {"auction": "Müzayede", "sold": "Satıldı", "sale": "Satış"}


def listing_caption(listing, kind, show_price, link, lot=None):
    """Caption for a Satış / Müzayede feed post: details + the site address (tappable in the caption on the web)."""
    lines = [listing.get("artist") or "",
             ", ".join(x for x in (listing.get("title"), listing.get("year")) if x),
             " · ".join(x for x in (listing.get("technique"), listing.get("size")) if x), ""]
    if kind == "auction" and lot:
        tr = datetime.datetime.fromtimestamp(lot["ends"], zoneinfo.ZoneInfo("Europe/Istanbul"))
        lines += [f"Müzayede · Lot {lot.get('no')}",
                  f"Açılış fiyatı: {int(lot['start_price']):,} TL".replace(",", "."),
                  f"Kapanış: {tr.day} {AYLAR[tr.month - 1]} {tr:%H.%M}"]
    else:
        lines.append(KIND_TR.get(kind, "Satış"))
        if show_price and listing.get("buy_price"):
            lines.append(f"Fiyat: {int(listing['buy_price']):,} TL".replace(",", "."))
        elif kind == "sale" and listing.get("offers"):
            lines.append("Teklife açık")
    addr = (link or "").replace("https://", "").replace("http://", "").strip()
    if kind == "auction" and lot and addr:   # as in lot_caption: the live comment has the current pey
        lines = [f"Açık artırma: güncel pey yorumlarda ve {addr} adresinde.", ""] + lines
    tip = "Pey vermek için profildeki bağlantıya dokunun" if kind == "auction" else "Ayrıntılar için"
    lines += ["", f"{tip}: {addr}" if addr else tip]
    out = "\n".join(lines).strip()
    while "\n\n\n" in out:
        out = out.replace("\n\n\n", "\n\n")
    return out[:2200]


def pieces(lid, listing):
    """Everything a post of this work carries: (photos, video addresses, how many did not fit or could not be read). Instagram
    takes ten pieces; the videos always get their place, and the last photos are the ones left out."""
    vids = (listing.get("videos") or [])[:CAROUSEL_MAX - 1]
    photos = []
    for p in (listing.get("photos") or [])[:CAROUSEL_MAX - len(vids)]:
        try:
            photos.append(_bucket().blob(f"market/{lid}/{p['id']}.jpg").download_as_bytes())
        except Exception as e:
            print("ig photo:", lid, p.get("id"), str(e)[:200], flush=True)
    urls = video_links(lid, vids, wait=100) if photos else []
    return photos, urls, len(listing.get("photos") or []) + len(listing.get("videos") or []) - len(photos) - len(urls)


def publish_feed(photo_jpegs, caption, video_urls=None, art=None, cover=None, check=False):
    """Publish a single image or carousel on the 16/22 account. photo_jpegs: list of JPEG bytes.
    art: optional artwork fields drawn on each feed image (never pey). cover: a finished 1080×1350 JPEG that stands in for
    the first photo (the sheet's picture with the time left, or the SATILDI one). Returns {permalink, ig_media_id, …}.
    check: Instagram prepares everything, but nothing is published."""
    c = _conn()
    t, ig = _tok(c), c["igId"]
    keys, items, fresh, left, dropped = [], [], [], [], 0
    video_urls = video_urls or []
    mid = link = ""

    def drop(ks):
        for k in ks:
            try:
                _bucket().blob(k).delete()
            except Exception:
                pass

    try:
        for n, raw in enumerate(photo_jpegs[:CAROUSEL_MAX]):
            key = f"i/{os.urandom(8).hex()}.jpg"
            _bucket().blob(key).upload_from_string(cover if cover and n == 0 else to_post(raw, art), content_type="image/jpeg")
            keys.append(key)
            fresh.append(key)
        for url in video_urls[:max(0, CAROUSEL_MAX - len(keys))]:
            keys.append(("vid", url))
        if not keys:
            raise RuntimeError("Paylaşılacak görsel veya video yok.")
        solo = len(keys) == 1
        for k in keys:
            if isinstance(k, tuple):
                kw = {"media_type": "VIDEO", "video_url": k[1], "access_token": t}
                if solo:
                    kw["caption"] = caption
                else:
                    kw["is_carousel_item"] = "true"
                made = _gpost(f"/{ig}/media", **kw)
                items.append({"id": made["id"], "kind": "vid", "solo": solo})
            else:
                kw = {"image_url": f"{_img_door}/{k}", "access_token": t}
                if solo:
                    kw["caption"] = caption
                else:
                    kw["is_carousel_item"] = "true"
                made = _gpost(f"/{ig}/media", **kw)
                items.append({"id": made["id"], "kind": "img", "solo": solo})
        ok, bad = set(), set()
        for n in range(36):   # videos need a while; photos are usually ready at once. Only those not ready are asked about:
            for it in items:  # every question counts towards Instagram's limit
                if it["id"] in ok | bad:
                    continue
                r = _graph(f"/{it['id']}", fields="status_code,status", access_token=t)
                if r.get("status_code") == "FINISHED":
                    ok.add(it["id"])
                elif r.get("status_code") in ("ERROR", "EXPIRED"):
                    bad.add(it["id"])
                    print("ig item refused:", it["kind"], str(r.get("status"))[:200], flush=True)
            if len(ok | bad) == len(items):
                break
            time.sleep(1.5 if n < 6 else 4)
        left = [it for it in items if it["id"] in ok]   # what is not ready after two minutes is left out, the rest is shared
        dropped = len(items) - len(left)
        if not left:
            raise RuntimeError("Instagram parçaları işleyemedi.")
        if len(left) == 1 or left[0].get("solo"):
            box = left[0]["id"]
        else:
            box = _gpost(f"/{ig}/media", media_type="CAROUSEL", children=",".join(i["id"] for i in left),
                         caption=caption, access_token=t)["id"]
            for _ in range(20):
                st = _graph(f"/{box}", fields="status_code", access_token=t).get("status_code")
                if st == "FINISHED":
                    break
                if st in ("ERROR", "EXPIRED"):
                    raise RuntimeError("Instagram carousel’i hazırlayamadı. Yeniden deneyin.")
                time.sleep(1.5)
        if check:
            return {"state": "checked", "photos": sum(i["kind"] == "img" for i in left),
                    "videos": sum(i["kind"] == "vid" for i in left), "dropped": dropped}
        done = _gpost(f"/{ig}/media_publish", creation_id=box, access_token=t)
        mid = done.get("id", "")
        link = _graph(f"/{mid}", fields="permalink", access_token=t).get("permalink") or ""
    finally:
        drop(fresh)
    return {"permalink": link, "ig_media_id": mid, "count": len(left), "dropped": dropped,
            "igUser": c.get("igUser", "")}


def share_listing(lid, *, kind, show_price, link, story_jpeg=None, lot=None, cover=None):
    """Satış button: feed post of the work only (no story). If this listing already has an ig_post, return it and do
    not publish again. story_jpeg is ignored (kept in the signature for older clients)."""
    if not re.fullmatch(r"[0-9a-f]{16}", lid or ""):
        return {"error": "Eser bulunamadı.", "code": 404}
    if kind not in KIND_TR:
        return {"error": "Story türü anlaşılamadı.", "code": 400}
    ref = _db().collection("market_listings").document(lid)
    snap = ref.get()
    listing = snap.to_dict() if snap.exists else None
    if not listing:
        return {"error": "Eser bulunamadı.", "code": 404}
    if not listing.get("photos"):
        return {"error": "Eserin en az bir fotoğrafı olmalı.", "code": 400}
    existing = next((u.strip() for u in (listing.get("ig_post"), listing.get("ig_url"))
                     if isinstance(u, str) and re.match(r"^https://(www\.)?instagram\.com/", u.strip(), re.I)), "")
    if existing:
        c = _site_conn() or {}
        # Media id may have landed after an earlier bid left ig_pey_pending on a linked lot.
        _flush_pey_comments_for_listing(lid)
        return {"state": "exists", "permalink": existing, "ig_media_id": listing.get("ig_media_id", ""),
                "igUser": c.get("igUser", ""), "story": False}
    photos, vids, missing = pieces(lid, listing)
    if not photos:
        return {"error": "Fotoğraflar okunamadı.", "code": 400}
    cap = listing_caption(listing, kind, bool(show_price), link, lot=lot)
    art = {k: listing.get(k) for k in ("artist", "title", "year", "technique", "size")}
    feed = publish_feed(photos, cap, video_urls=vids, art=art, cover=cover)
    ref.update({"ig_post": feed["permalink"] or "-", "ig_media_id": feed.get("ig_media_id", ""),
                "ig_share_kind": kind, "ig_shared_at": int(time.time())})
    # story_jpeg deliberately unused — no automatic / button-driven story publish
    _flush_pey_comments_for_listing(lid)
    return {"state": "done", "permalink": feed["permalink"], "ig_media_id": feed.get("ig_media_id", ""),
            "igUser": feed.get("igUser", ""), "count": feed.get("count"), "dropped": feed.get("dropped", 0) + missing,
            "story": False, "story_id": ""}


PLACES = ("post", "story")


def _story(listing_ref, data):
    sid = publish_story_jpeg(data)
    listing_ref.update({"ig_story_at": int(time.time())})
    return sid


def _post_of_lot(lid, ref=None):
    """A post made as the lot was opened is kept on the lot only. Found here, so the sheet does not post the work twice."""
    link = _listing_ig(lid)[0]
    if link:
        return link
    for s in _db().collection("auction_lots").where("listing", "==", lid).stream():
        l = s.to_dict() or {}
        if l.get("status") == "live" and str(l.get("ig_post") or "").startswith("https://"):
            if ref:
                ref.update({"ig_post": l["ig_post"], "ig_media_id": l.get("ig_media_id", "")})
            return l["ig_post"]
    return ""


ART = ("artist", "title", "year", "technique", "size")


def check_post(lid):
    """Has Instagram prepare the post of a work with everything in it, and publishes nothing: does it take every piece?"""
    snap = _db().collection("market_listings").document(lid).get()
    d = snap.to_dict() if snap.exists else None
    if not d:
        return {"error": "Eser bulunamadı.", "code": 404}
    photos, vids, missing = pieces(lid, d)
    if not photos:
        return {"error": "Fotoğraflar okunamadı.", "code": 400}
    r = publish_feed(photos, "", video_urls=vids, art={k: d.get(k) for k in ART}, check=True)
    return dict(r, dropped=r["dropped"] + missing)


def share_again(ref, d, link, cover):
    """A new post of a work whose post is up already, to show how much time is left: that picture, then
    the other photos and the videos. The live comment stays
    under the first post, so this caption sends people to the site for the current pey."""
    addr = (link or SITE).replace("https://", "")
    head = [d.get("artist") or "", ", ".join(x for x in (d.get("title"), d.get("year")) if x),
            " · ".join(x for x in (d.get("technique"), d.get("size")) if x)]
    cap = "\n".join([x for x in head if x] + ["", "Açık artırma devam ediyor.", f"Güncel pey ve pey vermek için: {addr}"])
    photos, vids, missing = pieces(ref.id, d)
    r = publish_feed(photos or [cover], cap[:2200], video_urls=vids, art={k: d.get(k) for k in ART}, cover=cover)
    ref.update({"ig_again_at": int(time.time())})
    return {"state": "done", "permalink": r["permalink"], "again": True, "count": r["count"], "dropped": r["dropped"] + missing}


def share(lid, *, to, link, cover=None, story=None, dark=False, lot=None, again=False):
    """The sheet on a work (admins): share it as a post, a story or both, with the pictures the page drew at the press.
    While it is in auction every place it was shared in is kept (ig_to), for the closing share when it sells. again: a post
    is wanted though one is up already. One place failing does
    not undo the other: each answers for itself ({post: {...}, story: {...}})."""
    ref = _db().collection("market_listings").document(lid)
    snap = ref.get()
    d = snap.to_dict() if snap.exists else None
    if not d or d.get("status") not in ("auction", "sold"):
        return {"error": "Yalnızca açık artırmadaki ya da satılmış bir eser paylaşılabilir.", "code": 400}
    if d["status"] == "sold":
        out = share_sold(lid, to, link, cover=cover, story=story, dark=dark)
    else:
        ref.update({"ig_to": [w for w in PLACES if w in to or w in (d.get("ig_to") or [])], "ig_dark": bool(dark)})
        out = {}
        if "post" in to:
            try:
                up = _post_of_lot(lid, ref)
                out["post"] = share_again(ref, d, link, cover) if up and again and cover else share_listing(lid, kind="auction", show_price=False, link=link, lot=lot, cover=cover)
            except RuntimeError as e:
                print("ig share:", lid, "post", str(e)[:200], flush=True)
                out["post"] = {"error": str(e)}
        if story and "story" in to:
            try:
                out["story"] = {"state": "done", "id": _story(ref, story)}
            except RuntimeError as e:
                print("ig share:", lid, "story", str(e)[:200], flush=True)
                out["story"] = {"error": str(e)}
    return dict(out, igUser=(_site_conn() or {}).get("igUser", ""))


def share_state(lid):
    """What the sheet shows when it opens: where the work is already, and the places ticked last time."""
    snap = _db().collection("market_listings").document(lid).get()
    d = snap.to_dict() if snap.exists else None
    if not d:
        return None
    if d.get("status") == "auction" and d.get("videos"):
        video_links(lid, d["videos"])   # a copy still missing is begun while the sheet is open
    sold = {w: _db().collection("ig_sold").document(f"{lid}_{w}").get() for w in PLACES}
    return {"status": d.get("status"), "to": d.get("ig_to"), "dark": bool(d.get("ig_dark")), "post": _post_of_lot(lid),
            "story_at": d.get("ig_story_at"),
            "sold": {w: bool(s.exists and s.to_dict().get("id")) for w, s in sold.items()}}


def share_sold(lid, to, link, *, cover=None, story=None, dark=False):
    """SATILDI, once in each place: a mark (ig_sold/<listing>_<place>) is put down before sharing, so the closing of the lot
    and an admin's press never share twice. A mark left by a share that failed is taken away again."""
    from google.api_core.exceptions import AlreadyExists
    snap = _db().collection("market_listings").document(lid).get()
    d = snap.to_dict() if snap.exists else None
    if not d or not d.get("photos"):
        return {"error": "Eser bulunamadı.", "code": 404}
    out, raw = {}, None
    for where in [w for w in PLACES if w in to]:
        mark = _db().collection("ig_sold").document(f"{lid}_{where}")
        old = mark.get()
        if old.exists and not old.to_dict().get("id") and time.time() - old.to_dict().get("at", 0) > 900:
            mark.delete()   # the service stopped in the middle of an earlier try
        try:
            mark.create({"listing": lid, "where": where, "at": int(time.time())})
        except AlreadyExists:
            out[where] = {"state": "exists", "permalink": ((old.to_dict() or {}) if old.exists else {}).get("link", "")}
            continue
        try:
            pic = cover if where == "post" else story
            if not pic:
                raw = raw or _bucket().blob(f"market/{lid}/{d['photos'][0]['id']}.jpg").download_as_bytes()
                pic = draw_sold(raw, d, story=where == "story", dark=dark)
            if where == "post":
                photos, vids, missing = pieces(lid, d)
                r = publish_feed(photos or [pic], listing_caption(d, "sold", False, link), video_urls=vids,
                                 art={k: d.get(k) for k in ART}, cover=pic)
                missing += r["dropped"]
                mid, perma = r["ig_media_id"], r["permalink"]
            else:
                mid, perma, missing = publish_story_jpeg(pic), "", 0
            mark.update({"id": mid or "-", "link": perma})
            out[where] = {"state": "done", "permalink": perma, "id": mid, "dropped": missing}
        except Exception as e:
            mark.delete()
            print("ig sold:", lid, where, str(e)[:200], flush=True)
            out[where] = {"error": str(e) if isinstance(e, RuntimeError) else "Paylaşılamadı. Yeniden deneyin."}
    return out


LAST_DAY = 86400


def last_day_due(lid, now=None):
    """The lot and its listing when the “SON 24 SAAT” story should go up now, else None. Only a work that is on Instagram
    already; not an auction of a day or less, and not when it was shared by hand within the last day."""
    now = now or time.time()
    snap = _db().collection("auction_lots").document(lid).get()
    d = snap.to_dict() if snap.exists else None
    if not d or d.get("status") != "live" or not 0 < d["ends"] - now <= LAST_DAY:
        return None
    if d.get("starts") and d["ends"] - d["starts"] <= LAST_DAY + 3600:
        return None
    l = _db().collection("market_listings").document(d.get("listing") or "-").get()
    l = l.to_dict() if l.exists else None
    if not l or l.get("status") != "auction" or not l.get("photos"):
        return None
    if not (l.get("ig_to") or _listing_ig(d["listing"])[0] or str(d.get("ig_post") or "").startswith("https://")):
        return None
    if max(l.get("ig_story_at") or 0, l.get("ig_shared_at") or 0, l.get("ig_again_at") or 0) >= d["ends"] - LAST_DAY:
        return None
    old = _db().collection("ig_sold").document(f"{lid}_son24").get()
    o = old.to_dict() if old.exists else None
    # shared for this closing time (a few minutes' extension is the same one), or tried three times, or being shared now
    if o and d["ends"] - o.get("ends", 0) < LAST_DAY and (o.get("id") or o.get("tries", 0) >= 3 or now - o.get("at", 0) < 280):
        return None
    return d, l, (o or {}).get("tries", 0) if o and d["ends"] - o.get("ends", 0) < LAST_DAY else 0, bool(o)


def run_last_day(lid):
    """The story of a work in its last 24 hours, by itself and once: a mark (ig_sold/<lot>_son24) goes down before sharing."""
    from google.api_core.exceptions import AlreadyExists
    due = last_day_due(lid)
    if not due:
        return {"skipped": True}
    d, l, tries, marked = due
    mark = _db().collection("ig_sold").document(f"{lid}_son24")
    if marked:
        mark.delete()
    try:
        mark.create({"listing": d["listing"], "ends": d["ends"], "at": int(time.time()), "tries": tries + 1})
    except AlreadyExists:
        return {"skipped": True}
    try:
        raw = _bucket().blob(f"market/{d['listing']}/{l['photos'][0]['id']}.jpg").download_as_bytes()
        pic = draw_card(raw, l, stage=ig_stage(d["ends"], starts=d.get("starts")), story=True, dark=bool(l.get("ig_dark")))
        sid = publish_story_jpeg(pic)
    except Exception as e:   # tried again at the next turn of the timed job, three times in all
        print("ig last day:", lid, str(e)[:200], flush=True)
        _status(lid, "Instagram: son 24 saat story’si paylaşılamadı.")
        return {"error": "Paylaşılamadı."}
    mark.update({"id": sid or "-"})
    _db().collection("market_listings").document(d["listing"]).update({"ig_story_at": int(time.time())})
    _status(lid, "Instagram: son 24 saat story’si paylaşıldı.")
    return {"state": "done", "id": sid}


def run_sold(lid):
    """A lot has closed with a winner: SATILDI goes where the work had been shared from the sheet."""
    snap = _db().collection("auction_lots").document(lid).get()
    d = snap.to_dict() if snap.exists else None
    if not d or d.get("status") != "sold":
        return {"skipped": True}
    l = _db().collection("market_listings").document(d.get("listing") or "-").get()
    l = l.to_dict() if l.exists else None
    to = (l or {}).get("ig_to") or []
    if not to or l.get("status") != "sold":
        return {"skipped": True}
    out = share_sold(d["listing"], to, f"{SITE}/l/?{lid}", dark=bool(l.get("ig_dark")))
    bad = [r["error"] for r in out.values() if isinstance(r, dict) and r.get("error")]
    _status(lid, "Instagram: satıldı paylaşımı yapılamadı. " + bad[0] if bad else "Instagram: satıldı paylaşımı yapıldı.")
    return out


def _listing_ig(listing_id):
    """Permalink and media id saved on the Satış listing (ig_post / ig_url / ig_media_id)."""
    if not listing_id:
        return "", ""
    snap = _db().collection("market_listings").document(listing_id).get()
    ld = snap.to_dict() if snap.exists else None
    if not ld:
        return "", ""
    link = next((u.strip() for u in (ld.get("ig_post"), ld.get("ig_url"))
                 if isinstance(u, str) and re.match(r"^https://(www\.)?instagram\.com/", u.strip(), re.I)), "")
    mid = (ld.get("ig_media_id") or "").strip()
    if mid == "-":
        mid = ""
    return link, mid


def _ig_media_ok(mid):
    return bool(mid) and mid != "-"


def _schedule_pey_if_pending(lid):
    """Retry a waiting Güncel pey comment once the feed post / media id is known."""
    try:
        snap = _db().collection("auction_lots").document(lid).get()
        d = snap.to_dict() if snap.exists else None
        if d and d.get("ig_pey_pending"):
            _schedule(f"/ig/auto/pey-comment/{lid}", lid, delay=0)
    except Exception as e:
        print("ig pey retry:", lid, str(e)[:200], flush=True)


def _flush_pey_comments_for_listing(listing_id):
    """After a Satış share saves ig_media_id on the listing, finish pending lot comments."""
    if not listing_id:
        return
    try:
        for snap in _db().collection("auction_lots").where("listing", "==", listing_id).stream():
            d = snap.to_dict() or {}
            if d.get("ig_pey_pending"):
                _schedule(f"/ig/auto/pey-comment/{snap.id}", snap.id, delay=0)
    except Exception as e:
        print("ig pey flush:", listing_id, str(e)[:200], flush=True)


def step_carousel(lid, cover=b""):
    """One step of carousel publish (same contract as POST /ig/carousel/<lid>). Returns a dict with state or error."""
    ref = _db().collection("auction_lots").document(lid)
    snap = ref.get()
    d = snap.to_dict() if snap.exists else None
    if not d:
        return {"error": "Lot bulunamadı.", "code": 404}
    if d.get("ig_post"):
        _schedule_pey_if_pending(lid)
        return {"state": "done", "permalink": d["ig_post"], "ig_media_id": d.get("ig_media_id", "")}
    # Earlier share via Satış stored the permalink on market_listings only — do not publish a second post.
    existing, media_id = _listing_ig(d.get("listing"))
    if existing:
        upd = {"ig_post": existing, "ig_media_id": media_id, "ig_job": {}}
        if not d.get("ig_url"):
            upd["ig_url"] = existing
        ref.update(upd)
        _schedule_pey_if_pending(lid)
        c = _conn() or {}
        return {"state": "done", "permalink": existing, "ig_media_id": media_id, "igUser": c.get("igUser", ""),
                "count": 0, "dropped": 0}
    c = _conn()
    job, fresh = d.get("ig_job") or {}, []

    def drop(keys):
        for k in keys:
            try:
                _bucket().blob(k).delete()
            except Exception:
                pass

    try:
        t, ig = _tok(c), c["igId"]
        if not job.get("items") or time.time() - job.get("at", 0) > 20 * 3600:
            drop(job.get("keys", []))
            if d.get("status") != "live":
                return {"error": "Yalnızca açık bir lot paylaşılabilir.", "code": 400}
            keys_raw, art = [], d.get("art") or {}
            pics = ([("cover", cover)] if cover else []) + [("photo", p["id"]) for p in d.get("photos") or []]
            vids = (d.get("videos") or [])[:CAROUSEL_MAX - 1]   # the videos always get their place among the ten
            for kind, v in pics[:CAROUSEL_MAX - len(vids)]:
                try:
                    raw = v if kind == "cover" else _bucket().blob(f"market/{d['listing']}/{v}.jpg").download_as_bytes()
                    key = f"i/{os.urandom(8).hex()}.jpg"
                    _bucket().blob(key).upload_from_string(
                        to_post(raw, art) if keys_raw or kind == "cover" else
                        draw_card(raw, art, stage=ig_stage(d.get("ends"), starts=d.get("starts"))), content_type="image/jpeg")
                    keys_raw.append(("img", key))
                    fresh.append(key)
                except Exception:
                    continue
            for url in video_links(d["listing"], vids):
                keys_raw.append(("vid", url))
            if not keys_raw:
                drop(fresh)
                return {"error": "Paylaşılacak görsel veya video yok.", "code": 400}
            items, solo = [], len(keys_raw) == 1
            for kind, val in keys_raw:
                if kind == "img":
                    kw = {"image_url": f"{_img_door}/{val}", "access_token": t}
                    if solo:
                        kw["caption"] = lot_caption(lid, d)
                    else:
                        kw["is_carousel_item"] = "true"
                    made = _gpost(f"/{ig}/media", **kw)
                    items.append({"id": made["id"], "kind": "img", "solo": solo})
                else:
                    kw = {"media_type": "VIDEO", "video_url": val, "access_token": t}
                    if solo:
                        kw["caption"] = lot_caption(lid, d)
                    else:
                        kw["is_carousel_item"] = "true"
                    made = _gpost(f"/{ig}/media", **kw)
                    items.append({"id": made["id"], "kind": "vid", "solo": solo})
            job = {"items": items, "keys": fresh, "at": int(time.time()), "dropped": 0}
            ref.update({"ig_job": job})
            fresh = []
        left, ready, dropped = [], True, job.get("dropped", 0)
        for it in job["items"]:
            st = _graph(f"/{it['id']}", fields="status_code", access_token=t).get("status_code")
            if st in ("ERROR", "EXPIRED"):
                dropped += 1
                continue
            ready = ready and st == "FINISHED"
            left.append(it)
        if dropped != job.get("dropped", 0):
            job = dict(job, items=left, dropped=dropped)
            ref.update({"ig_job": job})
        if not ready:
            return {"state": "processing", "of": len(left), "dropped": dropped}
        if not left:
            ref.update({"ig_job": {}})
            drop(job.get("keys", []))
            return {"error": "Instagram parçaları işleyemedi.", "code": 502}
        now = ref.get().to_dict() or {}
        if now.get("ig_post"):
            return {"state": "done", "permalink": now["ig_post"], "ig_media_id": now.get("ig_media_id", "")}
        if len(left) == 1 or left[0].get("solo"):
            box = left[0]["id"]
        else:
            box = _gpost(f"/{ig}/media", media_type="CAROUSEL", children=",".join(i["id"] for i in left),
                         caption=lot_caption(lid, d), access_token=t)["id"]
            for _ in range(20):
                st = _graph(f"/{box}", fields="status_code", access_token=t).get("status_code")
                if st == "FINISHED":
                    break
                if st in ("ERROR", "EXPIRED"):
                    raise RuntimeError("Instagram carousel’i hazırlayamadı. Yeniden deneyin.")
                time.sleep(1.5)
        done = _gpost(f"/{ig}/media_publish", creation_id=box, access_token=t)
        mid = done.get("id", "")
        link = _graph(f"/{mid}", fields="permalink", access_token=t).get("permalink") or ""
    except RuntimeError as e:
        drop(fresh)
        return {"error": str(e), "code": 502}
    upd = {"ig_post": link or "-", "ig_media_id": mid, "ig_job": {}}
    if link and not d.get("ig_url"):
        upd["ig_url"] = link
    ref.update(upd)
    drop(job.get("keys", []))
    _schedule_pey_if_pending(lid)
    return {"state": "done", "permalink": link, "ig_media_id": mid, "igUser": c.get("igUser", ""),
            "dropped": dropped, "count": len(left)}


def run_lot_open(lid):
    """Publish the feed carousel only (no opening story). Safe to call more than once."""
    ref = _db().collection("auction_lots").document(lid)
    snap = ref.get()
    d = snap.to_dict() if snap.exists else None
    if not d:
        return {"error": "Lot bulunamadı."}
    out = {"carousel": None, "story": None}
    try:
        if not d.get("ig_post"):
            _status(lid, "Instagram: carousel hazırlanıyor…")
            deadline = time.time() + 240
            while True:
                r = step_carousel(lid)
                if r.get("error"):
                    _status(lid, "Instagram: " + r["error"])
                    out["carousel"] = r
                    return out
                if r.get("state") == "done":
                    out["carousel"] = r
                    break
                if time.time() >= deadline:
                    _status(lid, "Instagram: videolar hâlâ işleniyor; birazdan yeniden denenecek…")
                    out["carousel"] = r
                    _schedule(f"/ig/auto/lot/{lid}", lid, delay=30)
                    return out
                time.sleep(6)
        else:
            out["carousel"] = {"state": "done", "permalink": d["ig_post"]}
        d = ref.get().to_dict() or d
        # mark so older clients / status checks know we intentionally skip the opening story
        if not d.get("ig_open_story"):
            ref.update({"ig_open_story": "skipped"})
        out["story"] = {"skipped": True}
        user = (_site_conn() or {}).get("igUser") or "1622art.tr"
        _status(lid, f"Instagram: carousel paylaşıldı (@{user}).")
    except Exception as e:
        _status(lid, "Instagram: " + str(e)[:240])
        out["error"] = str(e)
    return out


def run_pey_comment(lid):
    """One live comment under the lot's post: the current pey goes up first, then the bot's earlier ones come down, so
    the post is never without it. The comments still up are kept on the lot (ig_comments: [{id, cur}]): one that could
    not be deleted is tried again at the next pey, and if two instances comment at once the highest pey stays."""
    from google.cloud import firestore
    ref = _db().collection("auction_lots").document(lid)
    with _comment_lock:
        snap = ref.get()
        d = snap.to_dict() if snap.exists else None
        if not d or not d.get("cur"):
            return {"skipped": True}
        cur, paddle = d["cur"], (d.get("paddles") or {}).get(d.get("leader") or "")   # the lot as it is now, not when this was asked for
        if d.get("ig_comment_cur") == cur:
            return {"skipped": True, "reason": "already"}
        mid = (d.get("ig_media_id") or "").strip()
        if not _ig_media_ok(mid):
            # Satış share stores ig_media_id on market_listings; lot may still be empty.
            link, mid = _listing_ig(d.get("listing"))
            if not _ig_media_ok(mid):
                # Keep ig_pey_pending so a later share / carousel can flush the comment.
                return {"skipped": True, "reason": "no_media"}
            upd = {"ig_media_id": mid}
            if link:
                upd["ig_post"] = link
                if not d.get("ig_url"):
                    upd["ig_url"] = link
            ref.update(upd)
        msg = f"Güncel pey: {rules.tl(cur)}" + (f" · Katılımcı {paddle}" if paddle else "")
        try:
            cid = publish_comment(mid, msg)
        except Exception as e:
            print("ig comment:", lid, str(e)[:200], flush=True)
            return {"error": str(e)}
        ref.update({"ig_comment_cur": cur, "ig_pey_pending": {},
                    **({"ig_comments": firestore.ArrayUnion([{"id": cid, "cur": cur}])} if cid else {})})
        up = (ref.get().to_dict() or {}).get("ig_comments") or []
        keep = max(up, key=lambda c: (c["cur"], c["id"]), default=None)
        gone = []
        for c in up:
            if c != keep:
                try:
                    if delete_comment(c["id"]):
                        gone.append(c)
                except Exception as e:
                    print("ig comment not deleted:", c["id"], type(e).__name__, flush=True)
        if gone:
            ref.update({"ig_comments": firestore.ArrayRemove(gone)})
        return {"id": cid, "message": msg, "deleted": len(gone)}


def run_pey_story(lid, scheduled_at):
    """No-op: automatic pey stories are disabled. Clears a pending flag left by an old timer if any."""
    ref = _db().collection("auction_lots").document(lid)
    with _pey_lock:
        snap = ref.get()
        d = snap.to_dict() if snap.exists else None
        if not d:
            return {"skipped": True}
        pending = d.get("ig_pey_pending")
        if pending:
            # drop the pending story request; the comment path already used the same pending blob
            ref.update({"ig_pey_pending": {}})
        return {"skipped": True, "reason": "stories_disabled"}
