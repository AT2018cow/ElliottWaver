"""Native prices and archive regressions for the four independent-review findings."""

from datetime import UTC, date, datetime, time, timedelta
from itertools import groupby
from types import SimpleNamespace

import pytest
from test_classical_motive_boundaries import _source
from test_classical_zigzag_issuance import _abc_fixture, _find
from test_compound_capacity import _component
from test_period_triangle_subdivision import _nested_tape

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_result
from elliottwaver.compound_grammar import COMPOUND_PROOF
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import as_weekly
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.engine.hierarchical import build_structure, match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules
from elliottwaver.engine.period_evidence import COMPOUND_PARENT_PENDING, compound_parent_witness
from elliottwaver.engine.rules import SHORT_C_PROOF
from elliottwaver.engine.templates import TRIANGLE, WXY, ParentSlot
from elliottwaver.engine.timeframe_link import link_timeframes
from elliottwaver.engine.zigzag import extract, merged_confirmed
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import ScoreBreakdown, WaveLabel, WaveRelation, WaveScenario
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.brief_formatter import (
    publish_brief,
    read_brief_report,
    rule_evidence,
)
from elliottwaver.visualization.brief_text import candidate_title


def _rule(scenario, rule_id):
    return next(r for r in scenario.rules if r.rule_id == rule_id)


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize("endpoint", (99, 100, 101))
def test_interval_keeps_the_root_compound_direction_even_without_net_progress(side, endpoint):
    prices, marks = [100], [0]
    for price in (150, 65, endpoint):
        _component(prices, price, "Z")
        marks.append(len(prices) - 1)
    prices.append(prices[-1] - 8)
    if side < 0:
        prices = [350 - p for p in prices]
    source, request, settings, indices = _source(prices, side, exact_calendar=True)
    request = request.model_copy(update={"as_of": source.as_of})
    settings = settings.model_copy(
        update={
            "search": settings.search.model_copy(
                update={"max_expansions": 50000, "max_subwave_depth": 0, "max_bridge_intervals": 21}
            ),
            "analysis": settings.analysis.model_copy(
                update={"scales": (0.035, 0.8, 3.5), "top_k": 20, "min_anchor_bars": 6}
            ),
        }
    )
    bundle = prepare_bundle(request, source)
    context = AnalysisService(settings).analyze_with_context(request, bundle)
    assert not context.result.diagnostics.search_truncated
    native = tuple(indices[i] for i in marks)
    direction = "UP" if side > 0 else "DOWN"
    (root,) = (
        row
        for row in context.qualified
        if row.variant == "DOUBLE_ZIGZAG"
        and row.stage == "COMPLETE"
        and tuple(w.pivot.index for w in row.completed_waves) == native
    )
    assert root.pattern_direction == direction and root.structure.status == "VERIFIED"
    assert _rule(root, COMPOUND_PROOF).status == "PASS"
    starts = {point.index: point for point in merged_confirmed(context.zigzags, request.as_of)}
    budget = SearchBudget(12000)
    child = match_interval(
        starts[native[0]],
        starts[native[-1]],
        ("WXY",),
        bundle.bars,
        context.zigzags,
        as_of=request.as_of,
        depth=2,
        budget=budget,
        classical=True,
        raw_bars=bundle.raw_bars,
        coordinate_id=bundle.provenance.price_coordinate_id,
    )
    assert not budget.truncated
    assert (child.status, child.variant) == ("VERIFIED", "DOUBLE_ZIGZAG")
    assert child.candidate().direction == side
    assert child.structure.nodes[0].direction == direction
    assert tuple(p.index for p in child.points) == native
    assert _rule(child.structure.nodes[0], COMPOUND_PROOF).status == "PASS"
    if side > 0 and endpoint == 99:
        proof_at = compound_parent_witness(root, bundle, request.as_of, live=False)
        assert proof_at == _rule(root, COMPOUND_PROOF).known_at
        assert (
            compound_parent_witness(root, bundle, proof_at - timedelta(microseconds=1), live=False)
            is None
        )


