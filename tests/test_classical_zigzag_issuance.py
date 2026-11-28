"""Independent daily quote fixtures for the classical ABC grammar."""

from datetime import timedelta
from math import sqrt

import pytest
from test_classical_motive_boundaries import _source
from test_classical_root_interval_parity import _native_short_fifth

from elliottwaver.cli.console_render import render_result
from elliottwaver.engine.classical_guidance import build_classical_guidance, channel_price
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.matcher import SearchBudget, candidate_rules
from elliottwaver.engine.rules import SHORT_C_PROOF, SHORT_FIFTH_PROOF
from elliottwaver.engine.templates import ZIGZAG
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.brief_formatter import structure_evidence
from elliottwaver.visualization.brief_text import price_text, zigzag_c_evidence_line
from elliottwaver.visualization.chart_builder import guideline_traces
from elliottwaver.visualization.report_formatter import publish_report

_FIVE = (0.29, 0.12, 0.75, 0.49, 1)
_THREE = (0.61, 0.34, 1)


def _abc_fixture(
    direction,
    *,
    final=141,
    b=115,
    b_wick=False,
    inner_short=False,
    rich_inner=True,
    before=False,
    unsplit_c=False,
    a_only=False,
):
    prices = [75.0 if inner_short else 100.0]
    indices = [0]
    child = ()

    def draw(right, profile):
        a = prices[-1]
        prices.extend(round(a + (right - a) * frac, 2) for frac in profile)

    draw(130 if inner_short else 140, _FIVE)
    indices.append(len(prices) - 1)
    draw(100 if inner_short else b, _THREE)
    indices.append(len(prices) - 1)
    if inner_short:
        native, _, _, endpoints = _native_short_fifth(1)
        inside = [len(prices) - 1]
        for i, p in enumerate(endpoints[1:-1], 1):
            draw(native.bars[p].close, (_FIVE if i % 2 else _THREE) if rich_inner else (1,))
            inside.append(len(prices) - 1)
        prices.extend(row.close for row in native.bars[endpoints[-2] + 1 : endpoints[-1] + 1])
        inside.append(len(prices) - 1)
        child = tuple(inside)
    else:
        draw(final, (0.2, 0.4, 0.6, 0.8, 1) if unsplit_c else _FIVE)
    indices.append(len(prices) - 1)
    prices.append(prices[-1] - 10)

    def quote(value):
        return round(value if direction > 0 else 350 - value, 2)

    source, request, base, native = _source(tuple(map(quote, prices)), direction)
    anchors = tuple(native[i] for i in indices)
    if b_wick:
        bars = list(source.raw_bars)
        wick_index = anchors[1] + 1
        bars[wick_index] = bars[wick_index].model_copy(
            update={"low" if direction > 0 else "high": quote(99.99)}
        )
        source = source.model_copy(update={"raw_bars": tuple(bars), "bars": tuple(bars)})
    if before or a_only:
        cutoff = anchors[1] + 1 if a_only else anchors[-1]
        request = request.model_copy(update={"as_of": source.bars[cutoff].usable_at})
    base = base.model_copy(
        update={
            "search": base.search.model_copy(
                update={"max_bridge_intervals": 21, "max_expansions": 42000, "max_subwave_depth": 2}
            ),
            "analysis": base.analysis.model_copy(
                update={"scales": (0.04, 0.8, 2.5, 4.5), "min_anchor_bars": 6}
            ),
        }
    )
    return prepare_bundle(request, source), request, base, anchors, tuple(native[i] for i in child)


def _find(scenarios, expected):
    return tuple(
        item
        for item in scenarios
        if item.pattern_type == "ZIGZAG_ABC"
        and item.stage == "COMPLETE"
        and tuple(w.pivot.index for w in item.completed_waves) == expected
    )


def _witnessed(ctx):
    return {p.index: p for z in reversed(ctx.zigzags) for p in z.confirmed}


