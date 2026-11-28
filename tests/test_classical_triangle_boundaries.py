"""Audit rails and C–E boundaries using real ATR and raw OHLC prefixes."""

from fractions import Fraction

import pytest
from pydantic import ValidationError
from test_classical_motive_boundaries import _source
from test_classical_running_flat import _ZIGZAG, _append

from elliottwaver.engine.hierarchical import build_structure, match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules
from elliottwaver.engine.templates import TRIANGLE, ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.wave import StructureNode, WaveStructure
from elliottwaver.service import prepare_bundle
from elliottwaver.visualization.brief_formatter import structure_evidence
from elliottwaver.visualization.brief_text import triangle_expansion_line

_SLOT = (ParentSlot("IMPULSE", 4),)


def _tape(prices, direction, *, wick=None):
    series = [prices[0]]
    anchors = [0] + [_append(series, price, _ZIGZAG) for price in prices[1:]]
    series.append(prices[-1] - 8)
    if direction == -1:
        series = [round(350 - p, 2) for p in series]
    source, req, _, positions = _source(series, direction)
    ends = tuple(positions[i] for i in anchors)
    if wick:
        leg, offset, signed_price = wick
        rows = list(source.raw_bars)
        cursor = ends[leg] + offset
        field = "high" if direction == 1 else "low"
        rows[cursor] = rows[cursor].model_copy(
            update={field: signed_price if direction == 1 else 350 - signed_price}
        )
        source = source.model_copy(update={"bars": tuple(rows), "raw_bars": tuple(rows)})
    return source, req, ends


def _path(source, req, ends, stage="COMPLETE"):
    if stage != "COMPLETE":
        req = req.model_copy(update={"as_of": source.bars[ends[-1]].usable_at})
    bundle = prepare_bundle(req, source)
    atr = calculate(bundle.bars).atr
    methods = tuple(
        extract(bundle.bars, atr, scale, prefix_availability=True) for scale in (0.035, 0.8, 3.5)
    )
    pivots = {p.index: p for z in reversed(methods) for p in z.confirmed}
    points = tuple(pivots[i] for i in (ends if stage == "COMPLETE" else ends[:-1]))
    if stage != "COMPLETE":
        tips = tuple(z.tip for z in methods if z.tip is not None and z.tip.index == ends[-1])
        assert tips, (stage, ends, [z.tip for z in methods])
        points += (tips[0],)
    return bundle, req, methods, points


def _evaluate(bundle, points, direction, stage="COMPLETE", **options):
    ((variant, rules),) = candidate_rules(
        TRIANGLE,
        points,
        bundle.bars,
        direction,
        stage,
        bundle.instrument.tick_size,
        True,
        classical=True,
        parent_path=_SLOT,
        evidence_bars=bundle.raw_bars,
        **options,
    )
    return variant, {r.rule_id: r for r in rules}


