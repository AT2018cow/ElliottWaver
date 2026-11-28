from datetime import timedelta

import pytest
from conftest import make_bar, make_pivots

from elliottwaver.config import SearchConfig, Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.degree import CLASSICAL_DEGREES
from elliottwaver.engine.hierarchical import (
    BoundedIntervalCache,
    IntervalMatch,
    build_structure,
    match_interval,
)
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules, search
from elliottwaver.engine.parents import (
    attach_parent_context,
    certify_parent_options,
    parent_contexts,
)
from elliottwaver.engine.rules import (
    COMPOUND_PROOF,
    SHORT_C_PROOF,
    SHORT_FIFTH_PROOF,
    check_pattern,
    classify_variant,
)
from elliottwaver.engine.templates import (
    DIAGONAL,
    IMPULSE,
    TRIANGLE,
    WXYXZ,
    ZIGZAG,
    ParentSlot,
    diagonal_role_at,
    triangle_placement,
)
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import ExtensionBracket
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.brief_formatter import structure_evidence


def _candidate(template, indices, prices):
    _, pivots = make_pivots(prices)
    points = []
    for pivot, index in zip(pivots, indices, strict=True):
        bar = make_bar(index, pivot.price)
        points.append(
            pivot.model_copy(
                update={
                    "index": index,
                    "extreme_bar_id": bar.bar_id,
                    "extreme_at": bar.start_at,
                    "confirmed_at": bar.end_at,
                }
            )
        )
    return Candidate(template, tuple(points), points[-1], 1, "COMPLETE", (), (1.4,))


def test_classical_parent_search_retains_both_roles_without_absolute_degree_filter():
    child = _candidate(DIAGONAL, [50, 54, 58, 62, 66, 70], [100, 120, 110, 126, 118, 130])
    parent_a = _candidate(ZIGZAG, [50, 70, 82, 95], [100, 130, 113, 160])
    parent_c = _candidate(ZIGZAG, [0, 30, 50, 70], [65, 108, 100, 130])

    assert len(CLASSICAL_DEGREES) == len(set(CLASSICAL_DEGREES)) == 9
    assert attach_parent_context((child, parent_a), "1d")[child.key].status == "UNKNOWN"
    options = parent_contexts((child, parent_a, parent_c), "1d", classical=True)[child.key]
    reversed_options = parent_contexts((child, parent_c, parent_a), "1d", classical=True)[child.key]
    assert options == reversed_options
    assert {(link.wave_label, link.leg_number) for link in options} == {("A", 1), ("C", 3)}
    for link in options:
        assert link.option().status == "PROVISIONAL"
        assert link.option().relative_levels is None
        assert link.evidence_bar_ids == (
            child.points[0].extreme_bar_id,
            child.points[-1].extreme_bar_id,
        )


def test_classical_parent_needs_the_same_raw_endpoints_to_identify_an_exact_leg():
    child = _candidate(DIAGONAL, [50, 54, 58, 62, 66, 70], [100, 120, 110, 126, 118, 130])
    unrelated = _candidate(ZIGZAG, [50, 70, 82, 95], [100, 130, 113, 160])
    points = (
        unrelated.points[0].model_copy(update={"extreme_bar_id": "elsewhere"}),
        *unrelated.points[1:],
    )
    parent = Candidate(ZIGZAG, points, points[-1], 1, "COMPLETE", (), (3.8,))
    assert parent_contexts((child, parent), "1d", classical=True)[child.key] == ()


def test_classical_parent_limit_names_missing_exact_evidence_not_containment():
    child = _candidate(DIAGONAL, [50, 54, 58, 62, 66, 70], [100, 120, 110, 126, 118, 130])
    parent_a = _candidate(ZIGZAG, [50, 70, 82, 95], [100, 130, 113, 160])
    parent_c = _candidate(ZIGZAG, [0, 30, 50, 70], [65, 108, 100, 130])
    backgrounds = [
        _candidate(ZIGZAG, [40, 80, 92, 100 + offset], [98, 144, 119, 162]) for offset in range(30)
    ]
    entries = [child, parent_a, parent_c, *backgrounds]
    enough = SearchBudget(100)
    options = parent_contexts(entries, "1d", classical=True, budget=enough, max_exact_links=2)[
        child.key
    ]
    assert not enough.truncated
    assert {option.wave_label for option in options if option.relation == "EXACT_LEG"} == {"A", "C"}
    assert sum(option.relation == "CONTAINED" for option in options) == 1
    for order in (entries, list(reversed(entries))):
        clipped = SearchBudget(100)
        retained = parent_contexts(order, "1d", classical=True, budget=clipped, max_exact_links=1)[
            child.key
        ]
        assert sum(option.relation == "EXACT_LEG" for option in retained) == 1
        assert clipped.truncated and clipped.cutoffs == {"PARENT_EVIDENCE_LIMIT"}


