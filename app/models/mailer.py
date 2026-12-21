"""Update 183: e-mail from AOI (payslips to the workers).

Settings in .env (a Gmail account works with an App password: Google account > Security > 2-Step Verification >
App passwords):
  AOI_SMTP_HOST=smtp.gmail.com   AOI_SMTP_PORT=587   AOI_SMTP_USER=<the account>   AOI_SMTP_PASSWORD=<app password>
  AOI_SMTP_FROM=<shown as the sender, default the user>   AOI_SMTP_SSL=0 (1 for port 465)
"""
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
TIMEOUT = 20


def _env(name, default=""):
    return os.environ.get(name, default).strip()


def configured():
    return bool(_env("AOI_SMTP_HOST") and _env("AOI_SMTP_USER") and _env("AOI_SMTP_PASSWORD"))


def valid(address):
    return bool(EMAIL_RE.match(address or ""))


def send(to, subject, text, html=None, attachments=()):
    """Sends one e-mail. Returns None when the server accepted it, else a text key (mlOff / mlBadTo / mlLogin / mlFail)."""
    if not configured():
        return "mlOff"
    if not valid(to):
        return "mlBadTo"
    msg = EmailMessage()
    sender = _env("AOI_SMTP_FROM") or _env("AOI_SMTP_USER")
    msg["From"] = formataddr(("AOI Labs", sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    for name, mime, data in attachments:
        main, sub = mime.split("/", 1)
        msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
    host, port = _env("AOI_SMTP_HOST"), int(_env("AOI_SMTP_PORT", "587") or 587)
    try:
        if _env("AOI_SMTP_SSL") == "1" or port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(host, port, timeout=TIMEOUT)
            server.starttls(context=ssl.create_default_context())
        with server:
            server.login(_env("AOI_SMTP_USER"), _env("AOI_SMTP_PASSWORD"))
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError as error:
        _log("E-mail login failed: %s" % error)
        return "mlLogin"
    except (smtplib.SMTPException, OSError) as error:
        _log("E-mail failed: %s" % error)
        return "mlFail"
    return None


def _log(message):
    import logging
    logging.getLogger("aoi.mail").warning(message)
