"""Route golden sections using issued impulse evidence, not hindsight."""

from datetime import timedelta
from fractions import Fraction

import pytest
from pydantic import ValidationError
from test_classical_extension_issuance import _OUTER, _fixture, _issue_input, _issued
from test_classical_motive_boundaries import _source
from test_classical_ratio_guidance import _impulse
from test_classical_root_interval_parity import _native_short_fifth
from test_classical_running_flat import _FIVE, _ZIGZAG, _append

from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.schemas.wave import AnalysisResult, WaveScenario
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.report_formatter import publish_report


def _sections(scenario):
    return tuple(t for t in scenario.classical_guidance.targets if t.golden_section is not None)


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("leg", (1, 5))
def test_golden_extension_bases_are_evidenced_by_the_issued_child(direction, leg, tmp_path):
    levels = (100, 130, 118, 142, 133, 149) if leg == 1 else _OUTER
    fixture = _fixture(direction, ((leg,),), outer=levels)
    data, scenario, folder = _issued(fixture, 1, tmp_path)
    found = _sections(scenario)
    assert found
    root = scenario.structure.nodes[0]
    (bracket,) = root.extension_brackets
    (witness,) = bracket.witnesses
    assert witness.leg_number == leg
    mode = "net_3_to_5_vs_extended_1" if leg == 1 else "extended_5_vs_net_0_to_3"
    measured = next(
        x for x in scenario.classical_guidance.multiples if x.method == mode and x.axis == "POINTS"
    )
    assert measured.ratio == (31 / 30 if leg == 1 else 40 / 68)
    assert measured.known_at >= witness.known_at
    expected_roles = {"WAVE2_END"} if leg == 1 else {"WAVE4_START", "WAVE4_END"}
    assert {row.golden_section.divider_role for row in found} == expected_roles
    assert len({row.group for row in found}) == 1
    quotes = tuple(p.price for p in (w.pivot for w in scenario.completed_waves))
    anchor_for = {"WAVE2_END": 2, "WAVE4_START": 3, "WAVE4_END": 4}
    for row in found:
        golden = row.golden_section
        assert golden.basis == ("EXTENDED_FIRST" if leg == 1 else "EXTENDED_FIFTH")
        # For the first extension the .382 projection lies behind wave 3.
        assert row.ratio == 0.618
        j = anchor_for[golden.divider_role]
        first, dividing = (Fraction(str(quotes[i])) for i in (0, j))
        expected = first + (dividing - first) / (1 - Fraction(str(row.ratio)))
        assert row.price == float(expected)
        assert row.reference_bar_ids == tuple(data.raw_bars[fixture[-2][i]].bar_id for i in (0, j))
        assert golden.extension_node_id == witness.child_node_id
        assert row.known_at >= golden.extension_known_at >= witness.known_at
        assert golden.observed_end.price == quotes[-1]
        assert row.known_at >= golden.observed_end.known_at
    text = (folder / "report.md").read_text()
    assert f"黄金分段 · 浪 {leg} 延长备选" in text and "完成后对照" in text

    old = build_classical_guidance(
        scenario, data, as_of=witness.known_at - timedelta(microseconds=1)
    )
    assert not any(
        t.golden_section and t.golden_section.extension_node_id == witness.child_node_id
        for t in old.targets
    )
    off = build_classical_guidance(scenario, data, as_of=data.as_of, disabled=("G17",))
    assert not any(t.golden_section for t in off.targets)
    bogus = scenario.model_dump(mode="json")
    edit = next(t for t in bogus["classical_guidance"]["targets"] if "golden_section" in t)
    edit["golden_section"]["extension_node_id"] = "different-proof"
    with pytest.raises(ValidationError, match="missing its extension bracket"):
        WaveScenario.model_validate(bogus)


def test_rare_first_extension_keeps_0382_when_0618_is_outside_the_cap(tmp_path):
    levels = (100, 170, 165, 194, 178, 201)
    source, req, cfg, ends, _ = _fixture(1, ((1,),), outer=levels)
    _, report, _ = _issue_input(source, req, cfg, 1, tmp_path, bridge=17)
    (detail,) = (
        row
        for row in report.impulse_details
        if tuple(p.pivot.index for p in row.structure.nodes[0].points) == ends
    )
    (target,) = detail.golden_sections
    first, _, two, three, four, _ = map(Fraction, levels)
    accept = first + (two - first) / Fraction("0.618")
    reject = first + (two - first) / Fraction("0.382")
    assert three < accept < four * three / two < reject
    assert target.price == float(accept) and target.ratio == 0.382
    assert target.golden_section.basis == "EXTENDED_FIRST"


