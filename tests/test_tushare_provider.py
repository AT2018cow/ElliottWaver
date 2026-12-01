from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from elliottwaver.config import DataConfig, Settings
from elliottwaver.data import tushare_provider
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.source_cache import SourceBlockStore
from elliottwaver.data.tushare_provider import TushareProvider
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle

AS_OF = datetime(2024, 6, 3, 15, 5, tzinfo=ZoneInfo("Asia/Shanghai"))


def _minute_rows(symbol: str) -> list[dict]:
    times = ("10:30:00", "11:30:00", "14:00:00", "15:00:00")
    return [
        {
            "ts_code": symbol,
            "trade_time": f"2024-06-03 {moment}",
            "open": 100.0 + index,
            "high": 101.0 + index,
            "low": 99.0 + index,
            "close": 100.5 + index,
            "vol": 1000.0 + index,
            "amount": 100000.0 + index,
        }
        for index, moment in enumerate(times)
    ]


class FakeTushare(TushareProvider):
    def __init__(self, feed: str):
        super().__init__(DataConfig(cn_index_intraday_feed="tushare-cn-index"), feed=feed)

    def _request(self, api_name: str, params: dict, fields: str) -> list[dict]:
        if api_name == "idx_mins":
            return _minute_rows("000300.SH")
        if api_name == "stock_mins":
            return _minute_rows("600519.SH")
        if api_name == "adj_factor":
            return [{"ts_code": "600519.SH", "trade_date": "20240603", "adj_factor": 1.0}]
        raise AssertionError(api_name)


def test_tushare_index_60m_builds_four_completed_windows():
    provider = FakeTushare("tushare-cn-index")
    bundle = provider.fetch(
        route_symbol("000300.SH"), date(2024, 6, 3), date(2024, 6, 3), AS_OF, timeframe="60m"
    )
    assert len(bundle.bars) == 4
    assert [bar.start_at.hour for bar in bundle.bars] == [1, 2, 5, 6]
    assert bundle.provenance.feed == "tushare-cn-index"
    assert bundle.provenance.source_timeframe == "60m"
    assert bundle.provenance.adjustment == "none"
    assert bundle.provenance.coverage_start == date(2024, 6, 3)
    assert bundle.expected_bar_starts[-1] == bundle.bars[-1].start_at


def test_tushare_request_and_parse_respect_explicit_historical_end(monkeypatch):
    provider = FakeTushare("tushare-cn-index")
    rows = _minute_rows("000300.SH")
    future = [
        dict(row, trade_time=row["trade_time"].replace("2024-06-03", "2024-06-04")) for row in rows
    ]

    def response(endpoint, params, fields):
        assert params["end_date"] == "2024-06-03 15:00:00"
        return [*rows, *future]

    monkeypatch.setattr(provider, "_request", response)
    cutoff = datetime(2024, 6, 4, 16, tzinfo=ZoneInfo("Asia/Shanghai"))
    day = date(2024, 6, 3)
    bundle = provider.fetch(route_symbol("000300.SH"), day, day, cutoff, "60m")
    assert len(bundle.bars) == 4 and {bar.session_date for bar in bundle.bars} == {day}


def test_tushare_equity_60m_applies_basis_date_factors():
    provider = FakeTushare("tushare-cn-equity")
    bundle = provider.fetch(
        route_symbol("600519.SH"), date(2024, 6, 3), date(2024, 6, 3), AS_OF, timeframe="60m"
    )
    assert bundle.provenance.feed == "tushare-cn-equity"
    assert bundle.provenance.adjustment == "basis_date_qfq"
    assert bundle.factors
    assert [bar.bar_id for bar in bundle.bars] == [bar.bar_id for bar in bundle.raw_bars]


@pytest.mark.parametrize("moment", ["12:30:00", "10:31:00", "14:30:00"])
def test_tushare_rejects_an_extra_completed_interval_before_caching(monkeypatch, tmp_path, moment):
    settings = Settings(
        cache={"directory": tmp_path},
        analysis={"history_years": 1},
        data={"cn_index_intraday_feed": "tushare-cn-index"},
    )
    provider = FakeTushare("tushare-cn-index")
    rows = _minute_rows("000300.SH")
    rows.append({**rows[0], "trade_time": f"2024-06-03 {moment}", "high": 180.0})
    monkeypatch.setattr(provider, "_request", lambda *args: rows)
    request = AnalysisRequest(symbol="000300.SH", as_of=AS_OF, timeframe="60m")
    with pytest.raises(DataError, match="TUSHARE_OFF_SESSION_INTERVAL"):
        fetch_bundle(request, settings, provider=provider)
    assert not list(tmp_path.rglob("manifest.json"))


