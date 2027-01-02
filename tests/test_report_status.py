"""Tests for table layout and the Gemini status in the daily report."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.__main__ import _build_llm_status
from app.collectors.base import describe_error
from app.config import AppConfig
from app.llm.gemini import GeminiClient
from app.reporter.daily_report import generate_structural_report


def broken_tables(markdown: str) -> list[str]:
    """Return table rows touching a non-blank line, which stops them rendering."""
    lines = markdown.splitlines()
    broken = []
    for i, line in enumerate(lines):
        if line.startswith("|"):
            around = lines[max(i - 1, 0):i] + lines[i + 1:i + 2]
            broken += [line for other in around if other and not other.startswith("|")]
    return broken


def _report(**overrides) -> str:
    args = {k: [] for k in ("events", "structural_themes", "causal_chains", "hypotheses",
                            "propagation", "structural_questions", "tracking_queries")}
    return generate_structural_report(**args, date="2027-01-01", **overrides)


BASELINE = {"current_pct": 1.0, "mean": 0.5, "std": 0.1, "z_score": 3.0,
            "status": "anomalous", "normal_range": [0.3, 0.7]}


def test_tables_are_separated_from_what_follows() -> None:
    report = _report(
        narrative_momentum=[{"category": "AI", "today_count": 1, "yesterday_count": 1,
                             "momentum": 0.0, "classification": "安定"}],
        narrative_transitions=[{"from_category": "AI", "from_momentum": -0.5,
                                "to_category": "金融", "to_momentum": 0.5}],
        transition_outlook={"available": True, "has_outlook": True, "total_transitions": 3,
                            "current_dominant": "AI", "data_days": 3, "observed_days": 3,
                            "historical_patterns": [{"to_category": "金融", "count": 1, "pct": 1.0}]},
        regime_narrative_analysis={"regime": "normal", "cross_table": [], "categories": [
            {"category": "AI", "event_count": 1, "avg_sis": 0.5, "data_sufficient": False}]},
        narrative_health={"window": 30, "sample_size": 3, "category_scores": {"AI": BASELINE},
                          "anomalous_categories": ["AI"], "health_summary": "1カテゴリが異常"},
    )
    assert "| AI | 1件 | 1件 |" in report
    assert broken_tables(report) == []


def _client(*outcomes) -> GeminiClient:
    """Client after one call per outcome: a text, None (truncated) or an exception."""
    client = GeminiClient(api_key="secret-key", model="gemini-3-flash-preview")
    for outcome in outcomes:
        response = MagicMock()
        response.json.return_value = {"candidates": [{
            "content": {"parts": [{"text": outcome or "途中"}]},
            "finishReason": "STOP" if outcome else "MAX_TOKENS"}]}
        if isinstance(outcome, Exception):
            response.raise_for_status.side_effect = outcome
        with patch("app.llm.gemini.requests.post", return_value=response) as post:
            client.generate("p")
        assert "secret-key" not in str(post.call_args.args) + str(post.call_args.kwargs.get("params"))
        assert post.call_args.kwargs["headers"] == {"x-goog-api-key": "secret-key"}
    return client


PAYMENT = requests.HTTPError("x", response=SimpleNamespace(status_code=402))


@pytest.mark.parametrize("outcomes, status, detail", [
    ([], "使用なし", "異常がなかった"),
    (["文。", "文。"], "正常", "2件"),
    (["文。", None], "一部失敗", "2件中1件を作れず"),
    ([PAYMENT, PAYMENT], "失敗", "2件中2件を作れず"),
])
def test_llm_status(outcomes, status, detail) -> None:
    result = _build_llm_status(AppConfig(), _client(*outcomes))
    assert (result["status"], result["ok"]) == (status, "失敗" not in status)
    assert detail in result["detail"]


def test_missing_key_is_reported_only_when_enabled() -> None:
    assert _build_llm_status(AppConfig(gemini={"enabled": True}), None)["status"] == "未設定"
    assert _build_llm_status(AppConfig(gemini={"enabled": False}), None)["ok"] is True


def test_report_warns_when_gemini_failed() -> None:
    sources = [{"source": "価格", "status": "正常", "ok": True, "detail": "15/15銘柄"}]
    bad = _report(collection_status=sources, llm_status=_build_llm_status(AppConfig(), _client(PAYMENT)))
    good = _report(collection_status=sources, llm_status=_build_llm_status(AppConfig(), _client("文。")))
    assert "AI で作れなかった文章があります" in bad
    assert "| 文章の作成(AI) | **失敗** |" in bad
    assert "**注意**" not in good
    assert "| 文章の作成(AI) | 正常 | 1件 |" in good
    assert broken_tables(bad) == []


@pytest.mark.parametrize("exc, reason", [
    (requests.ConnectionError("x"), "接続できなかった"),
    (requests.Timeout("x"), "接続できなかった"),
    (requests.exceptions.JSONDecodeError("x", "", 0), "データを読み取れなかった"),
    (PAYMENT, "エラーが返った"),
    (None, "データを読み取れなかった"),
])
def test_reasons_are_plain_language(exc, reason) -> None:
    assert describe_error(exc) == reason
