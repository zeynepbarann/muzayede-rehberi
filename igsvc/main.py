#!/usr/bin/env python3
"""Instagram service for 1622art.com (Cloud Run: ig-1622).

Chosen members (custom claim "ig" on their Firebase account, see auth/roles.py) connect their Instagram professional
account through Meta's own login screen, then pull posts from public professional accounts (galleries, artists).
Each post's picture and caption are read by Claude; only artworks are kept, with artist, title, technique, size and
year filled in from the caption. The member reviews them in Hesabım and approves the ones that belong in Arşiv.

Safety
- The site never sees an Instagram password or token. Meta's login returns a code to this service; the access token
  it is exchanged for is stored here only, encrypted (Fernet, key in Secret Manager), in Firestore under ig_conn/{uid}.
  The database rules give browsers no access to anything but each person's own favourites.
- Every request carries the member's Firebase sign-in, checked here (signature, project, expiry and the "ig" claim).
- The Meta login "state" is signed and expires in 10 minutes, so a callback can only finish a login this member started.
- Members' permissions are read-only: the service reads public posts and cannot post, message or change anything on
  their accounts. The one exception is the 16/22 account itself (@1622art.tr): admins can put a story on it (/ig/story),
  and Müzayede auto-publishes carousels/stories/comments (ig_muzayede.py), which need instagram_content_publish and
  (for pey comments) instagram_manage_comments on that account's token.

Configuration (environment / Secret Manager): META_APP_ID, META_APP_SECRET, ANTHROPIC_API_KEY, TOKEN_KEY, STATE_KEY,
SELF_URL (this service's address, for Meta's redirect). Until the Meta app exists, /ig/status reports configured=false.
"""
import collections, base64, concurrent.futures as cf, datetime, gzip, hashlib, hmac, io, json, os, re, time, urllib.parse, zoneinfo

import anthropic
import requests
from cryptography.fernet import Fernet, InvalidToken
from flask import Flask, jsonify, redirect, request
from google.api_core.exceptions import ResourceExhausted
from google.auth.transport import requests as greq
from google.cloud import firestore, storage
from google.oauth2 import id_token

from kept import Kept
import names
from tech_names import full as full_tech

FIREBASE_PROJECT = "art1622-web"
SITE = "https://1622art.com"
GRAPH = "https://graph.facebook.com/v23.0"
SCOPES = "instagram_basic,pages_show_list,pages_read_engagement,business_management"
ORIGINS = {"https://1622art.com", "https://www.1622art.com", "https://zeynepbarann.github.io", "http://localhost:8765"}
BUCKET = os.environ.get("BUCKET", "16-22")
MODEL = "claude-opus-5-5"
PULL_LIMIT = 25

def secret(name):
    v = (os.environ.get(name) or "").strip()
    return "" if v in ("", "unset") else v

APP_ID, APP_SECRET, SELF_URL = secret("META_APP_ID"), secret("META_APP_SECRET"), secret("SELF_URL")
FERNET = Fernet(secret("TOKEN_KEY").encode()) if secret("TOKEN_KEY") else None
STATE_KEY = secret("STATE_KEY").encode()
CLAUDE = anthropic.Anthropic(api_key=secret("ANTHROPIC_API_KEY")) if secret("ANTHROPIC_API_KEY") else None

app = Flask(__name__)
_db = _bucket = None
_greq = greq.Request()


def db():
    global _db
    if _db is None:
        _db = firestore.Client(project=FIREBASE_PROJECT)
    return _db


def bucket():
    global _bucket
    if _bucket is None:
        _bucket = storage.Client().bucket(BUCKET)
    return _bucket


def img_key(url):
    """Same 16-hex key the site and imgproxy use, so the picture is served by the existing image door."""
    out = []
    for seed in (0x811C9DC5, 0x01000193):
        h = seed
        for b in url.encode("utf8"):
            h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
        out.append("%08x" % h)
    return "".join(out)


# ---------- web plumbing ----------
@app.after_request
def cors(resp):
    o = request.headers.get("Origin", "")
    if o in ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = o
        resp.vary.add("Origin")
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    if request.path != "/ig/public" or resp.status_code not in (200, 304):   # the open list may be kept and asked about again
        resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.route("/<path:_>", methods=["OPTIONS"])
def preflight(_):
    return ("", 204)


class Denied(Exception):
    pass


def member(role="ig", unconfirmed=False):
    """The signed-in member holding the given role (custom claim "ig" or "admin"; None = any signed-in visitor), or Denied.
    unconfirmed: also one whose e-mail is not confirmed yet. Only for noting that they signed up (market.py, /market/hello)."""
    h = request.headers.get("Authorization", "")
    if not h.startswith("Bearer "):
        raise Denied("Giriş yapın.")
    try:
        c = id_token.verify_firebase_token(h[7:], _greq, audience=FIREBASE_PROJECT)
    except Exception:
        raise Denied("Oturumunuzun süresi doldu; yeniden giriş yapın.")
    if not c or c.get("iss") != f"https://securetoken.google.com/{FIREBASE_PROJECT}":
        raise Denied("Giriş doğrulanamadı.")
    if role and c.get(role) is not True and not (role == "ig" and c.get("admin") is True):   # admins may use Instagram too
        raise Denied("Bu özellik hesabınız için açık değil.")
    provider = (c.get("firebase") or {}).get("sign_in_provider") or ""
    uid = c["user_id"]
    password_waiting = provider == "password" and not c.get("email_verified")
    oauth_waiting = False
    if provider in ("google.com", "apple.com"):
        import auth_mail
        oauth_waiting = auth_mail.is_held(uid)
    waiting = password_waiting or oauth_waiting
    if waiting and not unconfirmed:
        raise Denied("Önce e-posta adresinizi doğrulayın.")
    request.environ["member_email"] = c.get("email", "")
    request.environ["member_admin"] = c.get("admin") is True and not waiting
    request.environ["member_unconfirmed"] = waiting
    request.environ["member_provider"] = provider
    request.environ["member_name"] = (c.get("name") or "").strip()
    return uid


SITE_CONN = "_site"


def cid(uid):
    """Admins share one Instagram connection, the 16/22 account's: one token, one list of followed accounts, one review
    queue. Invited members keep their own."""
    return SITE_CONN if request.environ.get("member_admin") else uid


@app.errorhandler(Denied)
def denied(e):
    return jsonify(error=str(e)), 403


@app.errorhandler(ResourceExhausted)
def used_up(e):
    """The database's free reads for the day are gone; they come back at midnight in California."""
    print("firestore:", str(e)[:200], flush=True)
    now = datetime.datetime.now(zoneinfo.ZoneInfo("America/Los_Angeles"))
    back = datetime.datetime.combine(now.date() + datetime.timedelta(days=1), datetime.time(), now.tzinfo)
    tr = zoneinfo.ZoneInfo("Europe/Istanbul")
    day = "Bugün" if back.astimezone(tr).date() == now.astimezone(tr).date() else "Yarın"
    return jsonify(error=f"Sitenin günlük veri sınırı doldu. {day} saat {back.astimezone(tr):%H.%M}’de yeniden açılacak."), 503


