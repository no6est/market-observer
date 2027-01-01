"""Tests for the material given to the LLM and the citations in the report."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from app.config import AppConfig
from app.enrichers.hypothesis import generate_hypotheses
from app.llm.gemini import GeminiClient
from app.reporter.daily_report import generate_structural_report

ANOMALY = {"ticker": "GOOGL", "signal_type": "price_change", "score": 0.8, "z_score": 3.0,
           "details": {"return_pct": 6.34}}
ARTICLES = [{"source": "CNBC", "title": "Google [update]", "url": "https://a.example/1",
             "summary": "<p>First\nsummary</p>"}]
POSTS = [{"source": "hackernews", "title": "Ask about Google", "url": "https://b.example/2",
          "body": "second body", "author": "someone"}]
PRICES = [{"timestamp": "2026-11-23T00:00:00", "close": 281.9, "volume": 1000}]


def _generate(answer: str | None, articles=ARTICLES, posts=POSTS) -> tuple[dict, str]:
    """Return the hypothesis and the prompt that was sent."""
    client = GeminiClient(api_key="k")
    client.generate = MagicMock(return_value=answer)
    db = MagicMock()
    db.get_price_history.return_value = PRICES
    hypothesis = generate_hypotheses([ANOMALY], articles, posts, gemini_client=client, db=db)[0]
    return hypothesis, client.generate.call_args.args[0]


def test_prompt_has_prices_and_numbered_sources() -> None:
    _, prompt = _generate("説明。")
    assert "Google(GOOGL)" in prompt
    data = json.loads(prompt)
    assert data["直近の値動き"] == [{"日付": "2026-11-23", "終値": "281.90", "出来高": 1000}]
    assert [list(s.values()) for s in data["記事・投稿・開示"]] == [
        [1, "CNBC", "Google [update]", "First summary"],
        [2, "hackernews", "Ask about Google", "second body"],
    ]
    assert "someone" not in prompt


def test_prompt_without_material() -> None:
    hypothesis, prompt = _generate("説明。", articles=[], posts=[])
    assert json.loads(prompt)["記事・投稿・開示"] == []
    assert hypothesis["sources"] == []


def test_citation_numbers_match_the_report() -> None:
    hypothesis, _ = _generate("上昇した\n[2]。")
    assert hypothesis["hypothesis"] == "上昇した [2]。"
    args = {k: [] for k in ("events", "structural_themes", "causal_chains", "propagation",
                            "structural_questions", "tracking_queries")}
    report = generate_structural_report(**args, hypotheses=[hypothesis], date="2027-01-01")
    assert "  - \\[1\\] [Google (update)](https://a.example/1)（CNBC）\n" in report
    assert "  - \\[2\\] [Ask about Google](https://b.example/2)（hackernews）\n- **反論" in report


def test_falls_back_to_template() -> None:
    hypothesis, _ = _generate(None)
    assert hypothesis["hypothesis"] == "GOOGLが6.34%の価格変動（z-score=3.00）"


@pytest.mark.parametrize("model", ["gemini-helium", "gemini-4-neon", "gemini-3.5-flash-lite"])
def test_current_models_think_little_and_get_no_temperature(model) -> None:
    config = GeminiClient("k", model)._build_payload("p", 300)["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "low"}
    assert "temperature" not in config


def test_default_model_matches_config_file() -> None:
    assert AppConfig.from_yaml("configs/config.yaml").gemini.model == AppConfig().gemini.model
