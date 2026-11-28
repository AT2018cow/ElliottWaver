from datetime import timedelta
from types import SimpleNamespace

import pytest

from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import background_bundle
from elliottwaver.engine import intraday_link
from elliottwaver.engine.hierarchical import IntervalMatch
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.period_evidence import COMPOUND_PARENT_PENDING
from elliottwaver.schemas.wave import PivotPoint, RuleResult


@pytest.fixture
def frames():
    seed = demo_bundle("SPX", timeframe="15m")
    prices = [107.0] * 16 + [106.0, 108.0, 100.0]
    first = len(prices) - 1
    # An outer 5-3-5-3-5 impulse with independently observable smaller waves.
    for i, target in enumerate((130.0, 115.0, 167.0, 143.0, 184.0)):
        start = prices[-1]
        fractions = (0.27, 0.15, 0.72, 0.50, 1) if i % 2 == 0 else (0.61, 0.34, 1)
        prices.extend(round(start + (target - start) * fraction, 2) for fraction in fractions)
    last = len(prices) - 1
    prices.extend([173.0] * (52 - len(prices)))
    bars = tuple(
        bar.model_copy(
            update=dict(open=price, high=price, low=price, close=price, observed_at=bar.usable_at)
        )
        for bar, price in zip(seed.bars[:52], prices, strict=True)
    )
    child = seed.model_copy(
        update=dict(
            bars=bars,
            raw_bars=bars,
            as_of=bars[-1].usable_at,
            sessions=tuple(sorted({bar.session_date for bar in bars})),
            expected_bar_starts=tuple(bar.start_at for bar in bars),
            provenance=seed.provenance.model_copy(update={"basis_date": bars[-1].session_date}),
        )
    )
    parent = background_bundle(child, "60m", as_of=child.as_of)
    parent_points = []
    for index, side in ((first, "LOW"), (last, "HIGH")):
        start = bars[index].start_at
        i = next(i for i, bar in enumerate(parent.bars) if bar.start_at <= start < bar.end_at)
        parent_bar, confirming = parent.bars[i : i + 2]
        parent_points.append(
            PivotPoint(
                pivot_id=f"parent-{side}",
                index=i,
                extreme_bar_id=parent_bar.bar_id,
                extreme_at=parent_bar.start_at,
                confirmed_at=confirming.usable_at,
                confirmed_bar_id=confirming.bar_id,
                price=prices[index],
                kind=side,
                state="CONFIRMED",
                scale=0.04,
                threshold_at_extreme=0.1,
            )
        )
    return parent, child, tuple(parent_points)


def _scenario(key, points, *, stage="COMPLETE"):
    root = SimpleNamespace(
        node_id=key,
        pattern_type="IMPULSE",
        variant=None,
        stage=stage,
        points=tuple(
            SimpleNamespace(pivot=point, point_id=f"{key}-{i}") for i, point in enumerate(points)
        ),
        child_links=(),
    )
    return SimpleNamespace(
        scenario_id=key, structure=SimpleNamespace(root_id=root.node_id, nodes=(root,))
    )


def _link(frames, parents, work, *, cache_weight=40000, as_of=None, depth=1):
    parent, child, _ = frames
    return intraday_link.link_intraday_timeframes(
        SimpleNamespace(qualified=parents),
        parent,
        SimpleNamespace(qualified=(SimpleNamespace(scenario_id="child"),)),
        child,
        as_of=as_of or child.as_of,
        depth=depth,
        budget=work,
        scales=(0.04,),
        classical=True,
        cache_weight=cache_weight,
    )


def test_classical_intraday_leg_checks_the_interior_adjusted_aggregation(frames):
    parent, child, points = frames
    baseline = _link(frames, (_scenario("original", points),), SearchBudget(5000))
    assert baseline[0].status == "VERIFIED"
    interior = points[0].index + 1
    bar = parent.bars[interior]
    changed = bar.model_copy(update={"high": bar.high + 0.25})
    revised = parent.model_copy(
        update={"bars": (*parent.bars[:interior], changed, *parent.bars[interior + 1 :])}
    )
    (link,) = _link((revised, child, points), (_scenario("original", points),), SearchBudget(5000))
    assert link.status == "UNDETERMINED" and link.relative_degree is None
    assert "PRICE_COORDINATE_MISMATCH" in link.reason


