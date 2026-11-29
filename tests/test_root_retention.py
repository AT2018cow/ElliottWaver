from dataclasses import replace
from itertools import combinations, pairwise

import pytest
from conftest import make_pivots

from elliottwaver.brief import build_brief, compare_decisions
from elliottwaver.config import CLASSICAL_STRATIFIED_ID, SearchConfig, Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.hierarchical import BoundedIntervalCache
from elliottwaver.engine.matcher import Candidate, SearchBudget, search
from elliottwaver.engine.proof_frontier import ProofFrontier, proof_schedule
from elliottwaver.engine.rules import SHORT_C_PROOF
from elliottwaver.engine.templates import ZIGZAG
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import RuleResult, WaveStructure
from elliottwaver.service import engine_rules_version

STARVATION = (110, 100, 130, 115, 151, 132, 160, 148)


def _search(prices, policy, capacity, *, limit=250, front=None, spent=0, scales=(3,)):
    bars, _ = make_pivots(prices)
    zigs = tuple(extract(bars, [1] * len(bars), scale) for scale in scales)
    found, budget = search(
        bars,
        zigs,
        (bars[0].session_date,),
        SearchConfig(classical_max_candidates=capacity, classical_retention_policy=policy),
        advanced=True,
        classical_as_of=bars[-1].usable_at,
        budget=SearchBudget(limit, expansions=spent),
        on_proof_frontier=front,
    )
    return found, budget, zigs[0]


def _complete_impulses(found):
    return {
        tuple(p.price for p in row.points)
        for row in found
        if row.template.name == "IMPULSE" and row.stage == "COMPLETE" and row.variant is None
    }


def _plain_impulses_oracle(zig):
    """Small all-chronological-choice oracle for the ordinary ending on this tape."""
    possible = set()
    for combo in combinations(zig.confirmed, 6):
        if any(a.kind == b.kind for a, b in pairwise(combo)):
            continue
        direction = 1 if combo[0].kind == "LOW" else -1
        prices = tuple(p.price for p in combo)
        p0, p1, p2, p3, p4, p5 = (direction * p for p in prices)
        if p0 < p2 < p1 < p4 < p3 < p5 and p3 - p2 >= min(p1 - p0, p5 - p4):
            possible.add(prices)
    return possible


@pytest.mark.parametrize("mirror", [False, True])
def test_same_limit_keeps_late_legal_impulse_and_opposite_developing_group(mirror):
    prices = tuple(300 - p for p in STARVATION) if mirror else STARVATION
    old, early, _ = _search(prices, "first_seen", 4)
    new, checked, _ = _search(prices, "stratified_v1", 4)
    expected = tuple(prices[1:7])
    assert len(old) == len(new) == 4 and early.expansions == 1
    assert expected not in _complete_impulses(old)
    assert expected in _complete_impulses(new)
    direction = -1 if mirror else 1
    assert any(row.direction == -direction and row.developing for row in new)
    assert all(rule.status != "FAIL" for row in new for rule in row.rules)
    assert checked.expansions == 32 and checked.cutoffs == {"CANDIDATE_RETENTION_LIMIT"}
    assert checked.root_frontier_stop.reason == "CANDIDATE_RETENTION_LIMIT"
    groups = checked.root_retention.groups
    assert checked.root_retention.peak == 4 and sum(row.retained for row in groups) == 4
    assert sum(row.replaced for row in groups) > 0 and sum(row.declined for row in groups) > 0
    again, repeated, _ = _search(prices, "stratified_v1", 4)
    assert new == again and checked.root_retention == repeated.root_retention


@pytest.mark.parametrize("prices", [STARVATION, tuple(300 - p for p in STARVATION)])
def test_slack_retention_has_exact_legacy_domain_and_matches_independent_ordinary_impulse(prices):
    old, before, zig = _search(prices, "first_seen", 100)
    new, after, _ = _search(prices, "stratified_v1", 100)
    assert not before.truncated and not after.truncated
    assert old == new and len(new) == 44
    assert _plain_impulses_oracle(zig) == {tuple(prices[1:7])}
    assert _complete_impulses(old) == _complete_impulses(new) == _plain_impulses_oracle(zig)
    assert all(not row.replaced and not row.declined for row in after.root_retention.groups)


@pytest.mark.parametrize("prices", [STARVATION, tuple(300 - p for p in STARVATION)])
def test_only_retention_budget_changes_whether_oracle_impulse_is_reached(prices):
    narrow, before, zig = _search(prices, "first_seen", 4)
    wider, after, repeated_zig = _search(prices, "first_seen", 50)
    assert zig == repeated_zig
    expected = {tuple(prices[1:7])}
    assert _plain_impulses_oracle(zig) == expected
    assert _complete_impulses(narrow).isdisjoint(expected)
    assert _complete_impulses(wider) == expected
    assert before.cutoffs == {"CANDIDATE_RETENTION_LIMIT"}
    assert not after.truncated


