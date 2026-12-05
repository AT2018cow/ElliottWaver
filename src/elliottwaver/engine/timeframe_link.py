"""Connect daily counts to verified full-week endpoints on a common price basis."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from itertools import pairwise
from math import isclose

from elliottwaver.compound_grammar import compound_variants
from elliottwaver.data.adjustment import adjust_to_basis, provider_price_scale
from elliottwaver.data.calendar import week_key
from elliottwaver.data.periods import bar_available, has_unverified_ranges
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.engine.component_bounds import (
    component_floor,
    compound_triangle_spans,
    terminal_diagonal_spans,
)
from elliottwaver.engine.degree import proof_witness_at, relative_degree_witness
from elliottwaver.engine.hierarchical import (
    TRIANGLE_NESTING_LEGS,
    BoundedIntervalCache,
    IntervalMatch,
    has_verified_structure,
    match_interval,
    nested_triangle_spans,
)
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.period_evidence import (
    COMPOUND_PARENT_PENDING,
    PERIOD_INPUT_GAP,
    PIVOT_MISMATCH,
    PRICE_MISMATCH,
    SOURCE_MISMATCH,
    adjusted_prices_match,
    compatible_source,
    compound_parent_witness,
    ohlc,
    period_price_proof,
    pivot_matches,
    structure_matches,
)
from elliottwaver.engine.templates import (
    CLASSICAL_TEMPLATES,
    COMBINATIONS,
    ParentSlot,
    allowed_child_templates_advanced,
    allowed_child_templates_classical,
    diagonal_min_intervals,
    diagonal_role_at,
    interval_grammar,
    triangle_placement,
    variant_allowed_in_parent,
)
from elliottwaver.engine.zigzag import ZigZagResult, extract, is_confirmed, merged_confirmed
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import WICK_UNVERIFIED, MarketDataBundle
from elliottwaver.schemas.wave import (
    Pattern,
    PeriodParentEvidence,
    PivotPoint,
    WaveLabel,
    WaveRelation,
    WaveScenario,
)

_MAX_SCENARIOS = 8
_LABELS = {template.name: template.labels for template in CLASSICAL_TEMPLATES}
PARENT_ROLE_DISCOVERY_ID = "period-exact-alternative-roles-v3"
PERIOD_WAVE4_ID = "period-wave4-triangle-v1"
PERIOD_TRIANGLE_ROLES_ID = "period-triangle-roles-v1"
PERIOD_TRIPLE_PROOF_ID = "period-compound-triple-v1"
PERIOD_NESTING_ID = "period-triangle-nesting-v1"
PERIOD_COMPOUND_TRIANGLE_ID = "period-compound-triangle-v1"
PERIOD_COMPOUND_ENDING_ID = "period-compound-ending-v1"
PERIOD_EXPANDING_ACTION_CLUE_ID = "period-expanding-action-clue-v1"
_TRIPLE_FLOOR = component_floor("WXYXZ")
_NESTED_FLOOR = sum(nested_triangle_spans(TRIANGLE_NESTING_LEGS[0]))
_NESTING_WORK_SHARE_PER_JOB = 512
_TRIANGLE_ROLE_WORK_SHARE_PER_JOB = 192
_COMPOUND_TRIANGLE_WORK_SHARE_PER_JOB = 224
_COMPOUND_ENDING_WORK_SHARE_PER_JOB = 96
_TRIANGLE_FLOOR = component_floor("TRIANGLE")
_TRIANGLE_GEOMETRIES = ("CONTRACTING_TRIANGLE", "BARRIER_TRIANGLE", "EXPANDING_TRIANGLE")
_COMPOUND_TRIANGLE_REQUESTS = {
    pattern: tuple(
        (variant, number, sum(spans))
        for variant in compound_variants(pattern)
        for number in range(1, len(_LABELS[pattern]))
        if (spans := compound_triangle_spans(pattern, variant, number))
    )
    for pattern in COMBINATIONS
}
_COMPOUND_PROOF_FLOOR = min(
    floor for requests in _COMPOUND_TRIANGLE_REQUESTS.values() for _, _, floor in requests
)


def _terminal_compound_floor(slot: ParentSlot, pattern: Pattern) -> int | None:
    if (
        pattern not in COMBINATIONS
        or diagonal_role_at((slot, ParentSlot("ZIGZAG_ABC", 3))) != "ENDING"
    ):
        return None
    return sum(terminal_diagonal_spans(pattern))


@dataclass(frozen=True)
class _HistoricalLeg:
    relation: WaveRelation
    parent_pattern: Pattern
    left: PivotPoint
    right: PivotPoint
    allowed: tuple[Pattern, ...]
    displayed: bool
    parent_slot: ParentSlot | None = None
    parent_witness_at: datetime | None = None
    triangle_evidence: PeriodParentEvidence | None = None
    compound_role_evidence: PeriodParentEvidence | None = None


def _options(context) -> tuple[WaveScenario, ...]:
    ranked = {item.scenario_id: item for item in context.qualified[:_MAX_SCENARIOS]}
    ranked.update({item.scenario_id: item for item in context.result.scenarios})
    return tuple(ranked.values())


def _waves(scenario: WaveScenario) -> tuple[WaveLabel, ...]:
    waves = scenario.completed_waves
    labels = _LABELS[scenario.pattern_type]
    if scenario.stage != "COMPLETE" and len(waves) < len(labels):
        waves += (WaveLabel(label=labels[len(waves)], pivot=scenario.developing_tip),)
    return waves


def _role_keys(scenario: WaveScenario, as_of: datetime):
    """Pair witnessed endpoints with the concrete grammar of a parent slot."""
    for index, (left, right) in enumerate(pairwise(_waves(scenario)), start=1):
        if is_confirmed(left.pivot, as_of) and is_confirmed(right.pivot, as_of):
            slot = ParentSlot(scenario.pattern_type, index, scenario.variant, scenario.stage)
            span = tuple((p.extreme_bar_id, p.kind, p.price) for p in (left.pivot, right.pivot))
            role = (slot.pattern, slot.leg_number, slot.variant, interval_grammar((slot,)))
            yield span, role


def _with_alternative_roles(
    context,
    as_of: datetime,
    *,
    extra_proof: Callable[[WaveScenario, int], bool] | None = None,
    eligible: Callable[[WaveScenario], bool] | None = None,
) -> tuple[tuple[WaveScenario, frozenset[int] | None], ...]:
    """Keep missing roles on shared spans and on independently provable triangle spans."""
    visible = _options(context)
    keys = {
        key
        for parent in visible
        if eligible is None or eligible(parent)
        for key in _role_keys(parent, as_of)
    }
    spans = {span for parent in visible for span, _ in _role_keys(parent, as_of)}
    parents: list[tuple[WaveScenario, frozenset[int] | None]] = [
        (parent, None) for parent in visible
    ]
    if not spans and extra_proof is None:
        return tuple(parents)
    admitted = {candidate.scenario_id for candidate in visible}
    for option in context.qualified:
        if option.scenario_id in admitted or (eligible is not None and not eligible(option)):
            continue
        supported = tuple(
            key
            for key in _role_keys(option, as_of)
            if key not in keys
            and (key[0] in spans or (extra_proof is not None and extra_proof(option, key[1][1])))
        )
        if supported:
            # Keep the best-ranked representative of an otherwise missing role.
            # The interval engine still independently verifies its proof.
            parents.append((option, frozenset(role[1] for _, role in supported)))
            admitted.add(option.scenario_id)
            keys.update(supported)
    return tuple(parents)


def _weekly_on_daily_basis(
    daily: MarketDataBundle, weekly: MarketDataBundle, *, as_of: datetime | None = None, live=False
):
    a, b = daily.provenance, weekly.provenance
    if (daily.instrument.market, daily.instrument.canonical_symbol, a.feed, a.adjustment) != (
        weekly.instrument.market,
        weekly.instrument.canonical_symbol,
        b.feed,
        b.adjustment,
    ):
        return (), None
    if a.adjustment == "basis_date_qfq":
        try:
            factors = tuple(
                point
                for point in daily.factors
                if as_of is None or point.known_at is None or point.known_at <= as_of
            )
            return adjust_to_basis(daily.raw_bars, factors, basis_date=b.basis_date), 1.0
        except DataError:
            return (), None
    if a.adjustment == "provider_all" and a.price_coordinate_id != b.price_coordinate_id:
        if as_of is not None:
            # Both original bridge sessions, including the weekly basis date,
            # must have arrived by this exact query's market/receipt cutoff.
            issued = [
                (bar, raw)
                for bar, raw in zip(weekly.daily_context, weekly.raw_daily_context, strict=True)
                if bar.session_date <= b.basis_date
            ][-2:]
            now = {
                bar.start_at: (bar, raw)
                for bar, raw in zip(daily.bars, daily.raw_bars, strict=True)
            }
            if len(issued) != 2 or any(
                bar.start_at not in now
                or bar_available(bar, raw, live) > as_of
                or bar_available(*now[bar.start_at], live) > as_of
                for bar, raw in issued
            ):
                return (), None
        return daily.bars, provider_price_scale(weekly, daily, b.basis_date)
    return daily.bars, 1.0


def _point_indices(
    pivot: PivotPoint,
    weekly_bars,
    aligned_daily,
    weekly_raw,
    daily_raw,
    scale: float,
    by_week,
    schedule,
    as_of: datetime,
    week_start: int = 0,
) -> tuple[int, ...]:
    if not 0 <= pivot.index < len(weekly_bars):
        return ()
    bar = weekly_bars[pivot.index]
    if bar.usable_at > as_of:
        return ()
    key = week_key(bar.session_date, week_start)
    indices = by_week.get(key, ())
    if not indices or tuple(aligned_daily[i].session_date for i in indices) != tuple(schedule[key]):
        return ()
    rows = [aligned_daily[i] for i in indices]
    raw = [daily_raw[i] for i in indices]
    ref = weekly_raw[pivot.index]
    if (raw[0].open, max(b.high for b in raw), min(b.low for b in raw), raw[-1].close) != (
        ref.open,
        ref.high,
        ref.low,
        ref.close,
    ):
        return ()
    checks = (
        (rows[0].open, bar.open),
        (rows[-1].close, bar.close),
        (max(x.high for x in rows), bar.high),
        (min(x.low for x in rows), bar.low),
    )
    tolerance = dict(rel_tol=1e-9, abs_tol=1e-10)
    side = pivot.kind.lower()
    if not all(isclose(value * scale, target, **tolerance) for value, target in checks):
        return ()
    if not isclose(pivot.price, getattr(bar, side), **tolerance):
        return ()
    return tuple(
        i
        for i in indices
        if isclose(getattr(aligned_daily[i], side) * scale, pivot.price, **tolerance)
    )


def link_timeframes(
    daily_result,
    daily_bundle: MarketDataBundle,
    weekly_result,
    weekly_bundle: MarketDataBundle,
    *,
    as_of: datetime,
    depth: int,
    budget: SearchBudget | None = None,
    classical: bool = False,
    cache_weight: int = 40000,
) -> tuple[WaveRelation, ...]:
    budget = budget if budget is not None else SearchBudget(10_000)
    if classical and not compatible_source(weekly_bundle, daily_bundle):
        return (WaveRelation(reason=f"{SOURCE_MISMATCH}: 日周标的、数据源或复权规则不相同"),)
    if classical and any(
        has_unverified_ranges(bundle, as_of, live=budget.live_evidence)
        for bundle in (daily_bundle, weekly_bundle)
    ):
        return (WaveRelation(reason=WICK_UNVERIFIED),)
    daily_scenarios = _options(daily_result)
    daily_waves = [(scenario, _waves(scenario)) for scenario in daily_scenarios]
    live = classical and budget.live_evidence
    aligned, scale = _weekly_on_daily_basis(
        daily_bundle, weekly_bundle, as_of=as_of if classical else None, live=live
    )
    week_start = weekly_bundle.instrument.week_start
    by_week: dict[tuple, list[int]] = defaultdict(list)
    schedule: dict[tuple, list] = defaultdict(list)
    visible_set = set()
    for index, (bar, raw) in enumerate(zip(daily_bundle.bars, daily_bundle.raw_bars, strict=True)):
        ready = bar_available(bar, raw, True) if live else bar.usable_at
        if ready <= as_of:
            key = week_key(bar.session_date, week_start)
            by_week[key].append(index)
            visible_set.add(bar.session_date)
    for day in weekly_bundle.sessions:
        schedule[week_key(day, week_start)].append(day)
    expected_weeks = tuple(sorted(schedule))
    present_weeks = tuple(week_key(bar.session_date, week_start) for bar in weekly_bundle.bars)
    checked_structures: dict[str, str | None] = {}
    weekly_members = (
        {
            bar.session_date: (bar, raw)
            for bar, raw in zip(
                weekly_bundle.daily_context, weekly_bundle.raw_daily_context, strict=True
            )
        }
        if classical
        else {}
    )

    @lru_cache(maxsize=4096)
    def week_proof(index: int) -> tuple[str | None, datetime | None]:
        key = present_weeks[index]
        rows = by_week.get(key, ())
        if tuple(daily_bundle.bars[i].session_date for i in rows) != tuple(schedule[key]):
            return PERIOD_INPUT_GAP, None
        issue, known_at = period_price_proof(
            weekly_bundle,
            daily_bundle,
            index,
            rows,
            aligned=aligned,
            scale=scale,
            as_of=as_of,
            live=live,
        )
        if issue is not None or not weekly_members:
            return issue, known_at
        for i in rows:
            day = daily_bundle.bars[i].session_date
            if (member := weekly_members.get(day)) is None:
                return PERIOD_INPUT_GAP, None
            expected, original = member
            ready = bar_available(expected, original, live)
            if ready > as_of:
                return PERIOD_INPUT_GAP, None
            if (
                original.start_at != daily_bundle.raw_bars[i].start_at
                or original.end_at != daily_bundle.raw_bars[i].end_at
                or ohlc(original) != ohlc(daily_bundle.raw_bars[i])
                or not adjusted_prices_match(ohlc(aligned[i]), ohlc(expected), scale)
            ):
                return PRICE_MISMATCH, None
            known_at = max(known_at, ready)
        return None, known_at

    missing = sorted(day for day in daily_bundle.sessions if day not in visible_set)
    # A bridged adjustment also depends on independently selected cross-snapshot
    # inputs. Use the actual observation boundary for that validation, not an
    # older pivot timestamp as if it proved the bridge.
    bridge_at = (
        as_of
        if live
        and daily_bundle.provenance.adjustment in {"provider_all", "basis_date_qfq"}
        and daily_bundle.provenance.price_coordinate_id
        != weekly_bundle.provenance.price_coordinate_id
        else None
    )
    mapped: dict[PivotPoint, tuple[int, ...]] = {}
    zigzags = getattr(daily_result, "zigzags", ())
    if not zigzags and scale is not None:
        scales = sorted(
            {scale for scenario in daily_scenarios for scale in scenario.discovered_scales}
        )
        atr = calculate(daily_bundle.bars).atr
        zigzags = tuple(
            extract(
                daily_bundle.bars,
                atr,
                value,
                daily_bundle.instrument.tick_size,
                prefix_availability=classical,
                receipt_bars=daily_bundle.raw_bars if budget.live_evidence else None,
            )
            for value in (scales or [1.0, 1.4, 2.4, 3.8])
        )
    actual: dict[tuple[int, str], PivotPoint] = {}
    pools = (merged_confirmed(zigzags, as_of),) if classical else (zz.confirmed for zz in zigzags)
    for points in pools:
        for point in points:
            if is_confirmed(point, as_of):
                key = (point.index, point.kind)
                if key not in actual or point.scale > actual[key].scale:
                    actual[key] = point

    def indices_for(point: PivotPoint) -> tuple[int, ...]:
        if point not in mapped:
            mapped[point] = (
                _point_indices(
                    point,
                    weekly_bundle.bars,
                    aligned,
                    weekly_bundle.raw_bars,
                    daily_bundle.raw_bars,
                    scale,
                    by_week,
                    schedule,
                    as_of,
                    week_start,
                )
                if scale is not None
                else ()
            )
        return mapped[point]

    compound_witnesses: dict[str, datetime | None] = {}

    def compound_clock(weekly: WaveScenario) -> datetime | None:
        if weekly.scenario_id not in compound_witnesses:
            compound_witnesses[weekly.scenario_id] = compound_parent_witness(
                weekly, weekly_bundle, as_of, live=live
            )
        return compound_witnesses[weekly.scenario_id]

    def role_eligible(weekly: WaveScenario) -> bool:
        return weekly.pattern_type not in COMBINATIONS or compound_clock(weekly) is not None

    def confirmed_leg_capacity(weekly: WaveScenario, number: int) -> int:
        if not role_eligible(weekly):
            return 0
        waves = (
            weekly.completed_waves
            if weekly.pattern_type in COMBINATIONS
            else weekly.completed_waves[: number + 1]
        )
        if len(waves) <= number or not all(is_confirmed(w.pivot, as_of) for w in waves):
            return 0
        if any(rule.status == "FAIL" for rule in weekly.rules):
            return 0
        left, right = (wave.pivot for wave in waves[number - 1 : number + 1])
        starts, ends = indices_for(left), indices_for(right)
        if len(starts) != 1 or len(ends) != 1:
            return 0
        start, end = starts[0], ends[0]
        if (start, left.kind) not in actual or (end, right.kind) not in actual:
            return 0
        capacity = budget.component_capacity(zigzags, as_of)
        return capacity.transitions(start, end)

    def can_check_another_triangle(weekly: WaveScenario, number: int) -> bool:
        # A proved triangle can explain orthodox weekly endpoints even if
        # that parent does not fit in the ranked weekly report.
        slot = ParentSlot(weekly.pattern_type, number, weekly.variant, weekly.stage)
        return (
            any(triangle_placement((slot,), shape) is True for shape in _TRIANGLE_GEOMETRIES)
            and confirmed_leg_capacity(weekly, number) >= _TRIANGLE_FLOOR
        )

    def can_check_compound_role(weekly: WaveScenario, number: int) -> bool:
        slot = ParentSlot(weekly.pattern_type, number, weekly.variant, weekly.stage)
        allowed = allowed_child_templates_classical(slot)
        floors = [
            floor
            for pattern in allowed
            for _, _, floor in _COMPOUND_TRIANGLE_REQUESTS.get(pattern, ())
        ]
        floors.extend(
            floor for pattern in allowed if (floor := _terminal_compound_floor(slot, pattern))
        )
        minimum = min(floors, default=None)
        return minimum is not None and confirmed_leg_capacity(weekly, number) >= minimum

    def can_check_extra_role(weekly: WaveScenario, number: int) -> bool:
        return can_check_another_triangle(weekly, number) or can_check_compound_role(weekly, number)

    def can_check_triple(start: int, end: int, allowed: Sequence[Pattern]) -> bool:
        return (
            classical
            and depth > 0
            and "WXYXZ" in allowed
            and end - start >= _TRIPLE_FLOOR
            and budget.component_capacity(zigzags, as_of).transitions(start, end) >= _TRIPLE_FLOOR
        )

    relations = []
    historical: list[_HistoricalLeg] = []
    archived_parents = {item.scenario_id for item in weekly_result.result.scenarios}
    weekly_options = (
        _with_alternative_roles(
            weekly_result,
            as_of,
            extra_proof=can_check_extra_role if depth > 0 else None,
            eligible=role_eligible,
        )
        if classical
        else tuple((parent, None) for parent in _options(weekly_result))
    )
    for weekly, selected_legs in weekly_options:
        waves = _waves(weekly)
        needs_compound = classical and weekly.pattern_type in COMBINATIONS
        parent_witness = compound_clock(weekly) if needs_compound else None
        evidence = None
        if classical and weekly.scenario_id not in archived_parents and len(waves) >= 2:
            evidence = PeriodParentEvidence(
                pattern_type=weekly.pattern_type,
                variant=weekly.variant,
                stage=weekly.stage,
                timeframe=weekly_bundle.timeframe,
                price_coordinate_id=weekly_bundle.provenance.price_coordinate_id,
                waves=waves,
            )
        for index, (first, last) in enumerate(pairwise(waves)):
            if selected_legs is not None and index + 1 not in selected_legs:
                continue
            left, right = first.pivot, last.pivot
            identity = {
                "weekly_scenario_id": weekly.scenario_id,
                "parent_wave_label": last.label,
                "weekly_point_ids": (left.extreme_bar_id, right.extreme_bar_id),
                "parent_evidence": evidence,
            }
            if not budget.take():
                relations.append(
                    WaveRelation(**identity, reason="SEARCH_LIMITED: 日周关联预算耗尽")
                )
                continue
            if scale is None:
                reason = (
                    f"{PRICE_MISMATCH}: 日周价格口径不可比" if classical else "日周价格口径不可比"
                )
                relations.append(WaveRelation(**identity, reason=reason))
                continue
            alignment_at = None
            if classical:
                if left.index >= right.index or not all(
                    pivot_matches(point, weekly_bundle) for point in (left, right)
                ):
                    relations.append(
                        WaveRelation(
                            **identity, reason=f"{PIVOT_MISMATCH}: 父端点不属于当前周线输入"
                        )
                    )
                    continue
                first_week, last_week = present_weeks[left.index], present_weeks[right.index]
                required = expected_weeks[
                    bisect_left(expected_weeks, first_week) : bisect_right(
                        expected_weeks, last_week
                    )
                ]
                if present_weeks[left.index : right.index + 1] != required:
                    relations.append(
                        WaveRelation(**identity, reason=f"{PERIOD_INPUT_GAP}: 父腿含缺失周线")
                    )
                    continue
                span_checks = (week_proof(i) for i in range(left.index, right.index + 1))
                issue = None
                alignment_at = bridge_at
                for issue, witnessed in span_checks:
                    if issue is not None:
                        break
                    if alignment_at is None or witnessed > alignment_at:
                        alignment_at = witnessed
                if issue is not None:
                    reason = (
                        "父腿内存在与日线聚合不符的周价格"
                        if issue == PRICE_MISMATCH
                        else "父腿内存在不完整或尚不可见的交易周"
                    )
                    relations.append(WaveRelation(**identity, reason=f"{issue}: {reason}"))
                    continue
            starts, ends = indices_for(left), indices_for(right)
            if not starts or not ends:
                relations.append(
                    WaveRelation(**identity, reason="周极值无法在同一价格坐标的完整交易周中核实")
                )
                continue
            start, end = starts[0], ends[-1]
            fixed = is_confirmed(left, as_of) and is_confirmed(right, as_of)
            if right.state == "DEVELOPING":
                end = max(i for indices in by_week.values() for i in indices)
            if end <= start:
                continue
            lo, hi = daily_bundle.bars[start].session_date, daily_bundle.bars[end].session_date
            if bisect_right(missing, hi) > bisect_left(missing, lo):
                relations.append(WaveRelation(**identity, reason="父腿区间存在应有交易日缺口"))
                continue
            unique = len(starts) == len(ends) == 1
            if needs_compound and parent_witness is None:
                a, b = actual.get((start, left.kind)), actual.get((end, right.kind))
                relations.append(
                    WaveRelation(
                        **identity,
                        relation="EXACT_LEG" if unique else "UNDETERMINED",
                        status="PROVISIONAL" if unique else "UNDETERMINED",
                        daily_point_ids=(
                            (a.extreme_bar_id, b.extreme_bar_id)
                            if fixed and unique and a is not None and b is not None
                            else ()
                        ),
                        reason=COMPOUND_PARENT_PENDING,
                    )
                )
                continue
            if parent_witness is not None:
                alignment_at = max(alignment_at or parent_witness, parent_witness)
            allowed = allowed_child_templates_advanced(weekly.pattern_type, index, weekly.variant)
            parent_slot = ParentSlot(weekly.pattern_type, index + 1, weekly.variant, weekly.stage)
            if classical:
                allowed = allowed_child_templates_classical(parent_slot)
            direction = right.price > left.price
            found = False
            exact_found = False
            for daily, lower in daily_waves:
                if len(lower) < 2:
                    continue
                a, b = lower[0].pivot, lower[-1].pivot
                if a.index < start or b.index > end:
                    continue
                exact = (
                    a.index in starts
                    and b.index in ends
                    and (a.kind, b.kind) == (left.kind, right.kind)
                )
                fixed_child = all(is_confirmed(wave.pivot, as_of) for wave in lower)
                admissible = daily.pattern_type in allowed
                if not classical:
                    admissible = admissible and variant_allowed_in_parent(
                        daily.variant, weekly.pattern_type, last.label
                    )
                diagonal_requires_role = classical and daily.pattern_type == "DIAGONAL"
                if diagonal_requires_role:
                    admissible = (
                        "DIAGONAL" in allowed and diagonal_role_at((parent_slot,)) is not None
                    )
                placement = (
                    triangle_placement((parent_slot,), daily.variant)
                    if classical and daily.pattern_type == "TRIANGLE"
                    else True
                )
                admissible = admissible and placement is not False
                if (
                    classical
                    and weekly.pattern_type == "TRIANGLE"
                    and daily.pattern_type in COMBINATIONS
                ):
                    admissible = admissible and daily.variant in {"DOUBLE_ZIGZAG", "TRIPLE_ZIGZAG"}
                if (
                    exact
                    and unique
                    and fixed
                    and fixed_child
                    and (direction != (b.price > a.price) or (allowed and not admissible))
                ):
                    relation, status, reason = (
                        "INCOMPATIBLE",
                        "INCOMPATIBLE",
                        "子浪违反方向或父腿位置规则",
                    )
                elif (
                    exact
                    and unique
                    and fixed
                    and fixed_child
                    and admissible
                    and placement is True
                    and not diagonal_requires_role
                    and has_verified_structure(daily.structure, depth, classical=classical)
                ):
                    if classical and daily.scenario_id not in checked_structures:
                        valid = structure_matches(
                            daily.structure, daily_bundle, tuple(wave.pivot for wave in lower)
                        )
                        checked_at = proof_witness_at(
                            (wave.pivot for wave in lower), nodes=daily.structure.nodes
                        )
                        checked_structures[daily.scenario_id] = (
                            f"{PRICE_MISMATCH}: 子浪证明不属于当前日线坐标、端点或原始栏"
                            if not valid
                            else f"{PERIOD_INPUT_GAP}: 子浪证明在截止时尚不可见"
                            if checked_at is None or checked_at > as_of
                            else None
                        )
                    if classical and (failure := checked_structures[daily.scenario_id]):
                        relation, status, reason = (
                            "UNDETERMINED",
                            "UNDETERMINED",
                            failure,
                        )
                    else:
                        relation, status, reason = (
                            "EXACT_LEG",
                            "VERIFIED",
                            "完整父腿、价格及子浪证据均已核对"
                            if classical
                            else "完整周、价格及子浪证据均已核对",
                        )
                else:
                    relation = "EXACT_LEG" if exact else "CONTAINED"
                    status, reason = "PROVISIONAL", "已定位区间，端点、父腿或子浪证据仍待确认"
                relations.append(
                    WaveRelation(
                        **identity,
                        daily_scenario_id=daily.scenario_id,
                        relation=relation,
                        status=status,
                        daily_point_ids=tuple(wave.pivot.extreme_bar_id for wave in lower),
                        relative_degree=(
                            relative_degree_witness(
                                (left, right, a, b),
                                structure=daily.structure,
                                containing_witness_at=alignment_at,
                            )
                            if classical and status == "VERIFIED"
                            else None
                        ),
                        reason=reason,
                    )
                )
                found = True
                exact_found |= status == "VERIFIED"
            needs_role_proof = (
                classical
                and depth > 0
                and "DIAGONAL" in allowed
                and (role := diagonal_role_at((parent_slot,))) is not None
                and end - start >= diagonal_min_intervals(role)
            )
            triangle_parent = (
                classical
                and depth > 0
                and fixed
                and unique
                and "TRIANGLE" in allowed
                and end - start >= _TRIANGLE_FLOOR
                and can_check_another_triangle(weekly, index + 1)
            )
            can_prove_triple = fixed and unique and can_check_triple(start, end, allowed)
            compound_role_parent = (
                classical
                and depth > 0
                and fixed
                and unique
                and end - start >= _COMPOUND_PROOF_FLOOR
                and can_check_compound_role(weekly, index + 1)
            )
            can_prove_nesting = (
                classical
                and depth > 0
                and fixed
                and unique
                and "TRIANGLE" in allowed
                and end - start >= _NESTED_FLOOR
                and triangle_placement((parent_slot,), "CONTRACTING_TRIANGLE") is True
                and budget.component_capacity(zigzags, as_of).transitions(start, end)
                >= _NESTED_FLOOR
            )
            if (
                (
                    not exact_found
                    or needs_role_proof
                    or triangle_parent
                    or compound_role_parent
                    or can_prove_triple
                    or can_prove_nesting
                )
                and fixed
                and unique
                and allowed
            ):
                a, b = actual.get((start, left.kind)), actual.get((end, right.kind))
                if a is not None and b is not None:
                    if depth == 0:
                        if not found:
                            relations.append(
                                WaveRelation(
                                    **identity,
                                    relation="EXACT_LEG",
                                    status="PROVISIONAL",
                                    daily_point_ids=(a.extreme_bar_id, b.extreme_bar_id),
                                    reason="已核对历史父腿端点，未请求子浪认证",
                                )
                            )
                        continue
                    proof_parent = None
                    if triangle_parent or compound_role_parent:
                        proof_parent = evidence or PeriodParentEvidence(
                            pattern_type=weekly.pattern_type,
                            variant=weekly.variant,
                            stage=weekly.stage,
                            timeframe=weekly_bundle.timeframe,
                            price_coordinate_id=weekly_bundle.provenance.price_coordinate_id,
                            waves=waves,
                        )
                    historical.append(
                        _HistoricalLeg(
                            WaveRelation(**identity),
                            weekly.pattern_type,
                            a,
                            b,
                            allowed,
                            found,
                            parent_slot if classical else None,
                            proof_witness_at(
                                tuple(
                                    wave.pivot
                                    for wave in (
                                        waves
                                        if weekly.pattern_type in COMBINATIONS
                                        else waves[: index + 2]
                                    )
                                )
                                if triangle_parent or compound_role_parent
                                else (left, right),
                                containing_witness_at=alignment_at,
                            )
                            if classical
                            else None,
                            proof_parent if triangle_parent else None,
                            proof_parent if compound_role_parent else None,
                        )
                    )
                    continue
            if not found:
                reason = (
                    "SEARCH_LIMITED: 日周关联预算耗尽"
                    if budget.truncated
                    else "暂未找到可关联的日线结构"
                )
                relations.append(WaveRelation(**identity, reason=reason))
    relations.extend(
        _historical_relations(
            historical,
            daily_bundle,
            zigzags,
            as_of,
            depth,
            budget,
            classical=classical,
            cache_weight=cache_weight,
        )
    )
    if classical:
        relations = _distinct_rows(_bind_exact_proofs(relations, daily_scenarios))
    return _ordered(relations)


def _distinct_rows(rows: Sequence[WaveRelation]) -> list[WaveRelation]:
    """Collapse duplicate witnesses, never different parent IDs or partitions."""
    seen: dict[tuple, list[WaveRelation]] = defaultdict(list)
    result = []
    for row in rows:
        signature = (
            row.weekly_scenario_id,
            row.parent_wave_label,
            row.daily_scenario_id,
            row.status,
            row.weekly_point_ids,
            row.daily_point_ids,
            row.structure.root_id if row.structure else None,
        )
        if row not in seen[signature]:
            seen[signature].append(row)
            result.append(row)
    return result


def _bind_exact_proofs(
    relations: list[WaveRelation], daily: Sequence[WaveScenario]
) -> list[WaveRelation]:
    """Bind a historical proof to the exact displayed partition, not merely its endpoints."""
    scenarios = {item.scenario_id: item for item in daily if item.stage == "COMPLETE"}

    def leg_key(row):
        return row.weekly_scenario_id, row.parent_wave_label, row.weekly_point_ids

    def points(pivots):
        return tuple((p.index, p.kind, p.extreme_bar_id, p.price) for p in pivots)

    findings: dict[tuple, list[tuple[int, WaveScenario]]] = defaultdict(list)
    for i, row in enumerate(relations):
        child = scenarios.get(row.daily_scenario_id)
        if row.status == "PROVISIONAL" and row.relation == "EXACT_LEG" and child is not None:
            key = leg_key(row), child.pattern_type, points(w.pivot for w in child.completed_waves)
            findings[key].append((i, child))
    replaced = set()
    for i, row in enumerate(relations):
        if row.status != "VERIFIED" or row.daily_scenario_id is not None or not row.structure:
            continue
        root = row.structure.nodes[0]
        key = leg_key(row), root.pattern_type, points(p.pivot for p in root.points)
        for old, child in findings.get(key, ()):
            if child.variant is None or child.variant == root.variant:
                relations[i] = row.model_copy(update={"daily_scenario_id": child.scenario_id})
                replaced.add(old)
                break
    return [row for i, row in enumerate(relations) if i not in replaced]


def _historical_match_row(
    parent: _HistoricalLeg,
    match: IntervalMatch,
    verified: bool,
    reason: str,
    *,
    classical: bool,
) -> WaveRelation:
    identity = (
        {"parent_evidence": parent.triangle_evidence}
        if parent.triangle_evidence is not None and match.template == "TRIANGLE"
        else {"parent_evidence": parent.compound_role_evidence}
        if parent.compound_role_evidence is not None
        and (
            _compound_triangle_roles(match)
            or _proved_terminal_compound(match)
            or (match.structure is not None and match.structure.expanding_action_clue() is not None)
        )
        else {}
    )
    return parent.relation.model_copy(
        update={
            **identity,
            "relation": "EXACT_LEG",
            "status": "VERIFIED" if verified else "PROVISIONAL",
            "daily_point_ids": tuple(point.extreme_bar_id for point in match.points),
            "structure": match.structure,
            "relative_degree": (
                relative_degree_witness(
                    match.points,
                    structure=match.structure,
                    containing_witness_at=parent.parent_witness_at,
                )
                if classical and verified
                else None
            ),
            "reason": reason,
        }
    )


def _triangle_nesting_positions(match: IntervalMatch) -> frozenset[int]:
    if match.template != "TRIANGLE" or match.structure is None:
        return frozenset()
    root = match.structure.nodes[0]
    inner = {node.node_id for node in match.structure.nodes if node.pattern_type == "TRIANGLE"}
    return frozenset(
        {
            leg.leg_number
            for leg in root.child_links
            if leg.leg_number in TRIANGLE_NESTING_LEGS and leg.child_node_id in inner
        }
        | {item.leg_number for item in root.nested_triangle_alternatives}
    )


def _triangle_parent_key(leg: _HistoricalLeg) -> tuple:
    row = leg.relation
    return row.weekly_scenario_id, row.parent_wave_label, row.weekly_point_ids


def _compound_triangle_roles(match: IntervalMatch) -> set[tuple[Pattern, str, int]]:
    if match.template not in COMBINATIONS or match.structure is None or match.variant is None:
        return set()
    root = match.structure.nodes[0]
    inner = {n.node_id for n in match.structure.nodes if n.pattern_type == "TRIANGLE"}
    return {
        (match.template, match.variant, leg.leg_number)
        for leg in root.child_links
        if leg.leg_number is not None and leg.status == "VERIFIED" and leg.child_node_id in inner
    }


def _proved_terminal_compound(match: IntervalMatch) -> bool:
    return bool(match.structure is not None and match.structure.terminal_compound_diagonal())


def _historical_relations(
    legs: Sequence[_HistoricalLeg],
    bundle: MarketDataBundle,
    zigzags: Sequence[ZigZagResult],
    as_of: datetime,
    depth: int,
    budget: SearchBudget,
    *,
    classical: bool = False,
    cache_weight: int = 40000,
) -> Iterator[WaveRelation]:
    interval_cache = BoundedIntervalCache(cache_weight) if classical else {}
    gaps = proof_gap_times(bundle) if classical else ()

    def prove(
        leg: _HistoricalLeg,
        allowed: tuple[Pattern, ...],
        work: SearchBudget,
        *,
        nested_triangle_leg: int | None = None,
        compound_triangle_role: tuple[str, int] | None = None,
        terminal_diagonal: bool = False,
        expanding_action_hint: bool = False,
    ) -> IntervalMatch:
        return match_interval(
            leg.left,
            leg.right,
            allowed,
            bundle.bars,
            zigzags,
            as_of=as_of,
            depth=depth + 1,
            budget=work,
            tick_size=bundle.instrument.tick_size,
            coordinate_id=bundle.provenance.price_coordinate_id,
            timeframe=bundle.timeframe,
            raw_bars=bundle.raw_bars,
            interval_cache=interval_cache,
            classical=classical,
            gaps=gaps,
            parent_path=(leg.parent_slot,) if leg.parent_slot else (),
            nested_triangle_leg=nested_triangle_leg,
            compound_triangle_role=compound_triangle_role,
            terminal_diagonal=terminal_diagonal,
            expanding_action_hint=expanding_action_hint,
        )

    diagonal_groups: dict[tuple[PivotPoint, PivotPoint, ParentSlot], list[_HistoricalLeg]] = (
        defaultdict(list)
    )
    triple_groups: dict[tuple[PivotPoint, PivotPoint, ParentSlot], list[_HistoricalLeg]] = (
        defaultdict(list)
    )
    nesting_groups: dict[tuple[PivotPoint, PivotPoint, ParentSlot], list[_HistoricalLeg]] = (
        defaultdict(list)
    )
    corrective_triangles: dict[tuple[PivotPoint, PivotPoint, ParentSlot], list[_HistoricalLeg]] = (
        defaultdict(list)
    )
    compound_triangles: dict[
        tuple[PivotPoint, PivotPoint, ParentSlot, Pattern, str, int], list[_HistoricalLeg]
    ] = defaultdict(list)
    compound_endings: dict[
        tuple[PivotPoint, PivotPoint, ParentSlot, Pattern], list[_HistoricalLeg]
    ] = defaultdict(list)
    if classical:
        capacity = budget.component_capacity(zigzags, as_of)
        for leg in legs:
            if leg.parent_slot is None:
                continue
            key = (leg.left, leg.right, leg.parent_slot)
            if leg.triangle_evidence is not None and leg.parent_pattern != "IMPULSE":
                corrective_triangles[key].append(leg)
            for pattern in leg.allowed:
                if (
                    (floor := _terminal_compound_floor(leg.parent_slot, pattern)) is not None
                    and leg.right.index - leg.left.index >= floor
                    and capacity.transitions(leg.left.index, leg.right.index) >= floor
                ):
                    compound_endings[(*key, pattern)].append(leg)
                for variant, number, minimum in _COMPOUND_TRIANGLE_REQUESTS.get(pattern, ()):
                    if (
                        leg.right.index - leg.left.index >= minimum
                        and budget.component_capacity(zigzags, as_of).transitions(
                            leg.left.index, leg.right.index
                        )
                        >= minimum
                    ):
                        compound_triangles[(*key, pattern, variant, number)].append(leg)
            if (
                "DIAGONAL" in leg.allowed
                and (role := diagonal_role_at((leg.parent_slot,))) is not None
                and leg.right.index - leg.left.index >= diagonal_min_intervals(role)
            ):
                diagonal_groups[key].append(leg)
            if (
                "WXYXZ" in leg.allowed
                and leg.right.index - leg.left.index >= _TRIPLE_FLOOR
                and budget.component_capacity(zigzags, as_of).transitions(
                    leg.left.index, leg.right.index
                )
                >= _TRIPLE_FLOOR
            ):
                triple_groups[key].append(leg)
            if (
                "TRIANGLE" in leg.allowed
                and leg.right.index - leg.left.index >= _NESTED_FLOOR
                and triangle_placement((leg.parent_slot,), "CONTRACTING_TRIANGLE") is True
                and budget.component_capacity(zigzags, as_of).transitions(
                    leg.left.index, leg.right.index
                )
                >= _NESTED_FLOOR
            ):
                nesting_groups[key].append(leg)
    # A plain impulse or ABC on this interval must not preempt the diagonal,
    # and an ABC's proof cannot stand in for an impulse/flat parent. Only
    # identical inputs and parent slots share a search; each relation keeps
    # its own parent identity, price evidence and observability boundary.
    jobs: list[tuple[Sequence[_HistoricalLeg], Pattern | None]] = [
        (group, "DIAGONAL") for group in diagonal_groups.values()
    ]
    # A generic historical lookup can return an ABC or spend its allowance
    # within ABC proofs before it ever tests the five-component partition.
    # Keep the exact triple hypothesis as a distinct job with the same budget.
    jobs.extend((group, "WXYXZ") for group in triple_groups.values())
    jobs.extend(((leg,), None) for leg in legs)
    # A generic proof may legitimately choose a zigzag on the same wave-4
    # interval. Keep it, then give the explicit triangle a bounded chance.
    regular_count = len(jobs)
    jobs.extend(
        ((leg,), "TRIANGLE")
        for leg in legs
        if leg.triangle_evidence is not None and leg.parent_pattern == "IMPULSE"
    )
    triangles_proved = set()
    nesting_proved: dict[int, frozenset[int]] = {}
    compound_proved: dict[int, set[tuple[Pattern, str, int]]] = defaultdict(set)
    endings_proved: set[tuple[int, Pattern]] = set()
    # Reserve a small share within the same hard limit before generic jobs can
    # spend the entire budget on their first partitions. It is zero on spans
    # without the necessary raw capacity, and never changes the primary count.
    nested_jobs = [
        (group, number) for group in nesting_groups.values() for number in TRIANGLE_NESTING_LEGS
    ]
    nesting_reserve = min(
        (budget.limit - budget.expansions) // 8, _NESTING_WORK_SHARE_PER_JOB * len(nested_jobs)
    )
    triangle_reserve = min(
        (budget.limit - budget.expansions) // 8,
        _TRIANGLE_ROLE_WORK_SHARE_PER_JOB * len(corrective_triangles),
    )
    compound_reserve = min(
        (budget.limit - budget.expansions) // 8,
        _COMPOUND_TRIANGLE_WORK_SHARE_PER_JOB * len(compound_triangles),
    )
    ending_reserve = min(
        (budget.limit - budget.expansions) // 16,
        _COMPOUND_ENDING_WORK_SHARE_PER_JOB * len(compound_endings),
    )
    special_triples = {key[:4] for key in compound_triangles if key[3] == "WXYXZ"}
    special_triples.update(key for key in compound_endings if key[3] == "WXYXZ")
    deferred_triples: list[tuple[Sequence[_HistoricalLeg], IntervalMatch, int]] = []
    # Match displayed counts first. Each historical interval gets a share of the
    # remaining budget so a long early leg cannot suppress other parent links.
    for index, (parents, scope) in enumerate(jobs):
        leg = parents[0]
        key = _triangle_parent_key(leg)
        scoped_triangle = scope == "TRIANGLE"
        if scoped_triangle and key in triangles_proved:
            continue
        remaining = (
            budget.limit
            - budget.expansions
            - nesting_reserve
            - triangle_reserve
            - compound_reserve
            - ending_reserve
        )
        batch_end = len(jobs) if scoped_triangle else regular_count
        allowance = min(remaining, max(1, remaining // (batch_end - index)))
        local = SearchBudget(allowance, live_evidence=budget.live_evidence)
        match = prove(leg, leg.allowed if scope is None else (scope,), local)
        budget.expansions += local.expansions
        budget.pruned += local.pruned
        budget.cache_hits += local.cache_hits
        limited = local.truncated or allowance == 0 or (classical and match.search_limited)
        if (
            limited
            and scope == "WXYXZ"
            and (leg.left, leg.right, leg.parent_slot, scope) in special_triples
        ):
            deferred_triples.append((parents, match, allowance))
            continue
        if limited:
            budget.mark_limit("HISTORICAL_RELATION_LIMIT")
        if (
            match.status == "VERIFIED"
            and match.template is not None
            and (
                classical
                or variant_allowed_in_parent(
                    match.variant, leg.parent_pattern, leg.relation.parent_wave_label
                )
            )
        ):
            verified = has_verified_structure(match.structure, depth, classical=classical) and (
                not classical or not limited
            )
            if verified:
                reason = f"历史父腿的 {match.template} 分段已验证"
            elif limited:
                reason = f"SEARCH_LIMITED: 历史父腿匹配 {match.template}，内部证据搜索未完成"
            else:
                reason = f"历史父腿匹配 {match.template} 的端点，待补内部证据"
            if leg.triangle_evidence is not None and match.template == "TRIANGLE":
                if verified:
                    triangles_proved.add(key)
            for parent in parents:
                if verified and compound_triangles and (roles := _compound_triangle_roles(match)):
                    compound_proved[id(parent)].update(roles)
                if verified and compound_endings and _proved_terminal_compound(match):
                    endings_proved.add((id(parent), match.template))
                if verified and nested_jobs and (positions := _triangle_nesting_positions(match)):
                    nesting_proved[id(parent)] = (
                        nesting_proved.get(id(parent), frozenset()) | positions
                    )
                yield _historical_match_row(parent, match, verified, reason, classical=classical)
        else:
            for parent in parents:
                if not ((scope is None and not parent.displayed) or (classical and limited)):
                    continue
                reason = (
                    "SEARCH_LIMITED: 历史父腿预算耗尽" if limited else "暂未找到可关联的日线结构"
                )
                if scoped_triangle:
                    reason = "SEARCH_LIMITED: 浪4三角形的独立父腿查证预算耗尽"
                elif scope == "DIAGONAL":
                    reason = "SEARCH_LIMITED: 楔形的独立父腿查证预算耗尽"
                elif scope == "WXYXZ":
                    reason = "SEARCH_LIMITED: 三重复合调整的独立父腿查证预算耗尽"
                if classical and not limited and match.reason_code is not None:
                    reason += f"（{match.reason_code}）"
                yield parent.relation.model_copy(update={"reason": reason})

    # Give the extra scope its own bounded slice, then return unused work to
    # previously supported scopes. A verified generic tree does not disprove
    # a different partition with a terminal C diagonal.
    completed_compounds = set()
    unproved_endings = [
        (group, key[-1])
        for key, parents in compound_endings.items()
        if (group := tuple(p for p in parents if (id(p), key[-1]) not in endings_proved))
    ]
    for i, (group, pattern) in enumerate(unproved_endings):
        allowance = ending_reserve // (len(unproved_endings) - i)
        local = budget.proof_slice(allowance)
        match = prove(group[0], (pattern,), local, terminal_diagonal=True) if local.limit else None
        budget.charge_proof_slice(local)
        ending_reserve -= local.expansions
        if match is None or local.truncated or match.search_limited:
            budget.mark_limit("HISTORICAL_COMPOUND_ENDING_LIMIT")
            reason = f"SEARCH_LIMITED: {pattern} 末组件 C 的终结楔形查证预算耗尽"
            for parent in group:
                yield parent.relation.model_copy(update={"reason": reason})
        elif (
            match.status == "VERIFIED"
            and _proved_terminal_compound(match)
            and has_verified_structure(match.structure, depth, classical=True)
        ):
            first = group[0]
            completed_compounds.add((first.left, first.right, first.parent_slot, pattern))
            reason = f"历史父腿保留 {pattern} 的另一套已证分段（末组件 C 为终结楔形）"
            for parent in group:
                yield _historical_match_row(parent, match, True, reason, classical=True)

    unproved_compounds = [(parents, scope[-3:]) for scope, parents in compound_triangles.items()]
    unproved_compounds = [
        (group, scope)
        for parents, scope in unproved_compounds
        if (group := tuple(p for p in parents if scope not in compound_proved[id(p)]))
    ]
    for i, (group, scope) in enumerate(unproved_compounds):
        pattern, variant, number = scope
        remaining = budget.limit - budget.expansions - nesting_reserve - triangle_reserve
        local = budget.proof_slice(
            min(remaining, max(1, remaining // (len(unproved_compounds) - i)))
        )
        match = (
            prove(group[0], (pattern,), local, compound_triangle_role=(variant, number))
            if local.limit
            else None
        )
        budget.charge_proof_slice(local)
        label = _LABELS[pattern][number]
        if match is None or local.truncated or match.search_limited:
            budget.mark_limit("HISTORICAL_COMPOUND_TRIANGLE_LIMIT")
            reason = f"SEARCH_LIMITED: {pattern} 的浪 {label} 三角形查证预算耗尽"
            for parent in group:
                yield parent.relation.model_copy(update={"reason": reason})
        elif (
            match.status == "VERIFIED"
            and scope in _compound_triangle_roles(match)
            and has_verified_structure(match.structure, depth, classical=True)
        ):
            first = group[0]
            completed_compounds.add((first.left, first.right, first.parent_slot, pattern))
            reason = f"历史父腿保留 {pattern} 的另一套已证分段（浪 {label} 为三角形）"
            for parent in group:
                yield _historical_match_row(parent, match, True, reason, classical=True)

    unproved_triangles = [
        group
        for parents in corrective_triangles.values()
        if (group := tuple(p for p in parents if _triangle_parent_key(p) not in triangles_proved))
    ]
    for i, group in enumerate(unproved_triangles):
        remaining = budget.limit - budget.expansions - nesting_reserve
        local = budget.proof_slice(
            min(remaining, max(1, remaining // (len(unproved_triangles) - i)))
        )
        match = prove(group[0], ("TRIANGLE",), local) if local.limit else None
        budget.charge_proof_slice(local)
        if match is None or local.truncated or match.search_limited:
            budget.mark_limit("HISTORICAL_TRIANGLE_ROLE_LIMIT")
            for parent in group:
                yield parent.relation.model_copy(
                    update={"reason": "SEARCH_LIMITED: 修正浪父腿的三角形查证预算耗尽"}
                )
        elif match.status == "VERIFIED" and has_verified_structure(
            match.structure, depth, classical=True
        ):
            for parent in group:
                if positions := _triangle_nesting_positions(match):
                    nesting_proved[id(parent)] = (
                        nesting_proved.get(id(parent), frozenset()) | positions
                    )
                yield _historical_match_row(
                    parent, match, True, "历史父腿的 TRIANGLE 分段已验证", classical=True
                )

    pending = [
        (tuple(leg for leg in group if number not in nesting_proved.get(id(leg), ())), number)
        for group, number in nested_jobs
    ]
    pending = [(group, number) for group, number in pending if group]
    for i, (group, number) in enumerate(pending):
        leg = group[0]
        allowance = max(1, (budget.limit - budget.expansions) // (len(pending) - i))
        local = budget.proof_slice(allowance)
        match = (
            prove(leg, ("TRIANGLE",), local, nested_triangle_leg=number) if local.limit else None
        )
        budget.charge_proof_slice(local)
        if match is None or local.truncated or match.search_limited:
            budget.mark_limit("HISTORICAL_NESTED_TRIANGLE_LIMIT")
            reason = f"SEARCH_LIMITED: 浪 {'ABCDE'[number - 1]} 嵌套的独立分浪预算耗尽"
            for parent in group:
                yield parent.relation.model_copy(update={"reason": reason})
        elif (
            match.status == "VERIFIED"
            and number in _triangle_nesting_positions(match)
            and has_verified_structure(match.structure, depth, classical=True)
        ):
            for parent in group:
                reason = f"历史父腿保留 TRIANGLE 的另一套已证分段（浪 {'ABCDE'[number - 1]} 嵌套）"
                yield _historical_match_row(parent, match, True, reason, classical=True)

    # A new scoped proof can finish while the pre-existing triple query
    # stopped on a smaller slice. Reuse any unused shares for those ordinary
    # queries before publishing their limit, so the alternative cannot silently
    # displace the ordinary partition just because it was cheaper to prove.
    exercise = sum(
        (parents[0].left, parents[0].right, parents[0].parent_slot, "WXYXZ") in completed_compounds
        for parents, _, _ in deferred_triples
    )
    for parents, earlier, earlier_limit in deferred_triples:
        leg = parents[0]
        if (leg.left, leg.right, leg.parent_slot, "WXYXZ") in completed_compounds:
            remaining = budget.limit - budget.expansions
            share = remaining // exercise
            exercise -= 1
            if share > earlier_limit:
                local = budget.proof_slice(share)
                retry = prove(leg, ("WXYXZ",), local)
                budget.charge_proof_slice(local)
                if (
                    not local.truncated
                    and not retry.search_limited
                    and retry.status == "VERIFIED"
                    and has_verified_structure(retry.structure, depth, classical=True)
                ):
                    for parent in parents:
                        yield _historical_match_row(
                            parent, retry, True, "历史父腿的 WXYXZ 分段已验证", classical=True
                        )
                    continue
        budget.mark_limit("HISTORICAL_RELATION_LIMIT")
        for parent in parents:
            if earlier.status == "VERIFIED" and earlier.template is not None:
                yield _historical_match_row(
                    parent,
                    earlier,
                    False,
                    "SEARCH_LIMITED: 历史父腿匹配 WXYXZ，内部证据搜索未完成",
                    classical=True,
                )
            else:
                yield parent.relation.model_copy(
                    update={"reason": "SEARCH_LIMITED: 三重复合调整的独立父腿查证预算耗尽"}
                )

    # A geometry-only clue never displaces even a provisional attempt at
    # legal subdivisions. Inspect it with remaining work, after all proofs.
    action_groups = [
        tuple(p for p in group if p.compound_role_evidence is not None)
        for key, group in compound_triangles.items()
        if key[-3:] == ("WXY", "DOUBLE_THREE", 3)
    ]
    action_groups = [group for group in action_groups if group]
    for i, group in enumerate(action_groups):
        share = (budget.limit - budget.expansions) // (len(action_groups) - i)
        if share <= 0:
            continue
        local = budget.proof_slice(share)
        match = prove(
            group[0],
            ("WXY",),
            local,
            compound_triangle_role=("DOUBLE_THREE", 3),
            expanding_action_hint=True,
        )
        budget.charge_proof_slice(local)
        if match.structure is None or match.structure.expanding_action_clue() is None:
            continue
        for parent in group:
            yield _historical_match_row(
                parent,
                match,
                False,
                "横向双重三浪末 Y 有扩散三角形线索，作用位置未证实",
                classical=True,
            )


def _ordered(relations: list[WaveRelation]) -> tuple[WaveRelation, ...]:
    order = {"VERIFIED": 0, "PROVISIONAL": 1, "INCOMPATIBLE": 2, "UNDETERMINED": 3}
    return tuple(sorted(relations, key=lambda item: order[item.status]))