def test_classical_intraday_leg_waits_for_interior_receipt_and_reports_real_cutoff(frames):
    parent, child, points = frames
    parents = (_scenario("original", points),)
    interior = points[0].index + 1
    late = child.as_of + timedelta(seconds=1)
    changed = parent.raw_bars[interior].model_copy(update={"observed_at": late})
    revised = parent.model_copy(
        update={
            "raw_bars": (*parent.raw_bars[:interior], changed, *parent.raw_bars[interior + 1 :])
        }
    )
    (early,) = _link((revised, child, points), parents, SearchBudget(1000, live_evidence=True))
    assert early.status == "UNDETERMINED" and "INCOMPLETE_DATA" in early.reason
    (settled,) = _link(
        (revised, child, points), parents, SearchBudget(1000, live_evidence=True), as_of=late
    )
    assert settled.status == "VERIFIED" and settled.relative_degree.known_at == late

    (stopped,) = _link(frames, parents, SearchBudget(1))
    assert stopped.status != "VERIFIED" and "SEARCH_LIMITED" in stopped.reason


def test_classical_intraday_source_conflict_is_reported_not_silently_dropped(frames):
    parent, child, points = frames
    mismatched = child.model_copy(
        update={"provenance": child.provenance.model_copy(update={"feed": "other-feed"})}
    )
    (row,) = _link(
        (parent, mismatched, points), (_scenario("original", points),), SearchBudget(5000)
    )
    assert row.status == "UNDETERMINED" and "PERIOD_SOURCE_MISMATCH" in row.reason


def test_classical_intraday_same_price_with_a_foreign_parent_bar_is_not_proof(frames):
    _, _, (left, right) = frames
    replaced = left.model_copy(update={"extreme_bar_id": "different-source-bar"})
    (row,) = _link(frames, (_scenario("wrong-bar", (replaced, right)),), SearchBudget(5000))
    assert row.status == "UNDETERMINED" and "PERIOD_PIVOT_MISMATCH" in row.reason


def test_real_verified_leg_reuses_exact_path_but_never_relabels_another_tree(frames, monkeypatch):
    *_, points = frames
    parents = tuple(_scenario(key, points) for key in ("one", "two")) + (
        _scenario("formed-leg-in-developing-parent", points, stage="W3_DEVELOPING"),
    )
    real = intraday_link.match_interval
    calls = []

    def traced(*args, **kwargs):
        calls.append(kwargs["parent_path"])
        return real(*args, **kwargs)

    monkeypatch.setattr(intraday_link, "match_interval", traced)
    work = SearchBudget(9000)
    rows = _link(frames, parents, work)
    assert len(calls) == 2 and not work.truncated
    assert len(rows) == 3 and all(row.status == "VERIFIED" for row in rows)
    assert rows[0].structure.root_id == rows[1].structure.root_id
    assert rows[2].structure.root_id != rows[0].structure.root_id
    for row, parent in zip(rows, parents, strict=True):
        assert row.weekly_point_ids == (f"{parent.scenario_id}-0", f"{parent.scenario_id}-1")
        assert row.relative_degree is not None
        assert row.relative_degree.known_at >= max(point.confirmed_at for point in points)
    calls.clear()
    cold = SearchBudget(9000)
    assert _link(frames, parents, cold, cache_weight=0) == rows
    assert len(calls) == 2 and work.expansions <= cold.expansions


@pytest.mark.parametrize("cites_a_node", [False, True])
def test_only_node_free_grammar_verdict_can_cross_parent_identity(
    frames, monkeypatch, cites_a_node
):
    *_, points = frames
    parents = (
        _scenario("one", points),
        _scenario("two", points, stage="W3_DEVELOPING"),
    )
    calls = []

    def resolve(*args, **kwargs):
        stage = kwargs["parent_path"][-1].stage
        calls.append(stage)
        rules = (
            (
                RuleResult(
                    rule_id="evidence", status="PASS", reason="test", explanation_node_id=stage
                ),
            )
            if cites_a_node
            else ()
        )
        return IntervalMatch("PENDING", rules=rules, reason_code="INDEPENDENT_SCOPE_PROBE")

    monkeypatch.setattr(intraday_link, "match_interval", resolve)
    result = _link(frames, parents, SearchBudget(0))
    assert len(result) == 2
    assert all("INDEPENDENT_SCOPE_PROBE" in row.reason for row in result)
    assert calls == (["COMPLETE", "W3_DEVELOPING"] if cites_a_node else ["COMPLETE"])


