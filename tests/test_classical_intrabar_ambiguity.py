"""Use real OHLC prefixes with opposite possible paths, without supplying pivots."""

from datetime import timedelta

import pytest
from conftest import make_bar
from pydantic import ValidationError

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_brief, render_brief_summary, render_result
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.zigzag import ZIGZAG_AMBIGUITY_WARNING, ambiguity_evidence, extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import AnalysisResult, RuleResult, WaveScenario
from elliottwaver.service import AnalysisService
from elliottwaver.visualization.brief_formatter import (
    publish_brief,
    read_brief_report,
    rule_evidence,
)
from elliottwaver.visualization.report_formatter import markdown_report


def _quotes(bar, quote, direction):
    opened, high, low, close = quote
    if direction < 0:
        opened, high, low, close = 330 - opened, 330 - low, 330 - high, 330 - close
    return bar.model_copy(
        update=dict(open=opened, high=high, low=low, close=close, observed_at=bar.end_at)
    )


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("opened", (109, 107, 112))
def test_outside_bar_does_not_confirm_a_same_bar_reversal(direction, opened):
    prices = (
        (100, 100, 100, 100),
        (110, 110, 110, 110),
        (opened, 113, 105, 107),
        (106, 111, 106, 106),
    )
    bars = tuple(_quotes(make_bar(i, 100), row, direction) for i, row in enumerate(prices))
    raw = (
        *bars[:2],
        bars[2].model_copy(update={"source_revision": "original index feed"}),
        bars[3],
    )
    prefix = extract(bars[:3], (1.0,) * 3, 2.0, prefix_availability=True, record_conflicts=True)
    assert [(point.state, point.index) for point in prefix.confirmed] == [("SEED", 0)]
    assert prefix.tip.index == 2
    if opened == 109:
        (row,) = ambiguity_evidence((prefix,), raw, bars[2].usable_at)
        (item,) = row.conflicts
        assert row.bar_id == raw[2].bar_id != bars[2].bar_id
        assert row.bar_index == 2 and row.known_at == bars[2].usable_at
        assert (item.kind, item.up_reference_bar_id, item.down_reference_bar_id) == (
            "EXTENSION_AND_REVERSAL",
            raw[1].bar_id,
            raw[1].bar_id,
        )
        expected = (110, 108) if direction > 0 else (222, 220)
        assert (item.up_gate, item.down_gate) == expected
        assert not ambiguity_evidence((prefix,), raw, bars[1].usable_at)
    else:
        assert not prefix.conflicts  # The open already identifies the first touched side.
    later = extract(bars, (1.0,) * 4, 2.0, prefix_availability=True, record_conflicts=True)
    point = later.confirmed[-1]
    assert point.state == "CONFIRMED" and point.index == 2
    assert point.confirmed_bar_id == bars[3].bar_id and point.confirmed_at == bars[3].usable_at


def _history(direction=1):
    base = demo_bundle("SPX")
    quotes = [(100.0, 100.0, 100.0, 100.0)] * 132
    quotes[13:18] = [
        (100, 110, 90, 100),  # First finite ATR sample. Both extremes are still candidates.
        (100, 103, 96, 100),  # The close lies in both startup intervals.
        (105, 112, 98, 112),  # One direction becomes possible without guessing the past.
        (112, 114, 107, 108),  # Both extension and reversal thresholds hit after the open.
        (107, 109, 103, 104),  # The subsequent close alone can confirm the extreme.
    ]
    quotes[18:] = [(104, 104, 104, 104)] * (len(quotes) - 18)
    bars = tuple(
        _quotes(bar, quote, direction) for bar, quote in zip(base.bars, quotes, strict=False)
    )
    return base.model_copy(
        update=dict(
            bars=bars,
            raw_bars=bars,
            as_of=bars[-1].usable_at,
            provenance=base.provenance.model_copy(update={"basis_date": bars[-1].session_date}),
        )
    )


def _settings(retention="first_seen"):
    return Settings(
        analysis=dict(engine_profile="classical_v1", scales=(0.5, 0.25), min_anchor_bars=30),
        search=dict(max_expansions=2000, classical_retention_policy=retention),
    )


