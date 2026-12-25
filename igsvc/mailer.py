"""E-mails the service sends itself (Müzayede: "peyiniz geçildi", "müzayedeyi kazandınız").

Off until a mail account is set: SMTP_HOST, SMTP_USER, SMTP_PASS and MAIL_FROM in the service's environment (any provider
that gives SMTP on port 465). Without them send() does nothing and returns False, and the site still works: people see
the same news on the lot page. Never raises: a mail that cannot be sent must not undo a pey.
"""
import html, os, smtplib, ssl
from email.message import EmailMessage


def ready():
    return all((os.environ.get(k) or "").strip() not in ("", "unset") for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASS", "MAIL_FROM"))


def page(title, lead, button, link):
    """One e-mail in the look of the sign-in e-mails (auth/emails.py): white, one heading, one black button."""
    e = html.escape
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head><body style="margin:0;padding:0;background:#FDFCFA">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#FDFCFA;padding:24px 10px"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="width:100%;max-width:520px;background:#ffffff;border:1px solid #ecebe7">
<tr><td style="padding:30px 26px 0;font:700 28px/1.2 Helvetica,Arial,sans-serif;color:#111110;letter-spacing:-0.8px">{e(title)}</td></tr>
<tr><td style="padding:14px 26px 0;font:400 16px/1.6 Helvetica,Arial,sans-serif;color:#3a3936">{e(lead)}</td></tr>
<tr><td style="padding:26px 26px 0"><a href="{e(link)}" style="display:inline-block;padding:16px 30px;background:#111110;color:#ffffff;text-decoration:none;font:600 15px/1 Helvetica,Arial,sans-serif">{e(button)}</a></td></tr>
<tr><td style="padding:22px 26px 30px;font:400 13px/1.6 Helvetica,Arial,sans-serif;color:#6b6963">Düğme çalışmazsa bu adresi tarayıcınıza yapıştırın:<br><a href="{e(link)}" style="color:#6b6963;word-break:break-all">{e(link)}</a><br><br>1622 art · 1622art.com</td></tr>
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
