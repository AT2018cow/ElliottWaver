"""Price-led reference bands, separate from the validity of each count."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_classical_alternation import _exact, _guide_rows, _read, _tape
from test_classical_diagonal_boundaries import _ZIGZAG
from test_classical_motive_boundaries import _pivots
from test_compound_capacity import _FIVE, _segment

from elliottwaver.brief import build_brief
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.engine.hierarchical import build_structure, match_interval
from elliottwaver.engine.leading_retracement import attach_leading_wave2_evidence
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules
from elliottwaver.engine.templates import IMPULSE, ZIGZAG, ParentSlot
from elliottwaver.schemas.brief import BriefCard
from elliottwaver.schemas.wave import (
    RelativeDegree,
    ScoreBreakdown,
    WaveLabel,
    WaveScenario,
    WaveStructure,
    orthodox_excursion_witness,
)
from elliottwaver.service import AnalysisService
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.brief_text import correction_ratio_lines
from elliottwaver.visualization.chart_builder import render_html
from elliottwaver.visualization.report_formatter import publish_report


def _segments(start, ends, profile):
    prices = [start]
    for end in ends:
        _segment(prices, end, profile)
    return prices[1:]


def _fixed_candidate(prepared, req, cfg, ends, direction, template, preferred):
    """Probe a separately selected partition of real, confirmed pivots."""
    context = AnalysisService(cfg).analyze_with_context(req, prepared)
    points = _pivots(context, *ends)
    ((variant, rules),) = candidate_rules(
        template,
        points,
        prepared.bars,
        direction,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        evidence_bars=prepared.raw_bars,
    )
    assert all(r.status != "FAIL" for r in rules)
    candidate = Candidate(
        template, points, points[-1], direction, "COMPLETE", rules, (0.035,), variant
    )
    inputs = dict(
        as_of=req.as_of,
        coordinate_id=prepared.provenance.price_coordinate_id,
        depth=2,
        classical=True,
        raw_bars=prepared.raw_bars,
    )
    tree = build_structure(
        candidate,
        prepared.bars,
        context.zigzags,
        budget=SearchBudget(12000),
        variant=variant,
        **inputs,
    )
    certified = {}
    for leg, child_pattern in preferred.items():
        original = {rule.rule_id: rule for rule in candidate.rules}
        envelope = f"SEGMENT_EXTREMA_{leg}"
        mandatory = envelope in original and original[envelope].status == "PENDING"
        exact = match_interval(
            points[leg - 1],
            points[leg],
            (child_pattern,),
            prepared.bars,
            context.zigzags,
            budget=SearchBudget(4000),
            parent_path=(ParentSlot(template.name, leg),),
            required_layers=int(mandatory),
            **inputs,
        )
        assert (
            exact.status == "VERIFIED" and exact.structure is not None and not exact.search_limited
        )
        root, *other = tree.nodes
        links = list(root.child_links)
        old = links[leg - 1]
        owner = exact.structure.nodes[0]
        certified[leg] = owner
        assert (owner.points[0].point_id, owner.points[-1].point_id) == (old.left_id, old.right_id)
        clock = RelativeDegree(known_at=proof_witness_at(nodes=exact.structure.nodes))
        links[leg - 1] = old.model_copy(
            update={
                "child_node_id": owner.node_id,
                "relative_degree": clock,
                "reason_code": exact.reason_code,
                "status": "VERIFIED",
                "failed_rule_ids": (),
            }
        )
        nodes = {n.node_id: n for n in other}
        obsolete = {old.child_node_id} if old.child_node_id is not None else set()
        pending = list(obsolete)
        while pending:
            for link in nodes[pending.pop()].child_links:
                if link.child_node_id is not None and link.child_node_id not in obsolete:
                    obsolete.add(link.child_node_id)
                    pending.append(link.child_node_id)
        root_rules = root.rules
        if mandatory:
            # The selected alternate must itself expose the raw excursions.
            # A proof owned by the replaced child cannot survive this rewire.
            constraint = original[envelope]
            assert orthodox_excursion_witness(
                constraint, points[leg - 1], points[leg], exact.structure.nodes
            )
            proof = constraint.model_copy(
                update={
                    "status": "PASS",
                    "explanation_node_id": owner.node_id,
                    "known_at": max(constraint.known_at, clock.known_at),
                    "reason": "子浪划分解释了正统端点包络外的行情",
                }
            )
            root_rules = tuple(proof if rule.rule_id == envelope else rule for rule in root_rules)
        root = root.model_copy(update={"child_links": tuple(links), "rules": root_rules})
        values = tree.model_dump(mode="python")
        values["nodes"] = (
            root,
            *(n for n in other if n.node_id not in obsolete),
            *exact.structure.nodes,
        )
        tree = WaveStructure.model_validate(values)
    scenario = WaveScenario(
        scenario_id=candidate.key,
        name=template.name,
        pattern_type=template.name,
        pattern_direction="UP" if direction > 0 else "DOWN",
        next_leg_bias="UNKNOWN",
        stage="COMPLETE",
        completed_waves=tuple(
            WaveLabel(label=n, pivot=p) for n, p in zip(template.labels, points, strict=True)
        ),
        developing_tip=points[-1],
        rules=root.rules,
        structure=tree,
        score=ScoreBreakdown(quality_score=0, fit_score=0, coverage=0, evidence=()),
    )
    return scenario, certified


@pytest.mark.parametrize("direction", (1, -1))
def test_daily_zigzag_b_uses_confirmed_child_not_a_future_link(direction, tmp_path):
    prepared, req, cfg, ends = _tape(
        (_segments(100, (140,), _FIVE), (118, 139, 115), _segments(115, (150,), _FIVE)),
        direction,
    )
    result = AnalysisService(cfg).analyze_with_context(req, prepared).result
    folder = publish_report(result, prepared, tmp_path, formats=("md",))
    scenario = _exact(_read(folder), "ZIGZAG_ABC", ends)
    row = _guide_rows(scenario.classical_guidance, "G16")["b_retraces_a"]
    assert (row.numerator, row.denominator, row.value) == (25, 40, 0.625)
    assert row.expected_band == (0.5, 0.79)
    assert len(row.bar_ids) == 5 and row.bar_ids[:3] == tuple(
        prepared.raw_bars[i].bar_id for i in ends[:3]
    )
    printed = "锯齿 B 为已证锯齿 · 实际回撤 62.50% · 常见带 50%–79% · 不作为硬规则"
    assert printed in (folder / "report.md").read_text()
    if direction == 1:
        assert printed in render_html(result, prepared, renderer="plotly")

    tree = scenario.structure
    root, *other = tree.nodes
    b_link = root.child_links[1]
    delayed = req.as_of + timedelta(seconds=1)
    link = b_link.model_copy(
        update={"relative_degree": b_link.relative_degree.model_copy(update={"known_at": delayed})}
    )
    with_late_link = root.model_copy(
        update={"child_links": (root.child_links[0], link, *root.child_links[2:])}
    )
    late = scenario.model_copy(
        update={"structure": tree.model_copy(update={"nodes": (with_late_link, *other)})}
    )
    for altered in (late, scenario.model_copy(update={"structure": None})):
        prior = build_classical_guidance(altered, prepared, as_of=req.as_of)
        early = _guide_rows(prior, "G16")["b_retraces_a"]
        assert early.expected_band == (0.38, 0.79)
        assert early.bar_ids == row.bar_ids[:3] and early.value == row.value
        assert "待证" in early.detail
    witnessed = _guide_rows(build_classical_guidance(late, prepared, as_of=delayed), "G16")[
        "b_retraces_a"
    ]
    assert witnessed.known_at == delayed and witnessed.expected_band == row.expected_band
    off = build_classical_guidance(scenario, prepared, as_of=req.as_of, disabled=("G16",))
    assert not _guide_rows(off, "G16")


@pytest.mark.parametrize(
    ("form", "points", "band"),
    (
        ("ORDINARY", (112, 137, 117, 133, 123), (0.38, 0.50)),
        ("RUNNING", (110, 143, 114, 135, 126), (0.10, 0.40)),
    ),
)
def test_triangle_b_controls_the_outer_retracement_band(form, points, band):
    prepared, req, cfg, ends = _tape(
        (
            _segments(100, (140,), _FIVE),
            _segments(140, points, _ZIGZAG),
            _segments(points[-1], (159,), _FIVE),
        )
    )
    scenario, children = _fixed_candidate(prepared, req, cfg, ends, 1, ZIGZAG, {2: "TRIANGLE"})
    b_child = children[2]
    assert b_child.triangle_course.form == form
    guidance = build_classical_guidance(scenario, prepared, as_of=req.as_of)
    issued = scenario.model_copy(update={"classical_guidance": guidance})
    saved = WaveScenario.model_validate_json(issued.model_dump_json())
    row = _guide_rows(saved.classical_guidance, "G16")["b_retraces_a"]
    assert row.expected_band == band and row.value == (140 - points[-1]) / 40
    assert set(p.bar_id for p in b_child.points) <= set(row.bar_ids)
    assert row.known_at >= b_child.triangle_course.classified_at
    assert any(row.detail in line for line in correction_ratio_lines(saved.classical_guidance))


@pytest.mark.parametrize("direction", (1, -1))
def test_leading_diagonal_retracement_reference_requires_both_direct_children(direction):
    prepared, req, cfg, ends = _tape(
        (
            _segments(100, (150, 116, 164, 135, 180), _ZIGZAG),
            _segments(180, (117.12,), _ZIGZAG),
            _segments(117.12, (240,), _FIVE),
            (231, 237, 205),
            _segments(205, (255,), _FIVE),
        ),
        direction,
    )
    scenario, children = _fixed_candidate(
        prepared, req, cfg, ends, direction, IMPULSE, {1: "DIAGONAL", 2: "ZIGZAG_ABC"}
    )
    diagonal = children[1]
    assert diagonal.proved_diagonal_role == "LEADING"
    guidance = build_classical_guidance(scenario, prepared, as_of=req.as_of)
    row = _guide_rows(guidance, "G16")["leading_wave2_zigzag"]
    assert (row.numerator, row.denominator, row.value) == (62.88, 80, 0.786)
    assert row.expected_band == (0.786, 0.786)
    assert row.bar_ids[:3] == tuple(prepared.raw_bars[i].bar_id for i in ends[:3])
    assert len(row.bar_ids) > 3 and not any(r.clause == "G16" for r in guidance.targets)
    assert "参考 78.6%" in correction_ratio_lines(guidance)[0]
    tree = scenario.structure
    root, *other = tree.nodes
    pending = root.child_links[0].model_copy(update={"status": "PENDING"})
    root = root.model_copy(update={"child_links": (pending, *root.child_links[1:])})
    unknown = scenario.model_copy(
        update={"structure": tree.model_copy(update={"nodes": (root, *other)})}
    )
    assert "leading_wave2_zigzag" not in _guide_rows(
        build_classical_guidance(unknown, prepared, as_of=req.as_of), "G16"
    )


@pytest.mark.parametrize("direction", (1, -1), ids=("up", "down"))
def test_normal_brief_keeps_its_primary_w1_and_adds_the_proved_leading_alternative(
    direction, tmp_path
):
    source, req, cfg, ends = _tape(
        (
            _segments(100, (150, 116, 164, 135, 180), _ZIGZAG),
            _segments(180, (117.12,), _ZIGZAG),
            _segments(117.12, (240,), _FIVE),
            (231, 237, 205),
            _segments(205, (255,), _FIVE),
        ),
        direction,
    )
    cfg = cfg.model_copy(
        update={
            "analysis": cfg.analysis.model_copy(update={"scales": (0.035, 0.9, 3.5)}),
            "search": cfg.search.model_copy(
                update={
                    "max_bridge_intervals": 21,
                    "max_expansions": 22000,
                    "classical_max_candidates": 100,
                }
            ),
        }
    )
    run = build_brief(req, source, cfg, include_weekly=False, check_windows=False)
    (issued,) = [
        row
        for row in run.result.scenarios
        if row.pattern_type == "IMPULSE"
        and tuple(w.pivot.index for w in row.completed_waves[:3]) == ends[:3]
    ]
    evidence = issued.structure.leading_wave2_evidence
    assert evidence is not None
    one, two, known = issued.structure.leading_wave2_pair()
    assert one.proved_diagonal_role == "LEADING" and one.diagonal_subdivision == "33333"
    assert two.pattern_type == "ZIGZAG_ABC" and two.status == "VERIFIED"
    base = issued.structure.nodes[0]
    assert (one.points[0], one.points[-1], two.points[-1]) == base.points[:3]
    ordinary = next(
        n for n in issued.structure.nodes if n.node_id == base.child_links[0].child_node_id
    )
    assert ordinary.pattern_type == "IMPULSE" and ordinary.status == "VERIFIED"
    guide = _guide_rows(issued.classical_guidance, "G16")["leading_wave2_zigzag"]
    assert (guide.numerator, guide.denominator, guide.value, guide.expected_band) == (
        62.88,
        80,
        0.786,
        (0.786, 0.786),
    )
    assert guide.bar_ids[:3] == tuple(source.raw_bars[i].bar_id for i in ends[:3])
    assert known == guide.known_at <= req.as_of
    assert 0 < run.result.diagnostics.leading_wave2_proof_expansions <= 384
    assert run.result.diagnostics.expansions <= cfg.search.max_expansions
    assert not any(t.clause == "G16" for t in issued.classical_guidance.targets)

    disabled = cfg.model_copy(
        update={
            "classical_guidance": cfg.classical_guidance.model_copy(update={"disabled": ("G16",)})
        }
    )
    control = AnalysisService(disabled).analyze_with_context(req, source)
    assert [row.scenario_id for row in run.result.scenarios] == [
        row.scenario_id for row in control.result.scenarios
    ]
    for active, absent in zip(run.result.scenarios, control.result.scenarios, strict=True):
        assert (active.score, active.conditions, active.target_zones, active.relative_weight) == (
            absent.score,
            absent.conditions,
            absent.target_zones,
            absent.relative_weight,
        )
        assert active.structure.nodes == absent.structure.nodes
        assert absent.structure.leading_wave2_evidence is None
    assert not _guide_rows(
        next(
            r for r in control.result.scenarios if r.scenario_id == issued.scenario_id
        ).classical_guidance,
        "G16",
    )
    (unproved,) = attach_leading_wave2_evidence(
        (next(r for r in control.result.scenarios if r.scenario_id == issued.scenario_id),),
        source,
        control.zigzags,
        known - timedelta(seconds=1),
        SearchBudget(192),
        {},
        (),
    )
    assert unproved.structure.leading_wave2_evidence is None

    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    saved, result = read_brief_report(archive)
    restored = next(row for row in result.scenarios if row.scenario_id == issued.scenario_id)
    assert restored.structure.leading_wave2_evidence == evidence
    assert _guide_rows(restored.classical_guidance, "G16")["leading_wave2_zigzag"] == guide
    # The candidate can have an outline-level overall status and nevertheless
    # owns this independently proven ratio, not a trade signal.
    for marker in ("引导楔形浪 1 后的锯齿浪 2（同一父位的独立备选）", "参考 78.6%"):
        assert marker in (archive / "report.md").read_text()
        assert marker in (archive / "index.html").read_text()
    card = next(row for row in saved.cards if row.scenario_id == issued.scenario_id)
    data = card.model_dump(mode="json")
    bad = next(
        r
        for r in data["classical_guidance"]["observations"]
        if r["method"] == "leading_wave2_zigzag"
    )
    bad["value"] = 0.8
    with pytest.raises(ValidationError, match="its own proved endpoints"):
        BriefCard.model_validate(data)
    data = card.model_dump(mode="json")
    data["structure"].pop("leading_wave2_evidence")
    with pytest.raises(ValidationError, match="two independently proved direct legs"):
        BriefCard.model_validate(data)
    data = card.model_dump(mode="json")
    data["structure"]["leading_wave2_evidence"]["wave2"]["nodes"][0]["child_links"].pop()
    with pytest.raises(ValidationError, match="Verified wave depth does not match linked leg"):
        BriefCard.model_validate(data)
