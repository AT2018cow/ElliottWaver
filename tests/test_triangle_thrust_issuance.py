"""Read a controlled, independently certified wave-4 proof through publication."""

from dataclasses import replace

import pytest

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.engine.hierarchical import build_structure, match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules
from elliottwaver.engine.parents import can_witness_parent, certify_parent_options, parent_contexts
from elliottwaver.engine.projector import project_completed_triangle
from elliottwaver.engine.templates import IMPULSE, TRIANGLE, ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import RelativeDegree, ScoreBreakdown, WaveLabel, WaveScenario
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.util import digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.chart_builder import build_plotly, render_html
from elliottwaver.visualization.report_formatter import markdown_report
from scripts._search_usability_worker import _candidate_diagnostics
from scripts.compare_search_usability import _decision_delta


def _tape():
    base = demo_bundle("SPX")
    prices = [88 + (-1) ** i * 0.07 for i in range(88)] + [83, 80]
    five = (0.29, 0.12, 0.75, 0.49, 1)
    three = (
        *(0.55 * n for n in five),
        *(0.55 - 0.2 * n for n in (0.55, 0.31, 1)),
        *(0.35 + 0.65 * n for n in five),
    )
    endpoints = [len(prices) - 1]
    for level, design in (
        (112, five),
        (95, three),
        (160, five),
        *((value, three) for value in (130, 147, 135, 144, 138)),
    ):
        last = prices[-1]
        prices.extend(round(last + (level - last) * f, 2) for f in design)
        endpoints.append(len(prices) - 1)
    prices.extend((140, 143, 145, 149, 156, 166, 170, 171))
    bars = tuple(
        b.model_copy(update=dict(open=p, high=p, low=p, close=p, observed_at=b.end_at))
        for b, p in zip(base.bars[: len(prices)], prices, strict=True)
    )
    return base.model_copy(
        update=dict(
            bars=bars,
            raw_bars=bars,
            as_of=bars[-1].end_at,
            provenance=base.provenance.model_copy(
                update=dict(
                    basis_date=bars[-1].session_date,
                    requested_end=bars[-1].session_date,
                )
            ),
        )
    ), tuple(endpoints)


def _certified_scenario(bundle, ends):
    bars = bundle.bars
    atr = calculate(bars).atr
    scales = (0.08, 0.8, 3.5)
    zz = tuple(extract(bars, atr, scale, prefix_availability=True) for scale in scales)
    pivots = {p.index: p for z in zz for p in z.confirmed}
    tip = next(z.tip for z in zz if z.tip is not None)
    scope = dict(
        as_of=bundle.as_of,
        coordinate_id=bundle.provenance.price_coordinate_id,
        depth=1,
        classical=True,
        raw_bars=bundle.raw_bars,
    )
    outer = tuple(pivots[i] for i in (*ends[:4], ends[-1]))
    ((variant, rules),) = candidate_rules(
        IMPULSE, (*outer, tip), bars, 1, "W5_DEVELOPING", 0.01, True, classical=True
    )
    parent = Candidate(IMPULSE, outer, tip, 1, "W5_DEVELOPING", rules, scales, variant)
    proof = build_structure(parent, bars, zz, budget=SearchBudget(2000), **scope)
    assert can_witness_parent(proof)

    tri = match_interval(
        outer[-2],
        outer[-1],
        ("TRIANGLE",),
        bars,
        zz,
        budget=SearchBudget(2000),
        required_layers=1,
        parent_path=(ParentSlot("IMPULSE", 4),),
        **scope,
    )
    assert tri.status == "VERIFIED"
    assert tuple(p.index for p in tri.points) == ends[3:]
    root, *descendants = proof.nodes
    (old_fourth,) = (leg for leg in root.child_links if leg.leg_number == 4)
    fourth = old_fourth.model_copy(
        update={
            "child_node_id": tri.structure.root_id,
            "relative_degree": RelativeDegree(known_at=proof_witness_at(nodes=tri.structure.nodes)),
        }
    )
    alternate = root.model_copy(
        update={
            "child_links": tuple(fourth if leg is old_fourth else leg for leg in root.child_links)
        }
    )
    retain = {node.node_id: node for node in (*descendants, *tri.structure.nodes)}
    nested = []
    unseen = [leg.child_node_id for leg in alternate.child_links if leg.child_node_id]
    while unseen:
        node = retain.pop(unseen.pop())
        nested.append(node)
        unseen.extend(leg.child_node_id for leg in node.child_links if leg.child_node_id)
    proof = proof.model_copy(update={"nodes": (alternate, *nested)})
    assert can_witness_parent(proof)
    child = Candidate(
        TRIANGLE,
        tri.points,
        tip,
        -1,
        "COMPLETE",
        tri.structure.nodes[0].rules,
        scales,
        tri.structure.nodes[0].variant,
    )
    options = parent_contexts((parent, child), "1d", classical=True)[child.key]
    links = certify_parent_options(child, options, {parent.key: proof})
    assert [
        (link.parent_pattern, link.wave_label) for link in links if link.status == "VERIFIED"
    ] == [("IMPULSE", "4")]
    scenario = WaveScenario(
        scenario_id=child.key,
        name="已证浪4三角形",
        pattern_type="TRIANGLE",
        variant=child.variant,
        pattern_direction="DOWN",
        next_leg_bias="UNKNOWN",
        stage="COMPLETE",
        parent_options=tuple(link.option() for link in links),
        rules=child.rules,
        score=ScoreBreakdown(quality_score=100, fit_score=1, coverage=1, evidence=()),
        structure=tri.structure,
        developing_tip=tip,
        completed_waves=tuple(
            WaveLabel(label=label, pivot=p) for label, p in zip("0ABCDE", tri.points, strict=True)
        ),
    )
    return scenario


