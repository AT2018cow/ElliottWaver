"""An independently proved C alternative owns its rail even when not a root count."""

import pytest
from pydantic import ValidationError

from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.templates import ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.wave import RelativeDegree, ScoreBreakdown, WaveLabel, WaveScenario


def _independent_proofs(timeframe):
    base = demo_bundle("SPX", timeframe=timeframe)
    prices = [90 + (-1) ** i * 0.11 for i in range(90)] + [84, 76, 65, 52, 50]
    origin = len(prices) - 1
    five = (0.29, 0.12, 0.75, 0.49, 1)
    zigzag = (
        *(0.55 * n for n in five),
        *(0.55 - 0.2 * n for n in (0.55, 0.31, 1)),
        *(0.35 + 0.65 * n for n in five),
    )
    for target, steps in ((125, five), *((n, zigzag) for n in (100, 150, 128, 166, 145, 182.1))):
        start = prices[-1]
        prices.extend(round(start + (target - start) * step, 2) for step in steps)
    terminal = len(prices) - 1
    prices.extend((177, 173, 168, 161, 156, 149, 144, 140, 132, 125, 122))
    bars = tuple(
        row.model_copy(update=dict(open=p, high=p, low=p, close=p, observed_at=row.end_at))
        for row, p in zip(base.bars[: len(prices)], prices, strict=True)
    )
    bundle = base.model_copy(
        update=dict(
            bars=bars,
            raw_bars=bars,
            as_of=bars[-1].end_at,
            expected_bar_starts=tuple(row.start_at for row in bars) if timeframe == "15m" else (),
            provenance=base.provenance.model_copy(update={"basis_date": bars[-1].session_date}),
        )
    )
    atr = calculate(bars).atr
    zigzags = tuple(
        extract(bars, atr, scale, prefix_availability=True) for scale in (0.08, 0.8, 3.5, 7)
    )
    pivots = {point.index: point for zz in zigzags for point in zz.confirmed}
    scope = dict(
        as_of=bundle.as_of,
        depth=2,
        coordinate_id=bundle.provenance.price_coordinate_id,
        raw_bars=bars,
        classical=True,
        timeframe=timeframe,
    )
    parent = match_interval(
        pivots[origin],
        pivots[terminal],
        ("ZIGZAG_ABC",),
        bars,
        zigzags,
        required_layers=2,
        budget=SearchBudget(1000),
        **scope,
    )
    assert parent.status == "VERIFIED"
    root = parent.structure.nodes[0]
    assert [point.pivot.price for point in root.points] == [50, 125, 100, 182.1]
    child = match_interval(
        root.points[2].pivot,
        root.points[3].pivot,
        ("DIAGONAL",),
        bars,
        zigzags,
        parent_path=(ParentSlot("ZIGZAG_ABC", 3),),
        required_layers=1,
        budget=SearchBudget(2000),
        **scope,
    )
    assert child.status == "VERIFIED" and child.structure.nodes[0].is_proved_ending_diagonal
    return bundle, parent.structure, child.structure


@pytest.mark.parametrize("timeframe", ("1d", "15m"))
def test_proof_owned_nested_channel_stays_on_the_tree_with_the_wedge(timeframe):
    bundle, parent, ending = _independent_proofs(timeframe)
    root, *rest = parent.nodes
    # The general interval matcher selected another valid reading of C.
    # Compare it to the independently proved C alternative without changing the root endpoints.
    old_link = root.child_links[-1]
    assert old_link.wave_label == "C"
    assert next(node for node in rest if node.node_id == old_link.child_node_id).pattern_type == (
        "IMPULSE"
    )
    parent_id = "controlled-count-with-verified-ending-alternative"
    link = old_link.model_copy(
        update={
            "child_node_id": ending.root_id,
            "relative_degree": RelativeDegree(known_at=proof_witness_at(nodes=ending.nodes)),
        }
    )
    alternative = root.model_copy(
        update={"node_id": parent_id, "child_links": (*root.child_links[:-1], link)}
    )
    tree = parent.model_copy(
        update={
            "root_id": parent_id,
            "nodes": (
                alternative,
                *(node for node in rest if node.node_id != old_link.child_node_id),
                *ending.nodes,
            ),
        }
    )
    scenario = WaveScenario(
        scenario_id="controlled-alternative",
        name="zigzag",
        pattern_type="ZIGZAG_ABC",
        pattern_direction="UP",
        next_leg_bias="UNKNOWN",
        stage="COMPLETE",
        completed_waves=tuple(
            WaveLabel(label=label, pivot=p.pivot)
            for label, p in zip("0ABC", root.points, strict=True)
        ),
        developing_tip=root.points[-1].pivot,
        rules=(),
        score=ScoreBreakdown(quality_score=0, fit_score=0, coverage=0, evidence=()),
        structure=tree,
    )
    evidence = build_classical_guidance(scenario, bundle, as_of=bundle.as_of)
    (rail,) = (
        rail
        for rail in evidence.channels
        if rail.role == "ENDING_DIAGONAL" and rail.axis == "LINEAR"
    )
    assert rail.parent_node_id == tree.root_id and rail.child_node_id == ending.root_id
    assert rail.parent_relation_key is None
    events = [event for event in evidence.channel_events if event.channel_id == rail.channel_id]
    assert [event.kind for event in events] == [
        "CLOSE_OUTSIDE",
        "REENTRY_CLOSE",
        "REENTRY_CONFIRMED",
    ]
    assert [event.rail_price for event in events] == pytest.approx(
        [182, 182 + 16 / 26, 182 + 32 / 26]
    )
    saved = scenario.model_copy(update={"classical_guidance": evidence}).model_dump(mode="json")
    assert WaveScenario.model_validate(saved).classical_guidance == evidence
    ordinary = scenario.model_copy(update={"structure": parent})
    assert not build_classical_guidance(ordinary, bundle, as_of=bundle.as_of).channel_events
    saved["structure"] = parent.model_dump(mode="json")
    with pytest.raises(ValidationError, match="own verified parent tree"):
        WaveScenario.model_validate(saved)
    assert not build_classical_guidance(
        scenario, bundle, as_of=bundle.as_of, disabled=("G09",)
    ).channel_events
    linear = build_classical_guidance(scenario, bundle, as_of=bundle.as_of, disabled=("G08",))
    assert linear.channels == (rail,)
    assert linear.channel_events == tuple(events)
