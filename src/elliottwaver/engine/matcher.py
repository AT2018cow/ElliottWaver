"""Bounded search of current counts, including a separately developing last leg."""

from bisect import bisect_left
from collections import OrderedDict, deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import cached_property, partial
from itertools import pairwise
from typing import Literal

from elliottwaver.config import SearchConfig
from elliottwaver.engine.component_bounds import (
    CapacityAssessment,
    EvidenceCapacity,
    profile_floors,
)
from elliottwaver.engine.root_retention import CandidateReservoir
from elliottwaver.engine.rules import (
    ClassicalPathFacts,
    RejectedPath,
    RootRuleRecords,
    check_pattern,
    classical_root_gate_rejects,
    classify_variant,
    compound_outline_is_geometric,
)
from elliottwaver.engine.search_facts import PrefixExtents, PrefixWitnesses, anchor_distance_bounds
from elliottwaver.engine.templates import (
    CLASSICAL_TEMPLATES,
    COMBINATIONS,
    TEMPLATES,
    ParentPath,
    PatternTemplate,
    compound_variants,
    diagonal_role_at,
)
from elliottwaver.engine.zigzag import ZigZagResult, merged_confirmed
from elliottwaver.schemas.market import Bar
from elliottwaver.schemas.wave import (
    CompoundOutlineEvidence,
    Pattern,
    PivotPoint,
    RootFrontierStop,
    RootRetention,
    RuleResult,
    WaveScenario,
)
from elliottwaver.util import digest

_MAX_RULE_MEMO_ROWS = 4096
_MAX_STOP_MEMO_ROWS = 4096
ROOT_FRONTIER_ID = "root-frontier-resume-v1"


def first_leg_direction(point: PivotPoint) -> int:
    """A classical count starts up from a low and down from a high."""
    return 1 if point.kind == "LOW" else -1


@dataclass(frozen=True)
class Candidate:
    template: PatternTemplate
    completed: tuple[PivotPoint, ...]
    tip: PivotPoint
    direction: int
    stage: str
    rules: tuple[RuleResult, ...]
    scales: tuple[float, ...]
    variant: str | None = None

    @property
    def developing(self) -> bool:
        return self.stage != "COMPLETE"

    @cached_property
    def points(self) -> tuple[PivotPoint, ...]:
        return self.completed + (self.tip,) if self.developing else self.completed

    @cached_property
    def key(self) -> str:
        identity = [
            self.template.name,
            self.stage,
            self.direction,
            [(p.extreme_bar_id, p.kind, p.price) for p in self.completed],
            (self.tip.extreme_bar_id, self.tip.price),
        ]
        if self.variant is not None:
            identity.append(self.variant)
        return digest(identity)[:24]


