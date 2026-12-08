import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from elliottwaver.brief import build_brief
from elliottwaver.cli import main
from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data import us_extended
from elliottwaver.data.alpaca_provider import EXTENDED_MINUTE_PARSER_VERSION
from elliottwaver.data.calendar import load_calendar, parse_as_of, snapshot_buffer_minutes
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import expected_starts
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.router import route_symbol, with_us_session
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.us_coverage import us_coverage
from elliottwaver.data.us_history import import_us_history
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.equity_intraday_watch import evaluate_watch_window
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation.events import EventSpec
from elliottwaver.evaluation.outcomes import evaluate_outlook_event, intraday_outlook_window
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Bar,
    MarketDataBundle,
    NoTradeInterval,
    Provenance,
)
from elliottwaver.schemas.outlook import OutlookCase, OutlookCondition, OutlookPeriod
from elliottwaver.schemas.wave import LevelCondition
from elliottwaver.service import prepare_bundle
from elliottwaver.settlement import SettlementStore
from elliottwaver.us_equity_desk import (
    _independent,
    _last_night,
    attach_equity_desk,
    build_equity_desk,
)
from elliottwaver.visualization.brief_formatter import brief_html, brief_markdown
from elliottwaver.visualization.brief_text import us_scoped_phase_text


def utc(hour, minute):
    return datetime(2026, 12, 7, hour, minute, tzinfo=UTC)


class NightMinuteFeed:
    def __init__(self):
        self.calls = []

    def fetch(self, instrument, start, end, as_of, *, timeframe):
        assert timeframe == "1m"
        self.calls.append((start, end, as_of))
        instrument = instrument.model_copy(
            update={"instrument_id": "alpaca:spy", "identity_verified": True}
        )
        calendar = load_calendar(instrument, start, end)
        window = expected_starts(
            calendar, instrument, as_of, timeframe, buffer_minutes=15, through=end, since=start
        )
        received = utc(5, len(self.calls))
        bars = tuple(
            Bar(
                start_at=stamp,
                end_at=stamp + timedelta(minutes=1),
                session_date=end,
                available_at=stamp + timedelta(minutes=16),
                observed_at=received,
                open=price,
                high=price + 1,
                low=price - 1,
                close=price,
                volume=10,
            )
            for n, stamp in enumerate(window)
            for price in [100 + abs(10 - n % 20)]
        )
        return MarketDataBundle(
            instrument=instrument,
            timeframe=timeframe,
            as_of=as_of,
            bars=bars,
            raw_bars=tuple(
                bar.model_copy(update={"observed_at": received - timedelta(seconds=1)})
                for bar in bars
            ),
            sessions=calendar.dates,
            expected_bar_starts=window,
            provenance=Provenance(
                provider="alpaca",
                feed="sip",
                adjustment="provider_all",
                price_coordinate_id="test",
                basis_date=end,
                session_profile="nyse-arca-23h-v1",
                calendar_version=calendar.version,
                parser_version=EXTENDED_MINUTE_PARSER_VERSION,
                source_timeframe="1m",
                aggregation="none",
                fetched_at=received,
                requested_start=start,
                requested_end=end,
            ),
        )


def test_frozen_history_filters_both_price_receipts_without_changing_mode():
    instrument = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h")
    day = utc(3, 20).date()
    source = NightMinuteFeed().fetch(instrument, day, day, utc(3, 20), timeframe="1m")
    first_batch = source.raw_bars[0].observed_at
    late = source.bars[-1].model_copy(update={"observed_at": first_batch + timedelta(minutes=3)})
    source = source.model_copy(update={"bars": (*source.bars[:-1], late)})
    request = AnalysisRequest(
        symbol="SPY",
        timeframe="1m",
        as_of=source.as_of,
        mode="FROZEN_DATA_REPLAY",
    )

    early = prepare_bundle(
        request, source, historical_receipt_cutoff=late.observed_at - timedelta(microseconds=1)
    )
    late_prefix = prepare_bundle(request, source, historical_receipt_cutoff=late.observed_at)

    assert early.raw_bars == source.raw_bars[:-1]
    assert early.bars[-1].bar_id == source.bars[-2].bar_id
    assert late_prefix.raw_bars == source.raw_bars
    assert late_prefix.bars[-1].bar_id == source.bars[-1].bar_id
    with pytest.raises(InputError, match="requires a frozen replay"):
        prepare_bundle(
            request.model_copy(update={"mode": "LIVE"}),
            source,
            historical_receipt_cutoff=late.observed_at,
        )