def sign_state(uid):
    body = base64.urlsafe_b64encode(json.dumps({"u": uid, "e": int(time.time()) + 600}).encode()).decode().rstrip("=")
    mac = base64.urlsafe_b64encode(hmac.new(STATE_KEY, body.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return body + "." + mac


def read_state(s):
    try:
        body, mac = s.split(".")
        good = base64.urlsafe_b64encode(hmac.new(STATE_KEY, body.encode(), hashlib.sha256).digest()).decode().rstrip("=")
        if not hmac.compare_digest(mac, good):
            return None
        d = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return d["u"] if d["e"] > time.time() else None
    except Exception:
        return None


def configured():
    return bool(APP_ID and APP_SECRET and SELF_URL and FERNET and STATE_KEY)


def find_ig(t):
    """The Instagram professional account a Meta token reaches. A person's token lists their Facebook pages
    (/me/accounts); a Page token is the page itself, so its own instagram_business_account is asked instead."""
    if t.startswith("IG"):
        raise RuntimeError("Bu bir Instagram girişi anahtarı (IGAA…). Graph API Explorer’da “Facebook” anahtarı alın: "
                           "Meta uygulamasını seçin, “Kullanıcı erişim anahtarı” ya da sayfanızın anahtarını oluşturun.")
    try:
        pages = graph("/me/accounts", fields="name,instagram_business_account{id,username}", access_token=t).get("data", [])
        return next((p["instagram_business_account"] for p in pages if p.get("instagram_business_account")), None)
    except RuntimeError as e:
        if "nonexisting field (accounts)" not in str(e):
            raise
    return graph("/me", fields="instagram_business_account{id,username}", access_token=t).get("instagram_business_account")


META_TOKEN = secret("META_TOKEN")   # the 16/22 account's token, kept in Secret Manager (meta-token), never in the site
_site_ig = {}


def site_ig():
    """Which Instagram professional account the Secret Manager token belongs to; asked from Meta once per instance."""
    if META_TOKEN and not _site_ig:
        ig = find_ig(META_TOKEN)
        if ig:
            _site_ig.update(igId=ig["id"], igUser=ig.get("username", ""))
    return _site_ig


def conn(uid):
    snap = db().collection("ig_conn").document(uid).get()
    d = snap.to_dict() if snap.exists else None
    if uid == SITE_CONN and META_TOKEN and not (d or {}).get("tok"):
        try:
            ig = site_ig()
        except RuntimeError:
            ig = {}
        if ig:
            d = {**(d or {}), "plain": META_TOKEN, "tok": "secret", **ig, "secret": True}
    return d


def graph(path, **params):
    r = requests.get(GRAPH + path, params=params, timeout=30)
    d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or "error" in d:
        raise RuntimeError((d.get("error") or {}).get("message") or f"Instagram yanıt vermedi ({r.status_code}).")
    return d


def tok(c):
    if c.get("plain"):
        return c["plain"]
    try:
        return FERNET.decrypt(c["tok"].encode()).decode()
    except (InvalidToken, KeyError, AttributeError):
        raise RuntimeError("Instagram bağlantısı okunamadı; yeniden bağlayın.")


# ---------- the two lists that are read again and again (kept.py) ----------
def _public():
    return {s.id: s.to_dict() for s in db().collection("ig_public").stream()}


def _waiting_q(uid):
    return db().collection("ig_items").where("owner", "==", uid).where("status", "==", "pending")


PUB = Kept(bucket, "state/ig/public.json", _public)   # {media id: what everyone sees on Sosyal Medya}
_waiting = {}
_NAMES = [None, None]   # (version of the public list, account names), names.Index


def name_index(uid):
    """The artist spellings already on the site, so a new work by the same painter joins the same name."""
    pub = PUB.read()
    chosen = tuple(sorted({(w or {}).get("n", "") for w in ((conn(uid) or {}).get("artists") or {}).values()}))
    key = (PUB._mem[0], chosen)
    if _NAMES[0] != key:
        _NAMES[:] = [key, names.Index([(p.get("art") or {}).get("artist", "") for p in pub.values()], chosen)]
    return _NAMES[1]


def waiting(uid):
    """{id: work} of this person's works still waiting to be published."""
    if uid not in _waiting:
        _waiting[uid] = Kept(bucket, f"state/ig/waiting-{uid}.json", lambda: {
            s.id: {k: v for k, v in s.to_dict().items() if k not in ("owner", "caption")} for s in _waiting_q(uid).stream()})
    return _waiting[uid]


def how_many(q):
    return int(q.count().get()[0][0].value)   # one read for every thousand records


# ---------- connecting Instagram ----------
@app.get("/ig/status")
def status():
    uid = cid(member())
    c = conn(uid) or {}
    W = waiting(uid)
    if not W.check(how_many(_waiting_q(uid))):
        W.read()
    PUB.check(how_many(db().collection("ig_public")))
    counts = {"pending": len(W.read()), "approved": sum(1 for p in PUB.read().values() if p.get("by") == uid),
              "unread": how_many(db().collection("ig_items").where("owner", "==", uid).where("status", "==", "unread"))}
    return jsonify(configured=configured() or bool(FERNET and c.get("manual")) or bool(c.get("secret")), ai=bool(CLAUDE), connected=bool(c.get("tok")),
                   igUser=c.get("igUser", ""), pages=c.get("pages", []), artists=c.get("artists") or {}, counts=counts, exp=c.get("exp", 0), manual=bool(c.get("manual") or c.get("secret")),
                   secret=bool(c.get("secret")),
                   tokenOk=bool(FERNET))


@app.post("/ig/connect")
def connect():
    uid = cid(member())
    if not configured():
        return jsonify(error="Instagram bağlantısı henüz hazırlanıyor."), 503
    q = urllib.parse.urlencode({"client_id": APP_ID, "redirect_uri": SELF_URL + "/ig/callback", "state": sign_state(uid),
                                "scope": SCOPES, "response_type": "code"})
    return jsonify(url="https://www.facebook.com/v23.0/dialog/oauth?" + q)


@app.get("/ig/callback")
def callback():
    uid = read_state(request.args.get("state", ""))
    back = lambda r: redirect(f"{SITE}/?ig={r}#hesap", 302)
    if not uid or not configured() or request.args.get("error") or not request.args.get("code"):
        return back("iptal" if request.args.get("error") else "hata")
    try:
        short = graph("/oauth/access_token", client_id=APP_ID, client_secret=APP_SECRET,
                      redirect_uri=SELF_URL + "/ig/callback", code=request.args["code"])["access_token"]
        long = graph("/oauth/access_token", grant_type="fb_exchange_token", client_id=APP_ID,
                     client_secret=APP_SECRET, fb_exchange_token=short)
        t = long["access_token"]
        pages = graph("/me/accounts", fields="name,instagram_business_account{id,username}", access_token=t).get("data", [])
        ig = next((p["instagram_business_account"] for p in pages if p.get("instagram_business_account")), None)
        if not ig:
            return back("profesyonel-yok")
        old = conn(uid) or {}
        db().collection("ig_conn").document(uid).set({
            "tok": FERNET.encrypt(t.encode()).decode(), "igId": ig["id"], "igUser": ig.get("username", ""),
            "pages": old.get("pages", []), "artists": old.get("artists") or {}, "at": int(time.time()), "exp": int(time.time()) + int(long.get("expires_in", 5184000))})
        return back("bagli")
    except Exception:
        return back("hata")


@app.post("/ig/token")
def set_token():
    """Admins: connect with a Meta access token they already have (Graph API Explorer or the app's own dashboard).
    The token goes straight to this service, is checked against Meta, turned into a long-lived one when the app's
    keys allow it, and stored encrypted like a token from the login screen; it is never sent back to the browser."""
    uid = cid(member("admin"))
    if not FERNET:
        return jsonify(error="Şifreleme anahtarı (TOKEN_KEY) ayarlı değil."), 503
    t = str((request.get_json(silent=True) or {}).get("token", "")).strip()
    if not re.match(r"^[A-Za-z0-9_|.-]{20,600}$", t):
        return jsonify(error="Bu bir Meta erişim anahtarına benzemiyor."), 400
    exp = int(time.time()) + 3600
    if APP_ID and APP_SECRET:
        try:
            long = graph("/oauth/access_token", grant_type="fb_exchange_token", client_id=APP_ID,
                         client_secret=APP_SECRET, fb_exchange_token=t)
            t, exp = long["access_token"], int(time.time()) + int(long.get("expires_in", 5184000))
        except RuntimeError:
            pass   # a token of another app, or already long-lived: kept as it is
    try:
        ig = find_ig(t)
    except RuntimeError as e:
        return jsonify(error="Meta bu anahtarı kabul etmedi: " + str(e)), 400
    try:   # the real expiry, as Meta reports it (0 = never expires, as a Page token made from a long-lived one)
        info = graph("/debug_token", input_token=t, access_token=t).get("data", {})
        at = int(info.get("data_access_expires_at") or 0) if not info.get("expires_at") else int(info["expires_at"])
        exp = at or int(time.time()) + 3650 * 86400
    except (RuntimeError, ValueError):
        pass
    if not ig:
        return jsonify(error="Bu anahtarla bir Facebook sayfasına bağlı Instagram profesyonel hesabı bulunamadı. "
                             "Anahtarda instagram_basic, pages_show_list ve business_management izinleri olmalı."), 400
    old = conn(uid) or {}
    db().collection("ig_conn").document(uid).set({
        "tok": FERNET.encrypt(t.encode()).decode(), "igId": ig["id"], "igUser": ig.get("username", ""),
        "pages": old.get("pages", []), "artists": old.get("artists") or {}, "at": int(time.time()), "exp": exp, "manual": True})
    return jsonify(ok=True, igUser=ig.get("username", ""), days=max(0, (exp - int(time.time())) // 86400))


@app.post("/ig/disconnect")
def disconnect():
    uid = cid(member())
    c = conn(uid)
    if c and c.get("secret"):   # the Secret Manager token is changed in Secret Manager, not here
        return jsonify(error="Bu anahtar sunucuda saklı; değiştirmek için Secret Manager’daki meta-token kullanılır."), 400
    if c and c.get("tok"):
        try:   # also withdraw the app's permissions on Meta's side
            requests.delete(GRAPH + "/me/permissions", params={"access_token": tok(c)}, timeout=20)
        except Exception:
            pass
        db().collection("ig_conn").document(uid).set({"pages": c.get("pages", []), "artists": c.get("artists") or {}})
    return jsonify(ok=True)


# ---------- the pages a member follows ----------
NAME = re.compile(r"^[A-Za-z0-9._]{1,30}$")


@app.post("/ig/pages")
def pages():
    uid = cid(member())
    d = request.get_json(silent=True) or {}
    ref = db().collection("ig_conn").document(uid)
    cur = (conn(uid) or {}).get("pages", [])
    limit = 500 if uid == SITE_CONN else 50
    if isinstance(d.get("usernames"), list):   # many at once, chosen from the 16/22 account's follow list
        names = [str(n).strip().lstrip("@").lower() for n in d["usernames"][:limit]]
        names = [n for n in names if NAME.match(n)]
        cur = [p for p in cur if p not in names] if d.get("remove") else (cur + [n for n in dict.fromkeys(names) if n not in cur])[:limit]
        ref.set({"pages": cur}, merge=True)
        return jsonify(pages=cur)
    name = str(d.get("username", "")).strip().lstrip("@").lower()
    if not NAME.match(name):
        return jsonify(error="Geçerli bir Instagram kullanıcı adı yazın."), 400
    cur = [p for p in cur if p != name] if d.get("remove") else (cur + [name] if name not in cur else cur)[:limit]
    ref.set({"pages": cur}, merge=True)
    return jsonify(pages=cur)


_tally = {}   # {uid: (when, answer)}: the counts are asked again after two minutes


def note_pull(uid, name, err=""):
    """Remembers how the last "Çek" of an account went, so the list can say why an account has nothing."""
    try:
        db().collection("ig_conn").document(uid).set({"pulls": {name: {"at": int(time.time()), "err": err[:200]}}}, merge=True)
        _tally.pop(uid, None)
    except Exception as e:
        print("ig pull note:", str(e)[:200], flush=True)   # the pull itself went well


@app.get("/ig/pages/tally")
def page_tally():
    """{accounts: {username: {on, wait, unread, skip, at, err}}}: what each account has on the site, waiting and unread, and
    how its last pull went. Counted by the database (one read a thousand records), never by reading every post."""
    uid = cid(member())
    got = _tally.get(uid)
    if got and time.time() - got[0] < 120:
        return jsonify(accounts=got[1])
    c = conn(uid) or {}
    P, pulls = c.get("pages", []), c.get("pulls") or {}
    on = collections.Counter(p.get("src") for p in PUB.read().values() if p.get("by") == uid)
    wait = collections.Counter(w.get("src") for w in waiting(uid).read().values())
    q = db().collection("ig_items").where("owner", "==", uid)
    jobs = [(p, st) for p in P for st in ("unread", "skipped")]
    with cf.ThreadPoolExecutor(12) as ex:
        n = dict(zip(jobs, ex.map(lambda j: how_many(q.where("src", "==", j[0]).where("status", "==", j[1])), jobs)))
    out = {p: {"on": on[p], "wait": wait[p], "unread": n[p, "unread"], "skip": n[p, "skipped"],
               "at": (pulls.get(p) or {}).get("at", 0), "err": (pulls.get(p) or {}).get("err", "")} for p in P}
    _tally[uid] = (time.time(), out)
    return jsonify(accounts=out)


# ---------- recognising artworks ----------
SYSTEM = (
    "You sort Instagram posts for a Turkish art archive. Decide whether the picture shows an artwork itself: a painting, "
    "drawing, print, sculpture, calligraphy or fine-art photograph, shown on its own, framed, or hanging on a wall. "
    "Posts about events, people, exhibition crowds, interiors, products, books, announcements, text graphics or "
    "screenshots are not artworks. When the post shows several artworks, treat it as an artwork and describe the main one. "
    "Fill in artist, title, technique, size, year and price only from the caption or labels visible in the picture; never "
    "guess. Keep names and titles exactly as written. Write the technique (medium) out in full, in Turkish, as a sentence "
    "would: 'Tuval üzerine yağlıboya', never the shorthand 'TÜYB', never in capitals; translate an English technique. "
    "When the caption and the picture name no artist, leave artist empty: the account's own artist is filled in "
    "afterwards. Write names that are all in capitals with normal capitalisation. Use an empty string for anything not stated.")
SCHEMA = {
    "type": "object",
    "properties": {
        "is_artwork": {"type": "boolean"},
        "kind": {"type": "string", "enum": ["painting", "work_on_paper", "print", "sculpture", "photograph", "calligraphy", "other_art", "not_art"]},
        "artist": {"type": "string"}, "title": {"type": "string"}, "medium": {"type": "string"},
        "size": {"type": "string"}, "year": {"type": "string"}, "price": {"type": "string"},
        "note": {"type": "string", "description": "One short sentence on why this is or is not an artwork."},
    },
    "required": ["is_artwork", "kind", "artist", "title", "medium", "size", "year", "price", "note"],
    "additionalProperties": False,
}


def classify(image, mime, username, caption, shown=""):
    msg = CLAUDE.beta.messages.create(
        model=MODEL, max_tokens=4000,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=SYSTEM,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.standard_b64encode(image).decode()}},
            {"type": "text", "text": f"Instagram account: @{username}" + (f" ({shown})" if shown else "") + f"\nCaption:\n{caption or '(no caption)'}"},
        ]}])
    if msg.stop_reason == "refusal":
        return None
    text = next((b.text for b in msg.content if b.type == "text"), "")
    return json.loads(text) if text else None


