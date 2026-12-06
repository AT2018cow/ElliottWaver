"""Verify the frozen levels, not their prose, determine outlook settlement."""

import json
from datetime import date, timedelta

import pyarrow.parquet as pq
import pytest
from conftest import make_bar, make_pivots

from elliottwaver.brief import build_brief, compare_decisions
from elliottwaver.config import Settings
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import as_weekly
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.engine.matcher import Candidate
from elliottwaver.engine.projector import Projection, gate_projection, project
from elliottwaver.engine.templates import FLAT, TRIANGLE, WXY
from elliottwaver.evaluation.decisions import _event_rows, evaluate_protocol
from elliottwaver.evaluation.events import EVENT_SPECS
from elliottwaver.evaluation.features import CLASSICAL_FEATURE_VERSION
from elliottwaver.evaluation.outcomes import (
    OutcomeWindow,
    evaluate_outlook_event,
    intraday_outlook_window,
    outlook_window,
)
from elliottwaver.outlook import build_outlook
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.outlook import OutlookCase, OutlookCondition, OutlookPeriod
from elliottwaver.schemas.wave import LevelCondition, PriceZone
from elliottwaver.settlement import SettlementStore
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

_EVENT = EVENT_SPECS["ADVANCE_FIRST_5D_V1"]


def _case(conditions=None, *, audit=True):
    if conditions is None:
        conditions = (
            ("CURRENT_EVIDENCE", "CONFIRMATION", "HIGH", ">=", 142),
            ("ADVANCE", "CONFIRMATION", "HIGH", ">", 150),
            ("STAGE_EXIT", "STAGE_EXIT", "LOW", "<=", 127),
            ("INVALIDATION", "INVALIDATION", "LOW", "<", 124),
        )
    return OutlookCase(
        scenario_id="fixture",
        structure_key="fixture",
        slot="PRIMARY",
        condition_audit_version="typed-v1" if audit else None,
        conditions=tuple(
            OutlookCondition(
                role=role,
                source_index=i,
                condition=LevelCondition(
                    kind=kind,
                    side=side,
                    op=op,
                    price=price,
                    active_from=make_bar(0, 140).start_at,
                    reason="四类条件使用完全相同的描述",
                    coordinate_id="fixture",
                ),
            )
            for i, (role, kind, side, op, price) in enumerate(conditions)
        ),
    )


def _window(bars, *, missing=()):
    return OutcomeWindow(
        tuple(bar.session_date for bar in bars),
        tuple(None if i in missing else bar for i, bar in enumerate(bars)),
        bars[-1].session_date,
        period_starts=tuple(bar.start_at for bar in bars),
        period_ends=tuple(bar.end_at for bar in bars),
        source_bar_ids=tuple(f"raw-{i}" if i not in missing else None for i in range(len(bars))),
        incomplete_indices=frozenset(missing),
    )


def test_each_role_has_its_own_frozen_level_and_first_touch():
    bars = (
        make_bar(0, 140, high=143, low=139),
        make_bar(1, 153, high=154, low=139),
        make_bar(2, 130, high=139, low=125),
        make_bar(3, 122, high=130, low=121),
        make_bar(4, 123),
    )
    case = _case()
    outcome = evaluate_outlook_event(_EVENT, case, _window(bars))
    assert outcome.status == "CONFIRMED_FIRST"
    assert outcome.bar_id == "raw-1"
    audit = outcome.condition_audit
    assert audit.decision_bar_conditions == (case.conditions[1],)
    assert tuple(item.frozen for item in audit.first_touches) == case.conditions
    assert [item.status for item in audit.first_touches] == ["TRIGGERED"] * 4
    assert [item.bar_id for item in audit.first_touches] == ["raw-0", "raw-1", "raw-2", "raw-3"]
    assert [item.observed_price for item in audit.first_touches] == [143, 154, 125, 121]


@pytest.mark.parametrize("hi", [150, 155])
def test_both_negative_roles_on_same_bar_remain_ambiguous(hi):
    case = _case()
    bars = (make_bar(0, 140, high=hi, low=119),)
    result = evaluate_outlook_event(_EVENT, case, _window(bars))
    assert result.status == "AMBIGUOUS_SAME_BAR"
    expected = (
        ("ADVANCE", "STAGE_EXIT", "INVALIDATION") if hi > 150 else ("STAGE_EXIT", "INVALIDATION")
    )
    assert {item.role for item in result.condition_audit.decision_bar_conditions} == set(expected)
    assert all(
        item.condition.coordinate_id == "fixture"
        for item in result.condition_audit.decision_bar_conditions
    )
    legacy = evaluate_outlook_event(_EVENT, _case(audit=False), _window(bars))
    assert legacy.status == ("AMBIGUOUS_SAME_BAR" if hi > 150 else "INVALIDATED_FIRST")
    assert legacy.condition_audit is None


