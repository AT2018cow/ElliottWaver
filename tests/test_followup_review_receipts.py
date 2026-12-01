"""Acceptance cases for receipt-backed windows and optional context."""

import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_index_context import (
    daily,  # noqa: F401
    slot,
)

from elliottwaver import ENGINE_VERSION
from elliottwaver.brief import build_brief
from elliottwaver.cli import index_context
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import as_weekly
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation import decisions
from elliottwaver.evaluation.decisions import _event_rows, evaluate_protocol
from elliottwaver.evaluation.forward import LiveReport
from elliottwaver.evaluation.index_research import _register_plans
from elliottwaver.evaluation.outcomes import close_band, first_touch, live_legacy_window
from elliottwaver.forecast import ModelRegistry
from elliottwaver.history import HistoryStore
from elliottwaver.index_guidance import _initial_transition
from elliottwaver.schemas.index_execution import IssuanceSlot
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.wave import LevelCondition, PriceZone, WaveScenario
from elliottwaver.settlement import SettlementStore
from elliottwaver.visualization.brief_formatter import publish_brief, read_issuance


def _on_calendar(template, start, end):
    sessions = [
        s for s in load_calendar(template.instrument, start, end).sessions if start <= s.date <= end
    ]
    bars = tuple(
        bar.model_copy(
            update={
                "session_date": session.date,
                "start_at": session.open_at,
                "end_at": session.close_at,
                "available_at": session.close_at,
                "observed_at": session.close_at,
            }
        )
        for bar, session in zip(
            (template.daily_context or template.bars)[: len(sessions)], sessions, strict=True
        )
    )
    return MarketDataBundle.model_validate(
        template.model_dump()
        | {
            "timeframe": "1d",
            "bars": bars,
            "raw_bars": bars,
            "daily_context": (),
            "raw_daily_context": (),
            "expected_bar_starts": (),
            "as_of": bars[-1].end_at,
            "sessions": tuple(s.date for s in sessions),
            "provenance": template.provenance.model_copy(update={"basis_date": sessions[-1].date}),
        }
    )


