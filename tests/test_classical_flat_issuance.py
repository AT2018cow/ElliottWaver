"""Real quote paths for the classical platform boundaries and report measurements."""

from fractions import Fraction

import pytest
from pydantic import ValidationError
from test_classical_motive_boundaries import _source
from test_classical_running_flat import _FIVE, _ZIGZAG, _append
from test_period_triangle_thrust import period_triangle_tape

from elliottwaver.cli.console_render import render_result
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget, candidate_rules
from elliottwaver.engine.rules import RUNNING_FLAT_PROOF
from elliottwaver.engine.templates import FLAT, ParentSlot, allowed_child_templates_classical
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import AnalysisResult, StructureNode
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.brief_text import flat_endpoint_line
from elliottwaver.visualization.report_formatter import publish_report

_THREE = (0.61, 0.34, 1)


def _flat_fixture(
    direction,
    b,
    c,
    *,
    a=140,
    rich=False,
    before=False,
    tail=8,
    scale=(0.035, 0.8, 3.5),
    bridge=21,
    depth=1,
):
    values = [100]
    correction = _ZIGZAG if rich else _THREE
    anchors = (
        0,
        _append(values, a, correction),
        _append(values, b, correction),
        _append(values, c, _FIVE),
    )
    values.append(c - tail)
    if direction < 0:
        values = [round(350 - value, 2) for value in values]
    raw, request, settings, native = _source(values, direction)
    expected = tuple(native[i] for i in anchors)
    if before:
        request = request.model_copy(update={"as_of": raw.bars[expected[-2]].usable_at})
    cfg = settings.model_copy(
        update={
            "analysis": settings.analysis.model_copy(
                update={"scales": scale, "min_anchor_bars": 6}
            ),
            "search": settings.search.model_copy(
                update={
                    "max_expansions": 42000,
                    "max_bridge_intervals": bridge,
                    "max_subwave_depth": depth,
                }
            ),
        }
    )
    return prepare_bundle(request, raw), request, cfg, expected


def _exact(scenarios, expected):
    return tuple(
        s
        for s in scenarios
        if s.pattern_type == "FLAT"
        and s.stage == "COMPLETE"
        and tuple(w.pivot.index for w in s.completed_waves) == expected
    )


def _actual(ctx):
    return {p.index: p for zz in reversed(ctx.zigzags) for p in zz.confirmed}


def _study(inputs):
    source, request, config, expected = inputs
    ctx = AnalysisService(config).analyze_with_context(request, source)
    assert not ctx.result.diagnostics.search_truncated
    return ctx


def _readback(inputs, ctx, tmp_path):
    archived = publish_report(ctx.result, inputs[0], tmp_path, formats=("md",))
    report = AnalysisResult.model_validate_json((archived / "analysis.json").read_text())
    assert ctx.result.scenarios == report.scenarios
    return report, (archived / "report.md").read_text()