def test_evidence_after_unknown_range_or_missing_prefix_cannot_settle_role():
    close_only = make_bar(0, 140).model_copy(update={"range_source": "CLOSE_ONLY"})
    following = make_bar(1, 152)
    for missing in ((), (0,)):
        outcome = evaluate_outlook_event(
            _EVENT, _case(), _window((close_only, following), missing=missing)
        )
        assert outcome.status == "INCOMPLETE_DATA"
        assert outcome.condition_audit.decision_bar_conditions == ()
        assert all(
            item.bar_id is None and item.status == "INCOMPLETE_DATA"
            for item in outcome.condition_audit.first_touches
        )


def test_active_from_is_checked_and_completed_window_can_report_no_touch():
    bars = tuple(make_bar(i, 140 if i else 155) for i in range(5))
    case = _case()
    first, *others = case.conditions
    first = first.model_copy(
        update={"condition": first.condition.model_copy(update={"active_from": bars[1].start_at})}
    )
    last = others[-1]
    others[-1] = last.model_copy(
        update={
            "condition": last.condition.model_copy(
                update={"active_from": bars[-1].end_at + timedelta(hours=1)}
            )
        }
    )
    outcome = evaluate_outlook_event(
        _EVENT, case.model_copy(update={"conditions": (first, *others)}), _window(bars)
    )
    observations = outcome.condition_audit.first_touches
    assert observations[0].status == "NOT_TOUCHED"
    assert observations[0].observable_at == bars[-1].usable_at
    assert observations[-1].status == "NOT_ACTIVE"
    assert outcome.status == "CONFIRMED_FIRST"


@pytest.mark.parametrize(
    ("template", "prices", "stage", "variant", "expected_roles"),
    [
        (FLAT, (150, 140, 152, 148), "C_DEVELOPING", None, ()),
        (TRIANGLE, (140, 120, 135, 125), "C_DEVELOPING", None, ("STAGE_EXIT",)),
        (WXY, (100, 120, 110, 130), "Y_DEVELOPING", "DOUBLE_THREE", ()),
        (WXY, (100, 120, 110, 130), "COMPLETE", "DOUBLE_THREE", ("STAGE_EXIT",)),
    ],
)
def test_projection_does_not_use_language_to_drop_wrong_gates(
    template, prices, stage, variant, expected_roles
):
    bars, pivots = make_pivots(prices)
    direction = -1 if template is FLAT else 1
    candidate = Candidate(template, pivots[:-1], pivots[-1], direction, stage, (), (1.4,))
    as_of = bars[-1].end_at
    conditions, zones, path = project(candidate, bars, 1.0, "fixture", as_of, 0.01)
    assert conditions
    for prose in ("没有原始子字符串", "双锯齿 平台C 三角形 W终点 X端点"):
        renamed = tuple(condition.model_copy(update={"reason": prose}) for condition in conditions)
        projection = gate_projection(
            candidate, bars, "fixture", as_of, 0.01, (renamed, zones, path), variant=variant
        )
        assert tuple(item.role for item in projection.conditions) == expected_roles


@pytest.fixture(scope="module")
def issued_path():
    base = demo_bundle("SPX")
    prefix = [107.0] * 105 + [108, 100, 120, 110, 150, 144, 147, 140, 147, 144, 152, 148]
    prices = prefix + [98, 103, 104, 105, 106, 107]
    rows = tuple(
        bar.model_copy(
            update=dict(
                open=p, high=p, low=p, close=p, amount=bar.volume * p, observed_at=bar.end_at
            )
        )
        for bar, p in zip(base.bars[: len(prices)], prices, strict=True)
    )

    def source(bars):
        return base.model_copy(
            update=dict(
                bars=bars,
                raw_bars=bars,
                as_of=bars[-1].usable_at,
                provenance=base.provenance.model_copy(update={"basis_date": bars[-1].session_date}),
            )
        )

    settings = {
        "analysis": {
            "engine_profile": "classical_v1",
            "scales": (0.2, 2.0),
            "top_k": 20,
            "min_anchor_bars": 6,
        },
        "search": {"max_subwave_depth": 1, "max_expansions": 30000},
        "scoring": {"min_quality": 0, "min_coverage": 0},
        "index_guidance": {"enabled": False},
    }
    issued_bar = rows[len(prefix) - 1]
    run = build_brief(
        AnalysisRequest(symbol="SPX", as_of=issued_bar.usable_at, mode="FROZEN_DATA_REPLAY"),
        source(rows[: len(prefix)]),
        Settings(**settings),
        include_weekly=False,
        check_windows=False,
    )
    return source, rows, run, settings, len(prefix)


