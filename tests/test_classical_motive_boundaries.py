"""Use real root detection and original bars at separately calculated motive boundaries."""

from datetime import timedelta
from fractions import Fraction

import pytest

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.matcher import SearchBudget, candidate_rules
from elliottwaver.engine.rules import wave5_length_cap
from elliottwaver.engine.templates import DIAGONAL, IMPULSE
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.settlement import SettlementStore
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.report_formatter import publish_report


def _source(prices, direction, *, future=(), exact_calendar=False):
    base = demo_bundle("SPX")
    # Stable ATR warmup and an anchoring swing. No supplied pivots or candidate.
    p0 = prices[0]
    pre = [p0 + direction * (10 + 0.04 * (i % 3)) for i in range(112)]
    pre.extend((p0 - 4 * direction, p0 + 9 * direction))
    points = (*pre, *prices, *future)
    templates = base.bars
    sessions = base.sessions
    if exact_calendar:
        first, last = base.bars[0].session_date, base.bars[len(points) - 1].session_date
        cal = load_calendar(base.instrument, first, last + timedelta(days=12))
        market = tuple(s for s in cal.sessions if s.date >= first)
        sessions = tuple(s.date for s in market)
        templates = tuple(
            bar.model_copy(
                update={
                    "session_date": s.date,
                    "start_at": s.open_at,
                    "end_at": s.close_at,
                    "observed_at": s.close_at,
                    "available_at": s.close_at,
                }
            )
            for bar, s in zip(base.bars, market, strict=False)
        )
    bars = tuple(
        bar.model_copy(update=dict(open=p, high=p, low=p, close=p, observed_at=bar.end_at))
        for bar, p in zip(templates[: len(points)], points, strict=True)
    )
    snapshot = base.model_copy(
        update={
            "bars": bars,
            "raw_bars": bars,
            "sessions": sessions,
            "as_of": bars[-1].end_at,
            "provenance": base.provenance.model_copy(
                update={
                    "basis_date": bars[-1].session_date,
                    "requested_end": bars[-1].session_date,
                }
            ),
        }
    )
    start = len(pre)
    expected = tuple(range(start, start + len(prices)))
    req = AnalysisRequest(
        symbol="SPX",
        mode="FROZEN_DATA_REPLAY",
        as_of=bars[expected[-1]].end_at,
        anchor=bars[start].session_date,
    )
    settings = Settings(
        analysis=dict(engine_profile="classical_v1", top_k=20, scales=(0.035, 0.8)),
        search=dict(max_expansions=8400, max_subwave_depth=1, max_bridge_intervals=5),
        scoring=dict(min_quality=0, min_coverage=0, unclear_below=0),
    )
    return snapshot, req, settings, expected


def _matched(context, pattern, stage, expected):
    return tuple(
        s
        for s in context.qualified
        if s.pattern_type == pattern
        and s.stage == stage
        and tuple(w.pivot.index for w in s.completed_waves) == expected
    )


def _pivots(context, *indices):
    confirmed = {}
    for scale in context.zigzags:
        for point in scale.confirmed:
            confirmed.setdefault(point.index, point)
    assert all(i in confirmed for i in indices), (indices, tuple(confirmed))
    return tuple(confirmed[i] for i in indices)