def _flat_interval(inputs, ctx):
    source, request, config, expected = inputs
    confirmed = _actual(ctx)
    budget = SearchBudget(42000)
    proof = match_interval(
        confirmed[expected[0]],
        confirmed[expected[-1]],
        ("FLAT",),
        source.bars,
        ctx.zigzags,
        depth=2,
        required_layers=2,
        budget=budget,
        as_of=request.as_of,
        classical=True,
        raw_bars=source.raw_bars,
        coordinate_id=source.provenance.price_coordinate_id,
    )
    assert not budget.truncated
    return proof


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(
    ("a", "b", "c", "variant"),
    (
        (140, 104, 140, "REGULAR_FLAT"),
        (140, 103.99, 140, "REGULAR_FLAT"),
        (140, 98.01, 141, "REGULAR_FLAT"),
        (140, 98, 141, "REGULAR_FLAT"),
        (140, 97.99, 141, "EXPANDED_FLAT"),
        (140, 100.01, 140, "REGULAR_FLAT"),
        (140, 100, 140, "REGULAR_FLAT"),
        (140, 103, 153, None),
        (140.04, 103, 130.03, "REGULAR_FLAT"),
        (140.04, 103, 130.02, None),
    ),
    ids=(
        "floor-90",
        "above-floor-90",
        "below-105",
        "exact-105",
        "past-105",
        "below-100",
        "exact-100",
        "far-c",
        "at-near-band",
        "outside-near-band",
    ),
)
def test_flat_platform_bounds_and_c_distance_survive_real_analysis_and_archive(
    direction, a, b, c, variant, tmp_path, capsys
):
    inputs = _flat_fixture(direction, b, c, a=a)
    source, request, config, ends = inputs
    ctx = _study(inputs)
    archive, md = _readback(inputs, ctx, tmp_path)
    (candidate,) = _exact(archive.scenarios, ends)
    root = candidate.structure.nodes[0]
    assert candidate.variant == root.variant == variant and root.status == "VERIFIED"
    match = _flat_interval(inputs, ctx)
    assert match.status == "VERIFIED" and tuple(p.index for p in match.points) == ends
    assert match.variant == variant and match.verified_layers >= 2
    nodes = {child.node_id: child for child in candidate.structure.nodes[1:]}
    entries = [nodes[leg.child_node_id] for leg in root.child_links]
    assert [e.pattern_type for e in entries] == ["ZIGZAG_ABC", "ZIGZAG_ABC", "IMPULSE"]
    assert all(
        (e.points[0], e.points[-1]) == tuple(root.points[i : i + 2]) for i, e in enumerate(entries)
    )
    assert root.flat_endpoints is not None
    b_ratio = (Fraction(str(a)) - Fraction(str(b))) / (Fraction(str(a)) - 100)
    distance = abs(Fraction(str(c)) - Fraction(str(a))) / (Fraction(str(a)) - 100)
    fact = root.flat_endpoints
    c_multiple, b_multiple = candidate.classical_guidance.multiples
    assert b_multiple.method == "flat_b_vs_a" and b_multiple.ratio == float(b_ratio)
    c_span = (Fraction(str(c)) - Fraction(str(b))) / (Fraction(str(a)) - 100)
    assert c_multiple.ratio == float(c_span) and c_multiple.source_group == b_multiple.source_group
    assert c_multiple.references == {"REGULAR_FLAT": (1,), "EXPANDED_FLAT": (1.618, 2.618)}.get(
        variant, ()
    )
    assert tuple(x.bar_id for x in (*c_multiple.base, *c_multiple.compared)) == tuple(
        source.raw_bars[i].bar_id for i in ends
    )
    assert (fact.b_retracement, fact.c_distance_ratio) == (float(b_ratio), float(distance))
    assert fact.known_at == source.bars[ends[-1] + 1].usable_at
    assert fact.bar_ids == tuple(source.raw_bars[i].bar_id for i in ends)
    assert match.structure.nodes[0].flat_endpoints == fact
    label = f"C 与 A 的终点偏离占 A 浪 {float(distance) * 100:.6g}%"
    assert label in md and "不作淘汰" in md
    if a == 140 and c == 153:
        assert distance == Fraction(13, 40) and candidate.variant is None
        render_result(archive)
        assert label in capsys.readouterr().out
        forged = root.model_dump(mode="json")
        forged["flat_endpoints"]["c_distance_ratio"] = 0.1
        with pytest.raises(ValidationError, match="four confirmed endpoints"):
            StructureNode.model_validate(forged)


