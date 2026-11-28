"""Proof memoization is allowed to skip work, never to weaken a witness."""

from datetime import timedelta

import pytest
from conftest import make_bar, make_pivots
from test_compound_capacity import _candidate, _woven

from elliottwaver.config import SearchConfig
from elliottwaver.engine import hierarchical, matcher
from elliottwaver.engine.hierarchical import BoundedIntervalCache, build_structure, match_interval
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules, search
from elliottwaver.engine.templates import (
    DIAGONAL,
    WXY,
    ZIGZAG,
    ParentSlot,
    grammar_path,
    interval_grammar,
)
from elliottwaver.engine.zigzag import extract


def test_interval_grammar_separates_active_placement_from_parent_tree_identity():
    full = (ParentSlot("IMPULSE", 2),)
    developing = (ParentSlot("IMPULSE", 2, stage="W4_DEVELOPING"),)
    wave_four = (ParentSlot("IMPULSE", 4),)
    assert interval_grammar(full) == interval_grammar(developing)
    # A triangle can occupy wave 4 but not wave 2.
    assert interval_grammar(full) != interval_grammar(wave_four)
    flat_after_combo = (ParentSlot("WXY", 3), *full)
    flat_before_combo_end = (ParentSlot("WXY", 1), *full)
    assert interval_grammar(flat_after_combo) == interval_grammar(full)
    assert interval_grammar(flat_before_combo_end) != interval_grammar(full)
    # A later descendant's terminal diagonal is legal only in the completed
    # combination's final action component, even when today's child is a flat.
    next_slot = ParentSlot("IMPULSE", 5)
    assert interval_grammar(grammar_path((*flat_before_combo_end, next_slot))) != interval_grammar(
        grammar_path((*flat_after_combo, next_slot))
    )


@pytest.mark.parametrize("direction", [1, -1])
def test_rejected_interval_keeps_all_failed_rules_even_when_earlier_rules_already_fail(direction):
    seed = (106, 108, 100, 130, 95, 120, 119, 151, 140)
    bars = tuple(make_bar(i, v if direction == 1 else 300 - v) for i, v in enumerate(seed))
    zz = extract(bars, (1.0,) * len(bars), 0.1, prefix_availability=True)
    points = {p.index: p for p in zz.confirmed}
    work = SearchBudget(1)
    result = match_interval(
        points[2],
        points[7],
        ("IMPULSE",),
        bars,
        (zz,),
        as_of=bars[-1].usable_at,
        depth=1,
        budget=work,
        classical=True,
    )
    assert result.status == "REJECTED" and not work.truncated
    # Ratios can differ between mirrored prices, but these three hard
    # predicates follow directly from the fixed five-leg shape in both cases.
    assert {"W2_OR_B_ORIGIN", "W3_PROGRESS", "W4_NO_OVERLAP"} <= set(result.failed_rule_ids)
    assert not result.points and result.structure is None and work.expansions == 1


