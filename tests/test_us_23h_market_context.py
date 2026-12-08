import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from elliottwaver.brief import build_brief
from elliottwaver.cli.main import app
from elliottwaver.config import IndexGuidanceConfig, Settings
from elliottwaver.data.alpaca_provider import EXTENDED_MINUTE_PARSER_VERSION
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import as_weekly, intraday_windows
from elliottwaver.data.router import route_symbol, with_us_session
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import InputError
from elliottwaver.evaluation.decisions import (
    _event_rows,
    evaluate_protocol,
    read_evaluation_manifest,
)
from elliottwaver.evaluation.forward import live_receipt_key, live_reports
from elliottwaver.evaluation.outcomes import (
    close_band,
    intraday_outlook_window,
    live_legacy_window,
    outlook_window,
    scoped_following_periods,
)
from elliottwaver.evaluation.replay import replay_requests
from elliottwaver.evaluation.replay_artifact import read_replay_artifact
from elliottwaver.evaluation.session_grid import calendar_slots
from elliottwaver.index_context import describe_events, describe_reference, describe_scoped_breadth
from elliottwaver.index_intraday import relative_volume
from elliottwaver.schemas.index_context import (
    EventCoverage,
    EventVersion,
    IndexContextDataset,
    WaveConstituentBar,
    WaveConstituentRoster,
)
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Bar,
    MarketDataBundle,
    NoTradeInterval,
    Provenance,
    USOfficialClose,
)
from elliottwaver.schemas.outlook import OutlookCase, OutlookCondition, OutlookEvent, OutlookPeriod
from elliottwaver.schemas.wave import LevelCondition
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.session_market_context import describe_session_gaps
from elliottwaver.visualization.brief_formatter import publish_brief

ET = ZoneInfo("America/New_York")