@pytest.mark.parametrize("direction", (1, -1))
def test_frozen_brief_issues_cutoff_bound_ambiguity_with_multiple_scales(
    direction, tmp_path, capsys
):
    source = _history(direction)
    cutoff = source.bars[-3].usable_at
    request = AnalysisRequest(symbol="SPX", as_of=cutoff, mode="FROZEN_DATA_REPLAY")
    run = build_brief(request, source, _settings(), include_weekly=False, check_windows=False)
    rows = run.result.diagnostics.zigzag_ambiguities
    assert [row.bar_index for row in rows] == [14, 16]
    expected = ("INITIAL_BOTH_DIRECTIONS", "EXTENSION_AND_REVERSAL")
    for row, kind in zip(rows, expected, strict=True):
        assert row.bar_id == source.raw_bars[row.bar_index].bar_id
        assert row.bar_end_at == row.known_at == source.raw_bars[row.bar_index].usable_at
        assert [item.scale for item in row.conflicts] == [0.25, 0.5]
        assert all(item.kind == kind for item in row.conflicts)
    assert all(
        item.up_reference_bar_id == item.down_reference_bar_id == source.raw_bars[13].bar_id
        for item in rows[0].conflicts
    )
    assert any(
        issue.code == ZIGZAG_AMBIGUITY_WARNING and "2 根" in issue.message
        for issue in run.brief.issues
    )
    path = publish_brief(run, tmp_path, formats=("md", "html"), renderer="svg")
    brief, restored = read_brief_report(path)
    assert restored.diagnostics.zigzag_ambiguities == rows
    assert markdown_report(restored).count("同根双向歧义") == 1
    for filename in ("report.md", "index.html", "daily.html"):
        text = (path / filename).read_text()
        assert "未据此确认转折" in text and "开盘未确定先后" in text
        assert all(row.bar_id in text and row.known_at.isoformat() in text for row in rows)
    render_brief_summary(brief, is_index=True)
    assert "2 根 K 线的双向条件同时满足" in capsys.readouterr().out
    render_brief(brief, restored)
    assert "同根双向歧义" in capsys.readouterr().out
    render_result(restored)
    assert "同根双向歧义" in capsys.readouterr().out

    forged = restored.model_dump(mode="json")
    forged["diagnostics"]["zigzag_ambiguities"][0]["known_at"] = (
        cutoff + timedelta(seconds=1)
    ).isoformat()
    with pytest.raises(ValidationError, match="exceeds the analysis cutoff"):
        AnalysisResult.model_validate(forged)

    # The same market cutoff must agree with a physically shortened input;
    # the prior published evidence must stay put even after a later report.
    truncated = run.prepared
    res = AnalysisService(_settings()).analyze_bundle(request, truncated)
    assert res.result_digest == run.result.result_digest
    later = build_brief(
        request.model_copy(update={"as_of": source.as_of}),
        source,
        _settings(),
        include_weekly=False,
        check_windows=False,
    )
    revised_path = publish_brief(later, tmp_path, formats=())
    assert (
        revised_path != path
        and read_brief_report(revised_path)[1].diagnostics.zigzag_ambiguities == rows
    )
    assert read_brief_report(path)[1].result_digest == restored.result_digest


@pytest.mark.parametrize("retention", ("first_seen", "stratified_v1"))
def test_live_ambiguity_waits_for_an_earlier_raw_receipt_at_the_same_market_cutoff(retention):
    source = _history()
    cutoff = source.bars[-3].usable_at
    late = cutoff + timedelta(seconds=20)
    original = source.raw_bars[13].model_copy(update={"observed_at": late})
    source = source.model_copy(
        update={"raw_bars": (*source.raw_bars[:13], original, *source.raw_bars[14:])}
    )
    service = AnalysisService(_settings(retention))
    request = AnalysisRequest(symbol="SPX", as_of=cutoff, evidence_as_of=cutoff)
    early = service.analyze_bundle(request, source)
    late_report = service.analyze_bundle(
        request.model_copy(update={"evidence_as_of": late}), source
    )
    assert all(
        row.bar_id != source.raw_bars[14].bar_id for row in early.diagnostics.zigzag_ambiguities
    )
    rows = late_report.diagnostics.zigzag_ambiguities
    assert [row.bar_id for row in rows] == [source.raw_bars[i].bar_id for i in (14, 16)]
    assert all(row.known_at == late and row.bar_end_at < cutoff for row in rows)


def test_bearish_wick_evidence_is_rendered_in_actual_price_coordinates():
    scenario = WaveScenario.model_construct(
        pattern_direction="DOWN",
        rules=tuple(
            RuleResult(rule_id=kind, status="PASS", reason="波浪边界", observed=-100, boundary=-99)
            for kind in (
                "ZIGZAG_B_ORIGIN",
                "TRIANGLE_C_INSIDE",
                "TRIANGLE_D_INSIDE",
                "TRIANGLE_E_INSIDE",
            )
        ),
    )
    assert all("实测 100.0000 · 判定边界 99.0000" in line for line in rule_evidence(scenario))
