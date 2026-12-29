#!/usr/bin/env python3
"""Open or close new membership on 1622art.com (Firebase project art1622-web).

    python auth/signup.py            # is sign-up open?
    python auth/signup.py on         # anyone can make an account (email + password, or Google)
    python auth/signup.py off        # only existing members can sign in

This is the switch in the Firebase console under Authentication → Settings → User actions → "Enable create (sign-up)".
New members are not admins: the site shows them Satış and their account only, until `python auth/roles.py add
<email> admin`. Uses your gcloud sign-in, like roles.py; no key file.
"""
import json, sys, urllib.request

from roles import PROJECT, token

CONFIG = f"https://identitytoolkit.googleapis.com/admin/v2/projects/{PROJECT}/config"


def call(method, url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Authorization": "Bearer " + token(), "x-goog-user-project": PROJECT,
                                          "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))


def main():
    want = (sys.argv[1:] or ["status"])[0]
    if want in ("on", "off"):
        call("PATCH", CONFIG + "?updateMask=client.permissions.disabledUserSignup",
             {"client": {"permissions": {"disabledUserSignup": want == "off"}}})
    elif want != "status":
        sys.exit(__doc__)
    closed = ((call("GET", CONFIG).get("client") or {}).get("permissions") or {}).get("disabledUserSignup", False)
    print("Sign-up is " + ("CLOSED: only existing members can sign in." if closed else "OPEN: anyone can make an account."))


if __name__ == "__main__":
    main()
