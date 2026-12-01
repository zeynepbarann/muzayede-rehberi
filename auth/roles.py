#!/usr/bin/env python3
"""Give or take permissions from a signed-in member of 1622art.com.

    python auth/roles.py add someone@example.com          # Instagram: connect Instagram and pull artworks
    python auth/roles.py add someone@example.com admin    # admin: upload catalogue PDFs and publish them
    python auth/roles.py remove someone@example.com [admin]
    python auth/roles.py list [admin]                     # everyone who has the role

Roles: ig (the default) and admin. The person must have signed in on the site at least once. A role is a "custom claim"
on their Firebase account (project art1622-web); the site and the ig-1622 service both read it. It takes effect the next
time they open Hesabım (the page refreshes their sign-in). Uses your gcloud sign-in; no key file.
"""
import json, os, subprocess, sys, urllib.request

PROJECT = "art1622-web"
ROLES = {"ig": "Instagram access", "admin": "admin access (catalogue uploads)"}
API = f"https://identitytoolkit.googleapis.com/v1/projects/{PROJECT}"


def token():
    g = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd")
    return subprocess.run([g if os.path.exists(g) else "gcloud", "auth", "print-access-token"], capture_output=True, text=True, check=True).stdout.strip()


def call(path, body):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + token(), "x-goog-user-project": PROJECT, "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))


def find(email):
    users = call("/accounts:lookup", {"email": [email]}).get("users") or []
    if not users:
        sys.exit(f"No account for {email}. They need to sign in on 1622art.com once first.")
    return users[0]


def set_claim(email, on, role="ig"):
    u = find(email)
    attrs = json.loads(u.get("customAttributes") or "{}")
    if on:
        attrs[role] = True
    else:
        attrs.pop(role, None)
    call("/accounts:update", {"localId": u["localId"], "customAttributes": json.dumps(attrs)})
    print(("Added" if on else "Removed"), ROLES[role], "for" if on else "from", email)


def list_all(role="ig"):
    found, offset = [], 0
    while True:
        d = call("/accounts:query", {"returnUserInfo": True, "limit": 500, "offset": offset})
        users = d.get("userInfo") or []
        found += [u.get("email") or u["localId"] for u in users if json.loads(u.get("customAttributes") or "{}").get(role)]
        if len(users) < 500:
            break
        offset += 500
    print("\n".join(found) if found else f"Nobody has {ROLES[role]} yet.")


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) in (2, 3) and a[0] in ("add", "remove") and "@" in a[1] and (len(a) == 2 or a[2] in ROLES):
        set_claim(a[1].strip().lower(), a[0] == "add", a[2] if len(a) == 3 else "ig")
    elif len(a) in (1, 2) and a[0] == "list" and (len(a) == 1 or a[1] in ROLES):
        list_all(a[1] if len(a) == 2 else "ig")
    else:
        sys.exit(__doc__)
