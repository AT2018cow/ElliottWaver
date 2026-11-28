"""Distinguish observed index extrema from close proxies and component ranges."""

import pytest
from conftest import make_pivots

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import as_weekly
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.intraday_link import link_intraday_timeframes
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.rules import check_pattern
from elliottwaver.engine.timeframe_link import link_timeframes
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import WICK_UNVERIFIED, AnalysisRequest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.chart_builder import build_plotly

_VALUES = (96, 108, 100, 120, 111, 150, 137, 169, 162)


def _history(direction=1):
    base = demo_bundle("SPX")
    values = (*(110.0 + 0.04 * (i % 3) for i in range(115)), *_VALUES)
    if direction < 0:
        values = tuple(330 - price for price in values)
    rows = tuple(
        bar.model_copy(update=dict(open=p, close=p, low=p, high=p, observed_at=bar.end_at))
        for bar, p in zip(base.bars[: len(values)], values, strict=True)
    )
    return base.model_copy(
        update=dict(
            bars=rows,
            raw_bars=rows,
            as_of=rows[-1].usable_at,
            provenance=base.provenance.model_copy(update={"basis_date": rows[-1].session_date}),
        )
    )


def _run(source):
    request = AnalysisRequest(
        symbol="SPX",
        as_of=source.as_of,
        anchor=source.bars[-7].session_date,
        mode="FROZEN_DATA_REPLAY",
        allow_gaps=True,
    )
    settings = Settings(
        analysis=dict(engine_profile="classical_v1", scales=(0.12, 3.0), top_k=20),
        search=dict(max_subwave_depth=0, max_expansions=8000),
        scoring=dict(min_coverage=0, min_quality=0),
    )
    return build_brief(request, source, settings, include_weekly=False, check_windows=False)


@pytest.mark.parametrize("direction", (1, -1))
def test_default_depth_publishes_observed_leg_directions_without_claiming_child_mode(
    direction, tmp_path
):
    source = _history(direction)
    run = _run(source)
    expected = tuple(bar.bar_id for bar in source.bars[-7:-1])
    scenario = next(
        item
        for item in run.result.scenarios
        if item.pattern_type == "IMPULSE"
        and item.stage == "COMPLETE"
        and tuple(w.pivot.extreme_bar_id for w in item.completed_waves) == expected
    )
    structure = scenario.structure
    root = structure.nodes[0]
    assert (structure.requested_depth, structure.verified_depth) == (0, 0)
    assert [leg.wave_function for leg in root.child_links] == [
        "ACTIONARY",
        "REACTIONARY",
        "ACTIONARY",
        "REACTIONARY",
        "ACTIONARY",
    ]
    assert all(
        leg.status == "PENDING"
        and leg.reason_code == "DEPTH_DISABLED"
        and leg.child_node_id is leg.child_mode is None
        for leg in root.child_links
    )
    measured = next(rule for rule in scenario.rules if rule.rule_id == "W4_NO_OVERLAP")
    assert measured.status == "PASS"
    assert measured.evidence_bar_ids == (source.raw_bars[-3].bar_id,)
    assert measured.known_at == source.raw_bars[-2].usable_at
    path = publish_brief(run, tmp_path, formats=("md", "html"), renderer="svg")
    _, reread = read_brief_report(path)
    assert (
        next(s.structure for s in reread.scenarios if s.scenario_id == scenario.scenario_id)
        == structure
    )
    md = (path / "report.md").read_text()
    assert "作用浪" in md and "反作用浪" in md and "未开启更深层的子浪验证" in md
    assert "作用浪 / 驱动结构" not in md