def test_classical_candidate_retention_budget_is_separate_from_expansion_budget():
    bars, _ = make_pivots([110, 100, 130, 115, 151, 132, 160, 148])
    zz = extract(bars, [1] * len(bars), 3)
    config = SearchConfig(classical_max_candidates=4, max_expansions=250)
    kwargs = {"advanced": True, "classical_as_of": bars[-1].usable_at}
    found, budget = search(bars, (zz,), (bars[0].session_date,), config, **kwargs)
    assert len(found) == 4 and budget.truncated
    assert "CANDIDATE_RETENTION_LIMIT" in budget.cutoffs
    assert budget.expansions < config.max_expansions
    found_more, _ = search(
        bars,
        (zz,),
        (bars[0].session_date,),
        config.model_copy(update={"classical_max_candidates": 50}),
        **kwargs,
    )
    assert len(found_more) > len(found)
    repeated, shared = search(bars, (zz,), (bars[0].session_date,), config, budget=budget, **kwargs)
    assert [item.key for item in repeated] == [item.key for item in found]
    assert shared is budget and shared.truncated


def test_proof_cache_evicts_least_recent_and_can_decline_oversized_witnesses():
    cache = BoundedIntervalCache(2)
    single = IntervalMatch("PENDING")
    cache["one"] = single
    cache["two"] = single
    assert cache["one"] is single
    cache["three"] = single
    assert tuple(cache) == ("one", "three")
    bars, points = make_pivots([1, 2, 1.5, 3])
    cache["large"] = IntervalMatch("VERIFIED", points=points)
    assert "large" not in cache
    assert cache.current_weight == 2


def test_two_parent_roles_can_be_proved_by_distinct_complete_trees():
    prices = [
        84,
        78,
        94,
        85,
        107,
        98,
        112,
        104,
        108,
        100,
        115,
        108,
        125,
        117,
        130,
        119,
        125,
        113,
        128,
        121,
        143,
        136,
        152,
        143,
    ]
    bars = tuple(make_bar(i, p) for i, p in enumerate(prices))
    zz = extract(bars, [1.0] * len(bars), 2.0, prefix_availability=True)
    by_index = {pivot.index: pivot for pivot in zz.confirmed}

    def candidate(template, indices):
        points = tuple(by_index[i] for i in indices)
        rules = check_pattern(template.name, points, bars, 1, developing=False, classical=True)
        assert not any(rule.status == "FAIL" for rule in rules)
        return Candidate(template, points, points[-1], 1, "COMPLETE", rules, (2.0,))

    child = candidate(IMPULSE, range(9, 15))
    parent_a = candidate(ZIGZAG, (9, 14, 17, 22))
    parent_c = candidate(ZIGZAG, (1, 6, 9, 14))
    options = parent_contexts((child, parent_a, parent_c), "1d", classical=True)[child.key]
    proofs = {
        parent.key: build_structure(
            parent,
            bars,
            (zz,),
            as_of=bars[-1].end_at,
            coordinate_id="test",
            depth=1,
            budget=SearchBudget(2000),
            classical=True,
        )
        for parent in (parent_a, parent_c)
    }
    assert all(proof.status == "VERIFIED" for proof in proofs.values())
    assert {link.status for link in certify_parent_options(child, options, {})} == {"PROVISIONAL"}
    resolved = certify_parent_options(child, options, proofs)
    assert {(link.status, link.wave_label) for link in resolved} == {
        ("VERIFIED", "A"),
        ("VERIFIED", "C"),
    }
    assert len({link.option().parent_node_id for link in resolved}) == 2
    assert {link.option().relative_levels for link in resolved} == {1}


def test_classical_interval_offers_a_short_fifth_but_needs_internal_evidence():
    prices = [108, 100, 125, 113, 152, 135, 149, 139]
    bars = [make_bar(i, price) for i, price in enumerate(prices)]
    zz = extract(bars, [1.0] * len(bars), 4.0, prefix_availability=True)
    points = zz.confirmed[1:]
    for classical, expected in (
        (False, ("REJECTED", "ALL_ALLOWED_STRUCTURES_FAILED")),
        (True, ("PENDING", "TRUNCATED_FIFTH_UNVERIFIED")),
    ):
        result = match_interval(
            points[0],
            points[-1],
            ("IMPULSE",),
            bars,
            (zz,),
            as_of=bars[-1].end_at,
            depth=1,
            budget=SearchBudget(200),
            classical=classical,
        )
        assert (result.status, result.reason_code) == expected


@pytest.mark.parametrize("direction", [1, -1])
def test_classical_short_fifth_checks_the_real_range_not_just_the_endpoint(direction):
    prices = [108, 100, 125, 113, 152, 135, 145, 141, 149, 139]
    if direction < 0:
        prices = [300 - price for price in prices]
    bars = [make_bar(i, p) for i, p in enumerate(prices)]
    zz = extract(bars, [1.0] * len(bars), 2.0)
    outer = tuple(point for point in zz.confirmed if point.index in (1, 2, 3, 4, 5, 8))
    assert len(outer) == 6

    for extension, expected in ((0, "PASS"), (0.01, "FAIL")):
        changed = list(bars)
        field = "high" if direction > 0 else "low"
        changed[6] = bars[6].model_copy(update={field: prices[4] + direction * extension})
        rules = check_pattern(
            "IMPULSE",
            outer,
            changed,
            direction,
            developing=False,
            classical=True,
            variant="TRUNCATED_FIFTH",
        )
        assert next(rule.status for rule in rules if rule.rule_id == "TRUNCATION_RANGE") == expected