def test_verified_weekly_brief_settles_using_receipts_of_each_daily_member(tmp_path):
    # The third follow-up week ends on Thursday (Good Friday is closed).
    daily_source = _on_calendar(
        demo_bundle("AAPL", timeframe="1w"), date(2023, 11, 1), date(2025, 5, 2)
    )
    source = as_weekly(daily_source)
    day = date(2025, 3, 28)
    bar = next(b for b in source.bars if b.session_date == day)
    issued_at = bar.end_at + timedelta(minutes=10)
    run = build_brief(
        AnalysisRequest(symbol="AAPL", as_of=issued_at, timeframe="1w"),
        source,
        Settings(),
        include_weekly=False,
        check_windows=False,
        outlook_issued_at=issued_at,
    )
    run = replace(run, brief=run.brief.model_copy(update={"generated_at": issued_at}))
    path = publish_brief(run, tmp_path / "reports", formats=(), clock=lambda: issued_at)
    receipt = read_issuance(path, run.brief)
    assert receipt == issued_at
    expected = tuple(date(2025, *d) for d in ((4, 4), (4, 11), (4, 17), (4, 25), (5, 2)))
    delay = source.as_of + timedelta(seconds=8)
    member = date(2025, 4, 29)
    raw = tuple(
        bar.model_copy(update={"observed_at": delay}) if bar.session_date == member else bar
        for bar in source.raw_daily_context
    )
    source = source.model_copy(update={"raw_daily_context": raw, "as_of": delay})

    def window(cutoff, selected=source):
        return live_legacy_window(
            selected,
            day,
            5,
            readable_at=receipt,
            issuance_dates=run.brief.outcome_dates,
            outcome_as_of=cutoff,
        )

    before = window(delay - timedelta(microseconds=1))
    after = window(delay)
    assert before.dates == after.dates == expected
    assert before.bars[-1] is None
    assert after.bars[-1].usable_at == delay
    assert after.bars[2].end_at.date() == date(2025, 4, 17)
    members = [b for b in daily_source.bars if b.session_date >= date(2025, 4, 28)]
    assert after.bars[-1].high == max(b.high for b in members)
    assert after.bars[-1].low == min(b.low for b in members)
    assert after.bars[-1].close == members[-1].close

    def truncate(b):
        return b.model_copy(update={"end_at": b.start_at + timedelta(hours=2)})

    partial = source.model_copy(
        update={
            name: tuple(
                truncate(b) if b.session_date == member else b for b in getattr(source, name)
            )
            for name in ("daily_context", "raw_daily_context")
        }
    )
    assert window(delay, partial).bars[-1] is None
    week_one = tuple(b for b in daily_source.bars if day < b.session_date <= expected[0])
    wick = max(b.high for b in week_one)
    level = dict(
        active_from=issued_at, reason="fixture", coordinate_id=run.brief.price_coordinate_id
    )
    scenario = WaveScenario.model_construct(
        next_leg_bias="UP",
        conditions=(
            LevelCondition(kind="CONFIRMATION", side="HIGH", op=">=", price=wick, **level),
            LevelCondition(
                kind="INVALIDATION",
                side="LOW",
                op="<",
                price=min(b.low for b in week_one) - 1,
                **level,
            ),
        ),
        target_zones=(
            PriceZone(
                label="fixture",
                low=wick,
                high=wick + 0.1,
                methods=("fixture",),
                independent_method_count=1,
            ),
        ),
    )
    for confirms, status in ((True, "CONFIRMED_FIRST"), (False, "TARGET_FIRST")):
        first = first_touch(scenario, after, 20, confirmation=confirms)
        assert (first.status, first.session) == (status, expected[0])

    event = "CLOSE_BAND_5W_V1"
    store = SettlementStore(tmp_path / "settlement")
    store.register_brief(run.brief, path)
    store.settle_brief(run.brief, path, source)
    rows = store.rows(brief_digest=run.brief.brief_digest)
    assert next(r for r in rows if r["event_id"] == event)["latest"]["status"] == "SETTLED"
    decision = run.brief.model_dump(mode="json") | {"decision_id": "weekly-fixture"}
    (row,) = _event_rows(
        {"events": [event], "grid": {"outcome_as_of": delay.isoformat()}},
        decision,
        source,
        run.prepared,
        run.qualified,
        run.brief.decision_atr,
        issued=LiveReport(run.brief, receipt, run.result, None),
    )
    assert row["status"] in {"UP", "RANGE", "DOWN"}
    assert row["value"] == members[-1].close
    assert row["label_available_at"] == delay.isoformat()


def test_shanghai_window_can_mature_before_the_installed_calendar_boundary():
    source = _on_calendar(demo_bundle("600519"), date(2026, 11, 2), date(2026, 12, 31))
    first = source.bars[0]
    frozen = tuple(source.sessions[1:11])
    window = live_legacy_window(
        source,
        first.session_date,
        20,
        readable_at=first.end_at + timedelta(minutes=1),
        issuance_dates=frozen,
    )
    assert len(window.dates) == 20 and window.dates[:10] == frozen
    assert window.dates[-1] == date(2026, 11, 30)
    assert close_band(window, first.close, 1, 20).value == window.bars[-1].close
    late = next(bar for bar in source.bars if bar.session_date == date(2026, 12, 18))
    incomplete = live_legacy_window(
        source, late.session_date, 20, readable_at=late.end_at + timedelta(minutes=1)
    )
    assert incomplete.dates[-1] == date(2026, 12, 31)
    assert close_band(incomplete, late.close, 1, 20).status == "RIGHT_CENSORED"


