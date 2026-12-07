import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from elliottwaver.cli.daily import intraday_availability
from elliottwaver.cli.main import app
from elliottwaver.config import DataConfig, Settings
from elliottwaver.data import alpaca_provider
from elliottwaver.data.alpaca_provider import AlpacaProvider
from elliottwaver.data.calendar import (
    instrument_bar_window,
    load_calendar,
    parse_as_of,
    session_date_at,
)
from elliottwaver.data.periods import as_weekly, intraday_windows, resample_bundle
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.errors import DataError, InputError, SourceError
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Bar,
    Instrument,
    MarketDataBundle,
    Provenance,
)


@pytest.fixture
def arca_equity():
    values = route_symbol("SPY").model_dump()
    return Instrument.model_validate({**values, "us_equity_calendar": "nyse-arca-23h-v1"})


def utc(value):
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def test_arca_opening_night_belongs_to_monday_after_maintenance(arca_equity):
    monday = date(2026, 12, 7)
    calendar = load_calendar(arca_equity, date(2026, 12, 6), monday)
    maintenance = utc("2026-12-07T01:59")
    overnight_open = utc("2026-12-07T02:00")
    overnight_after_midnight = utc("2026-12-07T07:00")
    assert calendar.dates[0] == monday
    assert calendar.session_at(maintenance) is None
    assert intraday_availability(arca_equity, maintenance, 15) == "CLOSED"
    for stamp in (overnight_open, overnight_after_midnight):
        assert calendar.session_at(stamp) == calendar.session(monday)
        assert session_date_at(arca_equity, stamp) == monday
    assert intraday_availability(arca_equity, overnight_open, 15) == "AWAITING_BAR"
    assert intraday_availability(arca_equity, utc("2026-12-07T02:29"), 15) == "AWAITING_BAR"
    assert intraday_availability(arca_equity, utc("2026-12-07T02:30"), 15) == "AVAILABLE"
    assert calendar.session_at(utc("2026-12-08T01:00")) is None
    assert calendar.session_at(utc("2026-12-08T02:00")).date == date(2026, 12, 8)
    assert calendar.session_at(utc("2026-12-12T02:00")) is None


def test_arca_early_close_and_holiday_reopen(arca_equity):
    christmas_eve = date(2026, 12, 24)
    calendar = load_calendar(arca_equity, christmas_eve, date(2027, 1, 18))
    session = calendar.session(christmas_eve)
    core, post = session.phases[2:]
    assert core.close_at == utc("2026-12-24T18:00")
    assert post.close_at == utc("2026-12-24T22:00")
    assert calendar.session_at(utc("2026-12-25T02:00")) is None
    assert calendar.session_at(utc("2026-12-26T02:00")) is None
    assert calendar.session_at(utc("2026-12-28T02:00")).date == date(2026, 12, 28)
    assert calendar.session_at(utc("2027-01-18T02:00")) is None
    assert calendar.session_at(utc("2027-01-19T02:00")).date == date(2027, 1, 19)
    with pytest.raises(InputError, match="verified exchange calendar"):
        parse_as_of("2026-12-25", arca_equity, utc("2026-12-28T08:00"))


def test_arca_dst_changes_utc_but_preserves_the_new_york_schedule(arca_equity):
    friday, monday = date(2027, 3, 12), date(2027, 3, 15)
    calendar = load_calendar(arca_equity, friday, monday)
    assert calendar.session(friday).open_at == utc("2027-03-12T02:00")
    assert calendar.session(monday).open_at == utc("2027-03-15T01:00")
    assert instrument_bar_window(calendar.session(monday), arca_equity, 15) == (
        utc("2027-03-15T01:00"),
        utc("2027-03-16T00:00"),
        utc("2027-03-16T00:15"),
    )
    now = utc("2027-03-17T09:00")
    assert parse_as_of("2027-03-15", arca_equity, now, 15) == utc("2027-03-16T00:15")
    assert parse_as_of("2027-03-15", route_symbol("SPY"), now, 15) == utc("2027-03-16T04:15")


def test_arca_intraday_grid_restarts_at_each_phase(arca_equity):
    monday = date(2026, 12, 7)
    session = load_calendar(arca_equity, monday, monday).session(monday)
    assert [len(list(intraday_windows(session, step))) for step in (1, 5, 15, 30, 60)] == [
        1380,
        276,
        92,
        46,
        24,
    ]
    hours = list(intraday_windows(session, 60))
    assert Counter(end - start for start, end in hours) == {
        timedelta(hours=1): 22,
        timedelta(minutes=30): 2,
    }
    assert [(start, end) for start, end in hours if end - start < timedelta(hours=1)] == [
        (utc("2026-12-07T14:00"), utc("2026-12-07T14:30")),
        (utc("2026-12-07T20:30"), utc("2026-12-07T21:00")),
    ]