def test_orthodox_fourth_end_is_not_replaced_by_the_earlier_countertrend_extreme(tmp_path):
    # A running fourth has a lower A at 127 and an orthodox end at 130.
    values = [100, 120, 108, 140]
    extreme = _append(values, 127, _ZIGZAG)
    _append(values, 140.5, _ZIGZAG)
    fourth = _append(values, 130, _FIVE)
    values.extend((150, 143))
    source, request, settings, idx = _source(values, 1)
    settings = settings.model_copy(
        update={
            "analysis": settings.analysis.model_copy(
                update={"min_anchor_bars": 6, "scales": (0.06, 0.65), "top_k": 20}
            ),
            "search": settings.search.model_copy(
                update={"max_expansions": 50000, "max_bridge_intervals": 13}
            ),
        }
    )
    bundle = prepare_bundle(request, source)
    context = AnalysisService(settings).analyze_with_context(request, bundle)
    assert not context.result.diagnostics.search_truncated
    (candidate,) = (
        row
        for row in context.qualified
        if row.pattern_type == "IMPULSE"
        and row.stage == "COMPLETE"
        and tuple(w.pivot.price for w in row.completed_waves) == (100, 120, 108, 140, 130, 150)
    )
    assert all(r.status == "PASS" for r in candidate.rules)
    archive = publish_report(context.result, bundle, tmp_path, formats=("md",))
    saved = AnalysisResult.model_validate_json((archive / "analysis.json").read_bytes())
    assert candidate.scenario_id not in {row.scenario_id for row in saved.scenarios}
    (detail,) = (row for row in saved.impulse_details if row.scenario_id == candidate.scenario_id)
    rows = {row.golden_section.divider_role: row for row in detail.golden_sections}
    assert set(rows) == {"WAVE4_START", "WAVE4_END", "WAVE4_EXTREME"}
    assert len({row.group for row in rows.values()}) == 1
    for name, index in (("WAVE4_START", 3), ("WAVE4_END", fourth), ("WAVE4_EXTREME", extreme)):
        row = rows[name]
        ref = source.raw_bars[idx[index]]
        assert row.anchor.bar_id == ref.bar_id and row.anchor.price == ref.close
        expected = Fraction(100) + Fraction(str(ref.close - 100)) / Fraction("0.618")
        assert row.price == float(expected)
    assert "浪 4 逆向极值 127" in (archive / "report.md").read_text()


@pytest.mark.parametrize("direction", (1, -1))
def test_forming_golden_reference_respects_the_same_length_cap_as_the_count(direction, tmp_path):
    levels = (100, 130, 125, 150, 138, 152)
    if direction < 0:
        levels = tuple(400 - p for p in levels)
    source, req, settings, _ = _source(levels, direction)
    context = AnalysisService(settings).analyze_with_context(req, source)
    bundle = prepare_bundle(req, source)
    archive = publish_report(context.result, bundle, tmp_path, formats=("md",))
    report = AnalysisResult.model_validate_json((archive / "analysis.json").read_bytes())
    scenario = _impulse(report, levels[:5], "W5_DEVELOPING")
    (row,) = _sections(scenario)
    assert (
        row.golden_section.divider_role == "WAVE4_END" and row.golden_section.observed_end is None
    )
    a, _, c, d, e, _ = map(Fraction, levels)
    acceptable, outside = (a + (price - a) / Fraction("0.618") for price in (e, d))
    cap = e * d / c
    assert row.price == float(acceptable)
    assert direction * (cap - acceptable) > 0 and direction * (cap - outside) < 0
    assert "形成中条件参考" in (archive / "report.md").read_text()
    fake = scenario.model_dump(mode="json")
    target = next(t for t in fake["classical_guidance"]["targets"] if "golden_section" in t)
    replace = scenario.structure.nodes[0].points[3]
    anchor = {
        "bar_id": replace.bar_id,
        "price": float(d),
        "bar_index": replace.pivot.index,
        "known_at": replace.pivot.confirmed_at.isoformat(),
    }
    target.update(anchor=anchor, price=float(outside))
    target["reference_anchors"][1] = anchor
    target["reference_bar_ids"][1] = replace.bar_id
    target["golden_section"]["divider_role"] = "WAVE4_START"
    with pytest.raises(ValidationError, match="hard boundary"):
        WaveScenario.model_validate(fake)
    last = source.bars[-1]
    touched_price = round(float(acceptable) + direction * 0.01, 2)
    touched = last.model_copy(update={"high" if direction > 0 else "low": touched_price})
    prefix = (*source.bars[:-1], touched)
    later_source = source.model_copy(update={"bars": prefix, "raw_bars": prefix})
    after = AnalysisService(settings).analyze_with_context(req, later_source)
    assert last.close == touched.close
    assert not _sections(_impulse(after.result, levels[:5], "W5_DEVELOPING"))


@pytest.mark.parametrize("direction", (1, -1))
def test_proved_truncation_does_not_issue_golden_references_beyond_third(direction):
    prepared, req, cfg, ends = _native_short_fifth(direction)
    run = AnalysisService(cfg).analyze_with_context(req, prepared)
    s = next(
        row
        for row in run.result.scenarios
        if row.pattern_type == "IMPULSE"
        and row.stage == "COMPLETE"
        and tuple(w.pivot.index for w in row.completed_waves) == ends
    )
    assert s.variant == "TRUNCATED_FIFTH"
    first, _, _, third, fourth = (Fraction(str(w.pivot.price)) for w in s.completed_waves[:5])
    expected = first + (fourth - first) / Fraction("0.618")
    assert direction * (expected - third) > 0  # the reference contradicts this ending family
    assert not _sections(s)
