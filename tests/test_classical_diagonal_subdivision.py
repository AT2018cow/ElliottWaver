"""Price-led assertions for the two coherent diagonal subdivision profiles."""

from collections.abc import Sequence

import pytest
from test_classical_diagonal_boundaries import _FIVE, _ZIGZAG
from test_classical_motive_boundaries import _source

from elliottwaver.engine.hierarchical import build_structure, match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules
from elliottwaver.engine.rules import SHORT_C_PROOF
from elliottwaver.engine.templates import DIAGONAL, ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.service import prepare_bundle


def _stretch(steps: Sequence[float], widths: Sequence[int]) -> tuple[float, ...]:
    return tuple(
        left + (right - left) * index / width
        for left, right, width in zip((0, *steps[:-1]), steps, widths, strict=True)
        for index in range(1, width + 1)
    )


_EXPANDED_FLAT = (
    *(0.60 * p for p in _ZIGZAG),
    *(0.60 - 0.69 * p for p in _ZIGZAG),
    *(-0.09 + 1.09 * p for p in _FIVE),
)
_INSIDE_FLAT = (
    *(0.60 * p for p in _ZIGZAG),
    *(0.60 - 0.555 * p for p in _ZIGZAG),
    *(0.045 + 0.955 * p for p in _FIVE),
)
_SHORT_ZIGZAG = (
    *(1.13 * p for p in _FIVE),
    *(1.13 - 0.72 * p for p in (0.55, 0.31, 1)),
    *(0.41 + 0.59 * p for p in _FIVE),
)
_ENDS = (100, 150, 128, 166, 145, 168)


def _tape(direction, shape, *, wide=False):
    lanes = {
        "3": _stretch(_ZIGZAG, (3,) * 5 + (2,) * 8) if wide else _ZIGZAG,
        "5": _stretch(_FIVE, (3, 2, 3, 2, 3)),
        "F": _EXPANDED_FLAT,
        "R": _INSIDE_FLAT,
        "S": _SHORT_ZIGZAG,
    }
    prices, ends = [_ENDS[0]], [0]
    for left, right, lane in zip(_ENDS[:-1], _ENDS[1:], shape, strict=True):
        steps = lanes[lane]
        assert len(steps) == (31 if wide else 13)
        prices.extend(round(left + (right - left) * p, 2) for p in steps)
        ends.append(len(prices) - 1)
    prices.append(161)
    if direction == -1:
        prices = [round(400 - p, 2) for p in prices]
    bundle, request, _, indices = _source(prices, direction)
    bundle = prepare_bundle(request, bundle)
    atr = calculate(bundle.bars).atr
    zigzags = tuple(
        extract(bundle.bars, atr, s, prefix_availability=True) for s in (0.035, 0.8, 3.5)
    )
    observed = {}
    for result in zigzags:
        for point in result.confirmed:
            observed.setdefault(point.index, point)
    return bundle, zigzags, tuple(observed[indices[i]] for i in ends)


def _interval(bundle, zigzags, left, right, pattern, layers, *, parent=()):
    budget = SearchBudget(30000)
    result = match_interval(
        left,
        right,
        (pattern,),
        bundle.bars,
        zigzags,
        depth=layers,
        required_layers=layers if layers > 1 else 0,
        as_of=bundle.as_of,
        budget=budget,
        classical=True,
        raw_bars=bundle.raw_bars,
        parent_path=parent,
    )
    assert not budget.truncated
    return result