def test_classical_short_fifth_needs_a_subdivision_even_with_optional_depth_disabled():
    prices = [
        108,
        100,
        125,
        113,
        152,
        135,
        136.2,
        135.6,
        138,
        137.2,
        139,
        137.8,
        138.4,
        137,
        139.5,
        138.2,
        143.2,
        141.6,
        145,
        143,
        144,
        142,
        144.2,
        143,
        147.8,
        146,
        149,
        139,
    ]
    bars = [make_bar(i, p) for i, p in enumerate(prices)]
    zz = extract(bars, [1.0] * len(bars), 0.5, prefix_availability=True)
    outer = tuple(point for point in zz.confirmed if point.index in (1, 2, 3, 4, 5, 26))
    assert tuple(point.price for point in outer) == (100, 125, 113, 152, 135, 149)
    rules = check_pattern(
        "IMPULSE",
        outer,
        bars,
        1,
        developing=False,
        classical=True,
        variant="TRUNCATED_FIFTH",
    )
    candidate = Candidate(
        IMPULSE, outer, outer[-1], 1, "COMPLETE", rules, (0.5,), "TRUNCATED_FIFTH"
    )
    result = build_structure(
        candidate,
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        coordinate_id="short-fifth",
        depth=0,
        budget=SearchBudget(150000),
        classical=True,
        variant=candidate.variant,
    )
    root = result.nodes[0]
    witness = next(rule for rule in root.rules if rule.rule_id == SHORT_FIFTH_PROOF)
    assert witness.status == "PASS"
    assert witness.known_at == bars[-1].end_at
    fifth = next(node for node in result.nodes if node.node_id == witness.explanation_node_id)
    assert fifth.pattern_type == "IMPULSE"
    assert fifth.verified_depth == 1


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize(
    ("prices", "variant", "widths"),
    [
        ((100, 130, 112, 154, 119, 171), "EXPANDING_DIAGONAL", (30, 55.5)),
        ((100, 150, 113, 162, 151, 166), "CONTRACTING_DIAGONAL", (43, 4)),
        ((100, 144, 110, 157, 133, 162), "CONTRACTING_DIAGONAL", (40.5, 25.5)),
    ],
)
def test_classical_diagonal_geometry_is_not_selected_by_soft_overlap_or_wave3_length(
    prices, variant, widths, direction
):
    bars, points = make_pivots(prices if direction > 0 else [300 - p for p in prices])
    if direction < 0:
        points = tuple(
            p.model_copy(update={"kind": "LOW" if p.kind == "HIGH" else "HIGH"}) for p in points
        )
    assert classify_variant("DIAGONAL", points, bars, direction, 0.01, classical=True) == variant
    evaluated = {
        rule.rule_id: rule
        for rule in check_pattern(
            "DIAGONAL",
            points,
            bars,
            direction,
            developing=False,
            variant=variant,
            classical=True,
        )
    }
    geometry = evaluated["DIAGONAL_SHAPE"]
    assert (geometry.boundary, geometry.observed) == widths
    assert evaluated.pop("DIAGONAL_PARENT_ROLE").status == "PENDING"
    assert {rule.status for rule in evaluated.values()} == {"PASS"}
    assert "W4_OVERLAP" not in evaluated


def test_classical_diagonal_requires_relative_lengths_independently_of_expanding_rails():
    prices = [100, 130, 112, 154, 150, 146, 137, 187]
    bars, all_points = make_pivots(prices)
    points = tuple(all_points[i] for i in (0, 1, 2, 3, 6, 7))
    evaluated = {
        rule.rule_id: rule
        for rule in check_pattern("DIAGONAL", points, bars, 1, developing=False, classical=True)
    }
    assert evaluated["DIAGONAL_SHAPE"].status == "PASS"
    assert evaluated["DIAGONAL_LENGTH_4_2"].status == "FAIL"
    assert evaluated["DIAGONAL_LENGTH_5_3"].status == "PASS"


def _woven_diagonal(outer, sequence="33333"):
    """Explicit fractal price segments, with no injected or filtered search candidates."""
    impulse = (0, 0.29, 0.12, 0.75, 0.49, 1)
    zigzag = (
        *(0.55 * fraction for fraction in impulse),
        *(0.55 - 0.20 * fraction for fraction in (0.55, 0.31, 1)),
        *(0.35 + 0.65 * fraction for fraction in impulse[1:]),
    )
    # A five-swing leg occupies the same number of observed bars as a
    # zigzag so switching the internal sequence does not alter the rails.
    impulse_steps = tuple(
        first + (last - first) * step / steps
        for first, last, steps in zip(impulse[:-1], impulse[1:], (3, 2, 3, 2, 3), strict=True)
        for step in range(1, steps + 1)
    )
    prices = [outer[0] + (outer[1] - outer[0]) * 0.1, outer[0]]
    ends = [1]
    for left, right, leg in zip(outer[:-1], outer[1:], sequence, strict=True):
        fractions = zigzag[1:] if leg == "3" else impulse_steps
        prices.extend(round(left + (right - left) * fraction, 2) for fraction in fractions)
        ends.append(len(prices) - 1)
    prices.append(outer[-1] - (outer[-1] - outer[-2]) / 5)
    bars = tuple(make_bar(index, price) for index, price in enumerate(prices))
    zz = extract(bars, [1.0] * len(bars), 0.1, prefix_availability=True)
    pivots = {point.index: point for point in zz.confirmed}
    return bars, zz, tuple(pivots[index] for index in ends)