def test_arca_calendar_does_not_extrapolate_outside_published_dates(arca_equity):
    with pytest.raises(DataError, match="outside the published"):
        load_calendar(arca_equity, date(2026, 12, 1), date(2026, 12, 4))
    with pytest.raises(DataError, match="outside the published"):
        load_calendar(arca_equity, date(2028, 12, 20), date(2029, 1, 3))
    clipped = load_calendar(
        arca_equity, date(2028, 12, 20), date(2029, 1, 3), clip_to_coverage=True
    )
    assert clipped.verified_through == date(2028, 12, 31)
    assert clipped.dates[-1] == date(2028, 12, 29)


@pytest.mark.parametrize("symbol", ("SPX", "000688.SH"))
def test_equity_calendar_cannot_be_attached_to_an_index(symbol):
    values = route_symbol(symbol).model_dump()
    assert "us_equity_calendar" not in values
    with pytest.raises(ValidationError, match="requires a New York equity or ETF"):
        Instrument.model_validate({**values, "us_equity_calendar": "nyse-arca-23h-v1"})


@pytest.fixture
def overnight_http(monkeypatch):
    observed = utc("2026-12-07T03:05")
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return observed.astimezone(tz) if tz is not None else observed.replace(tzinfo=None)

    def row(stamp):
        return {"t": stamp, "o": 100, "h": 103, "l": 99, "c": 102, "v": 5}

    class HTTP:
        omit_adjusted = False
        no_price_bars = False
        trade_probe = "unavailable"

        def get_json(self, url, params=None):
            nonlocal observed
            observed += timedelta(seconds=1)
            calls.append(params)
            if params is None:
                assert url.endswith("/assets/SPY")
                return {"id": "spy", "symbol": "SPY", "class": "us_equity", "exchange": "ARCA"}
            if url.endswith("/SPY/trades"):
                assert params["feed"] == "sip" and params["asof"] == "2026-12-07"
                if self.no_price_bars:
                    assert params["start"] == "2026-12-07T02:00:00+00:00"
                    assert params["end"] == "2026-12-07T02:19:00+00:00"
                    if self.trade_probe == "unavailable":
                        raise SourceError("trades subscription unavailable")
                    return {"symbol": "SPY", "trades": [], "next_page_token": None}
                assert params["start"] == "2026-12-07T02:01:00+00:00"
                assert params["end"] == "2026-12-07T02:18:00+00:00"
                if self.trade_probe == "unavailable":
                    raise SourceError("trades subscription unavailable")
                if "page_token" not in params:
                    return {"symbol": "SPY", "trades": [], "next_page_token": "last"}
                stamp = "2026-12-07T02:18:00Z"
                if self.trade_probe in {"active", "excluded", "tape_c_bunched"}:
                    stamp = "2026-12-07T02:03:48.123456789Z"
                flags = {
                    "active": {"z": "A", "c": ["T"]},
                    "excluded": {"z": "A", "c": ["T", "I"]},
                    "tape_c_bunched": {"z": "C", "c": ["B"]},
                }.get(self.trade_probe, {})
                return {"symbol": "SPY", "trades": [{"t": stamp, **flags}], "next_page_token": None}
            assert params["feed"] == "sip"
            assert params["timeframe"] == "1Min"
            assert params["asof"] == "2026-12-07"
            assert params["start"] == "2026-12-07T02:00:00+00:00"
            assert params["end"] == "2026-12-07T02:19:00+00:00"
            if self.no_price_bars:
                return {"bars": {"SPY": []}, "next_page_token": None}
            opening = "2026-12-07T02:00:00Z"
            last = "2026-12-07T02:18:00Z"
            if params["adjustment"] == "all":
                return {
                    "bars": {
                        "SPY": [row(opening)] if self.omit_adjusted else [row(opening), row(last)]
                    }
                }
            if "page_token" not in params:
                return {
                    "bars": {"SPY": [row("2026-12-07T01:50:00Z"), row(opening)]},
                    "next_page_token": "second",
                }
            return {"bars": {"SPY": [row(opening), row(last), row("2026-12-07T02:19:00Z")]}}

    monkeypatch.setattr(alpaca_provider, "datetime", Clock)
    return HTTP(), calls


