"""Branded membership e-mails sent by this service (not by Firebase's templates).

Firebase Auth templates cannot be overwritten (EMAIL_TEMPLATE_UPDATE_NOT_ALLOWED).

Password signup: POST /auth/verify-email mints a VERIFY_EMAIL oob link (returnOobLink) and sends
mailer.verify_email. Clicking it still uses Firebase applyActionCode on 1622art.com.

Google/Apple: the provider already marks the address verified, so Firebase emailVerified cannot
hold them. New social memberships are held with market_seen.oauth_pending instead:

  1. POST /auth/oauth-verify (isNewUser on the client) sets oauth_pending and sends the same
     branded verification look with a service-signed confirm link (not the old welcome mail).
  2. GET /auth/status reports pending for the gate UI (Firestore oauth_pending only).
  3. POST /auth/confirm with the code clears oauth_pending and sets oauth_confirmed.

Existing social members are left alone. oauth_pending is set for new accounts (or resent when
already pending). Older market_seen rows (welcome_sent, oauth_confirmed, or first/unconfirmed
older than a short grace window) count as existing even without welcome_sent. A concurrent
/market/hello during signup is not enough to skip the hold.

Hold state is read from Firestore on every check (no process-local cache): Cloud Run may run
more than one instance, so a confirm on one instance must open the account on every instance.

Requires Identity Toolkit Admin on art1622-web for password oob links, STATE_KEY (or test
fallback) for OAuth confirm codes, and SMTP on the service.
"""
import base64, hashlib, hmac, json, os, time, urllib.error, urllib.request

import google.auth
from flask import jsonify, request
from google.auth.transport import requests as greq

import mailer

FIREBASE_PROJECT = "art1622-web"
SITE = "https://1622art.com"
IT_URL = f"https://identitytoolkit.googleapis.com/v1/projects/{FIREBASE_PROJECT}/accounts:sendOobCode"
OAUTH = ("google.com", "apple.com")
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


def _confirm_key():
    k = (os.environ.get("STATE_KEY") or "").strip()
    return (k if k and k != "unset" else "local-test-confirm-key").encode()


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


