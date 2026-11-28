"""Independent checks of the graph/range accelerators, without market ranking."""

from datetime import timedelta
from itertools import combinations, pairwise
from random import Random

import pytest
from conftest import make_bar, make_pivots

from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.search_facts import (
    PrefixExtents,
    PrefixWitnesses,
    directional_paths,
    has_short_directional_partition,
)
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.wave import RelativeDegree


def test_original_interval_extent_compares_equal_prices_and_late_availability():
    bars = tuple(make_bar(i, p) for i, p in enumerate((100, 105, 105, 98, 98, 102)))
    late = bars[-1].end_at + timedelta(hours=3)
    bars = (*bars[:2], bars[2].model_copy(update={"available_at": late}), *bars[3:])
    ranges = PrefixExtents(bars, limit=1)
    inclusive = ranges.range(1, 4)
    assert (inclusive.low, inclusive.high) == (98, 105)
    assert (inclusive.low_index, inclusive.high_index) == (3, 1)
    assert inclusive.available_at == late
    assert ranges.range(1, 4) is inclusive
    assert ranges.range(4, 5).available_at == bars[5].end_at
    assert ranges.range(1, 4) == inclusive
    assert ranges.range(1, 4) is not inclusive
    assert ranges.range(3, 2) is None
    mutable = list(bars)
    no_memo = PrefixExtents(mutable)
    assert no_memo.range(1, 4).high == 105
    mutable[3] = make_bar(3, 120)
    assert no_memo.range(1, 4).high == 120


def test_interval_endpoint_keys_preserve_full_value_equality_through_cache_eviction():
    rows, pivots = make_pivots([100, 106, 101, 109, 99])
    bars = tuple(rows)
    pool = PrefixWitnesses(bars, bars, "axis", bars[-1].usable_at, (), limit=1)
    middle = pivots[1]
    first = pool.interval_endpoint(middle)
    assert pool.interval_endpoint(middle) is first
    intervals = {first: "independent witness"}
    pool.interval_endpoint(pivots[2])
    clone = middle.model_copy()
    assert pool.interval_endpoint(clone) is not first
    assert intervals[pool.interval_endpoint(clone)] == "independent witness"
    assert intervals[pool.interval_endpoint(middle)] == "independent witness"
    for changes in (
        {"confirmed_bar_id": bars[3].bar_id},
        {"confirmed_at": middle.confirmed_at + timedelta(seconds=1)},
        {"scale": 2.0},
        {"threshold_at_extreme": 0.5},
    ):
        changed = middle.model_copy(update=changes)
        assert pool.interval_endpoint(changed) not in intervals
    assert len(pool._endpoint_keys) == 1


def test_pruned_path_generator_equals_independent_combinations_with_same_order():
    random = Random(86325)
    _, seeds = make_pivots([100] * 11)
    for _ in range(100):
        times = (0, *sorted(random.choices(range(1, 8), k=9)), 8)
        rows = tuple(
            seed.model_copy(
                update={
                    "index": index,
                    "price": random.randint(100, 106),
                    "kind": random.choice(("LOW", "HIGH")),
                }
            )
            for seed, index in zip(seeds, times, strict=True)
        )
        left, *middle, right = rows
        for s in (-1, 1):
            for needed in (2, 4):
                expected = []
                for path in combinations(middle, needed):
                    changes = tuple(pairwise((left, *path, right)))
                    if all(
                        b.index > a.index
                        and a.kind != b.kind
                        and (b.price - a.price) * s * (-1) ** index > 0
                        for index, (a, b) in enumerate(changes)
                    ):
                        expected.append(path)
                assert list(directional_paths(left, middle, right, needed, s)) == expected
                floors = tuple(random.randint(1, 3) for _ in range(needed + 1))
                extra = (0, 2, 6, 8)
                union = set(times + extra)
                expected_with_capacity = [
                    path
                    for path in expected
                    if all(
                        1 + sum(a.index < position < b.index for position in union) >= minimum
                        for (a, b), minimum in zip(
                            pairwise((left, *path, right)), floors, strict=True
                        )
                    )
                ]
                assert has_short_directional_partition(
                    left,
                    middle,
                    right,
                    s,
                    min_spans=floors,
                    span_positions=extra,
                ) == (len(expected_with_capacity) < len(expected))
                assert (
                    list(
                        directional_paths(
                            left, middle, right, needed, s, min_spans=floors, span_positions=extra
                        )
                    )
                    == expected_with_capacity
                )


