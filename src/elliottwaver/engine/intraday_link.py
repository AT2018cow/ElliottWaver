"""Intraday parent/child leg mapping on exact session intervals."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import pairwise
from math import isclose

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import (
    has_unverified_ranges,
    intraday_windows,
    sina_auction_empty,
    uses_sparse_sina_auction,
)
from elliottwaver.data.quality import missing_intervals
from elliottwaver.engine.degree import relative_degree_witness
from elliottwaver.engine.hierarchical import (
    BoundedIntervalCache,
    IntervalMatch,
    has_verified_structure,
    match_interval,
)
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.period_evidence import (
    COMPOUND_PARENT_PENDING,
    PERIOD_INPUT_GAP,
    PIVOT_MISMATCH,
    PRICE_MISMATCH,
    SOURCE_MISMATCH,
    compatible_source,
    compound_parent_witness,
    period_price_proof,
    pivot_matches,
)
from elliottwaver.engine.templates import (
    CLASSICAL_TEMPLATES,
    COMBINATIONS,
    ParentSlot,
    allowed_child_templates_advanced,
    allowed_child_templates_classical,
    interval_grammar,
)
from elliottwaver.engine.zigzag import extract, is_confirmed, merged_confirmed
from elliottwaver.schemas.market import WICK_UNVERIFIED, MarketDataBundle
from elliottwaver.schemas.wave import Pattern, PivotPoint, WaveRelation, WaveStructure
from elliottwaver.timeframes import minutes

_LABELS = {template.name: template.labels for template in CLASSICAL_TEMPLATES}
INTRADAY_PROOF_MEMO_ID = "intraday-proof-memo-v1"
INTRADAY_PROOF_SCHEDULE_ID = "intraday-proof-schedule-v1"


@dataclass(frozen=True, slots=True)
class _ProofQuery:
    left: PivotPoint
    right: PivotPoint
    allowed: tuple[Pattern, ...]
    slot: ParentSlot


@dataclass(frozen=True, slots=True)
class _AlignedLeg:
    query: _ProofQuery
    parent_id: str
    label: str
    point_ids: tuple[str, str]
    parent_points: tuple[PivotPoint, PivotPoint]
    aligned_at: datetime | None


def _schedule_leg_proofs(
    requests: Iterable[_ProofQuery],
    prove: Callable[[_ProofQuery, int], tuple[IntervalMatch, bool]],
    reuse: Callable[[_ProofQuery], IntervalMatch | None],
    budget: SearchBudget,
) -> dict[_ProofQuery, tuple[IntervalMatch, bool]]:
    """Give distinct, aligned queries a first pass before retrying cutoffs."""
    queries = tuple(dict.fromkeys(requests))
    outcomes: dict[_ProofQuery, tuple[IntervalMatch, bool]] = {}
    stops: dict[_ProofQuery, int] = {}

    def strength(match: IntervalMatch) -> tuple[int, bool]:
        return match.verified_layers, bool(match.points)

    def attempt(query: _ProofQuery, grant: int) -> None:
        match, limited = prove(query, grant)
        earlier = outcomes.get(query)
        if not limited or earlier is None or strength(match) > strength(earlier[0]):
            outcomes[query] = (match, limited)
        if limited:
            stops[query] = grant
        else:
            stops.pop(query, None)

    for i, query in enumerate(queries):
        remaining = budget.limit - budget.expansions
        grant = min(remaining, max(1, remaining // (len(queries) - i)))
        attempt(query, grant)

    while stops:
        # A later equivalent slot may have settled an earlier cutoff. It is
        # now evidence at the same frozen input, even if no work remains.
        for query in tuple(stops):
            if (cached := reuse(query)) is not None:
                outcomes[query] = (cached, False)
                stops.pop(query)
        if not stops:
            break
        remaining = budget.limit - budget.expansions
        # Work in breadth-first rounds, preserving the registration order for
        # ties. A restarted query must see a larger allowance. Geometric growth
        # bounds the work spent revisiting earlier prefixes before a final tail.
        eligible = sorted((q for q in queries if q in stops), key=stops.__getitem__)
        reserved = 0
        batch = []
        for query in eligible:
            minimum = max(1, 2 * stops[query])
            if reserved + minimum > remaining:
                break
            batch.append((query, minimum))
            reserved += minimum
        if not batch:
            first = eligible[0]
            if remaining <= stops[first]:
                break
            batch = [(first, remaining)]
            reserved = remaining
        for query, minimum in batch:
            reserved -= minimum
            attempt(query, budget.limit - budget.expansions - reserved)

    if stops:
        budget.mark_limit("INTRADAY_LINK_LIMIT")
    return outcomes


def _root(structure: WaveStructure | None):
    if structure is None:
        return None
    return next((node for node in structure.nodes if node.node_id == structure.root_id), None)


def _point(node, point_id: str):
    return next((point for point in node.points if point.point_id == point_id), None)


def _child_index(bars, pivot: PivotPoint) -> int | None:
    for index, bar in enumerate(bars):
        if bar.start_at <= pivot.extreme_at < bar.end_at:
            return index
    return None


def _aligned_endpoint(parent, child, pivot: PivotPoint, rows: tuple[int, ...]) -> int | None:
    """Require a complete corroborating aggregate and an unambiguous extreme bar."""
    for high_frame, low_frame in ((parent.bars, child.bars), (parent.raw_bars, child.raw_bars)):
        high_bar = high_frame[pivot.index]
        aggregate = (
            low_frame[rows[0]].open,
            max(low_frame[i].high for i in rows),
            min(low_frame[i].low for i in rows),
            low_frame[rows[-1]].close,
        )
        reference = (high_bar.open, high_bar.high, high_bar.low, high_bar.close)
        if not all(
            isclose(value, expected, rel_tol=1e-9)
            for value, expected in zip(aggregate, reference, strict=True)
        ):
            return None
    return _unique_endpoint(parent, child, pivot, rows)


def _unique_endpoint(parent, child, pivot: PivotPoint, rows: tuple[int, ...]) -> int | None:
    if not rows:
        return None
    side = pivot.kind.lower()
    side_extreme = max if side == "high" else min
    prices = [getattr(child.bars[i], side) for i in rows]
    price = side_extreme(prices)
    matches = [
        i for i, value in zip(rows, prices, strict=True) if isclose(value, price, rel_tol=1e-9)
    ]
    if len(matches) != 1 or not isclose(pivot.price, price, rel_tol=1e-9):
        return None
    index = matches[0]
    if not isclose(
        getattr(child.raw_bars[index], side),
        getattr(parent.raw_bars[pivot.index], side),
        rel_tol=1e-9,
    ):
        return None
    return index


def _daily_rows(parent: MarketDataBundle, child: MarketDataBundle):
    indices = defaultdict(list)
    for index, bar in enumerate(child.bars):
        indices[bar.session_date].append(index)
    calendar = load_calendar(
        child.instrument, child.bars[0].session_date, child.bars[-1].session_date
    )
    duration = minutes(child.timeframe)
    complete = {
        session.date: rows
        for session in calendar.sessions
        if (rows := indices.get(session.date))
        and tuple((child.bars[i].start_at, child.bars[i].end_at) for i in rows)
        == tuple(intraday_windows(session, duration))
    }
    return lambda i: tuple(complete.get(parent.bars[i].session_date, ()))


def _daily_endpoints(parent: MarketDataBundle, child: MarketDataBundle, *, classical=False):
    """Map a native daily extreme only when a complete RTH session corroborates it."""
    period_rows = _daily_rows(parent, child)

    def endpoint(pivot: PivotPoint) -> int | None:
        if not 0 <= pivot.index < len(parent.bars):
            return None
        parent_raw = parent.raw_bars[pivot.index]
        side = pivot.kind.lower()
        rows = period_rows(pivot.index)
        if not rows:
            return None
        if classical:
            return _aligned_endpoint(parent, child, pivot, tuple(rows))
        extreme = max if side == "high" else min
        index = extreme(rows, key=lambda i: getattr(child.bars[i], side))
        raw_price = getattr(parent_raw, side)
        if (
            isclose(pivot.price, getattr(child.bars[index], side), rel_tol=1e-9)
            and isclose(raw_price, getattr(child.raw_bars[index], side), rel_tol=1e-9)
            and isclose(
                raw_price, extreme(getattr(child.raw_bars[i], side) for i in rows), rel_tol=1e-9
            )
        ):
            return index
        return None

    return endpoint


def _intraday_rows(parent: MarketDataBundle, child: MarketDataBundle):
    starts = tuple(bar.start_at for bar in child.bars)
    sparse = uses_sparse_sina_auction(child.instrument, child.timeframe, child.provenance.feed)

    def period_rows(index: int) -> tuple[int, ...]:
        bar = parent.bars[index]
        start = bisect_left(starts, bar.start_at)
        end = bisect_left(starts, bar.end_at)
        rows = child.bars[start:end]
        if sparse:
            one = timedelta(minutes=1)
            duration = (bar.end_at - bar.start_at) // one
            expected = tuple(
                (opened, opened + one)
                for offset in range(duration)
                if not sina_auction_empty(opened := bar.start_at + offset * one)
            )
            if not expected or tuple((b.start_at, b.end_at) for b in rows) != expected:
                return ()
            return tuple(range(start, end))
        if (
            not rows
            or rows[0].start_at != bar.start_at
            or rows[-1].end_at != bar.end_at
            or any(a.end_at != b.start_at for a, b in pairwise(rows))
        ):
            return ()
        return tuple(range(start, end))

    return period_rows


def _intraday_endpoints(parent: MarketDataBundle, child: MarketDataBundle):
    period_rows = _intraday_rows(parent, child)

    def endpoint(pivot: PivotPoint) -> int | None:
        if not 0 <= pivot.index < len(parent.bars) or not (rows := period_rows(pivot.index)):
            return None
        return _aligned_endpoint(parent, child, pivot, rows)

    return endpoint


def _child_pivot(pivot: PivotPoint, bars, index: int) -> PivotPoint:
    bar = bars[index]
    price = bar.high if pivot.kind == "HIGH" else bar.low
    return pivot.model_copy(
        update={
            "index": index,
            "extreme_bar_id": bar.bar_id,
            "price": price,
            "state": "CONFIRMED",
            "confirmed_at": max(pivot.confirmed_at or bar.usable_at, bar.usable_at),
        }
    )


def link_intraday_timeframes(
    parent_context,
    parent_prepared: MarketDataBundle,
    child_context,
    child_prepared: MarketDataBundle,
    *,
    as_of: datetime,
    depth: int,
    budget: SearchBudget,
    scales: tuple[float, ...],
    classical: bool = False,
    cache_weight: int = 40000,
) -> tuple[WaveRelation, ...]:
    """Map parent structure legs to exact child-bar intervals."""
    a, b = parent_prepared.provenance, child_prepared.provenance
    if classical and not compatible_source(parent_prepared, child_prepared):
        return (WaveRelation(reason=f"{SOURCE_MISMATCH}: 父子周期的标的、数据源或复权规则不相同"),)
    if (
        parent_prepared.instrument.canonical_symbol != child_prepared.instrument.canonical_symbol
        or a.feed != b.feed
        or a.adjustment != b.adjustment
    ):
        return ()
    if classical and any(
        has_unverified_ranges(bundle, as_of, live=budget.live_evidence)
        for bundle in (parent_prepared, child_prepared)
    ):
        return (WaveRelation(reason=WICK_UNVERIFIED),)
    parent_scenarios = tuple(parent_context.qualified) or tuple(parent_context.result.scenarios)
    child_scenarios = tuple(child_context.qualified) or tuple(child_context.result.scenarios)
    if not parent_scenarios or not child_scenarios:
        return ()
    child_scenario = child_scenarios[0]
    gaps = missing_intervals(child_prepared)
    live = classical and budget.live_evidence
    parent_gaps = missing_intervals(parent_prepared) if classical else ()
    period_rows = None
    if classical:
        period_rows = (
            _daily_rows(parent_prepared, child_prepared)
            if parent_prepared.timeframe == "1d"
            else _intraday_rows(parent_prepared, child_prepared)
        )
        period_rows = lru_cache(maxsize=4096)(period_rows)

    @lru_cache(maxsize=4096)
    def span_proof(index: int) -> tuple[str | None, datetime | None]:
        assert period_rows is not None
        return period_price_proof(
            parent_prepared,
            child_prepared,
            index,
            period_rows(index),
            aligned=child_prepared.bars,
            scale=1.0,
            as_of=as_of,
            live=live,
        )

    @lru_cache(maxsize=4096)
    def classical_endpoint(pivot: PivotPoint) -> int | None:
        assert period_rows is not None
        return _unique_endpoint(parent_prepared, child_prepared, pivot, period_rows(pivot.index))

    native_endpoint = (
        _daily_endpoints(parent_prepared, child_prepared)
        if not classical and parent_prepared.timeframe == "1d"
        else None
    )
    indicators = calculate(child_prepared.bars)
    zigzags = tuple(
        extract(
            child_prepared.bars,
            indicators.atr,
            scale,
            child_prepared.instrument.tick_size,
            prefix_availability=classical,
            receipt_bars=child_prepared.raw_bars if budget.live_evidence else None,
        )
        for scale in scales
    )
    actual = (
        {(point.index, point.kind): point for point in merged_confirmed(zigzags, as_of)}
        if classical
        else {}
    )
    interval_cache = BoundedIntervalCache(cache_weight) if classical else {}
    proof_gaps = tuple(gaps) if classical else ()

    def proof_keys(query: _ProofQuery) -> tuple[tuple, tuple]:
        # This cache lives inside one receipt window and one pair of aligned
        # prefixes, and shares the existing bounded storage with child proofs.
        # The full child pivots include confirmation, not just price or index.
        path = (query.slot,)
        identity = INTRADAY_PROOF_MEMO_ID, query.left, query.right, query.allowed
        return (*identity, path), (*identity, interval_grammar(path))

    def reuse(query: _ProofQuery) -> IntervalMatch | None:
        exact, semantic = proof_keys(query)
        if exact in interval_cache:
            budget.cache_hits += 1
            return interval_cache[exact]
        if semantic in interval_cache:
            budget.cache_hits += 1
            budget.interval_grammar_cache_hits += 1
            return interval_cache[semantic]
        return None

    def prove_leg(
        left: PivotPoint,
        right: PivotPoint,
        allowed: tuple[Pattern, ...],
        slot: ParentSlot | None,
        allowance: int,
    ) -> tuple[IntervalMatch, bool]:
        path = (slot,) if slot is not None else ()
        if classical:
            assert slot is not None
            query = _ProofQuery(left, right, allowed, slot)
            if (cached := reuse(query)) is not None:
                return cached, False
            local = budget.proof_slice(allowance)
        else:
            local = SearchBudget(allowance, live_evidence=budget.live_evidence)
        match = match_interval(
            left,
            right,
            allowed,
            child_prepared.bars,
            zigzags,
            as_of=as_of,
            depth=depth + 1,
            budget=local,
            tick_size=child_prepared.instrument.tick_size,
            coordinate_id=child_prepared.provenance.price_coordinate_id,
            timeframe=child_prepared.timeframe,
            raw_bars=child_prepared.raw_bars,
            interval_cache=interval_cache,
            classical=classical,
            gaps=proof_gaps,
            parent_path=path,
        )
        budget.charge_proof_slice(local)
        limited = (
            local.truncated or local.denied_expansions > 0 or match.search_limited
            if classical
            else local.truncated or allowance == 0
        )
        if limited and not classical:
            budget.mark_limit("INTRADAY_LINK_LIMIT")
        elif classical and not limited:
            # A tree's node IDs include its original parent path. Only a
            # tree-free verdict can be reused across equivalent grammar slots.
            exact, semantic = proof_keys(query)
            interval_cache[exact if match.requires_exact_path else semantic] = match
        return match, limited

    def relate(
        match: IntervalMatch,
        limited: bool,
        parent_id: str,
        label: str,
        point_ids: tuple[str, str],
        parent_points: tuple[PivotPoint, PivotPoint],
        aligned_at: datetime | None,
    ) -> WaveRelation:
        # A cutoff can name the next template without finding child endpoints.
        # That is a search stop, not a partial match.
        if match.template is not None and (not classical or match.points):
            verified = has_verified_structure(match.structure, depth, classical=classical) and (
                not classical or not (match.search_limited or limited)
            )
            reason = (
                f"盘中父腿匹配 {match.template}，内部证据已验证"
                if verified
                else "SEARCH_LIMITED: 盘中父腿内部证据查证预算耗尽"
                if classical and limited
                else f"盘中父腿匹配 {match.template}，内部证据待补"
            )
            return WaveRelation(
                weekly_scenario_id=parent_id,
                daily_scenario_id=None if classical else child_scenario.scenario_id,
                parent_wave_label=label,
                relation="EXACT_LEG",
                status="VERIFIED" if verified else "PROVISIONAL",
                weekly_point_ids=point_ids,
                daily_point_ids=tuple(point.extreme_bar_id for point in match.points),
                structure=match.structure,
                relative_degree=(
                    relative_degree_witness(
                        (*parent_points, *match.points),
                        structure=match.structure,
                        containing_witness_at=aligned_at,
                    )
                    if classical and verified
                    else None
                ),
                reason=reason,
            )
        return WaveRelation(
            weekly_scenario_id=parent_id,
            daily_scenario_id=child_scenario.scenario_id,
            parent_wave_label=label,
            weekly_point_ids=point_ids,
            reason=(
                "SEARCH_LIMITED: 盘中父腿搜索预算耗尽"
                if limited
                else f"暂未找到可关联的子周期结构（{match.reason_code or 'NO_MATCH'}）"
            ),
        )

    relations: list[WaveRelation | _AlignedLeg] = []
    for parent in parent_scenarios:
        root = _root(parent.structure)
        if root is None:
            continue
        needs_compound = classical and root.pattern_type in COMBINATIONS
        parent_witness = (
            compound_parent_witness(parent, parent_prepared, as_of, live=live)
            if needs_compound
            else None
        )
        legs = root.child_links
        if legs:
            leg_items = [
                (
                    leg.wave_label,
                    _point(root, leg.left_id),
                    _point(root, leg.right_id),
                    index,
                )
                for index, leg in enumerate(legs)
            ]
        else:
            points = root.points
            leg_items = [
                (
                    _LABELS[root.pattern_type][index + 1] if classical else str(index),
                    points[index],
                    points[index + 1],
                    index,
                )
                for index in range(len(points) - 1)
            ]
        for label, left_point, right_point, index in leg_items:
            if left_point is None or right_point is None:
                continue
            left = left_point.pivot
            right = right_point.pivot
            alignment_witness_at = parent_witness
            if classical:
                identity = dict(
                    weekly_scenario_id=parent.scenario_id,
                    parent_wave_label=label,
                    weekly_point_ids=(left_point.point_id, right_point.point_id),
                )
                if left.index >= right.index or not all(
                    pivot_matches(point, parent_prepared) for point in (left, right)
                ):
                    relations.append(
                        WaveRelation(**identity, reason=f"{PIVOT_MISMATCH}: 父端点不属于当前输入")
                    )
                    continue
                first, last = parent_prepared.bars[left.index], parent_prepared.bars[right.index]
                start, end = (
                    (first.session_date, last.session_date)
                    if parent_prepared.timeframe == "1d"
                    else (first.start_at, last.start_at)
                )
                gap = bisect_left(parent_gaps, start)
                if gap < len(parent_gaps) and parent_gaps[gap] <= end:
                    relations.append(
                        WaveRelation(**identity, reason=f"{PERIOD_INPUT_GAP}: 父腿含缺失父周期栏")
                    )
                    continue
                issue = None
                for i in range(left.index, right.index + 1):
                    issue, witnessed = span_proof(i)
                    if issue is not None:
                        break
                    if alignment_witness_at is None or witnessed > alignment_witness_at:
                        alignment_witness_at = witnessed
                if issue is not None:
                    reason = (
                        "父腿内存在与子周期聚合不符的价格"
                        if issue == PRICE_MISMATCH
                        else "父腿内存在不完整或尚不可见的子周期聚合"
                    )
                    relations.append(WaveRelation(**identity, reason=f"{issue}: {reason}"))
                    continue
                left_index, right_index = classical_endpoint(left), classical_endpoint(right)
            elif native_endpoint is None:
                left_index = _child_index(child_prepared.bars, left)
                right_index = _child_index(child_prepared.bars, right)
            else:
                left_index = native_endpoint(left)
                right_index = native_endpoint(right)
            if left_index is None or right_index is None or left_index >= right_index:
                relations.append(
                    WaveRelation(
                        weekly_scenario_id=parent.scenario_id,
                        daily_scenario_id=child_scenario.scenario_id,
                        parent_wave_label=label,
                        relation="UNDETERMINED",
                        status="UNDETERMINED",
                        reason="父腿端点无法映射到口径相符的子周期 K 线",
                    )
                )
                continue
            slot = (
                ParentSlot(root.pattern_type, index + 1, root.variant, root.stage)
                if classical
                else None
            )
            allowed = (
                allowed_child_templates_classical(slot)
                if slot is not None
                else allowed_child_templates_advanced(root.pattern_type, index, root.variant)
            )
            if classical and root.pattern_type == "DIAGONAL":
                allowed = (
                    root.child_links[index].allowed_templates if root.diagonal_subdivision else ()
                )
            if not allowed:
                continue
            first_bar = child_prepared.bars[left_index]
            last_bar = child_prepared.bars[right_index]
            gap_index = bisect_left(gaps, first_bar.start_at)
            if gap_index < len(gaps) and gaps[gap_index] < last_bar.end_at:
                relations.append(
                    WaveRelation(
                        weekly_scenario_id=parent.scenario_id,
                        daily_scenario_id=child_scenario.scenario_id,
                        parent_wave_label=label,
                        relation="UNDETERMINED",
                        status="UNDETERMINED",
                        weekly_point_ids=(left_point.point_id, right_point.point_id),
                        reason="INCOMPLETE_DATA: 父腿区间存在未知子周期缺口",
                    )
                )
                continue
            parent_id = parent.scenario_id
            point_ids = left_point.point_id, right_point.point_id
            parent_points = left, right
            if classical:
                child_left = actual.get((left_index, left.kind))
                child_right = actual.get((right_index, right.kind))
                if needs_compound and parent_witness is None:
                    relations.append(
                        WaveRelation(
                            **identity,
                            daily_scenario_id=child_scenario.scenario_id,
                            relation="EXACT_LEG",
                            status="PROVISIONAL",
                            daily_point_ids=(
                                (child_left.extreme_bar_id, child_right.extreme_bar_id)
                                if child_left is not None and child_right is not None
                                else ()
                            ),
                            reason=COMPOUND_PARENT_PENDING,
                        )
                    )
                    continue
                if not (
                    child_left
                    and child_right
                    and is_confirmed(left, as_of)
                    and is_confirmed(right, as_of)
                ):
                    relations.append(
                        WaveRelation(
                            weekly_scenario_id=parent.scenario_id,
                            parent_wave_label=label,
                            relation="EXACT_LEG",
                            status="PROVISIONAL",
                            weekly_point_ids=(left_point.point_id, right_point.point_id),
                            reason="父腿价格已对齐，但父级或子级端点尚未得到独立确认",
                        )
                    )
                    continue
                assert slot is not None
                relations.append(
                    _AlignedLeg(
                        _ProofQuery(child_left, child_right, allowed, slot),
                        parent_id,
                        label,
                        point_ids,
                        parent_points,
                        alignment_witness_at,
                    )
                )
                continue
            else:
                child_left = _child_pivot(left, child_prepared.bars, left_index)
                child_right = _child_pivot(right, child_prepared.bars, right_index)
            remaining = budget.limit - budget.expansions
            allowance = min(remaining, max(1, remaining // max(1, len(leg_items) - index)))
            match, limited = prove_leg(child_left, child_right, allowed, slot, allowance)
            relations.append(
                relate(match, limited, parent_id, label, point_ids, parent_points, None)
            )

    def resolve(query: _ProofQuery, allowance: int) -> tuple[IntervalMatch, bool]:
        return prove_leg(query.left, query.right, query.allowed, query.slot, allowance)

    outcomes = _schedule_leg_proofs(
        (row.query for row in relations if isinstance(row, _AlignedLeg)), resolve, reuse, budget
    )
    resolved = (
        relate(
            *outcomes[row.query],
            row.parent_id,
            row.label,
            row.point_ids,
            row.parent_points,
            row.aligned_at,
        )
        if isinstance(row, _AlignedLeg)
        else row
        for row in relations
    )
    order = {"VERIFIED": 0, "PROVISIONAL": 1, "INCOMPATIBLE": 2, "UNDETERMINED": 3}
    return tuple(sorted(resolved, key=lambda item: order[item.status]))
