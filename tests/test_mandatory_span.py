from dataclasses import replace
from datetime import timedelta

import pytest
from conftest import make_bar, make_pivots

from elliottwaver.engine.component_bounds import REQUIRED_LAYER_REASON, two_layer_spans
from elliottwaver.engine.hierarchical import BoundedIntervalCache, build_structure, match_interval
from elliottwaver.engine.matcher import Candidate, SearchBudget
from elliottwaver.engine.projector import gate_projection, project, project_with_gates
from elliottwaver.engine.rules import check_pattern
from elliottwaver.engine.templates import IMPULSE, ZIGZAG
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.wave import RuleResult


def _bars(prices, direction=1):
    values = prices if direction > 0 else [500 - p for p in prices]
    bars = tuple(make_bar(i, p) for i, p in enumerate(values))
    zz = extract(bars, (1.0,) * len(bars), 0.1, prefix_availability=True)
    return bars, zz, {p.index: p for p in zz.confirmed}


def _match(bars, zz, first, last, *, budget, required=0, gaps=(), cutoff=None):
    return match_interval(
        first,
        last,
        ("IMPULSE",),
        bars,
        (zz,),
        as_of=cutoff or bars[-1].end_at,
        depth=2,
        budget=budget,
        classical=True,
        gaps=gaps,
        required_layers=required,
    )


def test_mandatory_floor_is_derived_from_every_leg_and_role():
    assert two_layer_spans("IMPULSE") == (5, 3, 5, 3, 5)
    assert two_layer_spans("ZIGZAG_ABC") == (5, 3, 5)
    assert two_layer_spans("FLAT") == (3, 3, 5)
    assert two_layer_spans("TRIANGLE") == (13,) * 5
    assert two_layer_spans("DIAGONAL", "LEADING") == (5, 13, 5, 13, 5)
    assert two_layer_spans("DIAGONAL", "ENDING") == (13,) * 5


def test_shallow_match_remains_available_in_optional_depth_and_stop_is_not_budget():
    bars, zz, points = _bars([96, 108, 100, 130, 114, 151, 137, 165, 153])
    ordinary = _match(bars, zz, points[2], points[7], budget=SearchBudget(300))
    assert ordinary.status == "VERIFIED" and ordinary.verified_layers == 1
    budget = SearchBudget(0)
    mandatory = _match(bars, zz, points[2], points[7], budget=budget, required=2)
    assert mandatory.status == "PENDING" and mandatory.reason_code == REQUIRED_LAYER_REASON
    assert budget.expansions == 0 and not budget.truncated and budget.mandatory_capacity_stops == 1
    damaged = _match(
        bars, zz, points[2], points[7], budget=budget, required=2, gaps=(bars[4].start_at,)
    )
    unseen = _match(
        bars, zz, points[2], points[7], budget=budget, required=2, cutoff=bars[7].end_at
    )
    assert damaged.reason_code == "INCOMPLETE_DATA" and unseen.reason_code == "UNCONFIRMED_BOUNDARY"


def _woven_motive(direction, fourth=143.0):
    prices = [96.0, 108.0, 100.0]
    ends = [2]
    for i, target in enumerate((130.0, 115.0, 167.0, fourth, 184.0)):
        first = prices[-1]
        fractions = (0.27, 0.15, 0.72, 0.50, 1) if i % 2 == 0 else (0.61, 0.34, 1)
        prices.extend(round(first + (target - first) * part, 2) for part in fractions)
        ends.append(len(prices) - 1)
    prices.append(173.0)
    return (*_bars(prices, direction), ends)


