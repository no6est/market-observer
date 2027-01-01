"""HTTP client with rate limiting and exponential backoff."""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import urlparse

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)
from urllib3.exceptions import ProtocolError, ReadTimeoutError

logger = logging.getLogger(__name__)

_last_request_time: dict[str, float] = {}
_MIN_INTERVAL_SECONDS = 1.0
# A feed or API answer is far smaller; anything above is a fault or an attack.
_MAX_BYTES = 10 * 1024 * 1024
_MAX_SECONDS = 90
_USER_AGENT = "MarketObservability/0.2 (internal research tool)"


def _rate_limit(url: str) -> None:
    """Enforce minimum interval between requests to the same domain."""
    domain = urlparse(url).netloc
    now = time.time()
    last = _last_request_time.get(domain, 0.0)
    wait = _MIN_INTERVAL_SECONDS - (now - last)
    if wait > 0:
        time.sleep(wait)
    _last_request_time[domain] = time.time()


def _read_some(resp: requests.Response) -> bytes:
    """Read what has arrived, raising the errors that requests itself would."""
    try:
        return resp.raw.read1(64 * 1024, decode_content=True)
    except (ReadTimeoutError, ProtocolError) as exc:
        raise requests.ConnectionError(exc) from exc


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=30),
    retry=retry_if_exception_type((requests.ConnectionError, requests.Timeout)),
)
def fetch_url(url: str, timeout: int = 30, **kwargs: Any) -> requests.Response:
    """Fetch a URL with rate limiting, retries, and limits on size and time."""
    _rate_limit(url)
    headers = kwargs.pop("headers", {})
    headers.setdefault("User-Agent", _USER_AGENT)

    logger.debug("Fetching: %s", url)
    started = time.monotonic()
    with requests.get(url, timeout=timeout, headers=headers, stream=True, **kwargs) as resp:
        resp.raise_for_status()
        body = bytearray()
        # read1 returns whatever has arrived. Waiting for full chunks would let
        # a server that sends one byte at a time hold the run for hours.
        while chunk := _read_some(resp):
            body += chunk
            if len(body) > _MAX_BYTES or time.monotonic() - started > _MAX_SECONDS:
                raise ValueError(f"Response too large or too slow: {len(body)} bytes")
        resp._content = bytes(body)
    return resp


def fetch_json(url: str, timeout: int = 30, **kwargs: Any) -> Any:
    """Fetch a URL and parse JSON response."""
    resp = fetch_url(url, timeout=timeout, **kwargs)
    return resp.json()
