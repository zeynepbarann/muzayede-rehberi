#!/usr/bin/env python3
"""The sign-in settings and the emails people receive (Firebase project art1622-web).

New members: the site does NOT use Firebase sendEmailVerification (Firebase templates cannot be updated —
EMAIL_TEMPLATE_UPDATE_NOT_ALLOWED, and CUSTOM_SMTP would send the default English mail). Instead index.html /
l/index.html call POST /auth/verify-email on ig-1622; the service mints an oob link (Identity Toolkit returnOobLink)
and sends the branded HTML below through its own SMTP (mailer.verify_email). Clicking the link still lands on
1622art.com with mode=verifyEmail&oobCode=… and applyActionCode verifies the account.

Run:  python auth/emails.py
It uses your gcloud sign-in (no key file), sets email sign-in to password only (no sign-in links) and the sites allowed
to sign in, and writes the two emails to auth/verify-email.html and auth/reset-email.html (reference copies;
live signup mail is sent by igsvc, not by pasting into the Firebase console).

Logo: 16/22 Studio & Gallery as text (gold and black), never a remote image. Paper #F7F6F2. Cinzel and Montserrat with
Georgia and Helvetica/Arial fallbacks. Tagline: Türkiye'nin sanat adresi. Placeholders %LINK% / %EMAIL% are for the reference
HTML files; the service fills real values when sending.
"""
import json, os, subprocess, urllib.request

PROJECT = "art1622-web"
SITE = "https://1622art.com/"
DOMAINS = ["localhost", "art1622-web.firebaseapp.com", "art1622-web.web.app", "1622art.com", "www.1622art.com", "zeynepbarann.github.io"]
BRAND, GOLD = "#000000", "#C09A2B"
BODY = "Montserrat,Helvetica,Arial,sans-serif"
SERIF = "Cinzel,'Trajan Pro',Georgia,'Times New Roman',serif"
# The logo as text (mail apps block pictures): 16 and the slash in gold, 22 in black, STUDIO & GALLERY under it.
LOGO = f"""<table role="presentation" cellpadding="0" cellspacing="0" aria-label="16/22 Studio &amp; Gallery"><tr>
<td align="center" style="padding:0;font:600 36px/1 {SERIF};color:{BRAND};letter-spacing:0"><span style="color:{GOLD}">16/</span>22</td></tr><tr>
<td align="center" style="padding:8px 0 0;font:500 9px/1 {BODY};color:{BRAND};letter-spacing:3px">STUDIO &amp; GALLERY</td></tr></table>"""


def page(title, lead, button, note):
    """One email: site logo, heading, one black button. Inline styles only, as mail apps need."""
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<!--[if !mso]><!--><link href="https://fonts.googleapis.com/css2?family=Cinzel:wght@500;600&family=Montserrat:wght@400;500;600&display=swap" rel="stylesheet"><!--<![endif]-->
</head><body style="margin:0;padding:0;background:#F7F6F2">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F7F6F2;padding:24px 10px"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="width:100%;max-width:520px;background:#ffffff;border:1px solid #e6e2d8;border-top:3px solid #D4AF37;table-layout:fixed">
<tr><td style="padding:30px 26px 0">{LOGO}</td></tr>
<tr><td style="padding:24px 26px 0;font:500 27px/1.25 {SERIF};color:#111111">{title}</td></tr>
<tr><td style="padding:14px 26px 0;font:400 16px/1.6 {BODY};color:#4A4743">{lead}</td></tr>
<tr><td style="padding:26px 26px 0"><a href="%LINK%" style="display:inline-block;padding:16px 30px;background:#000000;color:#ffffff;text-decoration:none;font:600 15px/1 {BODY};letter-spacing:0.3px">{button}</a></td></tr>
<tr><td style="padding:22px 26px 0;font:400 13px/1.6 {BODY};color:#6b6963">{note}<br>Düğme çalışmazsa bu adresi tarayıcınıza yapıştırın:<br><a href="%LINK%" style="color:#6b6963;word-break:break-all">%LINK%</a></td></tr>
<tr><td style="padding:26px 26px 30px;font:400 12px/1.6 {BODY};color:#9a978f;border-top:1px solid #ecebe7">16/22 Studio &amp; Gallery · Türkiye’nin sanat adresi · <a href="{SITE}" style="color:#9a978f">1622art.com</a><br>Bu e-postayı %EMAIL% adresiyle 16/22’de bir işlem yapıldığı için aldınız.</td></tr>
</table></td></tr></table></body></html>"""


VERIFY = page("E-posta adresinizi doğrulayın",
              "16/22’ye hoş geldiniz. Hesabınızı tamamlamak için aşağıdaki düğmeye dokunun. Böylece favori sanatçılarınız ve kaydettiğiniz eserler, giriş yaptığınız her cihazda sizi bekler.",
              "E-postamı doğrula",
              "Bu hesabı siz oluşturmadıysanız bu e-postayı yok sayabilirsiniz.")
RESET = page("Şifrenizi yenileyin",
             "16/22 hesabınız için şifre yenileme isteği aldık. Yeni bir şifre belirlemek için aşağıdaki düğmeye dokunun. Bağlantı bir saat geçerlidir.",
             "Yeni şifre belirle",
             "Bu isteği siz yapmadıysanız bu e-postayı yok sayabilirsiniz; şifreniz değişmez.")


def main():
    gcloud = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd")
    token = subprocess.run([gcloud if os.path.exists(gcloud) else "gcloud", "auth", "print-access-token"], capture_output=True, text=True, check=True).stdout.strip()
    body = {"signIn": {"email": {"enabled": True, "passwordRequired": True}}, "authorizedDomains": DOMAINS}
    req = urllib.request.Request(f"https://identitytoolkit.googleapis.com/admin/v2/projects/{PROJECT}/config?updateMask=signIn.email,authorizedDomains", data=json.dumps(body).encode(), method="PATCH",
                                 headers={"Authorization": "Bearer " + token, "x-goog-user-project": PROJECT, "Content-Type": "application/json"})
    d = json.load(urllib.request.urlopen(req))
    print("email:", d["signIn"]["email"], "| domains:", ", ".join(d["authorizedDomains"]))
    here = os.path.dirname(os.path.abspath(__file__))
    for name, html in (("verify-email.html", VERIFY), ("reset-email.html", RESET)):
        with open(os.path.join(here, name), "w", encoding="utf8") as f:
            f.write(html)
    print("wrote auth/verify-email.html and auth/reset-email.html")
    print("Paste each file into Firebase Authentication → Templates (free plan cannot upload via API).")


if __name__ == "__main__":
    main()