@pytest.mark.parametrize("missing", (False, True))
@pytest.mark.parametrize("violation", (False, True))
def test_gap_can_hide_a_wick_but_cannot_hide_an_observed_violation(
    missing, violation, tmp_path, capsys
):
    source, request, settings, indices = _source(
        (100, 125, 112, 169, 162, 156, 143, 188, 176), 1, exact_calendar=True
    )
    request = request.model_copy(update={"as_of": source.as_of, "allow_gaps": True})
    settings = settings.model_copy(
        update={"search": settings.search.model_copy(update={"max_subwave_depth": 0})}
    )
    point_ids = tuple(source.bars[indices[i]].bar_id for i in (0, 1, 2, 3, 6, 7))
    rows = list(source.bars)
    if violation:
        rows[indices[5]] = rows[indices[5]].model_copy(update={"low": 124})
    if missing:
        del rows[indices[4]]
    snapshot = source.model_copy(update={"bars": tuple(rows), "raw_bars": tuple(rows)})
    if missing and not violation:
        strict = (
            AnalysisService(settings)
            .analyze_with_context(request.model_copy(update={"allow_gaps": False}), snapshot)
            .result
        )
        assert strict.status == "INSUFFICIENT_DATA"
    run = build_brief(request, snapshot, settings, include_weekly=False, check_windows=False)
    path = publish_brief(run, tmp_path, formats=("md",))
    brief, analysis = read_brief_report(path)
    assert not analysis.diagnostics.search_truncated
    candidates = tuple(
        s
        for s in analysis.scenarios
        if s.pattern_type == "IMPULSE"
        and s.stage == "COMPLETE"
        and tuple(w.pivot.extreme_bar_id for w in s.completed_waves) == point_ids
    )
    if violation:
        assert not candidates
        return
    (count,) = candidates
    rule = _rule(count, "W4_NO_OVERLAP")
    assert _rule(count, "W2_OR_B_ORIGIN").status == "PASS"
    assert rule.boundary == 125
    if not missing:
        assert rule.status == "PASS" and rule.observed == 143 and rule.known_at is not None
        return
    assert analysis.status == "OK" and any(issue.code == "ALLOWED_GAPS" for issue in brief.issues)
    assert rule.status == "PENDING" and rule.observed is None and rule.known_at is None
    assert not rule.evidence_bar_ids
    assert count.structure.status == "PENDING"
    assert _rule(count, "SEGMENT_EXTREMA_4").status == "PENDING"
    assert any(f"证据不足 · {rule.reason}" in row for row in rule_evidence(count))
    render_result(analysis)
    assert "轮廓已闭合 · 必要结构待证" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize(
    ("side", "final", "unsplit", "pending"),
    (
        (1, 139.99, True, True),
        (-1, 139.99, True, True),
        (1, 139.99, False, False),
        (1, 140.01, False, False),
    ),
)
def test_brief_headline_distinguishes_confirmed_abcs_from_an_unproved_short_c(
    side, final, unsplit, pending, tmp_path, capsys, monkeypatch
):
    source, request, settings, ends, _ = _abc_fixture(side, final=final, unsplit_c=unsplit)
    run = build_brief(request, source, settings, include_weekly=False, check_windows=False)
    path = publish_brief(run, tmp_path, formats=("md", "html"), renderer="svg")
    brief, analysis = read_brief_report(path)
    (case,) = _find(analysis.scenarios, ends)
    card = next(card for card in brief.cards if card.scenario_id == case.scenario_id)
    title = candidate_title(case)
    assert title == candidate_title(card)
    if pending:
        assert case.structure.status == "PENDING" and case.variant is None
        assert _rule(case, SHORT_C_PROOF).status == _rule(case, "C_PROGRESS").status == "PENDING"
        assert title.endswith("轮廓已闭合 · 必要结构待证")
    elif final < 140:
        assert title.endswith("结构已完成")
        assert case.structure.status == "VERIFIED"
        assert case.variant == "SHORT_C_ZIGZAG" and _rule(case, SHORT_C_PROOF).status == "PASS"
    else:
        assert _rule(case, "C_PROGRESS").status == "PASS"
        assert all(rule.rule_id != SHORT_C_PROOF for rule in case.rules)
        assert case.structure.status == "PENDING"
        assert (case.structure.verified_depth, case.structure.requested_depth) == (1, 2)
        assert [(link.wave_label, link.status) for link in case.structure.nodes[0].child_links] == [
            (label, "VERIFIED") for label in ("A", "B", "C")
        ]
        assert title.endswith("轮廓已闭合 · 首层分浪已证，深层待证")
        assert "结构已完成" not in title
    for name in ("report.md", "index.html"):
        assert title in (path / name).read_text()
    monkeypatch.setenv("COLUMNS", "180")
    render_result(analysis)
    assert title in " ".join(capsys.readouterr().out.split())