def test_real_candidate_archive_replay_and_settlement_keep_frozen_levels(issued_path, tmp_path):
    source, rows, run, settings, split = issued_path
    bar = rows[split]
    brief = run.brief
    outlook = brief.outlook
    primary = outlook.cases[0]
    assert primary.condition_audit_version == "typed-v1"
    assert [
        (item.role, item.condition.op, item.condition.price) for item in primary.conditions
    ] == [
        ("INVALIDATION", "<=", 100.0),
        ("STAGE_EXIT", "<", 110.0),
    ]
    report = publish_brief(run, tmp_path / "reports", formats=("md", "html"), renderer="svg")
    assert read_brief_report(report)[0].outlook.cases[0] == primary
    for file in ("report.md", "index.html"):
        written = (report / file).read_text()
        assert "结束当前阶段" in written or "重新数浪" in written
        assert "失效" in written

    event_id = "OUTLOOK_TARGET_FIRST_5D_V1"
    store = SettlementStore(tmp_path / "cache")
    store.register_brief(brief, report)
    small = source(rows[: split + 1])
    store.settle_brief(brief, report, small)
    store.settle_brief(brief, report, source(rows))

    def revisions():
        return store.revisions(brief.brief_digest, event_id, primary.scenario_id)

    initial, mature = revisions()
    assert initial["outcome"] == mature["outcome"] == "AMBIGUOUS_SAME_BAR"
    assert initial["bar_id"] == mature["bar_id"] == bar.bar_id
    audit = mature["condition_audit"]
    assert audit["decision_bar_conditions"] == [
        item.model_dump(mode="json") for item in primary.conditions
    ]
    source_by_date = {item.session_date: item for item in rows[split:]}
    assert audit["available_bar_ids"] == [
        source_by_date[period.end_session].bar_id for period in outlook.periods
    ]
    assert {item["bar_id"] for item in audit["first_touches"]} == {bar.bar_id}
    store.settle_brief(brief, report, small)
    assert revisions() == [initial, mature]

    snapshot = SnapshotStore(tmp_path / "cache").save(source(rows))
    protocol_path = tmp_path / "protocol.json"
    protocol_path.write_text(
        json.dumps(
            {
                "protocol_version": "1",
                "protocol_id": "typed-outlook-frozen",
                "feature_version": CLASSICAL_FEATURE_VERSION,
                "cache_root": str(tmp_path / "cache"),
                "samples": [
                    {
                        "symbol": "SPX",
                        "asset_type": "INDEX",
                        "source_timeframe": "1d",
                        "snapshot_id": snapshot,
                    }
                ],
                "grid": {
                    "start": brief.market_asof.isoformat(),
                    "end": brief.market_asof.isoformat(),
                    "cadence": "EVERY_SESSION",
                },
                "settings": settings,
                "events": [event_id],
            }
        )
    )
    output = tmp_path / "evaluation"
    evaluate_protocol(protocol_path, output)
    events = pq.read_table(output / "events.parquet").to_pylist()
    research = next(item for item in events if item["slot"] == "PRIMARY")
    assert research["status"] == mature["outcome"]
    assert research["trigger_bar_id"] == mature["bar_id"]
    assert research["condition_audit"] == audit


def test_daily_receipt_is_independent_of_the_snapshot_bar_cutoff(issued_path):
    source, rows, run, _, split = issued_path
    brief = run.brief
    later_at = rows[split + 1].usable_at
    received_at = later_at + timedelta(seconds=10)
    late = rows[split].model_copy(update={"observed_at": received_at})
    selected = source((*rows[:split], late, rows[split + 1]))
    assert selected.as_of == later_at
    outlook = brief.outlook
    spec = EVENT_SPECS["OUTLOOK_TARGET_FIRST_5D_V1"]
    for cutoff, expected in ((later_at, "INCOMPLETE_DATA"), (received_at, "AMBIGUOUS_SAME_BAR")):
        window = outlook_window(
            selected,
            brief.market_asof,
            outlook.periods,
            spec.horizon,
            outcome_as_of=cutoff,
            audit_conditions=True,
            require_actual_receipt=True,
        )
        result = evaluate_outlook_event(spec, outlook.cases[0], window)
        assert result.status == expected
        if cutoff == received_at:
            assert {item.observable_at for item in result.condition_audit.first_touches} == {
                received_at
            }
            assert result.bar_id == late.bar_id
        else:
            assert {item.status for item in result.condition_audit.first_touches} == {expected}


