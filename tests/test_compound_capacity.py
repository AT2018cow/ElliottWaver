from collections import Counter
from dataclasses import replace

import pytest
from conftest import make_bar, make_pivots
from pydantic import ValidationError

from elliottwaver.config import SearchConfig
from elliottwaver.engine.component_bounds import (
    CAPACITY_REASON,
    CapacityAssessment,
    EvidenceCapacity,
    component_floor,
    compound_triangle_spans,
    profile_floors,
)
from elliottwaver.engine.degree import relative_degree_witness
from elliottwaver.engine.hierarchical import build_structure, match_interval
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules, search
from elliottwaver.engine.rules import COMPOUND_PROOF
from elliottwaver.engine.templates import TRIANGLE, WXY, WXYXZ, ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.wave import WaveStructure

_FIVE = (0.29, 0.12, 0.75, 0.49, 1.0)
_THREE = (0.55, 0.31, 1.0)


def test_capacity_matches_independent_grammar_lower_bounds():
    assert component_floor("ZIGZAG_ABC") == 5 + 3 + 5
    assert component_floor("FLAT") == 3 + 3 + 5
    assert component_floor("TRIANGLE") == 5 * (5 + 3 + 5)
    assert component_floor("WXY") == 3 * (3 + 3 + 5)
    assert component_floor("WXYXZ") == 5 * (3 + 3 + 5)
    assert profile_floors("WXY", "DOUBLE_ZIGZAG", 3) == ((13, 11, 13),)
    assert profile_floors("WXY", "DOUBLE_THREE", 3) == (
        (13, 11, 11),
        (11, 11, 13),
        (11, 11, 11),
        (13, 11, 65),
        (11, 11, 65),
    )
    assert profile_floors("WXYXZ", "TRIPLE_ZIGZAG", 5) == ((13, 11, 13, 11, 13),)
    assert profile_floors("WXYXZ", "TRIPLE_THREE", 5) == ((11, 11, 11, 11, 11),)
    assert CapacityAssessment((13, 11, 13), ((13, 11, 13),)).has_profile
    # Aggregate room is not enough when the required position has a deficit.
    assert not CapacityAssessment((12, 100, 13), ((13, 11, 13),)).has_profile


def test_compound_triangle_role_reserves_the_complete_component_span():
    assert compound_triangle_spans("WXY", "DOUBLE_ZIGZAG", 2) == (13, 65, 13)
    assert compound_triangle_spans("WXY", "DOUBLE_THREE", 3) == (11, 11, 65)
    assert compound_triangle_spans("WXYXZ", "TRIPLE_ZIGZAG", 4) == (13, 11, 13, 65, 13)
    assert compound_triangle_spans("WXYXZ", "TRIPLE_THREE", 4) == (11, 11, 11, 65, 11)
    assert not compound_triangle_spans("WXYXZ", "TRIPLE_ZIGZAG", 2)
    assert not compound_triangle_spans("WXY", "DOUBLE_ZIGZAG", 3)


def test_capacity_counts_only_distinct_confirmed_interior_bars():
    _, points = make_pivots((100, 115, 103, 120, 104, 125))
    other_kind = points[1].model_copy(update={"kind": "LOW", "price": 112.0})
    places = EvidenceCapacity.from_confirmed((*points, other_kind))
    assert places.positions == (0, 1, 2, 3, 4, 5)
    assert places.transitions(0, 5) == 5
    assert places.transitions(1, 4) == 3
    assert places.transitions(1, 1) == 0
    actual = EvidenceCapacity((1, 3, 8, 21, 22, 23, 24))
    assert actual.transitions(1, 22) == 4  # Three interior pivot positions, not 21 bars.


def _segment(prices, target, fractions):
    start = prices[-1]
    prices.extend(round(start + (target - start) * f, 2) for f in fractions)


