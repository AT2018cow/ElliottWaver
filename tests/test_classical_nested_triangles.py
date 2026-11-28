"""The primary partition and a compatible nested triangle can both be genuine."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_classical_motive_boundaries import _source
from test_compound_capacity import _component

from elliottwaver.engine.degree import relative_degree_witness
from elliottwaver.engine.hierarchical import (
    BoundedIntervalCache,
    IntervalMatch,
    build_structure,
    match_interval,
)
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules
from elliottwaver.engine.templates import TRIANGLE, ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.wave import WaveStructure
from elliottwaver.service import prepare_bundle
from elliottwaver.visualization.brief_formatter import structure_evidence


def _observed_triangle(prices, marks, side):
    source, req, _, native = _source(prices, side)
    prepared = prepare_bundle(req, source)
    atr = calculate(prepared.bars).atr
    scales = tuple(
        extract(prepared.bars, atr, scale, prefix_availability=True) for scale in (0.035, 0.8, 3.5)
    )
    available = {p.index: p for zz in reversed(scales) for p in zz.confirmed}
    outer = tuple(available[native[index]] for index in marks)
    parent_path = (ParentSlot("IMPULSE", 4),)
    ((variant, rules),) = candidate_rules(
        TRIANGLE,
        outer,
        prepared.bars,
        side,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        parent_path=parent_path,
        evidence_bars=prepared.raw_bars,
    )
    assert variant == "CONTRACTING_TRIANGLE" and not any(r.status == "FAIL" for r in rules)
    candidate = Candidate(TRIANGLE, outer, outer[-1], side, "COMPLETE", rules, (0.035,), variant)
    return prepared, req, scales, outer, parent_path, candidate


@pytest.mark.parametrize("number", (3, 4, 5), ids=("c", "d", "e"))
@pytest.mark.parametrize("side", (1, -1), ids=("up", "down"))
def test_real_nested_leg_is_retained_without_replacing_the_primary_partition(number, side):
    quote = {
        3: (100, 200, 125, 167, 143, 158),
        4: (100, 180, 115, 175, 135, 151),
        5: (100, 185, 115, 179, 120, 145),
    }[number]
    prices = [quote[0]]
    marks = [0]
    for index, value in enumerate(quote[1:], 1):
        _component(prices, value, "T" if index == number else "Z")
        marks.append(len(prices) - 1)
    prices.append(prices[-1] - 9)
    if side < 0:
        prices = [round(400 - price, 2) for price in prices]
    prepared, req, scales, outer, parent_path, candidate = _observed_triangle(prices, marks, side)
    variant = candidate.variant
    work = SearchBudget(18000)
    result = build_structure(
        candidate,
        prepared.bars,
        scales,
        as_of=req.as_of,
        coordinate_id=prepared.provenance.price_coordinate_id,
        depth=1,
        budget=work,
        classical=True,
        variant=variant,
        raw_bars=prepared.raw_bars,
        parent_path=parent_path,
    )
    assert not work.truncated and result.status == "VERIFIED"
    root = result.nodes[0]
    primary = {node.node_id: node.pattern_type for node in result.nodes}
    assert all(primary[leg.child_node_id] == "ZIGZAG_ABC" for leg in root.child_links)
    (nested,) = root.nested_triangle_alternatives
    assert nested.leg_number == number and nested.tree.root_id not in primary
    inner = nested.tree.nodes[0]
    assert tuple(p.pivot.index for p in inner.points) == tuple(
        range(outer[number - 1].index, outer[number].index + 1, 13)
    )
    assert (inner.points[0], inner.points[-1]) == (root.points[number - 1], root.points[number])
    loaded = WaveStructure.model_validate_json(result.model_dump_json())
    assert loaded == result
    basis = prepared.provenance.price_coordinate_id
    assert loaded.nested_alternatives_within(basis, req.as_of, req.as_of)
    assert not loaded.nested_alternatives_within(
        basis, req.as_of, nested.known_at - timedelta(seconds=1)
    )
    assert not loaded.nested_alternatives_within("different-source", req.as_of, req.as_of)
    evidence = next(line for line in structure_evidence(loaded) if "展开为 9 段" in line)
    assert f"浪 {'ABCDE'[number - 1]} 嵌套三角形" in evidence and evidence.count("→") == 9

    forged = result.model_dump(mode="json")
    forged["nodes"][0]["nested_triangle_alternatives"][0]["known_at"] = (
        nested.known_at - timedelta(seconds=1)
    ).isoformat()
    with pytest.raises(ValidationError, match="clock must match its full proof"):
        WaveStructure.model_validate(forged)

    if number == 5:
        forged = result.model_dump(mode="json")
        forged["nodes"][0]["variant"] = "BARRIER_TRIANGLE"
        with pytest.raises(ValidationError, match="need a complete contracting parent"):
            WaveStructure.model_validate(forged)
        base = root.model_copy(update={"nested_triangle_alternatives": ()})
        without = result.model_copy(update={"nodes": (base, *result.nodes[1:])})
        old = IntervalMatch("VERIFIED", structure=without)
        new = IntervalMatch("VERIFIED", structure=result)
        storage = BoundedIntervalCache(BoundedIntervalCache._weight(old))
        storage["plain"] = old
        storage["nested"] = new
        assert "plain" in storage and "nested" not in storage

    if number == 5 and side == 1:
        for as_of, limit, expected_status in (
            (req.as_of, 0, "SEARCH_LIMITED"),
            (outer[-1].confirmed_at - timedelta(seconds=1), 2000, "PENDING"),
        ):
            scoped = match_interval(
                outer[0],
                outer[-1],
                ("TRIANGLE",),
                prepared.bars,
                scales,
                as_of=as_of,
                depth=2,
                budget=SearchBudget(limit),
                classical=True,
                raw_bars=prepared.raw_bars,
                parent_path=parent_path,
                nested_triangle_leg=5,
            )
            assert scoped.status == expected_status and scoped.structure is None
        for parent_variant in ("BARRIER_TRIANGLE", "EXPANDING_TRIANGLE"):
            disallowed = match_interval(
                outer[-2],
                outer[-1],
                ("TRIANGLE",),
                prepared.bars,
                scales,
                as_of=req.as_of,
                depth=2,
                budget=SearchBudget(1000),
                classical=True,
                raw_bars=prepared.raw_bars,
                parent_path=(*parent_path, ParentSlot("TRIANGLE", 5, parent_variant, "COMPLETE")),
            )
            assert disallowed.status != "VERIFIED"

        limited = build_structure(
            candidate,
            prepared.bars,
            scales,
            as_of=req.as_of,
            coordinate_id=basis,
            depth=1,
            budget=SearchBudget(235),
            classical=True,
            variant=variant,
            raw_bars=prepared.raw_bars,
            parent_path=parent_path,
        )
        assert limited.status == "VERIFIED" and not limited.nodes[0].nested_triangle_alternatives
        assert IntervalMatch("VERIFIED", structure=limited).alternatives_limited
        assert "E:NESTED_TRIANGLE_ALTERNATIVE_LIMIT" in limited.nodes[0].reasons


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize("complex_legs", ((3,), (3, 5)), ids=("one-multiple", "two-multiples"))
def test_independent_multiple_zigzags_cannot_fill_two_legs_of_one_triangle(side, complex_legs):
    prices, marks = [100], [0]
    for number, target in enumerate((180, 115, 175, 135, 151), 1):
        if number in complex_legs:
            start = prices[-1]
            for ratio in (0.5, -0.08, 1):
                _component(prices, start + (target - start) * ratio, "Z")
        else:
            _component(prices, target, "Z")
        marks.append(len(prices) - 1)
    prices.append(prices[-1] - 9)
    if side < 0:
        prices = [round(400 - p, 2) for p in prices]
    prepared, req, scales, outer, parent_path, candidate = _observed_triangle(prices, marks, side)
    independent = {}
    for number in complex_legs:
        child = match_interval(
            outer[number - 1],
            outer[number],
            ("WXY",),
            prepared.bars,
            scales,
            as_of=req.as_of,
            depth=2,
            budget=SearchBudget(2000),
            classical=True,
            coordinate_id=prepared.provenance.price_coordinate_id,
            raw_bars=prepared.raw_bars,
            parent_path=(
                *parent_path,
                ParentSlot("TRIANGLE", number, candidate.variant, "COMPLETE"),
            ),
        )
        assert child.status == "VERIFIED" and child.variant == "DOUBLE_ZIGZAG"
        assert (child.points[0], child.points[-1]) == outer[number - 1 : number + 1]
        independent[number] = child

    budget = SearchBudget(3000)
    tree = build_structure(
        candidate,
        prepared.bars,
        scales,
        as_of=req.as_of,
        depth=1,
        coordinate_id=prepared.provenance.price_coordinate_id,
        budget=budget,
        classical=True,
        variant=candidate.variant,
        raw_bars=prepared.raw_bars,
        parent_path=parent_path,
    )
    assert not budget.truncated
    by_id = {node.node_id: node for node in tree.nodes}
    child_types = tuple(
        by_id[leg.child_node_id].pattern_type if leg.child_node_id is not None else None
        for leg in tree.nodes[0].child_links
    )
    if len(complex_legs) == 1:
        assert tree.status == "VERIFIED" and child_types == (
            "ZIGZAG_ABC",
            "ZIGZAG_ABC",
            "WXY",
            "ZIGZAG_ABC",
            "ZIGZAG_ABC",
        )
    else:
        assert tree.status == "PENDING" and child_types.count("WXY") == 1 and None in child_types
        # Both subtrees really exist on these same raw endpoints. A combined
        # claimed proof must still be rejected on report readback.
        root = tree.nodes[0]
        link = next(row for row in root.child_links if row.child_node_id is None)
        extra = independent[link.leg_number]
        fake_link = link.model_copy(
            update={
                "status": "VERIFIED",
                "reason_code": None,
                "failed_rule_ids": (),
                "child_node_id": extra.structure.root_id,
                "child_mode": "CORRECTIVE",
                "relative_degree": relative_degree_witness(extra.points, structure=extra.structure),
            }
        )
        fake_root = root.model_copy(
            update={
                "status": "VERIFIED",
                "child_links": tuple(fake_link if row is link else row for row in root.child_links),
            }
        )
        forged = tree.model_copy(
            update={
                "status": "VERIFIED",
                "nodes": (
                    fake_root,
                    *tree.nodes[1:],
                    *extra.structure.nodes,
                ),
            }
        )
        with pytest.raises(ValidationError, match="two complex child legs"):
            WaveStructure.model_validate_json(forged.model_dump_json())