def test_shared_witnesses_bind_exact_confirmation_gap_cutoff_and_raw_receipt():
    bars = tuple(make_bar(i, p) for i, p in enumerate((100, 106, 101, 109, 99)))
    point = next(p for p in extract(bars, [1] * len(bars), 1).confirmed if p.index == 1)
    assert point.confirmed_bar_id == bars[2].bar_id
    raw = tuple(
        make_bar(i, bar.close + 50).model_copy(
            update={"observed_at": bar.observed_at + timedelta(hours=i)}
        )
        for i, bar in enumerate(bars)
    )
    budget = SearchBudget(100)
    as_of = bars[2].end_at
    clean = budget.prefix_witnesses(bars, raw, "coord-A", as_of, ())
    assert budget.prefix_witnesses(bars, raw, "coord-A", as_of, ()) is clean
    assert clean.observable(point, budget.bar_id, budget.bar_position)
    # Same reported pivot identifier is not a reason to reuse a changed witness.
    no_reversal = point.model_copy(update={"threshold_at_extreme": 6})
    assert not clean.observable(no_reversal, budget.bar_id, budget.bar_position)
    late = budget.prefix_witnesses(bars, raw, "coord-A", as_of - timedelta(microseconds=1), ())
    assert not late.observable(point, budget.bar_id, budget.bar_position)
    gap = budget.prefix_witnesses(bars, raw, "coord-A", as_of, (bars[2].start_at,))
    assert not gap.observable(point, budget.bar_id, budget.bar_position)
    edge_gap = budget.prefix_witnesses(bars, raw, "coord-A", as_of, (bars[2].end_at,))
    assert edge_gap.observable(point, budget.bar_id, budget.bar_position)
    expected = clean.record(point, budget.bar_id, budget.bar_position)
    assert clean.record(point, budget.bar_id, budget.bar_position) is expected
    assert (expected.bar_id, expected.extreme_observed_at) == (raw[1].bar_id, raw[1].observed_at)
    assert (expected.raw_confirmation_bar_id, expected.confirmation_observed_at) == (
        raw[2].bar_id,
        raw[2].observed_at,
    )
    alternate = budget.prefix_witnesses(bars, bars, "coord-B", as_of, ())
    alternate_point = alternate.record(point, budget.bar_id, budget.bar_position)
    assert alternate_point.price_coordinate_id == "coord-B"
    assert alternate_point.raw_confirmation_bar_id != expected.raw_confirmation_bar_id


def test_mutable_witness_views_never_reuse_a_changed_confirmation_row():
    bars = [make_bar(i, p) for i, p in enumerate((100, 106, 101, 109, 99))]
    point = next(p for p in extract(bars, [1] * len(bars), 1).confirmed if p.index == 1)
    budget = SearchBudget(100)
    witnesses = budget.prefix_witnesses(bars, bars, "coord-A", bars[-1].end_at, ())
    assert witnesses.observable(point, budget.bar_id, budget.bar_position)
    original_id = bars[2].bar_id
    bars[2] = make_bar(2, 106)
    assert budget.bar_position(bars, original_id) is None
    assert not witnesses.observable(point, budget.bar_id, budget.bar_position)
    assert (
        witnesses.record(point, budget.bar_id, budget.bar_position).raw_confirmation_bar_id is None
    )


def test_identical_leg_interning_preserves_roles_child_identity_receipts_and_bounds():
    bars = tuple(make_bar(i, p) for i, p in enumerate((100, 106, 101)))
    as_of = bars[-1].end_at
    budget = SearchBudget(100)
    left_scope = budget.prefix_witnesses(bars, bars, "scope-a", as_of, ())
    at = RelativeDegree(known_at=as_of)
    fields = dict(
        wave_label="1",
        left_id="left",
        right_id="right",
        allowed_templates=("IMPULSE",),
        child_node_id="proved-child",
        status="VERIFIED",
        leg_number=1,
        relative_degree=at,
    )
    original = left_scope.leg(**fields)
    assert original is left_scope.leg(**fields)
    assert left_scope.leg(**{**fields, "child_node_id": "other"}) is not original
    late = RelativeDegree(known_at=as_of + timedelta(seconds=1))
    assert (
        left_scope.leg(**{**fields, "relative_degree": late}).relative_degree.known_at
        == late.known_at
    )
    assert left_scope.leg(**{**fields, "wave_label": "3", "leg_number": 3}) is not original
    raw = (
        *bars[:-1],
        bars[-1].model_copy(update={"observed_at": bars[-1].observed_at + timedelta(seconds=1)}),
    )
    later_scope = budget.prefix_witnesses(bars, raw, "scope-a", as_of, ())
    assert later_scope.leg(**fields) == original and later_scope.leg(**fields) is not original
    with pytest.raises(ValueError, match="relative degree requires a verified child"):
        left_scope.leg(**{**fields, "status": "PENDING"})
    tiny = budget.prefix_witnesses(bars, bars, "tiny", as_of, ())
    tiny.limit = 1
    first = tiny.leg(**fields)
    tiny.leg(**{**fields, "child_node_id": "other"})
    assert tiny.leg(**fields) == first and tiny.leg(**fields) is not first