def test_short_intraday_brief_still_shows_the_independent_regular_context(tmp_path):
    settings = Settings()
    inst = with_us_session(route_symbol("SPY"), settings.data, "exchange-23h")
    cutoff = utc(3, 20)
    minute = NightMinuteFeed().fetch(inst, cutoff.date(), cutoff.date(), cutoff, timeframe="1m")
    from elliottwaver.data.periods import resample_bundle

    source = resample_bundle(minute, "15m", buffer_minutes=15)
    regular = demo_bundle("SPY")
    regular = regular.model_copy(
        update={
            "instrument": regular.instrument.model_copy(
                update={"instrument_id": minute.instrument.instrument_id}
            )
        }
    )
    request = AnalysisRequest(
        symbol="SPY", as_of=cutoff, timeframe="15m", mode="FROZEN_DATA_REPLAY"
    )
    run = build_brief(request, source, settings, summarize_short_history=True)
    store = SnapshotStore(tmp_path / "cache")
    store.save(run.source)
    store.save(run.prepared)
    desk = build_equity_desk(run, request, settings, regular=regular, save_snapshot=store.save)
    brief = attach_equity_desk(run, desk).brief
    assert brief.status == "INSUFFICIENT_DATA"
    assert run.result.diagnostics.expansions == 0
    periods = {(p.scope, p.timeframe): p for p in desk.periods}
    assert periods["EXCHANGE_23H", "15m"].count == 4
    assert periods["EXCHANGE_23H", "15m"].direction is None
    assert periods["REGULAR", "1d"].price_definition == "NATIVE_DAILY"
    assert periods["REGULAR", "1w"].price_definition == "NATIVE_WEEKLY"
    assert desk.overnight.state == "PRIOR_UNAVAILABLE"
    for row in desk.periods:
        if row.input_snapshot_id:
            saved = store.load(row.input_snapshot_id)
            assert saved.timeframe == row.timeframe
            assert saved.raw_bars[-1].bar_id == row.last_raw_bar_id
            assert store.load(row.source_snapshot_id).instrument.instrument_id == row.instrument_id
    for text in (brief_markdown(brief), brief_html(brief)):
        assert "全时段15 分钟线 · 4 根 · 行情不足" in text
        assert "常规日线" in text and "没有夜盘开场前可核的同口径判断" in text
    assert type(brief).model_validate_json(brief.model_dump_json()) == brief
    no_reference = build_equity_desk(run, request, settings)
    assert next(p for p in no_reference.periods if p.scope == "REGULAR").state == "UNAVAILABLE"
    assert (
        next(p for p in no_reference.periods if p.timeframe == "15m").last_raw_bar_id
        == source.raw_bars[-1].bar_id
    )


def test_regular_context_uses_the_newest_visible_bar_over_an_old_archive():
    fresh = demo_bundle("SPY")
    old = fresh.model_copy(update={"bars": fresh.bars[:-1], "raw_bars": fresh.raw_bars[:-1]})
    ask = AnalysisRequest(
        symbol="SPY", timeframe="1d", as_of=fresh.as_of, mode="FROZEN_DATA_REPLAY"
    )
    settings = Settings()
    prior = build_brief(ask, old, settings, include_weekly=False, check_windows=False).brief
    period = _independent(
        fresh,
        fresh,
        "1d",
        "REGULAR",
        ask,
        settings,
        (prior, Path("unused"), old),
        lambda bundle: None,
    )
    assert period.last_raw_bar_id == fresh.raw_bars[-1].bar_id
    assert period.report_digest is None
    same = _independent(
        fresh,
        old.model_copy(),
        "1d",
        "REGULAR",
        ask,
        settings,
        (prior, Path("unused"), old),
        lambda bundle: None,
    )
    assert same.report_digest == prior.brief_digest