@pytest.mark.parametrize(
    ("outer", "geometry", "ending"),
    [
        ((100, 150, 128, 166, 145, 165.99), "CONTRACTING", "TRUNCATED"),
        ((100, 150, 128, 166, 145, 166.00), "CONTRACTING", "TRUNCATED"),
        ((100, 150, 128, 166, 145, 166.01), "CONTRACTING", "PROGRESS"),
        ((100, 130, 112, 154, 119, 171), "EXPANDING", "PROGRESS"),
    ],
)
def test_classical_diagonal_full_zigzags_prove_the_role_and_ending(outer, geometry, ending):
    bars, zz, points = _woven_diagonal(outer)
    parent_slot = ParentSlot("IMPULSE", 5)
    variant = classify_variant("DIAGONAL", points, bars, 1, 0.01, classical=True)
    for slot, expected in ((parent_slot, "PASS"), (ParentSlot("IMPULSE", 1), None)):
        role = "ENDING" if slot.leg_number == 5 else "LEADING"
        rules = check_pattern(
            "DIAGONAL",
            points,
            bars,
            1,
            developing=False,
            classical=True,
            variant=variant,
            diagonal_role=role,
            has_parent_slot=True,
        )
        progress = next(rule.status for rule in rules if rule.rule_id == "W5_PROGRESS")
        if role == "LEADING":
            assert progress == ("FAIL" if ending == "TRUNCATED" else "PASS")
            continue
        assert progress == expected
        item = Candidate(DIAGONAL, points, points[-1], 1, "COMPLETE", rules, (0.1,), variant)
        proof = build_structure(
            item,
            bars,
            (zz,),
            as_of=bars[-1].end_at,
            coordinate_id="woven",
            depth=1,
            budget=SearchBudget(40000),
            classical=True,
            variant=variant,
            parent_path=(slot,),
        )
        assert proof.status == "VERIFIED"
        root = proof.nodes[0]
        assert (root.diagonal_geometry, root.diagonal_role, root.diagonal_subdivision) == (
            geometry,
            role,
            "33333",
        )
        assert root.fifth_ending == ending
        assert all(link.status == "VERIFIED" for link in root.child_links)


def test_classical_diagonal_does_not_verify_without_an_admissible_parent():
    bars, _, points = _woven_diagonal((100, 150, 128, 166, 145, 166.01))
    coarse = extract(bars, [1.0] * len(bars), 11.0, prefix_availability=True)
    assert diagonal_role_at((ParentSlot("WXY", 1), ParentSlot("FLAT", 3))) is None
    assert diagonal_role_at((ParentSlot("WXY", 3), ParentSlot("FLAT", 3))) == "ENDING"
    assert (
        diagonal_role_at((ParentSlot("WXY", 3, stage="Y_DEVELOPING"), ParentSlot("FLAT", 3)))
        is None
    )
    for path, status, reason in (
        ((), "PENDING", "DIAGONAL_PARENT_UNVERIFIED"),
        ((ParentSlot("IMPULSE", 3),), "REJECTED", "DIAGONAL_PARENT_ROLE"),
    ):
        match = match_interval(
            points[0],
            points[-1],
            ("DIAGONAL",),
            bars,
            (coarse,),
            as_of=bars[-1].end_at,
            depth=1,
            budget=SearchBudget(400),
            classical=True,
            parent_path=path,
        )
        assert match.status == status
        assert reason in (match.reason_code, *match.failed_rule_ids)


@pytest.mark.parametrize(
    ("sequence", "role", "verified", "reported"),
    [
        ("53535", "LEADING", True, "53535"),
        ("33333", "LEADING", True, "33333"),
        ("53535", "ENDING", False, None),
        # The C subdivision can also furnish five swings. A distinct coherent
        # alternate, not the injected 53335 sequence, is what the engine verifies.
        ("53335", "LEADING", True, "53535"),
    ],
)
def test_diagonal_certifies_only_a_coherent_subdivision(sequence, role, verified, reported):
    bars, zz, points = _woven_diagonal((100, 150, 128, 166, 145, 168), sequence)
    role_path = (ParentSlot("IMPULSE", 1 if role == "LEADING" else 5),)
    variant = classify_variant("DIAGONAL", points, bars, 1, 0.01, classical=True)
    (parsed,) = candidate_rules(
        DIAGONAL, points, bars, 1, "COMPLETE", 0.01, True, classical=True, parent_path=role_path
    )
    item = Candidate(DIAGONAL, points, points[-1], 1, "COMPLETE", parsed[1], (0.1,), variant)
    proof = build_structure(
        item,
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        coordinate_id="woven",
        depth=1,
        budget=SearchBudget(30000),
        classical=True,
        variant=variant,
        parent_path=role_path,
    )
    assert (proof.status == "VERIFIED") == verified
    assert proof.nodes[0].diagonal_subdivision == reported