def test_alpaca_23h_native_minutes_keep_trade_date_expected_gaps_and_page_receipts(
    arca_equity, overnight_http, tmp_path
):
    http, calls = overnight_http
    source = AlpacaProvider(DataConfig(delayed_access_buffer_minutes=15), http=http)
    day = date(2026, 12, 7)
    result = source.fetch(arca_equity, day, day, utc("2026-12-07T02:34"), "1m")
    assert len(calls) == 5
    assert [bar.session_date for bar in result.bars] == [day, day]
    assert [bar.start_at for bar in result.bars] == [
        utc("2026-12-07T02:00"),
        utc("2026-12-07T02:18"),
    ]
    assert len(result.expected_bar_starts) == 19
    assert not result.no_trade_intervals
    assert "US_23H_NO_TRADE_UNVERIFIED" in result.provenance.warnings
    assert [bar.observed_at for bar in result.raw_bars] == [
        utc("2026-12-07T03:05:02"),
        utc("2026-12-07T03:05:03"),
    ]
    assert [bar.observed_at for bar in result.bars] == [utc("2026-12-07T03:05:04")] * 2
    assert result.instrument.instrument_id == "alpaca:spy"
    assert result.provenance.session_profile == "nyse-arca-23h-v1"
    assert result.provenance.feed == "sip"
    store = SnapshotStore(tmp_path)
    assert store.load(store.save(result)) == result
    payload = result.model_dump()
    payload["provenance"]["session_profile"] = "us_rth_open_aligned"
    with pytest.raises(ValidationError, match="inconsistent with snapshot provenance"):
        MarketDataBundle.model_validate(payload)


def test_alpaca_23h_rejects_incomplete_price_pairs_and_unverified_feed(arca_equity, overnight_http):
    http, _ = overnight_http
    http.omit_adjusted = True
    day = date(2026, 12, 7)
    cutoff = utc("2026-12-07T02:34")
    settings = DataConfig(delayed_access_buffer_minutes=15)
    with pytest.raises(DataError, match="minute grids differ"):
        AlpacaProvider(settings, http=http).fetch(arca_equity, day, day, cutoff, "1m")
    with pytest.raises(DataError, match="requires Alpaca SIP"):
        AlpacaProvider(settings, feed="iex", http=http).fetch(arca_equity, day, day, cutoff, "1m")


@pytest.mark.parametrize(
    "trades, count, unverified, excluded",
    [
        ("empty", 17, False, 0),
        ("active", 16, True, 0),
        ("excluded", 17, False, 1),
        ("tape_c_bunched", 16, True, 0),
    ],
)
def test_alpaca_gap_is_empty_only_after_complete_trade_pagination(
    arca_equity, overnight_http, trades, count, unverified, excluded
):
    http, calls = overnight_http
    http.trade_probe = trades
    source = AlpacaProvider(DataConfig(delayed_access_buffer_minutes=15), http=http)
    day = date(2026, 12, 7)
    bundle = source.fetch(arca_equity, day, day, utc("2026-12-07T02:34"), "1m")
    assert len(calls) == 6
    assert len(bundle.bars) == 2
    assert len(bundle.no_trade_intervals) == count
    assert sum(row.excluded_prints for row in bundle.no_trade_intervals) == excluded
    assert bundle.no_trade_intervals[0].start_at == utc("2026-12-07T02:01")
    assert bundle.no_trade_intervals[0].observed_at == utc("2026-12-07T03:05:06")
    assert ("US_23H_NO_TRADE_UNVERIFIED" in bundle.provenance.warnings) is unverified


def test_alpaca_archives_proven_no_price_window_without_an_analysis_snapshot(
    overnight_http, tmp_path
):
    http, calls = overnight_http
    http.no_price_bars = True
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    source = AlpacaProvider(settings.data, http=http)
    request = AnalysisRequest(
        symbol="SPY",
        session="exchange-23h",
        mode="FROZEN_DATA_REPLAY",
        timeframe="1m",
        as_of=utc("2026-12-07T02:34"),
    )
    with pytest.raises(DataError, match="STALE_INTRADAY"):
        fetch_bundle(request, settings, provider=source)
    http.trade_probe = "empty"
    with pytest.raises(DataError, match="US_23H_NO_PRICE_BARS"):
        fetch_bundle(request, settings, provider=source)
    requests = len(calls)
    with pytest.raises(DataError, match="US_23H_NO_PRICE_BARS"):
        fetch_bundle(request, settings, provider=source)
    assert len(calls) == requests
    assert not (tmp_path / "snapshots").exists()
    with closing(sqlite3.connect(tmp_path / "source-cache.sqlite3")) as db:
        assert db.execute(
            "SELECT bars_json, raw_bars_json, json_array_length(empty_json) FROM source_blocks"
        ).fetchall() == [("[]", "[]", 19)]