def test_native_weekly_gap_matches_an_explicit_calendar_grid():
    daily, request, settings, marks = _source((100, 125, 112, 169, 156, 143, 188, 176), 1)
    first = date(2020, 1, 6)
    stamps = tuple(first + timedelta(weeks=i) for i in range(len(daily.bars)))
    sessions = tuple(day + timedelta(days=i) for day in stamps for i in range(5))
    rows = tuple(
        b.model_copy(
            update=dict(
                session_date=day + timedelta(days=4),
                start_at=datetime.combine(day, time(14, 30), UTC),
                end_at=datetime.combine(day + timedelta(days=4), time(21), UTC),
                available_at=datetime.combine(day + timedelta(days=4), time(21), UTC),
            )
        )
        for day, b in zip(stamps, daily.bars, strict=True)
    )
    i = marks[4]
    missing = (*rows[:i], *rows[i + 1 :])
    snapshots = tuple(
        MarketDataBundle(
            instrument=daily.instrument,
            timeframe="1w",
            bars=bars,
            raw_bars=bars,
            as_of=rows[-1].end_at,
            sessions=sessions,
            provenance=daily.provenance.model_copy(update={"basis_date": rows[-1].session_date}),
            expected_bar_starts=grid,
        )
        for bars, grid in ((rows, ()), (missing, ()), (missing, tuple(b.start_at for b in rows)))
    )
    clean, inferred, explicit = snapshots
    request = request.model_copy(
        update={
            "as_of": clean.as_of,
            "timeframe": "1w",
            "anchor": rows[marks[0]].session_date,
        }
    )
    settings = settings.model_copy(
        update={
            "search": settings.search.model_copy(update={"max_subwave_depth": 0}),
        }
    )
    service = AnalysisService(settings)
    assert [len(proof_gap_times(bundle)) for bundle in snapshots] == [0, 1, 1]
    assert all(
        service.analyze_bundle(request, bundle).status == "INSUFFICIENT_DATA"
        for bundle in (inferred, explicit)
    )
    endpoints = tuple(rows[marks[j]].bar_id for j in (0, 1, 2, 3, 5, 6))
    for allow, expected, bundle in (
        (False, "PASS", clean),
        (True, "PENDING", inferred),
        (True, "PENDING", explicit),
    ):
        context = service.analyze_with_context(
            request.model_copy(update={"allow_gaps": allow}), bundle
        )
        (count,) = tuple(
            s
            for s in context.qualified
            if s.pattern_type == "IMPULSE"
            and s.stage == "COMPLETE"
            and tuple(w.pivot.extreme_bar_id for w in s.completed_waves) == endpoints
        )
        assert _rule(count, "W4_NO_OVERLAP").status == expected