def _fixed_partition(tape, direction, *parent_path, rejected_placement=False):
    """Inspect the designated count, without rejecting unrelated valid partitions."""
    bundle, zigzags, points = tape
    ((kind, rules),) = candidate_rules(
        DIAGONAL,
        points,
        bundle.bars,
        direction,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        parent_path=parent_path,
    )
    assert kind == "CONTRACTING_DIAGONAL"
    assert {r.rule_id for r in rules if r.status == "FAIL"} == (
        {"DIAGONAL_PARENT_ROLE"} if rejected_placement else set()
    )
    assert all(r.status == "PASS" for r in rules if r.rule_id.startswith("DIAGONAL_LENGTH"))
    budget = SearchBudget(30000)
    tree = build_structure(
        Candidate(DIAGONAL, points, points[-1], direction, "COMPLETE", rules, (0.035,), kind),
        bundle.bars,
        zigzags,
        as_of=bundle.as_of,
        coordinate_id=bundle.provenance.price_coordinate_id,
        depth=1,
        budget=budget,
        classical=True,
        variant=kind,
        parent_path=parent_path,
        raw_bars=bundle.raw_bars,
    )
    assert not budget.truncated
    return tree


def _child_types(tree):
    root, *descendants = tree.nodes
    nodes = {node.node_id: node for node in descendants}
    assert all(link.status == "VERIFIED" for link in root.child_links)
    return tuple(nodes[link.child_node_id].pattern_type for link in root.child_links)


@pytest.fixture(scope="module", params=(1, -1), ids=("up", "down"))
def ending_control(request):
    direction = request.param
    tape = _tape(direction, "33333", wide=True)
    tree = _fixed_partition(tape, direction, ParentSlot("IMPULSE", 5))
    root = tree.nodes[0]
    assert root.status == "VERIFIED" and root.diagonal_subdivision == "33333"
    assert _child_types(tree) == ("ZIGZAG_ABC",) * 5
    return direction, tape


@pytest.mark.parametrize("component", ["ZIGZAG_ABC", "FLAT"])
def test_compound_ending_requires_all_combination_ancestors_to_be_final(ending_control, component):
    direction, tape = ending_control
    direct = ParentSlot(component, 3)
    double = ParentSlot("WXY", 3, "DOUBLE_THREE")
    triple_variant = "TRIPLE_THREE" if component == "FLAT" else "TRIPLE_ZIGZAG"
    triple = ParentSlot("WXYXZ", 5, triple_variant)
    intermediate = ParentSlot(component, 2)  # A corrective B may contain a double.
    # Use the identical confirmed OHLC for each ancestor hypothesis. Neither
    # the geometry nor the actual three-wave subdivision changes with the role.
    for path in ((double,), (triple,), (triple, intermediate, double)):
        tree = _fixed_partition(tape, direction, *path, direct)
        assert tree.status == "VERIFIED"
        assert tree.nodes[0].diagonal_role == "ENDING"
        assert _child_types(tree) == ("ZIGZAG_ABC",) * 5
    for path in (
        (ParentSlot("WXY", 1, "DOUBLE_THREE"),),
        (ParentSlot("WXYXZ", 3, triple_variant),),
        (ParentSlot("WXYXZ", 5, triple_variant, "Z_DEVELOPING"),),
        (ParentSlot("WXYXZ", 1, triple_variant), intermediate, double),
    ):
        tree = _fixed_partition(tape, direction, *path, direct, rejected_placement=True)
        assert tree.status == "REJECTED"
        assert tree.nodes[0].diagonal_role is None
        assert "DIAGONAL_POSITION_INVALID" in tree.nodes[0].reasons