@dataclass
class SearchBudget:
    limit: int
    expansions: int = 0
    pruned: int = 0
    cache_hits: int = 0
    truncated: bool = False
    cutoffs: set[str] = field(default_factory=set)
    anchor_pruned: int = 0
    interval_rule_cache_hits: int = 0
    interval_grammar_cache_hits: int = 0
    interval_stop_cache_hits: int = 0
    mandatory_capacity_stops: int = 0
    denied_expansions: int = 0
    root_paths_deferred: int = 0
    root_paths_resumed: int = 0
    root_dead_ends: int = 0
    orthodox_backbones_reused: int = 0
    root_frontier_stop: RootFrontierStop | None = None
    root_retention: RootRetention | None = None
    compound_outlines_deferred: tuple[CompoundOutlineEvidence, ...] = ()
    live_evidence: bool = field(default=False, kw_only=True)
    _bar_ids: OrderedDict[int, tuple[Bar, str]] = field(default_factory=OrderedDict, repr=False)
    _bar_scopes: dict[int, tuple[Sequence[Bar], str]] = field(default_factory=dict, repr=False)
    _pivot_scopes: dict[int, tuple[ZigZagResult, str]] = field(default_factory=dict, repr=False)
    _bar_positions: dict[int, tuple[Sequence[Bar], dict[str, int]]] = field(
        default_factory=dict, repr=False
    )
    _merged: dict[tuple, tuple[tuple[ZigZagResult, ...], tuple[PivotPoint, ...]]] = field(
        default_factory=dict, repr=False
    )
    _component_capacities: OrderedDict[tuple, EvidenceCapacity] = field(
        default_factory=OrderedDict, repr=False
    )
    _extents: dict[tuple[int, int], PrefixExtents] = field(default_factory=dict, repr=False)
    _witnesses: OrderedDict[
        tuple[int, int, str, datetime, tuple[datetime, ...]], PrefixWitnesses
    ] = field(default_factory=OrderedDict, repr=False)
    _interval_rules: OrderedDict[tuple, tuple[tuple[str | None, tuple[RuleResult, ...]], ...]] = (
        field(default_factory=OrderedDict, repr=False)
    )
    _interval_stops: OrderedDict[tuple, tuple[Pattern | None, float | None]] = field(
        default_factory=OrderedDict, repr=False
    )

    def price_extents(self, bars: Sequence[Bar], raw: Sequence[Bar] | None = None) -> PrefixExtents:
        receipts = (raw if raw is not None else bars) if self.live_evidence else None
        if not isinstance(bars, tuple) or (raw is not None and not isinstance(raw, tuple)):
            return PrefixExtents(bars, limit=0, receipt_bars=receipts, evidence_bars=raw)
        key = id(bars), id(raw)
        if (current := self._extents.get(key)) is None:
            current = self._extents[key] = PrefixExtents(
                bars, receipt_bars=receipts, evidence_bars=raw
            )
        return current

    def merged_pivots(
        self, zigzags: Sequence[ZigZagResult], as_of: datetime
    ) -> tuple[PivotPoint, ...]:
        key = tuple(sorted(map(id, zigzags))), as_of
        if key not in self._merged:
            self._merged[key] = (tuple(zigzags), merged_confirmed(zigzags, as_of))
        return self._merged[key][1]

    def component_capacity(
        self, zigzags: Sequence[ZigZagResult], as_of: datetime
    ) -> EvidenceCapacity:
        key = tuple(sorted(map(id, zigzags))), as_of
        if (capacity := self._component_capacities.get(key)) is not None:
            self._component_capacities.move_to_end(key)
            return capacity
        capacity = EvidenceCapacity.from_confirmed(self.merged_pivots(zigzags, as_of))
        self._component_capacities[key] = capacity
        if len(self._component_capacities) > 8:
            self._component_capacities.popitem(last=False)
        return capacity

    def prefix_witnesses(
        self,
        bars: Sequence[Bar],
        raw: Sequence[Bar],
        coordinate_id: str,
        as_of: datetime,
        gaps: tuple[datetime, ...],
    ) -> PrefixWitnesses:
        if not isinstance(bars, tuple) or not isinstance(raw, tuple):
            return PrefixWitnesses(
                bars, raw, coordinate_id, as_of, gaps, limit=0, live_evidence=self.live_evidence
            )
        key = (id(bars), id(raw), coordinate_id, as_of, gaps)
        if (witnesses := self._witnesses.get(key)) is not None:
            self._witnesses.move_to_end(key)
            return witnesses
        witnesses = PrefixWitnesses(
            bars, raw, coordinate_id, as_of, gaps, live_evidence=self.live_evidence
        )
        self._witnesses[key] = witnesses
        if len(self._witnesses) > 4:
            self._witnesses.popitem(last=False)
        return witnesses

    def bar_id(self, bar: Bar) -> str:
        key = id(bar)
        if (stored := self._bar_ids.get(key)) is not None:
            return stored[1]
        value = bar.bar_id
        if len(self._bar_ids) >= 32768:
            self._bar_ids.popitem(last=False)
        self._bar_ids[key] = bar, value
        return value

    def bar_position(self, bars: Sequence[Bar], bar_id: str) -> int | None:
        if not isinstance(bars, tuple):
            return next(
                (
                    index
                    for index in reversed(range(len(bars)))
                    if self.bar_id(bars[index]) == bar_id
                ),
                None,
            )
        key = id(bars)
        if key not in self._bar_positions:
            self._bar_positions[key] = (
                bars,
                {self.bar_id(bar): index for index, bar in enumerate(bars)},
            )
        return self._bar_positions[key][1].get(bar_id)

    def evidence_scope(
        self, bars: Sequence[Bar], raw_bars: Sequence[Bar], zigzags: Sequence[ZigZagResult]
    ) -> tuple[str, str, tuple[str, ...]]:
        """Bind a cache entry to both price series and the actual pivot witnesses."""

        def series_key(series: Sequence[Bar]) -> str:
            if not isinstance(series, tuple):
                return digest([(self.bar_id(bar), bar.observed_at) for bar in series])
            key = id(series)
            if key not in self._bar_scopes:
                self._bar_scopes[key] = (
                    series,
                    digest([(self.bar_id(bar), bar.observed_at) for bar in series]),
                )
            return self._bar_scopes[key][1]

        def pivot_key(zz: ZigZagResult) -> str:
            key = id(zz)
            if key not in self._pivot_scopes:
                self._pivot_scopes[key] = (zz, digest(zz.confirmed))
            return self._pivot_scopes[key][1]

        return series_key(bars), series_key(raw_bars), tuple(sorted(map(pivot_key, zigzags)))

    def interval_rules(
        self,
        template: PatternTemplate,
        points: tuple[PivotPoint, ...],
        bars: tuple[Bar, ...],
        raw: tuple[Bar, ...],
        direction: int,
        tick_size: float,
        parent_path: ParentPath,
        price_extents: PrefixExtents,
    ) -> tuple[tuple[str | None, tuple[RuleResult, ...]], ...]:
        """Memoize pure rule rows, never a placement decision or completed proof."""
        proof_role = (
            (bool(parent_path), diagonal_role_at(parent_path))
            if template.name == "DIAGONAL"
            else None
        )
        key = (
            self.evidence_scope(bars, raw, ())[:2],
            self.live_evidence,
            template.name,
            points,
            direction,
            tick_size,
            proof_role,
        )
        if (rows := self._interval_rules.get(key)) is not None:
            self._interval_rules.move_to_end(key)
            self.cache_hits += 1
            self.interval_rule_cache_hits += 1
            return rows
        rows = tuple(
            candidate_rules(
                template,
                points,
                bars,
                direction,
                "COMPLETE",
                tick_size,
                True,
                classical=True,
                evidence_bars=raw,
                parent_path=parent_path,
                compact_rejections=True,
                price_extents=price_extents,
                canonical_bar_id=self.bar_id,
            )
        )
        self._interval_rules[key] = rows
        if len(self._interval_rules) > _MAX_RULE_MEMO_ROWS:
            self._interval_rules.popitem(last=False)
        return rows

    def exhausted_interval(self, key: tuple) -> tuple[Pattern | None, float | None] | None:
        """Retell an already seen zero-work stop only while still out of work."""
        if self.expansions < self.limit or (stop := self._interval_stops.get(key)) is None:
            return None
        self._interval_stops.move_to_end(key)
        self.interval_stop_cache_hits += 1
        self.cache_hits += 1
        self.take()  # Preserve the failed expansion and its cutoff diagnostics.
        self.cutoffs.add("STRUCTURE_LIMIT")
        return stop

    def remember_exhausted_interval(
        self, key: tuple, template: Pattern | None, scale: float | None
    ) -> None:
        self._interval_stops[key] = (template, scale)
        self._interval_stops.move_to_end(key)
        if len(self._interval_stops) > _MAX_STOP_MEMO_ROWS:
            self._interval_stops.popitem(last=False)

    def mark_limit(self, reason: str) -> None:
        self.truncated = True
        self.cutoffs.add(reason)

    def take(self) -> bool:
        if self.expansions >= self.limit:
            self.denied_expansions += 1
            self.mark_limit("EXPANSION_LIMIT")
            return False
        self.expansions += 1
        return True

    def proof_slice(self, allowance: int) -> "SearchBudget":
        """Borrow work from the shared total without publishing a local cutoff."""
        return replace(
            self,
            limit=max(0, min(allowance, self.limit - self.expansions)),
            expansions=0,
            pruned=0,
            cache_hits=0,
            anchor_pruned=0,
            interval_rule_cache_hits=0,
            interval_grammar_cache_hits=0,
            interval_stop_cache_hits=0,
            mandatory_capacity_stops=0,
            denied_expansions=0,
            _interval_stops=OrderedDict(),
            truncated=False,
            cutoffs=set(),
        )

    def charge_proof_slice(self, work: "SearchBudget") -> None:
        if not 0 <= work.expansions <= min(work.limit, self.limit - self.expansions):
            raise ValueError("proof slice spent more than its shared allowance")
        self.expansions += work.expansions
        self.pruned += work.pruned
        self.cache_hits += work.cache_hits
        self.anchor_pruned += work.anchor_pruned
        self.interval_rule_cache_hits += work.interval_rule_cache_hits
        self.interval_grammar_cache_hits += work.interval_grammar_cache_hits
        self.interval_stop_cache_hits += work.interval_stop_cache_hits
        self.mandatory_capacity_stops += work.mandatory_capacity_stops


