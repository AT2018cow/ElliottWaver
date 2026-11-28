from collections import defaultdict
from itertools import pairwise, permutations

import pytest
from conftest import make_bar, make_pivots

from elliottwaver.config import SearchConfig
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules, search
from elliottwaver.engine.rules import compound_outline_is_geometric
from elliottwaver.engine.templates import CLASSICAL_TEMPLATES, COMBINATIONS, WXY, WXYXZ
from elliottwaver.engine.zigzag import extract


def _tape(quotes, direction, scales):
    bars = tuple(make_bar(i, p if direction > 0 else 320 - p) for i, p in enumerate(quotes))
    zigs = tuple(extract(bars, (1.0,) * len(bars), scale) for scale in scales)
    return bars, zigs


def _chart(direction):
    return _tape(
        (111, 100, 130, 112, 148, 144, 156, 128, 173, 167, 182, 152, 199, 164),
        direction,
        (0.1, 1.0, 5.0),
    )


def _identity(point):
    return point.index, point.kind, point.extreme_bar_id, point.price


def _record(candidate):
    return (
        candidate.template.name,
        candidate.variant,
        candidate.stage,
        tuple(candidate.completed),
        _identity(candidate.tip),
        candidate.rules,
    )


def _minimum_profiles(variant):
    # Independent lower bounds from each component's leg counts. A connector
    # can be as short as a flat. A terminal triangle cannot be shorter than
    # the flat already allowed in the same double-three position.
    return {
        "DOUBLE_ZIGZAG": ((13, 11, 13),),
        "DOUBLE_THREE": ((13, 11, 11), (11, 11, 13), (11, 11, 11)),
        "TRIPLE_ZIGZAG": ((13, 11, 13, 11, 13),),
        "TRIPLE_THREE": ((11, 11, 11, 11, 11),),
    }[variant]


def _forward_paths(points, can_step, left_ok, right_ok):
    # This oracle starts at each admissible left endpoint, without the
    # production reverse frontier, anchor reachability, or scale coalescing.
    successors = [
        tuple(j for j in range(i + 1, len(points)) if can_step(i, j)) for i in range(len(points))
    ]

    def walk(path):
        if len(path) >= 2 and right_ok(path[-1]):
            yield tuple(points[i] for i in path)
        if len(path) < 6:
            for j in successors[path[-1]]:
                yield from walk((*path, j))

    for index, point in enumerate(points):
        if left_ok(point):
            yield from walk((index,))