@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize(
    ("b", "c", "variant", "status"),
    [
        (104, 140, "REGULAR_FLAT", "PASS"),
        (104.01, 140, None, "FAIL"),
        (98, 141, "REGULAR_FLAT", "PASS"),
        (97.99, 141, "EXPANDED_FLAT", "PASS"),
        (100, 140, "REGULAR_FLAT", "PASS"),
        (99.99, 140, "RUNNING_FLAT", "PASS"),
        (98, 127, "RUNNING_FLAT", "PASS"),
    ],
)
def test_classical_flat_exact_retracement_and_orthodox_c(b, c, variant, status, mirror):
    prices = [100, 140, b, c]
    if mirror:
        prices = [300 - p for p in prices]
    direction = -1 if mirror else 1
    bars, points = make_pivots(prices)
    assert classify_variant("FLAT", points, bars, direction, 0.01, classical=True) == variant
    rules = check_pattern("FLAT", points, bars, direction, developing=False, classical=True)
    assert next(rule.status for rule in rules if rule.rule_id == "B_DEEP") == status
    assert all(rule.rule_id != "C_NEAR_A" for rule in rules)


@pytest.mark.parametrize(("value", "expected"), [(100, "PASS"), (99.99, "FAIL")])
def test_classical_zigzag_b_can_touch_but_not_cross_the_true_origin(value, expected):
    bars, points = make_pivots([100, 120, 108, 119])
    bars[2] = bars[2].model_copy(update={"low": value})
    rules = check_pattern("ZIGZAG_ABC", points, bars, 1, developing=False, classical=True)
    assert next(rule.status for rule in rules if rule.rule_id == "ZIGZAG_B_ORIGIN") == expected
    assert next(rule.status for rule in rules if rule.rule_id == SHORT_C_PROOF) == "PENDING"


def test_classical_zigzag_short_c_proves_535_without_optional_depth():
    prices = (104, 100, 105, 103, 116, 110, 120, 113, 116, 109, 112, 110.5, 116, 113.5, 119, 116)
    bars = tuple(make_bar(i, price) for i, price in enumerate(prices))
    zz = extract(bars, [1.0] * len(bars), 0.1, prefix_availability=True)
    points = tuple(p for p in zz.confirmed if p.index in (1, 6, 9, 14))
    (match,) = candidate_rules(ZIGZAG, points, bars, 1, "COMPLETE", 0.01, True, classical=True)
    assert match[0] == "SHORT_C_ZIGZAG"
    item = Candidate(ZIGZAG, points, points[-1], 1, "COMPLETE", match[1], (0.1,), match[0])
    proof = build_structure(
        item,
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        coordinate_id="short-C",
        depth=0,
        budget=SearchBudget(400),
        classical=True,
        variant=match[0],
    )
    assert proof.status == "VERIFIED"
    root = proof.nodes[0]
    assert next(r.status for r in root.rules if r.rule_id == SHORT_C_PROOF) == "PASS"
    children = {node.node_id: node.pattern_type for node in proof.nodes[1:]}
    assert [children[link.child_node_id] for link in root.child_links] == [
        "IMPULSE",
        "ZIGZAG_ABC",
        "IMPULSE",
    ]


@pytest.mark.parametrize(
    ("prices", "failed"),
    [
        ((100, 120, 90, 128, 84, 132), None),
        ((100, 120, 89.99, 128, 84, 132), "TRIANGLE_B_EXPANSION_RATIO"),
        ((100, 120, 96, 132, 91, 138), None),
        ((100, 120, 96, 132.01, 91, 138), "TRIANGLE_C_EXPANSION_RATIO"),
        ((100, 120, 96, 126, 81, 133), None),
        ((100, 120, 96, 126, 80.99, 133), "TRIANGLE_D_EXPANSION_RATIO"),
        ((100, 130, 110, 126, 114, 126), None),
        ((100, 130, 110, 126, 114, 126.01), "TRIANGLE_E_INSIDE"),
    ],
)
def test_classical_triangle_measures_named_boundaries(prices, failed):
    bars, points = make_pivots(prices)
    rules = check_pattern("TRIANGLE", points, bars, 1, developing=False, classical=True)
    failures = {rule.rule_id for rule in rules if rule.status == "FAIL"}
    assert failures == ({failed} if failed else set())


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize(
    ("outer", "geometry", "form", "beyond"),
    [
        ((99.98, 140, 99.99, 134, 106, 127), "CONTRACTING_TRIANGLE", "ORDINARY", False),
        ((99.99, 140, 99.99, 134, 106, 127), "CONTRACTING_TRIANGLE", "ORDINARY", False),
        ((100, 140, 99.99, 134, 106, 127), "CONTRACTING_TRIANGLE", "RUNNING", True),
        ((100, 140, 99.99, 134, 99.99, 127), "BARRIER_TRIANGLE", "RUNNING", True),
        ((100, 120, 90, 128, 84, 132), "EXPANDING_TRIANGLE", "UNDETERMINED", True),
    ],
)
def test_triangle_b_course_is_separate_from_the_rails(direction, outer, geometry, form, beyond):
    direct = outer if direction == 1 else tuple(300 - price for price in outer)
    bars, zz, points = _woven_diagonal(direct)
    ((variant, rules),) = candidate_rules(
        TRIANGLE, points, bars, direction, "COMPLETE", 0.01, True, classical=True
    )
    assert variant == geometry
    assert not any(rule.status == "FAIL" for rule in rules)
    candidate = Candidate(
        TRIANGLE, points, points[-1], direction, "COMPLETE", rules, (0.1,), variant
    )
    proof = build_structure(
        candidate,
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        coordinate_id="triangle-b",
        depth=1,
        budget=SearchBudget(3000),
        classical=True,
        variant=variant,
        parent_path=(ParentSlot("IMPULSE", 4),),
    )
    root = proof.nodes[0]
    assert root.variant == geometry
    assert proof.status == "VERIFIED"
    assert root.triangle_course.form == form
    assert root.triangle_course.b_beyond_origin is beyond
    assert root.triangle_course.b_bar_id == bars[points[2].index].bar_id
    assert root.triangle_course.known_at == points[2].confirmed_at
    assert root.triangle_course.classified_at == (
        None if form == "UNDETERMINED" else points[-1].confirmed_at
    )
    assert ("顺势" in structure_evidence(proof)[0]) is (form == "RUNNING")
    assert f"B 端点 {direct[2]:g}" in structure_evidence(proof)[1]