def test_search_limit_is_not_a_durable_verdict_and_recovery_reuses_the_proof(frames, monkeypatch):
    *_, points = frames
    parents = (
        _scenario("limited-first", points),
        _scenario("another-query", points, stage="W3_DEVELOPING"),
        _scenario("shared", points),
    )
    real = intraday_link.match_interval
    calls = []

    def limited_first(*args, **kwargs):
        work = kwargs["budget"]
        calls.append((kwargs["parent_path"][-1].stage, work.limit))
        if len(calls) == 1:
            # Simulate a subordinate attempt returning incomplete evidence.
            work.mark_limit("STRUCTURE_LIMIT")
            return IntervalMatch(
                "VERIFIED", template="IMPULSE", points=args[:2], reason_code="BUDGET_EXHAUSTED"
            )
        return real(*args, **kwargs)

    monkeypatch.setattr(intraday_link, "match_interval", limited_first)
    work = SearchBudget(9000)
    rows = {row.weekly_scenario_id: row for row in _link(frames, parents, work)}
    assert [stage for stage, _ in calls] == ["COMPLETE", "W3_DEVELOPING", "COMPLETE"]
    assert calls[-1][1] > calls[0][1]
    assert not work.truncated
    assert all(row.status == "VERIFIED" for row in rows.values())
    assert rows["limited-first"].structure == rows["shared"].structure


def test_repeated_expensive_parent_cannot_spend_the_first_pass_of_unique_queries(
    frames, monkeypatch
):
    *_, points = frames
    repeated = tuple(_scenario(f"expensive-{i}", points) for i in range(20))
    parents = repeated + (
        _scenario("cheap-1", points, stage="W3_DEVELOPING"),
        _scenario("cheap-2", points, stage="W4_DEVELOPING"),
    )
    calls = []

    def mock_search(first, last, *args, **kw):
        stage = kw["parent_path"][-1].stage
        local = kw["budget"]
        calls.append((stage, local.limit))
        if stage == "COMPLETE":
            while local.take():
                pass
            return IntervalMatch("SEARCH_LIMITED", template="IMPULSE")
        assert local.take()
        return IntervalMatch(
            "VERIFIED",
            template="IMPULSE",
            points=(first, last),
            # Keep these two fake answers exact-path-specific.
            rules=(
                RuleResult(rule_id="proof", status="PASS", reason="t", explanation_node_id=stage),
            ),
        )

    monkeypatch.setattr(intraday_link, "match_interval", mock_search)
    work = SearchBudget(12)
    rows = _link(frames, parents, work)
    assert calls == [("COMPLETE", 4), ("W3_DEVELOPING", 4), ("W4_DEVELOPING", 7), ("COMPLETE", 6)]
    assert len(rows) == 22 and work.expansions == work.limit
    assert work.cutoffs == {"INTRADAY_LINK_LIMIT"}
    assert [row.weekly_scenario_id for row in rows[:2]] == ["cheap-1", "cheap-2"]
    assert all(row.status == "PROVISIONAL" for row in rows[:2])
    assert all("SEARCH_LIMITED" in row.reason and not row.daily_point_ids for row in rows[2:])