def _enum(bars, zigs, start, bridge, *, exact, census=None):
    """Evaluate every path in each independently constructed forward graph."""

    def rank(p):
        return p.confirmed_at, p.scale, p.pivot_id

    canon = {}
    for zz in zigs:
        for point in zz.confirmed:
            if point.state != "CONFIRMED":
                continue
            key = _identity(point)
            older = canon.get(key)
            if older is None or rank(point) < rank(older):
                canon[key] = point
    positions = {p.index for p in canon.values()}
    merged = tuple(canon[key] for key in sorted(canon))
    admitted = defaultdict(set)
    accepted_occurrences = 0

    def offer(raw_points, tip):
        nonlocal accepted_occurrences
        if exact and raw_points[0].index != start:
            return
        scales = {p.scale for p in (*raw_points, tip)}
        points = tuple(canon.get(_identity(p), p) for p in raw_points)
        direction = 1 if points[0].kind == "LOW" else -1
        for template in CLASSICAL_TEMPLATES:
            stage = (
                "COMPLETE"
                if len(points) == template.complete_points
                else template.developing_stages.get(len(points))
            )
            if stage is None:
                continue
            series = points if stage == "COMPLETE" else (*points, tip)
            rows = candidate_rules(
                template, series, bars, direction, stage, 0.01, True, classical=True
            )
            for variant, rules in rows:
                if any(rule.status == "FAIL" for rule in rules):
                    continue
                if template.name in COMBINATIONS:
                    have = tuple(
                        1 + sum(a.index < i < b.index for i in positions)
                        for a, b in pairwise(points)
                    )
                    if not any(
                        all(x >= y for x, y in zip(have, floor[: len(have)], strict=True))
                        for floor in _minimum_profiles(variant)
                    ):
                        continue
                c = Candidate(template, points, tip, direction, stage, rules, (), variant)
                admitted[_record(c)].update(scales)
                accepted_occurrences += 1

    def left_ok(point):
        return point.index == start if exact else point.index >= start

    def one(zz):
        coarse = zz.confirmed
        tip = zz.tip
        coarse_times = tuple(p.index for p in coarse)
        first_pool_index = coarse_times[max(0, len(coarse_times) - bridge)]
        pool = tuple(p for p in merged if start <= p.index < tip.index)

        def backbone(i, j):
            a, b = coarse[i], coarse[j]
            lower, upper = sorted((a.price, b.price))
            eps = max(upper * 1e-10, 1e-10)
            return (
                j - i <= bridge
                and (j - i) % 2
                and a.index < b.index
                and a.kind != b.kind
                and all(
                    bar.low >= lower - eps and bar.high <= upper + eps
                    for bar in bars[a.index + 1 : b.index + 1]
                )
            )

        def orthodox(i, j):
            a, b = pool[i], pool[j]
            previous_coarse = sum(idx < b.index for idx in coarse_times)
            return (
                a.index < b.index
                and a.kind != b.kind
                and ((b.price > a.price) == (b.kind == "HIGH"))
                and a.index >= coarse_times[max(0, previous_coarse - bridge)]
            )

        for raw in _forward_paths(coarse, backbone, left_ok, lambda j: j == len(coarse) - 1):
            offer(raw, tip)
        for raw in _forward_paths(
            pool,
            orthodox,
            left_ok,
            lambda j: pool[j].index >= first_pool_index and pool[j].kind != tip.kind,
        ):
            offer(raw, tip)

    for zz in zigs:
        one(zz)
    if census is not None:
        census.update(accepted_occurrences=accepted_occurrences, distinct_records=len(admitted))
    return {k: frozenset(scales) for k, scales in admitted.items()}


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("exact", [False, True])
def test_narrow_resumable_search_matches_independent_exhaustive_domain(direction, exact):
    bars, zigs = _chart(direction)
    config = SearchConfig(beam_width=1, max_expansions=50000, max_bridge_intervals=7)
    known = bars[-1].usable_at
    census = {}
    oracle = _enum(bars, zigs, 1, config.max_bridge_intervals, exact=exact, census=census)
    assert oracle
    assert census["accepted_occurrences"] > census["distinct_records"] == len(oracle)
    first_order = None
    for beam, order in ((1, zigs), (1, zigs[::-1]), (1024, zigs)):
        rows, work = search(
            bars,
            order,
            (bars[1].start_at,),
            config.model_copy(update={"beam_width": beam}),
            exact_anchor=exact,
            advanced=True,
            classical_as_of=known,
        )
        assert not work.truncated
        assert {_record(row): frozenset(row.scales) for row in rows} == oracle
        assert len({row.key for row in rows}) == len(rows) == len(oracle)
        if beam == 1:
            assert work.root_paths_deferred == work.root_paths_resumed > 0
            assert work.orthodox_backbones_reused == 1
            order_and_work = tuple(row.key for row in rows), work.expansions
            if first_order is None:
                first_order = order_and_work
            else:
                assert order_and_work == first_order
        assert work.root_frontier_stop is None