def _component(prices, end, shape):
    start = prices[-1]
    d = end - start
    if shape == "T":
        for target in (1.42, 0.10, 1.18, 0.31, 1.0):
            _component(prices, start + d * target, "Z")
        return
    a, b, a_pattern = (0.55, 0.35, _FIVE) if shape == "Z" else (0.72, 0.04, _THREE)
    _segment(prices, start + d * a, a_pattern)
    _segment(prices, start + d * b, _THREE)
    _segment(prices, end, _FIVE)


def _woven(shapes, direction=1):
    outer = (100.0, 140.0, 114.0, 155.0, 129.0, 171.0)[: len(shapes) + 1]
    prices = [95.0, 107.0, outer[0]]
    ends = [2]
    for price, shape in zip(outer[1:], shapes, strict=True):
        _component(prices, price, shape)
        ends.append(len(prices) - 1)
    prices.append(prices[-1] - 8.0)
    values = prices if direction > 0 else [400 - price for price in prices]
    bars = tuple(make_bar(i, p) for i, p in enumerate(values))
    zz = extract(bars, (1.0,) * len(bars), 0.1, prefix_availability=True)
    points = {point.index: point for point in zz.confirmed}
    return bars, zz, tuple(points[i] for i in ends)


def _candidate(template, variant, bars, points, direction, *, stage="COMPLETE", tip=None):
    tip = points[-1] if tip is None else tip
    evidence = points if stage == "COMPLETE" else (*points, tip)
    rules = dict(
        candidate_rules(template, evidence, bars, direction, stage, 0.01, True, classical=True)
    )[variant]
    assert not any(rule.status == "FAIL" for rule in rules)
    return Candidate(template, points, tip, direction, stage, rules, (0.1,), variant)


def _proof(candidate, bars, zz, budget):
    return build_structure(
        candidate,
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        coordinate_id="compound-capacity-fixture",
        depth=0,
        budget=budget,
        classical=True,
        variant=candidate.variant,
    )


@pytest.mark.parametrize("shapes", ["ZZF", "FZZ", "FZF", "ZZT", "FZT", "FZFZF", "ZZZZZ"])
@pytest.mark.parametrize("direction", [1, -1])
def test_woven_complete_component_profiles_are_not_pruned(shapes, direction):
    bars, zz, points = _woven(shapes, direction)
    template = WXY if len(shapes) == 3 else WXYXZ
    variant = (
        "DOUBLE_THREE" if template == WXY else "TRIPLE_THREE" if "F" in shapes else "TRIPLE_ZIGZAG"
    )
    expected = {"F": "FLAT", "Z": "ZIGZAG_ABC", "T": "TRIANGLE"}
    work = SearchBudget(12000)
    candidate = _candidate(template, variant, bars, points, direction)
    bounds = work.component_capacity((zz,), bars[-1].end_at).assess(template.name, variant, points)
    assert bounds.has_profile
    proof = _proof(candidate, bars, zz, work)
    assert proof.status == "VERIFIED", proof.reasons
    assert (
        next(rule.status for rule in proof.nodes[0].rules if rule.rule_id == COMPOUND_PROOF)
        == "PASS"
    )
    nodes = {node.node_id: node for node in proof.nodes[1:]}
    legs = proof.nodes[0].child_links
    actual = tuple(nodes[leg.child_node_id].pattern_type for leg in legs)
    assert actual == tuple(expected[shape] for shape in shapes)
    assert tuple(leg.wave_function for leg in legs) == tuple(
        "REACTIONARY" if i % 2 else "ACTIONARY" for i in range(len(shapes))
    )
    assert all(leg.child_mode == "CORRECTIVE" for leg in legs)
    assert WaveStructure.model_validate_json(proof.model_dump_json()) == proof


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize(
    "template,shapes,proved,unproved",
    [
        (WXY, "FZF", "DOUBLE_THREE", "DOUBLE_ZIGZAG"),
        (WXY, "ZZZ", "DOUBLE_ZIGZAG", "DOUBLE_THREE"),
        (WXYXZ, "ZZZZZ", "TRIPLE_ZIGZAG", "TRIPLE_THREE"),
        (WXYXZ, "FZFZF", "TRIPLE_THREE", "TRIPLE_ZIGZAG"),
    ],
)
def test_readback_checks_whole_partition_not_just_verified_children(
    template, shapes, proved, unproved, direction
):
    bars, zz, points = _woven(shapes, direction)
    tree = _proof(
        _candidate(template, proved, bars, points, direction), bars, zz, SearchBudget(800)
    )
    assert tree.status == "VERIFIED"
    valid = tree.model_dump(mode="json")
    assert WaveStructure.model_validate(valid) == tree
    valid["nodes"][0]["variant"] = unproved
    with pytest.raises(ValidationError, match="compatible whole partition"):
        WaveStructure.model_validate(valid)