def test_confirmed_triangle_b_does_not_backdate_form_to_an_early_prefix():
    bars, _, points = _woven_diagonal((100, 140, 99.99, 134, 106, 127))
    prefix = tuple(bar for bar in bars if bar.end_at <= points[3].confirmed_at)
    zz = extract(prefix, [1.0] * len(prefix), 0.1, prefix_availability=True)
    endpoints = tuple(p for p in zz.confirmed if p.index in {p.index for p in points[:4]})
    ((variant, rules),) = candidate_rules(
        TRIANGLE, (*endpoints, zz.tip), prefix, 1, "D_DEVELOPING", 0.01, True, classical=True
    )
    candidate = Candidate(TRIANGLE, endpoints, zz.tip, 1, "D_DEVELOPING", rules, (0.1,), variant)
    root = build_structure(
        candidate,
        prefix,
        (zz,),
        as_of=prefix[-1].end_at,
        coordinate_id="triangle-b",
        depth=0,
        budget=SearchBudget(400),
        classical=True,
        variant=variant,
    ).nodes[0]
    assert root.triangle_course.b_beyond_origin
    assert root.triangle_course.form == "UNDETERMINED"
    assert root.triangle_course.classified_at is None


def test_classical_root_fast_rule_rejection_never_changes_an_admitted_record():
    # These candidates include a valid impulse, a no-overlap violation, and
    # a valid price shape with pending short-fifth evidence.
    for prices in (
        (100, 125, 113, 152, 135, 169),
        (100, 125, 113, 152, 124, 169),
        (100, 125, 113, 152, 135, 149),
    ):
        bars, points = make_pivots(prices)
        args = (IMPULSE, points, bars, 1, "COMPLETE", 0.01, True)
        (full,) = candidate_rules(*args, classical=True)
        (fast,) = candidate_rules(*args, classical=True, reject_fast=True)
        assert fast[0] == full[0]
        failed = [rule for rule in full[1] if rule.status == "FAIL"]
        assert fast[1] == ((failed[0],) if failed else full[1])


def test_classical_triple_zigzag_proves_both_connector_intervals():
    bars, zz, points = _woven_diagonal((100, 130, 124, 145, 133, 151))
    candidates = dict(
        candidate_rules(WXYXZ, points, bars, 1, "COMPLETE", 0.01, True, classical=True)
    )
    assert set(candidates) == {"TRIPLE_ZIGZAG", "TRIPLE_THREE"}
    variant = "TRIPLE_ZIGZAG"
    assert not {"X_RETRACE", "X_ORIGIN", "Y_BEYOND_W"} & {
        rule.rule_id for rule in candidates[variant]
    }
    item = Candidate(WXYXZ, points, points[-1], 1, "COMPLETE", candidates[variant], (0.1,), variant)
    proof = build_structure(
        item,
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        coordinate_id="triple-zigzag",
        depth=0,
        budget=SearchBudget(30000),
        classical=True,
        variant=variant,
    )
    assert proof.status == "VERIFIED"
    assert [leg.wave_label for leg in proof.nodes[0].child_links] == ["W", "X1", "Y", "X2", "Z"]
    assert next(r.status for r in proof.nodes[0].rules if r.rule_id == COMPOUND_PROOF) == "PASS"
    assert triangle_placement((ParentSlot("WXYXZ", 2),), "CONTRACTING_TRIANGLE") is False
    assert triangle_placement((ParentSlot("WXYXZ", 4),), "CONTRACTING_TRIANGLE") is True
    assert triangle_placement((ParentSlot("WXY", 2),), "CONTRACTING_TRIANGLE") is True