def test_true_wick_and_component_range_with_the_same_price_do_not_share_rule_evidence():
    bars, points = make_pivots((100, 120, 111, 150, 137, 169))
    # Only the actual 119 wick overlaps the 120 price boundary. Use distinct
    # raw and working identities to check which bar the rule cites.
    bars[4] = bars[4].model_copy(update={"low": 119})
    raw = list(bars)
    raw[4] = raw[4].model_copy(update={"source_revision": "native"})

    def judge(source):
        return {
            rule.rule_id: rule
            for rule in check_pattern(
                "IMPULSE", points, bars, 1, developing=False, classical=True, evidence_bars=source
            )
        }

    overlap = judge(raw)["W4_NO_OVERLAP"]
    assert (overlap.status, overlap.observed, overlap.boundary) == ("FAIL", 119, 120)
    assert overlap.evidence_bar_ids == (raw[4].bar_id,)
    assert overlap.known_at >= raw[4].usable_at
    raw[4] = raw[4].model_copy(update={"range_source": "COMPONENT_EXTREMA"})
    rules = judge(raw)
    assert tuple(rules) == (WICK_UNVERIFIED,)
    assert rules[WICK_UNVERIFIED].status == "PENDING"
    assert rules[WICK_UNVERIFIED].observed is None


@pytest.mark.parametrize("source_kind", ("CLOSE_ONLY", "COMPONENT_EXTREMA"))
def test_incomplete_raw_range_survives_storage_and_cannot_issue_a_count(source_kind, tmp_path):
    source = _history()
    suspect = len(source.bars) - 3
    raw = tuple(
        bar.model_copy(update={"range_source": source_kind}) if i == suspect else bar
        for i, bar in enumerate(source.raw_bars)
    )
    modified = source.model_copy(update={"raw_bars": raw})
    assert (
        modified.snapshot_id != source.snapshot_id
        and raw[suspect].bar_id != source.raw_bars[suspect].bar_id
    )
    store = SnapshotStore(tmp_path / "snapshots")
    recovered = store.load(store.save(modified))
    assert recovered == modified
    weekly = as_weekly(recovered)
    assert any(bar.range_source == "AGGREGATED_UNVERIFIED" for bar in weekly.raw_bars)
    assert all(bar.range_source == "OHLC" for bar in weekly.bars)
    run = _run(recovered)
    assert run.result.status == "INSUFFICIENT_DATA" and not run.result.scenarios
    assert run.result.diagnostics.expansions == 0
    assert any(issue.code == WICK_UNVERIFIED for issue in run.brief.issues)
    assert not run.brief.cards
    chart = build_plotly(run.result, recovered)
    assert suspect not in chart.data[0].x
    assert tuple(chart.data[1].x) == (suspect,)
    assert tuple(chart.data[1].y) == (source.bars[suspect].close,)

    cutoff = source.as_of
    old_daily, old_weekly = object(), object()  # Reject before trusting handed-in conclusions.
    day_rel = link_timeframes(
        old_daily, recovered, old_weekly, weekly, as_of=cutoff, depth=1, classical=True
    )
    intraday_rel = link_intraday_timeframes(
        old_weekly,
        weekly,
        old_daily,
        recovered,
        as_of=cutoff,
        depth=1,
        budget=SearchBudget(1000),
        scales=(1.0,),
        classical=True,
    )
    for relations in (day_rel, intraday_rel):
        assert [(relation.status, relation.reason) for relation in relations] == [
            ("UNDETERMINED", WICK_UNVERIFIED)
        ]


def test_interval_needs_native_confirmation_but_ignores_a_tagged_future_bar():
    prices = (*_VALUES, 161.0)
    bars, _ = make_pivots(prices)
    bars = tuple(bars)
    zz = extract(bars, (1.0,) * len(prices), 0.2, prefix_availability=True)
    points = {pivot.index: pivot for pivot in zz.confirmed}
    left, right = points[2], points[7]
    cutoff = bars[8].usable_at

    def prove(mark):
        raw = tuple(
            row.model_copy(update={"range_source": "CLOSE_ONLY"}) if i == mark else row
            for i, row in enumerate(bars)
        )
        return match_interval(
            left,
            right,
            ("IMPULSE",),
            bars,
            (zz,),
            as_of=cutoff,
            depth=1,
            classical=True,
            budget=SearchBudget(500),
            raw_bars=raw,
        )

    assert prove(8).reason_code == WICK_UNVERIFIED
    assert prove(9).status == "VERIFIED"
