import csv
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

import elliottwaver.brief as brief_module
from elliottwaver.brief import build_brief, compare_decisions
from elliottwaver.cli.daily import intraday_availability
from elliottwaver.cli.main import _anchor, app
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar, parse_as_of
from elliottwaver.data.continuous_adapters import Candle, CoinbaseAdapter, candle_span
from elliottwaver.data.periods import background_bundle, intraday_windows
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.router import configured_instrument
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.engine.span_selector import select_anchor_details
from elliottwaver.errors import DataError, InputError, SourceError
from elliottwaver.evaluation.events import EVENT_SPECS
from elliottwaver.evaluation.outcomes import (
    evaluate_outlook_event,
    intraday_outlook_window,
    outlook_window,
)
from elliottwaver.history import HistoryStore
from elliottwaver.outlook import _periods
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.outlook import OutlookCase, OutlookCondition
from elliottwaver.schemas.wave import LevelCondition
from elliottwaver.service import prepare_bundle
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.report_index import report_entry, write_report_index

SYMBOL = "DEMO-24H"


def at(day, hour=0, minute=0):
    return datetime(2025, 1, day, hour, minute, tzinfo=UTC)


def settings_values(tmp_path, **spec):
    return {
        "cache": {"directory": str(tmp_path / "cache")},
        "output": {"directory": str(tmp_path / "reports"), "formats": ["md"]},
        "analysis": {"history_years": 1},
        "continuous_instruments": {
            SYMBOL: {
                "adapter": "csv",
                "venue": "TEST_VENUE",
                "product": "X/Q",
                "quote_currency": "USD",
                "tick_size": 0.01,
                "options": {"path": str(tmp_path / "prices.csv"), "timeframe": "15m"},
                **spec,
            },
        },
    }


def write_prices(path, starts):
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["start_at", "open", "high", "low", "close", "volume"])
        for i, stamp in enumerate(starts):
            part = i % 28
            price = 100 + min(part, 28 - part) / 2 + i / 180
            writer.writerow([stamp.isoformat(), price, price + 0.25, price - 0.25, price + 0.1, ""])


def test_offset_calendar_sunday_close_and_known_closure(tmp_path):
    settings = Settings(
        **settings_values(
            tmp_path,
            calendar={"day_start_utc_hour": 4, "delay_seconds": 90, "closed_dates": ["2025-01-08"]},
        )
    )
    instrument = configured_instrument(SYMBOL, settings.continuous_instruments)
    calendar = load_calendar(instrument, date(2025, 1, 6), date(2025, 1, 12))
    assert calendar.session(date(2025, 1, 12)).close_at == at(13, 4)
    assert date(2025, 1, 11) in calendar.dates
    assert date(2025, 1, 8) not in calendar.dates
    assert parse_as_of("2025-01-12", instrument, at(15)) == at(13, 4, 1) + timedelta(seconds=30)

    starts = [
        at(6, 4) + i * timedelta(minutes=15)
        for i in range(7 * 96)
        if not at(8, 4) <= at(6, 4) + i * timedelta(minutes=15) < at(9, 4)
    ]
    write_prices(tmp_path / "prices.csv", starts)
    cutoff = at(13, 4, 2)
    request = AnalysisRequest(
        symbol=SYMBOL, as_of=cutoff, timeframe="1w", mode="FROZEN_DATA_REPLAY"
    )
    weekly = fetch_bundle(request, settings)
    assert (weekly.bars[-1].start_at, weekly.bars[-1].end_at) == (at(6, 4), at(13, 4))
    assert weekly.bars[-1].session_date == date(2025, 1, 12)
    assert len(weekly.daily_context) == 6
    assert weekly.bars[-1].volume is None
    assert weekly.bars[-1].observed_at > cutoff
    with pytest.raises(InputError, match="historical files"):
        prepare_bundle(request.model_copy(update={"mode": "LIVE"}), weekly)
    hourly = fetch_bundle(request.model_copy(update={"timeframe": "60m"}), settings)
    daily_background = background_bundle(hourly, "1d", as_of=cutoff)
    assert daily_background.provenance.aggregation == "60m->1d"
    assert len(daily_background.bars) == 6

    # An unexpected missing Sunday child invalidates the whole week.
    write_prices(tmp_path / "prices.csv", [x for x in starts if x != at(12, 5)])
    with pytest.raises(DataError, match="complete weeks"):
        fetch_bundle(request, settings)


