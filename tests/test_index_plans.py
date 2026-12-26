import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from subprocess import run as run_subprocess
from sys import executable
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from elliottwaver.brief import attach_previous, build_brief
from elliottwaver.cli.index_context import _parents
from elliottwaver.cli.main import app
from elliottwaver.config import IndexGuidanceConfig, Settings
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import background_bundle, intraday_windows
from elliottwaver.data.router import route_symbol, with_us_session
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.engine.rules import RUNNING_FLAT_PROOF
from elliottwaver.equity_intraday_plan import observe_equity_intraday
from elliottwaver.evaluation.index_plans import (
    TimedOutcome,
    apply_published_cancellation,
    competing_risks,
    published_plan_transitions,
    settle_equity_intraday_track,
    settle_index_track,
)
from elliottwaver.history import HistoryStore
from elliottwaver.index_guidance import (
    _initial_transition,
    _transition,
    build_index_guidance,
    confirmation_evidence,
    next_index_price,
    observe_plan,
    reconcile_index_guidance,
    size_index_tool,
    target_distance,
)
from elliottwaver.index_intraday import (
    ParentIssuance,
    _check_track,
    build_intraday_tracking,
    verify_price_basis,
)
from elliottwaver.schemas.brief import (
    Brief,
    BriefMarketReading,
    BriefPrevious,
    BriefReading,
    BriefSearchReading,
)
from elliottwaver.schemas.index_context import IndexContext
from elliottwaver.schemas.index_execution import (
    ExecutionPolicy,
    FeeSchedule,
    IssuanceSlot,
    USShadowArchive,
    USShadowClock,
    USShadowMapping,
    USShadowObservation,
    USShadowProtocol,
)
from elliottwaver.schemas.index_plan import IndexSizingInput
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle
from elliottwaver.schemas.outlook import OutlookCase, OutlookCondition
from elliottwaver.schemas.wave import (
    LevelCondition,
    PriceZone,
    RuleResult,
    StructureLeg,
    StructureNode,
    StructurePoint,
    WaveStructure,
)
from elliottwaver.settlement import SettlementStore
from elliottwaver.util import digest
from elliottwaver.visualization.brief_formatter import (
    DataError,
    PublicationWindowElapsed,
    _check_publication_time,
    brief_html,
    brief_markdown,
    publish_brief,
    read_brief_report,
)
from elliottwaver.visualization.brief_text import opening_reading
from elliottwaver.visualization.report_index import write_report_index

TARGET = PriceZone(low=108, high=110, label="目标", methods=("test",), independent_method_count=1)


def condition(brief, kind, side, op, price):
    return LevelCondition(
        kind=kind,
        side=side,
        op=op,
        price=price,
        reason="fixture",
        coordinate_id=brief.price_coordinate_id,
        active_from=brief.as_of,
    )