# ---------- whose account it is ----------
WHOSE = (
    "You are given an Instagram account from the Turkish art world: its username, its profile name and its biography. "
    "Decide whether the account belongs to one artist (their own page, or a page, estate or foundation devoted only to "
    "their work). Answer one_artist false for a gallery, auction house, museum, art fair, shop, magazine, collector or "
    "anyone showing several artists' work, even when it carries a person's name (a gallerist, 'X Sanat Galerisi'). "
    "When it is one artist's, give their name as it would stand in a catalogue: first name and surname, with proper Turkish "
    "letters and normal capitals, without titles, emojis or words such as art, studio, official, resmi, atölye. Take the "
    "name from the profile name; when that does not carry it, read it out of the username (yalcingokcebag is Yalçın "
    "Gökçebağ) or the biography. If no full name can be read, leave it empty; never invent one. Separately, say "
    "auction_house true when the account is an auction house: one that sells works by auction (müzayede, mezat, "
    "açık artırma), often an antique dealer's auctions; false for a gallery, shop or anyone else.")
WHOSE_SCHEMA = {"type": "object", "properties": {"one_artist": {"type": "boolean"}, "artist": {"type": "string"},
                                                 "auction_house": {"type": "boolean"}},
                "required": ["one_artist", "artist", "auction_house"], "additionalProperties": False}


