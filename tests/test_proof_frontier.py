from dataclasses import replace
from datetime import timedelta
from random import Random

import pytest
from conftest import make_pivots

from elliottwaver.config import SearchConfig
from elliottwaver.engine.hierarchical import BoundedIntervalCache, IntervalMatch
from elliottwaver.engine.matcher import Candidate, SearchBudget, search
from elliottwaver.engine.proof_frontier import ProofFrontier
from elliottwaver.engine.rules import SHORT_C_PROOF
from elliottwaver.engine.search_facts import anchor_distance_bounds
from elliottwaver.engine.templates import ZIGZAG
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.wave import RuleResult, WaveStructure


def _geometry(limit, *, frontier=None, spent=0):
    bars, _ = make_pivots((115, 100, 138, 113, 149, 119, 157, 126, 173, 150, 181, 164))
    as_of = bars[-1].usable_at
    zz = tuple(extract(bars, [1] * len(bars), scale) for scale in (0.1, 1, 2))
    return search(
        tuple(bars),
        zz,
        (bars[0].session_date,),
        SearchConfig(beam_width=1024),
        advanced=True,
        classical_as_of=as_of,
        budget=SearchBudget(limit, expansions=spent),
        on_proof_frontier=frontier,
    )


def test_unused_proof_loan_does_not_clip_or_restart_geometry():
    checkpoints = []

    def no_work(candidates, budget, allowance):
        checkpoints.append((len(candidates), budget.expansions, allowance))

    baseline, before = _geometry(30, spent=6)
    scheduled, after = _geometry(30, frontier=no_work, spent=6)
    (checkpoint,) = checkpoints
    assert checkpoint[1:] == (24, 6)
    assert 0 < checkpoint[0] <= len(scheduled)
    assert baseline == scheduled
    assert (before.expansions, before.pruned, before.cutoffs) == (
        after.expansions,
        after.pruned,
        after.cutoffs,
    )


def test_shared_loan_keeps_the_complete_geometry_set_when_there_is_enough_work():
    baseline, measured = _geometry(6000)
    assert not measured.truncated
    assert measured.expansions >= 8
    checkpoints = []

    def spend_once(candidates, budget, allowance):
        work = budget.proof_slice(allowance)
        assert work.take()
        budget.charge_proof_slice(work)
        checkpoints.append(len(candidates))

    candidate, final = _geometry(measured.expansions + 2, frontier=spend_once)
    assert len(checkpoints) == 1
    assert baseline == candidate
    assert final.expansions == measured.expansions + 1
    assert not final.truncated


def test_capped_attempt_never_commits_cache_or_reuses_another_confirmation():
    _, points = make_pivots([100, 139, 105, 126, 114])
    required = (RuleResult(rule_id=SHORT_C_PROOF, status="PENDING", reason="需要3腿"),)
    expensive = Candidate(
        ZIGZAG, points[:4], points[-1], 1, "COMPLETE", required, (1.4,), "SHORT_C_ZIGZAG"
    )
    cheap = replace(expensive, completed=(points[0], points[1], points[2], points[-1]))
    ordinary = replace(expensive, rules=())
    shared = BoundedIntervalCache(10)

    def prove(candidate, work, cache):
        cache[(candidate.key,)] = IntervalMatch("VERIFIED")
        if candidate is expensive:
            while work.take():
                pass
            return WaveStructure(root_id="limit", status="SEARCH_LIMITED", nodes=())
        assert candidate is cheap and work.take()
        assert (expensive.key,) not in cache
        return WaveStructure(root_id="witness", status="VERIFIED", nodes=())

    frontier = ProofFrontier(prove, shared)
    outer = SearchBudget(20, expansions=12)
    frontier((ordinary, expensive, cheap), outer, allowance=6)
    assert frontier.attempted == 2 and frontier.expansions == 5
    assert outer.expansions == 17 and not outer.truncated and not outer.cutoffs
    assert (expensive.key,) not in shared and (cheap.key,) in shared
    assert frontier.completed(expensive) is None
    moved = cheap.points[1].model_copy(
        update={"confirmed_at": cheap.points[1].confirmed_at + timedelta(minutes=1)}
    )
    different = replace(cheap, completed=(cheap.points[0], moved, *cheap.points[2:]))
    assert different.key == cheap.key and frontier.completed(different) is None
    assert frontier.completed(cheap).root_id == "witness" and frontier.reused == 1


def test_anchor_distance_bounds_match_independent_layer_enumeration():
    random = Random(4182)
    for _ in range(100):
        first = []
        for index in range(24):
            first.append(random.randint(first[-1] if first else 0, index))
        roots = {i for i in range(len(first)) if random.randrange(12) == 0}
        expected = [0 if i in roots else 6 for i in range(len(first))]
        layer = roots
        for length in range(1, 6):
            layer = {
                right
                for right in range(len(first))
                if any(first[right] <= left < right for left in layer)
            }
            for index in layer:
                expected[index] = min(expected[index], length)
        assert anchor_distance_bounds(first, [i in roots for i in range(len(first))], 5) == tuple(
            expected
        )


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("exact_time", [False, True])
def test_pruned_geometry_matches_all_anchored_candidates_in_the_unpruned_domain(
    direction, exact_time
):
    quotes = [111, 100, 130, 115, 145, 118, 151, 131, 173, 150, 181, 153, 192, 163]
    bars, _ = make_pivots(quotes if direction > 0 else [315 - price for price in quotes])
    as_of = bars[-1].usable_at
    pool = tuple(extract(bars, [1] * len(bars), scale) for scale in (0.1, 1.2))
    anchor = bars[1].start_at if exact_time else bars[1].session_date
    settings = SearchConfig(beam_width=1024, max_expansions=50000, max_bridge_intervals=9)
    options = dict(advanced=True, classical_as_of=as_of)
    original, full_budget = search(bars, pool, (anchor,), settings, **options)
    selected, exact_budget = search(bars, pool, (anchor,), settings, exact_anchor=True, **options)
    expected = [c for c in original if c.completed[0].index == 1]
    assert expected and {c.key: c for c in selected} == {c.key: c for c in expected}
    assert not full_budget.truncated and not exact_budget.truncated
    assert exact_budget.anchor_pruned > 0 and exact_budget.expansions < full_budget.expansions
    reordered, reversed_budget = search(
        bars, pool[::-1], (anchor,), settings, exact_anchor=True, **options
    )
    assert selected == reordered
    assert exact_budget.expansions == reversed_budget.expansions