def _rule(scenario, rule_id):
    (rule,) = (row for row in scenario.rules if row.rule_id == rule_id)
    return rule


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(
    ("leg", "offset"),
    [(leg, offset) for leg in ("second", "fourth") for offset in (0.01, 0, -0.01)],
)
def test_ordinary_impulse_origin_and_overlap_use_an_actual_one_tick_boundary(
    direction,
    leg,
    offset,
    tmp_path,
):
    def mirror(p):
        return p if direction > 0 else 360 - p

    # For the second wave the origin is absolute. For the fourth wave the
    # relevant line is the first wave end, not the second wave end.
    touch = 100 if leg == "second" else 120
    positive = round(touch + offset, 2)
    status = "PASS" if offset > 0 else "FAIL"
    prices = (
        100,
        120,
        positive if leg == "second" else 110,
        156,
        positive if leg == "fourth" else 136,
        177,
        153,
    )
    source, req, settings, indices = _source(tuple(map(mirror, prices)), direction)
    ctx = AnalysisService(settings).analyze_with_context(req, source)
    assert not ctx.result.diagnostics.search_truncated
    pivots = _pivots(ctx, *indices[:6])
    prepared = prepare_bundle(req, source)
    rule_id = "W2_OR_B_ORIGIN" if leg == "second" else "W4_NO_OVERLAP"
    terminal = _matched(ctx, "IMPULSE", "COMPLETE", indices[:6])
    if status == "PASS":
        (sc,) = terminal
        observed = _rule(sc, rule_id)
        saved = publish_report(ctx.result, prepared, tmp_path, formats=("md",))
        readback = AnalysisResult.model_validate_json((saved / "analysis.json").read_text())
        assert (
            next(s for s in readback.scenarios if s.scenario_id == sc.scenario_id).rules == sc.rules
        )
    else:
        assert not terminal
        ((_, rules),) = candidate_rules(
            IMPULSE,
            pivots,
            prepared.bars,
            direction,
            "COMPLETE",
            0.01,
            True,
            classical=True,
            reject_fast=True,
        )
        (observed,) = rules
    assert (observed.rule_id, observed.status) == (rule_id, status)
    assert (observed.observed, observed.boundary) == (
        direction * mirror(positive),
        direction * mirror(touch),
    )
    offending = prepared.raw_bars[indices[2 if leg == "second" else 4]]
    assert observed.evidence_bar_ids == (offending.bar_id,)
    assert observed.known_at >= offending.end_at