def whose(username, shown="", bio=""):
    """(the artist an account belongs to, whether it is an auction house), read from its username and profile; the
    artist is "" for a gallery, an auction house or anyone else's. None: no answer."""
    msg = CLAUDE.beta.messages.create(
        model=MODEL, max_tokens=2000,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": WHOSE_SCHEMA}},
        system=WHOSE,
        messages=[{"role": "user", "content": f"Username: @{username}\nProfile name: {shown or '(none)'}\nBiography:\n{bio or '(none)'}"}])
    text = next((b.text for b in msg.content if b.type == "text"), "") if msg.stop_reason == "end_turn" else ""
    d = json.loads(text) if text else None
    if d is None:
        return None
    return (d["artist"].strip()[:120] if d["one_artist"] else ""), bool(d["auction_house"]) and not d["one_artist"]


def houses():
    """{username: name} of the accounts that are auction houses: on Sosyal Medya they have a tab of their own."""
    snap = db().collection("ig_meta").document("houses").get()
    return (snap.to_dict() or {}).get("names", {}) if snap.exists else {}


def set_whose(uid, name, artist, by, house=False, shown=""):
    w = {"n": artist, "by": by}
    if house:
        w["h"] = True
    db().collection("ig_conn").document(uid).set({"artists": {name: w}}, merge=True)
    ref = db().collection("ig_meta").document("houses")
    if house:
        ref.set({"names": {name: " ".join(shown.split())[:120]}}, merge=True)
    elif name in houses():
        ref.set({"names": {name: firestore.DELETE_FIELD}}, merge=True)


def learn(uid, name, shown, bio):
    """The account's artist: what a person chose, else what was read from the profile (once; then remembered)."""
    known = ((conn(uid) or {}).get("artists") or {}).get(name)
    if known:
        return known["n"]
    try:
        a = whose(name, shown, bio)
    except Exception:
        return ""
    if a is None:
        return ""
    set_whose(uid, name, a[0], "auto", a[1], shown)
    return a[0]


def fill(uid, name, artist):
    """Gives the account's artist to its works that name none, and to those that had it from the account before.
    Returns how many works changed. Published works are corrected too, but never left without an artist."""
    q = (db().collection("ig_items").where("owner", "==", uid).where("src", "==", name)
         .where("status", "in", ["pending", "approved"]))
    batch, n, done = db().batch(), 0, 0
    wait, pubs = {}, {}
    for snap in q.stream():
        it = snap.to_dict()
        art, st = dict(it.get("art") or {}), it.get("status")
        own = (art.get("artist") or "").strip()
        if st not in ("pending", "approved") or (own and not art.get("acc")) or own == artist or (st == "approved" and not artist):
            continue
        art["artist"], art["acc"] = artist, bool(artist)
        batch.update(snap.reference, {"art": art})
        if st == "approved":
            ref, pub = publish(it, art, uid)
            batch.set(ref, {"art": pub["art"]}, merge=True)
            pubs[ref.id] = pub["art"]
        else:
            wait[snap.id] = art
        n, done = n + 2, done + 1
        if n >= 400:
            batch.commit()
            batch, n = db().batch(), 0
    if n:
        batch.commit()
    if wait:
        waiting(uid).change(lambda L: [L[i].update(art=a) for i, a in wait.items() if i in L])
    if pubs:
        PUB.change(lambda L: [L[i].update(art=a) for i, a in pubs.items() if i in L])
    return done