def test_readback_cannot_claim_formed_or_missing_components_passed():
    bars, zz, points = _woven("FZFZF")
    tree = _proof(_candidate(WXYXZ, "TRIPLE_THREE", bars, points, 1), bars, zz, SearchBudget(800))
    assert tree.status == "VERIFIED"
    payload = tree.model_dump(mode="json")
    root = payload["nodes"][0]
    root["stage"] = "Z_DEVELOPING"
    with pytest.raises(ValidationError, match="complete named partition"):
        WaveStructure.model_validate(payload)
    root["stage"] = "COMPLETE"
    x2 = root["child_links"][3]
    child_id = x2["child_node_id"]
    x2["child_node_id"] = "missing-x2"
    with pytest.raises(ValidationError, match="exact witnessed component"):
        WaveStructure.model_validate(payload)
    x2["child_node_id"] = child_id
    child = next(n for n in payload["nodes"] if n["node_id"] == child_id)
    child["verified_depth"] = 0
    with pytest.raises(ValidationError, match="exact witnessed component"):
        WaveStructure.model_validate(payload)


def test_readback_does_not_allow_expanding_triangle_as_horizontal_action():
    bars, zz, points = _woven("ZZT")
    tree = _proof(_candidate(WXY, "DOUBLE_THREE", bars, points, 1), bars, zz, SearchBudget(1500))
    assert tree.status == "VERIFIED"
    payload = tree.model_dump(mode="json")
    y_id = payload["nodes"][0]["child_links"][-1]["child_node_id"]
    child = next(node for node in payload["nodes"] if node["node_id"] == y_id)
    assert child["pattern_type"] == "TRIANGLE"
    child["variant"] = "EXPANDING_TRIANGLE"
    child.pop("triangle_course", None)
    with pytest.raises(ValidationError, match="triangle is not allowed in this compound slot"):
        WaveStructure.model_validate(payload)


