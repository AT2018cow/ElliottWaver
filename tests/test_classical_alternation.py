"""Alternation is a witnessed comparison, not a required wave geometry."""

from datetime import timedelta

import pytest
from conftest import make_pivots
from test_classical_motive_boundaries import _source
from test_compound_capacity import _FIVE, _segment

from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.engine.hierarchical import build_structure, match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import Candidate, SearchBudget
from elliottwaver.engine.scorer import ScoringRanges, score, score_draft
from elliottwaver.engine.templates import DIAGONAL, ParentSlot
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.report_formatter import publish_report


def _tape(parts, direction=1):
    values, ends = [100.0], [0]
    for part in parts:
        values.extend(part)
        ends.append(len(values) - 1)
    values.append(values[-1] - 12)
    quotes = values if direction > 0 else tuple(400 - p for p in values)
    raw, req, cfg, indices = _source(quotes, direction)
    cfg = cfg.model_copy(
        update={
            "analysis": cfg.analysis.model_copy(
                update={"scales": (0.035, 0.9), "min_anchor_bars": 6}
            ),
            "search": cfg.search.model_copy(
                update={
                    "beam_width": 16,
                    "max_bridge_intervals": 9,
                    "max_expansions": 9500,
                    "max_subwave_depth": 1,
                }
            ),
        }
    )
    return prepare_bundle(req, raw), req, cfg, tuple(indices[i] for i in ends)


def _guide_rows(guide, clause):
    return {row.method: row for row in guide.observations if row.clause == clause}


def _read(folder):
    return AnalysisResult.model_validate_json((folder / "analysis.json").read_bytes())


def _exact(result, pattern, ends):
    return next(
        row
        for row in result.scenarios
        if row.pattern_type == pattern
        and row.stage == "COMPLETE"
        and tuple(w.pivot.index for w in row.completed_waves) == ends
    )


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("expanded", (True, False))
def test_native_motive_2_4_compares_shape_depth_time_and_wicks(direction, expanded, tmp_path):
    fourth = (
        (144, 147, 140, 147, 144, 152, 148, 150, 142, 145, 137) if expanded else (141, 146, 137)
    )
    prepared, req, cfg, ends = _tape(
        ((125.3,), (114, 119, 110), (151,), fourth, (162.3,)), direction
    )
    source = AnalysisService(cfg).analyze_with_context(req, prepared)
    assert not source.result.diagnostics.search_truncated
    folder = publish_report(source.result, prepared, tmp_path, formats=("md",))
    scenario = _exact(_read(folder), "IMPULSE", ends)
    assert all(row.status != "FAIL" for row in scenario.rules)
    root, *desc = scenario.structure.nodes
    index = {node.node_id: node for node in desc}
    assert index[root.child_links[1].child_node_id].pattern_type == "ZIGZAG_ABC"
    assert index[root.child_links[3].child_node_id].pattern_type == (
        "FLAT" if expanded else "ZIGZAG_ABC"
    )
    rows = _guide_rows(scenario.classical_guidance, "G01")
    assert rows["shape_alternation"].value == int(expanded)
    assert rows["shape_alternation_complexity"].value == 0  # two single counts in either test
    assert rows["reaction_depth_2"].value == pytest.approx(15.3 / 25.3)
    assert rows["reaction_depth_4"].value == pytest.approx(14 / 41)
    assert rows["reaction_duration"].value == pytest.approx(len(fourth) / 3)
    assert rows["reaction_new_extreme_2"].value == -6.3
    extreme = rows["reaction_new_extreme_4"]
    assert extreme.value == (1 if expanded else -5)
    assert extreme.bar_ids[-1] == prepared.raw_bars[ends[3] + (6 if expanded else 2)].bar_id
    detail = (folder / "report.md").read_text()
    assert rows["shape_alternation"].detail in detail
    assert "同型仍可合法" in detail
    if direction == 1 and not expanded:
        off = cfg.model_copy(
            update={
                "classical_guidance": cfg.classical_guidance.model_copy(
                    update={"disabled": ("G01",)},
                )
            }
        )
        reissued = _exact(
            AnalysisService(off).analyze_with_context(req, prepared).result, "IMPULSE", ends
        )
        assert not _guide_rows(reissued.classical_guidance, "G01")
        assert not any(row.feature == "alternation" for row in reissued.score.evidence)
        assert reissued.rules == scenario.rules and reissued.conditions == scenario.conditions
    if expanded:
        link = root.child_links[3]
        delayed = link.model_copy(
            update={
                "relative_degree": link.relative_degree.model_copy(
                    update={"known_at": req.as_of + timedelta(seconds=1)}
                )
            }
        )
        parent = root.model_copy(
            update={"child_links": (*root.child_links[:3], delayed, root.child_links[-1])}
        )
        later_tree = scenario.structure.model_copy(update={"nodes": (parent, *desc)})
        guessed = build_classical_guidance(
            scenario.model_copy(update={"structure": later_tree}), prepared, as_of=req.as_of
        )
        delayed_rows = _guide_rows(guessed, "G01")
        assert delayed_rows["shape_alternation"].status == "UNAVAILABLE"
        assert "shape_alternation_complexity" not in delayed_rows
        assert delayed_rows["reaction_depth_4"] == rows["reaction_depth_4"]
        normal = _guide_rows(scenario.classical_guidance, "G14")["degree_appearance"]
        earlier = _guide_rows(guessed, "G14")["degree_appearance"]
        assert normal.status == earlier.status == "MANUAL"
        assert "4" in normal.detail and "4" not in earlier.detail
        assert normal.known_at >= link.relative_degree.known_at
        assert set(earlier.bar_ids) < set(normal.bar_ids)
        peak = ends[3] + 6
        raw = list(prepared.raw_bars)
        raw[peak] = raw[peak].model_copy(update={"volume": raw[peak].volume + 1})
        revised = prepared.model_copy(update={"raw_bars": tuple(raw)})
        mismatched = _guide_rows(
            build_classical_guidance(scenario, revised, as_of=req.as_of), "G01"
        )
        assert mismatched["shape_alternation"].status == "UNAVAILABLE"