@pytest.mark.parametrize("late_side", ("raw_bars", "bars"))
def test_live_daily_history_only_replays_the_prepared_receipt_prefix(issued_path, late_side):
    source, rows, run, settings, split = issued_path
    hit = rows[split]
    following = rows[split + 1].model_copy(update=dict(open=99, high=99, low=99, close=99))
    market_cutoff = following.usable_at
    release = market_cutoff + timedelta(seconds=10)
    latest = source((*rows[: split + 1], following))
    delayed = hit.model_copy(update={"observed_at": release})
    latest = latest.model_copy(update={late_side: (*rows[:split], delayed, following)})
    previous = run.brief.model_copy(update={"mode": "LIVE", "evidence_as_of": run.brief.as_of})
    for receipt in (market_cutoff, release):
        current = build_brief(
            AnalysisRequest(
                symbol="SPX",
                mode="LIVE",
                as_of=market_cutoff,
                evidence_as_of=receipt,
                allow_gaps=True,
            ),
            latest,
            Settings(**settings),
            include_weekly=False,
            check_windows=False,
            outlook_issued_at=receipt,
        )
        assert (hit.bar_id in {b.bar_id for b in current.prepared.raw_bars}) == (receipt == release)
        comparison = compare_decisions(
            previous,
            current.brief,
            previous_source=run.source,
            current_source=latest,
            previous_visible_at=previous.as_of,
        )
        (event,) = tuple(row for row in comparison.events if row.get("kind") == "INVALIDATION")
        if receipt == market_cutoff:
            assert comparison.change != "HARD_INVALIDATED"
            assert (event["status"], event["bar_id"]) == ("OBSERVED_AFTER_GAP", following.bar_id)
        else:
            assert comparison.change == "HARD_INVALIDATED"
            assert (event["status"], event["bar_id"]) == ("TRIGGERED", hit.bar_id)


@pytest.mark.parametrize(
    ("variant", "status"),
    (
        ("preopen", "CONFIRMED_FIRST"),
        ("after_open", "INCOMPLETE_DATA"),
        ("raw_close", "INCOMPLETE_DATA"),
        ("analysis_close", "INCOMPLETE_DATA"),
    ),
)
def test_typed_daily_wicks_use_the_full_exchange_slot_and_both_sources(variant, status):
    base = demo_bundle("SPX")
    decision, day = date(2024, 11, 27), date(2024, 11, 29)
    session = load_calendar(base.instrument, decision, day).session(day)
    opened, closed, available_at = bar_window(session, "US")
    received = available_at + timedelta(seconds=17)
    wick = base.bars[0].model_copy(
        update=dict(
            start_at=opened,
            end_at=closed,
            session_date=day,
            available_at=available_at,
            observed_at=received,
            high=154,
            open=140,
            low=139,
            close=140,
        )
    )
    close = wick.model_copy(update={"range_source": "CLOSE_ONLY", "high": 140, "low": 140})
    raw = close if variant == "raw_close" else wick
    analysis = close if variant == "analysis_close" else wick
    bundle = MarketDataBundle(
        instrument=base.instrument,
        bars=(analysis,),
        raw_bars=(raw,),
        sessions=(decision, day),
        as_of=available_at,
        provenance=base.provenance.model_copy(update={"basis_date": day}),
    )
    assert session.close_at - session.open_at == timedelta(hours=3, minutes=30)
    period = OutlookPeriod(
        start_at=session.open_at, end_at=session.close_at, end_session=day, sessions=(day,)
    )
    active = session.open_at + timedelta(minutes=1 if variant == "after_open" else -45)
    opening_case = _case()
    case = opening_case.model_copy(
        update={
            "conditions": tuple(
                item.model_copy(
                    update={"condition": item.condition.model_copy(update={"active_from": active})}
                )
                for item in opening_case.conditions
            )
        }
    )
    window = outlook_window(
        bundle,
        decision,
        (period,),
        1,
        audit_conditions=True,
        require_actual_receipt=True,
        outcome_as_of=received,
    )
    outcome = evaluate_outlook_event(_EVENT, case, window)
    assert outcome.status == status
    assert outcome.condition_audit.available_bar_ids == (raw.bar_id,)
    if status == "CONFIRMED_FIRST":
        assert (outcome.bar_id, outcome.start_at, outcome.end_at) == (raw.bar_id, opened, closed)
        touch = outcome.condition_audit.first_touches[1]
        assert (touch.observed_price, touch.observable_at) == (154, received)
    if variant.endswith("_close"):
        assert outcome.condition_audit.first_touches[1].observed_price is None
        target = case.model_copy(
            update={
                "conditions": tuple(
                    item.model_copy(
                        update={"condition": item.condition.model_copy(update={"side": "CLOSE"})}
                    )
                    for item in case.conditions
                ),
                "target_mode": "ACTIVE",
                "target_direction": "UP",
                "target": PriceZone(
                    low=150,
                    high=150,
                    label="fixture",
                    methods=("fixture",),
                    independent_method_count=1,
                ),
            }
        )
        assert (
            evaluate_outlook_event(EVENT_SPECS["OUTLOOK_TARGET_FIRST_5D_V1"], target, window).status
            == "INCOMPLETE_DATA"
        )


