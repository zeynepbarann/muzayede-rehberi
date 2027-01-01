#!/usr/bin/env python3
"""The sign-in settings and the emails people receive (Firebase project art1622-web).

New members: index.html calls Firebase sendEmailVerification right after createUserWithEmailAndPassword. That is the
only e-mail at signup — there is no separate welcome mail and no admin gate on membership. The branded HTML below is
that verification / welcome message.

Run:  python auth/emails.py
It uses your gcloud sign-in (no key file), sets email sign-in to password only (no sign-in links) and the sites allowed
to sign in, and writes the two emails to auth/verify-email.html and auth/reset-email.html.

Firebase console (still required — this script does not upload templates on the free plan):
  1. Open https://console.firebase.google.com/project/art1622-web/authentication/emails
  2. Template "E-posta adresi doğrulama" / Email address verification:
     - Action URL: https://1622art.com/
     - Subject: E-posta adresinizi doğrulayın
     - Paste the full HTML from auth/verify-email.html into the message body (code view). Keep %LINK% and %EMAIL%.
  3. Template "Şifre sıfırlama" / Password reset: same Action URL; paste auth/reset-email.html the same way.
  4. Save. Do not change Firebase from this agent or from Cloud Run — only paste in the console.

Logo: the live site header mark — outlined vertical rectangle beside "16/22 art" in Cormorant Garamond (art italic),
dark green #17352A — built with tables/borders, never a remote image. Paper #FDFCFA. Body: Inter / Space Grotesk with
Helvetica/Arial fallbacks. Tagline: Türkiye'nin sanat adresi. Firebase fills in %LINK% and %EMAIL%.
"""
import json, os, subprocess, urllib.request

PROJECT = "art1622-web"
SITE = "https://1622art.com/"
DOMAINS = ["localhost", "art1622-web.firebaseapp.com", "art1622-web.web.app", "1622art.com", "www.1622art.com", "zeynepbarann.github.io"]
BRAND = "#17352A"
HEAD = "'Space Grotesk',Helvetica,Arial,sans-serif"
BODY = "Inter,Helvetica,Arial,sans-serif"
SERIF = "'Cormorant Garamond',Georgia,'Times New Roman',serif"
# Same mark as index.html .ol / .ol-m / .ol-t — email-safe tables + border, no remote image.
LOGO = f"""<table role="presentation" cellpadding="0" cellspacing="0" aria-label="16/22 art"><tr>
<td valign="middle" style="padding:0;line-height:0;font-size:0">
<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="13" height="18" style="border-collapse:separate;border:1.5px solid {BRAND};width:13px;height:18px"><tr><td width="13" height="18" style="width:13px;height:18px;font-size:0;line-height:18px;mso-line-height-rule:exactly">&nbsp;</td></tr></table>
</td>
<td valign="middle" style="padding:0 0 0 9px;font:500 25px/1 {SERIF};color:{BRAND};letter-spacing:0">16/22 <em style="font-style:italic;font-weight:400">art</em></td>
</tr></table>"""


def page(title, lead, button, note):
    """One email: site logo, heading, one black button. Inline styles only, as mail apps need."""
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<!--[if !mso]><!--><link href="https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,500;1,400&family=Inter:wght@400;600&family=Space+Grotesk:wght@700&display=swap" rel="stylesheet"><!--<![endif]-->
</head><body style="margin:0;padding:0;background:#FDFCFA">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#FDFCFA;padding:24px 10px"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="width:100%;max-width:520px;background:#ffffff;border:1px solid #ecebe7;table-layout:fixed">
<tr><td style="padding:30px 26px 0">{LOGO}</td></tr>
<tr><td style="padding:24px 26px 0;font:700 28px/1.2 {HEAD};color:#111110;letter-spacing:-0.8px">{title}</td></tr>
<tr><td style="padding:14px 26px 0;font:400 16px/1.6 {BODY};color:#4A4743">{lead}</td></tr>
<tr><td style="padding:26px 26px 0"><a href="%LINK%" style="display:inline-block;padding:16px 30px;background:#111110;color:#ffffff;text-decoration:none;font:600 15px/1 {BODY};letter-spacing:0.3px">{button}</a></td></tr>
<tr><td style="padding:22px 26px 0;font:400 13px/1.6 {BODY};color:#6b6963">{note}<br>Düğme çalışmazsa bu adresi tarayıcınıza yapıştırın:<br><a href="%LINK%" style="color:#6b6963;word-break:break-all">%LINK%</a></td></tr>
<tr><td style="padding:26px 26px 30px;font:400 12px/1.6 {BODY};color:#9a978f;border-top:1px solid #ecebe7">16/22 art · Türkiye’nin sanat adresi · <a href="{SITE}" style="color:#9a978f">1622art.com</a><br>Bu e-postayı %EMAIL% adresiyle 16/22 art’ta bir işlem yapıldığı için aldınız.</td></tr>
</table></td></tr></table></body></html>"""


VERIFY = page("E-posta adresinizi doğrulayın",
              "16/22 art’a hoş geldiniz. Hesabınızı tamamlamak için aşağıdaki düğmeye dokunun. Böylece favori sanatçılarınız ve kaydettiğiniz eserler, giriş yaptığınız her cihazda sizi bekler.",
              "E-postamı doğrula",
              "Bu hesabı siz oluşturmadıysanız bu e-postayı yok sayabilirsiniz.")
RESET = page("Şifrenizi yenileyin",
             "16/22 art hesabınız için şifre yenileme isteği aldık. Yeni bir şifre belirlemek için aşağıdaki düğmeye dokunun. Bağlantı bir saat geçerlidir.",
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