@pytest.mark.parametrize("direction", [1, -1])
def test_flat_zigzag_triangle_cannot_prove_a_triple_three(direction):
    bars, zz, points = _woven("FZZZT", direction)
    for number, (expected, variant) in enumerate(
        (("FLAT", None), ("ZIGZAG_ABC", None), ("TRIANGLE", "DOUBLE_THREE"))
    ):
        start = 2 * number
        # The final triangle is valid on its own, as the last action of a
        # double three. Its neighbours do not make it a legal triple three.
        parent = (ParentSlot("WXY", 3, variant),) if variant else ()
        child = match_interval(
            points[start],
            points[start + 1],
            (expected,),
            bars,
            (zz,),
            as_of=bars[-1].end_at,
            depth=2,
            budget=SearchBudget(1500),
            classical=True,
            parent_path=parent,
        )
        assert child.status == "VERIFIED" and child.template == expected
    work = SearchBudget(2800)
    rejected = _proof(_candidate(WXYXZ, "TRIPLE_THREE", bars, points, direction), bars, zz, work)
    assert work.expansions > 0 and not work.truncated
    assert rejected.status != "VERIFIED"
    assert all(r.status != "PASS" for r in rejected.nodes[0].rules if r.rule_id == COMPOUND_PROOF)


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("last_leg", ["Z", "F"])
def test_proven_flat_cannot_replace_a_classical_triangles_complex_leg(direction, last_leg):
    prices = [95.0, 107.0, 100.0]
    ends = [2]
    for endpoint, shape in zip((156, 108, 145, 115, 137), f"ZZZZ{last_leg}", strict=True):
        if shape == "F":
            # Eliminate the whole-interval bar-count shortcut without adding
            # any new swing to the independently legal 3–3–5 flat.
            prices.extend((prices[-1],) * 2)
        _component(prices, endpoint, shape)
        ends.append(len(prices) - 1)
    prices.append(132)
    values = prices if direction > 0 else [400 - price for price in prices]
    bars = tuple(make_bar(i, p) for i, p in enumerate(values))
    as_of = bars[-1].usable_at
    zz = extract(bars, (1.0,) * len(bars), 0.1, prefix_availability=True)
    by_index = {p.index: p for p in zz.confirmed}
    points = tuple(by_index[i] for i in ends)
    candidate = _candidate(TRIANGLE, "CONTRACTING_TRIANGLE", bars, points, direction)
    work = SearchBudget(6000)
    parent = (ParentSlot("IMPULSE", 4),)
    proof = build_structure(
        candidate,
        bars,
        (zz,),
        as_of=as_of,
        coordinate_id="triangle-complex-leg",
        depth=1,
        budget=work,
        classical=True,
        variant=candidate.variant,
        parent_path=parent,
    )
    assert not work.truncated
    root = proof.nodes[0]
    assert len(root.child_links) == 5
    assert all("FLAT" not in leg.allowed_templates for leg in root.child_links)
    assert [leg.status for leg in root.child_links[:4]] == ["VERIFIED"] * 4
    assert (root.child_links[2].wave_function, root.child_links[2].child_mode) == (
        "ACTIONARY",
        "CORRECTIVE",
    )
    if last_leg == "Z":
        assert root.status == "VERIFIED" and root.child_links[4].status == "VERIFIED"
    else:
        flat = match_interval(
            points[-2],
            points[-1],
            ("FLAT",),
            bars,
            (zz,),
            as_of=as_of,
            depth=2,
            budget=SearchBudget(1000),
            classical=True,
            coordinate_id="triangle-complex-leg",
            parent_path=(ParentSlot("IMPULSE", 2),),
        )
        assert flat.status == "VERIFIED" and flat.verified_layers == 2
        assert root.status != "VERIFIED" and root.child_links[4].child_node_id is None
        assert root.child_links[4].child_mode is None
        wrong_leg = root.child_links[4].model_copy(
            update={
                "status": "VERIFIED",
                "reason_code": None,
                "failed_rule_ids": (),
                "child_node_id": flat.structure.root_id,
                "child_mode": "CORRECTIVE",
                "relative_degree": relative_degree_witness(flat.points, structure=flat.structure),
            }
        )
        wrong_root = root.model_copy(
            update={
                "status": "VERIFIED",
                "child_links": (*root.child_links[:4], wrong_leg),
            }
        )
        tampered = proof.model_copy(
            update={
                "status": "VERIFIED",
                "nodes": (wrong_root, *proof.nodes[1:], *flat.structure.nodes),
            }
        )
        with pytest.raises(ValidationError, match="disallowed complex child leg"):
            WaveStructure.model_validate_json(tampered.model_dump_json())