@pytest.mark.parametrize(
    ("direction", "prices", "passed"),
    [
        (1, (100, 120, 110, 132, 125, 151, 140), True),
        (1, (100, 122, 116, 138, 130, 160, 150), False),
        (-1, (200, 160, 180, 144, 158, 125, 143), True),
        (-1, (200, 160, 180, 146, 155, 120, 143), False),
    ],
)
def test_shortest_rule_resolves_percentages_not_equal_point_distances(direction, prices, passed):
    source, req, settings, idx = _source(prices, direction)
    ctx = AnalysisService(settings).analyze_with_context(req, source)
    assert not ctx.result.diagnostics.search_truncated
    p0, p1, p2, p3, p4, p5 = map(lambda x: Fraction(str(x)), prices[:6])
    exact = (direction * (p1 - p0) / p0, direction * (p3 - p2) / p2, direction * (p5 - p4) / p4)
    assert (exact[1] >= min(exact[0], exact[2])) is passed
    matches = _matched(ctx, "IMPULSE", "COMPLETE", idx[:6])
    selected = _pivots(ctx, *idx[:6])
    if passed:
        (sc,) = matches
        rule = _rule(sc, "W3_NOT_SHORTEST")
    else:
        assert not matches
        ((_, (rule,)),) = candidate_rules(
            IMPULSE,
            selected,
            prepare_bundle(req, source).bars,
            direction,
            "COMPLETE",
            0.01,
            True,
            classical=True,
            reject_fast=True,
        )
    assert rule.rule_id == "W3_NOT_SHORTEST"
    assert rule.status == ("PASS" if passed else "FAIL")
    assert rule.observed == pytest.approx(100 * float(exact[1]))
    assert rule.boundary == pytest.approx(100 * float(min(exact[0], exact[2])))


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("offset", (0.01, 0, -0.01))
def test_third_advances_or_remains_pending_while_it_is_still_developing(direction, offset):
    edge = round(120 + offset, 2)

    def mirror(p):
        return p if direction > 0 else 360 - p

    prices = tuple(map(mirror, (100, 120, 110, edge, 116)))
    source, req, settings, idx = _source(prices, direction)
    service = AnalysisService(settings)
    finished = service.analyze_with_context(req, source)
    active = req.model_copy(update={"as_of": source.bars[idx[3]].end_at})
    early = service.analyze_with_context(active, prepare_bundle(active, source))
    assert (
        not early.result.diagnostics.search_truncated
        and not finished.result.diagnostics.search_truncated
    )
    (first,) = _matched(early, "IMPULSE", "W3_DEVELOPING", idx[:3])
    assert _rule(first, "W3_PROGRESS").status == ("PASS" if offset > 0 else "PENDING")
    paths = _matched(finished, "DIAGONAL", "W4_DEVELOPING", idx[:4])
    _pivots(finished, *idx[:4])
    if offset > 0:
        (path,) = paths
        assert _rule(path, "W3_PROGRESS").status == "PASS"
    else:
        assert not paths
        points = _pivots(finished, *idx[:4])
        tip = next(z.tip for z in finished.zigzags if z.tip and z.tip.index == idx[4])
        ((_, (rule,)),) = candidate_rules(
            DIAGONAL,
            (*points, tip),
            prepare_bundle(req, source).bars,
            direction,
            "W4_DEVELOPING",
            0.01,
            True,
            classical=True,
            reject_fast=True,
        )
        assert (rule.rule_id, rule.status, rule.observed, rule.boundary) == (
            "W3_PROGRESS",
            "FAIL",
            direction * mirror(edge),
            direction * mirror(120),
        )


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("offset", (0.01, 0, -0.01))
def test_diagonal_wave_four_uses_wave_two_not_the_cash_overlap_line(direction, offset):
    def mirror(p):
        return p if direction > 0 else 360 - p

    edge = round(110 + offset, 2)
    prices = tuple(map(mirror, (100, 120, 110, 134, edge)))
    source, req, settings, idx = _source(prices, direction)
    ctx = AnalysisService(settings).analyze_with_context(req, source)
    assert not ctx.result.diagnostics.search_truncated
    points = _pivots(ctx, *idx[:4])
    example = _matched(ctx, "DIAGONAL", "W4_DEVELOPING", idx[:4])
    assert not _matched(ctx, "IMPULSE", "W4_DEVELOPING", idx[:4])
    if offset > 0:
        (choice,) = example
        rule = _rule(choice, "W4_NO_FULL_RETRACE")
        assert rule.status == "PASS"
        assert not any(row.rule_id == "W4_NO_OVERLAP" for row in choice.rules)
    else:
        assert not example
        tip = next(z.tip for z in ctx.zigzags if z.tip and z.tip.index == idx[4])
        ((_, (rule,)),) = candidate_rules(
            DIAGONAL,
            (*points, tip),
            prepare_bundle(req, source).bars,
            direction,
            "W4_DEVELOPING",
            0.01,
            True,
            classical=True,
            reject_fast=True,
        )
        assert rule.status == "FAIL"
    assert (rule.rule_id, rule.observed, rule.boundary) == (
        "W4_NO_FULL_RETRACE",
        direction * mirror(edge),
        direction * mirror(110),
    )


@pytest.mark.parametrize(
    ("direction", "ends", "cap"),
    [(1, (100, 130, 125, 150, 140), 168), (-1, (160, 120, 125, 100, 115), 92)],
)
@pytest.mark.parametrize("relative_tick", (-1, 0, 1))
def test_completed_length_bound_agrees_in_real_root_and_interval(
    direction,
    ends,
    cap,
    relative_tick,
):
    close = round(cap + direction * relative_tick * 0.01, 2)
    p0, p1, p2, p3, p4 = map(Fraction, ends)
    assert p4 * p3 / p2 == cap
    first, third = direction * (p1 - p0) / p0, direction * (p3 - p2) / p2
    last = direction * (Fraction(str(close)) - p4) / p4
    assert third < first
    legal = third >= min(first, last)
    assert legal is (relative_tick <= 0)
    source, req, settings, idx = _source((*ends, close, cap - direction * 8), direction)
    prepared = prepare_bundle(req, source)
    service = AnalysisService(settings)
    context = service.analyze_with_context(req, prepared)
    assert not context.result.diagnostics.search_truncated
    points = _pivots(context, *idx[:6])
    matched = _matched(context, "IMPULSE", "COMPLETE", idx[:6])
    direct = candidate_rules(
        IMPULSE,
        points,
        prepared.bars,
        direction,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        reject_fast=True,
    )
    ((_, rules),) = direct
    rule = next(row for row in rules if row.rule_id == "W3_NOT_SHORTEST")
    assert rule.status == ("PASS" if legal else "FAIL")
    assert rule.observed == pytest.approx(float(100 * third))
    assert rule.boundary == pytest.approx(float(100 * min(first, last)))
    budget = SearchBudget(8400)
    interval = match_interval(
        points[0],
        points[-1],
        ("IMPULSE",),
        prepared.bars,
        context.zigzags,
        as_of=req.as_of,
        depth=1,
        budget=budget,
        classical=True,
        coordinate_id=prepared.provenance.price_coordinate_id,
        raw_bars=prepared.raw_bars,
    )
    assert not budget.truncated
    if legal:
        (scenario,) = matched
        assert interval.status == "VERIFIED" and interval.points == points
        assert _rule(scenario, "W3_NOT_SHORTEST") == rule
        assert next(r for r in interval.rules if r.rule_id == rule.rule_id) == rule
    else:
        assert not matched and interval.status != "VERIFIED"