def clock(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


def calendar(symbol, start, end):
    instrument = with_us_session(route_symbol(symbol), Settings().data, "exchange-23h")
    instrument = instrument.model_copy(
        update={
            "instrument_id": f"alpaca:{symbol.lower()}",
            "identity_verified": True,
            "exchange": "ARCA",
        }
    )
    return instrument, load_calendar(instrument, date(2026, 12, start), date(2026, 12, end))


def bar(opened, closed, day, price, *, volume=1, observed_at=None):
    return Bar(
        start_at=opened,
        end_at=closed,
        session_date=day,
        available_at=closed + timedelta(minutes=20),
        observed_at=observed_at or closed + timedelta(minutes=20),
        open=price,
        high=price,
        low=price,
        close=price,
        volume=volume,
    )


def bundle(instrument, schedule, bars, at, *, raw=None, timeframe="15m", receipts=()):
    return MarketDataBundle(
        instrument=instrument,
        timeframe=timeframe,
        as_of=at,
        bars=tuple(bars),
        raw_bars=tuple(raw or bars),
        sessions=schedule.dates,
        expected_bar_starts=tuple(row.start_at for row in bars) if timeframe != "1d" else (),
        us_official_closes=receipts,
        provenance=Provenance(
            provider="alpaca",
            feed="sip",
            adjustment="provider_all",
            price_coordinate_id="basis",
            provider_adjustment_generation="a" * 64,
            basis_date=bars[-1].session_date,
            session_profile="nyse-arca-23h-v1",
            calendar_version=schedule.version,
            fetched_at=at,
            requested_start=bars[0].session_date,
            requested_end=bars[-1].session_date,
        ),
    )


def test_relative_volume_compares_postmarket_ordinal_on_early_close_and_uses_receipts():
    instrument, schedule = calendar("SPY", 18, 24)
    late_at = clock(24, 15)
    at = clock(24, 14)
    rows = []
    for day, volume in [(18, 10), (21, 20), (22, 30), (23, 1000), (24, 60)]:
        session = schedule.session(date(2026, 12, day))
        post = next(row for row in session.phases if row.phase == "POST_MARKET")
        slot = next(row for row in intraday_windows(session, 15) if row[0] == post.open_at)
        rows.append(
            bar(*slot, session.date, 100, volume=volume, observed_at=late_at if day == 23 else None)
        )
    assert rows[0].start_at.astimezone(ET).hour == 16
    assert rows[-1].start_at.astimezone(ET).hour == 13
    source = bundle(instrument, schedule, rows, at)
    reading = relative_volume(
        source,
        IndexGuidanceConfig(volume_history_sessions=4, min_volume_sessions=3),
        observed_by=at,
    )
    assert (reading.phase, reading.phase_slot, reading.eligible_days, reading.sample_days) == (
        "POST_MARKET",
        1,
        4,
        3,
    )
    assert reading.value == 3.0


def test_phase_gaps_keep_full_and_official_closes_separate_and_do_not_use_late_correction():
    instrument, schedule = calendar("SPY", 7, 8)
    previous, current = (schedule.session(date(2026, 12, day)) for day in (7, 8))
    at = clock(8, 10, 10)
    opened, closed = previous.open_at, previous.close_at
    core = next(p.close_at for p in previous.phases if p.phase == "REGULAR")
    official = USOfficialClose(
        symbol="SPY",
        asset_id=instrument.instrument_id,
        session_date=previous.date,
        core_close_at=core,
        source_at=core,
        observed_at=core + timedelta(seconds=1),
        listing_exchange="ARCA",
        venue="P",
        tape="B",
        condition="M",
        trade_id=1,
        price=51,
        receipt_sha256="c" * 64,
    )
    late = official.model_copy(
        update={
            "condition": "9",
            "price": 52,
            "trade_id": 2,
            "observed_at": at + timedelta(minutes=1),
        }
    )
    daily = bundle(
        instrument,
        schedule,
        [bar(opened, closed, previous.date, 100)],
        at,
        raw=[bar(opened, closed, previous.date, 50)],
        timeframe="1d",
        receipts=(official,),
    )
    phases = [p for p in current.phases if p.phase in {"OVERNIGHT", "REGULAR"}]
    pairs = [
        (
            bar(p.open_at, p.open_at + timedelta(minutes=15), current.date, price),
            bar(p.open_at, p.open_at + timedelta(minutes=15), current.date, price / 2),
        )
        for p, price in zip(phases, (106, 104), strict=True)
    ]
    intraday = bundle(
        instrument,
        schedule,
        [pair[0] for pair in pairs],
        at,
        raw=[pair[1] for pair in pairs],
        receipts=tuple(
            sorted(
                (official, late), key=lambda row: (row.session_date, row.source_at, row.evidence_id)
            )
        ),
    )
    readings = describe_session_gaps(intraday, daily, at, at, buffer_minutes=20)
    physical = intraday.model_copy(update={"us_official_closes": (official,)})
    assert readings == describe_session_gaps(physical, daily, at, at, buffer_minutes=20)
    assert [r.status for r in readings] == ["AVAILABLE"] * 3
    assert [r.comparable_close for r in readings] == [100, 102, 102]
    assert readings[0].gap_pct == pytest.approx(6)
    assert readings[1].base_evidence_id == official.evidence_id
    assert readings[2].opening_bar_id == pairs[1][1].bar_id
    assert (
        describe_session_gaps(intraday, daily, at, late.observed_at, buffer_minutes=20)[2].gap_pct
        == 0
    )
    no_night_open = bundle(instrument, schedule, [pairs[1][0]], at, raw=[pairs[1][1]])
    assert (
        describe_session_gaps(no_night_open, daily, at, at, buffer_minutes=20)[0].status
        == "MISSING_OPEN"
    )


def test_stock_events_use_trade_date_and_own_subject_and_hide_late_withdrawal():
    instrument, schedule = calendar("AAPL", 14, 15)
    day = schedule.session(date(2026, 12, 14))
    market_at, cutoff = clock(13, 21, 40), clock(13, 21, 45)
    first = bar(day.open_at, day.open_at + timedelta(minutes=15), day.date, 100)
    source = bundle(instrument, schedule, [first], market_at)
    entries = [
        EventVersion(
            event_id=key,
            revision=1,
            symbol=symbol,
            kind="EARNINGS",
            source="fixture",
            announcement_at=clock(13, 20),
            received_at=received,
            expected_at=when,
        )
        for key, symbol, received, when in [
            ("previous", "AAPL", clock(13, 20), clock(13, 20, 59)),
            ("observed", "AAPL", clock(13, 21, 41), clock(13, 21, 5)),
            ("other", "MSFT", clock(13, 20), clock(14, 9, 35)),
        ]
    ]
    later = entries[1].model_copy(
        update={"revision": 2, "received_at": clock(13, 21, 50), "withdrawn": True}
    )
    data = IndexContextDataset(
        version="1.1",
        symbol="AAPL",
        subject_role="STOCK",
        session_profile="nyse-arca-23h-v1",
        events=(*entries, later),
        event_coverage=(
            EventCoverage(
                kind="EARNINGS",
                source="fixture",
                known_at=clock(13, 20),
                start=day.date,
                end=date(2026, 12, 31),
                symbols=("AAPL",),
            ),
        ),
    )
    brief = SimpleNamespace(
        symbol="AAPL", as_of=market_at, evidence_as_of=cutoff, mode="LIVE", index_guidance=None
    )
    short = describe_events(brief, source, data, IndexGuidanceConfig())[0]
    assert short.start == day.date and [row.event_id for row in short.events] == ["observed"]
    assert short.earnings_status == "AVAILABLE" and short.earnings_event_weight is None
    assert short.rebalance_status == "NOT_APPLICABLE"
    brief.evidence_as_of = later.received_at
    assert not describe_events(brief, source, data, IndexGuidanceConfig())[0].events


def test_etf_breadth_uses_whole_roster_known_at_session_start_and_reports_two_denominators():
    instrument, schedule = calendar("SPY", 14, 15)
    previous, day = (schedule.session(date(2026, 12, d)) for d in (14, 15))
    ready = day.close_at + timedelta(minutes=25)
    daily = bundle(
        instrument,
        schedule,
        [bar(s.open_at, s.close_at, s.date, 100) for s in (previous, day)],
        ready,
        timeframe="1d",
    )
    roster = WaveConstituentRoster(
        source="holdings",
        revision=1,
        announced_at=day.open_at - timedelta(minutes=20),
        received_at=day.open_at - timedelta(minutes=5),
        effective_from=day.date,
        effective_through=day.date,
        members=[{"symbol": "AA", "weight": 0.8}, {"symbol": "BB", "weight": 0.2}],
    )
    late = roster.model_copy(
        update={
            "revision": 2,
            "received_at": day.open_at + timedelta(minutes=1),
            "members": tuple(reversed(roster.members[:1])),
        }
    )
    late = late.model_copy(
        update={"members": (roster.members[0].model_copy(update={"weight": 1.0}),)}
    )
    holdings = tuple(
        WaveConstituentBar(
            symbol="AA",
            source="close",
            revision=1,
            timeframe="1d",
            session=s.date,
            start_at=s.open_at,
            end_at=s.close_at,
            available_at=s.close_at,
            received_at=s.close_at,
            basis="all",
            close=price,
        )
        for s, price in ((previous, 90), (day, 100))
    )
    data = IndexContextDataset(
        version="1.1",
        symbol="SPY",
        subject_role="ETF",
        session_profile="nyse-arca-23h-v1",
        wave_rosters=(roster, late),
        wave_bars=holdings,
    )
    result = describe_scoped_breadth(data, daily, day.date, previous.date, ready, ready, 0.7)
    assert result.status == "INSUFFICIENT_COVERAGE"
    assert (
        result.members,
        result.comparable,
        result.rising,
        result.member_coverage,
        result.weight_coverage,
    ) == (2, 1, 1, 0.5, 0.8)
    ref_inst, _ = calendar("QQQ", 14, 15)
    peer = daily.model_copy(update={"instrument": ref_inst})
    assert describe_reference(daily, peer, "QQQ", ready, 1).status == "AVAILABLE"
    regular = peer.model_copy(update={"instrument": route_symbol("QQQ")})
    assert describe_reference(daily, regular, "QQQ", ready, 1).status == "NOT_COMPARABLE"


def test_scoped_replay_step_counts_missing_and_empty_without_shifting_signal_and_matches_physical_prefix():
    instrument, schedule = calendar("SPY", 8, 8)
    day = schedule.session(date(2026, 12, 8))
    slots = tuple(intraday_windows(day, 15))[:69]
    bars = tuple(
        bar(a, b, day.date, 100 + i % 8) for i, (a, b) in enumerate(slots) if i not in {61, 63}
    )
    raw = tuple(
        row.model_copy(update={"available_at": row.end_at + timedelta(minutes=49)})
        if row.start_at == slots[65][0]
        else row
        for row in bars
    )
    source = bundle(instrument, schedule, bars, slots[-1][1] + timedelta(minutes=20), raw=raw)
    empty = NoTradeInterval(
        start_at=slots[63][0],
        end_at=slots[63][1],
        session_date=day.date,
        available_at=slots[63][1] + timedelta(minutes=20),
        observed_at=slots[63][1] + timedelta(minutes=20),
        receipt_sha256="e" * 64,
    )
    source = MarketDataBundle.model_validate(
        source.model_copy(
            update={
                "expected_bar_starts": tuple(slot[0] for slot in slots),
                "no_trade_intervals": (empty,),
                "provenance": source.provenance.model_copy(
                    update={"nominal_session_delay_minutes": 20}
                ),
            }
        )
    )
    counts = {}
    requests = tuple(replay_requests(source, step=2, allow_gaps=True, grid_counts=counts))
    assert [req.bar_end_at for req in requests] == [slots[i][1] for i in (59, 65, 67)]
    assert (
        counts["eligible"],
        counts["sampled"],
        counts["missing"],
        counts["verified_empty"],
        counts["priced"],
    ) == (10, 5, 1, 1, 3)
    req = requests[1]
    assert req.as_of == slots[65][1] + timedelta(minutes=49)
    # The later physical 66th slot has already reached its nominal timestamp,
    # but it cannot become the decision of slot 65.
    retained = [
        (a, r)
        for a, r in zip(bars, raw, strict=True)
        if r.end_at <= slots[65][1] and max(a.usable_at, r.usable_at) <= req.as_of
    ]
    partial_bars, partial_raw = zip(*retained, strict=True)
    physical = MarketDataBundle.model_validate(
        source.model_copy(
            update={
                "bars": partial_bars,
                "raw_bars": partial_raw,
                "as_of": req.as_of,
                "expected_bar_starts": tuple(slot[0] for slot in slots[:66]),
                "provenance": source.provenance.model_copy(
                    update={"price_coordinate_id": "independent-prefix", "factor_hash": "prefixed"}
                ),
            }
        )
    )
    assert prepare_bundle(req, source) == prepare_bundle(req, physical)
    direct = AnalysisService().analyze_bundle(req, physical)
    assert direct.last_bar_end_at == slots[65][1]
    assert direct.result_digest == AnalysisService().analyze_bundle(req, source).result_digest


def test_scoped_replay_publishes_empty_result_with_explicit_due_slot_denominator(
    tmp_path, monkeypatch
):
    instrument, schedule = calendar("SPY", 7, 8)
    previous = schedule.session(date(2026, 12, 7))
    current = schedule.session(date(2026, 12, 8))
    bars = tuple(bar(a, b, previous.date, 100) for a, b in intraday_windows(previous, 15))
    source = bundle(instrument, schedule, bars, current.open_at + timedelta(minutes=55))
    source = source.model_copy(
        update={
            "provenance": source.provenance.model_copy(
                update={
                    "nominal_session_delay_minutes": 20,
                    "requested_end": current.date,
                }
            )
        }
    )
    monkeypatch.chdir(tmp_path)
    store = SnapshotStore(Settings().cache.directory)
    key = store.save(source)
    result = CliRunner().invoke(
        app, ["replay", key, "--start", str(current.date), "--output", "out.jsonl"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["reports"] == 0
    artifact, manifest = read_replay_artifact(tmp_path / "out.jsonl")
    assert manifest["receipt_policy"] == "NOMINAL_FROZEN_ONLY"
    assert manifest["scoped_slot_audit"]["sampled"] == manifest["scoped_slot_audit"]["missing"] == 2
    assert artifact.read_text() == ""


def scoped_protocol(tmp_path, slots, source, day, *, step, audit_at=None):
    store = SnapshotStore(tmp_path / "cache")
    source = MarketDataBundle.model_validate(
        source.model_copy(
            update={
                "provenance": source.provenance.model_copy(
                    update={
                        "nominal_session_delay_minutes": 20,
                        "parser_version": EXTENDED_MINUTE_PARSER_VERSION,
                    }
                ),
                "expected_bar_starts": tuple(
                    a for a, b in slots if b + timedelta(minutes=20) <= source.as_of
                ),
            }
        )
    )
    profile = source.instrument.scoped_us_calendar
    schedule = load_calendar(source.instrument, day, day)
    scope = dict(
        profile=profile,
        instrument_id=source.instrument.instrument_id,
        feed="sip",
        adjustment="provider_all",
        calendar_version=schedule.version,
        nominal_delay_minutes=20,
    )
    protocol = {
        "protocol_version": "1",
        "cache_root": str(store.root),
        "samples": [
            {
                "symbol": source.instrument.canonical_symbol,
                "asset_type": "EQUITY",
                "source_timeframe": "15m",
                "snapshot_id": store.save(source),
                "session_scope": scope,
            }
        ],
        "grid": {"start": str(day), "end": str(day), "cadence": "EVERY_BAR", "step": step},
        "events": [],
        "allow_gaps": True,
    }
    if audit_at is not None:
        protocol["data_status"] = "SEALED_FORWARD_HOLDOUT"
        protocol["grid"].update(outcome_as_of=audit_at.isoformat(), receipt_grace_minutes=5)
    path = tmp_path / "protocol.json"
    path.write_text(json.dumps(protocol))
    return path, protocol, source, store


def read_decision_rows(path):
    return [json.loads(row) for row in (path / "decisions.jsonl").read_text().splitlines()]


def test_registered_grid_keeps_an_unknown_native_day_and_an_incomplete_week():
    instrument = with_us_session(
        route_symbol("VIX"), Settings(data={"us_index_feed": "yahoo-index"}).data, "native"
    )
    start, end = date(2026, 11, 23), date(2026, 11, 27)
    schedule = load_calendar(instrument, start, end)
    slots = tuple(calendar_slots(schedule, start, end, "60m", 20))
    assert sum(slot.verified for slot in slots) == 42  # 7 pre-market and 7 regular each day.
    assert [slot.day for slot in slots if not slot.verified] == [date(2026, 11, 26), end]
    assert all(
        slot.start is None and slot.nominal_at is None for slot in slots if not slot.verified
    )
    (week,) = calendar_slots(schedule, start, end, "1w", 20)
    assert not week.verified and week.day == end


def test_scoped_five_slot_label_requires_verified_empty_receipt_and_keeps_original_expiry():
    instrument, schedule = calendar("SPY", 7, 8)
    first, second = schedule.sessions[:2]
    signal = bar(first.close_at - timedelta(minutes=15), first.close_at, first.date, 100)
    slots = tuple(intraday_windows(second, 15))[:5]
    tail = slots[-1][1] + timedelta(minutes=20)
    late = tail + timedelta(minutes=7)
    empty = NoTradeInterval(
        start_at=slots[2][0],
        end_at=slots[2][1],
        session_date=second.date,
        available_at=slots[2][1] + timedelta(minutes=20),
        observed_at=late,
        receipt_sha256="e" * 64,
    )
    source = bundle(
        instrument,
        schedule,
        [signal, *(bar(a, b, second.date, 101) for i, (a, b) in enumerate(slots) if i != 2)],
        tail,
    )
    source = MarketDataBundle.model_validate(
        source.model_copy(
            update={
                "expected_bar_starts": (signal.start_at, *(a for a, _ in slots)),
                "no_trade_intervals": (empty,),
                "provenance": source.provenance.model_copy(
                    update={"nominal_session_delay_minutes": 20, "fetched_at": late}
                ),
            }
        )
    )
    periods = [
        OutlookPeriod(start_at=a, end_at=b, end_session=second.date, sessions=(second.date,))
        for a, b in slots
    ]
    event = "ADVANCE_FIRST_15M_5B_V1"
    case = OutlookCase(
        scenario_id="fixture",
        structure_key="fixture",
        slot="PRIMARY",
        condition_audit_version="typed-v1",
        events=(OutlookEvent(event_id=event, state="DEFINED"),),
        conditions=(
            OutlookCondition(
                role="ADVANCE",
                source_index=0,
                condition=LevelCondition(
                    kind="CONFIRMATION",
                    side="HIGH",
                    op=">",
                    price=120,
                    active_from=signal.usable_at,
                    reason="advance",
                    coordinate_id="basis",
                ),
            ),
            OutlookCondition(
                role="INVALIDATION",
                source_index=1,
                condition=LevelCondition(
                    kind="INVALIDATION",
                    side="LOW",
                    op="<",
                    price=90,
                    active_from=signal.usable_at,
                    reason="exit",
                    coordinate_id="basis",
                ),
            ),
        ),
    )

    def evaluate(evidence, cutoff, frozen_case=case):
        return _event_rows(
            {"events": [event], "grid": {"outcome_as_of": cutoff.isoformat()}},
            {
                "symbol": "SPY",
                "as_of": signal.usable_at.isoformat(),
                "mode": "LIVE",
                "decision_id": "fixture",
                "outlook": {
                    "status": "AVAILABLE",
                    "periods": [p.model_dump(mode="json") for p in periods],
                    "cases": [frozen_case.model_dump(mode="json")],
                },
            },
            evidence,
            SimpleNamespace(timeframe="15m", bars=(signal,), factors=()),
            (),
            1.0,
        )[0]

    before = evaluate(source, tail)
    physically_missing = source.model_copy(update={"no_trade_intervals": ()})
    assert before == evaluate(physically_missing, tail)
    assert before["status"] == "INCOMPLETE_DATA" and before["label_available_at"] is None
    ready = evaluate(source, late)
    assert ready["status"] == "EXPIRED" and ready["label_available_at"] == late.isoformat()
    assert (
        ready["due_at"] == slots[-1][1].isoformat()
        and ready["source_hash"] != before["source_hash"]
    )
    assert ready["condition_audit"]["no_trade_receipts"][2] == empty.receipt_sha256
    close = case.conditions[0].model_copy(
        update={"condition": case.conditions[0].condition.model_copy(update={"side": "CLOSE"})}
    )
    assert (
        evaluate(source, late, case.model_copy(update={"conditions": (close, case.conditions[1])}))[
            "status"
        ]
        == "INCOMPLETE_DATA"
    )


@pytest.mark.parametrize("delay", (15, 20, 30))
@pytest.mark.parametrize("frame", ("15m", "1d", "1w"))
def test_scoped_outcome_cutoff_and_due_gap_use_the_declared_delay(frame, delay):
    instrument, schedule = calendar("SPY", 14, 24)
    earlier, terminal = (schedule.session(date(2026, 12, d)) for d in (18, 24))
    assert terminal.close_at == clock(24, 17)  # Early-close holiday week.
    before = terminal.close_at + timedelta(minutes=delay, seconds=-1)
    deadline = terminal.close_at + timedelta(minutes=delay)
    as_of = deadline + timedelta(minutes=1)

    def priced(start, end, day, value):
        return bar(start, end, day, value).model_copy(
            update={
                "available_at": end + timedelta(minutes=delay),
                "observed_at": end + timedelta(minutes=delay),
            }
        )

    members = tuple(s for s in schedule.sessions if earlier.date < s.date <= terminal.date)
    if frame == "15m":
        slots = tuple(intraday_windows(terminal, 15))
        start = slots[-1][0]
        rows = (
            priced(*slots[-2], terminal.date, 100),
            priced(*slots[-1], terminal.date, 103),
        )
        days = (terminal.date,)
    else:
        start = members[0].open_at if frame == "1w" else terminal.open_at
        rows = tuple(
            priced(s.open_at, s.close_at, s.date, 103 if s == terminal else 100)
            for s in schedule.sessions
            if date(2026, 12, 14) <= s.date <= terminal.date
        )
        days = tuple(s.date for s in members) if frame == "1w" else (terminal.date,)
    period = OutlookPeriod(
        start_at=start, end_at=terminal.close_at, sessions=days, end_session=days[-1]
    )

    def source(series):
        data = bundle(
            instrument, schedule, series, as_of, timeframe="1d" if frame == "1w" else frame
        )
        data = data.model_copy(
            update={
                "provenance": data.provenance.model_copy(
                    update={"nominal_session_delay_minutes": delay}
                )
            }
        )
        return as_weekly(data) if frame == "1w" else data

    evaluate = intraday_outlook_window if frame == "15m" else outlook_window
    kwargs = {"require_actual_receipt": True}
    if frame != "15m":
        kwargs["audit_conditions"] = True

    def settle(data, cutoff):
        return evaluate(data, earlier.date, (period,), 1, outcome_as_of=cutoff, **kwargs)

    complete = source(rows)
    from_date = settle(complete, terminal.date)
    assert from_date == settle(complete, deadline)
    assert from_date.close_bar(1).close == 103
    assert settle(complete, before).missing_index(0).status == "RIGHT_CENSORED"
    missing = source(rows[:-1])
    assert settle(missing, before).missing_index(0).status == "RIGHT_CENSORED"
    due_gap = settle(missing, deadline)
    assert due_gap.missing_index(0).status == "INCOMPLETE_DATA"
    assert close_band(due_gap, 100, 1, 1).status == "INCOMPLETE_DATA"


def test_scoped_day_labels_only_cover_sessions_not_open_at_issuance():
    instrument, schedule = calendar("SPY", 7, 11)
    sessions = schedule.sessions[:5]
    bars = [bar(s.open_at, s.close_at, s.date, 100 + i) for i, s in enumerate(sessions)]
    source = bundle(instrument, schedule, bars, bars[-1].usable_at, timeframe="1d")
    readable = sessions[1].open_at + timedelta(minutes=5)
    periods = scoped_following_periods(source, sessions[0].date, 2, readable)
    dates = tuple(p.end_session for p in periods)
    assert [p.start_at for p in periods] == [session.open_at for session in sessions[2:4]]
    settled = live_legacy_window(
        source,
        sessions[0].date,
        2,
        readable_at=readable,
        issuance_dates=dates,
    )
    assert [row.close for row in settled.bars] == [102, 103]
    late_wrong = live_legacy_window(
        source,
        sessions[0].date,
        2,
        readable_at=readable,
        issuance_dates=(sessions[1].date, sessions[2].date),
    )
    assert all(row is None for row in late_wrong.bars)
    assert sessions[1].date in late_wrong.calendar_mismatches


def test_scoped_historical_grid_preserves_missing_empty_and_phase_on_first_night(tmp_path):
    instrument, schedule = calendar("SPY", 7, 7)
    day = schedule.session(date(2026, 12, 7))
    slots = tuple(intraday_windows(day, 15))
    bars = tuple(
        bar(a, b, day.date, 100 + (i // 5) % 6)
        for i, (a, b) in enumerate(slots[:86])
        if i not in {13, 26}
    )
    late_at = slots[81][1] + timedelta(minutes=20)
    raw = tuple(
        row.model_copy(update={"available_at": late_at}) if row.start_at == slots[65][0] else row
        for row in bars
    )
    source = bundle(instrument, schedule, bars, slots[85][1] + timedelta(minutes=20), raw=raw)
    empty = NoTradeInterval(
        start_at=slots[26][0],
        end_at=slots[26][1],
        session_date=day.date,
        available_at=slots[26][1] + timedelta(minutes=20),
        observed_at=slots[26][1] + timedelta(hours=3),
        receipt_sha256="e" * 64,
    )
    source = source.model_copy(update={"no_trade_intervals": (empty,)})
    protocol, spec, source, _ = scoped_protocol(tmp_path, slots, source, day.date, step=13)
    summary = evaluate_protocol(protocol, tmp_path / "evaluated")
    rows = read_decision_rows(tmp_path / "evaluated")
    assert [row["grid_slot_start_at"] for row in rows] == [
        slots[i][0].isoformat() for i in range(0, 92, 13)
    ]
    assert all(row["decision_date"] == "2026-12-07" for row in rows)
    assert rows[0]["grid_slot_start_at"].startswith("2026-12-07T02:00")  # Sunday 21:00 ET
    assert summary["scoped_grid"]["market_evidence"] == {
        "PRICED": 5,
        "MISSING_BAR": 1,
        "VERIFIED_NO_TRADE": 1,
        "SLOT_NOT_DUE": 1,
    }
    assert summary["scoped_grid"]["by_phase"]["OVERNIGHT"] == {
        "PRICED": 1,
        "MISSING_BAR": 1,
        "VERIFIED_NO_TRADE": 1,
    }
    assert rows[2]["grid_no_trade_receipt"] == empty.receipt_sha256
    for row, ordinal in zip(rows[5:7], (65, 78), strict=True):
        matched = next(bar for bar in raw if bar.start_at == slots[ordinal][0])
        assert row["signal_bar_id"] == matched.bar_id
    assert rows[5]["as_of"] == late_at.isoformat() and rows[6]["as_of"] < rows[5]["as_of"]
    assert rows[6]["previous_change"] is None  # A later receipt is not historical context.
    assert (
        read_evaluation_manifest(tmp_path / "evaluated")["evidence"]["mode"] == "FROZEN_DATA_REPLAY"
    )

    spec["samples"][0]["session_scope"]["calendar_version"] = (
        f"{source.instrument.scoped_us_calendar}/wrong"
    )
    protocol.write_text(json.dumps(spec))
    with pytest.raises(InputError, match="registered schedule"):
        evaluate_protocol(protocol, tmp_path / "wrong-calendar")


def test_scoped_forward_counts_zero_in_time_reports_and_requires_original_exact_receipt(tmp_path):
    instrument, schedule = calendar("SPY", 7, 7)
    day = schedule.session(date(2026, 12, 7))
    slots = tuple(intraday_windows(day, 15))
    bars = tuple(bar(a, b, day.date, 100 + (i // 5) % 6) for i, (a, b) in enumerate(slots))
    market_cutoff = slots[-1][1] + timedelta(minutes=20)
    audit_cutoff = market_cutoff + timedelta(minutes=10)
    # Provider-shaped outcome snapshot first received after the cohort's cutoff.
    outcome = bundle(
        instrument,
        schedule,
        [b.model_copy(update={"observed_at": audit_cutoff + timedelta(minutes=1)}) for b in bars],
        market_cutoff,
    )
    protocol, spec, source, store = scoped_protocol(
        tmp_path, slots, outcome, day.date, step=30, audit_at=audit_cutoff
    )
    reports = tmp_path / "reports"
    reports.mkdir()
    summary = evaluate_protocol(protocol, tmp_path / "all-missed", issued_reports=reports)
    assert summary["scoped_grid"]["issuance"] == {"ISSUANCE_MISSED": 4}
    assert summary["evidence"]["matched_receipts"] == 0
    assert read_evaluation_manifest(tmp_path / "all-missed")["evidence"]["matched_receipts"] == 0

    for i, minutes_after in ((60, 3), (90, 6)):
        analysis_cutoff = bars[i].usable_at
        evidence_at = analysis_cutoff + timedelta(minutes=2)
        readable_at = analysis_cutoff + timedelta(minutes=minutes_after)
        published_bars = (*bars[:i], bars[i].model_copy(update={"observed_at": evidence_at}))
        original = source.model_copy(
            update={
                "bars": published_bars,
                "raw_bars": published_bars,
                "as_of": analysis_cutoff,
                "expected_bar_starts": tuple(a for a, _ in slots[: i + 1]),
                "provenance": source.provenance.model_copy(update={"fetched_at": evidence_at}),
            }
        )
        store.save(original)
        run = build_brief(
            AnalysisRequest(
                symbol="SPY",
                timeframe="15m",
                as_of=analysis_cutoff,
                evidence_as_of=evidence_at,
                allow_gaps=True,
            ),
            original,
            Settings(),
            check_windows=False,
            outlook_issued_at=readable_at,
        )
        run = replace(run, brief=run.brief.model_copy(update={"generated_at": readable_at}))
        publish_brief(run, reports, formats=(), clock=lambda at=readable_at: at)

    receipts = live_reports(reports)
    key = live_receipt_key("SPY", "15m", day.date, slots[60][1])
    assert key not in receipts  # Regular or alternate-feed cohorts cannot consume this receipt.
    scoped = live_receipt_key(
        "SPY", "15m", day.date, slots[60][1], session_scope=spec["samples"][0]["session_scope"]
    )
    assert receipts[scoped].brief.last_bar_observed_at == bars[60].usable_at + timedelta(minutes=2)
    summary = evaluate_protocol(protocol, tmp_path / "scored", issued_reports=reports)
    rows = read_decision_rows(tmp_path / "scored")
    assert summary["evidence"]["matched_receipts"] == 1
    assert summary["scoped_grid"]["issuance"] == {
        "ISSUANCE_MISSED": 2,
        "RECEIPT_VERIFIED": 1,
        "ISSUANCE_LATE": 1,
    }
    assert rows[2]["signal_bar_id"] == bars[60].bar_id
    assert rows[2]["grid_signal_state"] == "BAR_PENDING"  # Not evidence from the outcome snapshot.
    assert rows[3]["late_brief_digest"] and not rows[3]["analyzable"]

    changed = list(source.raw_bars)
    changed[59] = changed[59].model_copy(update={"low": changed[59].low - 1})
    revised = source.model_copy(update={"raw_bars": tuple(changed)})
    spec["samples"][0]["snapshot_id"] = store.save(revised)
    protocol.write_text(json.dumps(spec))
    result = evaluate_protocol(protocol, tmp_path / "unbridged", issued_reports=reports)
    assert result["evidence"]["matched_receipts"] == 1
    assert (
        read_decision_rows(tmp_path / "unbridged")[2]["outcome_basis_status"]
        == "PRICE_BASIS_UNVERIFIED"
    )
