"""G14 from actual pivot extraction, ranking, and issued report readback."""

from datetime import timedelta
from math import sqrt

import pytest
from test_classical_alternation import _exact, _guide_rows, _tape
from test_classical_ratio_guidance import _daily, _impulse

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_brief
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.service import AnalysisService
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report


@pytest.mark.parametrize("direction", (1, -1))
def test_appearance_weight_can_change_main_and_alternate_without_changing_hard_rules(
    direction,
    tmp_path,
    capsys,
):
    source, request, config, marks = _tape(
        ((120,), (112, 115, 109), (160,), (142, 149, 136), (182,)),
        direction,
    )
    weighted_cfg = config.model_copy(
        update={
            "classical_guidance": config.classical_guidance.model_copy(
                update={"appearance_rank_weight": 5}
            )
        }
    )
    base = AnalysisService(config).analyze_with_context(request, source)
    weighted = AnalysisService(weighted_cfg).analyze_with_context(request, source)
    assert base.result.config_hash != weighted.result.config_hash
    standard, modified = (
        {row.scenario_id: row for row in run.qualified} for run in (base, weighted)
    )
    assert standard.keys() == modified.keys()
    for key, scenario in standard.items():
        other = modified[key]
        assert scenario.rules == other.rules and scenario.conditions == other.conditions
        assert scenario.structure == other.structure
        assert scenario.score == other.score.model_copy(update={"appearance_rank_bonus": 0})
    assert [s.pattern_type for s in base.result.scenarios[:2]] == ["DIAGONAL", "IMPULSE"]
    assert [s.pattern_type for s in weighted.result.scenarios[:2]] == ["IMPULSE", "DIAGONAL"]
    expected = 5 * (sqrt(20 / 51) + sqrt(20 / 46) + sqrt(11 / 24)) / 3
    primary = _exact(weighted.result, "IMPULSE", marks)
    assert primary.score.appearance_rank_bonus == pytest.approx(expected)
    rows = _guide_rows(primary.classical_guidance, "G14")
    prices, times = (rows[f"appearance_2_4_{unit}"] for unit in ("price", "time"))
    assert (prices.denominator, prices.numerator, prices.value) == (11, 24, 24 / 11)
    assert (times.denominator, times.numerator, times.value) == (3, 3, 1)
    assert times.bar_ids == prices.bar_ids == tuple(source.raw_bars[i].bar_id for i in marks[1:5])
    assert times.known_at == prices.known_at == primary.completed_waves[4].pivot.confirmed_at
    early = build_classical_guidance(
        primary, source, as_of=times.known_at - timedelta(microseconds=1)
    )
    assert "appearance_2_4_time" not in _guide_rows(early, "G14")

    run = build_brief(request, source, weighted_cfg, include_weekly=False, check_windows=False)
    archive = publish_brief(run, tmp_path, formats=("md", "html"), renderer="svg")
    brief, result = read_brief_report(archive)
    card = brief.cards[0]
    assert card.scenario_id == primary.scenario_id
    assert card.appearance_rank_bonus == pytest.approx(expected)
    assert brief.cards[1].pattern_type == "DIAGONAL"
    assert card.classical_guidance == result.scenarios[0].classical_guidance
    text = "同级浪 2 与 4 · 价幅 11 / 24 点 · 交易栏 3 / 3"
    for name in ("report.md", "index.html"):
        report = (archive / name).read_text()
        assert text in report and "不改变质量分或硬规则" in report
        assert "外观不能替代规则或证据" in report
    render_brief(brief, result)
    assert text in capsys.readouterr().out

    if direction == 1:
        off = weighted_cfg.model_copy(
            update={
                "classical_guidance": weighted_cfg.classical_guidance.model_copy(
                    update={"disabled": ("G14",)}
                )
            }
        )
        plain = AnalysisService(off).analyze_with_context(request, source)
        assert [s.scenario_id for s in plain.qualified] == [s.scenario_id for s in base.qualified]
        assert not _guide_rows(plain.result.scenarios[0].classical_guidance, "G14")
        strict = weighted_cfg.model_copy(
            update={"scoring": weighted_cfg.scoring.model_copy(update={"min_quality": 49.3})}
        )
        assert primary.score.quality_score < 49.3 < primary.score.ranking_score
        filtered = AnalysisService(strict).analyze_with_context(request, source)
        assert primary.scenario_id not in {s.scenario_id for s in filtered.qualified}


def test_appearance_keeps_endpoint_amplitude_but_not_time_through_a_gap():
    levels = (100, 108, 120, 111, 180, 150, 156, 169, 181, 170)
    target = (100, 120, 111, 180, 150, 181)
    clean = _impulse(_daily(levels, 1).result, target, "COMPLETE")
    missing = _impulse(_daily(levels, 1, drop_inner=True).result, target, "COMPLETE")
    for case in (clean, missing):
        measure = _guide_rows(case.classical_guidance, "G14")["appearance_1_3_price"]
        assert (measure.denominator, measure.numerator, measure.value) == (20, 69, 69 / 20)
    complete, gap = (
        _guide_rows(s.classical_guidance, "G14")["appearance_1_3_time"] for s in (clean, missing)
    )
    assert (complete.denominator, complete.numerator) == (2, 1)
    assert gap.status == "UNAVAILABLE" and gap.value is None
