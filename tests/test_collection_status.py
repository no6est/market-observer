"""Tests that collection failures are visible in the daily report."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import feedparser
import pandas as pd
import pytest
import requests
import yaml
from typer.testing import CliRunner

from app.__main__ import _build_collection_status, _run_collectors, cli
from app.collectors.community import collect_hackernews, collect_reddit
from app.collectors.rss import collect_rss
from app.config import AppConfig, RSSFeed
from app.database import Database


def _frame(closes: list[float | None]) -> pd.DataFrame:
    """Daily bars ending yesterday: finished, and inside DB query windows."""
    end = pd.Timestamp.now(tz="America/New_York").normalize() - pd.Timedelta(days=1)
    idx = pd.date_range(end=end, periods=len(closes), freq="D")
    return pd.DataFrame(
        {"Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": 1000},
        index=idx, dtype=float,
    )


def _patch_prices(frames: dict):
    """Patch yfinance; a value may be a frame or an exception to raise."""
    def ticker(name):
        value = frames[name]
        if isinstance(value, Exception):
            return MagicMock(history=MagicMock(side_effect=value))
        return MagicMock(history=MagicMock(return_value=value))
    return patch("app.collectors.price.yf.Ticker", side_effect=ticker)


def _http_error(code: int) -> requests.HTTPError:
    return requests.HTTPError("secret-url", response=SimpleNamespace(status_code=code))


@pytest.fixture
def config(tmp_path) -> AppConfig:
    """Config with prices only, so tests never touch the network."""
    return AppConfig(
        tickers=["AAA", "BBB"],
        rss_feeds=[],
        reddit={"subreddits": []},
        hackernews={"enabled": False},
        database={"path": str(tmp_path / "test.db")},
        report={"output_dir": str(tmp_path / "reports")},
    )


def _run_daily(config: AppConfig, tmp_path) -> tuple[str, str]:
    """Run the real daily command; return (report, console output)."""
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config.model_dump()), encoding="utf-8")
    result = CliRunner().invoke(cli, ["run-daily", "--config", str(path), "--date", "2026-12-31"])
    assert result.exit_code == 0, result.output
    report = tmp_path / "reports" / "2026-12-31_structural.md"
    return report.read_text(encoding="utf-8"), result.output


def _price_status(config: AppConfig) -> dict:
    db = Database(config.database_path)
    collected = _run_collectors(config)
    db.insert_price_data(collected["price_data"])
    return _build_collection_status(config, collected, db)[0]


class TestDailyReport:
    def test_filings_reach_the_hypotheses_but_not_the_db(self, config, tmp_path) -> None:
        config.sec_filings.ciks = {"AAA": 1}
        filing = {"source": "SEC", "url": "https://www.sec.gov/1", "title": "AAA", "summary": None}
        with _patch_prices({"AAA": _frame([1.0, 2.0]), "BBB": _frame([1.0, 2.0])}), \
                patch("app.collectors.filings.collect_filings", return_value=[filing]), \
                patch("app.enrichers.hypothesis.generate_hypotheses", return_value=[]) as generate:
            report, _ = _run_daily(config, tmp_path)
        assert generate.call_args.args[1] == [filing]
        assert "| SEC開示 | 正常 | 1件 |" in report
        assert Database(config.database_path).get_recent_articles(hours=24) == []

    def test_total_price_failure_is_visible(self, config, tmp_path) -> None:
        with patch("app.collectors.price.create_price_collector", side_effect=RuntimeError("x")):
            report, output = _run_daily(config, tmp_path)
        assert "| 価格 | **取得できず** | 0/2銘柄<br>AAA, BBB: データを読み取れなかった、保存済みの価格なし |" in report
        assert "**注意**" in report
        assert report.index("データ収集状況") < report.index("構造インパクトランキング")
        assert "収集に欠けあり" in output

    def test_success_has_no_warning(self, config, tmp_path) -> None:
        with _patch_prices({"AAA": _frame([1.0, 2.0]), "BBB": _frame([1.0, 2.0])}):
            report, output = _run_daily(config, tmp_path)
        assert "| 価格 | 正常 | 2/2銘柄" in report
        assert "**注意**" not in report
        assert "収集に欠けあり" not in output


class TestPriceGaps:
    def test_single_ticker_failure(self, config) -> None:
        with _patch_prices({"AAA": _frame([1.0, 2.0]), "BBB": ValueError("x")}):
            status = _price_status(config)
        assert status["status"] == "一部取得できず"
        assert "BBB: データを読み取れなかった" in status["detail"]
        assert "AAA" not in status["detail"]

    def test_empty_response_names_stored_date(self, config) -> None:
        frame = _frame([1.0, 2.0])
        with _patch_prices({"AAA": frame, "BBB": frame}):
            _price_status(config)
        with _patch_prices({"AAA": frame, "BBB": pd.DataFrame()}):
            status = _price_status(config)
        day = frame.index[-1].strftime("%Y-%m-%d")
        assert f"BBB: 応答が空、保存済みの{day}まで使用" in status["detail"]

    @pytest.mark.parametrize("short", [_frame([1.0, None]), _frame([1.0, 2.0]).iloc[:1]])
    def test_missing_latest_close(self, config, short) -> None:
        """Both a NaN close and an absent newest bar are reported."""
        with _patch_prices({"AAA": _frame([1.0, 2.0]), "BBB": short}):
            status = _price_status(config)
        last, prev = (d.strftime("%Y-%m-%d") for d in _frame([1.0, 2.0]).index[::-1])
        assert status["status"] == "一部取得できず"
        assert f"BBB: {last}の終値が欠損、保存済みの{prev}まで使用" in status["detail"]


class TestCollectorFailures:
    def test_reddit_http_status_without_message(self) -> None:
        failures: dict[str, str] = {}
        with patch("app.collectors.community.fetch_json", side_effect=_http_error(403)):
            assert collect_reddit(["stocks"], failures=failures) == []
        assert failures == {"r/stocks": "アクセスを拒否された"}

    def test_hackernews_list_and_item_failures(self) -> None:
        failures: dict[str, str] = {}
        with patch("app.collectors.community.fetch_json", side_effect=_http_error(500)):
            collect_hackernews(failures=failures)
        assert failures == {"記事一覧": "相手側の障害"}

        failures = {}
        item = {"type": "story", "score": 50, "title": "t", "time": 0}
        with patch("app.collectors.community.fetch_json",
                   side_effect=[[1, 2], item, _http_error(500)]):
            assert len(collect_hackernews(failures=failures)) == 1
        assert failures == {"個別記事": "2件中1件を取得できず"}

    @pytest.mark.parametrize("parsed, reason", [
        ({"bozo": 1, "bozo_exception": ValueError("x"), "entries": []}, "データを読み取れなかった"),
        ({"bozo": 0, "entries": []}, "応答は正常だが0件"),
    ])
    def test_rss(self, parsed, reason) -> None:
        failures: dict[str, str] = {}
        with patch("app.collectors.rss.fetch_url"), \
                patch("app.collectors.rss.feedparser.parse",
                      return_value=feedparser.FeedParserDict(parsed)):
            assert collect_rss([RSSFeed(name="F", url="http://x")], failures=failures) == []
        assert failures == {"F": reason}

    def test_rss_http_error(self) -> None:
        failures: dict[str, str] = {}
        with patch("app.collectors.rss.fetch_url", side_effect=_http_error(404)):
            collect_rss([RSSFeed(name="F", url="http://x")], failures=failures)
        assert failures == {"F": "配信先が見つからない"}