@app.post("/ig/pages/artist")
def page_artist():
    """{username, artist}: whose account it is, chosen by hand ("" = several artists). {find: [usernames]}: read it
    from the profiles of the accounts nobody has said it for yet (a few at a time)."""
    uid = cid(member())
    d = request.get_json(silent=True) or {}
    c = conn(uid) or {}
    if isinstance(d.get("find"), list):
        if not CLAUDE or not c.get("tok"):
            return jsonify(artists={}, filled=0)
        out, filled = {}, 0
        for name in [n for n in map(str, d["find"][:5]) if n in c.get("pages", []) and n not in (c.get("artists") or {})]:
            try:
                bd = graph("/" + c["igId"], fields=f"business_discovery.username({name}){{username,name,biography}}", access_token=tok(c))["business_discovery"]
            except Exception:
                continue   # not a professional account, or the key has run out: asked again another day
            a = learn(uid, name, bd.get("name", ""), bd.get("biography", ""))
            known = ((conn(uid) or {}).get("artists") or {}).get(name)
            if known:
                out[name] = known
                filled += fill(uid, name, a) if a else 0
        return jsonify(artists=out, filled=filled)
    name = str(d.get("username", "")).strip().lstrip("@").lower()
    if not NAME.match(name) or not isinstance(d.get("artist"), str):
        return jsonify(error="Geçerli bir Instagram kullanıcı adı yazın."), 400
    house = bool(d.get("house"))   # an auction house: several artists, and its own tab on Sosyal Medya
    artist = "" if house else " ".join(d["artist"].split())[:120]
    shown = ""
    if house and c.get("tok"):
        try:   # the house's name as its profile writes it ("Depo Müzayede"), for the tab
            shown = graph("/" + c["igId"], fields=f"business_discovery.username({name}){{name}}", access_token=tok(c))["business_discovery"].get("name", "")
        except Exception:
            pass
    set_whose(uid, name, artist, "me", house, shown)
    w = {"n": artist, "by": "me", **({"h": True} if house else {})}
    return jsonify(artist=w, filled=fill(uid, name, artist))


def picture(m):
    if m.get("media_type") == "IMAGE":
        return m.get("media_url")
    if m.get("media_type") == "CAROUSEL_ALBUM":
        kids = (m.get("children") or {}).get("data", [])
        return next((k.get("media_url") for k in kids if k.get("media_type") == "IMAGE"), None)
    return None   # videos are skipped


READERS = 8   # posts read side by side


@app.post("/ig/pull")
def pull():
    uid = cid(member())
    d = request.get_json(silent=True) or {}
    name = str(d.get("username", "")).strip().lstrip("@").lower()
    c = conn(uid)
    if not NAME.match(name):
        return jsonify(error="Geçerli bir Instagram kullanıcı adı yazın."), 400
    if not c or not c.get("tok"):
        return jsonify(error="Önce Instagram hesabınızı bağlayın."), 400
    hand = bool(d.get("hand"))   # only fetched: the posts are read by a person or in a Claude chat (/ig/unread, /ig/read)
    if not CLAUDE and not hand:
        return jsonify(error="Eser tanıma henüz hazırlanıyor."), 503
    day = lambda v: v if re.match(r"^\d{4}-\d{2}-\d{2}$", str(v or "")) else ""
    since, until = day(d.get("since")), day(d.get("until"))   # optional date range, YYYY-MM-DD, both days included
    ranged = bool(since or until)
    after = str(d.get("after") or "")[:400]
    if after and not re.match(r"^[A-Za-z0-9_=-]+$", after):
        after = ""
    items = db().collection("ig_items")
    checked = art = skipped = seen = failed = held = 0
    stopped = ""   # Meta stopped answering halfway: said, not passed over in silence
    started = time.time()
    more, resume, account, done, artist = False, "", name, False, None
    while not done:
        page = f".after({after})" if after else ""
        fields = (f"business_discovery.username({name}){{username,name,biography,media{page}.limit({50 if ranged else PULL_LIMIT})"
                  "{id,caption,media_type,media_url,permalink,timestamp,children{media_type,media_url}}}")
        try:
            bd = graph("/" + c["igId"], fields=fields, access_token=tok(c))["business_discovery"]
        except RuntimeError as e:
            msg = str(e)
            if "Invalid user id" in msg or "cannot be found" in msg:
                msg = "Bu hesap bulunamadı ya da profesyonel (işletme/içerik üreticisi) hesap değil."
            elif "expired" in msg or "Session has" in msg or "OAuthException" in msg:
                msg = "Meta erişim anahtarının süresi dolmuş; Yönetim → Instagram’dan yeni anahtar girin."
            if checked or seen:
                stopped, resume = msg, after   # "after" comes back with it: the next try goes on from here, not from the top
                break
            note_pull(uid, name, msg)
            return jsonify(error=msg), 400
        account = bd.get("username", name)
        if artist is None and hand:
            artist = ((c.get("artists") or {}).get(name) or {}).get("n", "")
        elif artist is None:
            artist = learn(uid, name, bd.get("name", ""), bd.get("biography", ""))
            if artist and name not in (c.get("artists") or {}):   # just learned: its earlier works get the name too
                fill(uid, name, artist)
        media = bd.get("media") or {}
        nxt = ((media.get("paging") or {}).get("cursors") or {}).get("after", "")
        todo = []
        for m in media.get("data", []):
            t = (m.get("timestamp") or "")[:10]
            if until and t > until:
                continue
            if since and t and t < since:
                done = True
                break
            todo.append(m)
        ref = {m["id"]: items.document(f"{uid}_{m['id']}") for m in todo}
        have = {s.id for s in db().get_all(list(ref.values()), field_paths=["status"])
                if s.exists and (hand or s.to_dict().get("status") != "unread")} if ref else set()
        new = [m for m in todo if ref[m["id"]].id not in have]
        before, seen = seen, seen + len(todo) - len(new)
        with cf.ThreadPoolExecutor(READERS) as ex:   # several posts at once: an account can have hundreds
            for a in range(0, len(new), READERS):
                if time.time() - started > 200:
                    more, resume, done = True, after, True   # this page again next time; finished posts are skipped
                    seen = before   # and it is counted then
                    break
                if stopped:
                    done = True
                    break
                part = new[a:a + READERS]
                kept = {}
                try:
                    got = list(ex.map(lambda m: _hold(m, ref[m["id"]], uid, name) if hand else
                                      _one(m, ref[m["id"]], uid, name, bd.get("name", ""), artist, kept), part))
                finally:
                    if kept:
                        waiting(uid).change(lambda L: L.update(kept))
                if "credit" in got:   # the AI credit is used up: this post and the rest are only fetched, to be read by hand
                    hand = True
                    again = [m for m, g in zip(part, got) if g == "credit"]
                    got = [g for g in got if g != "credit"] + list(ex.map(lambda m: _hold(m, ref[m["id"]], uid, name), again))
                seen += len(got)
                checked += len(got)
                art += got.count("art")
                held += got.count("held")
                skipped += got.count("skip")
                failed += got.count("")
        if done or not ranged or not nxt or not media.get("data"):
            break
        after = nxt
        if time.time() - started > 200:
            more, resume, done = True, after, True
    note_pull(uid, name, stopped)
    return jsonify(shown=bd.get("name", ""), bio=bd.get("biography", ""), checked=checked, artworks=art, skipped=skipped, seen=seen, account=account, artist=artist or "", failed=failed, held=held, stopped=stopped, more=more, after=resume)


