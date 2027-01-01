"""Regression tests for misleading signals found in the 2027-01-01 inspection."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.collectors.price import _fix_latest_bar
from app.database import Database
from app.enrichers.evidence_scorer import _compute_official_evidence, is_tier1, is_tier2
from app.enrichers.hypothesis import _cited_sources, _compute_confidence
from app.enrichers.market_response import _extract_bigrams
from app.enrichers.self_verification import compute_verification_summary, save_prediction_log

ET = ZoneInfo("America/New_York")


@pytest.mark.parametrize("source, url, tier", [
    ("TechCrunch", "https://techcrunch.com/2026/10/05/after-microsoft", 2),
    ("hackernews", "https://blogs.microsoft.com/x", 0),
    ("hackernews", "https://www.ft.com/content/1", 1),
    ("hackernews", "https://www.sec.gov/news", 1),
    ("hackernews", "https://reuters.com.example.net/a", 0),
    ("hackernews", "https://example.net/?u=reuters.com", 0),
    ("CNBC", "https://www.cnbc.com/1", 1),
    ("x", "http://[broken", 0),
])
def test_tier_needs_the_exact_host(source, url, tier) -> None:
    article = {"source": source, "url": url}
    assert (is_tier1(article), is_tier2(article)) == (tier == 1, tier == 2)


def test_official_keywords_are_whole_words() -> None:
    def score(title: str) -> float:
        return _compute_official_evidence([{"title": title}], [])

    assert score("Security experts met in October") == 0
    assert score("SEC opens a probe") > 0


def _bar(day: str, close: float | None) -> dict:
    return {"ticker": "X", "timestamp": f"{day}T00:00:00-05:00", "close": close, "volume": None}


def _quote(when: datetime) -> dict:
    return {"regularMarketTime": when, "regularMarketPrice": 11.0, "regularMarketVolume": 500}


def test_unfinished_bar_is_dropped() -> None:
    now = datetime(2026, 12, 2, 12, 14, tzinfo=ET)
    rows = _fix_latest_bar([_bar("2026-12-01", 10.0), _bar("2026-12-02", 10.5)], _quote(now), now)
    assert [r["timestamp"][:10] for r in rows] == ["2026-12-01"]


def test_missing_close_is_completed_from_the_quote() -> None:
    now = datetime(2026, 12, 30, 21, 9, tzinfo=ET)
    rows = _fix_latest_bar([_bar("2026-12-29", 10.0), _bar("2026-12-30", None)],
                           _quote(datetime(2026, 12, 30, 16, 0, 1, tzinfo=ET)), now)
    assert (rows[-1]["close"], rows[-1]["volume"]) == (11.0, 500)


@pytest.mark.parametrize("meta", [
    None, {}, _quote(datetime(2026, 12, 30, 15, 0, tzinfo=ET)),
    _quote(datetime(2026, 12, 29, 16, 0, tzinfo=ET)),
    _quote(datetime(2026, 12, 30, 16, 0, tzinfo=ET)) | {"regularMarketPrice": float("nan")},
])
def test_unusable_quote_leaves_the_close_missing(meta) -> None:
    now = datetime(2026, 12, 30, 21, 9, tzinfo=ET)
    assert _fix_latest_bar([_bar("2026-12-30", None)], meta, now)[0]["close"] is None


def test_detector_templates_do_not_link_categories() -> None:
    assert not _extract_bigrams("27件の言及（通常の2.1倍）")
    assert not _extract_bigrams("出来高が平均の1.52倍 前日比-5.71%の価格変動")
    assert _extract_bigrams("data center demand")


def test_confidence_counts_cited_sources_only() -> None:
    sources = [{"source": s} for s in ("CNBC", "hackernews", "CNBC")]
    assert _cited_sources("上昇した [1, 2]。見通し [2][9]。2026年", sources) == sources[:2]
    anomaly = {"score": 1.0}
    assert _compute_confidence(anomaly, []) == 0.5
    assert _compute_confidence(anomaly, sources[:2]) == 0.8


def test_recent_predictions_wait_for_their_window(tmp_path) -> None:
    db = Database(str(tmp_path / "t.db"))
    today = datetime.utcnow()
    days = [(today - timedelta(days=n)).strftime("%Y-%m-%d") for n in (4, 3, 2, 1, 0)]
    for day in days:
        save_prediction_log(db=db, date=day, narrative_index={}, overheat_alert={"x": 1}, top_events=[])
    summary = compute_verification_summary(db)
    assert [v["prediction_date"] for v in summary["verdicts"]] == days[:2]