def test_desk_prefix_is_unchanged_after_physical_deletion():
    settings = Settings()
    inst = with_us_session(route_symbol("SPY"), settings.data, "exchange-23h")
    cutoff, later = utc(3, 20), utc(3, 40)
    full = NightMinuteFeed().fetch(inst, cutoff.date(), cutoff.date(), later, timeframe="1m")
    raw = tuple(b for b in full.raw_bars if b.usable_at <= cutoff)
    view = full.model_copy(
        update={
            "raw_bars": raw,
            "bars": full.bars[: len(raw)],
            "as_of": cutoff,
            "expected_bar_starts": full.expected_bar_starts[: len(raw)],
        }
    )
    request = AnalysisRequest(symbol="SPY", as_of=cutoff, timeframe="1m", mode="FROZEN_DATA_REPLAY")

    def decision(source):
        run = build_brief(request, source, settings)
        desk = build_equity_desk(run, request, settings)
        return (
            [
                (p.scope, p.timeframe, p.state, p.count, p.direction, p.price, p.last_raw_bar_id)
                for p in desk.periods
            ],
            desk.overnight,
            [c.structure_key for c in run.brief.cards],
        )

    assert len(raw) < len(full.raw_bars)
    assert decision(full) == decision(view)


def test_date_cutoff_uses_the_archived_scoped_clock_even_with_zero_delay():
    instrument = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h")
    day = utc(3, 20).date()
    source = NightMinuteFeed().fetch(instrument, day, day, utc(3, 20), timeframe="1m")
    assert snapshot_buffer_minutes(source, 25) == 25

    close = load_calendar(instrument, day, day).session(day).close_at
    for nominal in (0, 15):
        archived = source.model_copy(
            update={
                "provenance": source.provenance.model_copy(
                    update={"nominal_session_delay_minutes": nominal}
                )
            }
        )
        delay = snapshot_buffer_minutes(archived, 25)
        assert parse_as_of(day.isoformat(), instrument, close + timedelta(hours=1), delay) == (
            close + timedelta(minutes=nominal)
        )


def test_historical_import_is_read_only_and_keeps_original_bar_ids(tmp_path):
    instrument = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h")
    day = utc(3, 20).date()
    source = NightMinuteFeed().fetch(instrument, day, day, utc(3, 20), timeframe="1m")
    source = source.model_copy(
        update={
            "provenance": source.provenance.model_copy(
                update={"provider_adjustment_generation": "a" * 64}
            )
        }
    )
    cache = SnapshotStore(tmp_path / "original")
    original = cache.save(source)
    paths = cache.root / "snapshots" / original
    ref = {
        "kind": "snapshot",
        "path": str(paths.relative_to(tmp_path)),
        "sha256": hashlib.sha256((paths / "manifest.json").read_bytes()).hexdigest(),
        "snapshot_id": original,
    }
    manifest = {
        "version": "us-history-v1",
        "symbol": "SPY",
        "asset_id": "alpaca:spy",
        "provider": "alpaca",
        "feed": "sip",
        "series_id": "spy-exchange-history",
        "session_profile": "nyse-arca-23h-v1",
        "adjustment": "provider_all",
        "source_timeframe": "1m",
        "clock": "RECORDED_RECEIPTS",
        "nominal_delay_minutes": 15,
        "market_cutoff": source.as_of.isoformat(),
        "receipt_cutoff": source.bars[-1].observed_at.isoformat(),
        "first_session": day.isoformat(),
        "last_session": day.isoformat(),
        "parts": [ref, ref],
    }
    file = tmp_path / "source.json"
    file.write_text(json.dumps(manifest))
    imported = SnapshotStore(tmp_path / "research")
    first = import_us_history(file, imported, now=utc(7, 0))
    second = import_us_history(file, imported, now=utc(7, 0))
    assert first.snapshot_id == second.snapshot_id
    assert first.raw_bars == source.raw_bars
    assert len(list((imported.root / "snapshots").iterdir())) == 1
    assert first.provenance.frozen_source
    assert first.provenance.us_history.receipt_cutoff == source.bars[-1].observed_at
    assert first.provenance.alpaca_account_binding is None
    with pytest.raises(InputError, match="require FROZEN_DATA_REPLAY"):
        prepare_bundle(AnalysisRequest(symbol="SPY", timeframe="1m", as_of=source.as_of), first)
    file.write_text(json.dumps({**manifest, "feed": "iex"}))
    with pytest.raises(DataError, match="US_HISTORY_SERIES_MISMATCH"):
        import_us_history(file, imported, now=utc(7, 0))

    old_bar, old_raw = source.bars[-1], source.raw_bars[-1]
    received = utc(5, 3)
    new_bar = old_bar.model_copy(update={"close": old_bar.close + 0.5, "observed_at": received})
    new_raw = old_raw.model_copy(update={"close": old_raw.close + 0.5, "observed_at": received})
    amended = source.model_copy(
        update={
            "bars": (*source.bars[:-1], new_bar),
            "raw_bars": (*source.raw_bars[:-1], new_raw),
            "provenance": source.provenance.model_copy(update={"fetched_at": received}),
        }
    )
    revised_id = cache.save(amended)
    revised_dir = paths.parent / revised_id
    revised_ref = {
        "kind": "snapshot",
        "path": str(revised_dir.relative_to(tmp_path)),
        "sha256": hashlib.sha256((revised_dir / "manifest.json").read_bytes()).hexdigest(),
        "snapshot_id": revised_id,
    }
    manifest.update(parts=[ref, revised_ref], receipt_cutoff=received.isoformat())
    file.write_text(json.dumps(manifest))
    with pytest.raises(DataError, match="US_HISTORY_REVISION_CONFLICT"):
        import_us_history(file, imported, now=utc(7, 0))
    signed = utc(5, 4)
    manifest["revisions"] = [
        {
            "start_at": old_bar.start_at.isoformat(),
            "known_at": signed.isoformat(),
            "before": [old_bar.bar_id, old_raw.bar_id],
            "replacement": [new_bar.bar_id, new_raw.bar_id],
        }
    ]
    file.write_text(json.dumps(manifest))
    assert import_us_history(file, imported, now=utc(7, 0)).raw_bars[-1] == old_raw
    manifest["receipt_cutoff"] = signed.isoformat()
    file.write_text(json.dumps(manifest))
    revised = import_us_history(file, imported, now=utc(7, 0))
    assert revised.raw_bars[-1] == new_raw
    request = AnalysisRequest(
        symbol="SPY", timeframe="1m", as_of=source.as_of, mode="FROZEN_DATA_REPLAY"
    )
    with pytest.raises(DataError, match="REVISION_REWIND_UNAVAILABLE"):
        prepare_bundle(
            request, imported.load(revised.snapshot_id), historical_receipt_cutoff=received
        )
    assert (
        prepare_bundle(request, revised, historical_receipt_cutoff=signed).raw_bars[-1] == new_raw
    )
    coarse = import_us_history(file, imported, timeframe="5m", now=utc(7, 0))
    with pytest.raises(DataError, match="REVISION_REWIND_UNAVAILABLE"):
        prepare_bundle(
            request.model_copy(update={"timeframe": "5m"}),
            coarse,
            historical_receipt_cutoff=received,
        )
    period = OutlookPeriod(
        start_at=new_raw.start_at, end_at=new_raw.end_at, end_session=day, sessions=(day,)
    )
    with pytest.raises(DataError, match="REVISION_REWIND_UNAVAILABLE"):
        intraday_outlook_window(revised, day, (period,), 1, outcome_as_of=received)


