"""Branded Firebase action e-mails sent by this service (not by Firebase's templates).

Firebase Auth templates on the free / CUSTOM_SMTP setup cannot be overwritten
(EMAIL_TEMPLATE_UPDATE_NOT_ALLOWED). Signup therefore asks this service to:

  1. mint a VERIFY_EMAIL oob link via Identity Toolkit Admin (returnOobLink=true — no Firebase mail),
  2. send auth/verify-email.html look-alike HTML through mailer.py / the service SMTP.

Google/Apple memberships are already e-mail-verified by the provider. For those, the site calls
POST /auth/welcome once when Firebase reports isNewUser; the service sends a branded approval/
welcome mail and records welcome_sent on market_seen so returning sign-ins never get another.

Password-reset stays on Firebase's client send for now: an unauthenticated "send me a reset"
endpoint is easy to abuse, and branding that mail is not required for signup.

Requires Cloud Run's service account to call Identity Toolkit on project art1622-web
(Firebase Authentication Admin / Identity Toolkit Admin). SMTP must already be set.
"""
import json, time, urllib.error, urllib.request

import google.auth
from flask import jsonify, request
from google.auth.transport import requests as greq

import mailer

FIREBASE_PROJECT = "art1622-web"
SITE = "https://1622art.com"
IT_URL = f"https://identitytoolkit.googleapis.com/v1/projects/{FIREBASE_PROJECT}/accounts:sendOobCode"
OAUTH = ("google.com", "apple.com")
# In-memory throttle so a stuck resend button cannot mint links every click.
_LAST = {}
_COOLDOWN = 45


class AuthMailError(Exception):
    pass


_creds = {"c": None}
_db = None


def _access_token():
    c = _creds["c"]
    if c is None:
        c, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        _creds["c"] = c
    if not c.valid:
        c.refresh(greq.Request())
    return c.token


def continue_url(raw):
    """Only https://1622art.com… (and www); anything else falls back to the site home."""
    u = (raw or "").strip() or (SITE + "/")
    if u.startswith("https://1622art.com") or u.startswith("https://www.1622art.com"):
        return u
    return SITE + "/"


def oob_link(request_type, email, cont):
    """Firebase action link without sending Firebase's own e-mail. Raises AuthMailError."""
    body = json.dumps({
        "requestType": request_type,
        "email": email,
        "continueUrl": cont,
        "returnOobLink": True,
    }).encode()
    req = urllib.request.Request(
        IT_URL, data=body, method="POST",
        headers={
            "Authorization": "Bearer " + _access_token(),
            "x-goog-user-project": FIREBASE_PROJECT,
            "Content-Type": "application/json",
        })
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf8", "replace")[:300]
        print("oob link failed:", e.code, detail, flush=True)
        if e.code == 429 or "TOO_MANY_ATTEMPTS" in detail:
            raise AuthMailError("Çok sık denendi. Birkaç dakika sonra yeniden deneyin.")
        raise AuthMailError("Doğrulama bağlantısı oluşturulamadı.")
    except Exception as e:
        print("oob link failed:", str(e)[:200], flush=True)
        raise AuthMailError("Doğrulama bağlantısı oluşturulamadı.")
    link = (d.get("oobLink") or "").strip()
    if not link:
        raise AuthMailError("Doğrulama bağlantısı oluşturulamadı.")
    return link


def register(app, member, db=None):
    global _db
    if db is not None:
        _db = db

    def seen():
        if _db is None:
            from google.cloud import firestore
            return firestore.Client(project=FIREBASE_PROJECT).collection("market_seen")
        return _db().collection("market_seen")

    @app.errorhandler(AuthMailError)
    def auth_mail_bad(e):
        return jsonify(error=str(e)), 400

    @app.post("/auth/verify-email")
    def auth_verify_email():
        """Signed-in member (e-mail may still be unconfirmed) asks for the branded verification mail."""
        member(None, unconfirmed=True)
        email = (request.environ.get("member_email") or "").strip()
        if not email:
            raise AuthMailError("Hesabınızda bir e-posta adresi yok.")
        if not request.environ.get("member_unconfirmed"):
            return jsonify(ok=True, sent=False, already=True)
        if not mailer.ready():
            raise AuthMailError("Doğrulama e-postası şu an gönderilemiyor.")
        now = time.time()
        last = _LAST.get(email.lower(), 0)
        if now - last < _COOLDOWN:
            raise AuthMailError("Çok sık denendi. Birkaç dakika sonra yeniden deneyin.")
        d = request.get_json(silent=True) or {}
        cont = continue_url(d.get("continueUrl") or d.get("url"))
        link = oob_link("VERIFY_EMAIL", email, cont)
        if not mailer.verify_email(email, link):
            raise AuthMailError("Doğrulama e-postası gönderilemedi.")
        _LAST[email.lower()] = now
        return jsonify(ok=True, sent=True)

    @app.post("/auth/welcome")
    def auth_welcome():
        """One branded approval/welcome mail for a newly created Google/Apple membership."""
        uid = member(None)
        email = (request.environ.get("member_email") or "").strip()
        provider = request.environ.get("member_provider") or ""
        if provider not in OAUTH:
            return jsonify(ok=True, sent=False, skipped="not_oauth")
        if not email:
            raise AuthMailError("Hesabınızda bir e-posta adresi yok.")
        ref = seen().document(uid)
        row = ref.get().to_dict() or {}
        if row.get("welcome_sent"):
            return jsonify(ok=True, sent=False, already=True)
        if not mailer.ready():
            raise AuthMailError("Karşılama e-postası şu an gönderilemiyor.")
        name = (request.environ.get("member_name") or "").strip()
        if not mailer.welcome_member(email, name):
            raise AuthMailError("Karşılama e-postası gönderilemedi.")
        ref.set({"welcome_sent": int(time.time()), "email": email, "last": int(time.time())}, merge=True)
        return jsonify(ok=True, sent=True)
