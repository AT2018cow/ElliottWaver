"""Hierarchical interval certification for the opt-in advanced engine profile."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable, MutableMapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
from itertools import combinations, pairwise
from operator import attrgetter

from elliottwaver.compound_grammar import compound_triangle_profiles
from elliottwaver.engine.component_bounds import (
    CAPACITY_REASON,
    REQUIRED_LAYER_REASON,
    component_floor,
    compound_triangle_spans,
    terminal_diagonal_spans,
    two_layer_spans,
)
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.engine.extensions import extension_brackets
from elliottwaver.engine.matcher import (
    Candidate,
    SearchBudget,
    candidate_rules,
    first_leg_direction,
)
from elliottwaver.engine.rules import (
    COMPOUND_PROOF,
    RUNNING_FLAT_PROOF,
    SHORT_C_PROOF,
    SHORT_FIFTH_PROOF,
)
from elliottwaver.engine.search_facts import (
    PriceExtent,
    directional_paths,
    has_short_directional_partition,
    structure_point_id,
)
from elliottwaver.engine.templates import (
    CLASSICAL_TEMPLATES,
    COMBINATIONS,
    ParentPath,
    ParentSlot,
    allowed_child_templates_advanced,
    allowed_child_templates_classical,
    compound_profiles,
    diagonal_min_intervals,
    diagonal_profiles,
    diagonal_role_at,
    grammar_path,
    interval_grammar,
    running_flat_placement,
    triangle_placement,
)
from elliottwaver.engine.zigzag import ZigZagResult, is_confirmed
from elliottwaver.schemas.market import WICK_UNVERIFIED, Bar
from elliottwaver.schemas.wave import (
    DiagonalRole,
    DiagonalSubdivision,
    ExpandingActionClue,
    FlatEndpointEvidence,
    NestedTriangleEvidence,
    Pattern,
    PivotPoint,
    RelativeDegree,
    RuleResult,
    StructureLeg,
    StructureNode,
    StructurePoint,
    StructureStatus,
    TriangleCourseEvidence,
    WaveStructure,
    compound_endpoint_evidence,
    orthodox_excursion_witness,
    relative_wave_function,
    structural_mode,
)
from elliottwaver.util import digest

_BY_NAME = {template.name: template for template in CLASSICAL_TEMPLATES}
_INDEX = attrgetter("index")
_THREE_LEG_PROOFS = {SHORT_C_PROOF, RUNNING_FLAT_PROOF}
_RUNNING_FLAT_PARENT = "RUNNING_FLAT_PARENT_POSITION"
# The shortest witnessed correction with its own children is a 3+3+5
# flat. The shortest eligible final motive is an impulse of five swings.
_RUNNING_FLAT_MIN_INTERVALS = (11, 11, 5)
INTERVAL_MEMO_ID = "interval-grammar-memo-v1"
LEG_EVIDENCE_ID = "leg-function-required-proof-v1"
OUTLINE_LEG_ID = "outline-leg-direction-v1"
FLAT_ENDPOINT_EVIDENCE_ID = "flat-endpoint-evidence-v1"
NESTED_TRIANGLE_EVIDENCE_ID = "nested-triangle-alternatives-v1"
TRIANGLE_NESTING_LEGS = (3, 4, 5)
COMPOUND_ENDPOINT_EVIDENCE_ID = "compound-endpoint-notes-v1"
_NESTED_LIMIT = "NESTED_TRIANGLE_ALTERNATIVE_LIMIT"
EXPANDING_ACTION_UNPROVED = "EXPANDING_ACTION_COMPONENT_UNPROVED"


@dataclass(frozen=True)
class IntervalMatch:
    status: StructureStatus
    template: Pattern | None = None
    points: tuple[PivotPoint, ...] = ()
    rules: tuple[RuleResult, ...] = ()
    scale: float | None = None
    reason_code: str | None = None
    failed_rule_ids: tuple[str, ...] = ()
    variant: str | None = None
    structure: WaveStructure | None = None
    expanding_action_clue: ExpandingActionClue | None = None
    direction: int | None = None

    @property
    def verified_layers(self) -> int:
        if self.status != "VERIFIED":
            return 0
        return 1 + (self.structure.verified_depth if self.structure else 0)

    @property
    def search_limited(self) -> bool:
        return (
            self.status == "SEARCH_LIMITED"
            or self.reason_code == "BUDGET_EXHAUSTED"
            or (self.structure is not None and self.structure.status == "SEARCH_LIMITED")
        )

    @property
    def requires_exact_path(self) -> bool:
        return (
            self.structure is not None
            or self.expanding_action_clue is not None
            or any(rule.explanation_node_id for rule in self.rules)
        )

    @property
    def alternatives_limited(self) -> bool:
        return self.structure is not None and any(
            reason.endswith(_NESTED_LIMIT)
            for node in self.structure.all_proof_nodes()
            for reason in node.reasons
        )

    def candidate(self) -> Candidate:
        assert self.template is not None
        return Candidate(
            _BY_NAME[self.template],
            self.points,
            self.points[-1],
            self.direction
            if self.direction is not None
            else 1
            if self.points[-1].price > self.points[0].price
            else -1,
            "COMPLETE",
            self.rules,
            (self.scale,) if self.scale is not None else (),
            self.variant,
        )


_DEVELOPING_LEG = IntervalMatch("PENDING", reason_code="DEVELOPING_LEG")
_OPTIONAL_DEPTH_DISABLED = IntervalMatch("PENDING", reason_code="OPTIONAL_DEPTH_DISABLED")


@dataclass(frozen=True, slots=True)
class AssembledStructure:
    """Validated nodes awaiting an outer report contract, not an unrun proof."""

    nodes: tuple[StructureNode, ...]
    depth: int
    classical: bool

    @property
    def status(self) -> StructureStatus:
        return self.nodes[0].status

    def materialize(self) -> WaveStructure:
        nodes = self.nodes
        if self.classical:
            # Direction is observable even when the subwave search is disabled
            # or the outline lacks enough evidence to start it. Add display
            # rows on materialization without requesting any additional proof.
            nodes = tuple(_with_outline_legs(node) for node in nodes)
        root = self.nodes[0]
        return WaveStructure(
            version="classical_structure_v1" if self.classical else "hierarchical_v1",
            root_id=root.node_id,
            status=root.status,
            requested_depth=self.depth,
            verified_depth=root.verified_depth,
            nodes=nodes,
            reasons=root.reasons,
            depth_contract="linked-legs-v1" if self.classical else None,
        )


def _with_outline_legs(node: StructureNode) -> StructureNode:
    if (
        node.child_links
        or len(node.points) < 2
        or node.status == "REJECTED"
        or (WICK_UNVERIFIED in node.reasons)
    ):
        return node
    labels = _BY_NAME[node.pattern_type].labels
    reason = next(iter(node.reasons), "DEPTH_DISABLED")
    links = tuple(
        StructureLeg(
            wave_label=labels[index],
            left_id=left.point_id,
            right_id=right.point_id,
            status="PENDING",
            reason_code=reason,
            leg_number=index,
            wave_function=relative_wave_function(
                node.direction, left.pivot.price, right.pivot.price
            ),
        )
        for index, (left, right) in enumerate(pairwise(node.points), start=1)
    )
    return node.model_copy(update={"child_links": links})


ProofTree = AssembledStructure | WaveStructure


class BoundedIntervalCache(OrderedDict):
    """Bound retained proof material, including nested witnesses."""

    def __init__(self, maximum_weight: int):
        super().__init__()
        self.maximum_weight = maximum_weight
        self.current_weight = 0
        self._weights = {}

    @staticmethod
    def _weight(match: IntervalMatch) -> int:
        nodes = match.structure.all_proof_nodes() if match.structure else ()
        return (
            1
            + len(match.points)
            + len(match.rules)
            + sum(
                1
                + len(node.points)
                + len(node.rules)
                + len(node.child_links)
                + sum(1 + len(row.bar_ids) for row in node.compound_endpoints)
                + sum(len(bracket.witnesses) for bracket in node.extension_brackets)
                for node in nodes
            )
        )

    def __getitem__(self, key):
        value = super().__getitem__(key)
        self.move_to_end(key)
        return value

    def __setitem__(self, key, value: IntervalMatch):
        weight = self._weight(value)
        if key in self:
            super().__delitem__(key)
            self.current_weight -= self._weights.pop(key)
        if weight > self.maximum_weight:
            return
        while self.current_weight + weight > self.maximum_weight:
            stale, _ = self.popitem(last=False)
            self.current_weight -= self._weights.pop(stale)
        super().__setitem__(key, value)
        self._weights[key] = weight
        self.current_weight += weight


def _pending_excursions(rules: Sequence[RuleResult]) -> set[str]:
    return {
        rule.rule_id
        for rule in rules
        if rule.status == "PENDING" and rule.rule_id.startswith("SEGMENT_EXTREMA_")
    }


def needs_early_running_flat_proof(candidate: Candidate) -> bool:
    """Schedule a full-range C05 outline before speculative optional trees."""
    return (
        candidate.variant == "RUNNING_FLAT"
        and not candidate.developing
        and all(
            last.index - first.index >= minimum
            for (first, last), minimum in zip(
                pairwise(candidate.points), _RUNNING_FLAT_MIN_INTERVALS, strict=True
            )
        )
        and not _pending_excursions(candidate.rules)
    )


def _mandatory_rules(rules: Sequence[RuleResult]) -> dict[int, list[str]]:
    by_leg: dict[int, list[str]] = {}
    for rule_id in sorted(_pending_excursions(rules)):
        by_leg.setdefault(int(rule_id.rsplit("_", 1)[-1]) - 1, []).append(rule_id)
    if any(rule.rule_id == SHORT_FIFTH_PROOF and rule.status == "PENDING" for rule in rules):
        by_leg.setdefault(4, []).append(SHORT_FIFTH_PROOF)
    return by_leg


def _rule_pending(rules: Sequence[RuleResult], rule_id: str) -> bool:
    return any(rule.rule_id == rule_id and rule.status == "PENDING" for rule in rules)


def _alternates(points: Sequence[PivotPoint], direction: int) -> bool:
    for index, (left, right) in enumerate(pairwise(points), 1):
        if left.kind == right.kind:
            return False
        expected_up = (index % 2 == 1) == (direction > 0)
        if expected_up != (right.price > left.price):
            return False
    return True


def _running_envelope_path(
    left: PivotPoint,
    inner: Sequence[PivotPoint],
    right: PivotPoint,
    direction: int,
    extent: PriceExtent | None,
) -> tuple[PivotPoint, PivotPoint] | None:
    """Try the visible full-range outline before speculative internal endpoints."""
    if extent is None:
        return None
    a_index, b_index = (
        (extent.high_index, extent.low_index)
        if direction > 0
        else (extent.low_index, extent.high_index)
    )
    if any(
        end - start < minimum
        for (start, end), minimum in zip(
            pairwise((left.index, a_index, b_index, right.index)),
            _RUNNING_FLAT_MIN_INTERVALS,
            strict=True,
        )
    ):
        return None
    first = next((p for p in inner if p.index == a_index and p.kind == right.kind), None)
    second = next((p for p in inner if p.index == b_index and p.kind == left.kind), None)
    if (
        first is not None
        and second is not None
        and direction * (second.price - left.price) < 0
        and direction * (right.price - first.price) <= 0
    ):
        return first, second
    return None


def nested_triangle_spans(leg_number: int) -> tuple[int, ...]:
    """Necessary capacities for four single zigzags and one inner triangle."""
    if leg_number not in TRIANGLE_NESTING_LEGS:
        raise ValueError("a contracting triangle can nest only in C, D or E")
    return tuple(
        component_floor("TRIANGLE" if index == leg_number else "ZIGZAG_ABC")
        for index in range(1, 6)
    )


def match_interval(
    left: PivotPoint,
    right: PivotPoint,
    allowed: tuple[Pattern, ...],
    bars: Sequence[Bar],
    pivots_by_scale: Sequence[ZigZagResult],
    *,
    as_of: datetime,
    depth: int,
    budget: SearchBudget,
    tick_size: float = 0.01,
    coordinate_id: str = "interval",
    timeframe: str = "1d",
    raw_bars: Sequence[Bar] | None = None,
    interval_cache: MutableMapping[tuple, IntervalMatch] | None = None,
    classical: bool = False,
    gaps: tuple[datetime, ...] = (),
    parent_path: ParentPath = (),
    required_layers: int = 0,
    nested_triangle_leg: int | None = None,
    compound_triangle_role: tuple[str, int] | None = None,
    terminal_diagonal: bool = False,
    expanding_action_hint: bool = False,
) -> IntervalMatch:
    """Prefer all requested layers, and enforce explicitly required layers."""
    if required_layers < 0 or required_layers > depth:
        raise ValueError("mandatory proof layers must be within the searched depth")
    if nested_triangle_leg is not None and (not classical or allowed != ("TRIANGLE",)):
        raise ValueError("a nested-triangle query must target the classical triangle template")
    if compound_triangle_role is not None and (
        not classical or len(allowed) != 1 or allowed[0] not in COMBINATIONS
    ):
        raise ValueError("a compound triangle query must target one classical compound template")
    if terminal_diagonal and (
        not classical
        or len(allowed) != 1
        or allowed[0] not in COMBINATIONS | {"ZIGZAG_ABC", "FLAT"}
        or compound_triangle_role is not None
    ):
        raise ValueError("a terminal-diagonal query needs one compatible corrective template")
    if expanding_action_hint and not (
        classical
        and (
            (allowed == ("WXY",) and compound_triangle_role == ("DOUBLE_THREE", 3))
            or (
                allowed == ("TRIANGLE",)
                and parent_path
                and parent_path[-1] == ParentSlot("WXY", 3, "DOUBLE_THREE")
                and nested_triangle_leg is None
            )
        )
    ):
        raise ValueError("an expanding clue needs the exact horizontal final action role")
    if depth <= 0:
        return IntervalMatch("PENDING", reason_code="DEPTH_DISABLED")
    if not 0 <= left.index < right.index < len(bars):
        return IntervalMatch("UNRESOLVED", reason_code="EMPTY_INTERVAL")

    witnesses = None
    price_extents = None
    bar_id = budget.bar_id
    bar_position = budget.bar_position
    if classical:
        evidence = raw_bars if raw_bars is not None else bars
        bars = tuple(bars)
        raw_bars = tuple(evidence)
        witnesses = budget.prefix_witnesses(bars, raw_bars, coordinate_id, as_of, gaps)
        price_extents = budget.price_extents(bars, raw_bars)

    def observable(point: PivotPoint) -> bool:
        if witnesses is not None:
            return witnesses.observable(point, bar_id, bar_position)
        bar = bars[point.index]
        return (
            is_confirmed(point, as_of)
            and point.confirmed_at >= bar.usable_at
            and point.extreme_bar_id == bar_id(bar)
            and point.price == getattr(bar, point.kind.lower())
        )

    next_gap = bisect_left(gaps, bars[left.index].start_at)
    if classical and next_gap < len(gaps) and gaps[next_gap] < bars[right.index].end_at:
        return IntervalMatch("PENDING", reason_code="INCOMPLETE_DATA")
    if price_extents is not None and price_extents.first_unverified(0, len(bars) - 1) is not None:
        through = right.index
        for point in (left, right):
            if point.confirmed_bar_id is not None and is_confirmed(point, as_of):
                confirmation = bar_position(bars, point.confirmed_bar_id)
                if confirmation is not None:
                    through = max(through, confirmation)
        if price_extents.first_unverified(0, through) is not None:
            return IntervalMatch("PENDING", reason_code=WICK_UNVERIFIED)
    if not all(observable(point) for point in (left, right)):
        return IntervalMatch("PENDING", reason_code="UNCONFIRMED_BOUNDARY")
    extent = price_extents.range(left.index, right.index) if price_extents else None
    if (
        extent.available_at > as_of
        if extent is not None
        else any(bar.usable_at > as_of for bar in bars[left.index : right.index + 1])
    ):
        return IntervalMatch("PENDING", reason_code="UNAVAILABLE_BAR_IN_INTERVAL")
    if not allowed:
        return IntervalMatch("UNRESOLVED", reason_code="NO_ALLOWED_TEMPLATE")
    direction = first_leg_direction(left) if classical else 1 if right.price > left.price else -1
    tried: set[Pattern] = set()
    failed: set[str] = set()
    best_partial: IntervalMatch | None = None

    def partial_result(match: IntervalMatch, *, limited: bool = False) -> IntervalMatch:
        # Keep the observed outline and child work, but a mandatory proof
        # request must never escape as VERIFIED with fewer layers.
        if match.verified_layers < required_layers:
            stopped = limited or match.search_limited
            return replace(
                match,
                status="SEARCH_LIMITED" if stopped else "PENDING",
                reason_code="BUDGET_EXHAUSTED" if stopped else REQUIRED_LAYER_REASON,
            )
        return replace(match, reason_code="BUDGET_EXHAUSTED") if limited else match

    compound_pending = False
    compound_limited = False
    short_fifth_pending = False
    excursion_pending = False
    diagonal_pending: str | None = None
    short_c_pending = False
    running_flat_pending = False
    triangle_pending = False
    possible_diagonal_role = diagonal_role_at(parent_path) if classical else None
    mandatory = classical and required_layers >= 2
    spans = {
        name: two_layer_spans(name, possible_diagonal_role if name == "DIAGONAL" else None)
        for name in allowed
        if classical
        and (
            mandatory
            or name in COMBINATIONS
            or name == "TRIANGLE"
            or (name == "DIAGONAL" and possible_diagonal_role is not None)
        )
    }
    if nested_triangle_leg is not None:
        spans["TRIANGLE"] = nested_triangle_spans(nested_triangle_leg)
    if compound_triangle_role is not None:
        scoped_spans = compound_triangle_spans(allowed[0], *compound_triangle_role)
        if not scoped_spans:
            return IntervalMatch(
                "REJECTED",
                reason_code="TRIANGLE_PARENT_POSITION",
                failed_rule_ids=("TRIANGLE_PARENT_POSITION",),
            )
        spans[allowed[0]] = scoped_spans
    if terminal_diagonal:
        pattern = allowed[0]
        ending_path = (*parent_path, ParentSlot(pattern, 3))
        if pattern in COMBINATIONS:
            ending_path = (
                *parent_path,
                ParentSlot(pattern, _BY_NAME[pattern].complete_points - 1),
                ParentSlot("ZIGZAG_ABC", 3),
            )
        if diagonal_role_at(ending_path) != "ENDING":
            return IntervalMatch(
                "REJECTED",
                reason_code="DIAGONAL_PARENT_ROLE",
                failed_rule_ids=("DIAGONAL_PARENT_ROLE",),
            )
        spans[pattern] = terminal_diagonal_spans(pattern)
    evidence_capacity = budget.component_capacity(pivots_by_scale, as_of) if spans else None
    transitions = (
        evidence_capacity.transitions(left.index, right.index)
        if evidence_capacity is not None
        else None
    )
    min_transitions = {name: sum(row) for name, row in spans.items()}
    if nested_triangle_leg is not None and transitions < min_transitions["TRIANGLE"]:
        return IntervalMatch("PENDING", reason_code="NESTED_TRIANGLE_CAPACITY_UNVERIFIED")
    if compound_triangle_role is not None and transitions < min_transitions[allowed[0]]:
        return IntervalMatch("PENDING", reason_code=CAPACITY_REASON)
    if terminal_diagonal and transitions < min_transitions[allowed[0]]:
        return IntervalMatch("PENDING", reason_code="DIAGONAL_SUBDIVISION_UNVERIFIED")
    if mandatory and all(transitions < floor for floor in min_transitions.values()):
        budget.mandatory_capacity_stops += 1
        return IntervalMatch("PENDING", reason_code=REQUIRED_LAYER_REASON)
    mandatory_waiting = False
    capacity_paths: set[Pattern] = set()
    capacity_templates: set[Pattern] = set()
    evaluated = set()
    scales = sorted(
        (zz for zz in pivots_by_scale if zz.confirmed),
        key=lambda zz: zz.confirmed[0].scale,
        reverse=depth > 1,
    )
    finest_scale = min((zz.confirmed[0].scale for zz in scales), default=float("inf"))
    pools = list(scales)
    if classical and len(scales) > 1:
        combined = budget.merged_pivots(scales, as_of)
        if all(combined != zz.confirmed for zz in scales):
            pools.append(ZigZagResult(combined, None))
    if classical and allowed == ("DIAGONAL",) and possible_diagonal_role is not None:
        all_threes = two_layer_spans("DIAGONAL", "ENDING")
        if transitions == sum(all_threes):
            combined = budget.merged_pivots(scales, as_of)
            interior = [p for p in combined if left.index < p.index < right.index and observable(p)]
            preferred = next(
                directional_paths(
                    left,
                    interior,
                    right,
                    4,
                    direction,
                    min_spans=all_threes,
                    span_positions=evidence_capacity.positions,
                ),
                None,
            )
            if preferred is not None:
                pools.insert(0, ZigZagResult(preferred, None))
    for zigzag in pools:
        if classical:
            start = bisect_right(zigzag.confirmed, left.index, key=_INDEX)
            end = bisect_left(zigzag.confirmed, right.index, key=_INDEX)
            inner = [point for point in zigzag.confirmed[start:end] if observable(point)]
        else:
            inner = sorted(
                (
                    point
                    for point in zigzag.confirmed
                    if left.index < point.index < right.index and observable(point)
                ),
                key=_INDEX,
            )
        ordered = [(name, None) for name in allowed]
        if classical and "FLAT" in allowed and running_flat_placement(parent_path) is not False:
            if running_path := _running_envelope_path(left, inner, right, direction, extent):
                ordered.insert(0, ("FLAT", running_path))
        if classical and allowed == ("DIAGONAL",) and possible_diagonal_role is not None:
            all_threes = two_layer_spans("DIAGONAL", "ENDING")
            if transitions == sum(all_threes):
                # With exactly the compulsory number of observed bars there
                # is only one all-zigzag partition. The geometry and the real
                # legs still have to prove it, for either legal parent role.
                preferred = next(
                    directional_paths(
                        left,
                        inner,
                        right,
                        4,
                        direction,
                        min_spans=all_threes,
                        span_positions=evidence_capacity.positions,
                    ),
                    None,
                )
                if preferred is not None:
                    ordered.insert(0, ("DIAGONAL", preferred))
        for name, preferred in ordered:
            minimum_span = spans.get(name)
            if mandatory and minimum_span and transitions < min_transitions[name]:
                mandatory_waiting = True
                continue
            if (
                name == "TRIANGLE"
                and transitions is not None
                and transitions < component_floor("TRIANGLE")
            ):
                triangle_pending = True
                continue
            if (
                classical
                and name in COMBINATIONS
                and transitions is not None
                and transitions < component_floor(name)
            ):
                compound_pending = True
                continue
            if (
                classical
                and name == "DIAGONAL"
                and possible_diagonal_role
                and right.index - left.index < diagonal_min_intervals(possible_diagonal_role)
            ):
                diagonal_pending = "DIAGONAL_SUBDIVISION_UNVERIFIED"
                continue
            template = _BY_NAME.get(name)
            if template is None:
                continue
            needed = template.complete_points - 2
            if len(inner) < needed:
                continue
            if preferred is not None:
                if minimum_span and any(
                    evidence_capacity.transitions(a.index, b.index) < minimum
                    for (a, b), minimum in zip(
                        pairwise((left, *preferred, right)), minimum_span, strict=True
                    )
                ):
                    mandatory_waiting |= mandatory
                    continue
                paths = (preferred,)
            elif minimum_span is not None:
                capacity_templates.add(name)
                paths = directional_paths(
                    left,
                    inner,
                    right,
                    needed,
                    direction,
                    min_spans=minimum_span,
                    span_positions=evidence_capacity.positions,
                )
            elif classical:
                paths = directional_paths(left, inner, right, needed, direction)
            else:
                paths = combinations(inner, needed)
            for chosen in paths:
                if name in capacity_templates:
                    capacity_paths.add(name)
                points = (left, *chosen, right)
                if classical:
                    # Keep genuinely different confirmation witnesses. Repeated
                    # exposure of the same path on multiple scales is not a new test.
                    key = name, tuple(point.pivot_id for point in chosen)
                    if key in evaluated:
                        continue
                    evaluated.add(key)
                if not budget.take():
                    budget.cutoffs.add("STRUCTURE_LIMIT")
                    if best_partial:
                        return partial_result(best_partial, limited=True)
                    return IntervalMatch(
                        "SEARCH_LIMITED",
                        template=name,
                        scale=zigzag.tip.scale if zigzag.tip is not None else None,
                        reason_code="BUDGET_EXHAUSTED",
                    )
                if not classical and not _alternates(points, direction):
                    continue
                tried.add(name)
                rows = (
                    budget.interval_rules(
                        template,
                        points,
                        bars,
                        raw_bars,
                        direction,
                        tick_size,
                        parent_path,
                        price_extents,
                    )
                    if classical
                    else candidate_rules(
                        template,
                        points,
                        bars,
                        direction,
                        "COMPLETE",
                        tick_size,
                        True,
                        legacy_interval=True,
                        evidence_bars=raw_bars,
                        parent_path=parent_path,
                    )
                )
                for variant, rules in rows:
                    if nested_triangle_leg is not None and variant != "CONTRACTING_TRIANGLE":
                        continue
                    if compound_triangle_role is not None and variant != compound_triangle_role[0]:
                        continue
                    if expanding_action_hint and name == "TRIANGLE":
                        # This path never certifies the Y action. Use genuine
                        # geometry and wick checks, not parent permission from
                        # a different X or B interpretation of the same bars.
                        if variant == "EXPANDING_TRIANGLE" and all(
                            r.status == "PASS" for r in rules
                        ):
                            return IntervalMatch(
                                "PENDING",
                                template=name,
                                points=points,
                                variant=variant,
                                rules=rules,
                                reason_code=EXPANDING_ACTION_UNPROVED,
                                expanding_action_clue=ExpandingActionClue(
                                    points=tuple(
                                        witnesses.record(p, bar_id, bar_position) for p in points
                                    )
                                ),
                                direction=direction,
                            )
                        continue
                    failures = {rule.rule_id for rule in rules if rule.status == "FAIL"}
                    if (
                        classical
                        and variant == "RUNNING_FLAT"
                        and running_flat_placement(parent_path) is False
                    ):
                        failures.add(_RUNNING_FLAT_PARENT)
                    if (
                        classical
                        and name == "TRIANGLE"
                        and triangle_placement(parent_path, variant) is False
                    ):
                        failures.add("TRIANGLE_PARENT_POSITION")
                    if (
                        classical
                        and name in COMBINATIONS
                        and parent_path
                        and parent_path[-1].pattern == "TRIANGLE"
                    ):
                        if variant not in {"DOUBLE_ZIGZAG", "TRIPLE_ZIGZAG"}:
                            failures.add("TRIANGLE_COMPLEX_LEG")
                    if failures:
                        failed.update(failures)
                        continue
                    match = IntervalMatch(
                        "VERIFIED",
                        template=name,
                        points=points,
                        rules=rules,
                        scale=chosen[0].scale,
                        variant=variant,
                        direction=direction,
                    )
                    diagonal = classical and name == "DIAGONAL"
                    compound = name in COMBINATIONS
                    triangle = classical and name == "TRIANGLE"
                    if diagonal and not parent_path:
                        diagonal_pending = "DIAGONAL_PARENT_UNVERIFIED"
                        if allowed == ("DIAGONAL",):
                            return IntervalMatch("PENDING", reason_code=diagonal_pending)
                        continue
                    if triangle and triangle_placement(parent_path, variant) is None:
                        triangle_pending = True
                        continue
                    short_fifth = variant == "TRUNCATED_FIFTH" or any(
                        rule.rule_id == SHORT_FIFTH_PROOF for rule in rules
                    )
                    pending_excursions = _pending_excursions(rules)
                    three_leg_proof = next(
                        (
                            rule.rule_id
                            for rule in rules
                            if rule.status == "PENDING" and rule.rule_id in _THREE_LEG_PROOFS
                        ),
                        None,
                    )
                    if three_leg_proof == RUNNING_FLAT_PROOF and any(
                        last.index - first.index < minimum
                        for (first, last), minimum in zip(
                            pairwise(points), _RUNNING_FLAT_MIN_INTERVALS, strict=True
                        )
                    ):
                        running_flat_pending = True
                        continue
                    child_depth = max(
                        depth - 1,
                        int(
                            diagonal
                            or triangle
                            or compound
                            or terminal_diagonal
                            or short_fifth
                            or three_leg_proof is not None
                            or bool(pending_excursions)
                        ),
                    )
                    if child_depth == 0:
                        return match
                    if (
                        not classical
                        and name == "WXY"
                        and finest_scale >= min(p.scale for p in points)
                    ):
                        compound_pending = True
                        continue
                    proof = build_structure(
                        match.candidate(),
                        bars,
                        scales,
                        as_of=as_of,
                        coordinate_id=coordinate_id,
                        depth=child_depth,
                        budget=budget,
                        timeframe=timeframe,
                        variant=variant,
                        raw_bars=raw_bars,
                        tick_size=tick_size,
                        interval_cache=interval_cache,
                        classical=classical,
                        gaps=gaps,
                        parent_path=parent_path,
                        nested_triangle_leg=nested_triangle_leg,
                        compound_triangle_role=compound_triangle_role,
                        terminal_diagonal=terminal_diagonal,
                        expanding_action_hint=expanding_action_hint,
                    )
                    if expanding_action_hint:
                        if proof.expanding_action_clue() is not None:
                            return replace(
                                match,
                                status="PENDING",
                                structure=proof,
                                rules=proof.nodes[0].rules,
                                reason_code=EXPANDING_ACTION_UNPROVED,
                            )
                        compound_limited |= proof.status == "SEARCH_LIMITED"
                        compound_pending = True
                        continue
                    if terminal_diagonal and proof.status != "VERIFIED":
                        if proof.status == "SEARCH_LIMITED":
                            return IntervalMatch("SEARCH_LIMITED", reason_code="BUDGET_EXHAUSTED")
                        diagonal_pending = "DIAGONAL_SUBDIVISION_UNVERIFIED"
                        continue
                    if short_fifth and not any(
                        leg.wave_label == "5" and leg.status == "VERIFIED"
                        for leg in proof.nodes[0].child_links
                    ):
                        if proof.status == "SEARCH_LIMITED":
                            return IntervalMatch("SEARCH_LIMITED", reason_code="BUDGET_EXHAUSTED")
                        short_fifth_pending = True
                        continue
                    if compound and proof.verified_depth < 1:
                        compound_limited |= proof.status == "SEARCH_LIMITED"
                        compound_pending = True
                        continue
                    root_rules = proof.nodes[0].rules
                    if three_leg_proof and _rule_pending(root_rules, three_leg_proof):
                        if proof.status == "SEARCH_LIMITED":
                            return IntervalMatch("SEARCH_LIMITED", reason_code="BUDGET_EXHAUSTED")
                        if three_leg_proof == RUNNING_FLAT_PROOF and proof.status == "REJECTED":
                            failed.add(RUNNING_FLAT_PROOF)
                        else:
                            short_c_pending |= three_leg_proof == SHORT_C_PROOF
                            running_flat_pending |= three_leg_proof == RUNNING_FLAT_PROOF
                        continue
                    if (
                        classical
                        and short_fifth
                        and any(
                            rule.rule_id == SHORT_FIFTH_PROOF and rule.status != "PASS"
                            for rule in root_rules
                        )
                    ):
                        short_fifth_pending = True
                        continue
                    if pending_excursions and _pending_excursions(root_rules):
                        if proof.status == "SEARCH_LIMITED":
                            return IntervalMatch("SEARCH_LIMITED", reason_code="BUDGET_EXHAUSTED")
                        excursion_pending = True
                        continue
                    if classical and proof.status == "REJECTED":
                        failed.update(
                            rule_id
                            for link in proof.nodes[0].child_links
                            for rule_id in link.failed_rule_ids
                        )
                        continue
                    if diagonal and proof.nodes[0].diagonal_subdivision is None:
                        if proof.status == "SEARCH_LIMITED":
                            return IntervalMatch("SEARCH_LIMITED", reason_code="BUDGET_EXHAUSTED")
                        diagonal_pending = "DIAGONAL_SUBDIVISION_UNVERIFIED"
                        continue
                    if triangle and proof.status != "VERIFIED":
                        if proof.status == "SEARCH_LIMITED":
                            return IntervalMatch("SEARCH_LIMITED", reason_code="BUDGET_EXHAUSTED")
                        triangle_pending = True
                        continue
                    match = replace(match, structure=proof, rules=root_rules)
                    if match.verified_layers >= depth:
                        return match
                    if best_partial is None or _match_strength(match) > _match_strength(
                        best_partial
                    ):
                        best_partial = match
    unpartitioned = capacity_templates - capacity_paths
    compound_pending |= bool(unpartitioned & COMBINATIONS)
    triangle_pending |= "TRIANGLE" in unpartitioned
    if best_partial is not None:
        return partial_result(best_partial, limited=compound_limited)
    if compound_limited:
        return IntervalMatch("SEARCH_LIMITED", reason_code="BUDGET_EXHAUSTED")
    if compound_pending:
        return IntervalMatch("PENDING", reason_code="WXY_SUBDIVISION_UNVERIFIED")
    if short_fifth_pending:
        return IntervalMatch("PENDING", reason_code="TRUNCATED_FIFTH_UNVERIFIED")
    if excursion_pending:
        return IntervalMatch("PENDING", reason_code="ORTHODOX_ENDPOINT_UNEXPLAINED")
    if diagonal_pending:
        return IntervalMatch("PENDING", reason_code=diagonal_pending)
    if short_c_pending:
        return IntervalMatch("PENDING", reason_code="ZIGZAG_SHORT_C_UNVERIFIED")
    if running_flat_pending:
        return IntervalMatch("PENDING", reason_code="RUNNING_FLAT_SUBDIVISION_UNVERIFIED")
    if triangle_pending:
        return IntervalMatch("PENDING", reason_code="TRIANGLE_PLACEMENT_OR_SUBDIVISION_UNVERIFIED")
    if mandatory and (mandatory_waiting or unpartitioned):
        return IntervalMatch("PENDING", reason_code=REQUIRED_LAYER_REASON)
    if not tried:
        return IntervalMatch("PENDING", reason_code="INSUFFICIENT_FINER_PIVOTS")
    if tried != set(allowed):
        return IntervalMatch("UNRESOLVED", reason_code="INCOMPLETE_TEMPLATE_COVERAGE")
    if evidence_capacity is not None:
        merged = budget.merged_pivots(scales, as_of)
        first = bisect_right(merged, left.index, key=_INDEX)
        last = bisect_left(merged, right.index, key=_INDEX)
        known = tuple(point for point in merged[first:last] if observable(point))
        for name, minimum_span in spans.items():
            if name == "DIAGONAL" and parent_path and possible_diagonal_role is None:
                continue
            if name == "TRIANGLE" and all(
                triangle_placement(parent_path, variant) is False
                for variant in ("CONTRACTING_TRIANGLE", "BARRIER_TRIANGLE", "EXPANDING_TRIANGLE")
            ):
                continue
            if has_short_directional_partition(
                left,
                known,
                right,
                direction,
                min_spans=minimum_span,
                span_positions=evidence_capacity.positions,
            ):
                return IntervalMatch("PENDING", reason_code=REQUIRED_LAYER_REASON)
    return IntervalMatch(
        "REJECTED",
        reason_code="ALL_ALLOWED_STRUCTURES_FAILED",
        failed_rule_ids=tuple(sorted(failed)),
    )


def _match_strength(match: IntervalMatch) -> tuple[int, bool]:
    return match.verified_layers, match.structure is None or match.structure.status != "REJECTED"


def _point(
    point: PivotPoint,
    bars: Sequence[Bar],
    coordinate_id: str,
    budget: SearchBudget,
) -> StructurePoint:
    bar_id = (
        budget.bar_id(bars[point.index]) if 0 <= point.index < len(bars) else point.extreme_bar_id
    )
    return StructurePoint(
        point_id=structure_point_id(point),
        pivot=point,
        bar_id=bar_id,
        price_coordinate_id=coordinate_id,
    )


def _node_id(candidate: Candidate, coordinate_id: str, variant: str | None) -> str:
    return digest(
        [
            "hierarchical-node",
            candidate.template.name,
            candidate.stage,
            candidate.direction,
            variant,
            [
                (point.extreme_bar_id, point.kind, point.price, point.index)
                for point in candidate.points
            ],
            coordinate_id,
        ]
    )[:24]


def structure_variant(structure: WaveStructure, pattern: str) -> str | None:
    if pattern != "WXY" or not structure.nodes or structure.verified_depth < 1:
        return None
    root = structure.nodes[0]
    if root.variant in {"DOUBLE_ZIGZAG", "DOUBLE_THREE"}:
        return root.variant
    nodes = {node.node_id: node for node in structure.nodes}
    children = {link.wave_label: nodes.get(link.child_node_id) for link in root.child_links}
    w, y = children.get("W"), children.get("Y")
    if w is None or y is None:
        return None
    if w.pattern_type == y.pattern_type == "ZIGZAG_ABC":
        return "DOUBLE_ZIGZAG"
    return "DOUBLE_THREE"


def _profiles(
    candidate: Candidate,
    variant: str | None,
    *,
    classical: bool = False,
    diagonal_role: DiagonalRole | None = None,
) -> tuple[tuple[tuple[Pattern, ...], ...], ...]:
    pattern = candidate.template.name
    contracting = (
        not classical
        and pattern == "TRIANGLE"
        and any(
            rule.rule_id == "TRIANGLE_SHAPE"
            and rule.status == "PASS"
            and rule.observed is not None
            and rule.boundary is not None
            and rule.observed < rule.boundary
            for rule in candidate.rules
        )
    )
    return _profile_layout(
        pattern,
        variant,
        len(candidate.points) - 1,
        candidate.stage,
        classical,
        diagonal_role,
        contracting,
    )


@lru_cache(maxsize=512)
def _profile_layout(
    pattern: Pattern,
    variant: str | None,
    count: int,
    stage: str,
    classical: bool,
    diagonal_role: DiagonalRole | None,
    contracting: bool,
) -> tuple[tuple[tuple[Pattern, ...], ...], ...]:
    if classical and pattern == "DIAGONAL":
        return diagonal_profiles(diagonal_role, count)
    if classical and pattern in COMBINATIONS:
        return compound_profiles(pattern, variant, count)
    if classical and pattern == "TRIANGLE":
        zigzag = ("ZIGZAG_ABC",)
        return (
            (zigzag,) * count,
            *(
                tuple(
                    tuple(
                        name
                        for name in allowed_child_templates_classical(
                            ParentSlot("TRIANGLE", leg + 1, variant, stage)
                        )
                        if name != "ZIGZAG_ABC"
                    )
                    if leg == complex_leg
                    else zigzag
                    for leg in range(count)
                )
                for complex_leg in range(count)
            ),
        )
    base = tuple(
        allowed_child_templates_classical(ParentSlot(pattern, index + 1, variant, stage))
        if classical
        else allowed_child_templates_advanced(pattern, index, variant=variant)
        for index in range(count)
    )
    if variant == "LEADING_DIAGONAL":
        threes = allowed_child_templates_advanced("DIAGONAL", 0, variant="ENDING_DIAGONAL")
        fives = ("IMPULSE", "DIAGONAL")
        return (
            tuple(threes for _ in base),
            tuple(fives if index % 2 == 0 else threes for index in range(len(base))),
        )
    if variant == "DOUBLE_THREE" and len(base) == 3:
        return (
            (("FLAT",), base[1], base[2]),
            (("ZIGZAG_ABC",), base[1], ("FLAT", "TRIANGLE")),
        )
    if contracting and len(base) == 5:
        zigzag = ("ZIGZAG_ABC",)
        return (
            (zigzag,) * 5,
            *(
                tuple(("FLAT", "WXY") if leg == complex_leg else zigzag for leg in range(5))
                for complex_leg in range(5)
            ),
        )
    return (base,)


@lru_cache(maxsize=1024)
def _child_route(
    parent_path: ParentPath,
    pattern: Pattern,
    leg_number: int,
    subtype: str | None,
    stage: str,
    grammar: Callable[[ParentPath], tuple],
) -> tuple[ParentPath, tuple]:
    path = grammar_path((*parent_path, ParentSlot(pattern, leg_number, subtype, stage)))
    return path, grammar(path)


def has_verified_structure(
    structure: WaveStructure | None, depth: int, *, classical: bool = False
) -> bool:
    if (
        structure is None
        or structure.status != "VERIFIED"
        or structure.verified_depth < depth
        or (not classical and depth == 0)
    ):
        return False
    if not classical:
        return True
    return (
        structure.version == "classical_structure_v1"
        and structure.witnessed_depth() >= depth
        and any(
            node.node_id == structure.root_id
            and node.status == "VERIFIED"
            and node.verified_depth >= depth
            and len(node.points) >= 2
            for node in structure.nodes
        )
    )


def assemble_structure(
    candidate: Candidate,
    bars: Sequence[Bar],
    zigzags: Sequence[ZigZagResult],
    *,
    as_of: datetime,
    coordinate_id: str,
    depth: int,
    budget: SearchBudget,
    timeframe: str = "1d",
    variant: str | None = None,
    raw_bars: Sequence[Bar] | None = None,
    tick_size: float = 0.01,
    interval_cache: MutableMapping[tuple, IntervalMatch] | None = None,
    classical: bool = False,
    gaps: tuple[datetime, ...] = (),
    parent_path: ParentPath = (),
    nested_triangle_leg: int | None = None,
    compound_triangle_role: tuple[str, int] | None = None,
    terminal_diagonal: bool = False,
    expanding_action_hint: bool = False,
) -> AssembledStructure:
    """Finish the proof before deciding whether the full report wrapper is needed."""
    evidence_bars = raw_bars if raw_bars is not None else bars
    witnesses = None
    if classical:
        bars = tuple(bars)
        evidence_bars = tuple(evidence_bars)
        witnesses = budget.prefix_witnesses(bars, evidence_bars, coordinate_id, as_of, gaps)
    bar_id = budget.bar_id
    bar_position = budget.bar_position
    cache = interval_cache if interval_cache is not None else {}
    diagonal = classical and candidate.template.name == "DIAGONAL"
    triangle = classical and candidate.template.name == "TRIANGLE"
    triangle_slot = triangle_placement(parent_path, variant) if triangle else None
    role = diagonal_role_at(parent_path) if diagonal else None
    requires_short_c = classical and _rule_pending(candidate.rules, SHORT_C_PROOF)
    requires_running_flat = classical and _rule_pending(candidate.rules, RUNNING_FLAT_PROOF)
    requires_compound = classical and _rule_pending(candidate.rules, COMPOUND_PROOF)
    compound_bounds = (
        budget.component_capacity(zigzags, as_of).assess(
            candidate.template.name, variant, candidate.completed
        )
        if requires_compound
        else None
    )

    def point_record(pivot: PivotPoint) -> StructurePoint:
        if witnesses is not None:
            return witnesses.record(pivot, bar_id, bar_position)
        return _point(pivot, evidence_bars, coordinate_id, budget)

    def node(
        item: Candidate,
        subtype: str | None,
        requested: int,
        status: StructureStatus,
        verified: int,
        links: tuple[StructureLeg, ...] = (),
        reasons: tuple[str, ...] = (),
        subdivision: DiagonalSubdivision | None = None,
    ) -> StructureNode:
        geometry = (
            "CONTRACTING"
            if subtype == "CONTRACTING_DIAGONAL"
            else "EXPANDING"
            if subtype == "EXPANDING_DIAGONAL"
            else None
        )
        item_is_diagonal = classical and item.template.name == "DIAGONAL"
        node_id = _node_id(item, coordinate_id, subtype)
        if classical:
            node_id = digest(
                [
                    node_id,
                    [
                        (slot.pattern, slot.leg_number, slot.variant, slot.stage)
                        for slot in parent_path
                    ],
                    [(leg.leg_number, leg.child_node_id) for leg in links],
                ]
            )[:24]
        ending = None
        if classical and not item.developing and item.template.name in {"IMPULSE", "DIAGONAL"}:
            if any(rule.rule_id == SHORT_FIFTH_PROOF for rule in item.rules):
                if any(
                    rule.rule_id == SHORT_FIFTH_PROOF and rule.status == "PASS"
                    for rule in item.rules
                ) and (not item_is_diagonal or role == "ENDING"):
                    ending = "TRUNCATED"
            elif any(
                rule.rule_id == "W5_PROGRESS" and rule.status == "PASS" for rule in item.rules
            ):
                ending = "PROGRESS"
        points = tuple(map(point_record, item.points))
        flat_endpoints = (
            FlatEndpointEvidence.observe(points)
            if witnesses is not None
            and item.template.name == "FLAT"
            and not item.developing
            and all(witnesses.observable(point.pivot, bar_id, bar_position) for point in points)
            else None
        )
        compound_endpoints = (
            compound_endpoint_evidence(
                item.template.name, "UP" if item.direction > 0 else "DOWN", points
            )
            if witnesses is not None
            and item.template.name in COMBINATIONS
            and all(
                witnesses.observable(p.pivot, bar_id, bar_position)
                for p in points
                if p.pivot.state == "CONFIRMED"
            )
            else ()
        )
        triangle_course = None
        if witnesses is not None and item.template.name == "TRIANGLE" and len(points) >= 3:
            origin, middle = points[0], points[2]
            origin_confirmed = origin.pivot.confirmed_at
            b_confirmed = middle.pivot.confirmed_at
            if (
                origin_confirmed is not None
                and b_confirmed is not None
                and witnesses.observable(origin.pivot, bar_id, bar_position)
                and witnesses.observable(middle.pivot, bar_id, bar_position)
            ):
                beyond = item.direction * (middle.pivot.price - origin.pivot.price) < 0
                converges = (
                    subtype in {"CONTRACTING_TRIANGLE", "BARRIER_TRIANGLE"}
                    and not item.developing
                    and all(witnesses.observable(p.pivot, bar_id, bar_position) for p in points)
                )
                triangle_course = TriangleCourseEvidence(
                    form=("RUNNING" if beyond else "ORDINARY") if converges else "UNDETERMINED",
                    b_beyond_origin=beyond,
                    origin_bar_id=origin.bar_id,
                    origin_price=origin.pivot.price,
                    b_bar_id=middle.bar_id,
                    b_price=middle.pivot.price,
                    known_at=max(origin_confirmed, b_confirmed),
                    classified_at=(
                        max(
                            p.pivot.confirmed_at for p in points if p.pivot.confirmed_at is not None
                        )
                        if converges
                        else None
                    ),
                )
        return StructureNode(
            node_id=node_id,
            pattern_type=item.template.name,
            variant=subtype,
            diagonal_geometry=geometry if item_is_diagonal else None,
            diagonal_role=role if item_is_diagonal else None,
            diagonal_subdivision=subdivision,
            fifth_ending=ending,
            triangle_course=triangle_course,
            flat_endpoints=flat_endpoints,
            compound_endpoints=compound_endpoints,
            timeframe=timeframe,
            direction="UP" if item.direction > 0 else "DOWN",
            stage=item.stage,
            points=points,
            rules=item.rules,
            child_links=links,
            status=status,
            requested_depth=requested,
            verified_depth=verified,
            reasons=reasons,
        )

    def visit(item: Candidate, subtype: str | None, level: int) -> tuple[StructureNode, ...]:
        threshold = min(p.scale for p in item.points)
        # With mixed scales, a promoted endpoint can already come from the finest
        # scale. Finer *structure* is a proper subinterval, not necessarily a lower ATR.
        finer = tuple(
            zz
            for zz in zigzags
            if zz.confirmed and (classical or zz.confirmed[0].scale < threshold)
        )
        scale_key = tuple(zz.confirmed[0].scale for zz in finer)
        scope = budget.evidence_scope(bars, evidence_bars, finer) if classical else None
        required = _mandatory_rules(item.rules)
        required_subdivision = (
            diagonal
            and (level > 0 or role is not None)
            or triangle
            and (level > 0 or triangle_slot is not None)
        )
        possibilities = []
        profiles = _profiles(item, subtype, classical=classical, diagonal_role=role)
        if nested_triangle_leg is not None:
            if (
                not triangle
                or subtype != "CONTRACTING_TRIANGLE"
                or item.developing
                or nested_triangle_leg not in TRIANGLE_NESTING_LEGS
            ):
                raise ValueError("explicit inner proof requires one completed contracting parent")
            profiles = (
                tuple(
                    ("TRIANGLE",) if index == nested_triangle_leg else ("ZIGZAG_ABC",)
                    for index in range(1, 6)
                ),
            )
        if compound_triangle_role is not None:
            if (
                not classical
                or item.developing
                or subtype != compound_triangle_role[0]
                or not (
                    scoped := compound_triangle_profiles(
                        item.template.name, *compound_triangle_role
                    )
                )
            ):
                raise ValueError("explicit triangle proof requires a complete compatible compound")
            profiles = scoped
            if expanding_action_hint:
                # The containing compound is not certified. A connector
                # needing that certification cannot establish its siblings.
                profiles = tuple(
                    (w, tuple(name for name in x if name != "TRIANGLE"), y) for w, x, y in profiles
                )
        elif compound_bounds is not None:
            profiles = tuple(
                profile
                for pos, profile in enumerate(profiles)
                if compound_bounds.possible(compound_bounds.required[pos])
            )
            # A triangle with exactly the lower bound has one possible
            # relaxed partition. Try this inexpensive witness before an
            # unconstrained 3-leg alternative expands the whole interval.
            # Price, rails and all child zigzags must still pass.
            profiles = tuple(
                sorted(
                    profiles,
                    key=lambda profile: (
                        not any(
                            options == ("TRIANGLE",) and have == component_floor("TRIANGLE")
                            for options, have in zip(
                                profile, compound_bounds.available, strict=False
                            )
                        )
                    ),
                )
            )
        if terminal_diagonal:
            if item.developing:
                raise ValueError("an explicit terminal diagonal needs a completed outline")
            if item.template.name in COMBINATIONS:
                profiles = tuple(profile for profile in profiles if "TRIANGLE" not in profile[-1])
            else:
                profiles = tuple((*profile[:-1], ("DIAGONAL",)) for profile in profiles)
            if not profiles:
                return (
                    node(
                        item,
                        subtype,
                        level,
                        "PENDING",
                        0,
                        reasons=("DIAGONAL_SUBDIVISION_UNVERIFIED",),
                    ),
                )
        for profile in profiles:
            jobs = []
            for index, ((left, right), allowed) in enumerate(
                zip(pairwise(item.points), profile, strict=True)
            ):
                mandatory = required.get(index, ())
                minimum = (
                    2
                    if mandatory
                    or requires_compound
                    or (terminal_diagonal and index == len(profile) - 1)
                    or (requires_running_flat and index in {0, 1})
                    or (required_subdivision and allowed != ("IMPULSE",))
                    else int(required_subdivision or requires_short_c or requires_running_flat)
                )
                jobs.append((index, left, right, allowed, mandatory, minimum))
            matches_by_index = {}
            minimums = tuple(entry[-1] for entry in jobs)
            if classical:
                # Prove required subdivisions before optional detail. Store
                # outcomes in original leg order so the displayed grammar is unchanged.
                jobs.sort(key=lambda entry: not entry[-1])
            for index, left, right, allowed, mandatory, minimum in jobs:
                if item.developing and index == len(profile) - 1:
                    matches_by_index[index] = _DEVELOPING_LEG
                    continue
                if level == 0 and not minimum:
                    matches_by_index[index] = _OPTIONAL_DEPTH_DISABLED
                    continue
                leg_depth = max(level, minimum)
                scoped_child = (
                    terminal_diagonal
                    and item.template.name in COMBINATIONS
                    and index == len(profile) - 1
                )
                hint_child = expanding_action_hint and index == 2
                path = ()
                semantic_key = None
                if classical:
                    assert witnesses is not None
                    path, semantic_route = _child_route(
                        parent_path,
                        item.template.name,
                        index + 1,
                        subtype,
                        item.stage,
                        interval_grammar,
                    )
                    common = (
                        witnesses.interval_endpoint(left),
                        witnesses.interval_endpoint(right),
                        allowed,
                        scale_key,
                        leg_depth,
                        coordinate_id,
                        timeframe,
                        as_of,
                        budget.live_evidence,
                        tick_size,
                        scope,
                        gaps,
                        minimum >= 2,
                        scoped_child,
                        hint_child,
                    )
                    key = (*common, path)
                    semantic_key = (*common, semantic_route)
                else:
                    key = (left, right, allowed, scale_key, leg_depth)
                if key in cache:
                    budget.cache_hits += 1
                    match = cache[key]
                elif semantic_key is not None and semantic_key in cache:
                    budget.cache_hits += 1
                    budget.interval_grammar_cache_hits += 1
                    match = cache[semantic_key]
                elif (
                    semantic_key is not None
                    and (stop := budget.exhausted_interval(semantic_key)) is not None
                ):
                    template, scale = stop
                    match = IntervalMatch(
                        "SEARCH_LIMITED",
                        template=template,
                        scale=scale,
                        reason_code="BUDGET_EXHAUSTED",
                    )
                else:
                    no_work = budget.expansions >= budget.limit
                    denied_before = budget.denied_expansions
                    match = match_interval(
                        left,
                        right,
                        allowed,
                        bars,
                        finer,
                        as_of=as_of,
                        depth=leg_depth,
                        budget=budget,
                        tick_size=tick_size,
                        coordinate_id=coordinate_id,
                        timeframe=timeframe,
                        raw_bars=raw_bars,
                        interval_cache=cache,
                        classical=classical,
                        gaps=gaps,
                        parent_path=path if classical else (),
                        required_layers=2 if classical and minimum >= 2 else 0,
                        terminal_diagonal=scoped_child,
                        expanding_action_hint=hint_child,
                    )
                    if (
                        not match.search_limited
                        and not match.alternatives_limited
                        and budget.denied_expansions == denied_before
                    ):
                        scalar = not match.requires_exact_path
                        cache[semantic_key if scalar and semantic_key is not None else key] = match
                    elif (
                        semantic_key is not None
                        and no_work
                        and match.status == "SEARCH_LIMITED"
                        and match.reason_code == "BUDGET_EXHAUSTED"
                        and match.structure is None
                        and not match.points
                        and budget.denied_expansions == denied_before + 1
                    ):
                        budget.remember_exhausted_interval(
                            semantic_key, match.template, match.scale
                        )
                if match.status == "VERIFIED" and match.verified_layers < minimum:
                    match = IntervalMatch(
                        "SEARCH_LIMITED" if match.search_limited else "PENDING",
                        reason_code=(
                            "TRUNCATED_FIFTH_UNVERIFIED"
                            if SHORT_FIFTH_PROOF in mandatory
                            else "ORTHODOX_ENDPOINT_UNEXPLAINED"
                            if mandatory
                            else "RUNNING_FLAT_SUBDIVISION_UNVERIFIED"
                            if requires_running_flat
                            else "DIAGONAL_SUBDIVISION_UNVERIFIED"
                        ),
                    )
                if match.status == "VERIFIED" and mandatory:
                    excursions = (
                        rule
                        for rule in item.rules
                        if rule.rule_id in mandatory and rule.rule_id.startswith("SEGMENT_EXTREMA_")
                    )
                    if any(
                        not orthodox_excursion_witness(
                            rule, left, right, match.structure.nodes if match.structure else ()
                        )
                        for rule in excursions
                    ):
                        match = IntervalMatch(
                            "PENDING", reason_code="ORTHODOX_ENDPOINT_UNEXPLAINED"
                        )
                matches_by_index[index] = match
            matches = tuple(matches_by_index[index] for index in range(len(profile)))
            possibilities.append((profile, matches))
            if (
                expanding_action_hint
                and matches[-1].expanding_action_clue is not None
                and all(m.verified_layers >= 2 for m in matches[:-1])
            ) or all(
                match.verified_layers >= max(level, minimum)
                for match, minimum in zip(matches, minimums, strict=True)
            ):
                break
        all_rejected = all(any(m.status == "REJECTED" for m in row) for _, row in possibilities)
        profile, matches = max(
            possibilities,
            key=lambda item: (
                expanding_action_hint
                and item[1][-1].expanding_action_clue is not None
                and all(m.verified_layers >= 2 for m in item[1][:-1]),
                all(m.status != "REJECTED" for m in item[1]),
                min((m.verified_layers for m in item[1]), default=0),
                sum(m.status == "VERIFIED" for m in item[1]),
                sum(m.verified_layers for m in item[1]),
            ),
        )
        points = tuple(map(point_record, item.points))
        links = []
        children = []
        explanations: dict[str, tuple[str, datetime]] = {}
        valid_action_clue = expanding_action_hint and all(
            m.verified_layers >= 2 for m in matches[:-1]
        )
        make_leg = witnesses.leg if witnesses is not None else StructureLeg
        for index, (allowed, match) in enumerate(zip(profile, matches, strict=True)):
            child_id = None
            relative = None
            child_mode = None
            if match.status == "VERIFIED":
                child_tree = (
                    match.structure.nodes
                    if match.structure is not None
                    else (node(match.candidate(), match.variant, 0, "VERIFIED", 0),)
                )
                children.extend(child_tree)
                child_id = child_tree[0].node_id
                known_at = (
                    proof_witness_at(nodes=child_tree) if classical or index in required else None
                )
                if classical and known_at is not None and not match.search_limited:
                    relative = RelativeDegree(known_at=known_at)
                    if child_tree[0].status == "VERIFIED":
                        child_mode = structural_mode(child_tree[0].pattern_type)
                if known_at is not None and index in required:
                    explanations.update(
                        (rule_id, (child_id, known_at)) for rule_id in required[index]
                    )
            links.append(
                make_leg(
                    wave_label=item.template.labels[index + 1],
                    left_id=points[index].point_id,
                    right_id=points[index + 1].point_id,
                    allowed_templates=allowed,
                    child_node_id=child_id,
                    status=match.status,
                    reason_code=match.reason_code,
                    failed_rule_ids=match.failed_rule_ids,
                    leg_number=index + 1 if classical else None,
                    relative_degree=relative,
                    wave_function=(
                        relative_wave_function(
                            "UP" if item.direction > 0 else "DOWN",
                            points[index].pivot.price,
                            points[index + 1].pivot.price,
                        )
                        if classical
                        else None
                    ),
                    child_mode=child_mode,
                    expanding_action_clue=match.expanding_action_clue
                    if valid_action_clue
                    else None,
                )
            )

        verified = min(
            max(level, int(requires_running_flat)),
            min((match.verified_layers for match in matches), default=0),
        )
        limited = any(m.search_limited for _, row in possibilities for m in row)
        subdivision: DiagonalSubdivision | None = None
        if (
            diagonal
            and not item.developing
            and len(matches) == 5
            and all(
                match.verified_layers >= (1 if allowed == ("IMPULSE",) else 2)
                for allowed, match in zip(profile, matches, strict=True)
            )
        ):
            subdivision = "53535" if profile[0] == ("IMPULSE",) else "33333"
        three_legs_proven = (
            (requires_short_c or requires_running_flat)
            and not item.developing
            and len(matches) == 3
            and all(match.status == "VERIFIED" for match in matches)
        )
        compound_proven = (
            requires_compound
            and not item.developing
            and all(match.verified_layers >= 2 for match in matches)
        )
        if three_legs_proven:
            known_at = max(
                time
                for child in children
                for time in (
                    *(point.pivot.confirmed_at for point in child.points),
                    *(rule.known_at for rule in child.rules),
                )
                if time is not None
            )
            rule_id = RUNNING_FLAT_PROOF if requires_running_flat else SHORT_C_PROOF
            explanations[rule_id] = (links[-1].child_node_id, known_at)
        if compound_proven:
            known_at = max(
                time
                for child in children
                for time in (
                    *(point.pivot.confirmed_at for point in child.points),
                    *(rule.known_at for rule in child.rules),
                )
                if time is not None
            )
            explanations[COMPOUND_PROOF] = (links[-1].child_node_id, known_at)
        if all_rejected:
            status = "REJECTED"
        elif diagonal and parent_path and role is None:
            status = "REJECTED"
        elif triangle and triangle_slot is False:
            status = "REJECTED"
        elif (
            (level > 0 and verified == level or three_legs_proven or compound_proven)
            and (not diagonal or (subdivision and role))
            and (not triangle or triangle_slot)
        ):
            status = "VERIFIED"
        elif valid_action_clue and links[-1].expanding_action_clue is not None:
            status = "PENDING"
        elif limited:
            status = "SEARCH_LIMITED"
        elif any(match.status == "UNRESOLVED" for match in matches):
            status = "UNRESOLVED"
        else:
            status = "PENDING"
        reasons = tuple(f"{leg.wave_label}:{leg.reason_code}" for leg in links if leg.reason_code)
        if diagonal and role is None:
            reasons += (
                "DIAGONAL_PARENT_UNVERIFIED" if not parent_path else "DIAGONAL_POSITION_INVALID",
            )
        if verified and verified < level:
            reasons += ("DEEPER_EVIDENCE_INCOMPLETE",)
        if explanations:
            resolved_rules = []
            for rule in item.rules:
                explanation = explanations.get(rule.rule_id)
                if explanation is not None:
                    child_id, known_at = explanation
                    if rule.known_at is not None:
                        known_at = max(known_at, rule.known_at)
                    rule = rule.model_copy(
                        update={
                            "status": "PASS",
                            "known_at": known_at,
                            "reason": (
                                "作用与连接段的组合分浪证据齐备"
                                if rule.rule_id == COMPOUND_PROOF
                                else "A、B、C三腿的5-3-5证据齐备"
                                if rule.rule_id == SHORT_C_PROOF
                                else "A、B、C三腿的3-3-5证据齐备"
                                if rule.rule_id == RUNNING_FLAT_PROOF
                                else "末段自身分浪证据齐备"
                                if rule.rule_id == SHORT_FIFTH_PROOF
                                else "子浪划分解释了正统端点包络外的行情"
                            ),
                            "explanation_node_id": child_id,
                            **(
                                {"evidence_bar_ids": tuple(point.bar_id for point in points)}
                                if rule.rule_id == RUNNING_FLAT_PROOF
                                else {}
                            ),
                        }
                    )
                resolved_rules.append(rule)
            item = replace(item, rules=tuple(resolved_rules))
        root = node(item, subtype, level, status, verified, tuple(links), reasons, subdivision)
        if (
            triangle
            and subtype == "CONTRACTING_TRIANGLE"
            and status == "VERIFIED"
            and not item.developing
        ):
            capacity = budget.component_capacity(finer, as_of)
            tasks = tuple(
                number
                for number in TRIANGLE_NESTING_LEGS
                if matches[number - 1].template != "TRIANGLE"
                and capacity.transitions(item.points[number - 1].index, item.points[number].index)
                >= component_floor("TRIANGLE")
                and all(
                    sibling == number - 1
                    or (
                        match.template == "ZIGZAG_ABC"
                        and links[sibling].relative_degree is not None
                        and links[sibling].child_mode == "CORRECTIVE"
                    )
                    for sibling, match in enumerate(matches)
                )
            )
            choices = []
            stops = []
            for offset, number in enumerate(tasks):
                local = budget.proof_slice(
                    (budget.limit - budget.expansions) // (len(tasks) - offset + 1)
                )
                if local.limit == 0:
                    stops.append(f"{item.template.labels[number]}:{_NESTED_LIMIT}")
                    continue
                left, right = item.points[number - 1 : number + 1]
                path, _ = _child_route(
                    parent_path, item.template.name, number, subtype, item.stage, interval_grammar
                )
                match = match_interval(
                    left,
                    right,
                    ("TRIANGLE",),
                    bars,
                    finer,
                    as_of=as_of,
                    depth=2,
                    budget=local,
                    tick_size=tick_size,
                    coordinate_id=coordinate_id,
                    timeframe=timeframe,
                    raw_bars=raw_bars,
                    interval_cache=cache,
                    classical=True,
                    gaps=gaps,
                    parent_path=path,
                )
                budget.charge_proof_slice(local)
                if match.search_limited or local.truncated:
                    stops.append(f"{item.template.labels[number]}:{_NESTED_LIMIT}")
                if match.status != "VERIFIED" or not has_verified_structure(
                    match.structure, 1, classical=True
                ):
                    continue
                known_at = proof_witness_at(item.points, nodes=match.structure.nodes)
                known_at = max(
                    known_at,
                    *(
                        leg.relative_degree.known_at
                        for index, leg in enumerate(links, 1)
                        if index != number
                    ),
                )
                choices.append(
                    NestedTriangleEvidence(
                        leg_number=number, known_at=known_at, tree=match.structure
                    )
                )
            if choices or stops:
                root = root.model_copy(
                    update={
                        "nested_triangle_alternatives": tuple(choices),
                        "reasons": (*reasons, *stops),
                    }
                )
        if classical:
            brackets = extension_brackets(root, children)
            if brackets:
                root = root.model_copy(update={"extension_brackets": brackets})
        return (root, *children)

    if (
        classical
        and (extents := budget.price_extents(bars, evidence_bars)).first_unverified(
            0, len(bars) - 1
        )
        is not None
    ):
        cutoff_index = len(bars) - 1 if candidate.developing else candidate.points[-1].index
        for point in candidate.points:
            if point.confirmed_bar_id is not None and is_confirmed(point, as_of):
                confirmation = bar_position(bars, point.confirmed_bar_id)
                if confirmation is not None:
                    cutoff_index = max(cutoff_index, confirmation)
        if (bad := extents.first_unverified(0, cutoff_index)) is not None:
            rule = RuleResult(
                rule_id=WICK_UNVERIFIED,
                status="PENDING",
                reason="输入价格区间不可用于影线和子浪验证",
                evidence_bar_ids=(bar_id(evidence_bars[bad]),),
            )
            outline = replace(candidate, rules=(rule,))
            return AssembledStructure(
                (node(outline, variant, depth, "PENDING", 0, reasons=(WICK_UNVERIFIED,)),),
                depth,
                classical,
            )

    disabled_reasons = ("DEPTH_DISABLED",)
    if diagonal and not parent_path:
        disabled_reasons += ("DIAGONAL_PARENT_UNVERIFIED",)
    if compound_bounds is not None and not compound_bounds.has_profile:
        nodes = (node(candidate, variant, depth, "PENDING", 0, reasons=(CAPACITY_REASON,)),)
    elif requires_running_flat and running_flat_placement(parent_path) is False:
        nodes = (node(candidate, variant, depth, "REJECTED", 0, reasons=(_RUNNING_FLAT_PARENT,)),)
    elif (
        triangle
        and not candidate.developing
        and (candidate.points[-1].index - candidate.points[0].index < 65)
    ):
        reasons = ("TRIANGLE_SUBDIVISION_UNVERIFIED",)
        if triangle_slot is None:
            reasons += ("TRIANGLE_PARENT_UNVERIFIED",)
        nodes = (node(candidate, variant, depth, "PENDING", 0, reasons=reasons),)
    elif (
        diagonal
        and not candidate.developing
        and (candidate.points[-1].index - candidate.points[0].index < diagonal_min_intervals(role))
    ):
        nodes = (
            node(
                candidate,
                variant,
                depth,
                "PENDING",
                0,
                reasons=(
                    "DIAGONAL_SUBDIVISION_UNVERIFIED",
                    *(("DIAGONAL_PARENT_UNVERIFIED",) if not parent_path else ()),
                ),
            ),
        )
    elif (
        depth > 0
        or role
        or requires_short_c
        or requires_running_flat
        or requires_compound
        or (classical and _mandatory_rules(candidate.rules))
    ):
        nodes = visit(candidate, variant, depth)
    else:
        nodes = (node(candidate, variant, 0, "PENDING", 0, reasons=disabled_reasons),)
    return AssembledStructure(nodes, depth, classical)


def build_structure(
    candidate: Candidate,
    bars: Sequence[Bar],
    zigzags: Sequence[ZigZagResult],
    *,
    as_of: datetime,
    coordinate_id: str,
    depth: int,
    budget: SearchBudget,
    timeframe: str = "1d",
    variant: str | None = None,
    raw_bars: Sequence[Bar] | None = None,
    tick_size: float = 0.01,
    interval_cache: MutableMapping[tuple, IntervalMatch] | None = None,
    classical: bool = False,
    gaps: tuple[datetime, ...] = (),
    parent_path: ParentPath = (),
    nested_triangle_leg: int | None = None,
    compound_triangle_role: tuple[str, int] | None = None,
    terminal_diagonal: bool = False,
    expanding_action_hint: bool = False,
) -> WaveStructure:
    """Build a report tree with an explicit witness for every verified direct leg."""
    return assemble_structure(
        candidate,
        bars,
        zigzags,
        as_of=as_of,
        coordinate_id=coordinate_id,
        depth=depth,
        budget=budget,
        timeframe=timeframe,
        variant=variant,
        raw_bars=raw_bars,
        tick_size=tick_size,
        interval_cache=interval_cache,
        classical=classical,
        gaps=gaps,
        parent_path=parent_path,
        nested_triangle_leg=nested_triangle_leg,
        compound_triangle_role=compound_triangle_role,
        terminal_diagonal=terminal_diagonal,
        expanding_action_hint=expanding_action_hint,
    ).materialize()