@pytest.mark.parametrize("prepublication", (True, False))
def test_automatic_reference_fetch_has_its_own_receipt_cutoff(
    daily,  # noqa: F811
    tmp_path,
    monkeypatch,
    prepublication,
):
    main = daily.prepared
    market = main.as_of
    main_clock = market + timedelta(seconds=2)
    ref_clock = main_clock + timedelta(seconds=8)
    finished = ref_clock + timedelta(seconds=1 if prepublication else -1)
    bars = tuple(b.model_copy(update={"observed_at": b.usable_at}) for b in main.bars)
    run = replace(
        daily,
        prepared=main.model_copy(update={"bars": bars, "raw_bars": bars}),
        brief=daily.brief.model_copy(update={"mode": "LIVE", "evidence_as_of": main_clock}),
    )
    ref = demo_bundle("NDX")
    raw = (*bars[:-1], bars[-1].model_copy(update={"observed_at": ref_clock}))
    ref = MarketDataBundle.model_validate(
        ref.model_dump()
        | {
            "as_of": market,
            "bars": bars,
            "raw_bars": raw,
            "sessions": main.sessions,
            "provenance": ref.provenance.model_copy(update={"basis_date": bars[-1].session_date}),
        }
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return finished

    def fetch(request, settings):
        assert request.symbol == "NDX" and request.as_of == market
        return ref

    monkeypatch.setattr(index_context, "datetime", Clock)
    monkeypatch.setattr(index_context, "fetch_bundle", fetch)
    settings = Settings(index_guidance={"references": {"SPX": "NDX"}, "event_context": False})
    context = index_context.resolve_index_context(
        run,
        AnalysisRequest(symbol="SPX", as_of=market),
        settings,
        HistoryStore(tmp_path),
        SnapshotStore(tmp_path),
    )
    updated = index_context.attach_index_context(run, context, settings)
    assert updated.brief.as_of == market and updated.brief.evidence_as_of == main_clock
    assert updated.brief.index_context.reference_evidence_as_of == (
        ref_clock if prepublication else None
    )
    assert updated.brief.index_context.reference.status == (
        "AVAILABLE" if prepublication else "STALE_REFERENCE"
    )


def test_forward_comparison_passes_previous_verified_issuance(tmp_path, monkeypatch):
    source = _on_calendar(demo_bundle("AAPL"), date(2024, 7, 1), date(2025, 5, 2))
    store = SnapshotStore(tmp_path / "cache")
    dates = (date(2025, 3, 27), date(2025, 3, 28))
    reports = tmp_path / "reports"
    receipts = []
    for day in dates:
        end = next(b.end_at for b in source.bars if b.session_date == day)
        issued = end + timedelta(seconds=31)
        run = build_brief(
            AnalysisRequest(symbol="AAPL", as_of=end, end=day, mode="LIVE"),
            source,
            Settings(),
            include_weekly=False,
            check_windows=False,
            outlook_issued_at=issued,
        )
        current = replace(run, brief=run.brief.model_copy(update={"generated_at": issued}))
        store.save(run.prepared)
        path = publish_brief(current, reports, formats=(), clock=lambda issued=issued: issued)
        receipts.append(read_issuance(path, current.brief))

    descriptor = tmp_path / "protocol.json"
    descriptor.write_text(
        json.dumps(
            {
                "protocol_version": "1",
                "data_status": "SEALED_FORWARD_HOLDOUT",
                "cache_root": str(store.root),
                "samples": [
                    {
                        "symbol": "AAPL",
                        "asset_type": "EQUITY",
                        "source_timeframe": "1d",
                        "snapshot_id": store.save(source),
                    }
                ],
                "grid": {
                    "start": dates[0].isoformat(),
                    "end": dates[1].isoformat(),
                    "outcome_as_of": "2025-05-02",
                    "cadence": "EVERY_SESSION",
                },
                "events": ["CLOSE_BAND_5D_V1"],
            }
        )
    )
    compare = decisions.compare_decisions
    observed = []

    def inspect(previous, current, **kwargs):
        if previous is not None:
            observed.append((previous.market_asof, kwargs.get("previous_visible_at")))
        return compare(previous, current, **kwargs)

    monkeypatch.setattr(decisions, "compare_decisions", inspect)
    output = tmp_path / "evaluated"
    evaluate_protocol(descriptor, output, issued_reports=reports)
    assert observed == [(dates[0], receipts[0])]


def test_model_registry_rejects_pre_stopped_target_engine(approved_model):
    old = ENGINE_VERSION.replace("/projection-v6/", "/projection-v5/")
    assert old != ENGINE_VERSION
    filters = {"engine_version": ENGINE_VERSION, "config_hash": Settings().computation_hash}
    assert ModelRegistry._compatible(approved_model(), **filters)
    assert not ModelRegistry._compatible(approved_model(engine=old), **filters)


@pytest.mark.parametrize("shortened", (False, True))
@pytest.mark.parametrize("archived", (False, True))
def test_geometry_uses_complete_session_even_with_late_daily_deadline(
    daily,  # noqa: F811
    tmp_path,
    shortened,
    archived,
):
    track = daily.brief.index_guidance.tracks[0]
    plan = track.plan
    period = plan.periods[0]
    deadline = period.end_at + timedelta(minutes=25)
    plan = plan.model_copy(
        update={
            "activation_sessions": 1,
            "activation_deadline": period.end_at,
            "activation_nominal_available_at": period.end_at + timedelta(minutes=20),
            "activation_receipt_deadline": deadline,
        }
    )
    track = track.model_copy(
        update={"plan": plan, "transitions": (_initial_transition(plan, track.observation.state),)}
    )
    brief = daily.brief.model_copy(
        update={
            "index_guidance": daily.brief.index_guidance.model_copy(update={"tracks": (track,)})
        }
    )
    close = period.start_at + timedelta(hours=2) if shortened else period.end_at
    bar = slot(period.start_at, close, period.end_session, (102, 99, 101))
    bar = bar.model_copy(update={"available_at": deadline, "observed_at": deadline})
    base = daily.prepared
    if archived:
        base = base.model_copy(
            update={
                name: tuple(
                    b.model_copy(update={"observed_at": b.usable_at}) for b in getattr(base, name)
                )
                for name in ("bars", "raw_bars")
            }
        )
        brief = brief.model_copy(update={"input_snapshot_id": base.snapshot_id})
    source = base.model_copy(
        update={
            "bars": (*base.bars, bar),
            "raw_bars": (*base.raw_bars, bar),
            "as_of": deadline,
            "provenance": base.provenance.model_copy(update={"basis_date": bar.session_date}),
        }
    )
    store = SnapshotStore(tmp_path)
    store.save(base)
    grid = (
        IssuanceSlot(
            session=plan.decision_session,
            cutoff=brief.as_of,
            issue_by=plan.issued_at,
            label_by=plan.periods[-1].end_at,
            split="HOLDOUT",
        ),
    )
    calendar = load_calendar(source.instrument, plan.decision_session, plan.periods[-1].end_session)
    protocol = SimpleNamespace(
        grid=grid,
        index_adjustment=plan.adjustment,
        index_feed=plan.feed,
        intraday_feed=None,
        intraday_policy=None,
        analysis_config_hash=None,
        guidance_policy_hash=None,
        baseline_holding_sessions=5,
        momentum_sessions=3,
        mode="FORWARD" if archived else "FROZEN",
    )
    reports = {("1d", plan.decision_session, brief.brief_digest): (brief, plan.issued_at)}
    if archived:
        witness = brief.model_copy(
            update={
                "as_of": deadline,
                "market_asof": period.end_session,
                "input_snapshot_id": store.save(source),
                "last_bar_id": bar.bar_id,
                "brief_digest": "1" * 64,
                "index_guidance": None,
            }
        )
        reports["1d", period.end_session, witness.brief_digest] = witness, deadline
    _, (indexed,), books = _register_plans(
        grid,
        reports,
        None if archived else source,
        calendar.sessions,
        protocol,
        data_cutoff=deadline,
        snapshot_store=store,
    )
    if shortened:
        assert indexed["geometry_status"] == "MISSING_SESSION_BAR"
        if not archived:
            assert indexed["observation"].reason == "MISSING_SESSION_BAR"
        assert not books["HOLDOUT"]["GEOMETRY"] and not books["HOLDOUT"]["FULL"]
    else:
        (signal,) = books["HOLDOUT"]["GEOMETRY"]
        assert signal.available_at == deadline and signal.evidence_id == bar.bar_id
        if not archived:
            assert books["HOLDOUT"]["FULL"]
