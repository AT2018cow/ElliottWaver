from datetime import timedelta

import pytest

from elliottwaver.brief import _difference, build_brief, compare_decisions
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import (
    LevelCondition,
    StructureLeg,
    StructureNode,
    StructurePoint,
    WaveStructure,
)


def _run(*, advanced=True, symbol="AAPL", exchange_receipts=False):
    bundle = demo_bundle(symbol)
    if exchange_receipts:
        # Keep synthetic prices, but simulate receipts on real exchange sessions.
        first, last = bundle.sessions[0], bundle.sessions[-1]
        calendar = load_calendar(bundle.instrument, first, last)
        sessions = {row.date: row for row in calendar.sessions if first <= row.date <= last}
        bars = tuple(
            bar.model_copy(
                update={
                    "start_at": session.open_at,
                    "end_at": session.close_at,
                    "available_at": session.close_at,
                    "observed_at": session.close_at,
                }
            )
            for bar in bundle.bars
            if (session := sessions.get(bar.session_date)) is not None
        )
        bundle = bundle.model_copy(
            update={
                "bars": bars,
                "raw_bars": bars,
                "as_of": bars[-1].usable_at,
                "sessions": tuple(sessions),
                "provenance": bundle.provenance.model_copy(
                    update={"basis_date": bars[-1].session_date}
                ),
            }
        )
    decision = bundle.bars[-30]
    run = build_brief(
        AnalysisRequest(
            symbol=symbol,
            as_of=decision.usable_at,
            end=decision.session_date,
        ),
        bundle,
        Settings(analysis={"engine_profile": "hierarchical_v1"}) if advanced else Settings(),
        include_weekly=False,
        check_windows=False,
        outlook_issued_at=decision.usable_at + timedelta(seconds=1) if exchange_receipts else None,
    )
    return bundle, decision, run


def _with_condition(run, condition):
    card = run.brief.cards[0].model_copy(update={"conditions": (condition,)})
    brief = run.brief.model_copy(update={"cards": (card, *run.brief.cards[1:])})
    return brief


def test_tip_moved_is_reported_without_changing_confirmed_structure():
    bundle, _decision, run = _run()
    old = run.result.scenarios[0]
    tip = old.developing_tip.model_copy(
        update={
            "extreme_at": old.developing_tip.extreme_at + timedelta(days=1),
            "price": old.developing_tip.price + 0.1,
        }
    )
    current_result = run.result.model_copy(
        update={"scenarios": (old.model_copy(update={"developing_tip": tip}),)}
    )
    comparison = compare_decisions(
        run.brief,
        run.brief,
        previous_result=run.result,
        current_result=current_result,
        previous_source=bundle,
        current_source=bundle,
    )
    assert comparison.change == "TIP_MOVED"
    assert comparison.structure_change == "TIP_MOVED"
    assert comparison.events[0]["first_difference"] == "developing_tip"


def test_evidence_changed_is_reported_for_same_structure_key():
    bundle, _decision, run = _run()
    previous_card = run.brief.cards[0].model_copy(update={"subwave_status": "UNAVAILABLE"})
    current_card = previous_card.model_copy(update={"subwave_status": "VERIFIED"})
    previous = run.brief.model_copy(update={"cards": (previous_card,)})
    current = run.brief.model_copy(update={"cards": (current_card,)})
    comparison = compare_decisions(previous, current, previous_source=bundle, current_source=bundle)
    assert comparison.change == "EVIDENCE_CHANGED"
    assert comparison.events[0]["previous_status"] == "UNAVAILABLE"
    assert comparison.events[0]["current_status"] == "VERIFIED"


def test_history_reports_verified_depth_gain_at_the_same_subwave_status():
    bundle, _decision, run = _run()
    card = run.brief.cards[0]
    tree = WaveStructure(
        root_id="fixture",
        status="PENDING",
        requested_depth=2,
        verified_depth=0,
        nodes=(),
    )
    previous_card = card.model_copy(update={"structure": tree, "subwave_status": "UNVERIFIED"})
    current_card = previous_card.model_copy(
        update={"structure": tree.model_copy(update={"verified_depth": 1})}
    )
    previous = run.brief.model_copy(update={"cards": (previous_card,)})
    current = run.brief.model_copy(update={"cards": (current_card,)})
    comparison = compare_decisions(previous, current, previous_source=bundle, current_source=bundle)
    assert comparison.change == "EVIDENCE_CHANGED"
    assert comparison.events[0]["previous_verified_depth"] == 0
    assert comparison.events[0]["current_verified_depth"] == 1


