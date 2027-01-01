"""SEC EDGAR filings of the watched companies.

Uses the public submissions API (https://data.sec.gov), which covers every
listed company and may be read by programs. Only form types, item codes and
dates are used. The documents themselves are not fetched, and the titles are
our own wording, so no outside text enters the report or the AI prompt.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

from app.collectors.base import describe_error
from app.enrichers.ticker_aliases import TICKER_ALIASES
from app.utils.http_client import fetch_json

logger = logging.getLogger(__name__)

# 8-K items that can plausibly move a stock.
_ITEMS = {
    "1.01": "重要な契約の締結",
    "1.02": "重要な契約の終了",
    "1.03": "破産・管財手続き",
    "1.05": "重大なサイバー事案",
    "2.01": "買収・売却の完了",
    "2.02": "決算の発表",
    "2.05": "事業撤退・人員削減の費用",
    "2.06": "重要な減損",
    "3.01": "上場基準に関する通知",
    "4.01": "監査法人の変更",
    "4.02": "過去の財務諸表の訂正",
    "5.01": "支配権の変更",
    "5.02": "役員の異動",
    "7.01": "投資家向けの情報開示",
    "8.01": "その他の重要事項",
}
_FORMS = {"10-Q": "四半期報告書", "10-K": "年次報告書"}
_MAX_PER_TICKER = 3


def _describe(form: str, items: str) -> str | None:
    """Return a fixed Japanese label, or None for filings we do not report."""
    if form in _FORMS:
        return _FORMS[form]
    if form != "8-K":
        return None
    labels = [_ITEMS[i] for i in items.split(",") if i in _ITEMS]
    return "・".join(labels) or None


def collect_filings(
    ciks: dict[str, int],
    report_date: str,
    lookback_days: int = 4,
    failures: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Collect recent filings as article-like dicts, newest first per ticker.

    Args:
        ciks: Ticker -> SEC company number.
        report_date: Newest filing date to include (YYYY-MM-DD).
        lookback_days: How many days before report_date to include.
        failures: If given, filled with ticker -> reason.

    Returns:
        List of dicts with keys: source, url, title, summary, published_at.
    """
    failures = {} if failures is None else failures
    since = (
        datetime.strptime(report_date, "%Y-%m-%d") - timedelta(days=lookback_days)
    ).strftime("%Y-%m-%d")
    filings: list[dict[str, Any]] = []

    for ticker, cik in ciks.items():
        try:
            data = fetch_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
            # A renumbered company would silently return someone else's filings.
            if ticker not in data.get("tickers", []):
                logger.warning("CIK %d no longer belongs to %s", cik, ticker)
                failures[ticker] = "会社番号が銘柄と一致しない"
                continue
            recent = data["filings"]["recent"]
            count = 0
            for form, filed, items, accession in zip(
                recent["form"], recent["filingDate"], recent["items"], recent["accessionNumber"]
            ):
                label = _describe(form, items or "")
                if (
                    count >= _MAX_PER_TICKER or label is None or not since <= filed <= report_date
                    or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", filed)
                    or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
                ):
                    continue
                company = TICKER_ALIASES.get(ticker, [ticker])[0]
                filings.append({
                    "source": "SEC",
                    "url": "https://www.sec.gov/Archives/edgar/data/"
                           f"{cik}/{accession.replace('-', '')}/{accession}-index.htm",
                    "title": f"{company} が{label}を開示（{form}、{filed}提出）",
                    "summary": None,
                    "published_at": filed,
                })
                count += 1
        except Exception as exc:
            logger.exception("Failed to collect SEC filings for %s", ticker)
            failures[ticker] = describe_error(exc)

    logger.info("Total SEC filings collected: %d", len(filings))
    return filings