def _interval(inputs, ctx, expected, *, kind="ZIGZAG_ABC", layers=2):
    bundle, req = inputs[:2]
    points = _witnessed(ctx)
    budget = SearchBudget(42000)
    result = match_interval(
        points[expected[0]],
        points[expected[-1]],
        (kind,),
        bundle.bars,
        ctx.zigzags,
        as_of=req.as_of,
        depth=max(layers, 1),
        budget=budget,
        classical=True,
        raw_bars=bundle.raw_bars,
        coordinate_id=bundle.provenance.price_coordinate_id,
        required_layers=layers if layers > 1 else 0,
    )
    assert not budget.truncated
    return result


def _read_analysis(inputs, context, root):
    folder = publish_report(context.result, inputs[0], root, formats=("md",))
    readback = AnalysisResult.model_validate_json((folder / "analysis.json").read_text())
    assert readback.scenarios == context.result.scenarios
    return readback, (folder / "report.md").read_text()


def _leg_nodes(structure):
    root, *children = structure.nodes
    index = {node.node_id: node for node in children}
    assert all(leg.status == "VERIFIED" for leg in root.child_links)
    return {leg.wave_label: index[leg.child_node_id] for leg in root.child_links}


@pytest.mark.parametrize("direction", (1, -1))
def test_zigzag_channel_issues_real_0_b_and_a_anchors_on_both_price_axes(direction, tmp_path):
    inputs = _abc_fixture(direction, final=145)
    bundle, req, settings, expected, _ = inputs
    rows = tuple(
        bar.model_copy(update={"volume": 1000 + i}) for i, bar in enumerate(bundle.raw_bars)
    )
    bundle = bundle.model_copy(
        update={
            "bars": rows,
            "raw_bars": rows,
            "provenance": bundle.provenance.model_copy(
                update={"volume_unit": "index_volume", "volume_comparable": True}
            ),
        }
    )
    context = AnalysisService(settings).analyze_with_context(req, bundle)
    result, text = _read_analysis((bundle, *inputs[1:]), context, tmp_path)
    (issued,) = _find(result.scenarios, expected)
    guide = issued.classical_guidance
    assert [(leg.pattern, leg.label) for leg in guide.leg_character] == [
        ("ZIGZAG_ABC", label) for label in "ABC"
    ]
    # ABC lengths are 5, 3, 5. Centre medians are the third, second and third bars.
    for leg, i in zip(
        guide.leg_character, (expected[0] + 3, expected[1] + 2, expected[2] + 3), strict=True
    ):
        sample = leg.native_volume.sample
        assert sample.value == 1000 + i and sample.trading_minutes == 1170
        assert sample.bar_ids == tuple(p.bar_id for p in rows[i - 1 : i + 2])
    assert not guide.character_comparisons
    assert "B 浪（逆向回抽）" in text and "C 浪中段原生量" in text
    rows = issued.classical_guidance.channels
    linear, logarithmic = rows
    assert (linear.clause, linear.role, linear.axis, logarithmic.axis) == (
        "G08",
        "CORRECTION",
        "LINEAR",
        "LOG",
    )
    o, a, b, _ = expected
    for line in rows:
        assert tuple(
            (part.bar_index, part.bar_id) for part in (line.left, line.right, line.parallel)
        ) == (
            (o, bundle.raw_bars[o].bar_id),
            (b, bundle.raw_bars[b].bar_id),
            (a, bundle.raw_bars[a].bar_id),
        )
        assert line.known_at == issued.completed_waves[2].pivot.confirmed_at
    p0, pa, pb = (bundle.bars[i].close for i in (o, a, b))
    # Eight bars from the origin to B. At B's own coordinate the parallel
    # already advanced three bars from A. The log midpoint is geometric.
    assert b - o == 8 and b - a == 3
    assert channel_price(linear, b, parallel=True) == pa + 3 * (pb - p0) / 8
    assert channel_price(logarithmic, o + 4) == pytest.approx(sqrt(p0 * pb))
    assert channel_price(logarithmic, b, parallel=True) == pytest.approx(pa * (pb / p0) ** (3 / 8))
    assert (
        channel_price(logarithmic.model_copy(update={"parallel": None}), b, parallel=True) is None
    )
    before = build_classical_guidance(
        issued, bundle, as_of=linear.known_at - timedelta(microseconds=1)
    )
    assert not before.channels
    off_config = settings.model_copy(
        update={
            "classical_guidance": settings.classical_guidance.model_copy(
                update={"disabled": ("G08",)}
            )
        }
    )
    off_context = AnalysisService(off_config).analyze_with_context(req, bundle)
    (without,) = _find(off_context.result.scenarios, expected)
    assert not without.classical_guidance.channels
    assert (without.rules, without.conditions, without.target_zones) == (
        issued.rules,
        issued.conditions,
        issued.target_zones,
    )
    traces = tuple(guideline_traces(issued, bundle.bars))
    assert len(traces) == 4 and all(start >= b for _, (start, *_), _, _ in traces)
    assert any("G08 CORRECTION 半对数" in name for name, *_ in traces)


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(("final", "short"), ((139.99, True), (140, True), (140.01, False)))
def test_actual_short_c_compares_to_a_and_has_a_separate_normal_fifth(
    direction, final, short, tmp_path, capsys
):
    inputs = _abc_fixture(direction, final=final)
    bundle, req, base, points, _ = inputs
    ctx = AnalysisService(base).analyze_with_context(req, bundle)
    assert not ctx.result.diagnostics.search_truncated
    report, markdown = _read_analysis(inputs, ctx, tmp_path)
    (issued,) = _find(report.scenarios, points)
    match = _interval(inputs, ctx, points)
    assert match.status == "VERIFIED" and tuple(p.index for p in match.points) == points
    assert match.verified_layers >= 2
    root = issued.structure.nodes[0]
    assert issued.variant == root.variant == ("SHORT_C_ZIGZAG" if short else None)
    children = _leg_nodes(issued.structure)
    assert [children[letter].pattern_type for letter in ("A", "B", "C")] == [
        "IMPULSE",
        "ZIGZAG_ABC",
        "IMPULSE",
    ]
    assert all(
        (children[label].points[0], children[label].points[-1]) == tuple(root.points[i : i + 2])
        for i, label in enumerate(("A", "B", "C"))
    )
    c = children["C"]
    assert c.fifth_ending == "PROGRESS" and not any(r.rule_id == SHORT_FIFTH_PROOF for r in c.rules)
    assert direction * (c.points[5].pivot.price - c.points[3].pivot.price) > 0
    assert [p.bar_id for p in root.points] == [bundle.raw_bars[i].bar_id for i in points]

    rules = {rule.rule_id: rule for rule in root.rules}
    if short:
        assert rules[SHORT_C_PROOF].status == "PASS" and root.status == "VERIFIED"
        assert rules[SHORT_C_PROOF].explanation_node_id == c.node_id
        assert rules[SHORT_C_PROOF].known_at == bundle.bars[points[-1] + 1].usable_at
    else:
        assert SHORT_C_PROOF not in rules and rules["C_PROGRESS"].status == "PASS"
    a_text, c_text = (price_text(bundle.bars[i].close) for i in (points[1], points[3]))
    label = "锯齿短 C" if short else "锯齿 C 正常推进"
    assert f"{label} · C 终点 {c_text} {'未越过' if short else '越过'} A 终点 {a_text}" in markdown
    render_result(report)
    assert label in capsys.readouterr().out


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(
    ("b", "wick", "pass_guard"), ((100, False, True), (99.99, False, False), (100, True, False))
)
def test_b_touch_and_raw_b_break_are_distinct_in_the_same_requested_count(
    direction, b, wick, pass_guard, tmp_path
):
    inputs = _abc_fixture(direction, final=141, b=b, b_wick=wick)
    bundle, req, base, anchors, _ = inputs
    ctx = AnalysisService(base).analyze_with_context(req, bundle)
    assert not ctx.result.diagnostics.search_truncated
    result, _ = _read_analysis(inputs, ctx, tmp_path)
    present = _find(result.scenarios, anchors)
    assert bool(present) == pass_guard
    native = _witnessed(ctx)
    points = tuple(native[i] for i in anchors)
    ((_, rules),) = candidate_rules(
        ZIGZAG,
        points,
        bundle.bars,
        direction,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        evidence_bars=bundle.raw_bars,
    )
    guard = next(r for r in rules if r.rule_id == "ZIGZAG_B_ORIGIN")
    bound = 100 if direction > 0 else 250
    extreme = bound if pass_guard else bound - direction * 0.01
    i = anchors[1] + 1 if wick else anchors[2]
    assert (guard.status, guard.observed, guard.boundary) == (
        "PASS" if pass_guard else "FAIL",
        direction * extreme,
        direction * bound,
    )
    assert guard.evidence_bar_ids == (bundle.raw_bars[i].bar_id,)
    if wick:
        assert (points[2].price, bundle.raw_bars[i].close) != (extreme, extreme)
        assert points[2].price == bound
    interval = _interval(inputs, ctx, anchors)
    if pass_guard:
        assert interval.status == "VERIFIED" and tuple(p.index for p in interval.points) == anchors
        assert next(r for r in present[0].rules if r.rule_id == guard.rule_id) == guard
    else:
        assert interval.status != "VERIFIED" or tuple(p.index for p in interval.points) != anchors


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("state", ("only-a", "c-unconfirmed", "c-unsplit"))
def test_motive_a_and_a_short_endpoint_cannot_certify_a_complete_short_zigzag(
    direction, state, tmp_path
):
    inputs = _abc_fixture(
        direction,
        final=139.99,
        a_only=state == "only-a",
        before=state == "c-unconfirmed",
        unsplit_c=state == "c-unsplit",
    )
    bundle, req, base, anchors, _ = inputs
    ctx = AnalysisService(base).analyze_with_context(req, bundle)
    assert not ctx.result.diagnostics.search_truncated
    report, _ = _read_analysis(inputs, ctx, tmp_path)
    a = _interval(inputs, ctx, anchors[:2], kind="IMPULSE", layers=1)
    assert a.status == "VERIFIED" and len(a.points) == 6
    if state in {"only-a", "c-unconfirmed"}:
        assert not _find(report.scenarios, anchors) and anchors[-1] not in _witnessed(ctx)
        return
    interval = _interval(inputs, ctx, anchors)
    assert interval.status != "VERIFIED" or tuple(p.index for p in interval.points) != anchors
    for scenario in _find(report.scenarios, anchors):
        node = scenario.structure.nodes[0]
        assert scenario.variant != "SHORT_C_ZIGZAG" and zigzag_c_evidence_line(node) is None
        assert not any(
            rule.rule_id == SHORT_C_PROOF and rule.status == "PASS" for rule in node.rules
        )
        if node.variant == "SHORT_C_ZIGZAG":
            assert "短 C 锯齿轮廓（5-3-5 待证）" in "\n".join(
                structure_evidence(scenario.structure)
            )


