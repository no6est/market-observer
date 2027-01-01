"""Abstract base class for price collectors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import requests
from tenacity import RetryError


def describe_status(status: int) -> str:
    """Explain an HTTP error status in words a report reader understands."""
    if status in (401, 403):
        return "アクセスを拒否された"
    if status in (404, 410):
        return "配信先が見つからない"
    if status == 429:
        return "アクセス回数の上限に達した"
    return "相手側の障害" if status >= 500 else "エラーが返った"


def describe_error(exc: BaseException | None) -> str:
    """Return a plain-language reason for the public report.

    Callers log the exception itself: status codes and messages help only
    maintainers, and messages can contain URLs or local paths.
    """
    if isinstance(exc, RetryError):
        exc = exc.last_attempt.exception() or exc
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return describe_status(exc.response.status_code)
    if isinstance(exc, (requests.ConnectionError, requests.Timeout, OSError)) and not isinstance(
        exc, requests.exceptions.InvalidJSONError
    ):
        return "接続できなかった"
    return "データを読み取れなかった"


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