@pytest.mark.parametrize("leg", range(1, 6))
def test_ending_needs_a_zigzag_in_every_leg_not_just_a_proved_correction(ending_control, leg):
    direction, (control, _, anchors) = ending_control
    false_shape = "33333"[: leg - 1] + "F" + "33333"[leg:]
    tape = _tape(direction, false_shape, wide=True)
    bundle, zigzags, points = tape
    # Geometry, time coordinates and raw endpoint identity remain unchanged.
    assert tuple((p.index, p.price) for p in points) == tuple((p.index, p.price) for p in anchors)
    assert tuple(bundle.raw_bars[p.index].bar_id for p in points) == tuple(
        control.raw_bars[p.index].bar_id for p in anchors
    )
    left, right = points[leg - 1 : leg + 1]
    flat = _interval(bundle, zigzags, left, right, "FLAT", 2)
    assert flat.status == "VERIFIED" and flat.verified_layers == 2
    assert flat.structure.nodes[0].variant == "EXPANDED_FLAT"
    assert tuple(p.index for p in flat.points) == (
        left.index,
        left.index + 13,
        left.index + 26,
        right.index,
    )
    assert direction * (flat.points[2].price - left.price) * (-1 if leg % 2 == 0 else 1) < 0
    rejected = _interval(bundle, zigzags, left, right, "ZIGZAG_ABC", 2)
    assert rejected.status == "PENDING" and rejected.reason_code == "ORTHODOX_ENDPOINT_UNEXPLAINED"
    for slot in (5, 1) if leg in (2, 4) else (5,):
        root = _fixed_partition(tape, direction, ParentSlot("IMPULSE", slot)).nodes[0]
        assert root.status == "PENDING" and root.diagonal_subdivision is None
        assert tuple(link.status for link in root.child_links) == tuple(
            "PENDING" if number == leg else "VERIFIED" for number in range(1, 6)
        )


@pytest.mark.parametrize("direction", (1, -1))
def test_leg_can_use_separately_proved_zigzag_even_with_a_flat_alternative(direction):
    tape = _tape(direction, "33R33", wide=True)
    bundle, zigzags, points = tape
    left, right = points[2:4]
    flat = _interval(bundle, zigzags, left, right, "FLAT", 2)
    zigzag = _interval(bundle, zigzags, left, right, "ZIGZAG_ABC", 2)
    assert flat.status == zigzag.status == "VERIFIED"
    start, a, b, _ = flat.points
    assert 0.90 <= abs(a.price - b.price) / abs(a.price - start.price) < 1
    assert _child_types(flat.structure)[:1] == ("ZIGZAG_ABC",)
    assert _child_types(zigzag.structure)[:1] == ("IMPULSE",)
    ending = _fixed_partition(tape, direction, ParentSlot("IMPULSE", 5))
    assert ending.nodes[0].diagonal_subdivision == "33333"
    assert _child_types(ending) == ("ZIGZAG_ABC",) * 5


@pytest.mark.parametrize("direction", (1, -1))
def test_leading_reports_only_a_coherent_profile_not_a_mix_of_valid_legs(direction):
    leading = ParentSlot("IMPULSE", 1)
    expected = ("IMPULSE", "ZIGZAG_ABC", "IMPULSE", "ZIGZAG_ABC", "IMPULSE")
    # The loosely labelled 53335 has a separately provable five in leg 3.
    # Certify that alternate, not a mixture of child templates.
    for name in ("53535", "53335"):
        tape = _tape(direction, name)
        tree = _fixed_partition(tape, direction, leading)
        assert tree.nodes[0].status == "VERIFIED" and tree.nodes[0].diagonal_subdivision == "53535"
        assert _child_types(tree) == expected
    # Replace the third leg with an actual short C zigzag, for which there
    # is no valid impulse over the same endpoints. Legs 1 and 5 remain fives.
    tape = _tape(direction, "53S35")
    bundle, zigzags, points = tape
    third = _interval(bundle, zigzags, *points[2:4], "ZIGZAG_ABC", 2)
    assert third.status == "VERIFIED" and third.verified_layers == 2
    assert any(r.rule_id == SHORT_C_PROOF and r.status == "PASS" for r in third.rules)
    motive = _interval(bundle, zigzags, *points[2:4], "IMPULSE", 1)
    assert motive.status == "PENDING" and motive.reason_code == "TRUNCATED_FIFTH_UNVERIFIED"
    for leg in (1, 5):
        assert _interval(bundle, zigzags, *points[leg - 1 : leg + 1], "IMPULSE", 1).status == (
            "VERIFIED"
        )
        assert (
            _interval(bundle, zigzags, *points[leg - 1 : leg + 1], "ZIGZAG_ABC", 2).status
            == "PENDING"
        )
    tree = _fixed_partition(tape, direction, leading)
    assert tree.nodes[0].status == "PENDING" and tree.nodes[0].diagonal_subdivision is None