@pytest.mark.parametrize(
    ("prices", "pattern", "variant"),
    [
        ((100, 120, 109, 149, 132, 146, 138), "IMPULSE", "TRUNCATED_FIFTH"),
        ((100, 140, 110, 135, 118), "ZIGZAG_ABC", "SHORT_C_ZIGZAG"),
        ((100, 140, 102, 145, 130), "FLAT", "REGULAR_FLAT"),
        ((100, 140, 97, 142, 121), "FLAT", "EXPANDED_FLAT"),
        ((100, 140, 98, 130, 122), "FLAT", "RUNNING_FLAT"),
        ((100, 130, 110, 126, 114, 123, 116), "TRIANGLE", "CONTRACTING_TRIANGLE"),
        ((100, 130, 110, 126, 110, 122, 115), "TRIANGLE", "BARRIER_TRIANGLE"),
        ((100, 120, 90, 128, 84, 132, 115), "TRIANGLE", "EXPANDING_TRIANGLE"),
        ((100, 140, 112, 153, 130, 159, 146), "DIAGONAL", "CONTRACTING_DIAGONAL"),
        ((100, 130, 112, 156, 128, 199, 175), "DIAGONAL", "EXPANDING_DIAGONAL"),
    ],
)
@pytest.mark.parametrize("direction", [1, -1])
def test_exhaustive_finite_domain_preserves_named_rule_branches(
    prices, pattern, variant, direction
):
    bars, zigs = _tape((111, *prices), direction, (0.1, 1, 3))
    config = SearchConfig(beam_width=1, max_bridge_intervals=3, max_expansions=10000)
    oracle = _enum(bars, zigs, 1, config.max_bridge_intervals, exact=True)
    end = tuple(range(1, len(bars) - 1))
    assert any(
        key[:3] == (pattern, variant, "COMPLETE") and tuple(point.index for point in key[3]) == end
        for key in oracle
    ), [(key[0], key[1]) for key in oracle if key[2] == "COMPLETE"]
    options = dict(exact_anchor=True, advanced=True, classical_as_of=bars[-1].usable_at)
    for order in permutations(zigs):
        rows, work = search(bars, order, (bars[1].start_at,), config, **options)
        assert not work.truncated
        assert {_record(row): frozenset(row.scales) for row in rows} == oracle
        assert len({row.key for row in rows}) == len(rows) == len(oracle)