KINDS = {"image/png": "png", "image/webp": "webp", "image/gif": "gif", "image/jpeg": "jpg"}


def _base(m, uid, name):
    return {"owner": uid, "src": name, "mediaId": m["id"], "permalink": m.get("permalink", ""),
            "ts": m.get("timestamp", ""), "at": int(time.time())}


def _photo(url):
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    mime = r.headers.get("content-type", "image/jpeg").split(";")[0]
    if mime not in KINDS or len(r.content) > 8_000_000:
        raise ValueError("unsupported picture")
    return r.content, mime


def _store(m, content, mime):
    """The picture goes to the bucket, where the site's image door finds it; returns its file name."""
    img = f"{img_key('ig:' + m['id'])}.{KINDS[mime]}"
    blob = bucket().blob("i/" + img)
    blob.cache_control = "public, max-age=31536000, immutable"
    blob.upload_from_string(content, content_type=mime)
    return img


def _art(res, artist):
    """What was read from a post, as the work's details. The account's own artist stands in when the post names none."""
    art = {k: " ".join(str(res.get(k) or "").split())[:300] for k in ("kind", "artist", "title", "medium", "size", "year", "price", "note")}
    art["medium"] = full_tech(art["medium"])
    art["acc"] = bool(artist) and not art["artist"]
    if art["acc"]:
        art["artist"] = artist
    return art


def _one(m, doc, uid, name, shown="", artist="", kept=None):
    """Read one post: keep it for review when the picture is an artwork. Returns "art", "skip", "" (try again later) or
    "credit" (the AI credit is used up). What was kept is also put into `kept`, for the list of waiting works."""
    url = picture(m)
    base = _base(m, uid, name)
    if not url:
        doc.set({**base, "status": "skipped", "why": "video"})
        return "skip"
    try:
        content, mime = _photo(url)
        res = classify(content, mime, name, m.get("caption", ""), shown)
    except Exception as e:
        print("ig pull:", str(e)[:200], flush=True)
        return "credit" if "credit balance" in str(e) else ""   # tried again on the next pull
    if not res or not res.get("is_artwork"):
        doc.set({**base, "status": "skipped", "why": (res or {}).get("note", "")[:200]})
        return "skip"
    it = {**base, "status": "pending", "img": _store(m, content, mime), "art": _art(res, artist)}
    doc.set({**it, "caption": (m.get("caption") or "")[:2200]})
    if kept is not None:
        kept[doc.id] = {k: v for k, v in it.items() if k != "owner"}
    return "art"


def _hold(m, doc, uid, name):
    """Fetch one post without reading it: its picture and caption wait under "unread" until /ig/read says what it is."""
    url = picture(m)
    base = _base(m, uid, name)
    if not url:
        doc.set({**base, "status": "skipped", "why": "video"})
        return "skip"
    try:
        img = _store(m, *_photo(url))
    except Exception as e:
        print("ig pull:", str(e)[:200], flush=True)
        return ""
    doc.set({**base, "status": "unread", "img": img, "caption": (m.get("caption") or "")[:2200]})
    return "held"


@app.get("/ig/unread")
def unread():
    """The posts fetched but not read yet, at most 200 at a time, with their captions."""
    uid = cid(member())
    q = db().collection("ig_items").where("owner", "==", uid).where("status", "==", "unread")
    out = [{"id": s.id, **{k: s.to_dict().get(k, "") for k in ("src", "img", "caption", "ts")}} for s in q.limit(200).stream()]
    out.sort(key=lambda x: (x["src"], x["ts"]))
    return jsonify(items=out, total=how_many(q))


@app.post("/ig/read")
def read():
    """{reads: [{id, is_artwork, kind, artist, title, medium, size, year, price, note}]}: what the unread posts are.
    Artworks join the waiting works; the rest are remembered as skipped and their pictures removed."""
    uid = cid(member())
    reads = {str(x.get("id")): x for x in (request.get_json(silent=True) or {}).get("reads", [])[:200] if isinstance(x, dict)}
    reads = {i: x for i, x in reads.items() if re.match(r"^[A-Za-z0-9_-]+$", i)}
    if not reads:
        return jsonify(artworks=0, skipped=0)
    artists = (conn(uid) or {}).get("artists") or {}
    ix = name_index(uid)
    col, batch, kept, gone = db().collection("ig_items"), db().batch(), {}, []
    for s in db().get_all([col.document(i) for i in reads]):
        it = s.to_dict() if s.exists else {}
        if it.get("owner") != uid or it.get("status") != "unread":
            continue
        x = reads[s.id]
        if x.get("is_artwork") is True:
            art = _art(x, (artists.get(it["src"]) or {}).get("n", ""))
            art["artist"] = ix.same(art["artist"])
            batch.update(s.reference, {"status": "pending", "art": art})
            kept[s.id] = {k: v for k, v in {**it, "status": "pending", "art": art}.items() if k not in ("owner", "caption")}
        else:
            batch.update(s.reference, {"status": "skipped", "why": str(x.get("note") or "")[:200]})
            gone.append(it["img"])
    batch.commit()
    if kept:
        waiting(uid).change(lambda L: L.update(kept))
    for img in gone:
        try:
            bucket().blob("i/" + img).delete()
        except Exception:
            pass   # a picture left behind does no harm
    return jsonify(artworks=len(kept), skipped=len(gone))


@app.get("/ig/items")
def list_items():
    uid = cid(member())
    st = request.args.get("status", "pending")
    if st not in ("pending", "approved", "rejected"):
        st = "pending"
    if st == "pending":
        out = [{"id": i, **it} for i, it in waiting(uid).read().items()]
    else:
        q = db().collection("ig_items").where("owner", "==", uid).where("status", "==", st).limit(1000)
        out = [{"id": s.id, **{k: v for k, v in s.to_dict().items() if k not in ("owner", "caption")}} for s in q.stream()]
    out.sort(key=lambda x: x.get("ts", ""), reverse=True)
    return jsonify(items=out[:1000], total=len(out))


EDITABLE = ("artist", "title", "medium", "size", "year")


def publish(it, art, uid):
    """One work onto Sosyal Medya: what everyone sees of it, with the link to its post."""
    return db().collection("ig_public").document(it["mediaId"]), {
        "src": it["src"], "permalink": it["permalink"], "ts": it.get("ts", ""), "img": it["img"],
        "art": {k: art.get(k, "") for k in ("kind",) + EDITABLE}, "by": uid, "at": int(time.time())}