def deduplicate_candidates(
    candidates: Sequence[Candidate],
    *,
    tick_size: float = 0.01,
    ranked: Mapping[str, WaveScenario] | None = None,
    exact_structure: bool = False,
) -> list[Candidate]:
    """Merge near-identical endpoint sets without transitive structure collapse."""

    def rank(item: Candidate) -> tuple:
        if ranked is not None:
            score = ranked[item.key].score
            return -score.quality_score, -score.coverage, item.key
        return -len(item.scales), -len(item.points), item.template.name, item.stage, item.key

    def same_invalidation(left: Candidate, right: Candidate) -> bool:
        if ranked is None:
            return True
        a, b = ranked[left.key], ranked[right.key]
        if (a.degree, a.variant) != (b.degree, b.variant):
            return False
        ca = [(c.side, c.op, c.price) for c in a.conditions if c.kind == "INVALIDATION"]
        cb = [(c.side, c.op, c.price) for c in b.conditions if c.kind == "INVALIDATION"]
        return len(ca) == len(cb) and all(
            x[:2] == y[:2] and abs(x[2] - y[2]) <= tick_size
            for x, y in zip(sorted(ca), sorted(cb), strict=True)
        )

    ordered = sorted(candidates, key=rank)
    if exact_structure:
        exact: dict[tuple, Candidate] = {}
        for candidate in ordered:
            scenario = ranked[candidate.key] if ranked is not None else None
            signature = (
                candidate.template.name,
                candidate.stage,
                candidate.direction,
                candidate.variant,
                tuple((p.extreme_bar_id, p.kind, p.price) for p in candidate.points),
                scenario.structure.root_id if scenario and scenario.structure else None,
                tuple(
                    (option.parent_node_id, option.child_node_id, option.leg_number)
                    for option in scenario.parent_options
                    if option.status == "VERIFIED"
                )
                if scenario
                else (),
            )
            if signature not in exact:
                exact[signature] = candidate
                continue
            retained = exact[signature]
            scales = tuple(sorted(set(retained.scales + candidate.scales)))
            if scales != retained.scales:
                exact[signature] = replace(retained, scales=scales)
        return list(exact.values())
    kept: list[Candidate] = []
    for candidate in ordered:
        merged = False
        for index, representative in enumerate(kept):
            if (
                candidate.template.name != representative.template.name
                or candidate.variant != representative.variant
                or candidate.stage != representative.stage
                or candidate.direction != representative.direction
                or len(candidate.points) != len(representative.points)
            ):
                continue
            points_match = all(
                abs(left.index - right.index) <= 1
                and abs(left.price - right.price) <= tick_size
                and left.kind == right.kind
                for left, right in zip(candidate.points, representative.points, strict=True)
            )
            if points_match and same_invalidation(candidate, representative):
                kept[index] = replace(
                    representative,
                    scales=tuple(sorted(set(representative.scales + candidate.scales))),
                )
                merged = True
                break
        if not merged:
            kept.append(candidate)
    return kept


