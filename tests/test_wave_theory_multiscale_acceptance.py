"""Independently chosen complete paths that require recursive proof."""

import pytest
from conftest import make_bar

from elliottwaver.config import SearchConfig
from elliottwaver.engine.hierarchical import build_structure
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules, search
from elliottwaver.engine.templates import IMPULSE
from elliottwaver.engine.zigzag import extract


@pytest.mark.parametrize("direction", [1, -1])
def test_same_nine_swings_retain_both_first_and_third_wave_extension_trees(direction):
    # The same input has an impulse at 0–5 and at 2–7, both also inside
    # independently legal outer impulses. Use no supplied pivots or counts.
    signed_prices = (100, 118, 112, 133, 127, 143, 138, 152, 146, 157)
    values = (105, *signed_prices, 150)
    bars = tuple(make_bar(i, p if direction == 1 else 300 - p) for i, p in enumerate(values))
    as_of = bars[-1].usable_at
    zigzags = (extract(bars, (1.0,) * len(bars), 0.1, prefix_availability=True),)
    choices, geometry = search(
        bars,
        zigzags,
        (bars[1].session_date,),
        SearchConfig(beam_width=4, max_expansions=12000),
        exact_anchor=True,
        classical_as_of=as_of,
        advanced=True,
    )
    assert not geometry.truncated
    outer_counts = [(1, 6, 7, 8, 9, 10), (1, 2, 3, 8, 9, 10)]
    inner_counts = [(1, 2, 3, 4, 5, 6), (3, 4, 5, 6, 7, 8)]
    roots = []
    for numbers, inner, extended in zip(outer_counts, inner_counts, (1, 3), strict=True):
        (candidate,) = [
            c
            for c in choices
            if c.template.name == "IMPULSE"
            and c.stage == "COMPLETE"
            and tuple(p.index for p in c.points) == numbers
        ]
        work = SearchBudget(12000)
        tree = build_structure(
            candidate,
            bars,
            zigzags,
            as_of=as_of,
            coordinate_id="same-nine-swings",
            depth=1,
            budget=work,
            classical=True,
        )
        assert not work.truncated
        root = tree.nodes[0]
        roots.append(root.node_id)
        (bracket,) = root.extension_brackets
        (witness,) = bracket.witnesses
        assert witness.leg_number == extended
        child = next(node for node in tree.nodes if node.node_id == witness.child_node_id)
        assert child.status == "VERIFIED"
        assert tuple(point.pivot.index for point in child.points) == inner
        assert witness.known_at == bars[inner[-1] + 1].usable_at
    assert len(set(roots)) == 2


@pytest.mark.parametrize("direction", [1, -1])
def test_outer_extension_and_a_nested_third_wave_have_distinct_actual_witnesses(direction):
    # Fix only the known outer prices. All inner endpoints and both levels
    # of subdivisions must be extracted and matched from the raw bars.
    prices = [105.0, 100.0]
    outer = [1]
    inner = [1]
    five = (0.29, 0.12, 0.75, 0.49, 1.0)
    three = (0.55, 0.31, 1.0)
    grandchild = None
    for leg, fraction in enumerate(five, 1):
        last = prices[-1]
        endpoint = 100 + 50 * fraction
        start = len(prices) - 1
        prices.extend(
            round(last + (endpoint - last) * step, 2) for step in (three if leg % 2 == 0 else five)
        )
        inner.append(len(prices) - 1)
        if leg == 3:
            grandchild = tuple(range(start, len(prices)))
    outer.append(len(prices) - 1)
    prices.extend((130, 190, 165, 202, 193))
    outer.extend(range(outer[1] + 1, outer[1] + 5))

    bars = tuple(make_bar(i, p if direction == 1 else 400 - p) for i, p in enumerate(prices))
    as_of = bars[-1].usable_at
    zigzag = extract(bars, (1.0,) * len(bars), 0.1, prefix_availability=True)
    visible = {point.index: point for point in zigzag.confirmed}
    points = tuple(visible[i] for i in outer)
    ((variant, rules),) = candidate_rules(
        IMPULSE, points, bars, direction, "COMPLETE", 0.01, True, classical=True
    )
    assert not any(rule.status == "FAIL" for rule in rules)
    candidate = Candidate(IMPULSE, points, points[-1], direction, "COMPLETE", rules, (0.1,))
    work = SearchBudget(18000)
    tree = build_structure(
        candidate,
        bars,
        (zigzag,),
        as_of=as_of,
        coordinate_id="nested-extension",
        depth=2,
        budget=work,
        variant=variant,
        classical=True,
    )
    assert not work.truncated
    nodes = {node.node_id: node for node in tree.nodes}
    (outer_bracket,) = nodes[tree.root_id].extension_brackets
    (witness,) = outer_bracket.witnesses
    assert witness.leg_number == 1
    child = nodes[witness.child_node_id]
    assert [point.pivot.index for point in child.points] == inner
    (third,) = [
        bracket.witnesses[0]
        for bracket in child.extension_brackets
        if tuple(w.leg_number for w in bracket.witnesses) == (3,)
    ]
    assert third.child_node_id != witness.child_node_id
    member = nodes[third.child_node_id]
    assert tuple(point.pivot.index for point in member.points) == grandchild
    assert third.known_at == bars[grandchild[-1] + 1].usable_at
    assert third.known_at < witness.known_at