def _width(points, direction, index):
    def line(u, v):
        a, b = points[u], points[v]
        origin, tip = (direction * Fraction(str(p.price)) for p in (a, b))
        return origin + (tip - origin) * Fraction(index - a.index, b.index - a.index)

    return line(1, 3) - line(2, 4)


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize(
    ("prices", "variant", "form"),
    [
        ((100, 130, 110, 126, 114, 123), "CONTRACTING_TRIANGLE", "ORDINARY"),
        ((100, 120, 90, 128, 84, 132), "EXPANDING_TRIANGLE", "UNDETERMINED"),
        ((100, 130, 110, 126, 110, 122), "BARRIER_TRIANGLE", "ORDINARY"),
        ((100, 130, 110, 126, 110.01, 122), "BARRIER_TRIANGLE", "ORDINARY"),
        ((100, 130, 110, 126, 109.99, 122), "BARRIER_TRIANGLE", "ORDINARY"),
        ((100, 130, 110, 126, 109.98, 122), None, None),
        ((100, 130, 110, 130, 114, 123), "CONTRACTING_TRIANGLE", "ORDINARY"),
        ((100, 130, 110, 132, 112, 129), None, None),
        ((100, 130, 110, 122, 120, 121), None, None),
        ((99.99, 140, 99.99, 134, 106, 127), "CONTRACTING_TRIANGLE", "ORDINARY"),
        ((100, 140, 99.99, 134, 106, 127), "CONTRACTING_TRIANGLE", "RUNNING"),
        ((100, 140, 99.99, 134, 99.99, 127), "BARRIER_TRIANGLE", "RUNNING"),
    ],
    ids=(
        "converges",
        "expands",
        "barrier",
        "barrier-tick-up",
        "barrier-tick-down",
        "past-barrier-tick",
        "ac-horizontal",
        "parallel",
        "crossed",
        "b-touch",
        "running",
        "running-barrier",
    ),
)
def test_native_triangle_rules_measure_two_rails_and_prove_separate_b_course(
    side, prices, variant, form
):
    source, req, ends = _tape(prices, side)
    bundle, req, methods, points = _path(source, req, ends)
    kind, rules = _evaluate(bundle, points, side)
    assert kind == variant
    rail = rules["TRIANGLE_SHAPE"]
    assert rail.boundary == pytest.approx(float(_width(points, side, ends[2])))
    assert rail.observed == pytest.approx(float(_width(points, side, ends[-1])))
    assert rail.status == ("PASS" if variant else "FAIL")
    proof = match_interval(
        points[0],
        points[-1],
        ("TRIANGLE",),
        bundle.bars,
        methods,
        as_of=req.as_of,
        depth=2,
        budget=SearchBudget(12000),
        classical=True,
        raw_bars=bundle.raw_bars,
        parent_path=_SLOT,
    )
    if variant is None:
        assert proof.status != "VERIFIED" or tuple(p.index for p in proof.points) != ends
        return
    assert proof.status == "VERIFIED" and proof.variant == variant
    assert tuple(p.index for p in proof.points) == ends
    root = proof.structure.nodes[0]
    course = root.triangle_course
    assert course.form == form
    assert course.b_beyond_origin is (prices[2] < prices[0])
    assert course.known_at == max(p.confirmed_at for p in (proof.points[0], proof.points[2]))
    assert course.b_bar_id == bundle.raw_bars[ends[2]].bar_id
    assert course.classified_at == (
        None if form == "UNDETERMINED" else max(p.confirmed_at for p in proof.points)
    )
    if side == 1 and form == "RUNNING":
        forged = root.model_dump(mode="json")
        forged["triangle_course"]["b_bar_id"] = bundle.raw_bars[ends[1]].bar_id
        with pytest.raises(ValidationError, match="match its two confirmed endpoints"):
            StructureNode.model_validate(forged)
        forged = root.model_dump(mode="json")
        forged["triangle_course"]["classified_at"] = course.known_at.isoformat()
        with pytest.raises(ValidationError, match="requires confirmed closing rails"):
            StructureNode.model_validate(forged)


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize(
    ("c", "d", "wick", "failed"),
    [
        (126, 109.99, None, None),
        (126, 109.98, None, "TRIANGLE_D_INSIDE"),
        (130, 110, None, None),
        (130, 109.99, None, "TRIANGLE_D_INSIDE"),
        (126, 114, (3, -5, 130.01), "TRIANGLE_C_INSIDE"),
    ],
)
def test_the_confirmed_c_and_current_d_can_rule_out_the_remaining_family(side, c, d, wick, failed):
    source, req, ends = _tape((100, 130, 110, c, d, 122), side, wick=wick)
    bundle, _, _, points = _path(source, req, ends[:-1], "D_DEVELOPING")
    _, rules = _evaluate(bundle, points, side, "D_DEVELOPING")
    assert rules["TRIANGLE_SHAPE"].status == "PENDING"
    assert {r.rule_id for r in rules.values() if r.status == "FAIL"} == (
        {failed} if failed else set()
    )
    if failed:
        raw_index = ends[3] - 5 if wick else ends[4]
        bar = bundle.raw_bars[raw_index]
        assert rules[failed].evidence_bar_ids == (bar.bar_id,)
        value = (bar.high if wick else bar.low) if side == 1 else -(bar.low if wick else bar.high)
        assert rules[failed].observed == value
        assert bar.usable_at <= rules[failed].known_at <= bundle.as_of
        assert _evaluate(bundle, points, side, "D_DEVELOPING", reject_fast=True)[1] == {
            failed: rules[failed]
        }


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize(("stage", "count"), [("C_DEVELOPING", 4), ("D_DEVELOPING", 5)])
def test_a_prefix_still_eligible_for_expansion_does_not_get_contraction_limits(side, stage, count):
    source, req, ends = _tape((100, 120, 90, 128, 84, 132), side)
    bundle, _, _, points = _path(source, req, ends[:count], stage)
    _, rules = _evaluate(bundle, points, side, stage)
    assert rules["TRIANGLE_SHAPE"].status == "PENDING"
    assert "TRIANGLE_C_INSIDE" not in rules and "TRIANGLE_D_INSIDE" not in rules
    assert not any(r.status == "FAIL" for r in rules.values())


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize(("e", "valid"), [(124, True), (126, True), (126.01, False)])
def test_e_can_cross_ac_but_cannot_exceed_the_actual_c_price(side, e, valid):
    source, req, ends = _tape((100, 130, 110, 126, 114, e), side)
    for stage in ("COMPLETE", "E_DEVELOPING"):
        bundle, _, _, points = _path(source, req, ends, stage)
        _, rules = _evaluate(bundle, points, side, stage)
        fact = rules["TRIANGLE_E_INSIDE"]
        e_bar, c_bar = (bundle.raw_bars[ends[i]] for i in (5, 3))
        assert fact.status == ("PASS" if valid else "FAIL")
        assert (fact.observed, fact.boundary) == (side * e_bar.close, side * c_bar.close)
        assert fact.evidence_bar_ids == (e_bar.bar_id,)
        a, c = (side * Fraction(str(points[i].price)) for i in (1, 3))
        rail_at_e = a + (c - a) * Fraction(ends[-1] - ends[1], ends[3] - ends[1])
        assert rail_at_e < Fraction(str(fact.observed))
        net = rules["TRIANGLE_NET_RETRACEMENT"]
        assert net.status == ("PENDING" if stage == "E_DEVELOPING" else "PASS")


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize(("e", "valid"), [(99.99, False), (100, False), (100.01, True)])
def test_net_retracement_is_strict_and_only_final_at_confirmed_e(side, e, valid):
    source, req, ends = _tape((100, 140, 90, 134, 95, e), side)
    for stage in ("COMPLETE", "E_DEVELOPING"):
        bundle, _, _, points = _path(source, req, ends, stage)
        variant, rules = _evaluate(bundle, points, side, stage)
        net = rules["TRIANGLE_NET_RETRACEMENT"]
        e_bar = bundle.raw_bars[ends[-1]]
        first_bar = bundle.raw_bars[ends[0]]
        if stage == "COMPLETE":
            assert variant == "CONTRACTING_TRIANGLE"
            assert net.status == ("PASS" if valid else "FAIL")
            assert net.evidence_bar_ids == (first_bar.bar_id, e_bar.bar_id)
            assert net.known_at == points[-1].confirmed_at
        else:
            assert net.status == "PENDING" and not net.evidence_bar_ids
        assert (net.observed, net.boundary) == (side * e_bar.close, side * first_bar.close)


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize(
    ("prices", "failure"),
    [
        ((100, 120, 100, 126, 92, 133), None),
        ((100, 120, 100.01, 126, 92, 133), "TRIANGLE_B_EXPANSION_RATIO"),
        ((100, 120, 90, 128, 84, 132), None),
        ((100, 120, 89.99, 128, 84, 132), "TRIANGLE_B_EXPANSION_RATIO"),
        ((100, 120, 96, 132, 91, 138), None),
        ((100, 120, 96, 132.01, 91, 138), "TRIANGLE_C_EXPANSION_RATIO"),
        ((100, 120, 96, 126, 81, 133), None),
        ((100, 120, 96, 126, 80.99, 133), "TRIANGLE_D_EXPANSION_RATIO"),
        ((100, 120, 90, 120, 84, 132), "TRIANGLE_SHAPE"),
        ((100, 120, 96, 126, 96, 133), "TRIANGLE_SHAPE"),
        ((100, 120, 90, 128, 84, 128), "TRIANGLE_E_EXPANDS"),
        ((100, 120, 96, 125, 84.4, 132), None),
    ],
)
def test_expanding_limits_and_typical_band_use_separate_native_quote_evidence(
    side, prices, failure
):
    source, req, ends = _tape(prices, side)
    bundle, req, methods, points = _path(source, req, ends)
    variant, rules = _evaluate(bundle, points, side)
    signed = tuple(Fraction(str(p)) for p in prices)
    ratios = tuple(
        abs(signed[i] - signed[i - 1]) / abs(signed[i - 1] - signed[i - 2]) for i in (2, 3, 4)
    )
    failed = {r.rule_id for r in rules.values() if r.status == "FAIL"}
    assert failed == ({failure} if failure else set())
    if failure != "TRIANGLE_SHAPE":
        assert variant == "EXPANDING_TRIANGLE"
        for i, (label, ratio) in enumerate(zip("BCD", ratios, strict=True), 2):
            fact = rules[f"TRIANGLE_{label}_EXPANSION_RATIO"]
            assert (fact.observed, fact.boundary) == (float(ratio), 1.5)
            assert (fact.status == "PASS") is (1 <= ratio <= Fraction(3, 2))
            witnesses = ends[:4] if i == 2 else ends[i - 2 : i + 1]
            assert fact.evidence_bar_ids == tuple(bundle.raw_bars[j].bar_id for j in witnesses)
        assert rules["TRIANGLE_C_EXPANDS"].status == rules["TRIANGLE_D_EXPANDS"].status == "PASS"
    else:
        assert variant is None and Fraction(1) in ratios[1:]

    match = match_interval(
        points[0],
        points[-1],
        ("TRIANGLE",),
        bundle.bars,
        methods,
        as_of=req.as_of,
        depth=2,
        budget=SearchBudget(12000),
        classical=True,
        raw_bars=bundle.raw_bars,
        parent_path=_SLOT,
    )
    if failure:
        assert match.status != "VERIFIED" or tuple(p.index for p in match.points) != ends
    else:
        assert match.status == "VERIFIED" and tuple(p.index for p in match.points) == ends
        if prices[3] == 125:
            guide = triangle_expansion_line(match.structure.nodes[0])
            assert "B 1.2（常见带内）" in guide and "D 1.4（常见带外）" in guide
            assert "仅供参考，不作淘汰" in guide