def test_missing_and_open_intraday_slots_are_distinguished(tmp_path):
    settings = Settings(**settings_values(tmp_path))
    write_prices(tmp_path / "prices.csv", [at(11, 0, minute) for minute in (0, 30, 45)])
    request = AnalysisRequest(
        symbol=SYMBOL, as_of=at(11, 0, 52), timeframe="15m", mode="FROZEN_DATA_REPLAY"
    )
    source = fetch_bundle(request, settings)
    assert source.bars[-1].end_at == at(11, 0, 45)
    assert missing_intervals(source) == (at(11, 0, 15),)
    assert source.bars[0].volume is None
    assert (
        source.snapshot_id
        == SnapshotStore(settings.cache.directory).load(source.snapshot_id).snapshot_id
    )
    with pytest.raises(InputError, match="identity"):
        prepare_bundle(request.model_copy(update={"symbol": "AAPL"}), source)


def test_merged_and_bounded_utc_halts_across_session_boundary(tmp_path):
    settings = Settings(
        **settings_values(
            tmp_path,
            calendar={
                "planned_halts": [
                    {"start_at": at(7, 23, 50), "end_at": at(8, 0, 8)},
                    {"start_at": at(9), "end_at": at(10)},
                ],
                "recurring_halts": [
                    {
                        "start_utc": "23:55",
                        "end_utc": "00:20",
                        "weekdays": [1],
                        "effective_from": "2025-01-07",
                        "effective_through": "2025-01-07",
                    }
                ],
            },
        )
    )
    instrument = configured_instrument(SYMBOL, settings.continuous_instruments)
    calendar = load_calendar(instrument, date(2025, 1, 7), date(2025, 1, 15))
    assert tuple(intraday_windows(calendar.session(date(2025, 1, 7)), 15))[-1] == (
        at(7, 23, 45),
        at(7, 23, 50),
    )
    assert next(intraday_windows(calendar.session(date(2025, 1, 8)), 15)) == (
        at(8, 0, 20),
        at(8, 0, 30),
    )
    assert date(2025, 1, 9) not in calendar.dates
    assert calendar.session(date(2025, 1, 15)).active_segments is None
    assert intraday_availability(instrument, at(10), 0) == "AWAITING_BAR"
    assert intraday_availability(instrument, at(10, 0, 15), 0) == "AVAILABLE"
    assert intraday_availability(instrument, at(15), 0) == "AVAILABLE"
    with pytest.raises(InputError, match="declared closed"):
        parse_as_of("2025-01-09", instrument, at(15))


def test_minute_aggregation_and_outlook_share_a_clipped_grid(tmp_path):
    settings = Settings(
        **settings_values(
            tmp_path,
            calendar={"planned_halts": [{"start_at": at(11, 0, 7), "end_at": at(11, 0, 20)}]},
            options={"path": str(tmp_path / "prices.csv"), "timeframe": "1m"},
        )
    )
    request = AnalysisRequest(
        symbol=SYMBOL, as_of=at(11, 0, 45), timeframe="15m", mode="FROZEN_DATA_REPLAY"
    )
    starts = [at(11, 0, m) for m in range(45) if not 7 <= m < 20]
    write_prices(tmp_path / "prices.csv", starts)
    complete = fetch_bundle(request, settings)
    assert [(b.start_at, b.end_at) for b in complete.bars] == [
        (at(11), at(11, 0, 7)),
        (at(11, 0, 20), at(11, 0, 30)),
        (at(11, 0, 30), at(11, 0, 45)),
    ]
    assert not missing_intervals(complete)
    prior = prepare_bundle(request.model_copy(update={"as_of": at(11, 0, 7)}), complete)
    periods, _, _ = _periods(prior, date(2025, 1, 11), "15m")
    assert periods[0].start_at == at(11, 0, 20)
    assert periods[0].end_at == at(11, 0, 30)
    observed = intraday_outlook_window(complete, date(2025, 1, 11), periods, 2)
    assert observed.bars[0].high == complete.bars[1].high

    write_prices(tmp_path / "prices.csv", [stamp for stamp in starts if stamp != at(11, 0, 21)])
    missing = fetch_bundle(request, settings)
    assert missing_intervals(missing) == (at(11, 0, 20),)
    observed = intraday_outlook_window(missing, date(2025, 1, 11), periods, 2)
    assert observed.bars[0] is None
    assert observed.bars[1] is not None