def test_retry_without_endpoints_does_not_erase_an_already_seen_partial_match(frames, monkeypatch):
    *_, points = frames
    calls = []

    def resolve(first, last, *args, **kw):
        stage = kw["parent_path"][-1].stage
        local = kw["budget"]
        if stage != "COMPLETE":
            return IntervalMatch(
                "PENDING",
                reason_code="NO_STRUCTURE",
                rules=(
                    RuleResult(
                        rule_id="path", status="PASS", reason="t", explanation_node_id=stage
                    ),
                ),
            )
        calls.append(local.limit)
        local.mark_limit("STRUCTURE_LIMIT")
        if len(calls) == 1:
            return IntervalMatch(
                "VERIFIED", template="IMPULSE", points=(first, last), reason_code="BUDGET_EXHAUSTED"
            )
        return IntervalMatch("SEARCH_LIMITED", reason_code="BUDGET_EXHAUSTED")

    monkeypatch.setattr(intraday_link, "match_interval", resolve)
    parents = (_scenario("partial", points), _scenario("other", points, stage="W3_DEVELOPING"))
    work = SearchBudget(10)
    first, second = _link(frames, parents, work)
    assert calls == [5, 10]
    assert first.status == "PROVISIONAL" and first.daily_point_ids
    assert "SEARCH_LIMITED" in first.reason and first.relative_degree is None
    assert second.status == "UNDETERMINED" and "NO_STRUCTURE" in second.reason
    assert work.truncated


def test_completed_equivalent_slot_can_resolve_cutoff_without_more_budget(frames, monkeypatch):
    *_, points = frames
    calls = []

    def resolve(*args, **kw):
        stage = kw["parent_path"][-1].stage
        local = kw["budget"]
        calls.append(stage)
        for _ in range(local.limit):
            assert local.take()
        if stage == "COMPLETE":
            assert not local.take()
            return IntervalMatch("SEARCH_LIMITED", reason_code="BUDGET_EXHAUSTED")
        return IntervalMatch("PENDING", reason_code="KNOWN_SUBDIVISION_SHORTAGE")

    monkeypatch.setattr(intraday_link, "match_interval", resolve)
    work = SearchBudget(6)
    parents = (_scenario("first", points), _scenario("equivalent", points, stage="W3_DEVELOPING"))
    rows = _link(frames, parents, work)
    assert calls == ["COMPLETE", "W3_DEVELOPING"] and work.expansions == work.limit
    assert not work.truncated and work.interval_grammar_cache_hits >= 1
    assert all("KNOWN_SUBDIVISION_SHORTAGE" in row.reason for row in rows)


def test_independent_parent_receipt_is_checked_before_using_the_memo(frames):
    _, child, points = frames
    late = points[-1].model_copy(update={"confirmed_at": child.as_of + timedelta(seconds=1)})
    parents = (_scenario("on-time", points), _scenario("late", (points[0], late)))
    rows = {row.weekly_scenario_id: row for row in _link(frames, parents, SearchBudget(9000))}
    assert rows["on-time"].status == "VERIFIED"
    assert rows["late"].status == "PROVISIONAL" and rows["late"].structure is None


def test_unproved_compound_cannot_schedule_an_intraday_parent_role(frames, monkeypatch):
    *_, points = frames
    parent = _scenario("compound-outline", points)
    root = parent.structure.nodes[0]
    root.pattern_type = parent.pattern_type = "WXY"
    root.variant = parent.variant = None
    parent.stage = "COMPLETE"

    def unexpected(*args, **kwargs):
        pytest.fail("an unproved compound must not assign a named slot for child proof")

    monkeypatch.setattr(intraday_link, "match_interval", unexpected)
    (row,) = _link(frames, (parent,), SearchBudget(5000))
    assert row.relation == "EXACT_LEG" and row.status == "PROVISIONAL"
    assert row.reason == COMPOUND_PARENT_PENDING
    assert row.relative_degree is None and len(row.daily_point_ids) == 2


def test_exhausted_unwitnessed_template_is_not_a_provisional_match(frames, monkeypatch):
    *_, points = frames
    monkeypatch.setattr(
        intraday_link,
        "match_interval",
        lambda *a, **kw: IntervalMatch(
            "SEARCH_LIMITED", template="IMPULSE", reason_code="BUDGET_EXHAUSTED"
        ),
    )
    work = SearchBudget(0)
    (row,) = _link(frames, (_scenario("empty", points),), work)
    assert row.status == row.relation == "UNDETERMINED"
    assert not row.daily_point_ids and row.structure is None
    assert "SEARCH_LIMITED" in row.reason and "INTRADAY_LINK_LIMIT" in work.cutoffs