def sign_confirm(uid, email, hours=48):
    body = base64.urlsafe_b64encode(json.dumps({
        "u": uid, "em": email, "e": int(time.time()) + hours * 3600, "k": "mc",
    }).encode()).decode().rstrip("=")
    mac = base64.urlsafe_b64encode(hmac.new(_confirm_key(), body.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return body + "." + mac


def read_confirm(code):
    try:
        body, mac = (code or "").split(".", 1)
        good = base64.urlsafe_b64encode(hmac.new(_confirm_key(), body.encode(), hashlib.sha256).digest()).decode().rstrip("=")
        if not hmac.compare_digest(mac, good):
            return None
        d = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if d.get("k") != "mc" or d.get("e", 0) <= time.time() or not d.get("u") or not d.get("em"):
            return None
        return d
    except Exception:
        return None


def _seen():
    if _db is None:
        from google.cloud import firestore
        return firestore.Client(project=FIREBASE_PROJECT).collection("market_seen")
    return _db().collection("market_seen")


def is_held(uid):
    """Whether this Google/Apple membership is still waiting for the branded confirm link.

    Always reads Firestore. Do not cache in process memory: ig-1622 can run several Cloud Run
    instances, and a confirm handled by one must open the account on the others.
    """
    if not uid:
        return False
    row = _seen().document(uid).get().to_dict() or {}
    return row.get("oauth_pending") is True


# Hello can race ahead of /auth/oauth-verify and write first/unconfirmed during signup.
# Markers newer than this are not enough to treat the account as already open.
_EXISTING_GRACE = 300


def existing_oauth_member(row, now=None):
    """True for a Google/Apple account that already existed before this hold flow.

    Includes people who got a welcome outside /auth/welcome (no welcome_sent) but already
    have an older market_seen row (Zeynep: email/first/last/unconfirmed:false). A brand-new
    empty doc is not existing. A hello/met row written only seconds ago (signup race) is also
    not existing, so /auth/oauth-verify can still set oauth_pending and send the mail.
    """
    if not row:
        return False
    if row.get("oauth_pending") is True:
        return False   # currently held — may resend, not "already open"
    if row.get("oauth_confirmed") or row.get("welcome_sent"):
        return True
    now = time.time() if now is None else now
    first, last = row.get("first"), row.get("last")
    # Open-member marker from met/hello: only counts once older than the signup race window.
    # Fresh first/last from a concurrent hello must not skip the hold.
    if row.get("unconfirmed") is False:
        if isinstance(first, (int, float)):
            return first <= now - _EXISTING_GRACE
        # Legacy open rows sometimes lack first; those are existing, not a fresh signup hello
        # (signup hello always passes ?since=creationTime and writes first).
        return True
    if isinstance(first, (int, float)) and first <= now - _EXISTING_GRACE:
        return True
    if isinstance(last, (int, float)) and last <= now - _EXISTING_GRACE and row.get("email"):
        return True
    return False


def register(app, member, db=None):
    global _db
    if db is not None:
        _db = db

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

    @app.get("/auth/status")
    def auth_status():
        """Whether the signed-in Google/Apple membership is still held for branded confirmation."""
        uid = member(None, unconfirmed=True)
        provider = request.environ.get("member_provider") or ""
        if provider not in OAUTH:
            return jsonify(pending=False)
        return jsonify(pending=is_held(uid))

    def _send_oauth_confirm(uid, email, provider, row, ref):
        if not mailer.ready():
            raise AuthMailError("Doğrulama e-postası şu an gönderilemiyor.")
        now = time.time()
        last = _LAST.get(("oauth", email.lower()), 0)
        if now - last < _COOLDOWN and row.get("oauth_pending"):
            raise AuthMailError("Çok sık denendi. Birkaç dakika sonra yeniden deneyin.")
        # Write the hold before sending mail so every Cloud Run instance (and a concurrent
        # hello/met) sees oauth_pending immediately; leave it set if mail fails so resend works.
        ref.set({
            "oauth_pending": True,
            "email": email,
            "last": int(now),
            "provider": provider,
        }, merge=True)
        code = sign_confirm(uid, email)
        d = request.get_json(silent=True) or {}
        base = continue_url(d.get("continueUrl") or d.get("url") or (SITE + "/"))
        sep = "&" if "?" in base else "?"
        link = f"{base}{sep}mode=confirmMember&code={code}"
        if not mailer.verify_email(email, link):
            raise AuthMailError("Doğrulama e-postası gönderilemedi.")
        _LAST[("oauth", email.lower())] = now
        return jsonify(ok=True, sent=True, pending=True)

    @app.post("/auth/oauth-verify")
    def auth_oauth_verify():
        """Hold a new Google/Apple membership and send the branded verification email with a confirm link.

        Resend is allowed only when oauth_pending is already set. Existing members (prior market_seen
        markers, welcome_sent, or oauth_confirmed) are never locked or emailed by this path.
        """
        uid = member(None, unconfirmed=True)
        email = (request.environ.get("member_email") or "").strip()
        provider = request.environ.get("member_provider") or ""
        if provider not in OAUTH:
            return jsonify(ok=True, sent=False, pending=False, skipped="not_oauth")
        if not email:
            raise AuthMailError("Hesabınızda bir e-posta adresi yok.")
        ref = _seen().document(uid)
        row = ref.get().to_dict() or {}
        # Resend for an account already held by this flow
        if row.get("oauth_pending") is True:
            return _send_oauth_confirm(uid, email, provider, row, ref)
        # Existing open members — including those without welcome_sent — stay open
        if existing_oauth_member(row):
            return jsonify(ok=True, sent=False, pending=False, already=True)
        # Brand-new social membership: no prior market_seen markers
        return _send_oauth_confirm(uid, email, provider, row, ref)

    @app.post("/auth/confirm")
    def auth_confirm():
        """Open a held Google/Apple membership after the branded e-mail link is used. Code is the proof."""
        d = request.get_json(silent=True) or {}
        payload = read_confirm(d.get("code") or request.args.get("code"))
        if not payload:
            raise AuthMailError("Bu bağlantının süresi dolmuş ya da geçersiz. Yeniden giriş yapıp e-postayı isteyin.")
        uid, email = payload["u"], payload["em"]
        ref = _seen().document(uid)
        now = int(time.time())
        ref.set({
            "oauth_pending": False,
            "oauth_confirmed": now,
            "email": email,
            "last": now,
        }, merge=True)
        return jsonify(ok=True, uid=uid)

    # Back-compat: old clients that still POST /auth/welcome after isNewUser
    @app.post("/auth/welcome")
    def auth_welcome():
        return auth_oauth_verify()