def test_fixed_wrong_component_shape_stays_pending_and_does_not_spend_proof_budget():
    bars, zz, points = _woven("FZF")
    invalid = _candidate(WXY, "DOUBLE_ZIGZAG", bars, points, 1)
    work = SearchBudget(10000)
    proof = _proof(invalid, bars, zz, work)
    assert proof.status == "PENDING" and proof.reasons == (CAPACITY_REASON,)
    assert work.expansions == 0 and not work.truncated
    # An old prefix cannot borrow confirmation of a later reversal.
    late = points[0].confirmed_at + (bars[-1].end_at - points[0].confirmed_at) * 2
    work = SearchBudget(10000)
    late_point = zz.confirmed[6].model_copy(update={"confirmed_at": late})
    delayed = replace(zz, confirmed=(*zz.confirmed[:6], late_point, *zz.confirmed[7:]))
    assert (
        not work.component_capacity((delayed,), bars[-1].end_at)
        .assess("WXY", "DOUBLE_THREE", points)
        .has_profile
    )


@pytest.mark.parametrize("shape_count", [3, 5])
def test_forming_components_are_not_ruled_out_before_the_last_leg_is_fixed(shape_count):
    template = WXY if shape_count == 3 else WXYXZ
    variant = "DOUBLE_THREE" if shape_count == 3 else "TRIPLE_THREE"
    bars, zz, points = _woven("FZF" if shape_count == 3 else "FZFZF")
    for fixed_count in range(2, shape_count + 1):
        fixed = points[:fixed_count]
        stop = fixed[-1].index + 2
        prefix = bars[:stop]
        observed = extract(prefix, (1.0,) * len(prefix), 0.1)
        stage = template.developing_stages[fixed_count]
        candidate = _candidate(template, variant, prefix, fixed, 1, stage=stage, tip=observed.tip)
        proof = _proof(candidate, prefix, observed, SearchBudget(2000))
        assert proof.status == "PENDING" and CAPACITY_REASON not in proof.reasons
        assert proof.nodes[0].child_links[-1].reason_code == "DEVELOPING_LEG"


def test_search_catalogues_deferred_outlines_without_claiming_a_search_limit(monkeypatch):
    bars = tuple(
        make_bar(i, price)
        for i, price in enumerate((118, 100, 133, 109, 150, 119, 162, 128, 176, 155))
    )
    as_of = bars[-1].end_at
    zz = extract(bars, (1.0,) * len(bars), 0.1)
    config = SearchConfig(beam_width=1024, max_expansions=100000)
    found, work = search(
        bars, (zz,), (bars[0].session_date,), config, advanced=True, classical_as_of=as_of
    )
    assert found and not work.truncated
    assert not any(row.template.name in {"WXY", "WXYXZ"} for row in found)
    assert work.compound_outlines_deferred
    ids = {bar.bar_id for bar in bars}
    for row in work.compound_outlines_deferred:
        assert set(row.endpoint_bar_ids) <= ids
        assert all(
            any(have < need for have, need in zip(row.available_transitions, p, strict=True))
            for p in row.required_profiles
        )
    first, last = zz.confirmed[1], zz.confirmed[-1]
    query = SearchBudget(1000)
    interval = match_interval(
        first, last, ("WXY",), bars, (zz,), as_of=as_of, depth=2, budget=query, classical=True
    )
    assert interval.status == "PENDING" and query.expansions == 0 and not query.truncated

    with monkeypatch.context() as old_search:
        old_search.setattr(EvidenceCapacity, "transitions", lambda *_: 1000000)
        baseline, reference = search(
            bars, (zz,), (bars[0].session_date,), config, advanced=True, classical_as_of=as_of
        )
    assert not reference.truncated
    kept = {row.key: row for row in found}
    exactly_removed = [row for row in baseline if row.key not in kept]
    assert {row.key: row for row in baseline if row.key in kept} == kept
    assert Counter(
        (row.template.name, row.variant, row.stage, row.direction) for row in exactly_removed
    ) == {
        (row.pattern_type, row.variant, row.stage, 1 if row.direction == "UP" else -1): row.outlines
        for row in work.compound_outlines_deferred
    }
    assert all(
        _proof(row, bars, zz, SearchBudget(1000)).status == "PENDING" for row in exactly_removed
    )