@pytest.mark.parametrize("prices", [STARVATION, tuple(300 - p for p in STARVATION)])
def test_one_seat_has_no_fixed_up_or_down_reservation(prices):
    selected, budget, _ = _search(prices, "stratified_v1", 1)
    assert _complete_impulses(selected) == {tuple(prices[1:7])}
    assert budget.root_retention.capacity == budget.root_retention.peak == 1


def test_geometry_cannot_spend_reserved_final_proof_budget():
    checkpoints = []

    def early(_candidates, budget, allowance):
        checkpoints.append((budget.expansions, allowance))
        work = budget.proof_slice(allowance)
        while work.expansions < allowance:
            assert work.take()
        budget.charge_proof_slice(work)

    _, budget, _ = _search(STARVATION, "stratified_v1", 64, limit=20, spent=8, front=early)
    assert checkpoints == [(14, 3)]
    assert budget.expansions == 17 and budget.root_retention.proof_reserve == 3
    assert budget.cutoffs == {"ROOT_PROOF_RESERVE"} and budget.truncated
    assert budget.root_frontier_stop.reason == "ROOT_PROOF_RESERVE"


def test_first_mandatory_pass_does_not_spend_all_turns_on_one_direction():
    _, points = make_pivots((110, 100, 130, 119, 124, 112, 121, 108, 117, 105, 114, 103))
    required = (RuleResult(rule_id=SHORT_C_PROOF, status="PENDING", reason="need proof"),)
    sample = Candidate(ZIGZAG, points[:4], points[4], 1, "COMPLETE", required, (1.4,))
    repeated_up = tuple(replace(sample, tip=point) for point in points[4:])
    down = replace(sample, completed=points[4:8], direction=-1)
    optional = replace(sample, rules=())
    cases = (optional, *repeated_up, down)
    signatures = []
    for stratified in (False, True):
        attempted = []

        def witnesses(candidate, _, _cache, *, events=attempted):
            events.append(candidate.direction)
            return WaveStructure(root_id="pending", status="PENDING", nodes=())

        frontier = ProofFrontier(witnesses, BoundedIntervalCache(1), stratified=stratified)
        frontier(cases, SearchBudget(100), allowance=25)
        signatures.append(attempted)
    assert signatures[0] == [1] * 8
    assert signatures[1][:2] == [1, -1] and len(signatures[1]) == 8
    assert proof_schedule(cases, stratified=True)[-1] == optional


def test_classical_policy_has_new_identity_without_reidentifying_old_archives():
    old = Settings(analysis={"engine_profile": "classical_v1"})
    alternate = Settings(
        analysis={"engine_profile": "classical_v1"},
        search={"classical_retention_policy": "stratified_v1"},
    )
    assert (
        old.computation_hash == "398074328f58deeca4a67a862ba1bd644cd6ac717e863820ef90c25371ec104e"
    )
    assert old.computation_hash != alternate.computation_hash
    assert (
        engine_rules_version(alternate) == f"{engine_rules_version(old)}/{CLASSICAL_STRATIFIED_ID}"
    )
    assert (
        Settings().computation_hash
        == Settings(search={"classical_retention_policy": "stratified_v1"}).computation_hash
    )


def test_candidate_policy_change_is_not_reported_as_new_market_evidence():
    source = demo_bundle("000688.SH")
    request = AnalysisRequest(symbol="000688.SH", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
    old = Settings(analysis={"engine_profile": "classical_v1"})
    new = old.model_copy(
        update={
            "search": old.search.model_copy(
                update={"classical_retention_policy": "stratified_v1"},
            )
        }
    )
    before, after = (
        build_brief(request, source, cfg, include_weekly=False, check_windows=False)
        for cfg in (old, new)
    )
    assert before.brief.source_snapshot_id == after.brief.source_snapshot_id
    assert before.brief.input_snapshot_id == after.brief.input_snapshot_id
    history = compare_decisions(
        before.brief,
        after.brief,
        previous_source=before.source,
        current_source=after.source,
        previous_result=before.result,
        current_result=after.result,
    )
    assert history.change == "CONFIG_CHANGED" and history.data_revision == "NONE"

    missing = (*source.bars[:-12], *source.bars[-11:])
    gap = source.model_copy(update={"bars": missing, "raw_bars": missing})
    without_evidence = build_brief(request, gap, new, include_weekly=False, check_windows=False)
    assert without_evidence.result.status == "INSUFFICIENT_DATA"
    assert without_evidence.result.diagnostics.root_retention is None
    assert not without_evidence.brief.reading.observation_references
