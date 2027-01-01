"""Abstract base class for price collectors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import requests
from tenacity import RetryError


def describe_error(exc: BaseException | None) -> str:
    """Return a short error label that is safe to print in a public report.

    Only the HTTP status or the exception type is used; messages are left to
    the log because they can contain URLs or local paths.
    """
    if isinstance(exc, RetryError):
        exc = exc.last_attempt.exception() or exc
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__ if exc is not None else "原因不明"


class PriceCollector(ABC):
    """Interface for collecting OHLCV price data."""

    @abstractmethod
    def collect(
        self,
        tickers: list[str],
        period: str = "5d",
        failures: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Collect OHLCV price data for the given tickers.

        Args:
            tickers: List of stock ticker symbols (e.g. ["NVDA", "MSFT"]).
            period: Period string for historical data (e.g. "1d", "5d", "1mo").
            failures: If given, filled with ticker -> reason for each ticker
                that returned no data.

        Returns:
            List of dicts with keys: ticker, timestamp, open, high, low,
            close, volume.
        """
        ...
