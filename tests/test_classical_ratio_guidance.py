"""Independently calculated, source-bound ratios in normal daily archives."""

from datetime import timedelta
from fractions import Fraction

import pytest
from pydantic import ValidationError
from test_classical_motive_boundaries import _source

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_result
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.visualization.chart_builder import render_html
from elliottwaver.visualization.report_formatter import markdown_report, publish_report


def _daily(prices, direction, *, drop_inner=False, disabled=()):
    values = prices if direction > 0 else tuple(400 - p for p in prices)
    source, req, settings, points = _source(values, direction)
    if drop_inner:
        bars = source.bars[: points[1]] + source.bars[points[1] + 1 :]
        source = source.model_copy(update={"bars": bars, "raw_bars": bars})
        req = req.model_copy(update={"allow_gaps": True})
    settings = settings.model_copy(
        update={
            "analysis": settings.analysis.model_copy(
                update={"min_anchor_bars": 6, "scales": (0.035,)}
            ),
            "search": settings.search.model_copy(update={"max_expansions": 2200}),
            "classical_guidance": settings.classical_guidance.model_copy(
                update={"disabled": disabled}
            ),
        }
    )
    return build_brief(req, source, settings, include_weekly=False, check_windows=False)


def _impulse(result, prices, stage):
    return next(
        row
        for row in result.scenarios
        if row.pattern_type == "IMPULSE"
        and row.stage == stage
        and tuple(wave.pivot.price for wave in row.completed_waves) == prices
    )


@pytest.mark.parametrize("direction", (1, -1))
def test_real_fifth_uses_one_measurement_for_two_axes_and_two_ratios(direction, tmp_path, capsys):
    run = _daily((100, 112, 120, 111, 180, 150, 157), direction)
    peaks = (100, 120, 111, 180, 150)
    if direction < 0:
        peaks = tuple(400 - p for p in peaks)
    archive = publish_report(run.result, run.prepared, tmp_path, formats=("md",))
    result = AnalysisResult.model_validate_json((archive / "analysis.json").read_bytes())
    issued = _impulse(result, peaks, "W5_DEVELOPING")
    wave0, wave1, _, _, wave4 = (w.pivot for w in issued.completed_waves)
    expected = {
        (1.0, "POINTS"): 170 if direction > 0 else 230,
        (1.0, "PERCENTAGE"): 180 if direction > 0 else 250 - 50 / 3,
        (0.618, "POINTS"): 162.36 if direction > 0 else 237.64,
        (0.618, "PERCENTAGE"): 168.54 if direction > 0 else 239.7,
    }
    guidance = issued.classical_guidance
    equality = [r for r in guidance.targets if r.clause == "G03"]
    assert len(equality) == 4 and len({r.group for r in equality}) == 1
    for row in equality:
        assert row.price == pytest.approx(expected[row.ratio, row.axis])
        assert row.anchor.bar_index == wave4.index and row.anchor.price == wave4.price
        assert tuple(p.price for p in row.reference_anchors) == peaks[:2]
        assert row.reference_bar_ids == tuple(
            run.prepared.raw_bars[p.index].bar_id for p in (wave0, wave1)
        )
        assert row.known_at == wave4.confirmed_at
    golden = [r for r in guidance.targets if r.golden_section is not None]
    assert len(golden) == 2 and len({r.group for r in golden}) == 1
    assert {r.group for r in golden}.isdisjoint(r.group for r in equality)
    for row in golden:
        assert row.golden_section.basis == "ORDINARY_FIFTH" and row.ratio == 0.382
        f = Fraction(str(row.ratio))
        divider = peaks[-1] if row.golden_section.divider_role == "WAVE4_END" else peaks[-2]
        assert row.price == pytest.approx(float((Fraction(divider) - f * peaks[0]) / (1 - f)))
        assert tuple(p.price for p in row.reference_anchors) == (wave0.price, divider)
    (count,) = (r for r in guidance.observations if r.method == "independent_target_groups")
    assert count.clause == "G04" and count.value == 2
    assert "本数法 2 组丈量来源，同组不重复计数，不代表概率" in (archive / "report.md").read_text()
    assert (
        f"起算 {wave4.price:g} · 参考 {wave0.price:g} → {wave1.price:g} · 比率 0.618"
        in markdown_report(result)
    )
    if direction == 1:
        text = "本数法 2 组丈量来源，同组不重复计数，不代表概率"
        render_result(result)
        assert text in capsys.readouterr().out
        assert text in render_html(result, run.prepared, renderer="plotly")
    not_yet = build_classical_guidance(
        issued, run.prepared, as_of=wave4.confirmed_at - timedelta(microseconds=1)
    )
    assert not any(r.clause in {"G03", "G17"} for r in not_yet.targets)
    other = build_classical_guidance(
        issued.model_copy(update={"scenario_id": "different-count"}),
        run.prepared,
        as_of=result.as_of,
    )
    assert {r.price for r in other.targets} == {r.price for r in guidance.targets}
    assert {r.group for r in other.targets}.isdisjoint(r.group for r in guidance.targets)
    bad = result.model_dump(mode="json")
    scenario = next(row for row in bad["scenarios"] if row["scenario_id"] == issued.scenario_id)
    target = scenario["classical_guidance"]["targets"][0]
    recorded = target["reference_anchors"][0]["bar_id"]
    target["reference_anchors"][0]["bar_id"] = "other-bar"
    with pytest.raises(ValidationError, match="target references must match"):
        AnalysisResult.model_validate(bad)
    target["reference_anchors"][0]["bar_id"] = recorded
    target["known_at"] = (result.as_of + timedelta(seconds=1)).isoformat()
    with pytest.raises(ValidationError, match="guidance exceeds the analysis cutoff"):
        AnalysisResult.model_validate(bad)


