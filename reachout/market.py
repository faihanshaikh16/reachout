"""India or international: which market a lead belongs to and which place (if any) the sender names to it.

No imports from other reachout modules, so any module can import this one.
"""

from typing import Any

HOME = "IN"

# SQL fragments for a query over ``leads`` aliased as ``l``
MARKET_SQL = {"india": "l.country IN ('', 'IN')", "intl": "l.country NOT IN ('', 'IN')"}


def market(lead: Any) -> str:
    """"india" for a lead with no country or country IN, else "intl". ``lead`` is a dict or sqlite Row."""
    try:
        country = lead["country"]
    except (KeyError, IndexError, TypeError):
        country = ""
    country = str(country or "").strip().upper()
    return "india" if country in ("", HOME) else "intl"


def place_for(lead: Any, sender: dict[str, Any]) -> str:
    """The place to name in a message to this lead: the sender's city for India, ``place_abroad`` (may be empty)
    for everyone else."""
    if market(lead) == "india":
        return str(sender.get("city") or "")
    return str(sender.get("place_abroad") or "")
