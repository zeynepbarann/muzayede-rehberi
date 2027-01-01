"""E-mails the service sends itself (Müzayede: "peyiniz geçildi", "müzayedeyi kazandınız"; Satış: "satıcı onaylandı").

Off until a mail account is set: SMTP_HOST, SMTP_USER, SMTP_PASS and MAIL_FROM in the service's environment (any provider
that gives SMTP on port 465). Without them send() does nothing and returns False, and the site still works: people see
the same news on the lot page, and seller approval still succeeds. Never raises: a mail that cannot be sent must not
undo a pey or an approval.

Look matches the Firebase sign-in e-mails in auth/emails.py: kâğıt #FDFCFA, 1622 mark (fildişi / altın / antrasit /
siyah), Space Grotesk + Inter with Helvetica/Arial fallbacks.
"""
import html, os, smtplib, ssl
from email.message import EmailMessage

SITE = "https://1622art.com"
# Web fonts rarely load in mail apps; stacks keep the brand intent with safe fallbacks.
HEAD = "'Space Grotesk',Helvetica,Arial,sans-serif"
BODY = "Inter,Helvetica,Arial,sans-serif"


def ready():
    return all((os.environ.get(k) or "").strip() not in ("", "unset") for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASS", "MAIL_FROM"))


def page(title, lead, button, link):
    """One e-mail in the look of the sign-in e-mails (auth/emails.py): mark, heading, one black button, tagline."""
    e = html.escape
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<!--[if !mso]><!--><link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600&family=Space+Grotesk:wght@700&display=swap" rel="stylesheet"><!--<![endif]-->
</head><body style="margin:0;padding:0;background:#FDFCFA">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#FDFCFA;padding:24px 10px"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="width:100%;max-width:520px;background:#ffffff;border:1px solid #ecebe7;table-layout:fixed">
<tr><td style="padding:30px 26px 0"><table role="presentation" cellpadding="0" cellspacing="0" aria-label="1622 art"><tr><td width="28" height="28" align="center" valign="middle" bgcolor="#EDE3C8" style="width:28px;height:28px;background:#EDE3C8;color:#111110;font:700 17px/28px {HEAD}">1</td><td width="28" height="28" align="center" valign="middle" bgcolor="#C9A24A" style="width:28px;height:28px;background:#C9A24A;color:#111110;font:700 17px/28px {HEAD}">6</td><td width="3" style="width:3px;font-size:0;line-height:0">&nbsp;</td><td width="28" height="28" align="center" valign="middle" bgcolor="#4A4743" style="width:28px;height:28px;background:#4A4743;color:#ffffff;font:700 17px/28px {HEAD}">2</td><td width="28" height="28" align="center" valign="middle" bgcolor="#111110" style="width:28px;height:28px;background:#111110;color:#ffffff;font:700 17px/28px {HEAD}">2</td><td style="padding-left:7px;font:700 26px/28px {HEAD};color:#111110;letter-spacing:-1px">art</td></tr></table></td></tr>
<tr><td style="padding:10px 26px 0"><div style="width:44px;height:2px;background:#C9A24A"></div></td></tr>
<tr><td style="padding:24px 26px 0;font:700 28px/1.2 {HEAD};color:#111110;letter-spacing:-0.8px">{e(title)}</td></tr>
<tr><td style="padding:14px 26px 0;font:400 16px/1.6 {BODY};color:#4A4743">{e(lead)}</td></tr>
<tr><td style="padding:26px 26px 0"><a href="{e(link)}" style="display:inline-block;padding:16px 30px;background:#111110;color:#ffffff;text-decoration:none;font:600 15px/1 {BODY};letter-spacing:0.3px">{e(button)}</a></td></tr>
<tr><td style="padding:22px 26px 0;font:400 13px/1.6 {BODY};color:#6b6963">Düğme çalışmazsa bu adresi tarayıcınıza yapıştırın:<br><a href="{e(link)}" style="color:#6b6963;word-break:break-all">{e(link)}</a></td></tr>
<tr><td style="padding:26px 26px 30px;font:400 12px/1.6 {BODY};color:#9a978f;border-top:1px solid #ecebe7">1622 art · Türkiye’nin sanat adresi · <a href="{SITE}/" style="color:#9a978f">1622art.com</a></td></tr>
</table></td></tr></table></body></html>"""


def send(to, subject, title, lead, button, link):
    if not to or not ready():
        return False
    try:
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = os.environ["MAIL_FROM"].strip(), to, subject
        m.set_content(f"{title}\n\n{lead}\n\n{link}\n")
        m.add_alternative(page(title, lead, button, link), subtype="html")
        with smtplib.SMTP_SSL(os.environ["SMTP_HOST"].strip(), int(os.environ.get("SMTP_PORT") or 465), timeout=8,
                              context=ssl.create_default_context()) as s:
            s.login(os.environ["SMTP_USER"].strip(), os.environ["SMTP_PASS"].strip())
            s.send_message(m)
        return True
    except Exception as e:
        print("mail not sent:", str(e)[:200], flush=True)
        return False


def seller_approved(to, name=""):
    """Tell an approved seller they may list works. Returns send()'s result; never raises."""
    who = (name or "").strip()
    lead = ((f"Merhaba {who}, " if who else "") +
            "1622 art’ta satıcı başvurunuz onaylandı. Artık eserlerinizi satışa hazırlayıp onaya gönderebilirsiniz.")
    return send(to, "Satıcı başvurunuz onaylandı", "Satıcı olarak onaylandınız", lead,
                "Satışlarımı aç", f"{SITE}/#satislarim")