@pytest.mark.parametrize("direction", [1, -1])
def test_a_real_motive_child_at_the_exact_capacity_boundary_survives(direction):
    bars, zz, points, ends = _woven_motive(direction)
    cutoffs = bars[-1].end_at
    work = SearchBudget(50000)
    evidence = _match(bars, zz, points[2], points[23], budget=work, required=2)
    assert evidence.status == "VERIFIED" and evidence.verified_layers >= 2
    assert [p.index for p in evidence.points] == ends
    assert [leg.status for leg in evidence.structure.nodes[0].child_links] == ["VERIFIED"] * 5
    assert work.expansions < 100  # There is only one partition at the floor.

    # Removing one timely distinct pivot cannot be repaired by keeping a
    # delayed version of the same historical bar in the input catalogue.
    late = points[3].model_copy(update={"confirmed_at": cutoffs + timedelta(hours=1)})
    delayed = replace(zz, confirmed=tuple(late if p.index == 3 else p for p in zz.confirmed))
    stopped = _match(bars, delayed, points[2], points[23], budget=SearchBudget(0), required=2)
    assert stopped.reason_code == REQUIRED_LAYER_REASON


def test_failure_of_the_countable_partition_is_not_failure_of_every_outline():
    bars, zz, points, ends = _woven_motive(1, fourth=128.0)
    layers = tuple(points[i] for i in ends)
    rules = check_pattern("IMPULSE", layers, bars, 1, developing=False, classical=True)
    assert layers[4].price == 128.0 < layers[1].price == 130.0
    assert any(rule.rule_id == "W4_NO_OVERLAP" and rule.status == "FAIL" for rule in rules)
    # There are still directional partitions with insufficient sublegs.
    # The one fully countable partition failed a hard rule, not all outlines.
    work = SearchBudget(50000)
    result = _match(bars, zz, layers[0], layers[-1], budget=work, required=2)
    assert result.status == "PENDING" and result.reason_code == REQUIRED_LAYER_REASON
    assert not work.truncated and work.expansions >= 1


@pytest.mark.parametrize("mandatory_first", [True, False])
def test_shared_interval_cache_distinguishes_optional_and_mandatory_depth(mandatory_first):
    bars, zz, points = _bars([96, 108, 100, 130, 114, 151, 137, 165, 150, 171, 158, 183, 160])
    external = tuple(points[i] for i in (2, 7, 8, 11))
    empty = Candidate(ZIGZAG, external, external[-1], 1, "COMPLETE", (), (0.1,))
    exact = replace(
        empty,
        rules=(
            RuleResult(
                rule_id="SEGMENT_EXTREMA_1", status="PENDING", reason="需要解释越出正统端点的证据"
            ),
        ),
    )
    cache = BoundedIntervalCache(40000)
    work = SearchBudget(3000)

    def prove(item):
        return build_structure(
            item,
            bars,
            (zz,),
            as_of=bars[-1].end_at,
            depth=2,
            coordinate_id="mandatory-cache",
            budget=work,
            classical=True,
            interval_cache=cache,
        ).nodes[0]

    ordered = (exact, empty) if mandatory_first else (empty, exact)
    by_rule = {bool(item.rules): prove(item) for item in ordered}
    pending, optional = by_rule[True], by_rule[False]
    assert pending.child_links[0].status == "PENDING"
    assert pending.child_links[0].reason_code == REQUIRED_LAYER_REASON
    assert optional.child_links[0].status == "VERIFIED"
    assert work.cache_hits > 0 and not work.truncated


def test_gated_projection_keeps_original_level_indexes_when_base_is_reused():
    bars, points = make_pivots((100, 129, 115, 141), developing=True)
    candidate = Candidate(IMPULSE, points[:-1], points[-1], 1, "W3_DEVELOPING", (), (1.4,))
    cutoff = bars[-1].end_at
    base = project(candidate, bars, 5, "shared", cutoff, 0.01)
    gated = gate_projection(candidate, bars, "shared", cutoff, 0.01, base)
    assert gated == project_with_gates(candidate, bars, 5, "shared", cutoff, 0.01)
    linked = [item for item in gated.conditions if item.source_index is not None]
    assert linked and all(base[0][item.source_index] == item.condition for item in linked)