def test_nested_daily_triangle_does_not_certify_a_role_in_an_unproved_weekly_compound():
    source, marks = _nested_tape(5, 1)
    source = source.model_copy(update={"sessions": tuple(bar.session_date for bar in source.bars)})
    weekly = as_weekly(source)

    def pivots(bundle):
        atr = calculate(bundle.bars).atr
        return tuple(
            extract(bundle.bars, atr, s, prefix_availability=True)
            for s in (0.035, 0.05, 0.12, 0.85, 2)
        )

    weeks, days = pivots(weekly), pivots(source)
    known = merged_confirmed(weeks, source.as_of)

    def weekly_extreme(index, kind):
        day = source.bars[index]
        return next(
            p
            for p in known
            if p.kind == kind
            and p.price == day.close
            and weekly.bars[p.index].session_date.isocalendar()[:2]
            == day.session_date.isocalendar()[:2]
        )

    a, b, x = (
        weekly_extreme(i, kind)
        for i, kind in zip((marks[2], marks[3], marks[-1]), ("LOW", "HIGH", "LOW"), strict=True)
    )
    y = next(p for p in known if p.index > x.index and p.kind == "HIGH" and p.price > 140)
    weekly_points = (a, b, x, y)
    rules = dict(
        candidate_rules(WXY, weekly_points, weekly.bars, 1, "COMPLETE", 0.01, True, classical=True)
    )["DOUBLE_ZIGZAG"]
    tree = build_structure(
        Candidate(WXY, weekly_points, y, 1, "COMPLETE", rules, (0.035,), "DOUBLE_ZIGZAG"),
        weekly.bars,
        weeks,
        as_of=source.as_of,
        coordinate_id=weekly.provenance.price_coordinate_id,
        depth=1,
        budget=SearchBudget(5000),
        timeframe="1w",
        classical=True,
        variant="DOUBLE_ZIGZAG",
        raw_bars=weekly.raw_bars,
    )
    assert tree.status == "PENDING" and _rule(tree.nodes[0], COMPOUND_PROOF).status == "PENDING"
    upper = WaveScenario(
        scenario_id="weekly-compound-outline",
        name="weekly outline",
        pattern_type="WXY",
        pattern_direction="UP",
        next_leg_bias="DOWN",
        stage="COMPLETE",
        completed_waves=tuple(
            WaveLabel(label=label, pivot=p)
            for label, p in zip(WXY.labels, weekly_points, strict=True)
        ),
        developing_tip=y,
        rules=tree.nodes[0].rules,
        structure=tree,
        score=ScoreBreakdown(quality_score=0, fit_score=0, coverage=0, evidence=()),
    )
    high = SimpleNamespace(qualified=(upper,), result=SimpleNamespace(scenarios=(upper,)))
    left, right = marks[3], marks[-1]
    native = {point.index: point for point in merged_confirmed(days, source.as_of)}
    child = match_interval(
        native[left],
        native[right],
        ("TRIANGLE",),
        source.bars,
        days,
        as_of=source.as_of,
        depth=1,
        budget=SearchBudget(12000),
        classical=True,
        raw_bars=source.raw_bars,
        coordinate_id=source.provenance.price_coordinate_id,
        parent_path=(ParentSlot("IMPULSE", 4),),
    )
    assert child.status == "VERIFIED"
    local = WaveScenario(
        scenario_id="independently-proved-triangle",
        name="local triangle",
        pattern_type="TRIANGLE",
        variant=child.variant,
        pattern_direction=child.structure.nodes[0].direction,
        next_leg_bias="UNKNOWN",
        stage="COMPLETE",
        completed_waves=tuple(
            WaveLabel(label=label, pivot=p)
            for label, p in zip(TRIANGLE.labels, child.points, strict=True)
        ),
        developing_tip=child.points[-1],
        rules=child.structure.nodes[0].rules,
        structure=child.structure,
        score=upper.score,
    )
    for candidates in ((), (local,)):
        low = SimpleNamespace(
            qualified=candidates, result=SimpleNamespace(scenarios=candidates), zigzags=days
        )
        rows = link_timeframes(
            low,
            source,
            high,
            weekly,
            as_of=source.as_of,
            depth=1,
            classical=True,
            budget=SearchBudget(12000),
        )
        (relation,) = tuple(row for row in rows if row.parent_wave_label == "X")
        assert (relation.relation, relation.status, relation.reason) == (
            "EXACT_LEG",
            "PROVISIONAL",
            COMPOUND_PARENT_PENDING,
        )
        assert relation.daily_point_ids == tuple(source.bars[i].bar_id for i in (left, right))
        assert all(row.status != "VERIFIED" and row.relative_degree is None for row in rows)
        assert WaveRelation.model_validate_json(relation.model_dump_json()) == relation


