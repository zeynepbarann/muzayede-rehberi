#!/usr/bin/env python3
"""Give or take the Instagram feature from a signed-in member of 1622art.com.

    python auth/roles.py add someone@example.com      # may connect Instagram and pull artworks
    python auth/roles.py remove someone@example.com
    python auth/roles.py list                         # everyone who has it

The person must have signed in on the site at least once. The permission is a "custom claim" on their Firebase account
(project art1622-web); the site and the Instagram service both read it. It takes effect the next time they open
Hesabım (the page refreshes their sign-in). Uses your gcloud sign-in; no key file.
"""
import json, os, subprocess, sys, urllib.request

PROJECT = "art1622-web"
CLAIM = "ig"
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


def set_claim(email, on):
    u = find(email)
    attrs = json.loads(u.get("customAttributes") or "{}")
    if on:
        attrs[CLAIM] = True
    else:
        attrs.pop(CLAIM, None)
    call("/accounts:update", {"localId": u["localId"], "customAttributes": json.dumps(attrs)})
    print(("Added" if on else "Removed"), "Instagram access", "for" if on else "from", email)


def list_all():
    found, page = [], None
    while True:
        body = {"returnUserInfo": True, "limit": 500}
        if page:
            body["offset"] = page
        d = call("/accounts:query", body)
        for u in d.get("userInfo") or []:
            if json.loads(u.get("customAttributes") or "{}").get(CLAIM):
                found.append(u.get("email") or u["localId"])
        if len(d.get("userInfo") or []) < 500:
            break
        page = (page or 0) + 500
    print("\n".join(found) if found else "Nobody has Instagram access yet.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("add", "remove"):
        set_claim(sys.argv[2].strip().lower(), sys.argv[1] == "add")
    elif len(sys.argv) == 2 and sys.argv[1] == "list":
        list_all()
    else:
        sys.exit(__doc__)