@app.post("/ig/items/all")
def review_all():
    """"Hepsini yayınla": every waiting work that has an artist goes onto Sosyal Medya; the others stay until one is written."""
    uid = cid(member())
    only = (request.get_json(silent=True) or {}).get("ids")   # what the person had on screen, so nothing unseen is added
    if not isinstance(only, list):
        return jsonify(error="Eser seçilmedi."), 400
    only = {str(i) for i in only[:1000]}
    added, left, now, todo = [], 0, int(time.time()), []
    ix = name_index(uid)
    for iid, it in waiting(uid).read().items():
        if iid not in only:
            continue
        art = dict(it.get("art") or {})
        art["medium"] = full_tech(art.get("medium", ""))
        if not (art.get("artist") or "").strip():
            left += 1
            continue
        art["artist"] = ix.same(art["artist"])
        todo.append((iid, art, *publish(it, art, uid)))
    pubs = {}
    try:
        for a in range(0, len(todo), 200):
            part, batch = todo[a:a + 200], db().batch()
            for iid, art, ref, pub in part:
                batch.update(db().collection("ig_items").document(iid), {"status": "approved", "art": art, "reviewed": now})
                batch.set(ref, pub)
            batch.commit()
            added += [t[0] for t in part]
            pubs.update({t[2].id: t[3] for t in part})
    finally:
        if added:
            waiting(uid).change(lambda L: [L.pop(i, None) for i in added])
            PUB.change(lambda L: L.update(pubs))
    return jsonify(added=added, left=left)


@app.post("/ig/items/<item_id>")
def review(item_id):
    uid = cid(member())
    d = request.get_json(silent=True) or {}
    ref = db().collection("ig_items").document(item_id)
    snap = ref.get()
    if not snap.exists or snap.to_dict().get("owner") != uid:
        return jsonify(error="Eser bulunamadı."), 404
    it = snap.to_dict()
    art = dict(it.get("art") or {})
    if isinstance(d.get("artist"), str) and d["artist"].strip() != (art.get("artist") or ""):
        art["acc"] = False   # written by hand: a later change of the account's artist leaves it alone
    for k in EDITABLE:
        if isinstance(d.get(k), str):
            art[k] = d[k].strip()[:300]
    action = d.get("action")
    if action == "approve" and not isinstance(d.get("artist"), str) and art.get("artist"):
        art["artist"] = name_index(uid).same(art["artist"])   # a name typed by hand here is kept as typed
    if action == "approve":
        ref.update({"status": "approved", "art": art, "reviewed": int(time.time())})
        ref2, pub = publish(it, art, uid)
        ref2.set(pub)
        waiting(uid).change(lambda L: L.pop(item_id, None))
        PUB.change(lambda L: L.update({it["mediaId"]: pub}))
    elif action == "reject":
        ref.update({"status": "rejected", "reviewed": int(time.time())})
        db().collection("ig_public").document(it["mediaId"]).delete()
        waiting(uid).change(lambda L: L.pop(item_id, None))
        if it.get("status") == "approved":
            PUB.change(lambda L: L.pop(it["mediaId"], None))
    else:
        ref.update({"art": art})
        waiting(uid).change(lambda L: L[item_id].update(art=art) if item_id in L else None)
    return jsonify(ok=True)


_PUB_OUT = [None, b"", ""]   # (version of the public list, auction houses), the answer compressed, its tag


def public_out():
    """(compressed answer, tag) of the public list, put together again only when the list or the auction houses change."""
    h = houses()
    names_ = json.dumps(h, sort_keys=True)
    key, raw, tag = _PUB_OUT[:]
    if key and key == (PUB.version(), names_):
        return raw, tag
    gen, data = PUB.read_v()
    out = [{"id": i, **p} for i, p in data.items()]
    for o in out:
        o.pop("by", None)
        if o.get("art"):
            o["art"]["medium"] = full_tech(o["art"].get("medium", ""))
    out.sort(key=lambda x: x.get("ts", ""), reverse=True)
    raw = gzip.compress(json.dumps({"items": out, "houses": h}, ensure_ascii=False, separators=(",", ":")).encode(), 6, mtime=0)
    tag = hashlib.sha256(raw).hexdigest()[:20]
    if gen:
        _PUB_OUT[:] = [(gen, names_), raw, tag]
    return raw, tag


@app.get("/ig/public")
def public():
    """Approved artworks, for Sosyal Medya. Open to everyone: only what members chose to publish, with the source link.
    Sent compressed (the list is over 10 MB otherwise); a browser that already has this version gets only "304 unchanged"."""
    raw, tag = public_out()
    if request.if_none_match.contains_weak(tag):
        resp = app.response_class(status=304)
    elif request.accept_encodings["gzip"]:
        resp = app.response_class(raw, mimetype="application/json", headers={"Content-Encoding": "gzip"})
    else:
        resp = app.response_class(gzip.decompress(raw), mimetype="application/json")
    resp.set_etag(tag, weak=True)
    resp.headers["Cache-Control"] = "no-cache"   # may be kept, but asked about every time: a change shows at once
    resp.vary.add("Accept-Encoding")
    resp.vary.add("Origin")
    return resp


@app.post("/ig/public/<media_id>")
def public_edit(media_id):
    """The ⋯ menu on a published post: correct its details, or {"action": "delete"} to take it off the site. Admins may
    change every post, an invited member only their own. A deleted post stays marked as looked at, so the next pull does
    not bring it back."""
    uid = cid(member())
    ref = db().collection("ig_public").document(media_id) if re.fullmatch(r"[0-9_]{3,60}", media_id) else None
    snap = ref.get() if ref else None
    d = snap.to_dict() if snap and snap.exists else None
    if not d or not (request.environ.get("member_admin") or d.get("by") == uid):
        return jsonify(error="Eser bulunamadı."), 404
    b = request.get_json(silent=True) or {}
    item = db().collection("ig_items").document(f"{d.get('by')}_{media_id}")
    kept = item.get().exists
    now = int(time.time())
    if b.get("action") == "delete":
        if kept:
            item.update({"status": "rejected", "reviewed": now})
        ref.delete()
        PUB.change(lambda L: L.pop(media_id, None))
        return jsonify(ok=True)
    art = dict(d.get("art") or {})
    for k in EDITABLE:
        if isinstance(b.get(k), str):
            art[k] = b[k].strip()[:300]
    art["medium"] = full_tech(art.get("medium", ""))
    if not art.get("artist"):
        return jsonify(error="Sanatçı adı boş olamaz."), 400
    ref.update({"art": art})
    if kept:
        item.update({"art": art, "reviewed": now})
    PUB.change(lambda L: L[media_id].update(art=art) if media_id in L else None)
    return jsonify(ok=True, art=art)


# ---------- a story on the 16/22 account (admins, Satış: the story button on a work) ----------
IMG_DOOR = os.environ.get("IMG_DOOR", "https://img-1622-936085250839.europe-west3.run.app")


def gpost(path, **data):
    r = requests.post(GRAPH + path, data=data, timeout=60)
    d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or "error" in d:
        e = d.get("error") or {}
        if e.get("code") in (10, 200) or "permission" in str(e.get("message", "")).lower():
            raise RuntimeError("16/22 hesabının anahtarında Instagram’a paylaşım izni yok. Meta uygulamasına "
                               "instagram_content_publish izni eklenip anahtar yeniden alınmalı.")
        if e.get("code") == 9 or e.get("error_subcode") == 2207042:
            raise RuntimeError("Instagram’ın 24 saatlik paylaşım sınırına ulaşıldı. Yarın yeniden deneyin.")
        raise RuntimeError(e.get("error_user_msg") or e.get("message") or f"Instagram yanıt vermedi ({r.status_code}).")
    return d