@pytest.mark.parametrize(
    ("legs", "transitions"),
    [(1, 11), (2, 13), (3, 11), (3, 13), (4, 13), (5, 11), (5, 13)],
)
@pytest.mark.parametrize("direction", [1, -1])
def test_compound_outlines_match_independent_partition_floors(legs, transitions, direction):
    outer = (100, 140, 114, 155, 129, 171)[: legs + 1]
    prices, indices = [120, outer[0]], [1]
    for a, b in pairwise(outer):
        sign = 1 if b > a else -1
        for i in range(1, (transitions + 1) // 2):
            middle = a + (b - a) * i / ((transitions + 1) // 2)
            prices.extend((round(middle + sign * 0.4, 2), round(middle - sign * 0.4, 2)))
        prices.append(b)
        indices.append(len(prices) - 1)
    prices.append(prices[-1] - (8 if legs % 2 else -8))
    bars, zigs = _tape(prices, direction, (0.12, 5))
    config = SearchConfig(beam_width=1, max_bridge_intervals=1, max_expansions=10000)
    oracle = _enum(bars, zigs, 1, 1, exact=True)
    targets = {
        1: {("WXY", "X_DEVELOPING"), ("WXYXZ", "X1_DEVELOPING")},
        2: {("WXY", "Y_DEVELOPING"), ("WXYXZ", "Y_DEVELOPING")},
        3: {("WXY", "COMPLETE"), ("WXYXZ", "X2_DEVELOPING")},
        4: {("WXYXZ", "Z_DEVELOPING")},
        5: {("WXYXZ", "COMPLETE")},
    }[legs]
    names = {"WXY": "DOUBLE", "WXYXZ": "TRIPLE"}
    actual = {
        (name, stage, variant)
        for name, variant, stage, points, _, _ in oracle
        if name in names and [p.index for p in points] == indices
    }
    expected = {
        (name, stage, f"{names[name]}_{variant}")
        for name, stage in targets
        for variant in ("THREE", "ZIGZAG")
        if transitions == 13 or variant == "THREE"
    }
    assert actual == expected
    options = dict(exact_anchor=True, advanced=True, classical_as_of=bars[-1].usable_at)
    for order in (zigs, zigs[::-1]):
        rows, work = search(bars, order, (bars[1].start_at,), config, **options)
        assert not work.truncated
        assert {_record(row): frozenset(row.scales) for row in rows} == oracle
        assert len({row.key for row in rows}) == len(rows) == len(oracle)
        if transitions == 11:
            for name, stage in targets:
                assert any(
                    row.variant == f"{names[name]}_ZIGZAG"
                    and row.stage == stage
                    and row.endpoint_bar_ids == tuple(bars[i].bar_id for i in indices)
                    for row in work.compound_outlines_deferred
                )


def test_early_stop_reports_real_raw_query_with_unfinished_spills():
    bars, zigs = _chart(1)
    scope = dict(advanced=True, classical_as_of=bars[-1].usable_at)
    config = SearchConfig(beam_width=1, max_expansions=50000, max_bridge_intervals=7)
    full_rows, full = search(bars, zigs, (bars[1].start_at,), config, **scope)
    clipped_rows, clipped = search(
        bars, zigs, (bars[1].start_at,), config, budget=SearchBudget(full.expansions // 2), **scope
    )
    assert clipped.cutoffs == {"EXPANSION_LIMIT"}
    assert clipped.root_paths_deferred > clipped.root_paths_resumed
    stop = clipped.root_frontier_stop
    assert stop.reason == "EXPANSION_LIMIT"
    ids = {bar.bar_id for bar in bars}
    assert set(stop.endpoint_bar_ids) <= ids and stop.tip_bar_id in ids
    assert len(set(stop.endpoint_bar_ids)) == len(stop.endpoint_bar_ids)
    assert {row.key for row in clipped_rows} < {row.key for row in full_rows}

    capped_rows, capped = search(
        bars,
        zigs,
        (bars[1].start_at,),
        config.model_copy(update={"classical_max_candidates": 5}),
        **scope,
    )
    stop = capped.root_frontier_stop
    assert capped.cutoffs == {"CANDIDATE_RETENTION_LIMIT"}
    assert stop.reason == "CANDIDATE_RETENTION_LIMIT" and stop.phase == "RETAIN"
    assert len(capped_rows) == 5
    assert {row.key for row in capped_rows} < {row.key for row in full_rows}
    assert any(
        tuple(bars[p.index].bar_id for p in row.completed) == stop.endpoint_bar_ids
        and bars[row.tip.index].bar_id == stop.tip_bar_id
        and row.key not in {item.key for item in capped_rows}
        for row in full_rows
    )


@pytest.mark.parametrize("template", [WXY, WXYXZ])
@pytest.mark.parametrize("direction", [1, -1])
def test_fast_compound_deferral_and_full_hard_checks_agree(template, direction):
    quotes = (100, 138, 114, 152, 129, 171)[: template.complete_points]
    bars, points = make_pivots(quotes if direction > 0 else [400 - p for p in quotes])
    # A real overshoot remains an obligation to eventually prove, not an
    # intrinsic violation of a compound outline's outer predicates.
    bars[1] = bars[1].model_copy(update={"high": 450.0, "low": 10.0})
    point = points[1]
    cases = (
        (points, True),
        ((points[0], point.model_copy(update={"kind": points[0].kind}), *points[2:]), False),
        ((points[0], point.model_copy(update={"index": points[0].index}), *points[2:]), False),
        (
            (
                points[0],
                point.model_copy(update={"price": points[0].price + direction * 1e-10}),
                *points[2:],
            ),
            False,
        ),
    )
    for chosen, geometric in cases:
        assert compound_outline_is_geometric(chosen, direction) is geometric
        for _, rules in candidate_rules(
            template, chosen, bars, direction, "COMPLETE", 0.01, True, classical=True
        ):
            assert (not any(rule.status == "FAIL" for rule in rules)) is geometric
            if geometric:
                assert any(
                    rule.rule_id == "SEGMENT_EXTREMA_1" and rule.status == "PENDING"
                    for rule in rules
                )