def test_thrust_on_a_certified_triangle_survives_normal_outlook_and_report_archive(
    monkeypatch, tmp_path, capsys
):
    source, ends = _tape()
    settings = Settings(
        analysis={"engine_profile": "classical_v1", "scales": (0.08,), "top_k": 2},
        search={"max_expansions": 400},
        scoring={"min_quality": 0, "min_coverage": 0, "unclear_below": 0},
    )
    request = AnalysisRequest(
        symbol="SPX",
        as_of=source.as_of,
        mode="FROZEN_DATA_REPLAY",
        anchor=source.bars[ends[3]].session_date,
    )
    prepared = prepare_bundle(request, source)
    scenario = _certified_scenario(prepared, ends)
    evidence = build_classical_guidance(scenario, prepared, as_of=prepared.as_of)
    thrust = evidence.triangle_thrust
    assert thrust.reference_price == 155
    assert thrust.state == "EXTENSION_POSSIBLE"
    assert [event.kind for event in thrust.events] == [
        "BREAKOUT",
        "REFERENCE_TOUCH",
        "EXTENSION_CLOSE",
    ]
    projection = project_completed_triangle(
        evidence,
        prepared.bars,
        prepared.provenance.price_coordinate_id,
        prepared.as_of,
        prepared.instrument.tick_size,
        prepared.timeframe,
    )
    ranked_before_display = (scenario,)
    scenario = scenario.model_copy(
        update={
            "classical_guidance": evidence,
            "next_leg_bias": projection.advance_direction,
            "conditions": tuple(row.condition for row in projection.conditions),
            "target_zones": projection.zones,
        }
    )
    kwargs = {"status": "OK", "display_limit": 3}
    below = {**kwargs, **_candidate_diagnostics(ranked_before_display, (), prepared)}
    visible = {**kwargs, **_candidate_diagnostics(ranked_before_display, (scenario,), prepared)}
    assert projection.advance_direction == "UP"
    assert (
        below["qualified_by_direction"]
        == visible["qualified_by_direction"]
        == {"UP": [], "DOWN": [], "UNKNOWN": [scenario.scenario_id]}
    )
    assert below["qualified_verified_by_next_leg"] == visible["qualified_verified_by_next_leg"]
    pool_delta = _decision_delta(below, visible)
    assert not pool_delta["qualified_pool_changed"]
    assert pool_delta["qualified_pool"]["UP"]["gained_count"] == 0
    assert pool_delta["displayed_triangle_projection_changes"][0]["after"]["next_leg_bias"] == "UP"
    analyze = AnalysisService.analyze_with_context

    def publish_certified_partition(service, req, inputs, **kwargs):
        original = analyze(service, req, inputs, **kwargs)
        # Control only the selected alternative. The pivots, subdivision,
        # parent witness, projection, outlook and publisher above/below are real.
        result = original.result.model_copy(update={"status": "OK", "scenarios": (scenario,)})
        result = result.model_copy(
            update={
                "result_digest": digest(
                    result.model_dump(
                        mode="json", exclude={"run_id", "result_digest", "analyzed_at", "mode"}
                    )
                )
            }
        )
        return replace(
            original,
            result=result,
            qualified=(scenario,),
            ranked_before_display=ranked_before_display,
            projections={scenario.scenario_id: projection},
        )

    monkeypatch.setattr(AnalysisService, "analyze_with_context", publish_certified_partition)
    run = build_brief(request, source, settings, include_weekly=False, check_windows=False)
    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    brief, result = read_brief_report(archive)
    assert brief.cards[0].classical_guidance.triangle_thrust == thrust
    assert result.scenarios[0].classical_guidance.triangle_thrust == thrust
    (apex,) = (
        point
        for point in brief.cards[0].classical_guidance.triangle_apices
        if point.price_axis == "LINEAR"
    )
    # A 130@125→C 135@151 and B 147@138→D 144@164.
    assert apex.bar_index == pytest.approx(185.125)
    assert apex.price == pytest.approx(141.5625)
    assert apex.observed_through_bar == 185
    (marker,) = (
        trace
        for trace in build_plotly(result, prepared).data
        if trace.name == "G11 轨交点 (LINEAR)"
    )
    assert (marker.x[0], marker.y[0]) == (apex.bar_index, apex.price)
    (case,) = brief.outlook.cases
    assert case.advance_direction == "UP" and case.target_mode == "NONE"
    assert [item.role for item in case.conditions] == ["STAGE_EXIT"]
    assert all(event.state == "UNDEFINED" for event in case.events)
    render_brief(brief, result)
    svg = render_html(result, prepared, renderer="svg")
    assert "g11-apex-linear" in svg
    for text in (
        capsys.readouterr().out,
        (archive / "report.md").read_text(),
        (archive / "index.html").read_text(),
        markdown_report(result),
        svg,
    ):
        assert "仍可能延长" in text and "收盘突破 B–D 轨" in text
        assert "三角形轨交点" in text and "耗时对照" in text