@app.post("/ig/story")
def story():
    """body: the story picture (JPEG, 1080×1920, drawn by the page). Kept for older clients; the Satış button now
    uses POST /ig/listing/<id>/share (feed post + story). Instagram does not let an app add a link sticker."""
    member("admin")
    c = conn(SITE_CONN) or {}
    if not c.get("tok") or not c.get("igId"):
        return jsonify(error="16/22’nin Instagram hesabı bağlı değil (Yönetim → Instagram)."), 400
    data = request.get_data(cache=False)
    if not data or len(data) > 8 * 1024 * 1024:
        return jsonify(error="Görsel en fazla 8 MB olabilir."), 400
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return jsonify(error="Görsel okunamadı."), 400
    if not 0.5 <= im.width / im.height <= 0.6:
        return jsonify(error="Story görseli dikey (9:16) olmalı."), 400
    out = io.BytesIO()
    im.save(out, "JPEG", quality=92)   # saved again: no camera details go to Instagram
    try:
        import ig_muzayede as igm
        done_id = igm.publish_story_jpeg(out.getvalue())
    except RuntimeError as e:
        return jsonify(error=str(e)), 502
    return jsonify(ok=True, id=done_id, igUser=c.get("igUser", ""))


def _picture(b64, ratio):
    """A picture the page drew, as a clean JPEG (saved again: no camera details go to Instagram). None when none was sent."""
    if not b64:
        return None
    from PIL import Image
    try:
        raw = base64.b64decode(str(b64).split(",")[-1])
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError
        im = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        raise ValueError("Görsel okunamadı.")
    if abs(im.width / im.height - ratio) > 0.02 or im.width > 2160:
        raise ValueError("Görselin ölçüsü Instagram’a uygun değil.")
    out = io.BytesIO()
    im.save(out, "JPEG", quality=92)
    return out.getvalue()


@app.get("/ig/listing/<lid>/share")
def listing_share_state(lid):
    member("admin")
    import ig_muzayede as igm
    r = igm.share_state(lid) if re.fullmatch(r"[0-9a-f]{16}", lid or "") else None
    return jsonify(r) if r else (jsonify(error="Eser bulunamadı."), 404)


@app.post("/ig/listing/<lid>/share")
def listing_share(lid):
    """Satış “Gönderi yükle”: publish a feed post only (carousel or single image) on @1622art.tr. No story.
    JSON: {kind, price, link, lot?}. story_b64 is accepted from older clients but ignored.
    A second press returns the existing feed permalink (no re-publish)."""
    member("admin")
    if not re.fullmatch(r"[0-9a-f]{16}", lid or ""):
        return jsonify(error="Eser bulunamadı."), 404
    d = request.get_json(silent=True) or {}
    kind = d.get("kind") or "sale"
    link = (d.get("link") or "").strip()
    if link and not re.match(r"^https://1622art\.com(/|#)", link):
        return jsonify(error="Bağlantı 1622art.com olmalı."), 400
    lot = d.get("lot") if isinstance(d.get("lot"), dict) else None
    if lot:
        try:
            lot = {"no": str(lot.get("no") or ""), "start_price": int(lot["start_price"]), "ends": int(lot["ends"])}
        except (KeyError, TypeError, ValueError):
            lot = None
    import ig_muzayede as igm
    if d.get("check") is True:   # Instagram prepares the post, nothing is published
        try:
            r = igm.check_post(lid)
        except RuntimeError as e:
            return jsonify(error=str(e)), 502
        return (jsonify(error=r["error"]), r["code"]) if r.get("error") else jsonify(r)
    if "to" in d:   # the sheet: a post, a story or both, with the pictures drawn in the page
        to = [w for w in igm.PLACES if w in (d["to"] if isinstance(d["to"], list) else [])]
        if not to:
            return jsonify(error="Gönderi ya da story seçin."), 400
        try:
            cover, pic = _picture(d.get("post"), 0.8), _picture(d.get("story"), 0.5625)
        except ValueError as e:
            return jsonify(error=str(e)), 400
        r = igm.share(lid, to=to, link=link, cover=cover, story=pic, dark=bool(d.get("dark")), lot=lot,
                      again=d.get("again") is True)
        return (jsonify(error=r["error"]), r.get("code") or 502) if r.get("error") else jsonify(r)
    try:
        r = igm.share_listing(lid, kind=kind, show_price=bool(d.get("price")), link=link, story_jpeg=None, lot=lot)
    except RuntimeError as e:
        return jsonify(error=str(e)), 502
    if r.get("error"):
        return jsonify(error=r["error"]), r.get("code") or 502
    return jsonify(r)


@app.post("/ig/carousel/<lid>")
def lot_carousel(lid):
    """Puts a lot on the 16/22 account as one carousel (manual fallback from l/?yonetim). Body may be a cover JPEG.
    Prefer automatic publish on lot open (ig_muzayede); this endpoint remains for retries and the admin button."""
    member("admin")
    if not re.fullmatch(r"[0-9a-f]{6}", lid):
        return jsonify(error="Lot bulunamadı."), 404
    import ig_muzayede as igm
    try:
        r = igm.step_carousel(lid, cover=request.get_data(cache=False) or b"")
    except RuntimeError as e:
        return jsonify(error=str(e)), 502
    if r.get("error"):
        return jsonify(error=r["error"]), r.get("code") or 502
    return jsonify(r)


import books  # catalogue PDFs uploaded by admins
import auth_mail
auth_mail.register(app, member, db)

books.register(app, member, db, bucket)

import ai_image  # Görselle ara → "Yapay zekâyla tanı"
ai_image.register(app, member, db, CLAUDE, bucket)

import collection  # Koleksiyonum: each person's own works, photos and documents, and their catalogue PDF
collection.register(app, member, db, bucket)

import market  # Satış: works for sale by approved sellers, buy now or make an offer
market.register(app, member, db, bucket)

import ig_muzayede  # Müzayede → @1622art.tr: auto carousel/story on open, comment+story on pey
ig_muzayede.register(
    app, db=db, bucket=bucket, site_conn=lambda: conn(SITE_CONN), graph=graph, gpost=gpost, tok=tok,
    img_door=IMG_DOOR, self_url=SELF_URL or secret("SELF_URL"),
    auto_key=secret("STATE_KEY") or secret("TOKEN_KEY") or "local-dev-auto")

import auction  # Müzayede: lots the site puts up for bidding, reached from Instagram (l/index.html)
auction.register(app, member, db, bucket, hooks={
    "on_lot_open": ig_muzayede.on_lot_open, "on_pey": ig_muzayede.on_pey, "on_sold": ig_muzayede.on_sold,
    "on_last_day": ig_muzayede.on_last_day})
market.set_hooks(video=ig_muzayede.on_video, settle=auction.settle_lots, open_lot=auction.open_from_listing, lots=auction.lot_list, sync_lot=auction.sync_from_listing,
                 cancel_lots=auction.cancel_lots)


@app.get("/")
def health():
    return jsonify(ok=True, configured=configured(), ai=bool(CLAUDE))