def _book_slice(source, last):
    bars = source.raw_bars[: last + 1]
    return source.model_copy(
        update={
            "bars": bars,
            "raw_bars": bars,
            "as_of": bars[-1].usable_at,
            "provenance": source.provenance.model_copy(
                update={
                    "basis_date": bars[-1].session_date,
                    "requested_end": bars[-1].session_date,
                }
            ),
        }
    )


@pytest.mark.parametrize(
    ("direction", "starts", "cap", "future"),
    [
        (1, (100, 130, 125, 150, 140, 152), 168, (168, 168.01, 161, 157, 155, 154)),
        (-1, (160, 120, 125, 100, 115, 98), 92, (92, 91.99, 97, 101, 105, 106)),
    ],
)
def test_wave_five_exact_touch_and_next_tick_settle_the_same_issued_condition(
    direction,
    starts,
    cap,
    future,
    tmp_path,
):
    source, req, settings, idx = _source(starts, direction, future=future, exact_calendar=True)
    issued = idx[-1]
    run = build_brief(req, source, settings, include_weekly=False, check_windows=False)
    assert not run.result.diagnostics.search_truncated
    (scenario,) = (
        row
        for row in run.result.scenarios
        if row.pattern_type == "IMPULSE"
        and row.stage == "W5_DEVELOPING"
        and tuple(w.pivot.index for w in row.completed_waves) == idx[:5]
    )
    assert _rule(scenario, "W5_LENGTH_CAP").status == "PASS"
    (case,) = (row for row in run.brief.outlook.cases if row.scenario_id == scenario.scenario_id)
    (frozen,) = (row for row in case.conditions if row.role == "INVALIDATION")
    assert frozen.condition.price == cap
    side, op = ("HIGH", ">") if direction > 0 else ("LOW", "<")
    assert (frozen.condition.side, frozen.condition.op) == (side, op)
    for zone in scenario.target_zones:
        assert zone.high <= cap if direction > 0 else zone.low >= cap
    archive = publish_brief(run, tmp_path / "reports", formats=("md", "html"), renderer="svg")
    archived, _ = read_brief_report(archive)
    (loaded,) = (row for row in archived.outlook.cases if row.scenario_id == scenario.scenario_id)
    assert loaded == case
    for name in ("report.md", "index.html"):
        assert f"{cap:g}" in (archive / name).read_text()
    store = SettlementStore(tmp_path / "cache")
    store.register_brief(archived, archive)
    tag = "OUTLOOK_TARGET_FIRST_5D_V1"

    def touches():
        row = store.revisions(archived.brief_digest, tag, scenario.scenario_id)[-1]
        return next(
            obs
            for obs in row["condition_audit"]["first_touches"]
            if obs["frozen"]["role"] == "INVALIDATION"
        )

    first, second = source.raw_bars[issued + 1 : issued + 3]
    assert first.close == cap and second.close == round(cap + direction * 0.01, 2)
    store.settle_brief(archived, archive, _book_slice(source, issued + 1))
    before = touches()
    assert before["status"] != "TRIGGERED" and before["bar_id"] is None
    store.settle_brief(archived, archive, source)
    after = touches()
    assert after["status"] == "TRIGGERED" and after["bar_id"] == second.bar_id
    assert after["observed_price"] == second.close
    assert after["frozen"] == frozen.model_dump(mode="json")
    observed = AnalysisService(settings)

    def development_at(bar):
        updated = req.model_copy(update={"as_of": bar.usable_at})
        context = observed.analyze_with_context(updated, prepare_bundle(updated, source))
        assert not context.result.diagnostics.search_truncated
        return _matched(context, "IMPULSE", "W5_DEVELOPING", idx[:5])

    (touch,) = development_at(first)
    evidence = _rule(touch, "W5_LENGTH_CAP")
    assert evidence.status == "PASS" and evidence.evidence_bar_ids == (first.bar_id,)
    assert evidence.boundary == evidence.observed == direction * cap
    assert not development_at(second)


