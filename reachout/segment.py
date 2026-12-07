"""Which section a lead belongs to: "local" (Maps businesses) or "ecom" (e-commerce brands: hiring brands, Amazon ...).

Derived from ``leads.source``; no stored column. No imports from other reachout modules, so any module can import it.
"""

from typing import Any

ECOM_SOURCES = ("jobs", "amazon", "flipkart", "meesho", "shopify")
SEGMENTS = ("local", "ecom")
AMAZON_CODE = "amazon_audit"  # leads.pitch / messages.finding_code of the listing mini-audit message

_QUOTED = ", ".join(f"'{s}'" for s in ECOM_SOURCES)
# SQL expression over ``leads`` aliased as ``l`` (like market.MARKET_SQL)
SEGMENT_SQL = f"CASE WHEN COALESCE(l.source, '') IN ({_QUOTED}) THEN 'ecom' ELSE 'local' END"


def segment_of(source: Any) -> str:
    """"ecom" for an e-commerce source, else "local". ``source`` is the leads.source text (or None)."""
    return "ecom" if str(source or "").strip().lower() in ECOM_SOURCES else "local"


def lead_segment(lead: Any) -> str:
    """The segment of a lead dict / sqlite Row."""
    try:
        return segment_of(lead["source"])
    except (KeyError, IndexError, TypeError):
        return "local"


def segment_clause(segment: str | None, alias: str = "l") -> tuple[str, tuple[Any, ...]]:
    """(sql fragment, params) filtering ``<alias>.source`` for "local" | "ecom"; anything else (incl. "all") = all."""
    marks = ", ".join("?" * len(ECOM_SOURCES))
    column = f"COALESCE({alias}.source, '')"
    if segment == "ecom":
        return f"{column} IN ({marks})", ECOM_SOURCES
    if segment == "local":
        return f"{column} NOT IN ({marks})", ECOM_SOURCES
    return "1 = 1", ()