def test_scoped_coverage_separates_due_missing_minutes_from_unopened_stages():
    instrument = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h")
    day = utc(3, 20).date()
    source = NightMinuteFeed().fetch(instrument, day, day, utc(3, 20), timeframe="1m")
    source = source.model_copy(update={"bars": source.bars[1:], "raw_bars": source.raw_bars[1:]})
    frames = {
        row.timeframe: row
        for row in us_coverage(
            source,
            market=source.as_of,
            buffer_minutes=15,
            all_frames=True,
        )
    }
    overnight, early, core, late = frames["1m"].phases
    assert (overnight.slots, overnight.unknown, overnight.priced, overnight.not_due) == (
        420,
        1,
        64,
        355,
    )
    assert all(p.not_due == p.slots > 0 for p in (early, core, late))
    phase = frames["15m"].phases[0]
    assert (phase.slots, phase.unknown, phase.priced, phase.not_due) == (28, 1, 3, 24)
    assert frames["1m"].contiguous_start_at == source.raw_bars[0].start_at


class SparseNightFeed(NightMinuteFeed):
    def __init__(self, empty, unverified=()):
        super().__init__()
        self.empty = set(empty)
        self.unverified = set(unverified)

    def fetch(self, *args, **kwargs):
        full = super().fetch(*args, **kwargs)
        dropped = self.empty | self.unverified
        return MarketDataBundle.model_validate(
            full.model_copy(
                update={
                    "bars": tuple(b for i, b in enumerate(full.bars) if i not in dropped),
                    "raw_bars": tuple(b for i, b in enumerate(full.raw_bars) if i not in dropped),
                    "no_trade_intervals": tuple(
                        NoTradeInterval(
                            start_at=b.start_at,
                            end_at=b.end_at,
                            session_date=b.session_date,
                            available_at=b.usable_at,
                            observed_at=utc(5, 3),
                            receipt_sha256="a" * 64,
                        )
                        for i, b in enumerate(full.bars)
                        if i in self.empty
                    ),
                }
            )
        )


