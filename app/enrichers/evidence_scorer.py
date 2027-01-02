"""Evidence score calculator.

Computes a 0-1 evidence score that quantifies how well-supported
an event is by market data, media coverage, and official sources.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# --- Source tier classification ---
# Tier1: Major wire services, financial press. SEC filings are not coverage: a
# routine filing near a move must not look like the press reported on it.
_TIER1_DOMAINS = frozenset({
    "reuters.com", "bloomberg.com", "wsj.com", "nytimes.com", "ft.com",
    "apnews.com", "bbc.com", "bbc.co.uk", "cnbc.com",
})

# Tier2: Reputable specialized / tech media
_TIER2_DOMAINS = frozenset({
    "techcrunch.com", "arstechnica.com", "theverge.com", "wired.com",
    "forbes.com", "neowin.net", "protocol.com", "semafor.com", "axios.com",
})

# Keywords suggesting official announcements
_OFFICIAL_KEYWORDS = frozenset({
    "announce", "announces", "announced", "announcement",
    "launch", "launches", "launched",
    "release", "releases", "released",
    "quarterly", "earnings", "revenue", "guidance",
    "filing", "sec", "10-k", "10-q", "8-k",
    "ceo", "cfo", "cto", "president",
    "official", "press release",
    "partnership", "acquisition", "merger",
})
# Whole words only: "sec" must not match "security", nor "cto" "october".
_OFFICIAL_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in sorted(_OFFICIAL_KEYWORDS)) + r")\b"
)


def compute_evidence_score(
    event: dict[str, Any],
    articles: list[dict[str, Any]],
    posts: list[dict[str, Any]],
) -> dict[str, float]:
    """Compute evidence score with breakdown.

    Args:
        event: Anomaly/enriched event dict.
        articles: Related articles (already filtered for this ticker).
        posts: Related community posts (already filtered for this ticker).

    Returns:
        Dict with keys:
        - evidence_score: float (0.0-1.0) weighted composite
        - market_evidence: float (0.0-1.0) price/volume support
        - media_evidence: float (0.0-1.0) media coverage quality
        - official_evidence: float (0.0-1.0) official announcement presence
    """
    market = _compute_market_evidence(event)
    media = _compute_media_evidence(articles)
    official = _compute_official_evidence(articles, posts)

    score = market * 0.4 + media * 0.35 + official * 0.25

    result = {
        "evidence_score": round(score, 3),
        "market_evidence": round(market, 3),
        "media_evidence": round(media, 3),
        "official_evidence": round(official, 3),
    }

    logger.debug(
        "Evidence score for %s: %.3f (mkt=%.2f, media=%.2f, official=%.2f)",
        event.get("ticker", "?"), score, market, media, official,
    )
    return result


def _compute_market_evidence(event: dict[str, Any]) -> float:
    """Score based on price/volume signal presence and strength."""
    signal_type = event.get("signal_type", "")
    z_score = abs(event.get("z_score") or 0)

    if signal_type == "price_change":
        base = 0.7
    elif signal_type == "volume_spike":
        base = 0.5
    else:
        # mention_surge only — weak market evidence
        return 0.1

    # Bonus for strong statistical significance
    bonus = min(0.3, z_score * 0.1) if z_score > 2 else 0.0
    return min(1.0, base + bonus)


def _compute_media_evidence(articles: list[dict[str, Any]]) -> float:
    """Score based on media coverage quality and breadth."""
    if not articles:
        return 0.0

    tier1_count = 0
    tier2_count = 0
    for a in articles:
        if is_tier1(a):
            tier1_count += 1
        elif is_tier2(a):
            tier2_count += 1

    score = tier1_count * 0.4 + tier2_count * 0.2
    return round(min(1.0, score), 3)


def _compute_official_evidence(
    articles: list[dict[str, Any]],
    posts: list[dict[str, Any]],
) -> float:
    """Score based on presence of official announcements."""
    filings = [a for a in articles if a.get("source") == "SEC"]
    articles = [a for a in articles if a.get("source") != "SEC"]
    all_texts = []
    for a in articles:
        all_texts.append((a.get("title") or "").lower())
        all_texts.append((a.get("summary") or "").lower())
    for p in posts:
        all_texts.append((p.get("title") or "").lower())

    # Several filings usually belong to one announcement, so they count once.
    official_hits = 1 if filings else 0
    for text in all_texts:
        if _OFFICIAL_PATTERN.search(text):
            official_hits += 1

    if official_hits == 0:
        return 0.0
    return round(min(1.0, official_hits * 0.35), 3)


def _is_from(article: dict[str, Any], domains: frozenset[str]) -> bool:
    """Match the feed name or the URL host exactly, never a part of a word.

    Substring matching used to rate any URL containing "ft" (Microsoft,
    Minecraft, after) as the Financial Times.
    """
    source = (article.get("source") or "").lower()
    if any(source in (domain, domain.split(".")[0]) for domain in domains):
        return True
    try:
        host = urlsplit(article.get("url") or "").hostname or ""
    except ValueError:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def is_tier1(article: dict[str, Any]) -> bool:
    """Check if article is from a Tier1 source."""
    return _is_from(article, _TIER1_DOMAINS)


def is_tier2(article: dict[str, Any]) -> bool:
    """Check if article is from a Tier2 source."""
    return _is_from(article, _TIER2_DOMAINS)
