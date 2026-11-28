"""Hold the OHLC and observed pivots fixed, then change only the parent role."""

import pytest
from test_classical_motive_boundaries import _source
from test_classical_triangle_boundaries import _path, _tape
from test_compound_capacity import _component

from elliottwaver.engine.hierarchical import build_structure, match_interval
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules
from elliottwaver.engine.templates import (
    WXY,
    ParentSlot,
    allowed_child_templates_classical,
    triangle_placement,
)
from elliottwaver.schemas.wave import WaveStructure


def _match(bundle, req, scales, left, right, path, allowed=("TRIANGLE",)):
    budget = SearchBudget(2200)
    result = match_interval(
        left,
        right,
        allowed,
        bundle.bars,
        scales,
        as_of=req.as_of,
        depth=2,
        budget=budget,
        classical=True,
        raw_bars=bundle.raw_bars,
        coordinate_id=bundle.provenance.price_coordinate_id,
        parent_path=path,
    )
    assert not budget.truncated
    return result


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(
    ("slot", "expected"),
    [
        (ParentSlot("IMPULSE", 4), "VERIFIED"),
        (ParentSlot("ZIGZAG_ABC", 2), "VERIFIED"),
        (ParentSlot("FLAT", 2), "VERIFIED"),
        (ParentSlot("WXY", 2, "DOUBLE_ZIGZAG"), "VERIFIED"),
        (ParentSlot("WXY", 2, "DOUBLE_THREE"), "VERIFIED"),
        (ParentSlot("WXYXZ", 4, "TRIPLE_ZIGZAG"), "VERIFIED"),
        (ParentSlot("WXYXZ", 4, "TRIPLE_THREE"), "VERIFIED"),
        (ParentSlot("WXY", 3, "DOUBLE_THREE"), "VERIFIED"),
        (ParentSlot("WXY", 2, "DOUBLE_ZIGZAG", "Y_DEVELOPING"), "PENDING"),
        (ParentSlot("WXYXZ", 4, "TRIPLE_ZIGZAG", "Z_DEVELOPING"), "PENDING"),
        (ParentSlot("IMPULSE", 2), "REJECTED"),
        (ParentSlot("ZIGZAG_ABC", 1), "REJECTED"),
        (ParentSlot("FLAT", 1), "REJECTED"),
        (ParentSlot("WXYXZ", 2, "TRIPLE_ZIGZAG"), "REJECTED"),
        (ParentSlot("WXYXZ", 2, "TRIPLE_ZIGZAG", "Z_DEVELOPING"), "REJECTED"),
        (ParentSlot("WXYXZ", 2, "TRIPLE_THREE", "Z_DEVELOPING"), "REJECTED"),
        (ParentSlot("WXY", 1, "DOUBLE_THREE", "Y_DEVELOPING"), "REJECTED"),
    ],
)
def test_same_raw_triangle_can_prove_only_permitted_ordinary_parent_slots(
    direction, slot, expected
):
    source, req, ends = _tape((100, 130, 110, 126, 114, 123), direction)
    bundle, req, scales, points = _path(source, req, ends)
    match = _match(bundle, req, scales, points[0], points[-1], (slot,))
    assert match.status == expected
    if expected == "VERIFIED":
        assert "TRIANGLE" in allowed_child_templates_classical(slot)
        assert tuple(p.index for p in match.points) == ends
        assert match.verified_layers >= 2
    elif expected == "REJECTED":
        assert "TRIANGLE_PARENT_POSITION" in match.failed_rule_ids
    else:
        assert match.reason_code == "TRIANGLE_PLACEMENT_OR_SUBDIVISION_UNVERIFIED"