def test_empty_minutes_cover_a_range_without_creating_a_price(tmp_path):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    request = AnalysisRequest(
        symbol="SPY",
        session="exchange-23h",
        timeframe="15m",
        as_of=utc(2, 46),
        mode="FROZEN_DATA_REPLAY",
    )
    feed = SparseNightFeed({2, *range(15, 30)})
    source = fetch_bundle(request, settings, provider=feed)
    (bar,) = source.bars
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (110, 111, 99, 104, 140)
    assert bar.observed_at == utc(5, 3)
    (proof,) = source.no_trade_intervals
    assert (proof.start_at, proof.end_at) == (utc(2, 15), utc(2, 30))
    assert source.expected_bar_starts == (utc(2, 0), utc(2, 15))
    assert not missing_intervals(source)
    assert fetch_bundle(request, settings, provider=feed) == source
    assert len(feed.calls) == 1
    assert SnapshotStore(tmp_path).load(source.snapshot_id) == source
    assert prepare_bundle(request, source).no_trade_intervals == (proof,)


def test_no_trade_receipt_proves_a_wick_window_only_when_received(tmp_path):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    request = AnalysisRequest(
        symbol="SPY", session="exchange-23h", timeframe="1m", as_of=utc(2, 18)
    )
    source = fetch_bundle(request, settings, provider=SparseNightFeed({1}))
    day = source.bars[0].session_date
    periods = tuple(
        OutlookPeriod(
            start_at=utc(2, minute), end_at=utc(2, minute + 1), sessions=(day,), end_session=day
        )
        for minute in (1, 2)
    )
    spec = EventSpec(
        "ADVANCE_FIRST_1M_TEST", "1m", 2, "BARS", "CARD", "advance_first", "CONFIRMED_FIRST", "YES"
    )
    levels = tuple(
        OutlookCondition(
            role=role,
            condition=LevelCondition(
                kind=kind,
                side=side,
                op=op,
                price=price,
                active_from=utc(2, 1),
                reason="test",
                coordinate_id=source.provenance.price_coordinate_id,
            ),
        )
        for role, kind, side, op, price in (
            ("ADVANCE", "CONFIRMATION", "HIGH", ">=", 109),
            ("INVALIDATION", "INVALIDATION", "LOW", "<=", 80),
        )
    )
    case = OutlookCase(
        scenario_id="scenario",
        structure_key="structure",
        slot="PRIMARY",
        condition_audit_version="typed-v1",
        conditions=levels,
    )
    before = intraday_outlook_window(
        source, day, periods, 2, outcome_as_of=utc(5, 2), require_actual_receipt=True
    )
    assert evaluate_outlook_event(spec, case, before).status == "INCOMPLETE_DATA"
    after = intraday_outlook_window(
        source, day, periods, 2, outcome_as_of=utc(5, 4), require_actual_receipt=True
    )
    advanced = evaluate_outlook_event(spec, case, after)
    assert advanced.status == "CONFIRMED_FIRST"
    assert advanced.condition_audit.no_trade_receipts == ("a" * 64, None)
    assert advanced.condition_audit.first_touches[0].observable_at == utc(5, 3)
    close = levels[0].model_copy(
        update={"condition": levels[0].condition.model_copy(update={"side": "CLOSE"})}
    )
    close_case = case.model_copy(update={"conditions": (close, levels[1])})
    result = evaluate_outlook_event(spec, close_case, after)
    assert result.status == "INCOMPLETE_DATA"
    assert result.evidence[0] == "NO_TRADE_CLOSE_UNAVAILABLE"


