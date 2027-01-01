"""RSS feed collector using feedparser."""

from __future__ import annotations

import logging
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import feedparser

from app.collectors.base import describe_error
from app.config import RSSFeed
from app.utils.external_text import clean_text, safe_url
from app.utils.http_client import fetch_url

logger = logging.getLogger(__name__)

_MAX_ENTRIES = 200  # per feed; real feeds carry 10-50


def _parse_published_date(entry: Any) -> str | None:
    """Extract and normalize a published date from a feed entry to ISO format.

    Args:
        entry: A feedparser entry object.

    Returns:
        ISO-formatted datetime string, or None if unparseable.
    """
    if hasattr(entry, "published_parsed") and entry.published_parsed is not None:
        try:
            dt = datetime(*entry.published_parsed[:6])
            return dt.isoformat()
        except Exception:
            pass

    raw = getattr(entry, "published", None) or getattr(entry, "updated", None)
    if raw:
        try:
            return parsedate_to_datetime(raw).isoformat()
        except Exception:
            pass

    return None


def _extract_summary(entry: Any) -> str | None:
    """Extract a plain-text summary from a feed entry, truncated to 1000 chars.

    Args:
        entry: A feedparser entry object.

    Returns:
        Summary text or None.
    """
    summary = getattr(entry, "summary", None) or getattr(entry, "description", None)
    return clean_text(summary, 1000) or None


def collect_rss(
    feeds: list[RSSFeed], failures: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """Collect articles from RSS feeds.

    Args:
        feeds: List of RSSFeed config objects with name and url.
        failures: If given, filled with feed name -> reason for each feed
            that returned no articles.

    Returns:
        List of dicts with keys: source, url, title, summary, published_at.
    """
    articles: list[dict[str, Any]] = []
    failures = {} if failures is None else failures

    for feed_cfg in feeds:
        try:
            logger.info("Parsing RSS feed: %s (%s)", feed_cfg.name, feed_cfg.url)
            parsed = feedparser.parse(fetch_url(feed_cfg.url).content)

            if parsed.bozo and not parsed.entries:
                logger.warning(
                    "Feed %s returned bozo error: %s",
                    feed_cfg.name,
                    getattr(parsed, "bozo_exception", "unknown"),
                )
                failures[feed_cfg.name] = describe_error(parsed.get("bozo_exception"))
                continue

            count = 0
            for entry in parsed.entries[:_MAX_ENTRIES]:
                try:
                    link = safe_url(getattr(entry, "link", None))
                    title = clean_text(getattr(entry, "title", None), 300)

                    if not link or not title:
                        continue

                    articles.append({
                        "source": feed_cfg.name,
                        "url": link,
                        "title": title,
                        "summary": _extract_summary(entry),
                        "published_at": _parse_published_date(entry),
                    })
                    count += 1

                except Exception:
                    logger.exception(
                        "Failed to parse entry in feed %s", feed_cfg.name
                    )

            logger.info("Collected %d articles from %s", count, feed_cfg.name)
            if count == 0:
                failures[feed_cfg.name] = "応答は正常だが0件"

        except Exception as exc:
            logger.exception("Failed to collect RSS feed: %s", feed_cfg.name)
            failures[feed_cfg.name] = describe_error(exc)

    logger.info("Total RSS articles collected: %d", len(articles))
    return articles
