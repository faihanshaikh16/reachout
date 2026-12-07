"""SMTP sending (SSL 465 or STARTTLS 587, app password). Plain UTF-8 text, a real Message-ID for threading and a
List-Unsubscribe header. Errors say whether anything can have left the laptop."""

import smtplib
import ssl
from email import policy
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Any


class MailNotSent(Exception):
    """Nothing left the laptop (safe to retry)."""


class MailAuthError(MailNotSent):
    """Login refused: pause email until the settings are fixed."""


class MailUncertain(Exception):
    """The connection broke while the message was being handed over: check the Sent folder, never resend blindly."""


def reply_address(settings: Any) -> str:
    """The one Gmail that outreach replies go to ('' = off): ``jobs.alerts.imap_user`` (lower-cased) when
    ``email_replies.on`` is set, it looks like one plain address and an app password is saved. ``settings`` is the
    settings dict (or anything with ``load()``); missing keys or odd values give ''."""
    try:
        if not isinstance(settings, dict) and hasattr(settings, "load"):
            settings = settings.load()
        if not isinstance(settings, dict):
            return ""
        er = settings.get("email_replies")
        if not (isinstance(er, dict) and er.get("on")):
            return ""
        jobs = settings.get("jobs")
        al = jobs.get("alerts") if isinstance(jobs, dict) else None
        if not isinstance(al, dict):
            return ""
        user = str(al.get("imap_user") or "").strip().lower()
        if not str(al.get("app_password") or "").strip():
            return ""
    except Exception:  # never let a settings oddity stop a send
        return ""
    if user.count("@") != 1 or any(c.isspace() or c in ",<>;\"'" for c in user):
        return ""
    local, domain = user.split("@")
    if not local or "." not in domain or domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return ""
    return user


def send_mail(smtp: dict[str, Any], sender: dict[str, str], to: str, subject: str, body: str, *,
              in_reply_to: str = "", references: str = "", message_id: str = "",
              unsubscribe_url: str = "", html: str = "", reply_to: str = "") -> str:
    """Send one message; returns its Message-ID. ``smtp`` is ``mailboxes.smtp_settings(mb)`` (or the old settings
    dict); the From name is the mailbox's own, else the sender's. ``message_id`` lets the caller choose the id.
    ``unsubscribe_url`` (an https link) adds it to List-Unsubscribe before the mailto and turns on one-click.
    ``html`` (only used together with ``unsubscribe_url``) adds an HTML twin: the message becomes
    multipart/alternative, text/plain first, text/html second. Without it the message is plain text only.
    ``reply_to`` (an address) is added to the Reply-To header after the From address (``from, reply_to``; one address
    when they are equal); without it Reply-To is the From address."""
    host = str(smtp.get("host") or "").strip()
    from_email = str(smtp.get("from_email") or smtp.get("user") or "").strip()
    if not host or not from_email:
        raise MailNotSent("SMTP host / from address missing in Settings")
    # List-Unsubscribe is a structured header: with a long https link the default policy would fold it into
    # RFC 2047 encoded-words, which mail programs cannot read. A wide line limit keeps it as plain text.
    msg = EmailMessage(policy=policy.default.clone(max_line_length=998)) if unsubscribe_url else EmailMessage()
    msg["From"] = formataddr((smtp.get("from_name") or sender.get("name") or sender.get("business") or "", from_email))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = message_id or make_msgid(domain=from_email.split("@")[-1])
    extra_reply = str(reply_to or "").strip()
    if extra_reply and extra_reply.lower() != from_email.lower():
        msg["Reply-To"] = f"{from_email}, {extra_reply}"  # the sending mailbox AND the reply Gmail
    else:
        msg["Reply-To"] = extra_reply or from_email
    if unsubscribe_url:
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>, <mailto:{from_email}?subject=stop>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    else:
        msg["List-Unsubscribe"] = f"<mailto:{from_email}?subject=stop>"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = references or in_reply_to
    msg.set_content(body, charset="utf-8")
    if unsubscribe_url and html:
        msg.add_alternative(html, subtype="html", charset="utf-8")

    port = int(smtp.get("port") or 465)
    context = ssl.create_default_context()
    handed_over = False
    try:
        if str(smtp.get("security", "ssl")).lower() == "ssl":
            client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=30, context=context)
        else:
            client = smtplib.SMTP(host, port, timeout=30)
            client.starttls(context=context)
        with client:
            if smtp.get("user"):
                client.login(str(smtp["user"]), str(smtp.get("password") or ""))
            handed_over = True
            client.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailAuthError(f"SMTP login refused: {exc.smtp_code}") from exc
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
        raise MailNotSent(f"refused by the mail server: {exc}") from exc
    except (smtplib.SMTPException, OSError) as exc:
        if handed_over:
            raise MailUncertain(f"connection broke while sending: {exc}") from exc
        raise MailNotSent(f"could not connect: {exc}") from exc
    return str(msg["Message-ID"])