@pytest.fixture(scope="module")
def origin():
    source = demo_bundle("SPX")
    settings = Settings()
    request = AnalysisRequest(symbol="SPX", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
    run = build_brief(request, source, settings, include_weekly=False, check_windows=False)
    return run


def projected(origin, policy=None, *, structure="A", close=98.0, card_updates=None):
    b = origin.brief
    card = b.cards[0].model_copy(
        update={
            "structure_key": structure,
            "next_leg_bias": "UP",
            "target_zones": (TARGET,),
            **(card_updates or {}),
        }
    )
    case = OutlookCase(
        scenario_id=card.scenario_id,
        structure_key=structure,
        slot="PRIMARY",
        advance_direction="UP",
        target=TARGET,
        conditions=(
            OutlookCondition(
                role="ADVANCE", condition=condition(b, "CONFIRMATION", "HIGH", ">", 100)
            ),
            OutlookCondition(
                role="INVALIDATION", condition=condition(b, "INVALIDATION", "LOW", "<", 96)
            ),
        ),
    )
    brief = b.model_copy(
        update={
            "cards": (card,),
            "latest_price": close,
            "decision_atr": 4.0,
            "status": "OK",
            "outlook": b.outlook.model_copy(update={"cases": (case,)}),
        }
    )
    guidance = build_index_guidance(
        brief,
        origin.prepared,
        origin.qualified,
        [2.0] * len(origin.prepared.bars),
        policy or IndexGuidanceConfig(),
    )
    assert all(t.plan is not None for t in guidance.tracks), [
        t.observation.reason for t in guidance.tracks
    ]
    brief = brief.model_copy(update={"index_guidance": guidance})
    return brief.model_copy(
        update={
            "brief_digest": digest(
                brief.model_dump(mode="json", exclude={"brief_digest", "generated_at"})
            )
        }
    )


def test_default_heading_includes_frozen_trigger_and_chase_ceiling(origin):
    from elliottwaver.schemas.brief import IndexDecision
    from elliottwaver.schemas.index_plan import IndexCompetition
    from elliottwaver.visualization.brief_text import condition_price_text, price_text
    from elliottwaver.visualization.decision_text import decision_reading

    brief = projected(origin)
    brief = brief.model_copy(
        update={
            "reading": BriefReading(
                market=BriefMarketReading(state="UNKNOWN", last_end_at=brief.last_bar_end_at),
                search=BriefSearchReading(state="NOT_TRUNCATED"),
            ),
            "index_decision": IndexDecision(
                policy_hash=brief.index_guidance.policy_hash,
                competition=IndexCompetition(qualified_count=0),
                counts=(),
                short_sessions=5,
                swing_sessions=20,
                periods=(),
            ),
        }
    )
    lines = decision_reading(brief)
    for track, title in zip(brief.index_guidance.tracks, ("短线", "波段"), strict=True):
        plan = track.plan
        line = next(line for line in lines if line.startswith(title))
        assert condition_price_text(plan.trigger) in line
        assert f"指数追价上限 {price_text(plan.max_entry_index_price)}" in line


def subsequent(origin, plan, quotes, *, dates=None, as_of=None):
    bars = [*origin.prepared.bars]
    for i, quote in enumerate(quotes):
        if quote is None:
            continue
        low, high, close = quote
        period = plan.periods[i]
        scoped = plan.equity is not None or plan.native_index_calendar is not None
        ready = period.end_at + (
            plan.activation_nominal_available_at - plan.activation_deadline
            if scoped
            else timedelta()
        )
        bars.append(
            Bar(
                start_at=period.start_at,
                end_at=period.end_at,
                session_date=period.end_session,
                open=close,
                close=close,
                high=high,
                low=low,
                volume=None if plan.native_index_calendar else 1,
                observed_at=ready,
                available_at=ready if scoped else None,
            )
        )
    last = bars[-1]
    return MarketDataBundle.model_validate(
        origin.prepared.model_copy(
            update={
                "bars": tuple(bars),
                "raw_bars": tuple(bars),
                "sessions": tuple(
                    sorted(
                        set(origin.prepared.sessions)
                        | {p.end_session for p in plan.periods}
                        | set(dates or [])
                    )
                ),
                "as_of": as_of or last.usable_at,
                "provenance": origin.prepared.provenance.model_copy(
                    update={"basis_date": last.session_date}
                ),
            }
        )
    )


def test_daily_no_adjustment_trigger_must_match_the_raw_witness(origin):
    plan = projected(origin).index_guidance.tracks[0].plan
    source = subsequent(origin, plan, [(97, 103, 101)])
    hit = source.bars[-1]
    miss = Bar.model_validate(hit.model_dump() | {"open": 98, "close": 99, "high": 99.5})
    for analysis, raw, expected in (
        (hit, hit, "TRIGGERED"),
        (miss, miss, "NEAR"),
        (hit, miss, "WAITING"),
    ):
        paired = MarketDataBundle.model_validate(
            source.model_dump()
            | {
                "bars": (*source.bars[:-1], analysis),
                "raw_bars": (*source.raw_bars[:-1], raw),
            }
        )
        observation, changes = observe_plan(plan, paired)
        assert observation.state == expected
        if analysis is not raw:
            assert (observation.quality, observation.reason) == (
                "DATA_PENDING",
                "PRICE_BASIS_UNVERIFIED",
            )
            assert not changes and observation.activation_bar_id is None
        elif expected == "TRIGGERED":
            assert observation.activation_bar_id == raw.bar_id


def test_old_frozen_plan_is_not_displayed_as_current_structure_confirmation(origin):
    issued = projected(origin)
    reading = BriefReading(
        market=BriefMarketReading(
            state="CHECKED",
            last_end_at=issued.last_bar_end_at,
            expected_end_at=issued.last_bar_end_at,
            expected_session=issued.market_asof,
        ),
        search=BriefSearchReading(state="TRUNCATED", reasons=("CANDIDATE_RETENTION_LIMIT",)),
    )
    current = issued.model_copy(
        update={
            "reading": reading,
            "cards": (issued.cards[0].model_copy(update={"structure_key": "another-count"}),),
        }
    )
    assert "旧冻结预案沿用原条款，非本次数法确认" in opening_reading(current)[2]
    assert current.index_guidance.model_dump() == issued.index_guidance.model_dump()


def test_index_and_stock_use_separate_guidance_paths(origin):
    assert origin.brief.index_guidance is not None
    assert origin.brief.schema_version == "1.3"
    assert [t.holding_sessions for t in origin.brief.index_guidance.tracks] == [5, 20]
    assert all(t.plan is None for t in origin.brief.index_guidance.tracks)
    equity = demo_bundle("AAPL")
    b = build_brief(
        AnalysisRequest(symbol="AAPL", as_of=equity.as_of, mode="FROZEN_DATA_REPLAY"),
        equity,
        Settings(),
        include_weekly=False,
        check_windows=False,
    ).brief
    assert b.index_guidance is None
    assert "index_guidance" not in b.model_dump(mode="json")


@pytest.fixture(scope="module")
def native_vix_plan_origin():
    settings = Settings(data={"us_index_feed": "yahoo-index"})
    synthetic = demo_bundle("VIX")
    instrument = with_us_session(route_symbol("VIX"), settings.data, "native").model_copy(
        update={"identity_verified": True}
    )
    end = date(2027, 4, 5)
    calendar = load_calendar(instrument, date(2026, 2, 26), end)
    days = tuple(s for s in calendar.sessions if s.date <= end)[-len(synthetic.bars) :]
    bars = tuple(
        b.model_copy(
            update={
                "start_at": s.open_at,
                "end_at": s.close_at,
                "session_date": s.date,
                "available_at": s.close_at + timedelta(minutes=20),
                "observed_at": s.close_at + timedelta(minutes=20),
                "volume": None,
            }
        )
        for b, s in zip(synthetic.bars, days, strict=False)
    )
    source = MarketDataBundle(
        instrument=instrument,
        timeframe="1d",
        as_of=bars[-1].usable_at,
        bars=bars,
        raw_bars=bars,
        sessions=calendar.dates,
        provenance=synthetic.provenance.model_copy(
            update={
                "provider": "yahoo",
                "feed": "yahoo-index",
                "adjustment": "none",
                "volume_comparable": False,
                "basis_date": bars[-1].session_date,
                "session_profile": instrument.us_native_index_calendar,
                "calendar_version": calendar.version,
            }
        ),
    )
    run = build_brief(
        AnalysisRequest(
            symbol="VIX",
            session="native",
            as_of=source.as_of,
            mode="FROZEN_DATA_REPLAY",
            allow_gaps=True,
        ),
        source,
        settings,
        include_weekly=False,
        check_windows=False,
    )
    # The dated calendar contains unverified special days in the lookback.
    # Keep the public gate closed for that input. Isolate the issuance policy
    # with a qualified reading to test its frozen future terms independently.
    assert all(track.plan is None for track in run.brief.index_guidance.tracks)
    ready = run.brief.model_copy(
        update={
            "reading": None,
            "issues": tuple(issue for issue in run.brief.issues if issue.code != "ALLOWED_GAPS"),
        }
    )
    return run, projected(replace(run, brief=ready))


def test_native_vix_daily_plan_freezes_own_close_receipt_and_holding_days(native_vix_plan_origin):
    run, native = native_vix_plan_origin
    for track in native.index_guidance.tracks:
        plan = track.plan
        assert plan.native_index_calendar == native.us_native_index_calendar
        assert plan.activation_nominal_available_at == plan.activation_deadline + timedelta(
            minutes=20
        )
        followup = subsequent(run, plan, [(97, 105, 101)] * plan.holding_sessions)
        obs, events = observe_plan(plan, followup)
        assert [t.to_state for t in events] == ["TRIGGERED", "EXPIRED"]
        assert obs.due_session == plan.periods[plan.holding_sessions - 1].end_session
        regular = followup.model_copy(update={"instrument": route_symbol("VIX")})
        assert observe_plan(plan, regular)[0].quality == "NOT_COMPARABLE"


def equity_origin(symbol, *, weekend=False):
    synthetic = demo_bundle(symbol)
    instrument = synthetic.instrument.model_copy(
        update={
            "instrument_id": f"alpaca:{symbol.lower()}",
            "identity_verified": True,
            "us_equity_calendar": "nyse-arca-23h-v1",
        }
    )
    calendar = load_calendar(instrument, date(2026, 12, 7), date(2028, 10, 1))
    bars = tuple(
        bar.model_copy(
            update={
                "start_at": session.open_at,
                "end_at": session.close_at,
                "session_date": session.date,
                "available_at": session.close_at + timedelta(minutes=15),
                "observed_at": session.close_at + timedelta(minutes=16),
            }
        )
        for bar, session in zip(
            synthetic.bars, calendar.sessions[0 if weekend else 1 :], strict=False
        )
    )
    # A brief becomes available after the next night session has already opened.
    issued = bars[-1].end_at + timedelta(minutes=70)
    source = MarketDataBundle(
        instrument=instrument,
        as_of=issued,
        bars=bars,
        raw_bars=bars,
        sessions=calendar.dates,
        provenance=synthetic.provenance.model_copy(
            update={
                "feed": "sip",
                "adjustment": "provider_all",
                "session_profile": "nyse-arca-23h-v1",
                "calendar_version": calendar.version,
                "basis_date": bars[-1].session_date,
                "provider_adjustment_generation": "a" * 64,
            }
        ),
    )
    return build_brief(
        AnalysisRequest(symbol=symbol, as_of=issued, mode="FROZEN_DATA_REPLAY"),
        source,
        Settings(data={"delayed_access_buffer_minutes": 15}),
        include_weekly=False,
        check_windows=False,
    )


@pytest.mark.parametrize("symbol", ("AAPL", "SPY"))
def test_full_hours_equity_plans_freeze_subject_clocks_and_both_holding_horizons(symbol, tmp_path):
    origin = equity_origin(symbol)
    assert origin.brief.index_guidance is not None  # Normal build wires in the new subjects.
    b = projected(origin)
    short, swing = (t.plan for t in b.index_guidance.tracks)
    for plan in (short, swing):
        assert plan.equity.asset_id == f"alpaca:{symbol.lower()}"
        assert plan.equity.close_rule == "FULL_SESSION_CLOSE"
        assert plan.equity.intraday_start_at == plan.issued_at + timedelta(minutes=5)
        assert plan.equity.intraday_start_at < plan.periods[0].start_at
        assert plan.activation_nominal_available_at == plan.activation_deadline + timedelta(
            minutes=20
        )
    assert "单标的预案" in brief_markdown(b)

    fresh = subsequent(origin, swing, [(97, 105, 101)] * 20)
    fresh = MarketDataBundle.model_validate(
        fresh.model_copy(
            update={
                "provenance": fresh.provenance.model_copy(
                    update={"price_coordinate_id": "a-new-daily-window"}
                )
            }
        )
    )
    for plan, index in ((short, 4), (swing, 19)):
        obs, transitions = observe_plan(plan, fresh)
        assert [row.to_state for row in transitions] == ["TRIGGERED", "EXPIRED"]
        assert obs.exit_session == plan.periods[index].end_session
        assert obs.due_session == plan.periods[index].end_session
        assert transitions[0].observable_at == plan.periods[0].end_at + timedelta(minutes=20)

    close_not_due = origin.prepared.model_copy(
        update={"as_of": short.periods[0].end_at + timedelta(minutes=19)}
    )
    waiting, changes = observe_plan(short, close_not_due)
    assert (waiting.state, waiting.quality, changes) == ("WAITING", "OK", ())

    for wrong in (
        fresh.instrument.model_copy(update={"instrument_id": "alpaca:different-asset"}),
        route_symbol(symbol).model_copy(update={"instrument_id": short.equity.asset_id}),
        route_symbol("SPX"),
    ):
        bad = fresh.model_copy(update={"instrument": wrong})
        assert observe_plan(short, bad)[0].quality == "NOT_COMPARABLE"
    bad_generation = fresh.model_copy(
        update={
            "provenance": fresh.provenance.model_copy(
                update={"provider_adjustment_generation": "b" * 64}
            )
        }
    )
    assert observe_plan(short, bad_generation)[0].quality == "NOT_COMPARABLE"

    history = HistoryStore(tmp_path / "cache")
    store = SnapshotStore(tmp_path / "cache")
    store.save(origin.prepared)
    out = publish_brief(replace(origin, brief=b), tmp_path / "reports", formats=())
    history.register(b, out)
    assert (
        history.plan_origin(symbol, b.mode, short.plan_id, short.revision, plan=short)[
            "brief_digest"
        ]
        == b.brief_digest
    )
    probe = b.model_copy(update={"timeframe": "15m", "as_of": b.as_of + timedelta(hours=2)})
    assert _parents(probe, history, store)[0] == b
    assert len(_parents(probe, history, store)[1]) == 2
    assert _parents(probe.model_copy(update={"us_equity_calendar": None}), history, store) == (
        None,
        (),
    )


def test_equity_intraday_trigger_only_uses_next_closed_slot_and_own_paired_prices():
    origin = equity_origin("SPY")
    brief = projected(origin)
    plan = brief.index_guidance.tracks[0].plan
    signal = origin.prepared.bars[-1]
    calendar = load_calendar(
        origin.prepared.instrument, signal.session_date, plan.periods[0].end_session
    )
    signal_session = calendar.session(signal.session_date)
    prefix = tuple(
        signal.model_copy(
            update={
                "start_at": opened,
                "end_at": closed,
                "available_at": closed + timedelta(minutes=15),
            }
        )
        for opened, closed in intraday_windows(signal_session, 15)
    )
    opened = plan.equity.intraday_start_at
    next_session = next(s for s in calendar.sessions if s.open_at <= opened < s.close_at)
    trigger = Bar(
        start_at=opened,
        end_at=opened + timedelta(minutes=15),
        session_date=next_session.date,
        open=98,
        high=103,
        low=97,
        close=101,
        volume=5,
        available_at=opened + timedelta(minutes=35),
        observed_at=opened + timedelta(minutes=35),
    )
    child = MarketDataBundle.model_validate(
        origin.prepared.model_copy(
            update={
                "timeframe": "15m",
                "bars": (*prefix, trigger),
                "raw_bars": (*prefix, trigger),
                "as_of": trigger.usable_at,
                "expected_bar_starts": tuple(x.start_at for x in (*prefix, trigger)),
                "provenance": origin.prepared.provenance.model_copy(
                    update={
                        "basis_date": next_session.date,
                        "price_coordinate_id": "different-intraday-window",
                    }
                ),
            }
        )
    )
    records = ParentIssuance(brief.brief_digest, plan.issued_at, origin.prepared, digest(plan))
    assert verify_price_basis(plan, records, child)[0] == "SAME_FEED"
    hourly = background_bundle(child, "60m", as_of=child.as_of)
    track = _check_track(plan, records, child, hourly, child.as_of)
    assert track.status == "TRIGGERED"
    selected = next(row for row in track.variants if row.method == plan.intraday_policy.method)
    assert selected.raw_bar_id == trigger.bar_id
    assert selected.observable_at == trigger.usable_at
    assert next_session.date < plan.periods[0].end_session


def test_equity_plan_has_no_fictitious_weekend_slots():
    brief = projected(equity_origin("SPY", weekend=True))
    (short, _) = (row.plan for row in brief.index_guidance.tracks)
    assert short.issued_at.weekday() == 5  # After Friday close in New York.
    assert short.equity.intraday_start_at == short.periods[0].start_at
    assert short.periods[0].end_session.weekday() == 0


def test_publication_crossing_first_equity_intraday_slot_requires_reissue():
    brief = projected(equity_origin("AAPL"))
    short = brief.index_guidance.tracks[0].plan
    boundary = short.equity.intraday_start_at
    assert boundary < short.periods[0].start_at
    _check_publication_time(brief, boundary)
    with pytest.raises(PublicationWindowElapsed, match="BRIEF_WINDOW_ELAPSED"):
        _check_publication_time(brief, boundary + timedelta(microseconds=1))


@pytest.fixture(scope="module")
def equity_lifecycle_origin():
    run = equity_origin("SPY")
    brief = projected(run)
    return run, brief, tuple(track.plan for track in brief.index_guidance.tracks)


def lifecycle_snapshot(run, plan, market_until, *, overrides=None, missing=(), late=None, frame=15):
    signal = run.prepared.bars[-1]
    instrument = run.prepared.instrument
    periods = plan.intraday_periods
    daily_signals = run.prepared.bars[-2:] if plan.native_index_calendar else (signal,)
    calendar = load_calendar(instrument, daily_signals[0].session_date, periods[-1].end_session)
    delay = timedelta(minutes=20)
    signal_rows = [
        daily.model_copy(
            update={
                "start_at": start,
                "end_at": end,
                "available_at": end + delay,
                "observed_at": end + delay,
            }
        )
        for daily in daily_signals
        for start, end in intraday_windows(calendar.session(daily.session_date), frame)
    ]
    first = plan.intraday_binding.intraday_start_at
    selected_days = {period.end_session for period in periods}
    later = []
    for session in calendar.sessions:
        if session.date not in selected_days:
            continue
        for start, end in intraday_windows(session, frame):
            if start < first or end + delay > market_until or start in missing:
                continue
            low, high, price = (overrides or {}).get(
                start, (97, 102, 101) if start == first else (97, 105, 101)
            )
            row = Bar(
                start_at=start,
                end_at=end,
                session_date=session.date,
                available_at=end + delay,
                observed_at=(late or {}).get(start, end + delay),
                open=price,
                high=high,
                low=low,
                close=price,
                volume=None if plan.native_index_calendar else 10,
            )
            later.append(row)
    bars = (*signal_rows, *later)
    return MarketDataBundle.model_validate(
        run.prepared.model_copy(
            update={
                "timeframe": f"{frame}m",
                "as_of": market_until,
                "bars": bars,
                "raw_bars": bars,
                "expected_bar_starts": tuple(row.start_at for row in bars),
                "provenance": run.prepared.provenance.model_copy(
                    update={
                        "basis_date": bars[-1].session_date,
                        "fetched_at": market_until,
                        "price_coordinate_id": (
                            plan.index_coordinate_id
                            if plan.native_index_calendar
                            else "rolling-intraday"
                        ),
                    }
                ),
            }
        )
    )


def observe_equity_for_test(plan, source, *, cutoff=None):
    return observe_equity_intraday(
        plan,
        source,
        background_bundle(source, "60m", as_of=source.as_of),
        receipt_cutoff=cutoff or source.as_of,
        parent_visible_at=plan.issued_at,
        basis_visible_at=plan.issued_at,
    )


@pytest.mark.parametrize(
    ("frame", "background"), [(1, "5m"), (5, "60m"), (15, "60m"), (30, "60m"), (60, "1d")]
)
def test_equity_plan_uses_the_frozen_cadence_and_does_not_skip_missing_slots(
    equity_lifecycle_origin,
    frame,
    background,
):
    run, _, (original, _) = equity_lifecycle_origin
    first_period = original.periods[0]
    first = first_period.start_at
    plan = type(original).model_validate(
        original.model_dump()
        | {
            "equity": original.equity.model_dump()
            | {"intraday_start_at": first, "opening_partial_session": None},
            "intraday_policy": original.intraday_policy.model_dump()
            | {
                "confirmation_timeframe": f"{frame}m",
                "required_background_timeframe": background,
            },
        }
    )
    assert (
        plan.confirmation_timeframe == f"{frame}m"
        and plan.intraday_background_timeframe == background
    )
    cutoff = first + timedelta(minutes=2 * frame + 20)
    source = lifecycle_snapshot(run, plan, cutoff, missing=(first,), frame=frame)
    result = observe_equity_intraday(
        plan,
        source,
        None,
        receipt_cutoff=cutoff,
        parent_visible_at=plan.issued_at,
        basis_visible_at=plan.issued_at,
    )
    assert result.observation.quality == "DATA_PENDING"
    assert result.observation.reason == f"MISSING_{frame}M_SLOT"
    assert result.observation.activation_at is None and not result.transitions
    wrong = source.model_copy(update={"timeframe": "1m" if frame != 1 else "15m"})
    with pytest.raises(DataError, match="INTRADAY_UNSUPPORTED"):
        observe_equity_intraday(
            plan,
            wrong,
            None,
            receipt_cutoff=cutoff,
            parent_visible_at=plan.issued_at,
            basis_visible_at=plan.issued_at,
        )


@pytest.mark.parametrize("relationship", ("SELF", "INDEX_TO_ETF"))
def test_scoped_shadow_cli_fills_from_verified_intraday_receipt_not_tool_price(
    relationship,
    equity_lifecycle_origin,
    native_vix_plan_origin,
    tmp_path,
):
    if relationship == "SELF":
        origin, parent, (short, swing) = equity_lifecycle_origin
        tool_symbol, minutes_after = "SPY", 35
        settings = Settings()
    else:
        origin, parent = native_vix_plan_origin
        short, swing = (track.plan for track in parent.index_guidance.tracks)
        tool_symbol, minutes_after = "VIXY", 80
        settings = Settings(data={"us_index_feed": "yahoo-index"})
    signal_cutoff = short.intraday_binding.intraday_start_at + timedelta(minutes=minutes_after)
    signal_input = lifecycle_snapshot(origin, short, signal_cutoff)
    scan = build_brief(
        AnalysisRequest(
            symbol=parent.symbol,
            timeframe="15m",
            as_of=signal_cutoff,
            mode="FROZEN_DATA_REPLAY",
        ),
        signal_input,
        settings,
        include_weekly=False,
        check_windows=False,
    )
    parent_issuances = {
        digest(plan): ParentIssuance(
            parent.brief_digest, plan.issued_at, origin.prepared, digest(plan)
        )
        for plan in (short, swing)
    }
    tracking = build_intraday_tracking(
        scan.brief, scan.prepared, parent, parent_issuances, settings.index_guidance
    )
    assert tracking.tracks[0].lifecycle.observation.state == "TRIGGERED"
    tracked = scan.brief.model_copy(
        update={
            "schema_version": "1.4",
            "index_context": IndexContext(
                as_of=scan.brief.as_of,
                main_snapshot_id=scan.prepared.snapshot_id,
                intraday=tracking,
            ),
        }
    )
    tracked = Brief.model_validate(
        tracked.model_copy(
            update={
                "brief_digest": digest(
                    tracked.model_dump(mode="json", exclude={"brief_digest", "generated_at"})
                ),
            }
        )
    )
    reports, root = tmp_path / "reports", tmp_path / "cache"
    publish_brief(replace(origin, brief=parent), reports, formats=())
    publish_brief(replace(scan, brief=tracked), reports, formats=())
    store = SnapshotStore(root)
    for bundle in (origin.prepared, scan.prepared, scan.weekly_prepared):
        if bundle is not None:
            store.save(bundle)
    label_by = swing.periods[-1].end_at + timedelta(hours=6)
    settlement = subsequent(origin, swing, [(97, 105, 101)] * 20, as_of=label_by)
    market = settlement.instrument
    source_id = store.save(settlement)
    tool = route_symbol(tool_symbol).model_copy(update={"us_equity_calendar": "nyse-arca-23h-v1"})
    first_day, last_day = parent.market_asof, swing.periods[-1].end_session
    calendar = load_calendar(tool, first_day, last_day)
    fill_at = signal_cutoff + timedelta(seconds=1)
    session = calendar.session_at(fill_at)
    phase = next(p.phase for p in session.phases if p.open_at <= fill_at < p.close_at)
    mapping = USShadowMapping(
        relationship=relationship,
        signal_symbol=market.canonical_symbol,
        signal_instrument_id=market.instrument_id,
        signal_profile=market.scoped_us_calendar,
        signal_feed=parent.feed,
        signal_adjustment=parent.adjustment,
        tool_symbol=tool_symbol,
        tool_instrument_id=f"alpaca:{tool_symbol.lower()}",
        tool_profile=tool.us_equity_calendar,
        tool_feed="sip",
    )
    tool_path = tmp_path / "tool.json"
    tool_path.write_text(
        USShadowArchive(
            mapping=mapping,
            evidence="SYNTHETIC",
            capture_started_at=parent.as_of,
            cutoff=label_by,
            calendar_version=calendar.version,
            bar_timeframe="15m",
            book_observations=(
                USShadowObservation(
                    observation_id="actual-book-input",
                    response_sha256="c" * 64,
                    source_at=fill_at,
                    observed_at=fill_at,
                    session=session.date,
                    phase=phase,
                    bid=31,
                    ask=32,
                    bid_size=4,
                    ask_size=4,
                    bid_venue="U",
                    ask_venue="V",
                ),
            ),
        ).model_dump_json()
    )
    missed_day = next(s for s in calendar.sessions if s.date > first_day)
    protocol_path = tmp_path / "protocol.json"
    protocol_path.write_text(
        USShadowProtocol(
            mapping=mapping,
            mode="FROZEN",
            index_feed=parent.feed,
            index_adjustment=parent.adjustment,
            intraday_feed=parent.feed,
            analysis_config_hash=parent.config_hash,
            guidance_policy_hash=parent.index_guidance.policy_hash,
            intraday_policy=short.intraday_policy,
            settings=ExecutionPolicy(
                capital=1000,
                quantity=4,
                risk_budget=200,
                max_entry_price=100,
                stop_pct="0.1",
                target_pct="0.2",
                max_open_participation=1,
            ),
            rules=(
                FeeSchedule(
                    version="fixed",
                    effective_from=date(2026, 1, 1),
                    tick="0.01",
                    lot=1,
                    sell_lag_sessions=0,
                ),
            ),
            grid=(
                IssuanceSlot(
                    session=parent.market_asof,
                    cutoff=parent.as_of,
                    issue_by=parent.as_of,
                    label_by=label_by,
                    split="HOLDOUT",
                ),
                IssuanceSlot(
                    session=missed_day.date,
                    cutoff=missed_day.close_at,
                    issue_by=missed_day.close_at,
                    label_by=label_by,
                    split="HOLDOUT",
                ),
            ),
            index_snapshot_id=source_id,
            tool_calendar_version=calendar.version,
            tool_archive_sha256=sha256(tool_path.read_bytes()).hexdigest(),
            tool_first_session=first_day,
            tool_last_session=last_day,
            experiment_attempts=("fixture",),
            clock=USShadowClock(allowed_phases=(phase,), max_quote_age_seconds=2),
        ).model_dump_json()
    )
    output = tmp_path / "output"
    process = run_subprocess(
        [
            executable,
            "-m",
            "scripts.evaluate_briefs",
            "--protocol",
            str(protocol_path),
            "--output-dir",
            str(output),
            "--index-reports",
            str(reports),
            "--snapshot-store",
            str(root),
            "--tool-archive",
            str(tool_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    summary = json.loads(process.stdout)
    assert summary["issuance_counts"] == {"AVAILABLE": 1, "MISSED": 1}
    assert summary["relationship"] == relationship and summary["status"] == "INSUFFICIENT_EVIDENCE"
    books = json.loads((output / "books.json").read_text())["HOLDOUT"]
    full = books["FULL"]["fills_and_actions"]
    assert [
        (row["tool"], row["quote_id"], Decimal(row["price"]), row["quantity"]) for row in full
    ] == [(tool_symbol, "actual-book-input", Decimal(32), 4)]
    plans = json.loads((output / "plans.json").read_text())
    assert plans[0]["intraday_activation_report"] == tracked.brief_digest
    assert plans[0]["observation"]["activation_bar_id"] != "actual-book-input"
    assert (
        sha256((output / "books.json").read_bytes()).hexdigest()
        == json.loads((output / "manifest.json").read_text())["files"]["books.json"]
    )


def test_native_vix_intraday_trigger_settles_from_same_publication_series(
    native_vix_plan_origin, tmp_path
):
    run, parent = native_vix_plan_origin
    plan = parent.index_guidance.tracks[0].plan
    assert plan.native_index_binding.close_rule == "LAST_COMPLETE_IN_WINDOW_MINUTE"
    first = plan.intraday_binding.intraday_start_at
    # First 60-minute GTH background finishes 60 minutes after the start.
    # The first crossing it can corroborate arrives at 04:35 New York time.
    before = lifecycle_snapshot(run, plan, first + timedelta(minutes=79))
    assert not observe_equity_for_test(plan, before).transitions
    initial = lifecycle_snapshot(run, plan, first + timedelta(minutes=80))
    origin = ParentIssuance(parent.brief_digest, plan.issued_at, run.prepared, digest(plan))
    track = _check_track(
        plan, origin, initial, background_bundle(initial, "60m", as_of=initial.as_of), initial.as_of
    )
    assert track.lifecycle.observation.state == "TRIGGERED"
    assert track.lifecycle.observation.activation_at == first + timedelta(minutes=80)
    assert track.lifecycle.observation.due_session == plan.periods[4].end_session
    exit_at = first + timedelta(minutes=90)
    follow = lifecycle_snapshot(
        run,
        plan,
        exit_at + timedelta(minutes=35),
        overrides={exit_at: (97, 112, 101)},
    )

    root = tmp_path / "cache"
    settings = Settings(cache={"directory": root}, data={"us_index_feed": "yahoo-index"})
    child = build_brief(
        AnalysisRequest(
            symbol="VIX",
            session="native",
            as_of=initial.as_of,
            timeframe="15m",
            mode="FROZEN_DATA_REPLAY",
        ),
        initial,
        settings,
        include_weekly=False,
        check_windows=False,
    )
    issuances = {
        digest(row.plan): ParentIssuance(
            parent.brief_digest, row.plan.issued_at, run.prepared, digest(row.plan)
        )
        for row in parent.index_guidance.tracks
    }
    context = build_intraday_tracking(
        child.brief, child.prepared, parent, issuances, settings.index_guidance
    )
    payload = child.brief.model_copy(
        update={
            "schema_version": "1.4",
            "index_context": IndexContext(
                as_of=child.brief.as_of,
                main_snapshot_id=child.prepared.snapshot_id,
                intraday=context,
            ),
        }
    )
    payload = Brief.model_validate(
        payload.model_copy(
            update={
                "brief_digest": digest(
                    payload.model_dump(mode="json", exclude={"brief_digest", "generated_at"})
                )
            }
        )
    )
    cache = SnapshotStore(root)
    for snapshot in (run.prepared, initial, child.prepared, follow):
        cache.save(snapshot)
    archive = tmp_path / "reports"
    history = HistoryStore(root)
    history.register(parent, publish_brief(replace(run, brief=parent), archive, formats=()))
    report = publish_brief(replace(child, brief=payload), archive, formats=())
    history.register(payload, report)
    args = [
        "settle",
        str(report / "brief.json"),
        "--snapshot",
        follow.snapshot_id,
        "--cache-root",
        str(root),
        "--json",
    ]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, (result.output, result.exception)
    rows = json.loads(result.output)["native_index_intraday_plans"]
    assert len(rows) == 2
    assert rows[0]["observation"]["state"] == "TARGET_REACHED"
    assert [event["to_state"] for event in rows[0]["transitions"]] == [
        "TRIGGERED",
        "TARGET_REACHED",
    ]
    assert rows[0]["native_index_calendar"] == "cboe-vix-spot-v6"
    assert (
        history.latest_equity_lifecycle(plan, retrospective=False, visible_by=initial.as_of)
        is not None
    )
    corrected = lifecycle_snapshot(run, plan, follow.as_of, overrides={first: (97, 102, 100)})
    with pytest.raises(DataError, match="PREFIX_REVISED"):
        settle_equity_intraday_track(plan, track, origin, corrected, receipt_cutoff=corrected.as_of)


def test_equity_intraday_holding_counts_partial_activation_day_and_has_prefix_parity(
    equity_lifecycle_origin,
):
    run, _, (short, swing) = equity_lifecycle_origin
    first = short.equity.intraday_start_at
    entire = lifecycle_snapshot(
        run, swing, swing.intraday_periods[19].end_at + timedelta(minutes=20)
    )
    for plan, number in ((short, 5), (swing, 20)):
        scanned = observe_equity_for_test(plan, entire)
        observation = scanned.observation
        assert [event.to_state for event in scanned.transitions] == ["TRIGGERED", "EXPIRED"]
        assert observation.activation_session == plan.intraday_periods[0].end_session
        assert observation.activation_at == first + timedelta(minutes=35)
        assert (
            observation.due_session
            == observation.exit_session
            == plan.intraday_periods[number - 1].end_session
        )
        assert observation.due_at == plan.intraday_periods[number - 1].end_at

    at = first + timedelta(minutes=65)
    partial = lifecycle_snapshot(run, swing, at)
    by_prefix = observe_equity_for_test(swing, partial)
    by_cutoff = observe_equity_for_test(swing, entire, cutoff=at)
    assert by_prefix.model_dump(exclude={"snapshot_id"}) == by_cutoff.model_dump(
        exclude={"snapshot_id"}
    )
    assert by_prefix.observation.state == "TRIGGERED"


@pytest.mark.parametrize("changed", ("analysis", "raw", "both"))
def test_native_intraday_settlement_requires_matching_price_witness(
    native_vix_plan_origin, changed
):
    run, parent = native_vix_plan_origin
    plan = parent.index_guidance.tracks[0].plan
    first = plan.intraday_binding.intraday_start_at
    initial = lifecycle_snapshot(run, plan, first + timedelta(minutes=80))
    origin = ParentIssuance(parent.brief_digest, plan.issued_at, run.prepared, digest(plan))
    track = _check_track(
        plan, origin, initial, background_bundle(initial, "60m", as_of=initial.as_of), initial.as_of
    )
    exit_start = first + timedelta(minutes=90)
    follow = lifecycle_snapshot(run, plan, exit_start + timedelta(minutes=35))
    raised = tuple(
        bar.model_copy(update={"high": 112.0}) if bar.start_at == exit_start else bar
        for bar in follow.bars
    )
    follow = MarketDataBundle.model_validate(
        follow.model_copy(
            update={
                "bars": raised if changed != "raw" else follow.bars,
                "raw_bars": raised if changed != "analysis" else follow.raw_bars,
            }
        )
    )
    result = settle_equity_intraday_track(plan, track, origin, follow, receipt_cutoff=follow.as_of)
    if changed == "both":
        assert result["observation"]["state"] == "TARGET_REACHED"
        raw = next(bar for bar in follow.raw_bars if bar.start_at == exit_start)
        assert result["transitions"][-1]["source_bar_id"] == raw.bar_id
    else:
        assert result["observation"]["state"] == "TRIGGERED"
        assert result["observation"]["quality"] == "DATA_PENDING"
        assert result["observation"]["reason"] == "PRICE_BASIS_UNVERIFIED"
        assert [row["to_state"] for row in result["transitions"]] == ["TRIGGERED"]


def test_equity_seen_entry_survives_a_gap_and_does_not_use_earlier_unobservable_wicks(
    equity_lifecycle_origin,
):
    run, _, (plan, _) = equity_lifecycle_origin
    first = plan.equity.intraday_start_at
    precise_exit = first + timedelta(minutes=45, seconds=0)
    at = first + timedelta(minutes=80)
    widened = lifecycle_snapshot(
        run,
        plan,
        at,
        overrides={
            first + timedelta(minutes=15): (95, 110, 101),
            precise_exit: (95, 109, 101),
        },
    )
    outcome = observe_equity_for_test(plan, widened)
    assert [row.to_state for row in outcome.transitions] == ["TRIGGERED", "AMBIGUOUS"]
    assert outcome.observation.reason == "SAME_BAR_TARGET_AND_EXIT"
    assert outcome.transitions[-1].effective_at == precise_exit + timedelta(minutes=15)
    stopped = lifecycle_snapshot(run, plan, at, missing=(first + timedelta(minutes=15),))
    outcome = observe_equity_for_test(plan, stopped)
    assert outcome.observation.state == "TRIGGERED"
    assert (outcome.observation.quality, outcome.observation.reason) == (
        "DATA_PENDING",
        "MISSING_15M_SLOT",
    )
    untriggered = lifecycle_snapshot(run, plan, at, missing=(first,))
    assert not observe_equity_for_test(plan, untriggered).transitions


def test_late_equity_signal_uses_actual_prefix_receipt_clock(equity_lifecycle_origin):
    run, _, (prior, _) = equity_lifecycle_origin
    plan = prior.model_copy(update={"mode": "LIVE"})
    first = plan.equity.intraday_start_at
    later_wick = first + timedelta(minutes=30)
    source = lifecycle_snapshot(
        run,
        plan,
        first + timedelta(minutes=96),
        overrides={later_wick: (95, 110, 101)},
        late={first: first + timedelta(minutes=60)},
    )
    before = observe_equity_for_test(plan, source, cutoff=first + timedelta(minutes=59))
    assert not before.transitions
    assert before.observation.reason == "RECEIPT_NOT_VISIBLE"
    after = observe_equity_for_test(plan, source)
    assert [event.to_state for event in after.transitions] == ["TRIGGERED"]
    assert after.observation.activation_at == first + timedelta(minutes=60)
    assert after.transitions[0].effective_at == first + timedelta(minutes=15)


def test_live_independent_self_track_can_settle_after_its_publication(
    equity_lifecycle_origin, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from elliottwaver import settlement
    from elliottwaver.schemas.index_plan import EquityIntradayLifecycle, PlanObservation

    run, _, (frozen, _) = equity_lifecycle_origin
    plan = frozen.model_copy(update={"mode": "LIVE"})
    known = plan.issued_at
    readable = known + timedelta(seconds=1)
    receipt_cutoff = readable + timedelta(minutes=2)
    source = run.prepared.model_copy(
        update={
            "as_of": receipt_cutoff,
            "provenance": run.prepared.provenance.model_copy(update={"frozen_source": False}),
        }
    )
    origin = SimpleNamespace(
        brief_digest="a" * 64,
        mode="LIVE",
        as_of=plan.decision_at,
        evidence_as_of=known,
        symbol=plan.symbol,
        retrospective=False,
        us_equity_calendar=plan.equity.session_profile,
        us_native_index_calendar=None,
        equity_independent_tracks=(),
        index_context=None,
        index_guidance=None,
        input_snapshot_id=plan.input_snapshot_id,
        equity_intraday_watch=SimpleNamespace(plans=(plan,)),
    )
    path = tmp_path / "brief.json"
    path.touch()

    class History:
        def __init__(self, root, *, read_only):
            self.path = path

        def by_digest(self, identity):
            return {"report_path": str(path)} if identity == origin.brief_digest else None

        def load(self, row):
            return origin

        def equity_cancellation(self, *a, **k):
            return None

    monkeypatch.setattr(settlement, "HistoryStore", History)
    monkeypatch.setattr(
        settlement,
        "business_receipt",
        lambda root, path, brief: readable if brief is origin else known,
    )
    monkeypatch.setattr(
        settlement,
        "SnapshotStore",
        lambda root: SimpleNamespace(load=lambda identity: run.prepared),
    )
    monkeypatch.setattr(settlement.SettlementStore, "_record_plan_rows", lambda *args: None)
    report = origin
    monkeypatch.setattr(settlement, "business_report", lambda *a, **k: (report, None))

    def settle(plan_, track, parent, supplied, *, receipt_cutoff, cancellation):
        assert plan_ == plan and parent.visible_at == readable and supplied is source
        return {"readable": parent.visible_at}

    monkeypatch.setattr(settlement, "settle_equity_intraday_track", settle)
    store = settlement.SettlementStore(tmp_path)
    with pytest.raises(DataError, match="OBSERVATION_UNCOVERED"):
        store.settle_equity_intraday_guidance(origin, path, source, receipt_cutoff=known)
    assert store.settle_equity_intraday_guidance(
        origin, path, source, receipt_cutoff=receipt_cutoff
    ) == [{"readable": readable}]
    track = SimpleNamespace(
        horizon=plan.horizon,
        status="WAITING",
        plan_id=plan.plan_id,
        revision=plan.revision,
        plan_digest=digest(plan),
        origin_brief_digest=origin.brief_digest,
        origin_readable_at=readable,
        timeframe=plan.confirmation_timeframe,
        lifecycle=EquityIntradayLifecycle(
            snapshot_id=plan.input_snapshot_id, observation=PlanObservation()
        ),
    )
    report = SimpleNamespace(
        **(
            vars(origin)
            | {
                "brief_digest": "b" * 64,
                "equity_intraday_watch": None,
                "equity_independent_tracks": (track,),
            }
        )
    )
    with pytest.raises(DataError, match="ORIGIN_MISMATCH"):
        store.settle_equity_intraday_guidance(report, path, source, receipt_cutoff=receipt_cutoff)


def test_spy_night_trigger_cannot_advance_spx_or_settle_its_report(
    equity_lifecycle_origin, origin, tmp_path
):
    tool_run, _, (tool_plan, _) = equity_lifecycle_origin
    cutoff = tool_plan.equity.intraday_start_at + timedelta(minutes=36)
    tool_source = lifecycle_snapshot(tool_run, tool_plan, cutoff)
    triggered = observe_equity_for_test(tool_plan, tool_source)
    assert triggered.observation.state == "TRIGGERED"

    # Construct the same market-clock prefix for a distinct native series.
    native = origin.prepared.instrument
    calendar = load_calendar(native, tool_run.prepared.sessions[0], tool_run.prepared.sessions[-1])
    peers = []
    for row, session in zip(origin.prepared.bars, calendar.sessions, strict=False):
        start, end, available = bar_window(session, "US", 20)
        if available > tool_plan.issued_at:
            break
        peers.append(
            row.model_copy(
                update={
                    "start_at": start,
                    "end_at": end,
                    "available_at": available,
                    "observed_at": available,
                    "session_date": session.date,
                }
            )
        )
    native_source = MarketDataBundle.model_validate(
        origin.prepared.model_copy(
            update={
                "as_of": tool_plan.issued_at,
                "bars": tuple(peers),
                "raw_bars": tuple(peers),
                "expected_bar_starts": (),
                "sessions": calendar.dates,
                "provenance": origin.prepared.provenance.model_copy(
                    update={"basis_date": peers[-1].session_date, "feed": "yahoo-index"}
                ),
            }
        )
    )
    native_run = build_brief(
        AnalysisRequest(symbol="SPX", as_of=native_source.as_of, mode="FROZEN_DATA_REPLAY"),
        native_source,
        Settings(),
        include_weekly=False,
        check_windows=False,
    )
    native_brief = projected(native_run)
    native_track = native_brief.index_guidance.tracks[0]
    native_plan = native_track.plan
    obs, transitions = observe_plan(native_plan, native_source.model_copy(update={"as_of": cutoff}))
    assert obs.state in {"WAITING", "NEAR"} and not transitions
    issuance = ParentIssuance(
        native_brief.brief_digest, native_plan.issued_at, native_run.prepared, digest(native_plan)
    )
    assert verify_price_basis(native_plan, issuance, tool_source) == (
        "PRICE_BASIS_UNVERIFIED",
        (),
        None,
    )
    directory = publish_brief(replace(native_run, brief=native_brief), tmp_path, formats=())
    with pytest.raises(DataError, match="SETTLEMENT_SOURCE_MISMATCH"):
        SettlementStore(tmp_path / "cache").settle_brief(native_brief, directory, tool_source)


def test_native_landing_only_links_full_session_tool_with_valid_live_receipt(
    equity_lifecycle_origin, tmp_path, monkeypatch
):
    run, _, _ = equity_lifecycle_origin
    symbol_dir = tmp_path / "SPX"
    (symbol_dir / "archive").mkdir(parents=True)
    publish_brief(run, tmp_path, formats=())

    def page():
        return write_report_index(symbol_dir, night_reference="SPY").read_text()

    assert "暂无可核验" in page() and "../SPY/archive/" not in page()
    now = run.prepared.as_of

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr("elliottwaver.brief.datetime", Clock)
    live = build_brief(
        AnalysisRequest(symbol="SPY", as_of=now, evidence_as_of=now, mode="LIVE"),
        run.prepared,
        Settings(data={"delayed_access_buffer_minutes": 15}),
        include_weekly=False,
        check_windows=False,
    )
    issued = publish_brief(live, tmp_path, formats=("md",), clock=lambda: now)
    href = "../" + (issued / "report.md").relative_to(tmp_path).as_posix()
    assert href in page() and "不替代 SPX 点位" in page()
    tool_entry = write_report_index(tmp_path / "SPY").read_text()
    assert "23 小时 · 最近日线判断" in tool_entry and "美元" in tool_entry
    (issued / "issuance.json").write_text("{}")
    assert href not in page()


def test_equity_plan_does_not_activate_after_its_published_replacement(equity_lifecycle_origin):
    run, brief, (plan, _) = equity_lifecycle_origin
    first = plan.equity.intraday_start_at
    cutoff = first + timedelta(minutes=34)
    initial = lifecycle_snapshot(run, plan, cutoff)
    origin = ParentIssuance(brief.brief_digest, plan.issued_at, run.prepared, digest(plan))
    old = _check_track(
        plan, origin, initial, background_bundle(initial, "60m", as_of=cutoff), cutoff
    )
    assert old.lifecycle.observation.state == "NEAR"
    cancelled = _transition(
        plan,
        "NEAR",
        "CANCELLED",
        "STRUCTURE_REPLACED",
        plan.periods[0],
        cutoff,
        None,
        effective_at=cutoff,
    )
    newer = lifecycle_snapshot(run, plan, first + timedelta(minutes=95))
    row = settle_equity_intraday_track(
        plan,
        old,
        origin,
        newer,
        receipt_cutoff=newer.as_of,
        cancellation=cancelled,
    )
    assert row["observation"]["state"] == "CANCELLED"
    assert row["observation"]["activation_at"] is None
    assert [event["to_state"] for event in row["transitions"]] == ["CANCELLED"]


def test_intraday_equity_plan_settlement_rechecks_original_prefix_and_is_repeatable(
    equity_lifecycle_origin, tmp_path
):
    run, brief, (short, _) = equity_lifecycle_origin
    first = short.equity.intraday_start_at
    initial = lifecycle_snapshot(run, short, first + timedelta(minutes=35))
    follow_up = lifecycle_snapshot(
        run,
        short,
        first + timedelta(minutes=85),
        overrides={
            first + timedelta(minutes=45): (97, 110, 101),
        },
    )
    cache = tmp_path / "cache"
    settings = Settings(cache={"directory": cache})
    analysis = build_brief(
        AnalysisRequest(
            symbol="SPY", as_of=initial.as_of, timeframe="15m", mode="FROZEN_DATA_REPLAY"
        ),
        initial,
        settings,
        include_weekly=False,
        check_windows=False,
    )
    plan_inputs = {
        digest(row.plan): ParentIssuance(
            brief.brief_digest, row.plan.issued_at, run.prepared, digest(row.plan)
        )
        for row in brief.index_guidance.tracks
    }
    tracking = build_intraday_tracking(
        analysis.brief, analysis.prepared, brief, plan_inputs, settings.index_guidance
    )
    payload = analysis.brief.model_copy(
        update={
            "schema_version": "1.4",
            "index_context": IndexContext(
                as_of=analysis.brief.as_of,
                main_snapshot_id=analysis.prepared.snapshot_id,
                intraday=tracking,
            ),
        }
    )
    payload = Brief.model_validate(
        payload.model_copy(
            update={
                "brief_digest": digest(
                    payload.model_dump(mode="json", exclude={"brief_digest", "generated_at"})
                )
            }
        )
    )
    assert payload.index_context.intraday.tracks[0].lifecycle.observation.state == "TRIGGERED"
    assert "本标的预案已触发" in brief_markdown(payload)
    store = SnapshotStore(cache)
    history = HistoryStore(cache)
    for snapshot in (run.prepared, initial, analysis.prepared, follow_up):
        store.save(snapshot)
    parent_dir = publish_brief(replace(run, brief=brief), tmp_path / "reports", formats=())
    child_dir = publish_brief(replace(analysis, brief=payload), tmp_path / "reports", formats=())
    history.register(brief, parent_dir)
    history.register(payload, child_dir)
    assert (
        history.latest_equity_lifecycle(
            short,
            retrospective=False,
            visible_by=initial.as_of - timedelta(microseconds=1),
        )
        is None
    )
    witness = history.latest_equity_lifecycle(short, retrospective=False, visible_by=initial.as_of)
    assert witness.report_digest == payload.brief_digest
    refreshed = replace(run, brief=brief.model_copy(update={"as_of": follow_up.as_of}))
    carried = attach_previous(
        refreshed,
        brief,
        previous_source=run.source,
        current_source=run.source,
        intraday_witnesses={digest(short): witness},
    )
    assert carried.brief.index_guidance.tracks[0].intraday_witness == witness
    assert (
        carried.brief.index_guidance.tracks[0].observation.activation_bar_id
        == witness.lifecycle.observation.activation_bar_id
    )
    assert carried.brief.index_guidance.tracks[0].observation.state == "TRIGGERED"
    daily_reading = brief_markdown(carried.brief)
    assert "日栏不替代该证据" in daily_reading
    assert "本标的预案已触发" in daily_reading
    args = [
        "settle",
        str(child_dir / "brief.json"),
        "--snapshot",
        follow_up.snapshot_id,
        "--cache-root",
        str(cache),
        "--json",
    ]
    cli = CliRunner()
    result = cli.invoke(app, args)
    assert result.exit_code == 0, (result.output, result.exception)
    rows = json.loads(result.output)["equity_intraday_plans"]
    assert len(rows) == 2
    assert all(row["observation"]["state"] == "TARGET_REACHED" for row in rows)
    assert [step["to_state"] for step in rows[0]["transitions"]] == ["TRIGGERED", "TARGET_REACHED"]
    assert json.loads(cli.invoke(app, args).output)["equity_intraday_plans"] == rows

    corrected = lifecycle_snapshot(run, short, follow_up.as_of, overrides={first: (97, 102, 100)})
    with pytest.raises(DataError, match="PREFIX_REVISED"):
        settle_equity_intraday_track(
            short,
            tracking.tracks[0],
            plan_inputs[digest(short)],
            corrected,
            receipt_cutoff=corrected.as_of,
        )


def test_freeze_and_settle_the_same_two_horizons(origin):
    b = projected(origin)
    short, swing = (t.plan for t in b.index_guidance.tracks)
    assert short.plan_id != swing.plan_id
    assert short.trigger.side == "CLOSE"
    assert short.max_entry_index_price == 102
    assert short.activation_deadline == short.periods[1].end_at
    assert short.periods[0].start_at >= short.issued_at
    q = [(97, 109, 101), (98, 108, 107)]
    trigger, event = observe_plan(short, subsequent(origin, short, q[:1]))
    assert trigger.state == "TRIGGERED"
    assert trigger.activation_price == 101
    assert trigger.activation_target_distance.points == 7
    assert trigger.due_session == short.periods[4].end_session
    assert event[-1].source_bar_id == trigger.activation_bar_id
    for plan in (short, swing):
        obs, transitions = observe_plan(plan, subsequent(origin, short, q))
        assert [t.to_state for t in transitions] == ["TRIGGERED", "TARGET_REACHED"]
        assert obs.exit_session == plan.periods[1].end_session
        assert observe_plan(plan, subsequent(origin, short, q), obs) == (obs, ())


@pytest.mark.parametrize(
    "quotes,expected,reason",
    [
        ([(97, 104, 104), (97, 109, 108)], "CANCELLED", "INDEX_CHASE_LIMIT"),
        ([(95, 103, 101)], "AMBIGUOUS", "SAME_BAR_TRIGGER_AND_EXIT"),
        ([(97, 102, 101), (95, 109, 108)], "AMBIGUOUS", "SAME_BAR_TARGET_AND_EXIT"),
        ([(97, 100, 100), (97, 100, 100)], "EXPIRED", "ACTIVATION_DEADLINE"),
        ([(95, 99, 98)], "INVALIDATED", "HARD_INVALIDATION"),
        ([(97, 102, 101), *([(97, 105, 104)] * 4)], "EXPIRED", "HOLDING_DEADLINE"),
    ],
)
def test_index_outcomes_are_causal(origin, quotes, expected, reason):
    plan = projected(origin).index_guidance.tracks[0].plan
    obs, _ = observe_plan(plan, subsequent(origin, plan, quotes))
    assert (obs.state, obs.reason) == (expected, reason)


def test_daily_observation_does_not_settle_an_unverified_wick(origin):
    plan = projected(origin).index_guidance.tracks[0].plan
    good = subsequent(origin, plan, [(97, 102, 101), (97, 109, 107)])
    actual, _ = observe_plan(plan, good)
    assert actual.state == "TARGET_REACHED"
    alleged_range = good.raw_bars[-1].model_copy(update={"range_source": "COMPONENT_EXTREMA"})
    unproven = good.model_copy(update={"raw_bars": (*good.raw_bars[:-1], alleged_range)})
    waiting, changes = observe_plan(plan, unproven)
    assert waiting.state == "TRIGGERED" and waiting.quality == "DATA_PENDING"
    assert waiting.reason == "UNVERIFIED_OHLC_RANGE"
    assert [change.to_state for change in changes] == ["TRIGGERED"]


def test_missing_session_blocks_future_hits_and_late_last_close_cannot_activate(origin):
    plan = projected(origin).index_guidance.tracks[0].plan
    lost = subsequent(origin, plan, [None, (97, 103, 101), (97, 109, 107)])
    obs, events = observe_plan(plan, lost)
    assert obs.quality == "DATA_PENDING"
    assert not events
    repaired = subsequent(origin, plan, [(97, 100, 98), (97, 103, 101), (97, 109, 107)])
    assert observe_plan(plan, repaired, obs)[0].state == "TARGET_REACHED"

    last = subsequent(origin, plan, [(97, 100, 98), (97, 103, 101)])
    delayed_at = last.bars[-1].usable_at + timedelta(microseconds=1)
    delayed = (*last.bars[:-1], last.bars[-1].model_copy(update={"available_at": delayed_at}))
    last = last.model_copy(update={"bars": delayed, "raw_bars": delayed, "as_of": delayed_at})
    assert observe_plan(plan, last)[0].reason == "ACTIVATION_DEADLINE"


@pytest.mark.parametrize("mode", ["LIVE", "FROZEN_DATA_REPLAY"])
def test_native_daily_close_can_trigger_in_final_session_at_its_frozen_receipt_deadline(
    origin, mode
):
    from elliottwaver.data.calendar import bar_window, load_calendar

    prepared = origin.prepared
    native = prepared.model_copy(
        update={
            "provenance": prepared.provenance.model_copy(
                update={"provider": "yahoo_index", "feed": "yahoo-index"}
            )
        }
    )
    native_origin = replace(
        origin,
        prepared=native,
        brief=origin.brief.model_copy(update={"feed": "yahoo-index", "mode": mode}),
    )
    track = projected(
        native_origin, IndexGuidanceConfig(activation_sessions=1)
    ).index_guidance.tracks[0]
    plan = track.plan
    period = plan.periods[0]
    calendar = load_calendar(native.instrument, period.end_session, period.end_session)
    opened, closed, usable = bar_window(calendar.session(period.end_session), "US", 20)
    assert plan.activation_deadline == period.end_at < usable
    late = usable + timedelta(minutes=5)

    source = subsequent(native_origin, plan, [(97, 103, 101)])
    seed = source.bars[-1]
    raw = Bar.model_validate(
        seed.model_dump()
        | {
            "start_at": opened,
            "end_at": closed,
            "available_at": usable,
            "observed_at": late,
        }
    )
    adjusted = raw.model_copy(update={"observed_at": usable})
    source = source.model_copy(
        update={
            "bars": (*source.bars[:-1], adjusted),
            "raw_bars": (*source.raw_bars[:-1], raw),
            "as_of": late,
        }
    )
    obs, transitions = observe_plan(plan, source)
    assert obs.state == "TRIGGERED"
    assert plan.activation_receipt_deadline == late
    assert obs.activation_at == (late if mode == "LIVE" else usable)
    assert transitions[-1].effective_at == period.end_at
    assert settle_index_track(track, source)["observation"]["activation_bar_id"] == raw.bar_id

    skipped = source.model_copy(update={"as_of": usable - timedelta(microseconds=1)})
    assert observe_plan(plan, skipped)[0].quality == "DATA_PENDING"
    after = late + timedelta(microseconds=1)
    delayed = raw.model_copy(
        update={
            "observed_at": after,
            **({"available_at": after} if mode == "FROZEN_DATA_REPLAY" else {}),
        }
    )
    source = source.model_copy(
        update={"raw_bars": (*source.raw_bars[:-1], delayed), "as_of": after}
    )
    expired, _ = observe_plan(plan, source)
    assert expired.state == "EXPIRED" and expired.activation_at is None

    legacy = type(plan).model_validate(
        plan.model_dump(
            exclude={
                "activation_nominal_available_at",
                "activation_receipt_deadline",
            }
        )
    )
    assert "activation_receipt_deadline" not in legacy.model_dump(mode="json")
    assert observe_plan(legacy, source)[0].state == "EXPIRED"


@pytest.mark.parametrize(
    "symbol,feed,issued,market_close,nominal",
    [
        ("SPX", "yahoo-index", "2025-11-27T22:00Z", "2025-11-28T18:00Z", "2025-11-29T05:20Z"),
        ("000300.SH", "sina-index", "2025-12-01T00:00Z", "2025-12-01T07:00Z", "2025-12-01T07:20Z"),
    ],
)
def test_new_plan_freezes_native_daily_clock_independent_of_exchange_close(
    origin, symbol, feed, issued, market_close, nominal
):
    parsed = datetime.fromisoformat
    native = origin.prepared.model_copy(update={"instrument": route_symbol(symbol)})
    brief = origin.brief.model_copy(
        update={
            "symbol": symbol,
            "feed": feed,
            "as_of": parsed(issued),
            "outlook": origin.brief.outlook.model_copy(update={"issued_at": parsed(issued)}),
        }
    )
    run = replace(origin, prepared=native, brief=brief)
    policy = IndexGuidanceConfig(activation_sessions=1, daily_receipt_grace_minutes=7)
    plan = projected(run, policy).index_guidance.tracks[0].plan
    assert plan.activation_deadline == parsed(market_close)
    assert plan.activation_nominal_available_at == parsed(nominal)
    assert plan.daily_activation_cutoff == parsed(nominal) + timedelta(minutes=7)


def test_target_distance_signed_and_competing_event_math():
    zone = TARGET.model_copy(update={"low": 104, "high": 106})
    lower = TARGET.model_copy(update={"low": 94, "high": 96})
    assert target_distance(zone, 100, 2, "UP").atr == 2
    assert target_distance(lower, 100, 2, "DOWN").atr == 2
    assert target_distance(zone, 105, 0, "UP").location == "IN_ZONE"
    assert target_distance(zone, 107, None, "UP").points == -3
    complete = [
        TimedOutcome(2, "TARGET"),
        TimedOutcome(3, "INVALIDATION"),
        TimedOutcome(5, "TARGET"),
    ]
    report = competing_risks(complete)["by_session"]
    assert report["2"]["target"] == pytest.approx(1 / 3)
    assert report["5"]["target"] == pytest.approx(2 / 3)
    report = competing_risks([*complete[:2], TimedOutcome(4, "CENSORED")])["by_session"]
    assert report["5"]["target"] == pytest.approx(1 / 3)
    assert report["5"]["at_risk"] == 0
    report = competing_risks([TimedOutcome(2, "UNKNOWN")])["by_session"]
    assert report["2"]["target_ambiguity_range"] == [0, 1]


def test_confirmation_delay_uses_only_visible_same_structure(origin):
    plan = projected(origin).index_guidance.tracks[0].plan
    evidence = plan.confirmation.model_copy(
        update={"confirmation_price": 104, "confirmation_atr": 2}
    )
    assert (
        confirmation_evidence(
            origin.qualified[0],
            origin.prepared.model_copy(
                update={"as_of": evidence.confirmed_at - timedelta(seconds=1)}
            ),
            [2] * len(origin.prepared.bars),
        )
        != plan.confirmation
    )
    bar = subsequent(origin, plan, [(105, 107, 106)]).bars[-1]
    target = TARGET.model_copy(update={"low": 110, "high": 112})
    quote = next_index_price(evidence, bar, bar.bar_id, target)
    assert (quote.moved_points, quote.moved_atr, quote.remaining.atr) == (2, 1, 2)
    assert quote.available_at > evidence.confirmed_at


def next_brief(old, base, source, *, key=None):
    last = source.bars[-1]
    tracks = []
    for track in base.index_guidance.tracks:
        draft = track.plan.model_copy(update={"structure_key": key or track.plan.structure_key})
        tracks.append(track.model_copy(update={"plan": draft}))
    base = base.model_copy(
        update={
            "last_bar_end_at": last.end_at,
            "last_bar_id": last.bar_id,
            "as_of": source.as_of,
            "market_asof": last.session_date,
            "input_snapshot_id": source.snapshot_id,
            "index_guidance": base.index_guidance.model_copy(update={"tracks": tuple(tracks)}),
        }
    )
    comparison = SimpleNamespace(change="SAME_COUNT", data_revision="NONE")
    return base.model_copy(
        update={"index_guidance": reconcile_index_guidance(base, old, source, comparison)}
    )


def test_transient_recount_preserves_frozen_plan_and_invalidates_once(origin):
    a = projected(origin, IndexGuidanceConfig(activation_sessions=5))
    first = a.index_guidance.tracks[0].plan
    quotes = [(97, 99, 98), (97, 99, 98), (97, 99, 98), (95, 99, 98)]
    current = a
    for i, key in enumerate(("B", "A", "A", "A"), 1):
        source = subsequent(origin, first, quotes[:i])
        current = next_brief(current, a, source, key=key)
        track = current.index_guidance.tracks[0]
        assert track.plan.plan_id == first.plan_id
        if i == 1:
            assert track.pending_structure_key == "B"
    assert track.observation.state == "INVALIDATED"
    assert [t.to_state for t in track.transitions] == ["INVALIDATED"]
    assert observe_plan(first, source, track.observation)[1] == ()


def _classical_plan_fixture(origin, plan_key, variant=None, *, omit_child=False):
    points = tuple(
        StructurePoint(
            point_id=f"p{i}",
            pivot=wave.pivot,
            bar_id=wave.pivot.extreme_bar_id,
            price_coordinate_id=origin.brief.price_coordinate_id,
        )
        for i, wave in enumerate(origin.result.scenarios[0].completed_waves)
    )
    assert len(points) >= 2
    root = StructureNode(
        node_id="root",
        pattern_type="IMPULSE",
        timeframe="1d",
        status="VERIFIED",
        direction="UP",
        stage="COMPLETE",
        points=points,
        child_links=()
        if omit_child
        else (
            StructureLeg(
                wave_label="1",
                left_id="p0",
                right_id="p1",
                child_node_id="one",
                status="VERIFIED",
            ),
        ),
    )
    child = StructureNode(
        node_id="one",
        pattern_type="DIAGONAL",
        timeframe="1d",
        status="VERIFIED",
        direction="UP",
        stage="COMPLETE",
        variant=variant,
        points=points[:2],
    )
    tree = WaveStructure(
        version="classical_structure_v1",
        status="VERIFIED",
        root_id=root.node_id,
        nodes=(root,) if omit_child else (root, child),
    )
    return projected(
        origin,
        IndexGuidanceConfig(activation_sessions=5),
        structure=plan_key,
        card_updates={"structure": tree, "count_key": "fixed-orthodox-endpoints"},
    )


def test_evidence_updates_do_not_reissue_or_erase_the_frozen_plan(origin):
    earlier = _classical_plan_fixture(origin, "initial")
    verified = _classical_plan_fixture(origin, "proven", "CONTRACTING_DIAGONAL")
    weak = _classical_plan_fixture(origin, "thin", omit_child=True)
    competing = _classical_plan_fixture(origin, "competing", "EXPANDING_DIAGONAL")
    initial = earlier.index_guidance.tracks[0]
    proof = verified.index_guidance.tracks[0].structure_evidence
    assert proof != initial.structure_evidence
    assert "structure_evidence" not in projected(origin).index_guidance.tracks[0].model_dump()
    quotes = [(97, 99, 98)] * 4

    previous = earlier
    for i, draft in enumerate((verified, weak, competing, competing), 1):
        current = next_brief(previous, draft, subsequent(origin, initial.plan, quotes[:i]))
        track = current.index_guidance.tracks[0]
        if i < 4:
            assert track.plan == initial.plan
            assert track.structure_evidence == proof
            assert track.pending_structure_key == ("competing" if i == 3 else None)
            assert not track.transitions
        previous = current

    assert track.plan.parent_plan_id == initial.plan.plan_id
    assert track.plan.revision == initial.plan.revision + 1
    assert track.structure_evidence == competing.index_guidance.tracks[0].structure_evidence
    assert [transition.reason for transition in track.transitions].count("STRUCTURE_REPLACED") == 1


def test_activation_uses_frozen_terms_even_when_the_same_report_adds_proof(origin, tmp_path):
    old = _classical_plan_fixture(origin, "original")
    proof = _classical_plan_fixture(origin, "proven", "CONTRACTING_DIAGONAL")
    issued = old.index_guidance.tracks[0].plan
    newer = next_brief(old, proof, subsequent(origin, issued, [(98, 103, 101)]))
    track = newer.index_guidance.tracks[0]
    assert track.plan == issued
    assert track.structure_evidence == proof.index_guidance.tracks[0].structure_evidence
    assert track.observation.state == "TRIGGERED"
    assert len(track.transitions) == 1 and track.transitions[0].plan_id == issued.plan_id

    path = publish_brief(replace(origin, brief=proof), tmp_path, formats=())
    saved, _ = read_brief_report(path)
    assert saved.index_guidance.tracks == proof.index_guidance.tracks


def test_switching_engine_on_same_signal_cancels_only_waiting_old_plans(origin):
    earlier = projected(origin)
    old = earlier.index_guidance.tracks[0]
    updated = earlier.model_copy(update={"engine_version": "classical-new-engine"})
    decision = SimpleNamespace(change="CONFIG_CHANGED", data_revision="NONE")
    first = reconcile_index_guidance(updated, earlier, origin.prepared, decision)
    assert first.comparison == "POLICY_CHANGED"
    track = first.tracks[0]
    assert track.plan == old.plan
    assert track.observation.state == "CANCELLED"
    assert [event.reason for event in track.transitions] == ["POLICY_CHANGED"]

    triggered_source = subsequent(origin, old.plan, [(98, 103, 101)])
    activated = next_brief(earlier, earlier, triggered_source)
    active = activated.index_guidance.tracks[0]
    assert active.observation.state == "TRIGGERED"
    newer = activated.model_copy(update={"engine_version": "classical-new-engine"})
    result = reconcile_index_guidance(newer, activated, triggered_source, decision)
    assert result.tracks[0].observation.state == "TRIGGERED"
    assert result.tracks[0].plan == old.plan


def test_published_cancellation_binds_exact_frozen_terms_and_never_erases_earlier_activation(
    origin,
):
    previous = projected(origin)
    old_track = previous.index_guidance.tracks[0]
    plan = old_track.plan
    sibling = plan.model_copy(update={"max_entry_index_price": plan.max_entry_index_price + 0.25})
    assert (sibling.plan_id, sibling.revision) == (plan.plan_id, plan.revision)
    other_track = old_track.model_copy(
        update={
            "plan": sibling,
            "transitions": (_initial_transition(sibling, old_track.observation.state),),
        }
    )
    assert other_track.transitions[0].transition_id != old_track.transitions[0].transition_id
    draft = previous.model_copy(update={"engine_version": "classical/new"})
    revision = SimpleNamespace(change="CONFIG_CHANGED", data_revision="NONE")
    cancelled = reconcile_index_guidance(draft, previous, origin.prepared, revision)
    current = draft.model_copy(update={"index_guidance": cancelled})
    by_plan = dict(published_plan_transitions(current, {}))
    event = by_plan[digest(plan)]
    assert event.plan_digest == digest(plan) and digest(sibling) not in by_plan

    source = subsequent(origin, plan, [(98, 103, 101)])
    recorded = settle_index_track(old_track, source)
    other = settle_index_track(other_track, source)
    assert recorded["observation"]["state"] == other["observation"]["state"] == "TRIGGERED"
    assert apply_published_cancellation(other, event) == other
    assert apply_published_cancellation(recorded, event)["observation"]["state"] == "CANCELLED"
    late = event.model_copy(
        update={
            "observable_at": source.as_of + timedelta(seconds=1),
            "effective_at": source.as_of + timedelta(seconds=1),
        }
    )
    assert apply_published_cancellation(recorded, late) == recorded


def test_legacy_cancellation_of_a_predecessor_needs_its_original_archived_terms(origin):
    previous = projected(origin)
    old_track = previous.index_guidance.tracks[0]
    plan = old_track.plan
    draft = previous.model_copy(update={"engine_version": "next-engine"})
    comparison = SimpleNamespace(change="CONFIG_CHANGED", data_revision="NONE")
    cancelled = reconcile_index_guidance(draft, previous, origin.prepared, comparison)
    (event,) = cancelled.tracks[0].transitions
    legacy = event.model_copy(update={"plan_digest": None})
    successor = plan.model_copy(
        update={"plan_id": "new-plan", "revision": 2, "parent_plan_id": plan.plan_id}
    )
    current_track = old_track.model_copy(update={"plan": successor, "transitions": (legacy,)})
    current = draft.model_copy(
        update={
            "previous": BriefPrevious(
                change="CONFIG_CHANGED", reason="fixture", previous_digest=previous.brief_digest
            ),
            "index_guidance": draft.index_guidance.model_copy(
                update={"tracks": (current_track, draft.index_guidance.tracks[1])}
            ),
        }
    )

    def cancellations(archive):
        return [
            key
            for key, item in published_plan_transitions(current, archive)
            if item.reason == "POLICY_CHANGED"
        ]

    assert cancellations({}) == []
    assert cancellations({previous.brief_digest: previous}) == [digest(plan)]


def test_sizing_tool_inputs_use_whole_lots_and_preserve_sellable_quantity(origin):
    sizing = IndexSizingInput(
        instrument="TEST.ETF",
        as_of=origin.brief.as_of,
        valid_until=origin.brief.as_of,
        risk_budget=Decimal(1000),
        risk_per_unit=Decimal(2),
        cost_per_unit=Decimal(10),
        cash=Decimal(3200),
        liquidity_limit=250,
        lot_size=100,
        sellable_quantity=50,
    )
    limit = size_index_tool(sizing)
    assert (limit.buy_limit, limit.sell_limit) == (200, 50)
    policy = IndexGuidanceConfig(sizing={"SPX": sizing})
    assert policy.policy_hash == IndexGuidanceConfig().policy_hash


def test_report_history_reminder_and_settle_roundtrip(origin, tmp_path):
    b = projected(origin)
    run = replace(origin, brief=b)
    out = publish_brief(run, tmp_path / "reports", formats=("md",))
    saved, _ = read_brief_report(out)
    assert saved.index_guidance == b.index_guidance
    assert json.loads((out / "manifest.json").read_text())["schema_version"] == "1.4"
    for text in (brief_markdown(b), brief_html(b)):
        assert text.index("单指数预案") < text.index("短期观察")
        assert "5 会话" in text and "20 会话" in text
    cache = tmp_path / "cache"
    history = HistoryStore(cache)
    history.register(b, out)
    rerender = publish_brief(run, tmp_path / "reports", formats=())
    history.register(b, rerender)
    assert len(history.reminders("SPX")) == 2
    identifier = history.reminders("SPX")[0]["transition_id"]
    assert history.acknowledge_reminder("SPX", identifier, mode="FROZEN_DATA_REPLAY")
    assert history.reminders("SPX")[0]["acknowledged_at"]

    plan = b.index_guidance.tracks[0].plan
    source = subsequent(origin, plan, [(97, 105, 101), (98, 108, 107)])
    store = SnapshotStore(cache)
    store.save(origin.prepared)
    sid = store.save(source)
    result = CliRunner().invoke(
        app, ["settle", str(out), "--cache-root", str(cache), "--snapshot", sid, "--json"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert len(data["index_plans"]) == 2
    assert {row["observation"]["state"] for row in data["index_plans"]} == {"TARGET_REACHED"}
    assert all(row["daily_decisions_observed"] == 1 for row in data["index_plan_statistics"])

    path = Path(rerender) / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["mode"] = "LIVE"
    path.write_text(json.dumps(manifest))
    with pytest.raises(DataError, match="BRIEF_REPORT_INVALID"):
        read_brief_report(rerender)


def test_default_wave_engine_can_issue_a_real_synthetic_index_prefix():
    source = demo_bundle("SPX")
    bar = source.bars[186]
    request = AnalysisRequest(
        symbol="SPX",
        end=bar.session_date,
        as_of=bar.usable_at,
        mode="FROZEN_DATA_REPLAY",
    )
    brief = build_brief(
        request, source, Settings(), include_weekly=False, check_windows=False
    ).brief
    assert brief.cards[0].stage == "X_DEVELOPING"
    assert brief.index_guidance.direction == "UP"
    assert all(t.plan.trigger.price == pytest.approx(120.15) for t in brief.index_guidance.tracks)


def test_stable_recount_gets_a_new_revision_on_the_next_complete_session(origin):
    initial = projected(origin, IndexGuidanceConfig(activation_sessions=5))
    plan = initial.index_guidance.tracks[0].plan
    first = subsequent(origin, plan, [(97, 99, 98)])
    second = subsequent(origin, plan, [(97, 99, 98), (97, 99, 98)])
    first_brief = next_brief(initial, initial, first, key="B")
    assert first_brief.index_guidance.tracks[0].plan.plan_id == plan.plan_id
    draft = projected(origin, IndexGuidanceConfig(activation_sessions=5), structure="B")
    # The distinct candidate represents the second day's new frozen evidence.
    tracks = tuple(
        track.model_copy(
            update={"plan": track.plan.model_copy(update={"plan_id": f"new-{track.horizon}"})}
        )
        for track in draft.index_guidance.tracks
    )
    draft = draft.model_copy(
        update={"index_guidance": draft.index_guidance.model_copy(update={"tracks": tracks})}
    )
    second_brief = next_brief(first_brief, draft, second, key="B")
    revised = second_brief.index_guidance.tracks[0]
    assert revised.plan.revision == 2 and revised.plan.parent_plan_id == plan.plan_id
    assert revised.plan.plan_id != plan.plan_id
    assert [t.reason for t in revised.transitions] == ["STRUCTURE_REPLACED", "PLAN_ISSUED"]


def test_revised_signal_cannot_change_a_previously_seen_trigger(origin):
    b = projected(origin)
    plan = b.index_guidance.tracks[0].plan
    finished = subsequent(origin, plan, [(98, 104, 101)])
    prior, _ = observe_plan(plan, finished)
    altered = finished.raw_bars[-2].model_copy(update={"source_revision": "changed"})
    raw = (*finished.raw_bars[:-2], altered, finished.raw_bars[-1])
    updated = finished.model_copy(update={"raw_bars": raw})
    obs, transitions = observe_plan(plan, updated, prior)
    assert obs.quality == "DATA_REVISED"
    assert obs.state == "TRIGGERED" and obs.activation_bar_id == prior.activation_bar_id
    assert not transitions


def test_developing_research_pairs_first_visible_evidence_with_later_confirmation(origin):
    from elliottwaver.evaluation.index_plans import summarize_developing_evidence
    from elliottwaver.schemas.index_plan import DevelopingEvidence

    b = projected(origin)
    plan = b.index_guidance.tracks[0].plan
    source = subsequent(origin, plan, [(97, 100, 99), (100, 108, 104), (101, 111, 106)])
    preview = DevelopingEvidence(
        pivot_id="known-pivot",
        kind="LOW",
        extreme_at=b.as_of,
        extreme_price=96,
        first_seen_at=b.as_of,
        reference_price=99,
        target=TARGET,
        early_eligible=True,
        comparable_entry_ceiling=102,
        hard_boundary=plan.invalidations[0],
    )
    first = b.model_copy(
        update={
            "index_guidance": b.index_guidance.model_copy(
                update={"developing": preview, "confirmation": None}
            )
        }
    )
    bar = source.bars[-1]
    conf = plan.confirmation.model_copy(
        update={"pivot_id": "known-pivot", "confirmed_at": bar.usable_at, "confirmation_price": 106}
    )
    after = b.model_copy(
        update={
            "as_of": bar.usable_at,
            "last_bar_end_at": bar.end_at,
            "index_guidance": b.index_guidance.model_copy(
                update={"confirmation": conf, "developing": None}
            ),
        }
    )
    (report,) = summarize_developing_evidence([(after, source), (first, source), (first, source)])
    (pair,) = report["paired"]
    assert report["counts"]["early_observations"] == 1
    assert pair["confirmed_price_minus_preview_points"] == 7
    assert pair["target_observed_during_wait"] is True
    assert pair["within_preview_limit"] is False


@pytest.mark.parametrize(
    "gap,reason",
    [(2.99, "NEAR_TIE"), (3.0, "NEAR_TIE"), (3.01, "WAIT_FOR_CLOSE")],
)
def test_close_opposing_cards_at_the_frozen_score_boundary(origin, gap, reason):
    brief = projected(origin)
    first = brief.cards[0].model_copy(update={"quality_score": 60, "coverage": 0.85})
    alternative = first.model_copy(
        update={
            "next_leg_bias": "DOWN",
            "role": "ALTERNATE",
            "quality_score": 60 - gap,
            "structure_key": "other",
            "scenario_id": "other",
        }
    )
    draft = brief.model_copy(update={"cards": (first, alternative)})
    guidance = build_index_guidance(
        draft,
        origin.prepared,
        origin.qualified,
        [2.0] * len(origin.prepared.bars),
        IndexGuidanceConfig(),
    )
    assert guidance.tracks[0].observation.reason == reason


def test_pending_running_flat_explanation_blocks_new_plans(origin):
    ready = projected(origin)
    structure = WaveStructure(
        version="classical_structure_v1",
        root_id="root",
        status="PENDING",
        nodes=(
            StructureNode(
                node_id="root",
                timeframe="1d",
                pattern_type="FLAT",
                variant="RUNNING_FLAT",
                direction="DOWN",
                stage="COMPLETE",
                points=(),
                status="PENDING",
                rules=(RuleResult(rule_id=RUNNING_FLAT_PROOF, status="PENDING", reason="待证"),),
            ),
        ),
    )
    card = ready.cards[0].model_copy(update={"structure": structure})
    blocked = build_index_guidance(
        ready.model_copy(update={"cards": (card,)}),
        origin.prepared,
        origin.qualified,
        [2.0] * len(origin.prepared.bars),
        IndexGuidanceConfig(),
    )
    assert all(
        t.plan is None and t.observation.reason == "STRUCTURE_PROOF_PENDING" for t in blocked.tracks
    )


def test_late_prefix_evidence_moves_confirmation_to_its_actual_availability(origin):
    brief = projected(origin)
    plan = brief.index_guidance.tracks[0].plan
    selected = next(s for s in origin.qualified if s.scenario_id == plan.scenario_id)
    earlier = origin.prepared.raw_bars[0]
    delayed_at = plan.confirmation.confirmed_at + timedelta(microseconds=1)
    raw = (earlier.model_copy(update={"available_at": delayed_at}), *origin.prepared.raw_bars[1:])
    altered = origin.prepared.model_copy(update={"raw_bars": raw})
    confirmation = confirmation_evidence(selected, altered, [2.0] * len(altered.bars))
    assert confirmation.engine_confirmed_at == plan.confirmation.confirmed_at
    assert confirmation.confirmed_at == delayed_at
    assert (
        confirmation.extreme_to_confirmation_seconds
        == (delayed_at - confirmation.extreme_at).total_seconds()
    )


def test_parallel_reminder_registration_and_file_write_retry(origin, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import elliottwaver.visualization.brief_formatter as formatter

    b = projected(origin)
    run = replace(origin, brief=b)
    actual = formatter.atomic_write

    def broken(path, content):
        if path.name == "manifest.json":
            raise OSError("injected disk failure")
        return actual(path, content)

    monkeypatch.setattr(formatter, "atomic_write", broken)
    with pytest.raises(formatter.ExportError):
        publish_brief(run, tmp_path / "reports", formats=())
    assert not list((tmp_path / "reports").rglob("brief.json"))
    monkeypatch.setattr(formatter, "atomic_write", actual)
    journal = HistoryStore(tmp_path / "cache")

    def record(formats):
        path = publish_brief(run, tmp_path / "reports", formats=formats)
        journal.register(b, path)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(record, [(), ("md",), ()]))
    reminders = journal.reminders("SPX")
    assert len(reminders) == 2
    assert len({entry["transition_id"] for entry in reminders}) == 2


def test_native_index_refresh_keeps_frozen_observation_basis(origin):
    from elliottwaver.evaluation.index_plans import settle_index_track

    draft = projected(origin).index_guidance.tracks[0]
    track = draft.model_copy(update={"plan": draft.plan.model_copy(update={"adjustment": "none"})})
    b = subsequent(origin, track.plan, [(97, 103, 101)])
    b = b.model_copy(
        update={
            "provenance": b.provenance.model_copy(
                update={
                    "adjustment": "none",
                    "price_coordinate_id": "next-snapshot-native-points",
                }
            )
        }
    )
    assert observe_plan(track.plan, b)[0].state == "TRIGGERED"
    assert settle_index_track(track, b)["observation"]["state"] == "TRIGGERED"
    wrong = b.model_copy(update={"provenance": b.provenance.model_copy(update={"feed": "other"})})
    assert observe_plan(track.plan, wrong)[0].quality == "NOT_COMPARABLE"


def test_activation_uses_complete_prefix_availability(origin):
    plan = projected(origin).index_guidance.tracks[0].plan
    source = subsequent(origin, plan, [(97, 100, 98), (97, 103, 101)])
    late_at = plan.activation_deadline + timedelta(seconds=10)
    late_raw = source.raw_bars[-2].model_copy(update={"available_at": late_at})
    raw = (*source.raw_bars[:-2], late_raw, source.raw_bars[-1])
    source = source.model_copy(update={"raw_bars": raw, "as_of": late_at})
    obs, transitions = observe_plan(plan, source)
    assert obs.reason == "ACTIVATION_DEADLINE"
    assert obs.activation_at is None
    assert transitions[-1].observable_at == late_at


@pytest.mark.parametrize("delayed_index", [-2, -1])
def test_live_activation_uses_both_receipts_and_replay_uses_nominal_time(origin, delayed_index):
    plan = projected(origin).index_guidance.tracks[0].plan
    live = plan.model_copy(update={"mode": "LIVE"})
    deadline = plan.activation_deadline
    late = deadline + timedelta(seconds=10)
    source = subsequent(origin, plan, [(97, 99, 98), (97, 103, 101)])
    raw = list(source.raw_bars)
    raw[delayed_index] = raw[delayed_index].model_copy(update={"observed_at": late})
    source = source.model_copy(update={"raw_bars": tuple(raw)})

    pending, transitions = observe_plan(live, source)
    assert pending.quality == "DATA_PENDING" and pending.activation_at is None
    assert not any(event.to_state == "TRIGGERED" for event in transitions)

    expired, transitions = observe_plan(live, source, pending, receipt_cutoff=late)
    assert expired.state == "EXPIRED" and expired.activation_at is None
    assert transitions[-1].observable_at == late
    assert observe_plan(plan, source)[0].activation_at == deadline

    boundary = raw[delayed_index].model_copy(update={"observed_at": deadline})
    raw[delayed_index] = boundary
    timely = source.model_copy(update={"raw_bars": tuple(raw)})
    active, transitions = observe_plan(live, timely)
    assert active.state == "TRIGGERED" and active.activation_at == deadline
    assert transitions[-1].observable_at == deadline


def test_live_refresh_preserves_receipt_of_previously_observed_prefix(origin):
    plan = projected(origin).index_guidance.tracks[0].plan.model_copy(update={"mode": "LIVE"})
    first = subsequent(origin, plan, [(97, 99, 98)])
    prior, _ = observe_plan(plan, first)
    late = plan.activation_deadline + timedelta(seconds=10)
    source = subsequent(origin, plan, [(97, 99, 98), (97, 103, 101)], as_of=late)
    refreshed = source.raw_bars[-2].model_copy(update={"observed_at": late})
    source = source.model_copy(
        update={"raw_bars": (*source.raw_bars[:-2], refreshed, source.raw_bars[-1])}
    )
    active, _ = observe_plan(plan, source, prior)
    assert active.activation_at == plan.activation_deadline
    assert observe_plan(plan, source)[0].state == "EXPIRED"


def test_live_brief_distinguishes_analysis_cutoff_from_receipt_cutoff(origin):
    issued = projected(origin)
    live_tracks = tuple(
        track.model_copy(update={"plan": track.plan.model_copy(update={"mode": "LIVE"})})
        for track in issued.index_guidance.tracks
    )
    issued = issued.model_copy(
        update={
            "mode": "LIVE",
            "index_guidance": issued.index_guidance.model_copy(update={"tracks": live_tracks}),
        }
    )
    plan = live_tracks[0].plan
    source = subsequent(origin, plan, [(97, 99, 98), (97, 103, 101)])
    late = plan.activation_deadline + timedelta(seconds=10)
    bars = (*source.bars[:-1], source.bars[-1].model_copy(update={"observed_at": late}))
    source = source.model_copy(update={"bars": bars, "raw_bars": bars})
    update = next_brief(issued, issued.model_copy(update={"generated_at": late}), source)
    assert update.as_of == plan.activation_deadline
    for track in update.index_guidance.tracks:
        assert track.observation.state == "EXPIRED"
        assert track.observation.activation_at is None
        assert track.transitions[-1].observable_at == late


def test_confirmation_identity_disambiguates_equal_availability(origin):
    plan = projected(origin).index_guidance.tracks[0].plan
    scenario = next(row for row in origin.qualified if row.scenario_id == plan.scenario_id)
    original = plan.confirmation
    index = next(
        i
        for i, bar in enumerate(origin.prepared.raw_bars)
        if bar.bar_id == original.confirmation_bar_id
    )
    altered = origin.prepared.bars[index - 1].model_copy(
        update={"available_at": original.engine_confirmed_at}
    )
    bars = (*origin.prepared.bars[: index - 1], altered, *origin.prepared.bars[index:])
    source = origin.prepared.model_copy(update={"bars": bars})
    actual = confirmation_evidence(scenario, source, [2.0] * len(bars))
    assert (actual.confirmation_price, actual.confirmation_bar_id) == (
        original.confirmation_price,
        original.confirmation_bar_id,
    )


def test_settlement_refuses_older_snapshot_and_bounds_actual_touches(origin):
    from elliottwaver.evaluation.index_plans import settle_index_track, summarize_index_plans

    track = projected(origin).index_guidance.tracks[0]
    activated = subsequent(origin, track.plan, [(97, 103, 101)])
    reached = subsequent(origin, track.plan, [(97, 103, 101), (97, 109, 108)])
    obs, changes = observe_plan(track.plan, reached)
    assert obs.state == "TARGET_REACHED"
    completed = track.model_copy(update={"observation": obs, "transitions": changes})
    with pytest.raises(DataError, match="INDEX_SETTLEMENT_OBSERVATION_UNCOVERED"):
        settle_index_track(completed, activated)
    trigger_collision = subsequent(origin, track.plan, [(95, 103, 101)])
    target_collision = subsequent(origin, track.plan, [(97, 103, 101), (95, 109, 108)])
    for source, upper in ((trigger_collision, 0.0), (target_collision, 1.0)):
        outcome = settle_index_track(track, source)
        (group,) = summarize_index_plans([outcome])
        assert group["from_issuance"]["by_session"]["2"]["target_ambiguity_range"] == [0.0, upper]


def test_settlement_rejects_a_revised_activation_or_intermediate_bar(origin):
    from elliottwaver.evaluation.index_plans import settle_index_track

    track = projected(origin).index_guidance.tracks[0]
    quotes = [(97, 103, 101), (97, 106, 99), (97, 109, 99)]
    source = subsequent(origin, track.plan, quotes)
    prior, events = observe_plan(track.plan, source)
    assert prior.state == "TARGET_REACHED"
    carried = track.model_copy(update={"observation": prior, "transitions": events})
    assert settle_index_track(carried, source)["observation"]["state"] == "TARGET_REACHED"

    removed_activation = subsequent(origin, track.plan, [(97, 99, 98), *quotes[1:]])
    assert settle_index_track(track, removed_activation)["observation"]["state"] == "EXPIRED"
    for witness in (prior, prior.model_copy(update={"through_evidence": None})):
        legacy_or_current = carried.model_copy(update={"observation": witness, "transitions": ()})
        with pytest.raises(DataError, match="INDEX_SETTLEMENT_OBSERVATION_UNCOVERED"):
            settle_index_track(legacy_or_current, removed_activation)

    new_invalidation = subsequent(origin, track.plan, [quotes[0], (95, 106, 99), quotes[2]])
    assert settle_index_track(track, new_invalidation)["observation"]["state"] == "INVALIDATED"
    with pytest.raises(DataError, match="INDEX_SETTLEMENT_OBSERVATION_UNCOVERED"):
        settle_index_track(carried, new_invalidation)


@pytest.mark.parametrize(("low", "invalidation_upper"), [(97, 0.0), (95, 1.0)])
def test_stage_exit_only_limits_the_target_upper_bound(origin, low, invalidation_upper):
    from elliottwaver.evaluation.index_plans import settle_index_track, summarize_index_plans

    track = projected(origin).index_guidance.tracks[0]
    plan = track.plan.model_copy(
        update={"stage_exits": (condition(origin.brief, "STAGE_EXIT", "LOW", "<", 98),)}
    )
    track = track.model_copy(update={"plan": plan})
    source = subsequent(origin, plan, [(99, 103, 101), (low, 109, 102)])
    new = settle_index_track(track, source)
    assert new["observation"]["state"] == "AMBIGUOUS"
    obs, _ = observe_plan(plan, source)
    legacy = track.model_copy(
        update={
            "observation": obs.model_copy(
                update={"reason": "SAME_BAR_TARGET_AND_EXIT", "through_evidence": None}
            )
        }
    )
    for row in (new, settle_index_track(legacy, source)):
        (group,) = summarize_index_plans([row])
        bounds = group["from_activation"]["by_session"]["2"]
        assert bounds["target_ambiguity_range"] == [0.0, 1.0]
        assert bounds["invalidation_ambiguity_range"] == [0.0, invalidation_upper]


def test_upgrade_keeps_waiting_legacy_plan_with_nondefault_display_count(origin):
    settings = Settings(analysis={"engine_profile": "classical_v1", "top_k": 10})
    before = projected(origin)
    older_policy = settings.index_guidance.policy_hash_for(
        settings.data.delayed_access_buffer_minutes, previous_pool=True
    )
    old_engine = "rules/score/classical_v1"
    new_engine = "rules/index-decision-pool-v1/score/classical_v1"
    old_hash = settings.computation_hash_at_display_limit(10)
    old_tracks = tuple(
        t.model_copy(
            update={
                "plan": t.plan.model_copy(
                    update={
                        "engine_version": old_engine,
                        "policy_hash": older_policy,
                        "analysis_config_hash": old_hash,
                    }
                )
            }
        )
        for t in before.index_guidance.tracks
    )
    previous = before.model_copy(
        update={
            "config_hash": old_hash,
            "engine_version": old_engine,
            "index_decision": None,
            "index_guidance": before.index_guidance.model_copy(
                update={"tracks": old_tracks, "policy_hash": older_policy, "competition": None}
            ),
        }
    )
    new = before.model_copy(
        update={"engine_version": new_engine, "config_hash": settings.computation_hash}
    )
    change = SimpleNamespace(change="CONFIG_CHANGED", data_revision="NONE")
    compared = reconcile_index_guidance(
        new, previous, origin.prepared, change, prior_config_hashes=frozenset({old_hash})
    )
    for old, track in zip(old_tracks, compared.tracks, strict=True):
        assert (
            track.plan == old.plan
            and track.observation == old.observation
            and not track.transitions
        )
    actual_change = reconcile_index_guidance(
        new,
        previous,
        origin.prepared,
        change,
        prior_config_hashes=frozenset({"different-settings"}),
    )
    assert all(t.observation.state == "CANCELLED" for t in actual_change.tracks)


def test_unpublished_index_analysis_never_activates_a_plan(origin):
    from elliottwaver.multi_index import extract

    brief = projected(origin)
    assert all(
        t.plan and t.observation.state in {"WAITING", "NEAR"} for t in brief.index_guidance.tracks
    )
    period = extract(brief, None, None, "UNPUBLISHED", 3)["1d"]
    assert period.waves and not period.active and not period.plans
    assert "未发行" in "".join(period.summary)
    assert "冻结预案" not in "".join(period.summary + period.details)


def test_two_issued_plans_still_settle_from_business_identity_after_expiry(origin, tmp_path):
    """Simulated terms, with the price target reached on the last swing session."""
    from elliottwaver.decision_records import register_expiry

    b = projected(origin)
    folder = publish_brief(replace(origin, brief=b), tmp_path / "reports", formats=())
    root = tmp_path / "cache"
    history = HistoryStore(root)
    history.register(b, folder)
    store = SnapshotStore(root)
    store.save(origin.prepared)
    swing = b.index_guidance.tracks[1].plan
    bars = [(97, 102, 101)] + [(98, 105, 101)] * 18 + [(101, 108, 106)]
    snapshots = [store.save(subsequent(origin, swing, bars[:n])) for n in (6, 20)]

    def inspect(sid):
        result = CliRunner().invoke(
            app, ["settle", b.brief_digest, "--cache-root", str(root), "--snapshot", sid, "--json"]
        )
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)["index_plans"]

    before = [inspect(sid) for sid in snapshots]
    assert {p["observation"]["state"] for p in before[0]} == {"EXPIRED", "TRIGGERED"}
    assert {p["observation"]["state"] for p in before[1]} == {"EXPIRED", "TARGET_REACHED"}
    # This synthetic frozen fixture is never a target for automatic LIVE cleanup.
    register_expiry(history, folder)
    folder.rename(tmp_path / "removed")
    assert [inspect(sid) for sid in snapshots] == before
    assert len(HistoryStore(root).reminders("SPX")) == 2


def test_sixth_session_independent_swing_uses_retained_receipt(
    equity_lifecycle_origin, tmp_path, monkeypatch
):
    from elliottwaver import decision_records
    from elliottwaver import equity_intraday_watch as watch
    from elliottwaver.cli import equity_independent as resolver
    from elliottwaver.schemas.equity_watch import EquityIntradayWatch
    from elliottwaver.schemas.index_plan import EquityIntradayLifecycle, PlanObservation

    run, _, (_, frozen) = equity_lifecycle_origin
    plan = frozen.model_copy(update={"mode": "LIVE"})
    at = plan.issued_at + timedelta(seconds=1)
    cutoff = plan.periods[5].end_at
    path = tmp_path / "expired"
    origin = SimpleNamespace(
        brief_digest="a" * 64,
        mode="LIVE",
        as_of=plan.issued_at,
        equity_intraday_watch=SimpleNamespace(
            plans=(plan,), terms=SimpleNamespace(input_snapshot_id=plan.input_snapshot_id)
        ),
    )
    current = run.brief.model_copy(
        update={
            "timeframe": plan.confirmation_timeframe,
            "mode": "LIVE",
            "as_of": cutoff,
            "evidence_as_of": cutoff,
        }
    )
    scan = replace(run, brief=current)
    history = SimpleNamespace(
        root=tmp_path,
        query=lambda *a, **k: [{"report_path": str(path)}],
        load=lambda row: origin,
        latest_equity_lifecycle=lambda *a, **k: None,
    )

    def retained(root, folder, key):
        assert (root, folder, key) == (tmp_path, path, origin.brief_digest)
        return SimpleNamespace(readable_at=at)

    monkeypatch.setattr(decision_records, "expired_record", retained)
    monkeypatch.setattr(resolver, "verify_price_basis", lambda *a, **k: ("OK", None, at))
    monkeypatch.setattr(resolver, "background_bundle", lambda *a, **k: None)
    monkeypatch.setattr(
        resolver,
        "observe_equity_intraday",
        lambda *a, **k: EquityIntradayLifecycle(
            snapshot_id=plan.input_snapshot_id, observation=PlanObservation(state="TRIGGERED")
        ),
    )
    store = SimpleNamespace(load=lambda sid: run.prepared)
    prior = resolver.resolve_independent_plans(scan, history, store)
    assert len(prior) == 1 and prior[0].origin_readable_at == at
    assert prior[0].status == "TRIGGERED" and prior[0].horizon == "SWING"
    candidate = EquityIntradayWatch.model_construct(
        plans=(plan,), state="OBSERVATION", reason="fixture", background_status="AVAILABLE"
    )
    monkeypatch.setattr(watch, "build_equity_intraday_watch", lambda *a: candidate)
    monkeypatch.setattr(watch, "issue_independent_plans", lambda *a: candidate)
    result = watch.attach_equity_intraday_watch(scan, Settings(), prior)
    assert result.brief.equity_independent_tracks == prior
    assert not result.brief.equity_intraday_watch.plans
    monkeypatch.setattr(decision_records, "expired_record", lambda *a: None)
    assert not resolver.resolve_independent_plans(scan, history, store)