@pytest.mark.parametrize("direction", (1, -1))
def test_incomplete_b_under_90_waits_but_the_completed_shape_is_rejected(direction, tmp_path):
    inputs = _flat_fixture(direction, 104.01, 140)
    source, req, base, ends = inputs
    full = _study(inputs)
    archive, _ = _readback(inputs, full, tmp_path)
    assert not _exact(archive.scenarios, ends)
    points = _actual(full)
    ((_, guards),) = candidate_rules(
        FLAT,
        tuple(points[i] for i in ends),
        source.bars,
        direction,
        "COMPLETE",
        0.01,
        True,
        classical=True,
    )
    rule = next(r for r in guards if r.rule_id == "B_DEEP")
    assert rule.status == "FAIL" and rule.observed == pytest.approx(35.99) and rule.boundary == 36
    interval = _flat_interval(inputs, full)
    assert interval.status != "VERIFIED" or tuple(p.index for p in interval.points) != ends

    prefix = _flat_fixture(direction, 104.01, 140, before=True)
    past = _study(prefix)
    b_candidates = [
        s
        for s in past.qualified
        if s.pattern_type == "FLAT"
        and s.stage == "B_DEVELOPING"
        and tuple(w.pivot.index for w in s.completed_waves) == ends[:2]
    ]
    assert b_candidates
    for candidate in b_candidates:
        assert next(r for r in candidate.rules if r.rule_id == "B_DEEP").status == "PENDING"
        assert candidate.structure.nodes[0].flat_endpoints is None


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(
    ("b", "c", "low"), ((99.99, 140, 0.00025), (98, 127, 0.05), (97.99, 127, 0.05025))
)
def test_classical_running_flat_needs_its_subwaves_not_a_large_absolute_overshoot(
    direction, b, c, low, tmp_path
):
    inputs = _flat_fixture(direction, b, c, rich=True, scale=(0.08,), bridge=13, depth=0)
    source, req, base, ends = inputs
    ctx = _study(inputs)
    (scoped,) = _exact(ctx.qualified, ends)
    root = scoped.structure.nodes[0]
    assert (
        scoped.variant == "RUNNING_FLAT" and root.status == "VERIFIED" and root.requested_depth == 0
    )
    by_id = {r.rule_id: r for r in root.rules}
    assert by_id[RUNNING_FLAT_PROOF].status == "PASS"
    assert by_id[RUNNING_FLAT_PROOF].evidence_bar_ids == tuple(
        source.raw_bars[i].bar_id for i in ends
    )
    assert root.flat_endpoints.b_retracement - 1 == pytest.approx(low)
    assert low < 0.10
    exact = _flat_interval(inputs, ctx)
    assert exact.status == "VERIFIED" and exact.variant == "RUNNING_FLAT"
    assert tuple(p.index for p in exact.points) == ends and exact.verified_layers >= 2
    line = flat_endpoint_line(root)
    assert f"B 超出 A 起点 {low * 100:.6g}%" in line and "顺势 3-3-5 已验证" in line
    if b == 99.99:
        report, text = _readback(inputs, ctx, tmp_path)
        (issued,) = _exact(report.scenarios, ends)
        assert issued.structure.nodes[0].flat_endpoints == root.flat_endpoints
        assert line in text
    else:
        assert "32.5%" in line and "不作淘汰" in line


def test_a_native_triangle_proof_can_fill_flat_b_but_not_flat_a():
    source, ends = period_triangle_tape()
    req = AnalysisRequest(symbol="SPX", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
    bundle = prepare_bundle(req, source)
    atr = calculate(bundle.bars).atr
    zz = tuple(
        extract(bundle.bars, atr, scale, prefix_availability=True) for scale in (0.12, 0.85, 2.0)
    )
    confirmed = {p.index: p for scale in reversed(zz) for p in scale.confirmed}
    native = ends[3:]
    left, right = (confirmed[i] for i in (native[0], native[-1]))

    def place(leg):
        parent = ParentSlot("FLAT", leg)
        triangle_roles = tuple(
            p for p in allowed_child_templates_classical(parent) if p == "TRIANGLE"
        )
        budget = SearchBudget(50000)
        proof = match_interval(
            left,
            right,
            triangle_roles,
            bundle.bars,
            zz,
            as_of=req.as_of,
            depth=2,
            budget=budget,
            classical=True,
            raw_bars=bundle.raw_bars,
            parent_path=(parent,),
        )
        assert not budget.truncated
        return proof

    good = place(2)
    assert good.status == "VERIFIED" and good.template == "TRIANGLE"
    assert tuple(p.index for p in good.points) == native
    bad = place(1)
    assert (bad.status, bad.reason_code) == ("UNRESOLVED", "NO_ALLOWED_TEMPLATE")


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(("c", "variant"), ((150.05, "REGULAR_FLAT"), (150.06, None)))
def test_near_band_uses_decimal_quotes_even_above_a(direction, c, variant):
    # (150.05 - 140.04) / (140.04 - 100) is exactly 1/4. The
    # subtraction on unnormalised binary floats falls on the wrong side.
    inputs = _flat_fixture(direction, 103, c, a=140.04)
    ctx = _study(inputs)
    (candidate,) = _exact(ctx.qualified, inputs[-1])
    assert candidate.variant == variant and candidate.structure.status == "VERIFIED"
    witness = candidate.structure.nodes[0].flat_endpoints
    ratio = (Fraction(str(c)) - Fraction("140.04")) / Fraction("40.04")
    assert witness.c_distance_ratio == float(ratio)
    assert (ratio <= Fraction(1, 4)) == (variant == "REGULAR_FLAT")
    interval = _flat_interval(inputs, ctx)
    assert interval.status == "VERIFIED" and interval.variant == variant
    assert interval.structure.nodes[0].flat_endpoints == witness