def test_classical_diagonal_has_no_impulse_alternation_penalty():
    bars, points = make_pivots((100, 125, 109, 142, 121, 148))
    indicators = calculate(bars, period=3)
    candidate = Candidate(DIAGONAL, points, points[-1], 1, "COMPLETE", (), (1.0,))
    opts = dict(volume_comparable=False, profile="ew_score_v2", subwave_fit=None)
    old = score(candidate, bars, indicators, **opts)
    new = score_draft(candidate, ScoringRanges(bars, indicators), **opts)
    assert any(row.feature == "alternation" for row in old.evidence)
    assert not any(row.feature == "alternation" for row in new.evidence)


def test_ab_shape_uses_its_proved_partition_and_c_needs_its_own_evidence(tmp_path):
    a, c = [100.0], [115.0]
    _segment(a, 140.0, _FIVE)
    _segment(c, 150.0, _FIVE)
    prepared, req, cfg, ends = _tape((a[1:], (118, 139, 115), c[1:]))
    context = AnalysisService(cfg).analyze_with_context(req, prepared)
    folder = publish_report(context.result, prepared, tmp_path, formats=("md",))
    scenario = _exact(_read(folder), "ZIGZAG_ABC", ends)
    rows = _guide_rows(scenario.classical_guidance, "G02")
    assert rows["correction_ab_shape"].status == "OBSERVED"
    assert "浪 A 驱动（单一），浪 B 尖锐（单一）" in rows["correction_ab_shape"].detail
    assert rows["correction_c_role"].status == "OBSERVED"
    (ratio,) = scenario.classical_guidance.multiples
    assert ratio.method == "zigzag_c_vs_a" and ratio.references == (0.618, 1.0, 1.618)
    assert ratio.ratio == 35 / 40
    assert "锯齿 C / A · 点数实测 0.875" in (folder / "report.md").read_text()
    assert rows["correction_ab_shape"].detail in (folder / "report.md").read_text()
    without = build_classical_guidance(
        scenario.model_copy(update={"structure": None}), prepared, as_of=req.as_of
    )
    unproved = _guide_rows(without, "G02")
    assert unproved["correction_ab_shape"].status == "UNAVAILABLE"
    assert unproved["correction_c_role"].status == "PROVISIONAL"
    assert not _guide_rows(
        build_classical_guidance(scenario, prepared, as_of=req.as_of, disabled=("G02",)), "G02"
    )

    # An alternative direct child on the exact same original OHLC interval is
    # proved separately. No inferred subtype is supplied to the public run.
    a_end, b_end = (scenario.completed_waves[i].pivot for i in (1, 2))
    opts = dict(
        as_of=req.as_of,
        classical=True,
        parent_path=(ParentSlot("ZIGZAG_ABC", 2),),
        raw_bars=prepared.raw_bars,
    )
    result = match_interval(
        a_end,
        b_end,
        ("FLAT",),
        prepared.bars,
        context.zigzags,
        depth=1,
        budget=SearchBudget(500),
        **opts,
    )
    assert result.status == "VERIFIED" and result.template == "FLAT"
    alternate = build_structure(
        result.candidate(),
        prepared.bars,
        context.zigzags,
        depth=0,
        budget=SearchBudget(500),
        variant=result.variant,
        coordinate_id=prepared.provenance.price_coordinate_id,
        **opts,
    ).nodes[0]
    root, *children = scenario.structure.nodes
    # The interval matcher at one layer proves the child's own four endpoints,
    # not its optional inner subdivision. Retain exactly that proved layer.
    alternate = alternate.model_copy(update={"status": "VERIFIED"})
    old = root.child_links[1]
    assert (alternate.points[0], alternate.points[-1]) == tuple(root.points[1:3])
    link = old.model_copy(
        update={
            "child_node_id": alternate.node_id,
            "relative_degree": old.relative_degree.model_copy(
                update={"known_at": proof_witness_at(nodes=(alternate,))}
            ),
        }
    )
    root = root.model_copy(update={"child_links": (root.child_links[0], link, root.child_links[2])})
    payload = scenario.structure.model_dump(mode="json")
    payload["nodes"] = [
        n.model_dump(mode="json")
        for n in (
            root,
            *(n for n in children if n.node_id != old.child_node_id),
            alternate,
        )
    ]
    alternative_tree = type(scenario.structure).model_validate(payload)
    viewed = build_classical_guidance(
        scenario.model_copy(update={"structure": alternative_tree}), prepared, as_of=req.as_of
    )
    compared = _guide_rows(viewed, "G02")
    assert "浪 A 驱动（单一），浪 B 横向（单一）" in compared["correction_ab_shape"].detail
    assert compared["correction_c_role"] == rows["correction_c_role"]