@pytest.mark.parametrize("early_evidence", ["NO_TRADE", "CLOSE_ONLY"])
def test_independent_watch_keeps_each_conditions_evidence_gap(early_evidence):
    instrument = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h")
    day = utc(2, 21).date()
    source = NightMinuteFeed().fetch(instrument, day, day, utc(2, 21), timeframe="1m")
    signal, before, hit, *_ = source.bars
    hit = hit.model_copy(update={"close": 115, "high": 116})
    origin = source.model_copy(update={"bars": (signal,), "raw_bars": (signal,)})
    if early_evidence == "NO_TRADE":
        bars = (signal, hit)
        empty = NoTradeInterval(
            start_at=before.start_at,
            end_at=before.end_at,
            session_date=day,
            available_at=before.usable_at,
            observed_at=before.observed_at,
            receipt_sha256="a" * 64,
        )
        source = source.model_copy(update={"no_trade_intervals": (empty,)})
    else:
        close_only = before.model_copy(
            update={
                "open": before.close,
                "high": before.close,
                "low": before.close,
                "range_source": "CLOSE_ONLY",
            }
        )
        bars = (signal, close_only, hit)
    source = source.model_copy(update={"bars": bars, "raw_bars": bars})
    conditions = tuple(
        LevelCondition(
            kind=kind,
            side=side,
            op=">",
            price=112,
            active_from=before.start_at,
            coordinate_id="test",
            reason="fixture",
        )
        for side, kind in (("CLOSE", "CONFIRMATION"), ("HIGH", "STAGE_EXIT"))
    )
    terms = SimpleNamespace(
        instrument_id=source.instrument.instrument_id,
        scope=source.instrument.us_equity_calendar,
        feed="sip",
        adjustment="provider_all",
        timeframe="1m",
        input_snapshot_id=origin.snapshot_id,
        source_raw_bar_id=signal.bar_id,
        issued_at=before.start_at,
        nominal_delay_minutes=15,
        conditions=conditions,
        watch_id="watch",
        periods=tuple(
            OutlookPeriod(start_at=b.start_at, end_at=b.end_at, end_session=day, sessions=(day,))
            for b in (before, hit)
        ),
    )
    outcome = evaluate_watch_window(terms, origin, source)
    assert outcome["status"] == "TOUCHED"
    assert {row["condition"].side: row["after_gap"] for row in outcome["hits"]} == {
        "CLOSE": early_evidence == "NO_TRADE",
        "HIGH": early_evidence == "CLOSE_ONLY",
    }


def test_first_overnight_touch_waits_for_an_earlier_late_receipt():
    instrument = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h")
    day = utc(2, 20).date()
    source = NightMinuteFeed().fetch(instrument, day, day, utc(2, 20), timeframe="1m")
    one, hit, *_ = source.bars
    two = hit.model_copy(update={"high": 120, "observed_at": utc(2, 18)})
    one = one.model_copy(update={"observed_at": utc(2, 21)})
    close = datetime(2026, 12, 5, 1, tzinfo=UTC)
    prior = one.model_copy(
        update={
            "start_at": close - timedelta(minutes=1),
            "end_at": close,
            "observed_at": close + timedelta(minutes=15),
            "available_at": close + timedelta(minutes=15),
            "session_date": close.date() - timedelta(days=1),
        }
    )
    seeded = source.model_copy(
        update={
            "as_of": prior.usable_at,
            "bars": (prior,),
            "raw_bars": (prior,),
            "sessions": (prior.session_date,),
            "expected_bar_starts": (prior.start_at,),
        }
    )
    prices = (prior, one, two)
    current = source.model_copy(
        update={
            "as_of": utc(2, 17),
            "bars": prices,
            "raw_bars": prices,
            "sessions": (prior.session_date, day),
            "expected_bar_starts": tuple(b.start_at for b in prices),
            "provenance": source.provenance.model_copy(
                update={"nominal_session_delay_minutes": 15}
            ),
        }
    )
    window = SimpleNamespace(start_at=prior.start_at, anchor_times=())
    level = LevelCondition(
        kind="CONFIRMATION",
        side="HIGH",
        op=">",
        price=115,
        active_from=seeded.as_of,
        coordinate_id="test",
        reason="fixture",
    )
    card = SimpleNamespace(conditions=(level,), structure_key="same")
    previous = SimpleNamespace(
        symbol="SPY",
        timeframe="1m",
        as_of=seeded.as_of,
        evidence_as_of=None,
        last_bar_id=prior.bar_id,
        last_bar_end_at=prior.end_at,
        mode="FROZEN_DATA_REPLAY",
        cards=(card,),
        engine_version="engine",
        config_hash="policy",
        brief_digest="previous",
        price_coordinate_id="test",
        window=window,
    )
    brief = SimpleNamespace(
        timeframe="1m",
        engine_version="engine",
        config_hash="policy",
        cards=(card,),
        status="OK",
        window=window,
    )
    run = SimpleNamespace(brief=brief, prepared=current, source=current)
    ask = AnalysisRequest(
        symbol="SPY", timeframe="1m", as_of=current.as_of, mode="LIVE", evidence_as_of=utc(2, 20)
    )
    before = _last_night(run, ask, (previous, seeded)).witnesses[0]
    assert before.after_gap and before.available_at == utc(2, 18)
    after = _last_night(
        run, ask.model_copy(update={"evidence_as_of": utc(2, 21)}), (previous, seeded)
    ).witnesses[0]
    assert not after.after_gap and after.available_at == utc(2, 21)