@pytest.mark.parametrize(
    ("direction", "prices", "outside", "following", "denominator"),
    [
        (
            1,
            (50000.01, 66055.06, 55000.12, 72660.71, 69357.88, 80000),
            91628.77,
            78000,
            27500065500012,
        ),
        (
            -1,
            (55000.02, 37574.27, 50000.11, 34158.49, 35866.38, 30000),
            24502.77,
            28000,
            27500070500022,
        ),
    ],
)
def test_penny_quotes_with_distinct_almost_equal_percentages_keep_the_exact_cap(
    direction,
    prices,
    outside,
    following,
    denominator,
):
    p0, p1, p2, p3, p4 = map(lambda value: Fraction(str(value)), prices[:5])
    first, third = direction * (p1 - p0) / p0, direction * (p3 - p2) / p2
    assert first - third == Fraction(1, denominator)
    exact = p4 * p3 / p2
    assert 0 < direction * (Fraction(str(outside)) - exact) < Fraction(".01")
    assert (
        wave5_length_cap(prices, direction) is None
    )  # Existing CLI profile keeps its frozen semantics.
    source, req, settings, idx = _source(prices, direction, future=(outside, following))
    svc = AnalysisService(settings)
    prefix = svc.analyze_with_context(req, prepare_bundle(req, source))
    (sc,) = _matched(prefix, "IMPULSE", "W5_DEVELOPING", idx[:5])
    assert _rule(sc, "W5_LENGTH_CAP").boundary == direction * float(exact)
    (cap,) = (item for item in sc.conditions if item.kind == "INVALIDATION")
    side, op = ("HIGH", ">") if direction > 0 else ("LOW", "<")
    assert (cap.side, cap.op, cap.price) == (side, op, float(exact))
    mature = req.model_copy(update={"as_of": source.as_of})
    after = svc.analyze_with_context(mature, prepare_bundle(mature, source))
    assert (
        not prefix.result.diagnostics.search_truncated
        and not after.result.diagnostics.search_truncated
    )
    # Wave five's still-observable pivot exists, so absence is a rules decision, not a ZigZag miss.
    _pivots(after, *idx[:5], idx[-1] + 1)
    assert not _matched(after, "IMPULSE", "COMPLETE", (*idx[:5], idx[-1] + 1))


@pytest.mark.parametrize(
    ("direction", "prices"),
    [(1, (100, 120, 110, 132, 125, 145)), (-1, (200, 160, 180, 144, 158, 136))],
)
def test_exact_percentage_tie_does_not_issue_a_wave_five_cap(direction, prices):
    source, req, settings, idx = _source(prices, direction)
    context = AnalysisService(settings).analyze_with_context(req, prepare_bundle(req, source))
    (scenario,) = _matched(context, "IMPULSE", "W5_DEVELOPING", idx[:5])
    assert _rule(scenario, "W3_NOT_SHORTEST").status == "PASS"
    assert not any(rule.rule_id == "W5_LENGTH_CAP" for rule in scenario.rules)
    assert not any(level.kind == "INVALIDATION" for level in scenario.conditions)