def test_comparable_motive_time_is_not_inferred_through_a_missing_session():
    prices = (100, 108, 120, 111, 180, 150, 156, 169, 181, 170)
    known = (100, 120, 111, 180, 150, 181)
    clean = _daily(prices, 1, disabled=("G11",))
    gap = _daily(prices, 1, drop_inner=True, disabled=("G11",))
    complete = _impulse(clean.result, known, "COMPLETE").classical_guidance
    missing = _impulse(gap.result, known, "COMPLETE").classical_guidance
    for evidence in (complete, missing):
        measured = {r.method: r for r in evidence.observations if r.clause == "G03"}
        length = measured["wave5_vs_wave1"]
        assert (length.numerator, length.denominator, length.value) == (31, 20, 31 / 20)
        assert not evidence.duration_ratios  # G11 clocks are independent.
    (span,) = (r for r in complete.observations if r.method == "wave5_vs_wave1_duration")
    assert (span.unit, span.numerator, span.denominator, span.value) == ("BARS", 3, 2, 1.5)
    assert not any(r.method == span.method for r in missing.observations)
    comparison = "浪5 / 浪1 · 价幅 31/20（1.55） · 耗时 3/2 交易栏（1.5）"
    assert comparison in markdown_report(clean.result)
    assert comparison not in markdown_report(gap.result)


@pytest.mark.parametrize("direction", (1, -1))
def test_complete_impulse_multiples_keep_price_and_native_percent_axes_separate(
    direction, tmp_path
):
    tape = (100, 108, 120, 111, 180, 150, 156, 169, 181, 170)
    ends = (100, 120, 111, 180, 150, 181)
    if direction < 0:
        ends = tuple(400 - p for p in ends)
    run = _daily(tape, direction)
    archive = publish_report(run.result, run.prepared, tmp_path, formats=("md",))
    scenario = _impulse(
        AnalysisResult.model_validate_json((archive / "analysis.json").read_bytes()),
        ends,
        "COMPLETE",
    )
    ratios = [
        row for row in scenario.classical_guidance.multiples if row.method == "wave5_vs_wave1"
    ]
    assert [r.axis for r in ratios] == ["POINTS", "PERCENTAGE"]
    assert [r.ratio for r in ratios] == pytest.approx([31 / 20, (31 / ends[4]) / (20 / ends[0])])
    assert ratios[0].source_group == ratios[1].source_group
    assert tuple(r.price for r in (*ratios[0].base, *ratios[0].compared)) == (
        ends[0],
        ends[1],
        ends[4],
        ends[5],
    )
    everyday = next(
        row
        for row in scenario.classical_guidance.multiples
        if row.axis == "POINTS" and row.method == "ordinary_5_vs_net_0_to_3"
    )
    assert everyday.ratio == 31 / 80 and everyday.references == (0.382, 0.618)
    text = (archive / "report.md").read_text()
    assert "推动浪 5 / 1 · 点数实测 1.550" in text
    assert "各段起价百分比" in text
    assert not build_classical_guidance(
        scenario, run.prepared, as_of=run.result.as_of, disabled=("G17",)
    ).multiples


def test_expanded_flat_methods_have_distinct_origins_but_one_reference_leg(tmp_path):
    run = _daily((100, 120, 98, 105), 1)
    folder = publish_report(run.result, run.prepared, tmp_path, formats=("md",))
    result = AnalysisResult.model_validate_json((folder / "analysis.json").read_bytes())
    (flat,) = (
        row
        for row in result.scenarios
        if row.pattern_type == "FLAT"
        and row.stage == "C_DEVELOPING"
        and tuple(w.pivot.price for w in row.completed_waves) == (100, 120, 98)
    )
    size, offset = (
        next(r for r in flat.classical_guidance.targets if r.method == method)
        for method in ("c_vs_a", "expanded_flat_offset_from_a")
    )
    assert (size.anchor.price, size.price, size.ratio) == (98, 130.36, 1.618)
    assert (offset.anchor.price, offset.price, offset.ratio) == (120, 132.36, 0.618)
    assert size.reference_anchors == offset.reference_anchors
    assert size.group == offset.group
    assert "本数法 1 组丈量来源，同组不重复计数，不代表概率" in (folder / "report.md").read_text()
    bogus = flat.classical_guidance.model_dump(mode="json")
    next(o for o in bogus["observations"] if o["method"] == "independent_target_groups")[
        "value"
    ] = 3
    with pytest.raises(ValidationError, match="target source count"):
        type(flat.classical_guidance).model_validate(bogus)


def test_a_real_impulse_and_abc_can_show_the_same_price_without_pooling_evidence(tmp_path):
    run = _daily((100, 114, 130.9, 105, 150, 134, 140), 1)
    folder = publish_report(run.result, run.prepared, tmp_path, formats=("md",))
    result = AnalysisResult.model_validate_json((folder / "analysis.json").read_bytes())
    impulse = _impulse(result, (100, 130.9, 105, 150, 134), "W5_DEVELOPING")
    (abc,) = (
        row
        for row in result.scenarios
        if row.pattern_type == "ZIGZAG_ABC"
        and row.stage == "C_DEVELOPING"
        and tuple(w.pivot.price for w in row.completed_waves) == (100, 150, 134)
    )
    left = next(t for t in impulse.classical_guidance.targets if t.price == 164.9)
    right = next(t for t in abc.classical_guidance.targets if t.price == 164.9)
    assert left.anchor == right.anchor and left.group != right.group
    assert (left.clause, right.clause) == ("G03", "G16")
    assert {row.group for row in abc.classical_guidance.targets}.isdisjoint(
        row.group for row in impulse.classical_guidance.targets
    )