def test_extended_fetch_uses_trade_date_cache_and_actual_first_receipts(tmp_path):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    feed = NightMinuteFeed()
    request = AnalysisRequest(
        symbol="SPY", session="exchange-23h", timeframe="15m", as_of=utc(2, 32)
    )
    first = fetch_bundle(request, settings, provider=feed)
    assert first.bars[0].start_at == utc(2, 0)
    assert first.bars[-1].end_at == utc(2, 15)
    assert first.bars[-1].session_date.isoformat() == "2026-12-07"
    assert first.as_of == utc(2, 32)
    assert feed.calls[-1][2] == utc(2, 30)
    assert fetch_bundle(request, settings, provider=feed) == first
    assert len(feed.calls) == 1
    extended = fetch_bundle(
        request.model_copy(update={"as_of": utc(2, 46)}), settings, provider=feed
    )
    assert [bar.end_at for bar in extended.bars] == [utc(2, 15), utc(2, 30)]
    assert [bar.observed_at for bar in extended.bars] == [utc(5, 1), utc(5, 2)]
    assert feed.calls[-1][2] == utc(2, 45)
    assert SnapshotStore(tmp_path).load(extended.snapshot_id) == extended

    frozen = request.model_copy(update={"session": "regular", "as_of": extended.as_of})
    with pytest.raises(InputError, match="SNAPSHOT_SESSION_MISMATCH"):
        prepare_bundle(frozen, extended)
    with pytest.raises(InputError, match="US_23H_FEED_UNAVAILABLE"):
        fetch_bundle(request.model_copy(update={"feed": "iex"}), settings, provider=feed)


def test_credential_rotation_does_not_borrow_other_accounts_first_receipts(tmp_path):
    class ScopedFeed(NightMinuteFeed):
        def __init__(self, binding):
            super().__init__()
            self.account_binding = binding

        def fetch(self, *args, **kwargs):
            bundle = super().fetch(*args, **kwargs)
            return bundle.model_copy(
                update={
                    "provenance": bundle.provenance.model_copy(
                        update={"alpaca_account_binding": self.account_binding}
                    )
                }
            )

    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    request = AnalysisRequest(
        symbol="SPY", session="exchange-23h", timeframe="15m", as_of=utc(2, 32)
    )
    feed_a, feed_b = ScopedFeed("a" * 64), ScopedFeed("b" * 64)
    first = fetch_bundle(request, settings, provider=feed_a)
    second = fetch_bundle(request, settings, provider=feed_b)
    assert len(feed_a.calls) == len(feed_b.calls) == 1
    assert first.provenance.alpaca_account_binding != second.provenance.alpaca_account_binding
    assert (
        first.provenance.provider_adjustment_generation
        != second.provenance.provider_adjustment_generation
    )
    assert fetch_bundle(request, settings, provider=feed_a) == first
    assert len(feed_a.calls) == 1