def _classical_card(run, *, key, variant=None, child_variant=None, different_end=False):
    scenario = run.result.scenarios[0]
    pivots = tuple(item.pivot for item in scenario.completed_waves)
    assert len(pivots) >= 2
    points = tuple(
        StructurePoint(
            point_id=f"p-{i}",
            pivot=p,
            bar_id=p.extreme_bar_id,
            price_coordinate_id=run.brief.price_coordinate_id,
        )
        for i, p in enumerate(pivots)
    )
    root = StructureNode(
        node_id="root",
        pattern_type="FLAT",
        variant=variant,
        timeframe="1d",
        direction="UP",
        stage="COMPLETE",
        points=points,
        status="VERIFIED",
        child_links=(
            StructureLeg(
                wave_label="A",
                left_id=points[0].point_id,
                right_id=points[-1].point_id,
                child_node_id="a",
                status="VERIFIED",
            ),
        ),
    )
    child_points = (
        points
        if not different_end
        else (*points[:-1], points[-1].model_copy(update={"bar_id": "different-source-endpoint"}))
    )
    child = StructureNode(
        node_id="a",
        pattern_type="DIAGONAL",
        variant=child_variant,
        timeframe="1d",
        direction="UP",
        stage="COMPLETE",
        points=child_points,
        status="VERIFIED",
    )
    structure = WaveStructure(
        version="classical_structure_v1", root_id="root", nodes=(root, child), status="VERIFIED"
    )
    return run.brief.cards[0].model_copy(
        update={
            "structure": structure,
            "variant": variant,
            "count_key": "same-raw-ends",
            "structure_key": key,
        }
    )


@pytest.mark.parametrize("schema", ["1.3", "1.4"])
def test_classical_index_history_prefers_genuine_new_proof_over_an_equal_prior_alternate(schema):
    bundle, _, run = _run(symbol="SPX")
    initial = _classical_card(run, key="outer")
    proven = _classical_card(run, key="proved", child_variant="CONTRACTING_DIAGONAL")
    prior = run.brief.model_copy(
        update={
            "schema_version": schema,
            "engine_version": "dev/classical_v1",
            "cards": (initial, proven.model_copy(update={"role": "ALTERNATE"})),
        }
    )
    now = prior.model_copy(update={"cards": (proven,)})
    result = compare_decisions(prior, now, previous_source=bundle, current_source=bundle)
    assert now.rich_comparison
    assert result.change == result.structure_change == "EVIDENCE_CHANGED"
    assert result.events[0]["first_difference"] == "classical_witness"


@pytest.mark.parametrize("difference", ["subtype", "subwave_partition"])
def test_past_alternate_promotion_is_not_downgraded_to_more_evidence(difference):
    bundle, _, run = _run()
    initial = _classical_card(run, key="old", variant="REGULAR_FLAT")
    other = _classical_card(
        run,
        key="actual-alternative",
        variant="EXPANDED_FLAT" if difference == "subtype" else "REGULAR_FLAT",
        different_end=difference == "subwave_partition",
    )
    prior = run.brief.model_copy(
        update={"schema_version": "1.3", "engine_version": "dev/classical_v1", "cards": (initial,)}
    )
    now = prior.model_copy(update={"cards": (other,)})
    result = compare_decisions(prior, now, previous_source=bundle, current_source=bundle)
    assert result.change == "COUNT_CHANGED" and result.events[0]["first_difference"] == difference
    prior = prior.model_copy(
        update={"cards": (initial, other.model_copy(update={"role": "ALTERNATE"}))}
    )
    promoted = compare_decisions(prior, now, previous_source=bundle, current_source=bundle)
    assert promoted.change == "ALTERNATE_PROMOTED" and promoted.events[0]["alternate_promoted"]


