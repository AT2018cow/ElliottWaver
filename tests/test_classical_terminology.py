"""F08 is an explanation of witnessed structure, not another classifier."""

from datetime import timedelta

import pytest
from conftest import make_bar

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_brief, render_brief_summary, render_result
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import StructureNode, WaveParentOption, WaveStructure
from elliottwaver.visualization.brief_formatter import (
    brief_html,
    brief_markdown,
    publish_brief,
    read_brief_report,
)
from elliottwaver.visualization.brief_text import classical_purpose_text
from elliottwaver.visualization.report_formatter import markdown_report, publish_report


@pytest.fixture(scope="module")
def daily_run():
    source = demo_bundle("SPX")
    request = AnalysisRequest(symbol="SPX", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
    settings = Settings(
        analysis={"engine_profile": "classical_v1", "scales": (1.4,)},
        search={"max_subwave_depth": 0},
    )
    return build_brief(request, source, settings, include_weekly=False, check_windows=False)


def _option(parent, label, number, at, *, parent_direction="UP"):
    return WaveParentOption(
        parent_key=f"{parent}/{label}",
        parent_pattern=parent,
        wave_label=label,
        leg_number=number,
        relation="EXACT_LEG",
        status="VERIFIED",
        relative_levels=1,
        evidence_bar_ids=("start", "end"),
        parent_node_id="parent",
        child_node_id="child",
        parent_direction=parent_direction,
        parent_witness_at=at,
    )


def test_purpose_needs_a_visible_parent_and_does_not_infer_the_long_term(daily_run):
    brief = daily_run.brief
    at = brief.as_of
    root = StructureNode(
        node_id="root",
        pattern_type="IMPULSE",
        timeframe="1d",
        direction="UP",
        stage="COMPLETE",
        points=(),
        status="VERIFIED",
    )
    structure = WaveStructure(version="classical_structure_v1", root_id="root", nodes=(root,))
    broad = _option("IMPULSE", "3", 3, at)
    corrective = _option("ZIGZAG_ABC", "C", 3, at)
    original = brief.cards[0]
    upward = original.model_copy(
        update={
            "structure": structure,
            "pattern_type": "IMPULSE",
            "pattern_direction": "UP",
            "degree": "GRAND_SUPERCYCLE",
            "parent_options": (),
        }
    )
    # Neither a named degree nor coarse containment establishes this purpose.
    assert classical_purpose_text(upward, as_of=at) is None
    provisional = WaveParentOption(
        parent_key="window-overlap",
        parent_pattern="FLAT",
        wave_label="A",
        leg_number=1,
        relation="CONTAINED",
        status="PROVISIONAL",
    )
    assert (
        classical_purpose_text(
            upward.model_copy(update={"parent_options": (provisional,)}), as_of=at
        )
        is None
    )
    late = broad.model_copy(update={"parent_witness_at": at + timedelta(seconds=1)})
    with_parent = upward.model_copy(update={"parent_options": (late,)})
    assert classical_purpose_text(with_parent, as_of=at) is None
    positive = classical_purpose_text(with_parent, as_of=at + timedelta(seconds=1))
    assert "对应数字浪 3" in positive and "只有排除" in positive
    early = brief.model_copy(update={"cards": (with_parent,)})
    observed = early.model_copy(update={"evidence_as_of": at + timedelta(seconds=1)})
    for render in (brief_markdown, brief_html):
        assert positive not in render(early)
        assert positive in render(observed)
    rebound = classical_purpose_text(
        upward.model_copy(update={"parent_options": (corrective,)}), as_of=at
    )
    assert "上行是调整内的反弹" in rebound and "不据此判定长期反转" in rebound
    mixed = classical_purpose_text(
        upward.model_copy(update={"parent_options": (corrective, broad)}), as_of=at
    )
    assert "不能统一判作" in mixed
    down = upward.model_copy(
        update={
            "pattern_direction": "DOWN",
            "parent_options": (_option("IMPULSE", "5", 5, at, parent_direction="DOWN"),),
        }
    )
    regression = classical_purpose_text(down, as_of=at)
    assert "回归" in regression and "不是长期熊市判定" in regression


@pytest.mark.parametrize("direction", [1, -1])
def test_obsolete_irregular_outline_does_not_bypass_standard_subdivision(direction):
    # B retraces independently 23/30 < 90%; C stops four points short of A.
    # The actual alternating turns have no room for the required 5–3–5.
    values = (112, 100, 130, 107, 126, 118)
    bars = tuple(make_bar(i, 115 + (price - 115) * direction) for i, price in enumerate(values))
    zz = extract(bars, [1.0] * len(bars), 0.1, prefix_availability=True)
    pivots = {point.index: point for point in zz.confirmed}
    assert set(range(1, 5)) <= pivots.keys()
    matched = match_interval(
        pivots[1],
        pivots[4],
        ("FLAT", "ZIGZAG_ABC"),
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        depth=1,
        budget=SearchBudget(1000),
        classical=True,
    )
    assert matched.status != "VERIFIED"
    assert matched.variant != "RUNNING_FLAT"
    assert matched.variant is None or matched.variant == "SHORT_C_ZIGZAG"


def test_full_reports_and_receipts_keep_terminology_separate_from_the_decision(
    daily_run, tmp_path, capsys, monkeypatch
):
    run = daily_run
    monkeypatch.setenv("COLUMNS", "190")
    origin = run.brief.model_dump(mode="json"), run.result.model_dump(mode="json")
    md = brief_markdown(run.brief, run.result)
    html = brief_html(run.brief, run.result)
    analysis = markdown_report(run.result)
    assert all("数字 2、4 本身是调整" in name for name in (md, html, analysis))
    assert all("第三浪延长" in name for name in (md, html, analysis))
    assert all("双重回撤不是第五浪延长后的硬规则" in name for name in (md, html, analysis))
    assert md.index("经典术语与旧称") > md.index("核对依据")
    assert html.index("经典术语与旧称") > html.index("核对依据")
    render_brief(run.brief, run.result)
    assert "irregular type 2" in capsys.readouterr().out
    render_result(run.result)
    assert "irregular type 2" in capsys.readouterr().out
    render_brief_summary(run.brief, is_index=True, automatic=True)
    assert "irregular type 2" not in capsys.readouterr().out

    brief_path = publish_brief(run, tmp_path, formats=("md", "html"), renderer="svg")
    saved, saved_result = read_brief_report(brief_path)
    assert (saved.model_dump(mode="json"), saved_result.model_dump(mode="json")) == origin
    assert "irregular type 2" in (brief_path / "report.md").read_text()
    assert "irregular type 2" in (brief_path / "index.html").read_text()
    assert "irregular type 2" not in (brief_path / "brief.json").read_text()
    analysis_path = publish_report(run.result, run.prepared, tmp_path, formats=("md",))
    assert "irregular type 2" in (analysis_path / "report.md").read_text()
    old = run.brief.model_copy(update={"engine_version": "old/default"})
    assert "irregular type 2" not in brief_markdown(old)