def test_extension_brackets_use_observed_internal_impulses_and_do_not_allow_three():
    prices = [105, 100]
    wanted = [1]
    nodes = (100, 125, 113, 152, 135, 171)
    for index, (a, b) in enumerate(zip(nodes[:-1], nodes[1:], strict=True)):
        fractions = (0.29, 0.12, 0.75, 0.49, 1) if index % 2 == 0 else (0.55, 0.31, 1)
        prices.extend(round(a + (b - a) * f, 2) for f in fractions)
        wanted.append(len(prices) - 1)
    prices.append(160)
    bars = tuple(make_bar(i, price) for i, price in enumerate(prices))
    zz = extract(bars, [1.0] * len(bars), 0.1, prefix_availability=True)
    points = tuple(p for p in zz.confirmed if p.index in wanted)
    (verified,) = candidate_rules(IMPULSE, points, bars, 1, "COMPLETE", 0.01, True, classical=True)
    item = Candidate(IMPULSE, points, points[-1], 1, "COMPLETE", verified[1], (0.1,))
    proof = build_structure(
        item,
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        coordinate_id="extensions",
        depth=1,
        budget=SearchBudget(12000),
        classical=True,
    )
    assert proof.status == "VERIFIED"
    brackets = proof.nodes[0].extension_brackets
    assert {tuple(w.leg_number for w in b.witnesses) for b in brackets} == {
        (1,),
        (3,),
        (5,),
        (1, 3),
        (1, 5),
        (3, 5),
    }
    three = tuple(b.witnesses[0] for b in brackets if len(b.witnesses) == 1)
    with pytest.raises(ValueError, match="at most 2"):
        ExtensionBracket(witnesses=three)
    missing = build_structure(
        item,
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        coordinate_id="extensions",
        depth=0,
        budget=SearchBudget(12000),
        classical=True,
    )
    assert not missing.nodes[0].extension_brackets


def test_classical_profile_has_a_distinct_service_identity():
    bundle = demo_bundle("SPX")
    request = AnalysisRequest(symbol="SPX", as_of=bundle.as_of, mode="FROZEN_DATA_REPLAY")
    legacy = AnalysisService(Settings()).analyze_bundle(request, bundle)
    settings = Settings(analysis={"engine_profile": "classical_v1"})
    classical = AnalysisService(settings).analyze_bundle(request, bundle)
    assert "classical-rules-v1" in classical.engine_version
    assert legacy.config_hash != classical.config_hash
    assert classical.schema_version == "1.1"


def test_analysis_request_can_pin_the_older_interval_at_a_shared_cutoff():
    bundle = demo_bundle("SPX", timeframe="15m")
    previous, latest = bundle.raw_bars[-2:]
    prior = previous.model_copy(update={"available_at": latest.usable_at})
    bars = (*bundle.bars[:-2], prior, latest)
    bundle = bundle.model_copy(
        update={"bars": bars, "raw_bars": bars, "auxiliary": (prior, latest)}
    )
    request = AnalysisRequest(
        symbol="SPX",
        as_of=latest.usable_at,
        timeframe="15m",
        mode="FROZEN_DATA_REPLAY",
        end=previous.session_date,
        bar_end_at=previous.end_at,
    )
    prepared = prepare_bundle(request, bundle)
    assert prepared.raw_bars[-1].bar_id == prior.bar_id
    assert prepared.raw_bars[-1].usable_at == latest.usable_at
    assert prepared.auxiliary == (prior,)
    physical = bundle.model_copy(
        update={"bars": bars[:-1], "raw_bars": bars[:-1], "auxiliary": (prior,)}
    )
    assert prepared.snapshot_id == prepare_bundle(request, physical).snapshot_id
    assert "STALE_SNAPSHOT" not in prepared.provenance.warnings


def test_orthodox_endpoint_is_discovered_then_certified_by_the_excursion_child():
    # Independent reconstruction of B8/B14. The outer wave 4 is a bearish
    # expanded flat. Its A, B, C contain respectively 3, 3, 5 swings.
    prices = [
        108,
        100,
        120,
        110,
        150,
        144,
        147,
        140,
        147,
        144,
        152,
        148,
        150,
        142,
        145,
        137,
        163,
        142,
    ]
    bars = [make_bar(i, price) for i, price in enumerate(prices)]
    atr = [1.0] * len(prices)
    atr[4] = 1.3
    fine, coarse = (extract(bars, atr, scale, prefix_availability=True) for scale in (2.0, 9.0))
    assert 4 in {pivot.index for pivot in fine.confirmed}
    assert 4 not in {pivot.index for pivot in coarse.confirmed}

    expected = (100, 120, 110, 150, 137, 163)
    kwargs = dict(
        bars=bars,
        zigzags=(fine, coarse),
        anchors=(bars[1].session_date,),
        config=SearchConfig(beam_width=512, max_bridge_intervals=5),
        advanced=True,
        exact_anchor=True,
    )

    def outer(candidates):
        return [
            candidate
            for candidate in candidates
            if candidate.template.name == "IMPULSE"
            and candidate.stage == "COMPLETE"
            and tuple(point.price for point in candidate.points) == expected
            and candidate.points[3].index == 4
        ]

    assert outer(search(**kwargs)[0]) == []
    candidates, _ = search(**kwargs, classical_as_of=bars[-1].end_at)
    (candidate,) = outer(candidates)
    initial = next(rule for rule in candidate.rules if rule.rule_id == "SEGMENT_EXTREMA_4")
    assert (initial.status, initial.observed, initial.boundary) == ("PENDING", 152, 150)
    assert initial.evidence_bar_ids == (bars[10].bar_id,)

    proof_kwargs = dict(
        candidate=candidate,
        bars=bars,
        as_of=bars[-1].end_at,
        depth=1,
        coordinate_id="b8-fixture",
        classical=True,
    )
    no_proof = build_structure(**proof_kwargs, zigzags=(coarse,), budget=SearchBudget(5000))
    assert no_proof.nodes[0].child_links[3].status == "PENDING"
    assert next(r for r in no_proof.nodes[0].rules if r.rule_id == initial.rule_id) == initial

    result = build_structure(**proof_kwargs, zigzags=(fine, coarse), budget=SearchBudget(50000))
    root = result.nodes[0]
    link = root.child_links[3]
    resolved = next(rule for rule in root.rules if rule.rule_id == initial.rule_id)
    assert link.status == "VERIFIED"
    assert resolved.status == "PASS"
    flat = next(node for node in result.nodes if node.node_id == link.child_node_id)
    assert flat.variant == "EXPANDED_FLAT"
    assert tuple(point.pivot.price for point in flat.points) == (150, 140, 152, 137)
    assert flat.verified_depth == 1
    assert resolved.explanation_node_id == flat.node_id
    assert resolved.evidence_bar_ids == (bars[10].bar_id,)
    assert resolved.known_at == bars[16].usable_at
    assert result.status != "VERIFIED"  # no child data for waves 1 and 2
    assert flat.points[0].raw_confirmation_bar_id == bars[5].bar_id
    assert flat.points[0].confirmation_observed_at == bars[5].observed_at
    mandatory_only = build_structure(
        **(proof_kwargs | {"depth": 0}), zigzags=(fine, coarse), budget=SearchBudget(50000)
    )
    assert mandatory_only.nodes[0].child_links[3].status == "VERIFIED"
    assert mandatory_only.nodes[0].child_links[0].reason_code == "OPTIONAL_DEPTH_DISABLED"

    with_gap = build_structure(
        **proof_kwargs,
        zigzags=(fine, coarse),
        budget=SearchBudget(50000),
        gaps=(bars[10].start_at,),
    )
    assert with_gap.nodes[0].child_links[3].reason_code == "INCOMPLETE_DATA"
    assert next(r for r in with_gap.nodes[0].rules if r.rule_id == initial.rule_id) == initial

    # The exception never permits actual wave-1 overlap, even if orthodox
    # wave 4 is above wave 1. The offending quote is a wick, not a pivot.
    crossed = list(bars)
    crossed[12] = crossed[12].model_copy(update={"low": 119.0})
    rule_results = check_pattern(
        "IMPULSE", candidate.points, crossed, 1, developing=False, classical=True
    )
    overlap = next(rule for rule in rule_results if rule.rule_id == "W4_NO_OVERLAP")
    assert (overlap.status, overlap.observed, overlap.boundary) == ("FAIL", 119, 120)