def _before_anchor(bar: Bar, anchor: date | datetime) -> bool:
    return bar.start_at < anchor if isinstance(anchor, datetime) else bar.session_date < anchor


def _anchor_matches(bar: Bar, anchor: date | datetime) -> bool:
    return bar.start_at == anchor if isinstance(anchor, datetime) else bar.session_date == anchor


def search(
    bars: Sequence[Bar],
    zigzags: Sequence[ZigZagResult],
    anchors: Sequence[date | datetime],
    config: SearchConfig,
    *,
    exact_anchor: bool = False,
    tick_size: float = 0.01,
    advanced: bool = False,
    budget: SearchBudget | None = None,
    classical_as_of: datetime | None = None,
    evidence_bars: Sequence[Bar] | None = None,
    gaps: tuple[datetime, ...] = (),
    on_proof_frontier: Callable[[Sequence[Candidate], SearchBudget, int], None] | None = None,
) -> tuple[list[Candidate], SearchBudget]:
    budget = budget if budget is not None else SearchBudget(config.max_expansions)
    found: dict[str, Candidate] = {}
    extrema: dict[tuple[int, int], tuple[float, float]] = {}
    classical = classical_as_of is not None
    stratified = classical and config.classical_retention_policy == "stratified_v1"
    reservoir = CandidateReservoir(config.classical_max_candidates, found) if stratified else None
    budget.root_retention = None
    price_extents = budget.price_extents(bars, evidence_bars) if classical else None
    if price_extents is not None and any(
        price_extents.ready_at(i) > classical_as_of for i in range(len(bars))
    ):
        raise ValueError("classical search requires an available bar prefix")
    if price_extents is not None and price_extents.first_unverified(0, len(bars) - 1) is not None:
        return [], budget
    merged = budget.merged_pivots(zigzags, classical_as_of) if classical_as_of is not None else ()
    capacity = budget.component_capacity(zigzags, classical_as_of) if classical else None
    deferred: dict[tuple, CompoundOutlineEvidence] = {}
    deferred_counts: dict[tuple, int] = {}
    budget.root_frontier_stop = None
    sources = bars if evidence_bars is None else evidence_bars

    def endpoint_identity(point: PivotPoint) -> tuple:
        return point.index, point.kind, point.extreme_bar_id, point.price

    witnesses = {endpoint_identity(point): point for point in merged}
    evaluated_paths: OrderedDict[tuple, tuple[str, ...]] = OrderedDict()
    path_cache_limit = min(4096, max(128, 2 * config.classical_max_candidates))
    queued: deque[tuple[int, Callable[[], Iterator[None]]]] = deque()
    retention_reached = False
    # Loan work only once, after three quarters of the remaining shared
    # allowance. The live geometry walkers resume at the next edge, including
    # when the loan is unused. This is not a second cap on geometry.
    initial_remaining = max(0, budget.limit - budget.expansions)
    proof_loan = initial_remaining // 4 if on_proof_frontier else 0
    # Under replacement, the geometry walk no longer stops at the first full
    # pool. Keep a separate quarter for proofs of the final retained pool.
    proof_reserve = proof_loan if stratified else 0
    proof_checkpoint = (
        budget.limit - proof_reserve - proof_loan if stratified else budget.limit - proof_loan
    )
    geometry_stopped = False
    templates = CLASSICAL_TEMPLATES if classical else TEMPLATES
    max_points = max(template.complete_points for template in templates)
    root_records = RootRuleRecords() if classical else None

    def count_rejection() -> None:
        budget.pruned += 1

    def root_bounds(
        points: Sequence[PivotPoint], first: Sequence[int], anchor: date | datetime
    ) -> tuple[int, ...]:
        return anchor_distance_bounds(
            first, tuple(_anchor_matches(bars[p.index], anchor) for p in points), max_points - 1
        )

    def record_stop(
        reason: Literal["EXPANSION_LIMIT", "CANDIDATE_RETENTION_LIMIT", "ROOT_PROOF_RESERVE"],
        phase: Literal["BACKBONE", "ORTHODOX", "RETAIN"],
        suffix: tuple[PivotPoint, ...],
        tip: PivotPoint,
    ) -> None:
        if classical and budget.root_frontier_stop is None:
            budget.root_frontier_stop = RootFrontierStop(
                reason=reason,
                phase=phase,
                endpoint_bar_ids=tuple(budget.bar_id(sources[point.index]) for point in suffix),
                tip_bar_id=budget.bar_id(sources[tip.index]),
            )

    def take_root() -> Literal["EXPANSION_LIMIT", "ROOT_PROOF_RESERVE"] | None:
        nonlocal geometry_stopped
        if proof_reserve and budget.limit - budget.expansions <= proof_reserve:
            geometry_stopped = True
            budget.mark_limit("ROOT_PROOF_RESERVE")
            return "ROOT_PROOF_RESERVE"
        if not budget.take():
            geometry_stopped = True
            return "EXPANSION_LIMIT"
        return None

    def offer(
        completed: tuple[PivotPoint, ...], tip: PivotPoint, tip_scales: tuple[float, ...] = ()
    ) -> None:
        nonlocal retention_reached
        source_scales = (
            tuple(sorted({*(p.scale for p in (*completed, tip)), *tip_scales}))
            if classical
            else (tip.scale,)
        )
        path_key = None
        accepted_keys = []
        if classical:
            completed = tuple(witnesses.get(endpoint_identity(p), p) for p in completed)
            path_key = (tuple(point.pivot_id for point in completed), endpoint_identity(tip))
            if path_key in evaluated_paths:
                budget.cache_hits += 1
                if stratified:
                    evaluated_paths.move_to_end(path_key)
                for key in evaluated_paths[path_key]:
                    previous = found.get(key)
                    if previous is None:
                        # This exact duplicate path cannot reopen an evicted seat.
                        continue
                    scales = tuple(sorted(set(previous.scales + source_scales)))
                    if scales != previous.scales:
                        found[key] = replace(previous, scales=scales)
                return
        length = len(completed)
        direction = first_leg_direction(completed[0])
        available = None
        developing_points = (*completed, tip)
        path_facts: dict[bool, ClassicalPathFacts] = {}
        for template in templates:
            stage = (
                "COMPLETE"
                if length == template.complete_points
                else template.developing_stages.get(length)
            )
            if stage is None:
                continue
            developing = stage != "COMPLETE"
            points = developing_points if developing else completed
            facts = None
            if price_extents is not None:
                facts = path_facts.get(developing)
                if facts is None:
                    facts = path_facts[developing] = ClassicalPathFacts(
                        points, bars, direction, developing, price_extents
                    )
            excluded_variants = ()
            if capacity is not None and advanced and template.name in COMBINATIONS:
                variants = compound_variants(template.name)
                if not compound_outline_is_geometric(points, direction, facts=facts):
                    budget.pruned += len(variants)
                    continue
                if available is None:
                    available = tuple(
                        capacity.transitions(a.index, b.index) for a, b in pairwise(completed)
                    )
                incompatible = []
                for variant in variants:
                    bounds = CapacityAssessment(
                        available, profile_floors(template.name, variant, length - 1)
                    )
                    if bounds.has_profile:
                        continue
                    incompatible.append(variant)
                    group = template.name, variant, stage, direction
                    deferred_counts[group] = deferred_counts.get(group, 0) + 1
                    if group not in deferred:
                        deferred[group] = CompoundOutlineEvidence(
                            pattern_type=template.name,
                            variant=variant,
                            stage=stage,
                            direction="UP" if direction > 0 else "DOWN",
                            outlines=1,
                            endpoint_bar_ids=tuple(
                                budget.bar_id(sources[p.index]) for p in completed
                            ),
                            available_transitions=bounds.available,
                            required_profiles=bounds.required,
                        )
                if len(incompatible) == len(variants):
                    continue
                excluded_variants = tuple(incompatible)
            for variant, rules in candidate_rules(
                template,
                points,
                bars,
                direction,
                stage,
                tick_size,
                advanced,
                classical=classical,
                evidence_bars=evidence_bars,
                reject_fast=classical,
                price_extents=price_extents,
                canonical_bar_id=budget.bar_id if classical else None,
                excluded_variants=excluded_variants,
                path_facts=facts,
                root_records=root_records,
                on_fast_rejection=count_rejection if classical else None,
                gaps=gaps,
            ):
                if any(rule.status == "FAIL" for rule in rules):
                    budget.pruned += 1
                    continue
                candidate = Candidate(
                    template,
                    completed,
                    tip,
                    direction,
                    stage,
                    rules,
                    source_scales,
                    variant,
                )
                key = candidate.key
                if classical and key not in found and len(found) >= config.classical_max_candidates:
                    budget.mark_limit("CANDIDATE_RETENTION_LIMIT")
                    record_stop("CANDIDATE_RETENTION_LIMIT", "RETAIN", completed, tip)
                    if reservoir is None:
                        retention_reached = True
                        return
                if key in found:
                    previous = found[key]
                    scales = tuple(sorted(set(previous.scales + candidate.scales)))
                    if advanced and min(p.scale for p in previous.points) > min(
                        p.scale for p in candidate.points
                    ):
                        candidate = previous
                    candidate = replace(candidate, scales=scales)
                    found[key] = candidate
                elif reservoir is not None:
                    if not reservoir.offer(candidate):
                        continue
                else:
                    found[key] = candidate
                if classical:
                    accepted_keys.append(key)
        if path_key is not None:
            evaluated_paths[path_key] = tuple(accepted_keys)
            if stratified and len(evaluated_paths) > path_cache_limit:
                evaluated_paths.popitem(last=False)

    def defer(
        advance: Callable[[list[tuple[int, ...]], int], Iterator[None]],
        paths: list[tuple[int, ...]],
        next_length: int,
    ) -> None:
        # A path is parked once per reached edge, so even a stopped run's
        # queue is bounded by the shared expansion allowance, not the full tree.
        for start in range(0, len(paths), config.beam_width):
            batch = paths[start : start + config.beam_width]
            queued.append((len(batch), partial(advance, batch, next_length)))
        budget.root_paths_deferred += len(paths)

    def walk(zz: ZigZagResult, anchor: date | datetime) -> Iterator[None]:
        pivots = zz.confirmed
        tip = zz.tip
        if tip is None or len(pivots) < 2:
            return
        if classical and any(
            p.confirmed_at is None or p.confirmed_at > classical_as_of for p in pivots
        ):
            return
        distances = (
            root_bounds(
                pivots,
                tuple(max(0, i - config.max_bridge_intervals) for i in range(len(pivots))),
                anchor,
            )
            if classical and exact_anchor
            else None
        )
        if distances and distances[-1] >= max_points:
            budget.anchor_pruned += 1
            return

        def predecessors(first: int, length: int, *, count: bool = True) -> Iterator[int]:
            for gap in range(1, config.max_bridge_intervals + 1, 2):
                previous = first - gap
                if previous < 0 or _before_anchor(bars[pivots[previous].index], anchor):
                    break
                if distances and distances[previous] > max_points - length:
                    if count:
                        budget.anchor_pruned += 1
                    continue
                yield previous

        def advance(paths: list[tuple[int, ...]], first_length: int) -> Iterator[None]:
            for length in range(first_length, max_points + 1):
                extended = []
                for path in paths:
                    for previous in predecessors(path[0], length):
                        if (reason := take_root()) is not None:
                            record_stop(
                                reason,
                                "BACKBONE",
                                tuple(pivots[i] for i in (previous, *path)),
                                tip,
                            )
                            return
                        p, q = pivots[previous], pivots[path[0]]
                        if _valid_edge(p, q, bars, extrema, budget, advanced):
                            indices = (previous, *path)
                            if not classical or length < max_points:
                                if (
                                    not classical
                                    or next(predecessors(previous, length + 1, count=False), None)
                                    is not None
                                ):
                                    extended.append(indices)
                                else:
                                    budget.root_dead_ends += 1
                            if not exact_anchor or _anchor_matches(bars[p.index], anchor):
                                offer(tuple(pivots[i] for i in indices), tip)
                        else:
                            budget.pruned += 1
                        yield
                if not extended:
                    return
                extended.sort(key=lambda p: (sum(b - a - 1 for a, b in pairwise(p)), p))
                paths = extended[: config.beam_width]
                overflow = []
                if advanced:
                    starts = {path[0] for path in paths}
                    for path in extended[config.beam_width :]:
                        if path[0] not in starts:
                            paths.append(path)
                            starts.add(path[0])
                        elif classical:
                            overflow.append(path)
                elif classical:
                    overflow = extended[config.beam_width :]
                if classical:
                    defer(advance, overflow, length + 1)
                elif len(extended) > len(paths):
                    budget.mark_limit("BEAM_LIMIT")
                    budget.pruned += len(extended) - len(paths)

        yield from advance([(len(pivots) - 1,)], 2)

    def walk_orthodox(
        tip: PivotPoint,
        backbone: tuple[int, ...],
        anchor: date | datetime,
        tip_scales: tuple[float, ...],
    ) -> Iterator[None]:
        candidates = tuple(
            point
            for point in merged
            if point.index < tip.index and not _before_anchor(bars[point.index], anchor)
        )
        indices = tuple(point.index for point in candidates)
        starts = tuple(
            bisect_left(
                indices,
                backbone[max(0, bisect_left(backbone, index) - config.max_bridge_intervals)],
            )
            for index in indices
        )
        distances = root_bounds(candidates, starts, anchor) if exact_anchor else None

        def predecessors(first: int, length: int, *, count: bool = True) -> Iterator[int]:
            right = candidates[first]
            for j in range(first - 1, starts[first] - 1, -1):
                if distances and distances[j] > max_points - length:
                    if count:
                        budget.anchor_pruned += 1
                    continue
                left = candidates[j]
                if (
                    left.index != right.index
                    and left.kind != right.kind
                    and (right.price > left.price) == (right.kind == "HIGH")
                ):
                    yield j

        def advance(paths: list[tuple[int, ...]], first_length: int) -> Iterator[None]:
            for length in range(first_length, max_points + 1):
                extended = []
                for path in reversed(paths):
                    for j in predecessors(path[0], length):
                        if (reason := take_root()) is not None:
                            record_stop(
                                reason,
                                "ORTHODOX",
                                tuple(candidates[i] for i in (j, *path)),
                                tip,
                            )
                            return
                        extension = (j, *path)
                        if length < max_points:
                            if next(predecessors(j, length + 1, count=False), None) is not None:
                                extended.append(extension)
                            else:
                                budget.root_dead_ends += 1
                        if not exact_anchor or _anchor_matches(bars[indices[j]], anchor):
                            offer(tuple(candidates[i] for i in extension), tip, tip_scales)
                        yield
                if not extended:
                    return
                if len(extended) > config.beam_width:
                    extended.sort(key=lambda p: (p[-1] - p[0], p))
                    defer(advance, extended[config.beam_width :], length + 1)
                paths = extended[: config.beam_width]

        paths = []
        initial = bisect_left(
            indices, backbone[max(0, len(backbone) - config.max_bridge_intervals)]
        )
        for i in range(initial, len(indices)):
            if candidates[i].kind == tip.kind:
                continue
            if distances and distances[i] >= max_points:
                budget.anchor_pruned += 1
                continue
            paths.append((i,))
        yield from advance(paths, 2)

    if advanced:
        zigzags = sorted(zigzags, key=lambda item: item.tip.scale if item.tip else 0)
        anchors = sorted(set(anchors))
    branches = deque(walk(zz, anchor) for zz in zigzags for anchor in anchors)
    if classical:
        # Identical coarse domains and developing endpoints can share one
        # orthodox walk. Distinct backbones never lend each other an edge.
        groups: dict[tuple, list[PivotPoint]] = {}
        for zz in zigzags:
            backbone = tuple(
                point.index
                for point in zz.confirmed
                if point.confirmed_at is not None and point.confirmed_at <= classical_as_of
            )
            if zz.tip is not None and backbone:
                key = (endpoint_identity(zz.tip), backbone)
                groups.setdefault(key, []).append(zz.tip)
        budget.orthodox_backbones_reused += sum(len(tips) - 1 for tips in groups.values()) * len(
            anchors
        )
        branches.extend(
            walk_orthodox(tips[0], backbone, anchor, tuple(tip.scale for tip in tips))
            for (_, backbone), tips in groups.items()
            for anchor in anchors
        )
    while branches or queued:
        if not branches:
            size, resume = queued.popleft()
            budget.root_paths_resumed += size
            branches.append(resume())
        branch = branches.popleft()
        state = next(branch, False)
        if retention_reached:
            break
        if state is False:
            if geometry_stopped or (not stratified and "EXPANSION_LIMIT" in budget.cutoffs):
                break
            continue
        if on_proof_frontier is not None and proof_loan and budget.expansions >= proof_checkpoint:
            available_loan = min(proof_loan, budget.limit - budget.expansions - proof_reserve)
            if available_loan > 0:
                on_proof_frontier(tuple(found.values()), budget, available_loan)
            proof_loan = 0
        if advanced:
            branches.append(branch)
        else:
            branches.appendleft(branch)
    budget.compound_outlines_deferred = tuple(
        deferred[group].model_copy(update={"outlines": count})
        for group, count in sorted(deferred_counts.items())
    )
    queued.clear()
    branches.clear()
    if reservoir is not None:
        budget.root_retention = reservoir.diagnostics(proof_reserve)
    return list(found.values()), budget