def test_reopen_waits_for_usable_bar_then_checks_freshness(tmp_path):
    class LiveAdapter:
        native_timeframes = ("15m",)
        parser_version = "halt-fixture-v1"
        historical_only = False
        starts = [at(11)]

        def candles(self, timeframe, start, end):
            for stamp in self.starts:
                if start <= stamp < end:
                    yield Candle(stamp, 100, 102, 99, 101, at(11, 0, 47))

    settings = Settings(
        **settings_values(
            tmp_path,
            adapter="fixture",
            source_id="fixture-market-v1",
            options={},
            calendar={
                "delay_seconds": 90,
                "planned_halts": [{"start_at": at(11, 0, 15), "end_at": at(11, 0, 30)}],
            },
        )
    )
    instrument = configured_instrument(SYMBOL, settings.continuous_instruments)
    assert intraday_availability(instrument, at(11, 0, 15), 0) == "CLOSED"
    assert intraday_availability(instrument, at(11, 0, 30), 0) == "AWAITING_BAR"
    assert intraday_availability(instrument, at(11, 0, 46), 0) == "AWAITING_BAR"
    assert intraday_availability(instrument, at(11, 0, 47), 0) == "AVAILABLE"
    request = AnalysisRequest(symbol=SYMBOL, as_of=at(11, 0, 47), timeframe="15m")
    adapter = LiveAdapter()
    with pytest.raises(DataError, match="STALE_CONTINUOUS"):
        fetch_bundle(request, settings, provider=adapter)
    adapter.starts.append(at(11, 0, 30))
    result = fetch_bundle(request, settings, provider=adapter)
    assert result.expected_bar_starts == (at(11), at(11, 0, 30))
    assert result.bars[-1].observed_at == at(11, 0, 47)


def test_native_clipped_bar_requires_exact_end_and_daily_keeps_its_close(tmp_path):
    path = tmp_path / "prices.csv"
    settings = Settings(
        **settings_values(
            tmp_path,
            calendar={
                "planned_halts": [
                    {"start_at": at(11, 0, 7), "end_at": at(11, 0, 20)},
                    {"start_at": at(11, 1), "end_at": at(12)},
                ]
            },
        )
    )
    starts = [at(11), at(11, 0, 20), at(11, 0, 30), at(11, 0, 45)]
    ends = [at(11, 0, 7), at(11, 0, 30), at(11, 0, 45), at(11, 1)]

    def write_rows(ends):
        with path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["start_at", "end_at", "open", "high", "low", "close", "volume"])
            for start, end in zip(starts, ends, strict=True):
                writer.writerow([start.isoformat(), end.isoformat(), 100, 102, 99, 101, 2])

    write_rows([at(11, 0, 15), *ends[1:]])
    request = AnalysisRequest(
        symbol=SYMBOL, as_of=at(12), timeframe="1d", mode="FROZEN_DATA_REPLAY"
    )
    with pytest.raises(DataError, match="off the configured"):
        fetch_bundle(request, settings)
    write_rows(ends)
    daily = fetch_bundle(request, settings)
    assert daily.bars[-1].end_at == daily.bars[-1].usable_at == at(12)
    assert daily.bars[-1].volume == 8
    with pytest.raises(DataError, match="no 1d bars|No completed continuous"):
        fetch_bundle(request.model_copy(update={"as_of": at(11, 23)}), settings)


def test_non_monday_week_flows_through_forecast_windows_and_settlement(tmp_path):
    settings = Settings(
        **settings_values(
            tmp_path,
            calendar={"day_start_utc_hour": 4, "week_start": 6},
            options={"path": str(tmp_path / "prices.csv"), "timeframe": "1d"},
        )
    )
    write_prices(tmp_path / "prices.csv", [at(day, 4) for day in range(12, 26)])
    request = AnalysisRequest(
        symbol=SYMBOL, as_of=at(26, 4), timeframe="1w", mode="FROZEN_DATA_REPLAY"
    )
    weekly = fetch_bundle(request, settings)
    first = prepare_bundle(request.model_copy(update={"as_of": at(19, 4)}), weekly)
    assert (first.bars[-1].start_at, first.bars[-1].end_at) == (at(12, 4), at(19, 4))
    periods, _, _ = _periods(first, date(2025, 1, 18), "1w")
    assert periods[0].start_at == at(19, 4)
    assert periods[0].end_at == at(26, 4)
    assert periods[0].end_session == date(2025, 1, 25)
    settled = outlook_window(
        weekly,
        date(2025, 1, 18),
        periods,
        1,
        outcome_as_of=date(2025, 1, 25),
        audit_conditions=True,
    )
    assert settled.bars[0] == weekly.bars[-1]