def test_confirmation_includes_the_late_bar_of_its_observed_prefix():
    prices = [108, 100, 120, 110, 150, 144, 147]
    bars = [make_bar(i, price) for i, price in enumerate(prices)]
    late_at = bars[5].end_at + timedelta(minutes=5)
    bars[3] = bars[3].model_copy(update={"available_at": late_at})
    result = extract(bars, [1.0] * len(prices), 4.0, prefix_availability=True)
    high = next(point for point in result.confirmed if point.index == 4)
    assert high.confirmed_at == late_at
    assert high.confirmed_bar_id == bars[5].bar_id


def test_service_proves_the_orthodox_count_on_frozen_ohlc_without_injecting_pivots():
    base = demo_bundle("SPX")
    warmup = [107.0 + 0.25 * (i % 3 - 1) for i in range(105)]
    outer = (100, 120, 110, 150, 137, 163)
    segment = [
        108,
        100,
        120,
        110,
        150,
        144,
        147,
        140,
        147,
        144,
        152,
        148,
        150,
        142,
        145,
        137,
        163,
        142,
    ]
    prices = warmup + segment + [120, 161]
    rows = tuple(
        bar.model_copy(
            update=dict(
                open=p, high=p, low=p, close=p, amount=bar.volume * p, observed_at=bar.end_at
            )
        )
        for bar, p in zip(base.bars[: len(prices)], prices, strict=True)
    )
    snapshot = base.model_copy(update=dict(bars=rows, raw_bars=rows, as_of=rows[-1].end_at))
    prefix = rows[:-2]
    original = base.model_copy(update=dict(bars=prefix, raw_bars=prefix, as_of=prefix[-1].end_at))
    request = AnalysisRequest(
        symbol="SPX",
        as_of=prefix[-1].end_at,
        anchor=prefix[-17].session_date,
        mode="FROZEN_DATA_REPLAY",
    )
    settings = Settings(
        analysis=dict(engine_profile="classical_v1", scales=(0.2, 2.0)),
        search=dict(max_subwave_depth=1, beam_width=512, max_expansions=80000),
        scoring=dict(min_quality=0, min_coverage=0),
    )
    service = AnalysisService(settings)
    observed = service.analyze_with_context(request, prepare_bundle(request, original))
    reconstructed = service.analyze_with_context(request, prepare_bundle(request, snapshot))
    assert observed.result.result_digest == reconstructed.result.result_digest

    (match,) = (
        item
        for item in reconstructed.qualified
        if item.pattern_type == "IMPULSE"
        and item.stage == "COMPLETE"
        and tuple(wave.pivot.price for wave in item.completed_waves) == outer
        and item.completed_waves[3].pivot.extreme_bar_id == rows[109].bar_id
    )
    check = next(rule for rule in match.rules if rule.rule_id == "SEGMENT_EXTREMA_4")
    assert (check.status, check.observed, check.boundary) == ("PASS", 152, 150)
    assert check.known_at == rows[121].end_at
    assert check.explanation_node_id == match.structure.nodes[0].child_links[3].child_node_id