def test_rule_memo_does_not_reuse_another_role_confirmation_or_receipt(monkeypatch):
    original = matcher.candidate_rules
    calls = []

    def record(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(matcher, "candidate_rules", record)
    # Keep the prices a legal contracting wedge so a passing parent row is
    # still materialized under the leading-role path.
    rows, pivots = make_pivots([100, 140, 112, 153, 130, 159])
    bars = tuple(rows)
    budget = SearchBudget(250, live_evidence=True)

    def evaluate(path, points=pivots, raw=bars):
        return budget.interval_rules(
            DIAGONAL, points, bars, raw, 1, 0.01, path, budget.price_extents(bars, raw)
        )

    leading = (ParentSlot("IMPULSE", 1),)
    other_leading = (ParentSlot("ZIGZAG_ABC", 1),)
    invalid = (ParentSlot("IMPULSE", 3),)
    first = evaluate(leading)
    assert evaluate(other_leading) is first
    invalid_rows = evaluate(invalid)
    assert (
        next(r.status for r in invalid_rows[0][1] if r.rule_id == "DIAGONAL_PARENT_ROLE") == "FAIL"
    )
    assert next(r.status for r in first[0][1] if r.rule_id == "DIAGONAL_PARENT_ROLE") == "PASS"
    changed_confirmation = pivots[2].model_copy(
        update={"confirmed_at": pivots[2].confirmed_at + timedelta(seconds=8)}
    )
    evaluate(leading, (*pivots[:2], changed_confirmation, *pivots[3:]))
    later_raw = (
        bars[0].model_copy(update={"observed_at": bars[0].observed_at + timedelta(seconds=1)}),
        *bars[1:],
    )
    assert later_raw[0].bar_id == bars[0].bar_id
    evaluate(leading, raw=later_raw)
    assert len(calls) == 4 and budget.interval_rule_cache_hits == 1


@pytest.mark.parametrize("direction", [1, -1])
def test_complete_small_domain_proofs_identical_with_and_without_grammar_aliases(
    direction, monkeypatch
):
    quotes = [111, 100, 130, 114, 147, 122, 151, 130, 168, 147, 180, 155, 192, 153]
    prices = quotes if direction == 1 else [293 - p for p in quotes]
    bars = tuple(make_bar(i, price) for i, price in enumerate(prices))
    as_of = bars[-1].end_at
    zigzags = tuple(extract(bars, (1.0,) * len(bars), scale) for scale in (0.1, 2.0))
    candidates, geometry = search(
        bars,
        zigzags,
        (bars[0].session_date,),
        SearchConfig(beam_width=1024, max_expansions=100000),
        advanced=True,
        classical_as_of=as_of,
    )
    assert not geometry.truncated and len(candidates) > 100

    def run():
        budget = SearchBudget(100000)
        cache = BoundedIntervalCache(40000)
        proofs = {
            candidate.key: build_structure(
                candidate,
                bars,
                zigzags,
                as_of=as_of,
                coordinate_id="independent-memo-test",
                depth=1,
                budget=budget,
                variant=candidate.variant,
                classical=True,
                interval_cache=cache,
            )
            for candidate in candidates
        }
        assert not budget.truncated
        return proofs, budget

    memo, used = run()
    monkeypatch.setattr(hierarchical, "interval_grammar", lambda path: ("exact-parent", path))
    exact, reference = run()
    assert memo == exact  # Includes status, structure identity, all points, clocks and rules.
    assert used.interval_grammar_cache_hits > 0 and used.interval_rule_cache_hits > 0
    assert used.expansions < reference.expansions


def test_reused_zero_work_stop_cannot_poison_a_later_funded_proof():
    prices = (84, 78, 94, 85, 107, 98, 112, 104, 108, 100, 115, 108, 125, 117, 130, 119)
    bars = tuple(make_bar(i, p) for i, p in enumerate(prices))
    zz = extract(bars, (1.0,) * len(bars), 2.0)
    by_index = {point.index: point for point in zz.confirmed}
    points = tuple(by_index[i] for i in (1, 6, 9, 14))
    ((variant, rules),) = candidate_rules(
        ZIGZAG, points, bars, 1, "COMPLETE", 0.01, True, classical=True
    )
    candidate = Candidate(ZIGZAG, points, points[-1], 1, "COMPLETE", rules, (2.0,), variant)

    def prove(budget, cache):
        return build_structure(
            candidate,
            bars,
            (zz,),
            as_of=bars[-1].end_at,
            coordinate_id="stop-test",
            depth=1,
            budget=budget,
            variant=variant,
            classical=True,
            interval_cache=cache,
        )

    work = SearchBudget(0)
    cache = BoundedIntervalCache(1000)
    first = prove(work, cache)
    denied = work.denied_expansions
    assert first.status == "SEARCH_LIMITED" and denied >= 1
    assert prove(work, cache) == first and work.interval_stop_cache_hits >= 1
    assert work.denied_expansions == 2 * denied
    assert {"EXPANSION_LIMIT", "STRUCTURE_LIMIT"} <= work.cutoffs
    work.limit = 10000
    funded = prove(work, cache)
    assert funded.status == "VERIFIED"
    assert funded == prove(SearchBudget(10000), BoundedIntervalCache(1000))


def test_nested_proof_cache_keeps_parent_paths_and_actual_raw_receipts_separate():
    bars, zz, points = _woven("ZZZ")
    bars = tuple(bar.model_copy(update={"observed_at": bar.end_at}) for bar in bars)
    variant = "DOUBLE_ZIGZAG"
    candidate = _candidate(WXY, variant, bars, points, 1)
    parent_a = (ParentSlot("WXY", 2, "DOUBLE_ZIGZAG"),)
    parent_b = (ParentSlot("WXYXZ", 2, "TRIPLE_ZIGZAG"),)
    w = ParentSlot("WXY", 1, variant)
    assert interval_grammar((*parent_a, w)) == interval_grammar((*parent_b, w))
    cache = BoundedIntervalCache(40000)
    revision_index = points[1].index
    later = bars[revision_index].model_copy(
        update={"observed_at": bars[-1].end_at + timedelta(seconds=2)}
    )
    assert later.bar_id == bars[revision_index].bar_id
    revised = (*bars[:revision_index], later, *bars[revision_index + 1 :])

    def prove(path, raw, cache, budget):
        return build_structure(
            candidate,
            bars,
            (zz,),
            as_of=bars[-1].end_at,
            coordinate_id="distinct-raw-receipt",
            depth=0,
            budget=budget,
            variant=variant,
            raw_bars=raw,
            classical=True,
            parent_path=path,
            interval_cache=cache,
        )

    first = prove(parent_a, bars, cache, SearchBudget(2000))
    assert first.status == "VERIFIED" and first.nodes[0].verified_depth == 0
    assert first.nodes[0].child_links[0].child_node_id
    warm = SearchBudget(0)
    assert prove(parent_a, bars, cache, warm) == first
    assert warm.expansions == 0 and not warm.truncated and warm.cache_hits > 0

    alternative = prove(parent_b, bars, cache, SearchBudget(2000))
    assert alternative.status == "VERIFIED" and alternative.root_id != first.root_id
    assert (
        alternative.nodes[0].child_links[0].child_node_id
        != first.nodes[0].child_links[0].child_node_id
    )
    assert alternative == prove(parent_b, bars, BoundedIntervalCache(0), SearchBudget(2000))

    # Frozen proof still uses nominal bar availability, but its retained raw
    # receipt metadata must reflect the actual input, even with equal bar IDs.
    later_frozen = prove(parent_a, revised, cache, SearchBudget(2000))
    assert later_frozen == prove(parent_a, revised, BoundedIntervalCache(0), SearchBudget(2000))
    assert later_frozen.status == "VERIFIED" and later_frozen != first
    assert later_frozen.nodes[0].points[1].extreme_observed_at == later.observed_at
    child = next(
        node
        for node in later_frozen.nodes
        if node.node_id == later_frozen.nodes[0].child_links[0].child_node_id
    )
    assert child.points[-1].extreme_observed_at == later.observed_at

    timely = prove(parent_a, bars, cache, SearchBudget(2000, live_evidence=True))
    assert timely.status == "VERIFIED"
    late_live = prove(parent_a, revised, cache, SearchBudget(2000, live_evidence=True))
    assert late_live == prove(
        parent_a, revised, BoundedIntervalCache(0), SearchBudget(2000, live_evidence=True)
    )
    assert late_live.status != "VERIFIED"
    assert late_live.nodes[0].child_links[0].child_node_id is None
