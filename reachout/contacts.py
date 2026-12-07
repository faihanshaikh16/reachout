"""Phone numbers, e-mail addresses and website hosts (reuses the MapsScraper normalisers)."""

from urllib.parse import urlsplit

import re

from mapsscraper.enrich.extractors import normalize_email, normalize_phone

FREE_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.in", "yahoo.co.in", "yahoo.co.uk", "ymail.com",
    "rocketmail.com", "outlook.com", "outlook.in", "hotmail.com", "hotmail.co.uk", "live.com", "live.in", "msn.com",
    "rediffmail.com", "rediff.com", "icloud.com", "me.com", "aol.com", "protonmail.com", "proton.me", "zoho.com",
    "zohomail.com", "zohomail.in", "mail.com", "gmx.com", "yandex.com",
})


def is_free_mail(email: str) -> bool:
    """True for a Gmail / Yahoo-type (personal mailbox provider) address; empty or malformed is False."""
    text = str(email or "").strip().lower()
    if "@" not in text:
        return False
    return text.rsplit("@", 1)[1] in FREE_MAIL_DOMAINS


_SPLIT_PHONES = re.compile(r"[,;/|\n]+|\s+or\s+", re.I)


def phone_info(raw: str, region: str = "IN") -> tuple[str, str]:
    """(E.164, number type) for an Indian or international number; ("", "") when it is not a phone number.

    Types come from libphonenumber: mobile, fixed_line, toll_free, fixed_line_or_mobile, ... Landlines are kept:
    many schools run WhatsApp Business on one, so WhatsApp is tried and falls back to email when it is not there.
    """
    text = unformula(raw)
    if not text:
        return "", ""
    info = normalize_phone(text, region=region)
    if info is not None:
        return info.e164, str(info.number_type or "")
    # several numbers in one cell ("98765 43210, 020 2612 3456"): the first mobile, else the first valid number
    found = []
    for part in _SPLIT_PHONES.split(text):
        one = normalize_phone(part.strip(), region=region) if part.strip() else None
        if one is not None:
            found.append((one.e164, str(one.number_type or "")))
    mobile = [f for f in found if "mobile" in f[1]]
    return (mobile or found or [("", "")])[0]


_COUNTRY_NAMES = {
    "united states": "US", "united states of america": "US", "usa": "US", "us": "US", "u.s.": "US", "u.s.a.": "US",
    "canada": "CA", "united kingdom": "GB", "uk": "GB", "great britain": "GB", "australia": "AU",
    "united arab emirates": "AE", "uae": "AE", "india": "IN", "singapore": "SG", "new zealand": "NZ",
    "ireland": "IE", "germany": "DE", "france": "FR", "saudi arabia": "SA", "qatar": "QA",
}


def country_code(text: object) -> str:
    """Two-letter upper-case country code from a code ("us") or a common name ("United States"); '' when unknown."""
    value = " ".join(str(text or "").split())
    if value.lower() in _COUNTRY_NAMES:  # "UK" is not a country code: the name map wins
        return _COUNTRY_NAMES[value.lower()]
    return value.upper() if re.fullmatch(r"[A-Za-z]{2}", value) else ""


def country_from_phone(e164: str) -> str:
    """Region (e.g. "IN", "US") of an E.164 number; '' when empty or not a valid number."""
    text = str(e164 or "").strip()
    if not text:
        return ""
    info = normalize_phone(text)
    return str(info.region or "").upper() if info is not None else ""


def wa_digits(e164: str) -> str:
    return "".join(ch for ch in e164 if ch.isdigit())


def clean_email(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    return normalize_email(text) or ""


def host_of(url: str) -> str:
    """Lower-case host without ``www.`` (dedupe key); "" when ``url`` is not a web address."""
    text = (url or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        host = (urlsplit(text).hostname or "").lower()
    except ValueError:
        return ""
    if "." not in host:
        return ""
    return host[4:] if host.startswith("www.") else host


def looks_like_url(text: str) -> bool:
    value = (text or "").strip().lower()
    return value.startswith(("http://", "https://", "www.")) or (" " not in value and bool(host_of(value)) and "/" in value)


def unformula(value: object) -> str:
    """Excel cells like ``="+91 98000 26600"`` (how the old workbook stores phones) -> ``+91 98000 26600``."""
    text = str(value or "").strip()
    if text.startswith('="') and text.endswith('"'):
        text = text[2:-1]
    return text.replace("_x000D_", "").strip()