def test_thrust_expiry_counts_the_slot_skipped_by_late_issuance(issued_path):
    _, _, run, _, _ = issued_path
    card = run.brief.cards[0]
    reference = run.result.latest_price + 5
    stop = LevelCondition(
        kind="STAGE_EXIT",
        side="LOW",
        op="<",
        price=reference - 10,
        active_from=run.result.as_of,
        reason="E",
        coordinate_id=run.result.price_coordinate_id,
    )
    projection = Projection(
        conditions=(OutlookCondition(role="STAGE_EXIT", condition=stop, source_index=0),),
        zones=(
            PriceZone(
                low=reference,
                high=reference,
                label="thrust",
                methods=("fixture",),
                independent_method_count=1,
            ),
        ),
        path=(),
        active_wave=None,
        current_leg_direction="UP",
        advance_direction="UP",
        max_event_bars=5,
    )
    projections = {card.scenario_id: projection}
    initial = build_outlook((card,), run.result, run.prepared, projections)
    first_open = initial.periods[0].start_at
    exact = build_outlook((card,), run.result, run.prepared, projections, issued_at=first_open)
    late = build_outlook(
        (card,),
        run.result,
        run.prepared,
        projections,
        issued_at=first_open + timedelta(microseconds=1),
    )
    assert exact.periods == initial.periods
    assert (
        late.periods[:4] == exact.periods[1:] and late.periods[-1].end_at > exact.periods[-1].end_at
    )
    event_id = "OUTLOOK_TARGET_FIRST_5D_V1"
    assert (
        next(event for event in exact.cases[0].events if event.event_id == event_id).state
        == "DEFINED"
    )
    event = next(event for event in late.cases[0].events if event.event_id == event_id)
    assert (event.state, event.reason) == ("UNDEFINED", "THRUST_WINDOW_SHORTER_THAN_HORIZON")


def test_typed_intraday_close_is_usable_without_a_verified_raw_wick():
    base = demo_bundle("SPX", timeframe="15m")
    source = base.bars[0]
    bar = source.model_copy(update=dict(open=153, high=154, low=151, close=153))
    raw = bar.model_copy(update=dict(high=153, low=153, range_source="CLOSE_ONLY"))
    bundle = MarketDataBundle(
        instrument=base.instrument,
        timeframe="15m",
        bars=(bar,),
        raw_bars=(raw,),
        expected_bar_starts=(bar.start_at,),
        sessions=(bar.session_date,),
        as_of=bar.end_at,
        provenance=base.provenance.model_copy(update={"basis_date": bar.session_date}),
    )
    period = OutlookPeriod(
        start_at=bar.start_at,
        end_at=bar.end_at,
        end_session=bar.session_date,
        sessions=(bar.session_date,),
    )
    window = intraday_outlook_window(bundle, bar.session_date, (period,), 1)
    spec = EVENT_SPECS["ADVANCE_FIRST_15M_5B_V1"]
    case = _case(
        (
            ("ADVANCE", "CONFIRMATION", "HIGH", ">", 152),
            ("INVALIDATION", "INVALIDATION", "CLOSE", "<", 150),
        )
    )
    assert evaluate_outlook_event(spec, case, window).status == "INCOMPLETE_DATA"
    advance, stop = case.conditions
    close = advance.model_copy(
        update={
            "condition": advance.condition.model_copy(update={"side": "CLOSE"}),
        }
    )
    both_close = case.model_copy(update={"conditions": (close, stop)})
    outcome = evaluate_outlook_event(spec, both_close, window)
    assert outcome.status == "CONFIRMED_FIRST" and outcome.bar_id == raw.bar_id

    # Missing wicks can be tolerated for a close gate, a conflicting close cannot.
    conflict = bundle.model_copy(
        update={"raw_bars": (raw.model_copy(update=dict(open=152, high=152, low=152, close=152)),)}
    )
    window = intraday_outlook_window(conflict, bar.session_date, (period,), 1)
    assert evaluate_outlook_event(spec, both_close, window).status == "INCOMPLETE_DATA"


