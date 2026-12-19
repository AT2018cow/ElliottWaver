import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from elliottwaver.cli import main as cli
from elliottwaver.config import Settings
from elliottwaver.data.router import route_symbol
from elliottwaver.data.us_index_series import US_INDEX_SERIES, index_series_status
from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.market import US_INDEX_SYMBOLS
from scripts.probe_us_native_index_yahoo import sample_rows

PAIRS = (
    ("SPX", "SPY", "^GSPC"),
    ("NDX", "QQQ", "^NDX"),
    ("DJI", "DIA", "^DJI"),
    ("RUT", "IWM", "^RUT"),
    ("VIX", "VIXY", "^VIX"),
)


@pytest.mark.parametrize("symbol,tool,yahoo", PAIRS)
def test_native_series_configuration_keeps_independent_symbol_and_clock(symbol, tool, yahoo):
    assert US_INDEX_SERIES.keys() == US_INDEX_SYMBOLS
    settings = Settings(data={"us_index_night_tools": {symbol.lower(): tool.lower()}})
    assert settings.data.us_index_night_tools == {symbol: tool}
    assert settings.computation_hash == Settings().computation_hash
    assert route_symbol(symbol).provider_symbol == yahoo
    assert route_symbol(tool).asset_type == "EQUITY"
    status = index_series_status(symbol, "massive-index", tool)
    assert (status["provider_symbol"], status["price_unit"]) == (f"I:{symbol}", "index_points")
    assert status["out_of_scope_evidence"] == "NOT_CERTIFIED"
    assert status["reference_etf"] == tool
    assert status["reference_role"] == (
        "VOLATILITY_FUTURES" if symbol == "VIX" else "INDEX_TRACKER"
    )
    if symbol == "VIX":
        assert status["publisher_windows_et"][0] == ("03:15:00", "09:25:00")
        assert status["intraday_analysis_scope"] == "REGULAR_ONLY"
    if symbol == "NDX":
        assert set(status["other_publisher_series"]) == {"QMI", "QIV"}


@pytest.mark.parametrize("pairs", ({"SPX": "SPX"}, {"RUT": "SPY"}, {"QMI": "QQQ"}))
def test_unregistered_cross_series_config_is_rejected(pairs):
    with pytest.raises(ValidationError, match="unregistered US index/reference ETF pair"):
        Settings(data={"us_index_night_tools": pairs})


def test_doctor_separates_publication_hours_from_local_account_evidence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("config.yaml").write_text("data:\n  us_index_night_tools: {VIX: VIXY}\n")
    result = CliRunner().invoke(cli.app, ["doctor", "--market", "US"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["network_smoke"] == "NOT_RUN"
    assert report["us_native_index_series"]["VIX"]["publisher_windows_et"][1][-1] == "16:15:00"
    assert report["us_native_index_series"]["VIX"]["intraday_analysis_scope"] == "UNCONFIGURED"
    assert report["us_native_index_series"]["VIX"]["reference_etf"] == "VIXY"


def test_native_sample_does_not_count_null_ohlc_timestamps_as_evidence():
    zone = ZoneInfo("America/New_York")
    at = (datetime(2026, 12, 4, 3, 15, tzinfo=zone), datetime(2026, 12, 4, 16, 15, tzinfo=zone))
    payload = {
        "chart": {
            "result": [
                {
                    "meta": {"symbol": "^VIX", "instrumentType": "INDEX", "dataGranularity": "1m"},
                    "timestamp": [int(stamp.timestamp()) for stamp in at],
                    "indicators": {
                        "quote": [
                            {field: [20.0, None] for field in ("open", "high", "low", "close")}
                        ]
                    },
                }
            ]
        }
    }
    evidence = sample_rows(payload, "^VIX")["sessions_et"]["2026-12-04"]
    assert evidence["price_rows"] == evidence["without_ohlc_rows"] == 1
    assert evidence["starts_before_0930"] == 1 and evidence["starts_at_or_after_1600"] == 0
    with pytest.raises(ValueError, match="unexpected ticker"):
        sample_rows(payload, "^GSPC")


@pytest.mark.parametrize("native_failure", (False, True))
def test_one_symbol_runs_distinct_briefs_at_night_without_sharing_state(
    tmp_path, monkeypatch, native_failure
):
    monkeypatch.chdir(tmp_path)
    Path("config.yaml").write_text("data:\n  us_feed: iex\n  us_index_night_tools: {SPX: SPY}\n")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 6, 22, 0, tzinfo=ZoneInfo("America/New_York")).astimezone(tz)

    monkeypatch.setattr(cli, "datetime", Clock)
    monkeypatch.setattr(cli, "render_brief_summary", lambda *_a, **_k: None)
    monkeypatch.setattr(cli, "budget_reading", lambda *_a: None)
    monkeypatch.setattr(cli, "waiting_for_cn_index_daily", lambda *_a: None)
    calls = []

    def run(symbol, *, timeframe, settings, session, feed, **kwargs):
        calls.append((symbol, timeframe, settings.data.us_index_feed, session, feed))
        if symbol == "SPX" and (native_failure or kwargs.get("recap")):
            raise DataError("fixture index unavailable")
        if symbol == "SPY" and not native_failure:
            raise SourceError("fixture SIP unavailable")
        return SimpleNamespace(
            brief=SimpleNamespace(status="OK", us_equity_calendar=None), source=None
        ), None

    monkeypatch.setattr(cli, "_run_brief_core", run)
    result = CliRunner().invoke(cli.app, ["SPX"])
    assert result.exit_code == (3 if native_failure else 0), result.output
    assert calls == [
        ("SPY", "1d", "yahoo-index", "exchange-23h", "sip"),
        ("SPY", "15m", "yahoo-index", "exchange-23h", "sip"),
        ("SPX", "1d", "yahoo-index", None, None),
        ("SPX", "15m", "yahoo-index", None, None),
    ]
    assert "等待下一条同系列行情" in result.stdout
    assert "不替代 SPX 点位" in result.stdout
    assert result.stdout.count("报告入口 · reports/SPX/index.html") == 1
    entry = Path("reports/SPX/index.html").read_text()
    assert "独立夜盘参考 · SPY" in entry and "暂无可核验" in entry
    assert "elliottwaver history SPY --session exchange-23h" in entry