def test_normal_cli_fetch_analyze_and_replay_use_frozen_session(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            observed = utc(5, 10)
            return observed.astimezone(tz) if tz is not None else observed.replace(tzinfo=None)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main, "datetime", Clock)
    feed = NightMinuteFeed()
    monkeypatch.setattr(us_extended, "AlpacaProvider", lambda *args, **kwargs: feed)
    (tmp_path / "config.local.yaml").write_text("data:\n  delayed_access_buffer_minutes: 15\n")
    cli = CliRunner()
    got = cli.invoke(
        app,
        [
            "data",
            "fetch",
            "SPY",
            "--session",
            "exchange-23h",
            "--timeframe",
            "1m",
            "--as-of",
            "2026-12-07T03:20:00Z",
        ],
    )
    assert got.exit_code == 0, got.output
    data = json.loads(got.output)
    assert data["bars"] == 65
    assert data["session_profile"] == "nyse-arca-23h-v1"
    identity = data["snapshot_id"]
    args = ["analyze", "SPY", "--snapshot", identity, "--offline", "--json", "--format", "json"]
    result = cli.invoke(app, args)
    assert result.exit_code == 0, result.output
    analysis = json.loads(result.output)
    assert analysis["instrument"]["us_equity_calendar"] == "nyse-arca-23h-v1"
    assert analysis["last_bar_end_at"] == "2026-12-07T03:05:00Z"
    conflict = cli.invoke(app, [*args, "--session", "regular"])
    assert conflict.exit_code == 2
    assert "SNAPSHOT_SESSION_MISMATCH" in conflict.output
    wrong_date = cli.invoke(app, [*args, "--as-of", "2026-12-07"])
    assert wrong_date.exit_code == 2
    assert "requested session is not complete yet" in wrong_date.output
    replayed = cli.invoke(app, ["replay", identity, "--step", "5", "--output", "night.jsonl"])
    assert replayed.exit_code == 0, replayed.output
    assert json.loads(replayed.output)["reports"] == 2
    assert len(feed.calls) == 1

    store = SnapshotStore(Settings().cache.directory)
    regular = demo_bundle("SPY", timeframe="1m")
    regular = regular.model_copy(
        update={
            "provenance": regular.provenance.model_copy(
                update={"feed": "sip", "adjustment": "provider_all"}
            )
        }
    )
    regular_id = store.save(regular)
    summary = cli.invoke(
        app, ["analyze", "SPY", "--offline", "--format", "json", "--json", "--snapshot", regular_id]
    )
    assert summary.exit_code == 0, summary.output
    pointers = sorted((tmp_path / "reports" / "SPY").rglob("latest_1m_*_sip*.json"))
    assert len(pointers) == 2
    assert sum("nyse-arca-23h-v1" in pointer.name for pointer in pointers) == 1
    base = ["brief", "SPY", "--offline", "--json", "--format", "json", "--snapshot"]
    for snapshot in (regular_id, identity):
        published = cli.invoke(app, [*base, snapshot])
        assert published.exit_code == 0, published.output
    for scope, expected in (("regular", None), ("exchange-23h", "nyse-arca-23h-v1")):
        outcome = cli.invoke(app, ["history", "SPY", "--session", scope, "--json"])
        assert outcome.exit_code == 0, outcome.output
        records = json.loads(outcome.output)
        assert len(records) == 1
        assert records[0].get("us_equity_calendar") == expected
    history = HistoryStore(Settings().cache.directory)
    extended_row = history.query("SPY", session="exchange-23h")[0]
    brief = history.load(extended_row)
    assert history.previous(brief) is None
    retry = cli.invoke(
        app,
        [
            "brief",
            "SPY",
            "--offline",
            "--json",
            "--details",
            "--format",
            "md",
            "--snapshot",
            identity,
        ],
    )
    assert retry.exit_code == 0, retry.output
    assert json.loads(retry.output)["brief_digest"] == brief.brief_digest
    assert [row["brief_digest"] for row in history.query("SPY", session="exchange-23h")] == [
        brief.brief_digest
    ]
    reports = tuple((tmp_path / "reports" / "SPY" / "archive" / "brief").glob("*/report.md"))
    assert len(reports) == 1
    assert not (reports[0].parent / "issuance.json").exists()
    assert "决策时点 夜盘 · 信号栏 夜盘" in reports[0].read_text()
    assert (
        us_scoped_phase_text(brief.model_copy(update={"as_of": utc(9, 21)}))
        == "交易阶段 · 决策时点 盘前 · 信号栏 夜盘"
    )
    anchor = store.load(identity).raw_bars[1].start_at.isoformat()
    changed = cli.invoke(app, [*base, identity, "--anchor", anchor])
    assert changed.exit_code == 0, changed.output
    changed_data = json.loads(changed.output)
    assert changed_data["brief_digest"] != brief.brief_digest
    assert changed_data["previous"]["previous_digest"] == brief.brief_digest
    assert len(history.query("SPY", session="exchange-23h")) == 2
    with pytest.raises(DataError, match="SETTLEMENT_SOURCE_MISMATCH"):
        SettlementStore(Settings().cache.directory).settle_brief(
            brief, Path(extended_row["report_path"]), regular
        )


def test_regular_archive_cannot_be_relabelled_as_extended(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = demo_bundle("SPY", timeframe="15m")
    identity = SnapshotStore(Settings().cache.directory).save(source)
    cli = CliRunner()
    result = cli.invoke(
        app, ["analyze", "SPY", "--snapshot", identity, "--offline", "--session", "exchange-23h"]
    )
    assert result.exit_code == 2
    assert "SNAPSHOT_SESSION_MISMATCH" in result.output