def test_alternative_card_does_not_describe_distinct_proven_subdivision_as_same_count():
    _, _, run = _run()
    current = run.result.scenarios[0]
    a = _classical_card(run, key="a").structure
    b = _classical_card(run, key="b", different_end=True).structure
    first = current.model_copy(update={"structure": a})
    second = current.model_copy(update={"structure": b})
    assert _difference(first, second) == "正统端点相同，已证子浪不同"


def test_search_limited_is_reported_as_an_input_independent_change():
    bundle, _decision, run = _run()
    current = run.brief.model_copy(update={"status": "SEARCH_LIMITED"})
    comparison = compare_decisions(
        run.brief, current, previous_source=bundle, current_source=bundle
    )
    assert comparison.change == "SEARCH_LIMITED"
    assert "预算截断" in comparison.reason


def test_consecutive_classical_budget_stops_do_not_certify_a_recount():
    bundle, _, run = _run(symbol="SPX")
    a = _classical_card(run, key="old", variant="REGULAR_FLAT")
    b = _classical_card(run, key="new", variant="EXPANDED_FLAT")
    prior = run.brief.model_copy(
        update={"engine_version": "dev/classical_v1", "status": "SEARCH_LIMITED", "cards": (a,)}
    )
    latest = prior.model_copy(update={"cards": (b,)})
    comparison = compare_decisions(prior, latest, previous_source=bundle, current_source=bundle)
    assert comparison.change == "SEARCH_LIMITED"
    assert comparison.structure_change == "COUNT_CHANGED"


def test_classical_structure_key_migration_does_not_invent_new_proof():
    bundle, _, run = _run(symbol="SPX")
    old = _classical_card(run, key="old-encoding", variant="REGULAR_FLAT")
    new = old.model_copy(update={"structure_key": "new-encoding"})
    prior = run.brief.model_copy(update={"engine_version": "old/classical_v1", "cards": (old,)})
    latest = prior.model_copy(update={"engine_version": "new/classical_v1", "cards": (new,)})
    result = compare_decisions(prior, latest, previous_source=bundle, current_source=bundle)
    assert result.change == "CONFIG_CHANGED"
    assert result.structure_change == "SAME_COUNT"


def _current_at(previous, bar, **updates):
    return previous.model_copy(
        update={
            "market_asof": bar.session_date,
            "as_of": bar.usable_at,
            "last_bar_end_at": bar.end_at,
            "last_bar_id": bar.bar_id,
            "latest_price": bar.close,
            "last_bar_available_at": bar.usable_at,
            **updates,
        }
    )


def test_hard_invalidation_replays_the_condition_and_bar():
    bundle, decision, run = _run(exchange_receipts=True)
    decision_index = bundle.bars.index(decision)
    index = decision_index + 10
    future = bundle.bars[index]
    price = min(bar.low for bar in bundle.bars[decision_index + 1 : index]) - 0.01
    condition = LevelCondition(
        kind="INVALIDATION",
        side="LOW",
        op="<=",
        price=price,
        active_from=decision.usable_at,
        reason="fixture invalidation",
        coordinate_id=run.brief.price_coordinate_id,
    )
    previous = _with_condition(run, condition)
    modified = future.model_copy(
        update={"low": price - 1, "high": future.high, "close": future.close}
    )
    current_source = bundle.model_copy(
        update={
            "bars": (*bundle.bars[:index], modified, *bundle.bars[index + 1 :]),
            "raw_bars": (*bundle.raw_bars[:index], modified, *bundle.raw_bars[index + 1 :]),
        }
    )
    current = _current_at(previous, modified)
    unsupported = compare_decisions(
        previous, current, previous_source=bundle, current_source=current_source
    )
    assert not unsupported.triggered_conditions
    assert "没有可核实的发行收据" in unsupported.reason
    comparison = compare_decisions(
        previous,
        current,
        previous_result=run.result,
        current_result=run.result,
        previous_source=bundle,
        current_source=current_source,
        previous_visible_at=decision.usable_at + timedelta(seconds=1),
    )
    assert comparison.change == "HARD_INVALIDATED"
    assert comparison.triggered_conditions == (condition,)
    condition_event = next(event for event in comparison.events if event["type"] == "condition")
    assert condition_event["kind"] == "INVALIDATION"
    assert condition_event["session"] == future.session_date.isoformat()
    assert condition_event["bar_id"] == modified.bar_id