def _valid_edge(
    left: PivotPoint,
    right: PivotPoint,
    bars: Sequence[Bar],
    extrema: dict[tuple[int, int], tuple[float, float]],
    budget: SearchBudget,
    advanced: bool,
) -> bool:
    if left.kind == right.kind or right.index <= left.index:
        return False
    key = (left.index, right.index)
    measured = extrema.get(key)
    if measured is None:
        segment = bars[left.index + 1 : right.index + 1]
        if not segment:
            return False
        measured = (min(bar.low for bar in segment), max(bar.high for bar in segment))
        extrema[key] = measured
    elif advanced:
        budget.cache_hits += 1
    minimum, maximum = sorted((left.price, right.price))
    eps = max(maximum * 1e-10, 1e-10)
    return measured[0] >= minimum - eps and measured[1] <= maximum + eps


def _variants(
    template: PatternTemplate,
    points: Sequence[PivotPoint],
    bars: Sequence[Bar],
    direction: int,
    stage: str,
    tick_size: float,
    advanced: bool,
    *,
    classical: bool = False,
    facts: ClassicalPathFacts | None = None,
) -> tuple[str | None, ...]:
    if not advanced:
        return (None,)
    if template.name == "WXY" or (classical and template.name == "WXYXZ"):
        return compound_variants(template.name)
    if stage != "COMPLETE":
        return (None,)
    if template.name == "IMPULSE" and direction * (points[-1].price - points[-3].price) <= 0:
        return ("TRUNCATED_FIFTH",)
    if (
        classical
        and template.name == "ZIGZAG_ABC"
        and direction * (points[-1].price - points[1].price) <= 0
    ):
        return ("SHORT_C_ZIGZAG",)
    return (
        classify_variant(
            template.name, points, bars, direction, tick_size, classical=classical, facts=facts
        ),
    )