@pytest.mark.parametrize(("timeframe", "end_day", "next_end_day"), [("1d", 13, 14), ("1w", 19, 26)])
def test_opening_halt_delays_first_trade_without_losing_daily_or_weekly_evidence(
    tmp_path, timeframe, end_day, next_end_day
):
    opens, resume = at(13), at(13, 1)
    settings = Settings(
        **settings_values(
            tmp_path,
            calendar={"planned_halts": [{"start_at": opens, "end_at": resume}]},
            options={"path": str(tmp_path / "prices.csv"), "timeframe": "1d"},
        )
    )
    write_prices(tmp_path / "prices.csv", [at(day) for day in range(6, 27)])
    req = AnalysisRequest(
        symbol=SYMBOL, as_of=at(27), timeframe=timeframe, mode="FROZEN_DATA_REPLAY"
    )
    source = fetch_bundle(req, settings)
    previous = prepare_bundle(req.model_copy(update={"as_of": opens}), source)
    day = date(2025, 1, 12)
    for issued, expected in (
        (opens, end_day),
        (at(13, 0, 10), end_day),
        (resume, end_day),
        (resume + timedelta(seconds=1), next_end_day),
    ):
        periods, _, _ = _periods(previous, day, timeframe, issued)
        assert periods[0].end_session == date(2025, 1, expected)
        if expected == end_day:
            assert periods[0].start_at == resume
    periods, _, _ = _periods(previous, day, timeframe, at(13, 0, 10))
    result = outlook_window(source, day, periods, 1, audit_conditions=True)
    (bar,) = result.bars
    assert result.period_starts == (resume,)
    assert bar.start_at == opens
    assert bar.session_date == date(2025, 1, end_day)
    assert result.source_bar_ids == (bar.bar_id,)
    old = periods[0].model_copy(update={"start_at": opens})
    assert outlook_window(source, day, (old,), 1, audit_conditions=True).bars == (bar,)


@pytest.mark.parametrize("timeframe", ["1d", "15m"])
@pytest.mark.parametrize(
    ("analysis_high", "raw_high", "expected"),
    [(170, 120, "INCOMPLETE_DATA"), (170, 170, "CONFIRMED_FIRST"), (120, 120, "EXPIRED")],
)
def test_typed_outlook_requires_coherent_unadjusted_raw_wick(
    tmp_path, timeframe, analysis_high, raw_high, expected
):
    is_daily = timeframe == "1d"
    span = candle_span(timeframe)
    start = at(11)
    path = tmp_path / "prices.csv"
    settings = Settings(
        **settings_values(tmp_path, options={"path": str(path), "timeframe": timeframe})
    )
    write_prices(path, [start - span + i * span for i in range(6)])
    req = AnalysisRequest(
        symbol=SYMBOL, as_of=start + 5 * span, timeframe=timeframe, mode="FROZEN_DATA_REPLAY"
    )
    bundle = fetch_bundle(req, settings)
    decision = bundle.bars[0].session_date
    previous = prepare_bundle(req.model_copy(update={"as_of": start}), bundle)
    periods, _, _ = _periods(previous, decision, timeframe)
    a, raw = bundle.bars[1], bundle.raw_bars[1]
    edited = bundle.model_copy(
        update={
            "bars": (
                bundle.bars[0],
                a.model_copy(update={"high": analysis_high}),
                *bundle.bars[2:],
            ),
            "raw_bars": (
                bundle.raw_bars[0],
                raw.model_copy(update={"high": raw_high}),
                *bundle.raw_bars[2:],
            ),
        }
    )
    store = SnapshotStore(tmp_path / "verified")
    source = store.load(store.save(edited))
    coordinate = source.provenance.price_coordinate_id
    case = OutlookCase(
        scenario_id="checked",
        structure_key="checked",
        slot="PRIMARY",
        advance_direction="UP",
        condition_audit_version="typed-v1",
        conditions=(
            OutlookCondition(
                role="ADVANCE",
                condition=LevelCondition(
                    kind="CONFIRMATION",
                    side="HIGH",
                    op=">=",
                    price=150,
                    coordinate_id=coordinate,
                    active_from=start,
                    reason="advance",
                ),
            ),
            OutlookCondition(
                role="INVALIDATION",
                condition=LevelCondition(
                    kind="INVALIDATION",
                    side="LOW",
                    op="<",
                    price=50,
                    coordinate_id=coordinate,
                    active_from=start,
                    reason="stop",
                ),
            ),
        ),
    )
    window = (
        outlook_window(source, decision, periods, 5, audit_conditions=True)
        if is_daily
        else intraday_outlook_window(source, decision, periods, 5)
    )
    event = EVENT_SPECS["ADVANCE_FIRST_5D_V1" if is_daily else "ADVANCE_FIRST_15M_5B_V1"]
    outcome = evaluate_outlook_event(event, case, window)
    assert outcome.status == expected
    advance = outcome.condition_audit.first_touches[0]
    if expected == "CONFIRMED_FIRST":
        assert (advance.observed_price, advance.bar_id) == (170, source.raw_bars[1].bar_id)
    else:
        assert advance.observed_price is None and advance.bar_id is None