def test_history_does_not_replay_a_condition_before_activation():
    bundle, decision, run = _run(exchange_receipts=True)
    bar = bundle.bars[bundle.bars.index(decision) + 1]
    condition = LevelCondition(
        kind="INVALIDATION",
        side="LOW",
        op="<=",
        price=bar.low,
        active_from=bar.usable_at + timedelta(days=1),
        reason="later activation",
        coordinate_id=run.brief.price_coordinate_id,
    )
    previous = _with_condition(run, condition)
    current = _current_at(previous, bar)
    comparison = compare_decisions(
        previous,
        current,
        previous_source=bundle,
        current_source=bundle,
        previous_visible_at=decision.usable_at + timedelta(seconds=1),
    )
    assert comparison.change != "HARD_INVALIDATED"
    assert not comparison.triggered_conditions


def test_history_reports_a_later_touch_without_asserting_first_trigger_after_gap():
    bundle, decision, run = _run(exchange_receipts=True)
    i = bundle.bars.index(decision) + 1
    later = bundle.bars[i + 1]
    missing = bundle.model_copy(
        update={
            "bars": bundle.bars[:i] + bundle.bars[i + 1 :],
            "raw_bars": bundle.raw_bars[:i] + bundle.raw_bars[i + 1 :],
        }
    )
    condition = LevelCondition(
        kind="INVALIDATION",
        side="LOW",
        op="<=",
        price=later.low,
        active_from=decision.usable_at,
        reason="gap before observed touch",
        coordinate_id=run.brief.price_coordinate_id,
    )
    previous = _with_condition(run, condition)
    current = _current_at(previous, later)
    comparison = compare_decisions(
        previous,
        current,
        previous_source=bundle,
        current_source=missing,
        previous_visible_at=decision.usable_at + timedelta(seconds=1),
    )
    assert not comparison.triggered_conditions
    observed = next(event for event in comparison.events if event["type"] == "condition")
    assert observed["status"] == "OBSERVED_AFTER_GAP"
    assert observed["session"] == later.session_date.isoformat()


def test_split_replay_keeps_the_frozen_bar_id_and_issuance_price():
    bundle, decision, run = _run(exchange_receipts=True)
    bar = bundle.bars[bundle.bars.index(decision) + 1]
    old = bundle.model_copy(
        update={
            "provenance": bundle.provenance.model_copy(
                update={
                    "adjustment": "provider_all",
                    "price_coordinate_id": "issued",
                }
            )
        }
    )
    revised_bars = tuple(
        row.model_copy(
            update={field: getattr(row, field) / 2 for field in ("open", "high", "low", "close")}
        )
        for row in bundle.bars
    )
    revised = old.model_copy(
        update={
            "bars": revised_bars,
            "provenance": old.provenance.model_copy(update={"price_coordinate_id": "split"}),
        }
    )
    level = LevelCondition(
        kind="INVALIDATION",
        side="LOW",
        op="<=",
        price=bar.low,
        active_from=decision.usable_at,
        coordinate_id="issued",
        reason="fixture invalidation",
    )
    previous = _with_condition(run, level).model_copy(
        update={
            "adjustment": "provider_all",
            "price_coordinate_id": "issued",
        }
    )
    frozen_bar = revised_bars[bundle.bars.index(bar)]
    current = _current_at(previous, frozen_bar, price_coordinate_id="split")
    comparison = compare_decisions(
        previous,
        current,
        previous_source=old,
        current_source=revised,
        previous_visible_at=decision.usable_at + timedelta(seconds=1),
    )
    event = next(row for row in comparison.events if row["type"] == "condition")
    assert event["bar_id"] == frozen_bar.bar_id != bar.bar_id
    assert event["observed"] == 2 * frozen_bar.low == bar.low
    assert event["coordinate_id"] == "issued"