def test_23h_daily_and_weekly_are_built_from_complete_trade_dates(arca_equity):
    start, end = date(2026, 12, 7), date(2026, 12, 11)
    calendar = load_calendar(arca_equity, start, end)
    bars = tuple(
        Bar(
            start_at=opened,
            end_at=closed,
            available_at=closed + timedelta(minutes=15),
            observed_at=closed + timedelta(minutes=16),
            session_date=session.date,
            open=100 + session.date.day,
            high=104 + session.date.day,
            low=99 + session.date.day,
            close=101 + session.date.day,
            volume=1,
        )
        for session in calendar.sessions
        if start <= session.date <= end
        for opened, closed in intraday_windows(session, 60)
    )
    source = MarketDataBundle(
        timeframe="60m",
        instrument=arca_equity,
        as_of=utc("2026-12-12T01:20"),
        sessions=calendar.dates,
        bars=bars,
        raw_bars=bars,
        expected_bar_starts=tuple(bar.start_at for bar in bars),
        provenance=Provenance(
            provider="fixture",
            feed="sip",
            adjustment="provider_all",
            price_coordinate_id="fixture",
            basis_date=end,
            source_timeframe="60m",
            session_profile="nyse-arca-23h-v1",
            calendar_version=calendar.version,
            fetched_at=bars[-1].observed_at,
            requested_start=start,
            requested_end=end,
        ),
    )
    partial_cutoff = utc("2026-12-12T01:14:59")
    partial = MarketDataBundle.model_validate(
        resample_bundle(source, "1d", as_of=partial_cutoff, buffer_minutes=15)
    )
    assert partial.as_of == partial_cutoff
    assert [bar.session_date.day for bar in partial.bars] == [7, 8, 9, 10]
    with pytest.raises(DataError, match="No complete weeks"):
        resample_bundle(source, "1w", as_of=partial_cutoff, buffer_minutes=15)
    week = MarketDataBundle.model_validate(resample_bundle(source, "1w", buffer_minutes=15))
    assert len(week.bars) == 1
    assert week.bars[0].start_at == utc("2026-12-07T02:00")
    assert week.expected_bar_starts == (utc("2026-12-07T02:00"),)
    assert week.bars[0].end_at == utc("2026-12-12T01:00")
    assert week.bars[0].session_date == end
    assert (week.bars[0].open, week.bars[0].high, week.bars[0].low, week.bars[0].close) == (
        107,
        115,
        106,
        112,
    )
    assert week.bars[0].volume == 120
    assert len(week.daily_context) == 5
    assert week.provenance.aggregation == "1d->1w"


@pytest.mark.parametrize("profile", ("classic_v4", "hierarchical_v1", "classical_v1"))
def test_long_synthetic_23h_daily_and_weekly_snapshots_can_be_analyzed(
    arca_equity, tmp_path, monkeypatch, profile
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.local.yaml").write_text(
        f"analysis:\n  max_analysis_bars: 60\n  engine_profile: {profile}\n"
    )
    start, end = date(2026, 12, 7), date(2028, 3, 3)
    calendar = load_calendar(arca_equity, start, end)
    bars = tuple(
        Bar(
            start_at=session.open_at,
            end_at=session.close_at,
            session_date=session.date,
            available_at=session.close_at + timedelta(minutes=15),
            observed_at=session.close_at + timedelta(minutes=16),
            open=price,
            high=price + 2,
            low=price - 2,
            close=price + 1,
            volume=50,
        )
        for i, session in enumerate(calendar.sessions)
        if start <= session.date <= end
        for price in [100 + abs(i % 67 - 33) + i / 10]
    )
    daily = MarketDataBundle(
        instrument=arca_equity,
        timeframe="1d",
        as_of=bars[-1].observed_at,
        bars=bars,
        raw_bars=bars,
        sessions=calendar.dates,
        provenance=Provenance(
            provider="synthetic_fixture",
            feed="fixture",
            adjustment="none",
            price_coordinate_id="fixture",
            basis_date=end,
            source_timeframe="1m",
            aggregation="1m->1d",
            session_profile="nyse-arca-23h-v1",
            calendar_version=calendar.version,
            fetched_at=bars[-1].observed_at,
            requested_start=start,
            requested_end=end,
        ),
    )
    weekly = as_weekly(daily)
    assert len(weekly.bars) == 65
    assert sum(bar.volume for bar in weekly.bars) == sum(bar.volume for bar in daily.bars)

    cli = CliRunner()
    store = SnapshotStore(Settings().cache.directory)
    for snapshot in (daily, weekly):
        analyzed = cli.invoke(
            app,
            [
                "analyze",
                "SPY",
                "--offline",
                "--format",
                "json",
                "--json",
                "--snapshot",
                store.save(snapshot),
            ],
        )
        assert analyzed.exit_code == 0, (snapshot.timeframe, analyzed.output, analyzed.exception)
        report = json.loads(analyzed.output)
        assert report["timeframe"] == snapshot.timeframe
        assert report["status"] in {"OK", "UNCLEAR", "SEARCH_LIMITED"}
        assert report["last_bar_end_at"] == "2028-03-04T01:00:00Z"