@pytest.mark.parametrize("direction", (1, -1))
def test_a_normally_advancing_c_can_contain_its_own_truncated_fifth(direction, tmp_path):
    inputs = _abc_fixture(direction, inner_short=True)
    bundle, req, options, outer, inside = inputs
    policy = options.model_copy(
        update={
            "search": options.search.model_copy(
                update={"max_subwave_depth": 1, "max_expansions": 110000}
            )
        }
    )
    ctx = AnalysisService(policy).analyze_with_context(req, bundle)
    report, markdown = _read_analysis(inputs, ctx, tmp_path)
    (issued,) = _find(report.scenarios, outer)
    assert issued.structure.status == "VERIFIED" and issued.variant is None
    root = issued.structure.nodes[0]
    c = _leg_nodes(issued.structure)["C"]
    assert (
        c.status == "VERIFIED" and c.variant == "TRUNCATED_FIFTH" and c.fifth_ending == "TRUNCATED"
    )
    assert [p.bar_id for p in c.points] == [bundle.raw_bars[i].bar_id for i in inside]
    by_id = {rule.rule_id: rule for rule in root.rules}
    assert by_id["C_PROGRESS"].status == "PASS" and SHORT_C_PROOF not in by_id
    excursion = by_id["SEGMENT_EXTREMA_3"]
    assert excursion.status == "PASS" and excursion.explanation_node_id == c.node_id
    assert excursion.evidence_bar_ids == (bundle.raw_bars[inside[3]].bar_id,)
    assert direction * (root.points[3].pivot.price - root.points[1].pivot.price) > 0
    assert direction * (c.points[5].pivot.price - c.points[3].pivot.price) < 0
    interval = _interval(inputs, ctx, outer)
    assert interval.status == "VERIFIED" and tuple(p.index for p in interval.points) == outer
    assert _leg_nodes(interval.structure)["C"].fifth_ending == "TRUNCATED"
    assert SHORT_C_PROOF not in {r.rule_id for r in interval.rules}
    assert "锯齿 C 正常推进" in markdown and "普通推动第五浪截短" in markdown
    assert all("锯齿短 C ·" not in row for row in structure_evidence(issued.structure))