@pytest.mark.parametrize("unverified", (False, True))
def test_typed_weekly_wicks_require_the_raw_range_of_all_frozen_sessions(unverified):
    base = demo_bundle("SPX")
    first, last = date(2024, 11, 25), date(2024, 11, 29)
    calendar = load_calendar(base.instrument, first, last)
    sessions = tuple(item for item in calendar.sessions if first <= item.date <= last)
    assert len(sessions) == 4
    bars = []
    for index, session in enumerate(sessions):
        start, end, ready = bar_window(session, "US")
        bars.append(
            base.bars[0].model_copy(
                update={
                    "start_at": start,
                    "end_at": end,
                    "available_at": ready,
                    "observed_at": ready,
                    "session_date": session.date,
                    "open": 140,
                    "close": 140,
                    "low": 139,
                    "high": 154 if index == 1 else 142,
                }
            )
        )
    raw = list(bars)
    if unverified:
        raw[1] = raw[1].model_copy(update={"high": 140, "low": 140, "range_source": "CLOSE_ONLY"})
    days = tuple(item.date for item in sessions)
    bundle = as_weekly(
        MarketDataBundle(
            instrument=base.instrument,
            bars=tuple(bars),
            raw_bars=tuple(raw),
            sessions=days,
            as_of=bars[-1].usable_at,
            provenance=base.provenance.model_copy(update={"basis_date": last}),
        )
    )
    period = OutlookPeriod(
        start_at=sessions[0].open_at,
        end_at=sessions[-1].close_at,
        end_session=last,
        sessions=days,
    )
    window = outlook_window(bundle, date(2024, 11, 22), (period,), 1, audit_conditions=True)
    outcome = evaluate_outlook_event(EVENT_SPECS["ADVANCE_FIRST_2W_V1"], _case(), window)
    assert outcome.status == ("INCOMPLETE_DATA" if unverified else "CONFIRMED_FIRST")
    assert outcome.condition_audit.available_bar_ids == (bundle.raw_bars[0].bar_id,)


def test_typed_daily_label_matures_when_last_receipt_arrives(issued_path):
    source, rows, run, _, split = issued_path
    brief = run.brief
    late_at = rows[-1].usable_at + timedelta(seconds=20)
    delayed = rows[split].model_copy(update={"observed_at": late_at})
    provider_fetch = source((*rows[:split], delayed, *rows[split + 1 :]))
    decision = {
        "decision_id": "one-frozen-window-with-simulated-receipts",
        "symbol": brief.symbol,
        "as_of": brief.as_of.isoformat(),
        "mode": "LIVE",
        "outlook": brief.outlook.model_dump(mode="json"),
    }
    event_id = "OUTLOOK_TARGET_FIRST_5D_V1"
    for cutoff in (provider_fetch.as_of, late_at):
        events = _event_rows(
            {"events": [event_id], "grid": {"outcome_as_of": cutoff.isoformat()}},
            decision,
            provider_fetch,
            run.prepared,
            (),
            brief.decision_atr,
        )
        primary = next(item for item in events if item["slot"] == "PRIMARY")
        assert primary["due_at"] == brief.outlook.periods[-1].end_at.isoformat()
        if cutoff == late_at:
            assert primary["label_available_at"] == late_at.isoformat()
            assert primary["trigger_bar_id"] == delayed.bar_id
        else:
            assert primary["label_available_at"] is None
            assert primary["status"] == "INCOMPLETE_DATA"