def test_last_x_waits_for_the_complete_weekly_partition():
    prices = [107, 110, 95, 112, 100]
    marks = [len(prices) - 1]
    for quote, shape in zip((140, 115, 150), "ZTZ", strict=True):
        _component(prices, quote, shape)
        marks.append(len(prices) - 1)
    prices += [145, 138, 143, 146, 152]
    seed = demo_bundle("SPX")
    monday = date(2021, 1, 4)
    sessions = load_calendar(
        seed.instrument, monday, monday + timedelta(weeks=len(prices) + 1)
    ).sessions
    weeks = groupby(
        (s for s in sessions if s.date >= monday), key=lambda s: s.date.isocalendar()[:2]
    )
    bars = []
    for i, (price, (_, week)) in enumerate(zip(prices, weeks, strict=False)):
        sessions = tuple(week)
        # The final session holds the weekly extreme, exactly once.
        offset = -0.02 if i and price > prices[i - 1] else 0.02
        for j, session in enumerate(sessions):
            quote = price if j == len(sessions) - 1 else price + offset
            bars.append(
                seed.bars[0].model_copy(
                    update=dict(
                        open=quote,
                        high=quote,
                        low=quote,
                        close=quote,
                        session_date=session.date,
                        start_at=session.open_at,
                        end_at=session.close_at,
                        available_at=session.close_at,
                        observed_at=session.close_at,
                    )
                )
            )
    rows = tuple(bars)
    daily = seed.model_copy(
        update={
            "bars": rows,
            "raw_bars": rows,
            "as_of": rows[-1].end_at,
            "sessions": tuple(row.session_date for row in rows),
            "provenance": seed.provenance.model_copy(
                update={"basis_date": rows[-1].session_date, "requested_end": rows[-1].session_date}
            ),
        }
    )
    weekly = as_weekly(daily)
    assert len(weekly.bars) == len(prices)

    def pivots(bundle):
        return (extract(bundle.bars, (1.0,) * len(bundle.bars), 0.1, prefix_availability=True),)

    weekly_pivots = pivots(weekly)
    points_by_index = {p.index: p for p in weekly_pivots[0].confirmed}
    match = match_interval(
        points_by_index[marks[0]],
        points_by_index[marks[-1]],
        ("WXY",),
        weekly.bars,
        weekly_pivots,
        as_of=daily.as_of,
        depth=2,
        budget=SearchBudget(12000),
        timeframe="1w",
        classical=True,
        raw_bars=weekly.raw_bars,
        coordinate_id=weekly.provenance.price_coordinate_id,
        compound_triangle_role=("DOUBLE_ZIGZAG", 2),
    )
    assert match.status == "VERIFIED" and tuple(p.index for p in match.points) == tuple(marks)
    root = match.structure.nodes[0]
    upper = WaveScenario(
        scenario_id="proved-weekly-wxy",
        name="weekly compound",
        pattern_type="WXY",
        variant=match.variant,
        pattern_direction="UP",
        next_leg_bias="DOWN",
        stage="COMPLETE",
        completed_waves=tuple(
            WaveLabel(label=label, pivot=p)
            for label, p in zip(WXY.labels, match.points, strict=True)
        ),
        developing_tip=match.points[-1],
        rules=root.rules,
        structure=match.structure,
        score=ScoreBreakdown(quality_score=0, fit_score=0, coverage=0, evidence=()),
    )
    proof_at = compound_parent_witness(upper, weekly, daily.as_of, live=False)
    assert proof_at == _rule(root, COMPOUND_PROOF).known_at
    assert proof_at > match.points[2].confirmed_at
    market_before_proof = weekly.model_copy(update={"as_of": proof_at - timedelta(microseconds=1)})
    assert compound_parent_witness(upper, market_before_proof, proof_at, live=True) is None
    low = SimpleNamespace(qualified=(), result=SimpleNamespace(scenarios=()), zigzags=pivots(daily))
    high = SimpleNamespace(qualified=(upper,), result=SimpleNamespace(scenarios=(upper,)))

    def last_x(cutoff):
        return tuple(
            row
            for row in link_timeframes(
                low,
                daily,
                high,
                weekly,
                as_of=cutoff,
                depth=1,
                classical=True,
                budget=SearchBudget(16000),
            )
            if row.parent_wave_label == "X"
        )

    (early,) = last_x(proof_at - timedelta(microseconds=1))
    assert early.reason == COMPOUND_PARENT_PENDING
    assert early.status == "PROVISIONAL" and early.relative_degree is None
    triangles = tuple(
        row
        for row in last_x(proof_at)
        if row.status == "VERIFIED"
        and row.structure is not None
        and row.structure.nodes[0].pattern_type == "TRIANGLE"
    )
    assert triangles
    assert all(row.relative_degree.known_at == proof_at for row in triangles)
    assert all(WaveRelation.model_validate_json(r.model_dump_json()) == r for r in triangles)