@pytest.mark.parametrize("direction", (1, -1))
def test_an_unproved_c_excursion_does_not_get_verified_from_its_outline(direction):
    inputs = _abc_fixture(direction, inner_short=True, rich_inner=False)
    bundle, req, options, outer, _ = inputs
    ctx = AnalysisService(options).analyze_with_context(req, bundle)
    (outline,) = _find(ctx.qualified, outer)
    assert outline.structure.status == "PENDING" and outline.variant is None
    c = next(link for link in outline.structure.nodes[0].child_links if link.wave_label == "C")
    assert (c.status, c.reason_code) == ("PENDING", "ORTHODOX_ENDPOINT_UNEXPLAINED")
    assert zigzag_c_evidence_line(outline.structure.nodes[0]) is None
    interval = _interval(inputs, ctx, outer)
    assert (interval.status, interval.reason_code) == ("PENDING", "ORTHODOX_ENDPOINT_UNEXPLAINED")


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("wick", (False, True), ids=("exact-touch", "interior-wick-breach"))
def test_b_floor_uses_the_same_limit_before_c_exists(direction, wick):
    full, request, base, anchors, _ = _abc_fixture(direction, b=100, b_wick=wick)
    request = request.model_copy(update={"as_of": full.bars[anchors[2]].usable_at})
    source = prepare_bundle(request, full)
    ctx = AnalysisService(base).analyze_with_context(request, source)
    assert not ctx.result.diagnostics.search_truncated and len(source.bars) == anchors[2] + 1
    candidates = [
        scenario
        for scenario in ctx.qualified
        if scenario.pattern_type == "ZIGZAG_ABC"
        and scenario.stage == "B_DEVELOPING"
        and tuple(p.pivot.index for p in scenario.completed_waves) == anchors[:2]
    ]
    assert bool(candidates) is not wick
    if not wick:
        quote = 100 if direction > 0 else 250
        for scenario in candidates:
            rule = next(r for r in scenario.rules if r.rule_id == "ZIGZAG_B_ORIGIN")
            assert (rule.status, rule.observed, rule.boundary) == (
                "PASS",
                direction * quote,
                direction * quote,
            )
            assert rule.evidence_bar_ids == (source.raw_bars[anchors[2]].bar_id,)
            assert rule.known_at <= request.as_of