def candidate_rules(
    template: PatternTemplate,
    points: Sequence[PivotPoint],
    bars: Sequence[Bar],
    direction: int,
    stage: str,
    tick_size: float,
    advanced: bool,
    *,
    legacy_interval: bool = False,
    classical: bool = False,
    evidence_bars: Sequence[Bar] | None = None,
    parent_path: ParentPath = (),
    reject_fast: bool = False,
    compact_rejections: bool = False,
    price_extents: PrefixExtents | None = None,
    canonical_bar_id: Callable[[Bar], str] | None = None,
    excluded_variants: tuple[str, ...] = (),
    path_facts: ClassicalPathFacts | None = None,
    root_records: RootRuleRecords | None = None,
    on_fast_rejection: Callable[[], None] | None = None,
    gaps: tuple[datetime, ...] = (),
) -> Iterator[tuple[str | None, tuple[RuleResult, ...]]]:
    """Evaluate the same interpretation at a root or within a parent's interval."""
    if (
        classical
        and reject_fast
        and on_fast_rejection is not None
        and not parent_path
        and not excluded_variants
        and path_facts is not None
        and path_facts.matches(points, bars, direction, stage != "COMPLETE", price_extents)
        and classical_root_gate_rejects(template.name, path_facts, tick_size)
    ):
        # The gate supports only templates with exactly one root variant.
        # Count this same single rejection before classifying its subtype.
        on_fast_rejection()
        return
    if legacy_interval and template.name == "IMPULSE":
        variants = (None,)
    else:
        variants = _variants(
            template,
            points,
            bars,
            direction,
            stage,
            tick_size,
            advanced,
            classical=classical,
            facts=path_facts,
        )
    shared_outer_rules: tuple[RuleResult, ...] | None = None
    shared_outer = classical and template.name in COMBINATIONS
    shared_rejected = False
    for variant in variants:
        if variant in excluded_variants:
            continue
        if shared_rejected and on_fast_rejection is not None:
            on_fast_rejection()
            continue
        if shared_outer_rules is not None:
            yield variant, shared_outer_rules
            continue
        try:
            rules = check_pattern(
                template.name,
                points,
                bars,
                direction,
                developing=stage != "COMPLETE",
                variant=variant,
                tick_size=tick_size,
                classical=classical,
                evidence_bars=evidence_bars,
                diagonal_role=diagonal_role_at(parent_path) if classical else None,
                has_parent_slot=bool(parent_path),
                reject_fast=reject_fast,
                compact_rejections=compact_rejections,
                price_extents=price_extents,
                canonical_bar_id=canonical_bar_id,
                path_facts=path_facts,
                root_records=root_records,
                gaps=gaps,
            )
        except RejectedPath as rejection:
            if on_fast_rejection is not None:
                on_fast_rejection()
                shared_rejected = shared_outer
                continue
            rules = (rejection.rule,)
        if shared_outer:
            # Classical combination variants differ in child grammar, not in
            # their outer rules. Keep both separately witnessed interpretations.
            shared_outer_rules = rules
        yield variant, rules
