"""Stock price collector using yfinance."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import yfinance as yf

from app.collectors.base import PriceCollector, describe_error

logger = logging.getLogger(__name__)

# Period re-fetched when a split falls inside the regular window, so bars
# stored before the split are overwritten with split-adjusted values.
SPLIT_REFETCH_PERIOD = "2y"


_MARKET_TZ = ZoneInfo("America/New_York")
_CLOSE = time(16, 0)
# Yahoo keeps adjusting the closing print for a few minutes.
_SETTLE = timedelta(minutes=15)


def _session_finished(day: Any, now: datetime) -> bool:
    """Return True once the US regular session of the given date is over."""
    return now >= datetime.combine(day, _CLOSE, _MARKET_TZ) + _SETTLE


def _fix_latest_bar(rows: list[dict[str, Any]], meta: Any, now: datetime) -> list[dict[str, Any]]:
    """Keep only final daily bars, completing the newest one when possible.

    A bar fetched during trading is dropped: it would be stored as "already
    reported" and the real close never checked. In the hours after midnight
    UTC Yahoo often returns the newest bar without a close although the quote
    in the same response has it, which used to delay the close by a day.
    """
    rows = [
        r for r in rows
        if _session_finished(datetime.fromisoformat(r["timestamp"]).date(), now)
    ]
    if not isinstance(meta, Mapping):
        return rows
    try:
        quoted_at = meta["regularMarketTime"]
        if isinstance(quoted_at, (int, float)):
            quoted_at = datetime.fromtimestamp(quoted_at, _MARKET_TZ)
        quoted_at = quoted_at.astimezone(_MARKET_TZ)
        price, volume = float(meta["regularMarketPrice"]), meta.get("regularMarketVolume")
    except (KeyError, TypeError, ValueError, AttributeError):
        return rows
    # A quote from before the close is not a closing price.
    if quoted_at.time() < _CLOSE or not _session_finished(quoted_at.date(), now) or not price > 0:
        return rows
    for row in rows:
        if row["timestamp"][:10] == quoted_at.date().isoformat() and row["close"] is None:
            row["close"] = round(price, 4)
            row["volume"] = row["volume"] or (int(volume) if volume else None)
            logger.info("Completed the %s close of %s from the quote", row["timestamp"][:10], row["ticker"])
    return rows


def _has_split(df: Any) -> bool:
    """Return True if the history frame contains a stock split event."""
    if "Stock Splits" not in df.columns:
        return False
    return bool((df["Stock Splits"].fillna(0) != 0).any())


class YFinancePriceCollector(PriceCollector):
    """Collects OHLCV data via the yfinance library."""

    def collect(
        self,
        tickers: list[str],
        period: str = "5d",
        failures: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Collect OHLCV price data for the given tickers.

        Prices are split/dividend-adjusted by yfinance. If a split occurs
        inside ``period``, the ticker is re-fetched over SPLIT_REFETCH_PERIOD
        so older stored bars can be replaced with adjusted values.

        Args:
            tickers: List of stock ticker symbols (e.g. ["NVDA", "MSFT"]).
            period: yfinance period string (e.g. "1d", "5d", "1mo", "3mo").
            failures: If given, filled with ticker -> reason for each ticker
                that returned no data.

        Returns:
            List of dicts with keys: ticker, timestamp, open, high, low,
            close, volume.  NaN values are converted to None.
        """
        rows: list[dict[str, Any]] = []
        failures = {} if failures is None else failures

        for ticker in tickers:
            try:
                logger.info("Fetching price data for %s (period=%s)", ticker, period)
                tk = yf.Ticker(ticker)
                df = tk.history(period=period)

                if df.empty:
                    logger.warning("No price data returned for %s", ticker)
                    failures[ticker] = "応答が空"
                    continue

                if period != SPLIT_REFETCH_PERIOD and _has_split(df):
                    logger.warning(
                        "Stock split detected for %s; re-fetching %s of adjusted history",
                        ticker, SPLIT_REFETCH_PERIOD,
                    )
                    df = tk.history(period=SPLIT_REFETCH_PERIOD)

                bars = []
                for ts, row in df.iterrows():
                    # NaN-safe: NaN != NaN, so x == x is False for NaN
                    bars.append({
                        "ticker": ticker,
                        "timestamp": ts.isoformat(),
                        "open": round(float(row["Open"]), 4) if row["Open"] == row["Open"] else None,
                        "high": round(float(row["High"]), 4) if row["High"] == row["High"] else None,
                        "low": round(float(row["Low"]), 4) if row["Low"] == row["Low"] else None,
                        "close": round(float(row["Close"]), 4) if row["Close"] == row["Close"] else None,
                        "volume": int(row["Volume"]) if row["Volume"] == row["Volume"] else None,
                    })

                bars = _fix_latest_bar(bars, tk.history_metadata, datetime.now(_MARKET_TZ))
                rows.extend(bars)

                logger.info("Collected %d price rows for %s", len(bars), ticker)

            except Exception as exc:
                logger.exception("Failed to collect price data for %s", ticker)
                failures[ticker] = describe_error(exc)

        logger.info("Total price rows collected: %d", len(rows))
        return rows


def create_price_collector() -> PriceCollector:
    """Factory that returns the default price collector implementation."""
    return YFinancePriceCollector()