@pytest.mark.parametrize("direction", (1, -1))
def test_expanding_triangle_can_be_final_connection_but_not_horizontal_action(direction):
    source, req, ends = _tape((100, 120, 90, 128, 84, 132), direction)
    bundle, req, scales, points = _path(source, req, ends)
    connection = _match(
        bundle, req, scales, points[0], points[-1], (ParentSlot("WXY", 2, "DOUBLE_THREE"),)
    )
    assert connection.status == "VERIFIED" and connection.variant == "EXPANDING_TRIANGLE"
    action_slot = (ParentSlot("WXY", 3, "DOUBLE_THREE"),)
    assert triangle_placement(action_slot, "EXPANDING_TRIANGLE") is False
    component = _match(bundle, req, scales, points[0], points[-1], action_slot)
    # A different partition of the same endpoints may still be contractive.
    # The discovered expanding partition cannot certify this action slot.
    assert component.status != "VERIFIED" or component.variant != "EXPANDING_TRIANGLE"


def test_same_price_connection_keeps_a_distinct_double_or_triple_owner():
    source, req, ends = _tape((100, 130, 110, 126, 114, 123), 1)
    bundle, req, scales, points = _path(source, req, ends)
    double, triple = (
        _match(bundle, req, scales, points[0], points[-1], (slot,))
        for slot in (ParentSlot("WXY", 2, "DOUBLE_ZIGZAG"), ParentSlot("WXYXZ", 4, "TRIPLE_ZIGZAG"))
    )
    assert double.status == triple.status == "VERIFIED"
    assert double.points == triple.points and double.variant == triple.variant
    assert double.structure.root_id != triple.structure.root_id
    assert WaveStructure.model_validate_json(double.structure.model_dump_json()) == double.structure
    assert WaveStructure.model_validate_json(triple.structure.model_dump_json()) == triple.structure


@pytest.mark.parametrize("direction", (1, -1))
def test_wave_two_can_prove_a_horizontal_combination_ending_in_a_triangle(direction):
    prices, marks = [185.0], [0]
    for price, shape in ((145, "Z"), (173, "Z"), (124, "T")):
        _component(prices, price, shape)
        marks.append(len(prices) - 1)
    prices.append(132)
    if direction == 1:
        prices = [round(400 - price, 2) for price in prices]
    source, req, _, indices = _source(prices, direction)
    ends = tuple(indices[index] for index in marks)
    bundle, req, scales, anchors = _path(source, req, ends)
    slot = (ParentSlot("IMPULSE", 2),)
    rules = dict(
        candidate_rules(
            WXY,
            anchors,
            bundle.bars,
            direction,
            "COMPLETE",
            bundle.instrument.tick_size,
            True,
            classical=True,
            evidence_bars=bundle.raw_bars,
            parent_path=slot,
        )
    )["DOUBLE_THREE"]
    assert not any(rule.status == "FAIL" for rule in rules)
    candidate = Candidate(
        WXY, anchors, anchors[-1], direction, "COMPLETE", rules, (0.035,), "DOUBLE_THREE"
    )
    work = SearchBudget(3400)
    tree = build_structure(
        candidate,
        bundle.bars,
        scales,
        as_of=req.as_of,
        coordinate_id=bundle.provenance.price_coordinate_id,
        depth=1,
        budget=work,
        classical=True,
        variant="DOUBLE_THREE",
        raw_bars=bundle.raw_bars,
        parent_path=slot,
    )
    assert tree.status == "VERIFIED" and not work.truncated
    saved = WaveStructure.model_validate_json(tree.model_dump_json())
    root = saved.nodes[0]
    nodes = {n.node_id: n for n in saved.nodes}
    assert tuple(nodes[leg.child_node_id].pattern_type for leg in root.child_links) == (
        "ZIGZAG_ABC",
        "ZIGZAG_ABC",
        "TRIANGLE",
    )
    inner = nodes[root.child_links[-1].child_node_id]
    assert inner.status == "VERIFIED" and len(inner.child_links) == 5
    assert (inner.points[0], inner.points[-1]) == root.points[-2:]

    standalone_wave_two = _match(bundle, req, scales, anchors[-2], anchors[-1], slot)
    assert standalone_wave_two.status == "REJECTED"
    assert "TRIANGLE_PARENT_POSITION" in standalone_wave_two.failed_rule_ids
