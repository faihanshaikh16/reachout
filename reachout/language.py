"""Which language a business website opens in: English, Marathi or Hindi.

Rule from the user: English site -> English message; Marathi site -> Marathi + English; Hindi site -> Hindi +
English; a site that cannot be read -> English. One homepage request through the MapsScraper guard (the same
passive fetch any visitor's browser makes).
"""

import re
from typing import Final
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

_DEVANAGARI: Final = re.compile(r"[ऀ-ॿ]")
_LATIN: Final = re.compile(r"[A-Za-z]")
_WORD: Final = re.compile(r"[ऀ-ॿ]+")
_LANG_ATTR: Final = re.compile(r"<html\b[^>]*\blang\s*=\s*[\"']?([A-Za-z]{2,3})", re.I)
_MARATHI: Final = frozenset("आहे आहेत आणि नाही आम्ही तुम्ही आपण येथे साठी मध्ये आमच्या तुमच्या करा होते".split())
_HINDI: Final = frozenset("है हैं और नहीं हम आप यहाँ लिए में से को के हमारे आपके करें था".split())


def detect_language(html: str) -> tuple[str, str]:
    """(code, evidence) with code in en / mr / hi."""
    match = _LANG_ATTR.search(html[:5000])
    attr = match.group(1).lower()[:2] if match else ""
    text = ""
    if html.strip():
        tree = LexborHTMLParser(html)
        for node in tree.css("script, style, noscript, template"):
            node.decompose()
        root = tree.body or tree.root
        text = root.text(separator=" ") if root is not None else ""
    dev = len(_DEVANAGARI.findall(text))
    latin = len(_LATIN.findall(text))
    ratio = dev / (dev + latin) if dev + latin else 0.0
    note = f"{round(ratio * 100)}% Devanagari text, lang={attr or '-'}"
    if ratio >= 0.25 or (attr in ("mr", "hi") and ratio >= 0.05):
        if attr in ("mr", "hi"):
            return attr, note
        words = _WORD.findall(text)
        marathi = sum(1 for w in words if w in _MARATHI)
        hindi = sum(1 for w in words if w in _HINDI)
        return ("mr" if marathi >= hindi else "hi"), f"{note}, marker words mr={marathi} hi={hindi}"
    return "en", note


def probe_language(url: str, *, timeout_s: float = 12.0) -> tuple[str, str]:
    """Fetch the homepage once (redirects followed hop by hop, each hop through the guard) and detect its language.
    Any failure -> English ("unreadable")."""
    from mapsscraper.basic.websites import CurlFetcher
    from mapsscraper.enrich.crawl import FetchRequest, RequestPurpose
    from mapsscraper.enrich.extractors import PageKind

    target = url.strip()
    if "://" not in target:
        target = "http://" + target
    fetcher = CurlFetcher()
    try:
        for hop in range(4):
            result = fetcher.fetch(
                FetchRequest(
                    request_id=900_000 + hop,
                    url=target,
                    purpose=RequestPurpose.PAGE,
                    page_kind=PageKind.HOMEPAGE,
                    timeout_s=timeout_s,
                    max_bytes=600_000,
                    headers=(("Accept", "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8"),),
                )
            )
            if result.error is not None:
                return "en", f"unreadable ({result.error_detail or result.error})"
            status = result.status or 0
            location = result.header("location")
            if 300 <= status < 400 and location:
                target = urljoin(target, location)
                continue
            if status >= 400:
                return "en", f"unreadable (HTTP {status})"
            html = result.body.decode(_charset(result.header("content-type")), errors="replace")
            return detect_language(html)
        return "en", "unreadable (too many redirects)"
    except Exception as exc:  # never let a website break drafting
        return "en", f"unreadable ({type(exc).__name__})"
    finally:
        fetcher.close()


def _charset(content_type: str | None) -> str:
    match = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    name = match.group(1) if match else "utf-8"
    try:
        "".encode(name)
    except LookupError:
        return "utf-8"
    return name