@pytest.mark.parametrize(
    ("issued_minute", "omit_fragment", "event_status", "hard_invalidated"),
    [
        (10, True, "TRIGGERED", True),
        (4, True, "OBSERVED_AFTER_GAP", False),
        (10, False, "TRIGGERED", True),
    ],
)
def test_primary_followup_checks_exact_end_of_missing_halt_fragment(
    tmp_path, issued_minute, omit_fragment, event_status, hard_invalidated
):
    values = settings_values(
        tmp_path,
        calendar={"planned_halts": [{"start_at": at(11, 0, 7), "end_at": at(11, 0, 20)}]},
    )
    values["analysis"].update(
        engine_profile="classical_v1", scales=(0.5, 1.7), min_anchor_bars=6, max_analysis_bars=130
    )
    values["search"] = {"max_subwave_depth": 0, "max_expansions": 12000}
    values["scoring"] = {"min_coverage": 0, "min_quality": 0}
    settings = Settings(**values)
    instrument = configured_instrument(SYMBOL, settings.continuous_instruments)
    calendar = load_calendar(instrument, date(2025, 1, 9), date(2025, 1, 11))
    slots = [
        (s, e)
        for session in calendar.sessions
        for s, e in intraday_windows(session, 15)
        if at(9) <= s < at(11, 0, 30) and (s != at(11) or not omit_fragment)
    ]
    prices = (100, 97, 93, 99, 107, 103, 111, 120, 114, 109, 101, 96, 100, 107, 114, 110)
    with (tmp_path / "prices.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["start_at", "end_at", "open", "high", "low", "close"])
        for i, (s, e) in enumerate(slots):
            p = prices[i % len(prices)] + i * 0.05
            writer.writerow(
                [
                    s.isoformat(),
                    e.isoformat(),
                    p,
                    180 if s == at(11, 0, 20) else p + 0.5,
                    p - 0.5,
                    p,
                ]
            )
    req = AnalysisRequest(
        symbol=SYMBOL, timeframe="15m", as_of=at(11, 0, 30), mode="FROZEN_DATA_REPLAY"
    )
    source = fetch_bundle(req, settings)
    issuer = at(11, 0, issued_minute)
    prior = build_brief(
        req.model_copy(update={"as_of": issuer, "bar_end_at": at(11)}),
        source,
        settings,
        include_weekly=False,
        check_windows=False,
    )
    current = build_brief(req, source, settings, include_weekly=False, check_windows=False)
    level = LevelCondition(
        kind="INVALIDATION",
        side="HIGH",
        op=">",
        price=150,
        active_from=issuer,
        coordinate_id=prior.brief.price_coordinate_id,
        reason="fixed test condition",
    )
    primary = prior.brief.cards[0].model_copy(update={"conditions": (level,)})
    before = prior.brief.model_copy(
        update={"cards": (primary,), "outlook": None, "grouping_alternatives": (), "reading": None}
    )
    compared = compare_decisions(
        before,
        current.brief,
        previous_source=source,
        current_source=source,
        previous_result=prior.result,
        current_result=current.result,
    )
    (event,) = (event for event in compared.events if event.get("kind") == "INVALIDATION")
    assert (event["status"], event["observed"]) == (event_status, 180)
    assert (compared.change == "HARD_INVALIDATED") == hard_invalidated


@pytest.mark.parametrize(("new_tail", "live"), [(18, False), (19, False), (20, False), (18, True)])
def test_continuous_catalog_exposes_each_source_and_verified_current_archive(
    tmp_path, monkeypatch, new_tail, live
):
    root = tmp_path / "reports"
    history = HistoryStore(tmp_path / "history")
    archives = []

    class LiveAdapter:
        native_timeframes = ("1d",)
        parser_version = "fixture-v1"
        historical_only = False

        def __init__(self, received):
            self.received = received

        def candles(self, timeframe, start, end):
            for day in range(72, 0, -1):
                stamp = at(19) - timedelta(days=day)
                if start <= stamp < end:
                    price = 100 + day % 14
                    yield Candle(stamp, price, price + 0.5, price - 0.5, price, self.received)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    for index, (market, end) in enumerate([("original", at(19)), ("replacement", at(new_tail))]):
        path = tmp_path / (market + ".csv")
        if live:
            clock = at(19, 0, index + 1)
            monkeypatch.setattr(brief_module, "datetime", Clock)
            values = settings_values(
                tmp_path,
                adapter="fixture",
                source_id=market,
                options={},
                calendar={"delay_seconds": 3600 * index},
            )
            mode, provider = "LIVE", LiveAdapter(clock)
        else:
            clock = end
            write_prices(path, [end - timedelta(days=i) for i in range(72, 0, -1)])
            values = settings_values(
                tmp_path, source_id=market, options={"path": str(path), "timeframe": "1d"}
            )
            mode, provider = "FROZEN_DATA_REPLAY", None
        values["analysis"].update(engine_profile="classic_v4", min_anchor_bars=6)
        values["search"] = {"max_subwave_depth": 0, "max_expansions": 12000}
        settings = Settings(**values)
        req = AnalysisRequest(symbol=SYMBOL, timeframe="1d", as_of=clock, mode=mode)
        source = fetch_bundle(req, settings, provider=provider)
        run = build_brief(req, source, settings, include_weekly=False, check_windows=False)
        archive = publish_brief(run, root, formats=("md",), clock=lambda t=clock: t)
        brief, _ = read_brief_report(archive)
        assert (brief.mode, brief.last_bar_end_at) == (mode, end)
        history.register(brief, archive)
        archives.append((archive, brief.feed))
    (old, _), (new, current_feed) = archives
    assert history.query(SYMBOL, feed=current_feed)[0]["report_path"] == str(new)
    catalog = write_report_index(root / SYMBOL, current_report=new)
    assert report_entry(new) == catalog
    old_link, new_link = (
        (folder / "report.md").relative_to(catalog.parent).as_posix() for folder in (old, new)
    )
    header = "最新实时报告" if live else "回放和演示"
    top, source_section = catalog.read_text().split(f"<h2>{header}</h2>", 1)
    assert "本次报告" in top and new_link in top and old_link not in top
    assert old_link in source_section and new_link in source_section
    (new / "report.md").write_text("corrupt")
    catalog = write_report_index(root / SYMBOL, current_report=new)
    assert new_link not in catalog.read_text()
    assert old_link in catalog.read_text()


def test_coinbase_pagination_receipts_and_symbol_binding(tmp_path, monkeypatch):
    settings = Settings(
        **settings_values(
            tmp_path, adapter="coinbase", options={}, venue="COINBASE", product="ETH-USD"
        )
    )
    instrument = configured_instrument(SYMBOL, settings.continuous_instruments)
    calls = []
    product = {
        "id": "ETH-USD",
        "quote_currency": "USD",
        "base_currency": "ETH",
        "quote_increment": "0.01",
    }

    def get_json(self, url, params=None):
        if params is None:
            assert url.endswith("/ETH-USD")
            return product
        opened = datetime.fromisoformat(params["start"])
        closed = datetime.fromisoformat(params["end"])
        assert closed - opened <= timedelta(minutes=299)
        assert params["granularity"] == 60
        calls.append((opened, closed))
        return [[int(x.timestamp()), 99, 102, 100, 101, 2] for x in (closed, opened)]

    monkeypatch.setattr("elliottwaver.data.continuous_adapters.HTTPClient.get_json", get_json)
    adapter = CoinbaseAdapter(instrument, settings.continuous_instruments[SYMBOL], settings.data)
    before = datetime.now(UTC)
    bars = tuple(adapter.candles("1m", at(5), at(5, 6)))
    after = datetime.now(UTC)
    assert [b.start_at for b in bars] == [at(5), at(5, 4, 59)]
    assert all(before <= b.observed_at <= after for b in bars)
    assert calls == [(at(5), at(5, 4, 59)), (at(5, 4, 59), at(5, 6))]
    product["id"] = "BTC-USD"
    adapter = CoinbaseAdapter(instrument, settings.continuous_instruments[SYMBOL], settings.data)
    with pytest.raises(SourceError, match="IDENTITY_MISMATCH"):
        tuple(adapter.candles("1m", at(5), at(5, 6)))


def test_live_cache_preserves_receipts_and_requires_newest_slot(tmp_path):
    class Adapter:
        native_timeframes = ("15m",)
        parser_version = "test"
        historical_only = False
        start = at(11)
        received_at = at(11, 1)
        bars = (at(11), at(11, 0, 15))
        fetch_starts = []

        def candles(self, timeframe, start, end):
            self.fetch_starts.append(start)
            for stamp in self.bars:
                yield Candle(stamp, 100, 102, 98, 101, self.received_at, 1)

    settings = Settings(
        **settings_values(
            tmp_path,
            adapter="external",
            source_id="fixture-market-v1",
            options={},
            intraday_history_days=5,
        )
    )
    adapter = Adapter()
    # Clock proximity makes the actual persisted source eligible for the rolling cache.
    current = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    adapter.received_at = current + timedelta(hours=1)
    adapter.bars = (current, current + timedelta(minutes=15))
    req = AnalysisRequest(symbol=SYMBOL, as_of=current + timedelta(minutes=30), timeframe="15m")
    first = fetch_bundle(req, settings, provider=adapter)
    timely = req.model_copy(update={"evidence_as_of": adapter.received_at})
    assert prepare_bundle(timely, first).raw_bars[-1].observed_at == adapter.received_at
    with pytest.raises(DataError, match="No completed available bars"):
        prepare_bundle(req, first)

    next_req = req.model_copy(update={"as_of": current + timedelta(minutes=45)})
    with pytest.raises(DataError, match="STALE_CONTINUOUS"):
        fetch_bundle(next_req, settings, provider=adapter)
    adapter.bars += (current + timedelta(minutes=30),)
    adapter.received_at += timedelta(minutes=1)
    second = fetch_bundle(next_req, settings, provider=adapter)
    assert adapter.fetch_starts[1] > adapter.fetch_starts[0]
    assert second.bars[0].observed_at == first.bars[0].observed_at
    assert second.bars[-1].observed_at == adapter.received_at
    assert second.provenance.price_coordinate_id == first.provenance.price_coordinate_id


@pytest.mark.parametrize("timeframe", ["1d", "15m"])
def test_normal_scan_refetches_a_backfilled_gap_outside_the_tail(tmp_path, timeframe):
    span = candle_span(timeframe)
    first = at(5)
    gap = at(6)

    class Adapter:
        native_timeframes = (timeframe,)
        parser_version = "fixture-v1"
        historical_only = False
        backfill = False
        received = at(12)
        calls = []

        def candles(self, timeframe, start, end):
            self.calls.append((start, end))
            for i in range((at(12) - first) // span):
                stamp = first + i * span
                if start <= stamp < end and (stamp != gap or self.backfill):
                    yield Candle(stamp, 100, 103, 98, 101, self.received, 2)

    settings = Settings(
        **settings_values(
            tmp_path,
            adapter="fixture",
            source_id="fixture-market-v1",
            options={},
            intraday_history_days=9,
        )
    )
    adapter = Adapter()
    request = AnalysisRequest(symbol=SYMBOL, as_of=at(11), timeframe=timeframe)
    initial = fetch_bundle(request, settings, provider=adapter)
    assert missing_intervals(initial) == ((gap.date() if timeframe == "1d" else gap),)
    adapter.backfill = True
    adapter.received = at(13)
    adapter.calls.clear()
    updated = fetch_bundle(request.model_copy(update={"as_of": at(12)}), settings, provider=adapter)
    assert adapter.calls == [(gap, gap + timedelta(days=1)), (at(9), at(12))]
    assert not missing_intervals(updated)
    assert next(b for b in updated.bars if b.start_at == gap).observed_at == at(13)
    assert updated.bars[0].observed_at == initial.bars[0].observed_at == at(12)


def test_plugin_requires_a_public_source_id(tmp_path):
    with pytest.raises(ValidationError, match="require a non-secret source_id"):
        Settings(**settings_values(tmp_path, adapter="fixture", options={"upstream": "alpha"}))


def test_plugin_upstream_options_isolate_live_cache_even_with_same_source_id(tmp_path):
    class Adapter:
        native_timeframes = ("15m",)
        parser_version = "fixture-v1"
        historical_only = False

        def __init__(self, starts, price):
            self.starts = starts
            self.price = price

        def candles(self, timeframe, start, end):
            for stamp in self.starts:
                if start <= stamp < end:
                    yield Candle(stamp, self.price, self.price, self.price, self.price, at(11))

    first_settings, second_settings = (
        Settings(
            **settings_values(
                tmp_path,
                adapter="fixture",
                source_id="public-candles-v1",
                options={"upstream": name},
            )
        )
        for name in ("alpha", "beta")
    )
    request = AnalysisRequest(symbol=SYMBOL, as_of=at(10, 0, 30), timeframe="15m")
    first = fetch_bundle(request, first_settings, provider=Adapter((at(10), at(10, 0, 15)), 100))
    second = fetch_bundle(
        request.model_copy(update={"as_of": at(10, 0, 45)}),
        second_settings,
        provider=Adapter((at(10, 0, 30),), 150),
    )
    assert second.instrument.instrument_id != first.instrument.instrument_id
    assert second.provenance.feed != first.provenance.feed
    assert [(b.start_at, b.close) for b in second.bars] == [(at(10, 0, 30), 150)]


def test_expired_halts_do_not_shorten_offset_daily_history(tmp_path):
    class Adapter:
        native_timeframes = ("1m", "60m")
        parser_version = "fixture-v1"
        historical_only = True

        def candles(self, timeframe, start, end):
            assert timeframe == "60m"
            assert (end - start).days > 300
            for hour in range(24):
                stamp = at(10, 4) + timedelta(hours=hour)
                yield Candle(stamp, 100, 103, 98, 101, at(11, 5))

    settings = Settings(
        **settings_values(
            tmp_path,
            adapter="fixture",
            source_id="fixture-market-v1",
            options={},
            calendar={
                "day_start_utc_hour": 4,
                "planned_halts": [{"start_at": "2020-01-01T00:07Z", "end_at": "2020-01-01T00:20Z"}],
                "recurring_halts": [
                    {"start_utc": "00:03", "end_utc": "00:29", "effective_through": "2023-12-31"}
                ],
            },
        )
    )
    request = AnalysisRequest(
        symbol=SYMBOL, as_of=at(11, 4), timeframe="1d", mode="FROZEN_DATA_REPLAY"
    )
    source = fetch_bundle(request, settings, provider=Adapter())
    assert source.provenance.source_timeframe == "60m"
    assert source.bars[-1].end_at == at(11, 4)


def test_timestamp_anchor_uses_the_configured_session_date_for_bounds(tmp_path):
    settings = Settings(**settings_values(tmp_path, calendar={"day_start_utc_hour": 4}))
    stamp = at(12, 2)
    write_prices(tmp_path / "prices.csv", [stamp + i * timedelta(minutes=15) for i in range(6)])
    day = date(2025, 1, 11)
    assert _anchor("2025-01-12T02:00Z") == (None, stamp)
    request = AnalysisRequest(
        symbol=SYMBOL,
        as_of=at(12, 4),
        start=day,
        end=day,
        anchor=day,
        anchor_at=stamp,
        timeframe="15m",
        mode="FROZEN_DATA_REPLAY",
    )
    source = fetch_bundle(request, settings)
    (anchor,), _ = select_anchor_details(
        prepare_bundle(request, source), request, settings.analysis
    )
    assert (anchor.date, anchor.at) == (day, stamp)
    following = date(2025, 1, 12)
    invalid = request.model_copy(update={"start": following, "end": following, "anchor": None})
    with pytest.raises(InputError, match="anchor cannot precede start"):
        fetch_bundle(invalid, settings)
    with pytest.raises(InputError, match="anchor cannot precede start"):
        prepare_bundle(invalid, source)


def test_installed_adapter_uses_generic_grid_and_range_evidence(tmp_path, monkeypatch):
    class Adapter:
        native_timeframes = ("15m",)
        parser_version = "fixture-v1"
        historical_only = True

        def candles(self, timeframe, start, end):
            assert timeframe == "15m"
            assert start <= at(11) < end
            for minute in (0, 15, 30):
                yield Candle(
                    at(11, 0, minute),
                    100,
                    100,
                    100,
                    100,
                    at(12),
                    range_source="CLOSE_ONLY",
                    is_final=minute != 15,
                )

    class EntryPoint:
        def load(self):
            def factory(instrument, spec, data):
                assert instrument.provider_symbol == "X/Q"
                assert spec.options == {"venue_profile": "custom"}
                return Adapter()

            return factory

    def entry_points(*, group, name):
        assert (group, name) == ("elliottwaver.continuous_adapters", "alpaca")
        return [EntryPoint()]

    monkeypatch.setattr("elliottwaver.data.continuous_adapters.entry_points", entry_points)
    settings = Settings(
        **settings_values(
            tmp_path,
            adapter="alpaca",
            source_id="fixture-market-v1",
            options={"venue_profile": "custom"},
        )
    )
    request = AnalysisRequest(
        symbol=SYMBOL, as_of=at(11, 1), timeframe="15m", mode="FROZEN_DATA_REPLAY"
    )
    result = fetch_bundle(request, settings)
    assert result.provenance.provider == "continuous-plugin:alpaca"
    assert SnapshotStore(settings.cache.directory).load(result.snapshot_id) == result
    assert result.provenance.frozen_source
    assert all(bar.range_source == "CLOSE_ONLY" for bar in result.bars)
    assert missing_intervals(result) == (at(11, 0, 15),)


def test_config_only_csv_runs_automatic_history_and_replay(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = Path("config.local.yaml")
    values = settings_values(tmp_path, options={"path": "prices.csv", "timeframe": "15m"})
    path.write_text(yaml.safe_dump(values), encoding="utf-8")
    # Include enough daily bars for the real engine, and exercise missing volume.
    starts = [at(6) + index * timedelta(minutes=15) for index in range(72 * 96)]
    write_prices(Path("prices.csv"), starts)
    runner = CliRunner()
    result = runner.invoke(app, [SYMBOL])
    assert result.exit_code == 0, result.stdout + str(result.exception)
    reports = sorted((tmp_path / "reports" / SYMBOL).glob("archive/brief/*/brief.json"))
    briefs = [json.loads(path.read_text()) for path in reports]
    assert {report["timeframe"] for report in briefs} == {"1d", "15m"}
    assert all(report["mode"] == "FROZEN_DATA_REPLAY" for report in briefs)
    assert all(report.get("index_guidance") is None for report in briefs)
    assert all(report["engine_version"].endswith("/classical_v1") for report in briefs)
    assert all(report["reading"]["market"]["state"] == "CHECKED" for report in briefs)
    assert "UTC" in (tmp_path / "reports" / SYMBOL / "index.html").read_text()
    history = runner.invoke(app, ["history", SYMBOL, "--json"])
    assert history.exit_code == 0, history.stdout + str(history.exception)
    assert "UTC" in history.stdout
    daily = next(report for report in briefs if report["timeframe"] == "1d")
    replay = runner.invoke(
        app,
        [
            "replay",
            daily["source_snapshot_id"],
            "--start",
            daily["market_asof"],
            "--output",
            str(tmp_path / "daily-replay.jsonl"),
        ],
    )
    assert replay.exit_code == 0, replay.stdout + str(replay.exception)