@pytest.mark.parametrize("side", (1, -1))
def test_finished_b_ratio_is_enforced_when_c_has_confirmed_expansion_but_d_has_not(side):
    source, req, ends = _tape((100, 120, 89.99, 128, 84, 132), side)
    bundle, _, _, points = _path(source, req, ends[:5], "D_DEVELOPING")
    _, rules = _evaluate(bundle, points, side, "D_DEVELOPING")
    assert {r.rule_id for r in rules.values() if r.status == "FAIL"} == {
        "TRIANGLE_B_EXPANSION_RATIO"
    }
    assert "TRIANGLE_D_EXPANSION_RATIO" not in rules and "TRIANGLE_E_EXPANDS" not in rules
    fact = rules["TRIANGLE_B_EXPANSION_RATIO"]
    assert fact.known_at == points[3].confirmed_at
    assert fact.evidence_bar_ids == tuple(bundle.raw_bars[j].bar_id for j in ends[:4])


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize(
    ("stage", "count"), [("C_DEVELOPING", 4), ("D_DEVELOPING", 5), ("E_DEVELOPING", 6)]
)
def test_typical_guide_only_renders_confirmed_legs_of_a_developing_expansion(side, stage, count):
    source, req, ends = _tape((100, 120, 96, 125, 84.4, 132), side)
    bundle, req, scales, points = _path(source, req, ends[:count], stage)
    variant, rules = _evaluate(bundle, points, side, stage)
    candidate = Candidate(
        TRIANGLE, points[:-1], points[-1], side, stage, tuple(rules.values()), (0.035,), variant
    )
    tree = build_structure(
        candidate,
        bundle.bars,
        scales,
        as_of=req.as_of,
        depth=0,
        budget=SearchBudget(200),
        classical=True,
        variant=variant,
        coordinate_id=bundle.provenance.price_coordinate_id,
        raw_bars=bundle.raw_bars,
        parent_path=_SLOT,
    )
    saved = WaveStructure.model_validate_json(tree.model_dump_json())
    lines = [line for line in structure_evidence(saved) if "扩散候选的已确认腿" in line]
    assert saved.nodes[0].stage != "COMPLETE"
    if stage == "C_DEVELOPING":
        assert not lines
    else:
        (guide,) = lines
        assert "B 1.2（常见带内）" in guide and "C 1.20833（常见带内）" in guide
        assert ("D 1.4（常见带外）" in guide) is (stage == "E_DEVELOPING")
        assert "E " not in guide and "仅供参考，不作淘汰" in guide
        bad = saved.nodes[0].model_copy(
            update={
                "rules": tuple(
                    row.model_copy(update={"status": "FAIL"})
                    if row.rule_id == "TRIANGLE_B_EXPANSION_RATIO"
                    else row
                    for row in saved.nodes[0].rules
                )
            }
        )
        assert triangle_expansion_line(bad) is None