def test_tushare_factor_version_is_only_live_after_it_is_received(monkeypatch, tmp_path):
    def tick(minute):
        return datetime(2024, 6, 4, 2, minute, tzinfo=UTC)

    class Clock(datetime):
        current = tick(31)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    old, today = date(2024, 6, 3), date(2024, 6, 4)

    def response(endpoint, params, fields):
        if endpoint == "stock_mins":
            return [
                {**_minute_rows("600519.SH")[0], "close": 100, "trade_time": f"{day} 10:30:00"}
                for day in (old, today)
            ]
        assert endpoint == "adj_factor"
        Clock.current = tick(45)
        return [
            {"ts_code": "600519.SH", "trade_date": str(day), "adj_factor": value}
            for day, value in ((old, 1), (today, 2))
        ]

    provider = FakeTushare("tushare-cn-equity")
    monkeypatch.setattr(provider, "_request", response)
    monkeypatch.setattr(tushare_provider, "datetime", Clock)
    source = provider.fetch(route_symbol("600519.SH"), old, today, tick(30), "60m")
    store = SnapshotStore(tmp_path)
    source = store.load(store.save(source))
    assert source.raw_bars[0].observed_at == tick(31)
    assert source.bars[0].observed_at == source.provenance.fetched_at == tick(45)
    assert {point.known_at for point in source.factors} == {tick(45)}
    request = AnalysisRequest(symbol="600519.SH", as_of=tick(30), timeframe="60m")
    for cutoff in (tick(35), tick(45) - timedelta(microseconds=1)):
        with pytest.raises(DataError, match="No completed available bars"):
            prepare_bundle(request.model_copy(update={"evidence_as_of": cutoff}), source)
    live = prepare_bundle(request.model_copy(update={"evidence_as_of": tick(45)}), source)
    frozen = prepare_bundle(request.model_copy(update={"mode": "FROZEN_DATA_REPLAY"}), source)
    assert live.raw_bars[0].close == 100
    assert live.bars[0].close == frozen.bars[0].close == 50
    assert live.bars[0].observed_at == tick(45)

    blocks = SourceBlockStore(tmp_path)
    key = "tushare-test-factor-receipt"
    blocks.store_bundle(
        key,
        source,
        source_timeframe="60m",
        session_profile=source.provenance.session_profile,
        parser_version=source.provenance.parser_version,
        calendar_version=source.provenance.calendar_version,
    )
    reassembled = blocks.assemble(
        key,
        instrument=source.instrument,
        calendar=load_calendar(source.instrument, old, today),
        timeframe="60m",
        source_timeframe="60m",
        as_of=tick(30),
        start=old,
        end=today,
        buffer_minutes=0,
    )
    assert reassembled is not None
    assert reassembled.bars[0].observed_at == tick(45)
    with pytest.raises(DataError, match="No completed available bars"):
        prepare_bundle(request.model_copy(update={"evidence_as_of": tick(35)}), reassembled)
    repeated = source.model_copy(
        update={
            "factors": tuple(p.model_copy(update={"known_at": tick(49)}) for p in source.factors)
        }
    )
    later = prepare_bundle(request.model_copy(update={"evidence_as_of": tick(49)}), repeated)
    assert later.bars[0].observed_at == tick(49)
    assert later.provenance.price_coordinate_id == live.provenance.price_coordinate_id

    legacy = source.model_copy(
        update={"provenance": source.provenance.model_copy(update={"parser_version": "tushare-v2"})}
    )
    with pytest.raises(DataError, match="SOURCE_RECEIPT_UNVERIFIED"):
        prepare_bundle(request.model_copy(update={"evidence_as_of": tick(45)}), legacy)
    assert (
        prepare_bundle(request.model_copy(update={"mode": "FROZEN_DATA_REPLAY"}), legacy)
        .bars[0]
        .close
        == 50
    )


def test_workflow_routes_cn_index_intraday_to_configured_tushare_feed(tmp_path):
    settings = Settings(
        cache={"directory": tmp_path},
        analysis={"history_years": 1},
        data={"cn_index_intraday_feed": "tushare-cn-index"},
    )
    request = AnalysisRequest(symbol="000300.SH", as_of=AS_OF, timeframe="60m")
    provider = FakeTushare("tushare-cn-index")
    bundle = fetch_bundle(request, settings, provider=provider)
    assert bundle.timeframe == "60m"
    assert bundle.provenance.feed == "tushare-cn-index"
    assert bundle.bars[-1].session_date == date(2024, 6, 3)


@pytest.mark.parametrize(
    "endpoint,symbol,feed",
    [
        ("idx_mins", "000300.SH", "tushare-cn-index"),
        ("stock_mins", "600519.SH", "tushare-cn-equity"),
        ("adj_factor", "600519.SH", "tushare-cn-equity"),
    ],
)
@pytest.mark.parametrize("wrong_code", ["000001.SH", None])
def test_tushare_requires_the_requested_code_on_every_row(
    monkeypatch, endpoint, symbol, feed, wrong_code
):
    provider = FakeTushare(feed)
    request = provider._request

    def bad_identity(api_name, params, fields):
        rows = request(api_name, params, fields)
        if api_name == endpoint:
            rows[-1]["ts_code"] = wrong_code
        return rows

    monkeypatch.setattr(provider, "_request", bad_identity)
    day = date(2024, 6, 3)
    with pytest.raises(DataError, match=f"ASSET_IDENTITY_MISMATCH: Tushare {endpoint}"):
        provider.fetch(route_symbol(symbol), day, day, AS_OF, timeframe="60m")
