"""Parent context from candidate geometry and wave-position rules."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import pairwise
from typing import Literal

from elliottwaver.engine.degree import DEGREE_RANK, proof_witness_at, wave_degree
from elliottwaver.engine.hierarchical import ProofTree
from elliottwaver.engine.matcher import Candidate, SearchBudget
from elliottwaver.engine.templates import (
    ParentSlot,
    allowed_child_templates,
    allowed_child_templates_classical,
    diagonal_role_at,
    triangle_placement,
)
from elliottwaver.schemas.wave import (
    Degree,
    DiagonalRole,
    ParentContext,
    ParentRelation,
    Pattern,
    PivotPoint,
    WaveParentOption,
)


@dataclass(frozen=True)
class ParentLink:
    status: ParentContext = "UNKNOWN"
    relation: ParentRelation = "UNKNOWN"
    parent_key: str | None = None
    parent_pattern: Pattern | None = None
    parent_degree: Degree | None = None
    wave_label: str | None = None
    leg_span: int | None = None
    reason: str = ""
    leg_number: int | None = None
    evidence_bar_ids: tuple[str, ...] = ()
    parent_node_id: str | None = None
    child_node_id: str | None = None
    diagonal_role: DiagonalRole | None = None
    parent_direction: Literal["UP", "DOWN"] | None = None
    parent_witness_at: datetime | None = None

    def option(self) -> WaveParentOption:
        assert self.parent_key and self.parent_pattern and self.wave_label and self.leg_number
        assert self.relation != "UNKNOWN" and self.status != "UNKNOWN"
        return WaveParentOption(
            parent_key=self.parent_key,
            parent_pattern=self.parent_pattern,
            wave_label=self.wave_label,
            leg_number=self.leg_number,
            relation=self.relation,
            status=self.status,
            relative_levels=1 if self.status == "VERIFIED" else None,
            evidence_bar_ids=self.evidence_bar_ids,
            parent_node_id=self.parent_node_id,
            child_node_id=self.child_node_id,
            diagonal_role=self.diagonal_role,
            parent_direction=self.parent_direction,
            parent_witness_at=self.parent_witness_at,
        )


def _rank(link: ParentLink) -> tuple:
    return (
        link.status == "VERIFIED",
        link.relation == "EXACT_LEG",
        -(link.leg_span or 0),
        DEGREE_RANK.get(link.parent_degree or "UNKNOWN", 0),
        link.parent_key or "",
    )


def attach_parent_context(candidates: Sequence[Candidate], timeframe: str) -> dict[str, ParentLink]:
    """Prefer exact, position-compatible matches to higher-degree parent legs."""
    return {
        key: options[0] if options else ParentLink()
        for key, options in parent_contexts(candidates, timeframe, classical=False).items()
    }


def _endpoint(point: PivotPoint) -> tuple:
    return point.index, point.extreme_bar_id, point.kind, point.price


@dataclass(frozen=True, slots=True)
class _ParentLeg:
    slot: ParentSlot
    allowed: tuple[Pattern, ...]
    link: ParentLink
    exact_reason: str


def _classical_contexts(
    candidates: Sequence[Candidate],
    *,
    budget: SearchBudget | None,
    max_exact_links: int | None,
) -> dict[str, tuple[ParentLink, ...]]:
    """Join exact witnesses and interval backgrounds by bounds, not by candidate pairs."""
    exact: dict[tuple, list[_ParentLeg]] = defaultdict(list)
    bands: dict[int, dict[tuple[int, int], ParentLink]] = {1: {}, -1: {}}
    entries = [(item.key, item, item.points) for item in candidates]
    for key, parent, points in entries:
        if len(points) < 3:
            continue
        for index, (left, right) in enumerate(pairwise(points), 1):
            slot = ParentSlot(parent.template.name, index, parent.variant, parent.stage)
            allowed = allowed_child_templates_classical(slot)
            if slot.pattern == "DIAGONAL" and index % 2:
                # Until the parent role is witnessed both consistent sequences
                # are possible. certify_parent_options checks the actual child.
                allowed = (*allowed, "IMPULSE")
            label = parent.template.labels[index]
            message = f"{parent.template.name} wave {label} ({key})"
            link = ParentLink(
                status="PROVISIONAL",
                relation="CONTAINED",
                parent_key=key,
                parent_pattern=parent.template.name,
                wave_label=label,
                leg_span=right.index - left.index,
                reason=f"contained in {message} (time containment only)",
                leg_number=index,
            )
            direction = 1 if right.price > left.price else -1
            band_key = left.index, right.index
            previous = bands[direction].get(band_key)
            if previous is None or _rank(link) > _rank(previous):
                bands[direction][band_key] = link
            ending = (
                " (parent leg or child is still developing)"
                if parent.developing and index == len(points) - 1
                else " (awaiting a witnessed parent tree)"
            )
            witness = replace(
                link,
                relation="EXACT_LEG",
                evidence_bar_ids=(left.extreme_bar_id, right.extreme_bar_id),
            )
            exact[direction, _endpoint(left), _endpoint(right)].append(
                _ParentLeg(slot, allowed, witness, f"matches {message}{ending}")
            )

    # Containment alone can never prove a role. Retain one background witness
    # instead of materializing the Cartesian product of overlapping counts.
    bounds = {direction: sorted(groups) for direction, groups in bands.items()}
    starts = {
        direction: tuple(start for start, _ in ranges) for direction, ranges in bounds.items()
    }
    background_cache: dict[tuple[int, int, int], ParentLink | None] = {}
    options_cache: dict[tuple, tuple[ParentLink, ...]] = {}
    exact_links_kept = 0
    result = {}
    for key, child, points in sorted(entries, key=lambda row: row[0]):
        left, right, direction = points[0], points[-1], child.direction
        background_key = direction, left.index, right.index
        endpoint_key = direction, _endpoint(left), _endpoint(right)
        option_key = endpoint_key, child.template.name, child.variant, child.developing
        if option_key not in options_cache:
            if background_key not in background_cache:
                upto = bisect_right(starts[direction], left.index)
                neighbors = (
                    bands[direction][a, b]
                    for a, b in bounds[direction][:upto]
                    if right.index <= b and (a, b) != (left.index, right.index)
                )
                background_cache[background_key] = max(neighbors, key=_rank, default=None)
            matches = []
            for entry in sorted(
                exact.get(endpoint_key, ()), key=lambda row: _rank(row.link), reverse=True
            ):
                if child.template.name not in entry.allowed:
                    continue
                if child.template.name == "DIAGONAL" and diagonal_role_at((entry.slot,)) is None:
                    continue
                if (
                    child.template.name == "TRIANGLE"
                    and triangle_placement((entry.slot,), child.variant) is False
                ):
                    continue
                if max_exact_links is not None and exact_links_kept >= max_exact_links:
                    assert budget is not None
                    budget.mark_limit("PARENT_EVIDENCE_LIMIT")
                    break
                matches.append(replace(entry.link, reason=entry.exact_reason))
                exact_links_kept += 1
            background = background_cache[background_key]
            options_cache[option_key] = (
                *matches,
                *((background,) if background is not None else ()),
            )
        result[key] = options_cache[option_key]
    return result


def parent_contexts(
    candidates: Sequence[Candidate],
    timeframe: str,
    *,
    classical: bool,
    budget: SearchBudget | None = None,
    max_exact_links: int | None = None,
) -> dict[str, tuple[ParentLink, ...]]:
    """Collect all plausible contexts before ranking the classical interpretations."""
    if classical:
        if max_exact_links is not None and budget is None:
            raise ValueError("a parent evidence limit requires cutoff diagnostics")
        return _classical_contexts(candidates, budget=budget, max_exact_links=max_exact_links)
    entries = tuple(
        (candidate.key, candidate, candidate.points, wave_degree(candidate.points, timeframe))
        for candidate in candidates
    )
    links: dict[str, tuple[ParentLink, ...]] = {}
    for child_key, child, child_points, child_degree in entries:
        child_start, child_end = child_points[0], child_points[-1]
        options: list[ParentLink] = []
        for parent_key, parent, parent_points, parent_degree in entries:
            if parent_key == child_key:
                continue
            if DEGREE_RANK.get(parent_degree, 0) <= DEGREE_RANK.get(child_degree, 0):
                continue
            for leg_index, (left, right) in enumerate(pairwise(parent_points)):
                if left.index > child_start.index or child_end.index > right.index:
                    continue
                leg_direction = 1 if right.price > left.price else -1
                if child.direction != leg_direction:
                    continue
                exact = left.index == child_start.index and right.index == child_end.index
                allowed = allowed_child_templates(parent.template.name, leg_index)
                parent_leg_developing = parent.developing and leg_index == len(parent_points) - 2
                if exact and (
                    (left.price, left.kind) != (child_start.price, child_start.kind)
                    or (right.price, right.kind) != (child_end.price, child_end.kind)
                    or (allowed and child.template.name not in allowed)
                ):
                    continue
                label = parent.template.labels[leg_index + 1]
                relation = "EXACT_LEG" if exact else "CONTAINED"
                nested_e = (
                    parent.template.name == "TRIANGLE"
                    and leg_index == 4
                    and child.template.name == "TRIANGLE"
                )
                status: ParentContext = "PROVISIONAL"
                if (
                    not nested_e
                    and exact
                    and allowed
                    and not parent_leg_developing
                    and not child.developing
                ):
                    status = "VERIFIED"
                reason = (
                    f"{'matches' if exact else 'contained in'} {parent.template.name} "
                    f"wave {label} ({parent_key})"
                )
                if nested_e:
                    reason += " (nested E-leg triangle is a provisional candidate)"
                elif not exact:
                    reason += " (time containment only)"
                elif parent_leg_developing or child.developing:
                    reason += " (parent leg or child is still developing)"
                elif not allowed:
                    reason += " (parent subdivision profile unavailable)"
                link = ParentLink(
                    status=status,
                    relation=relation,
                    parent_key=parent_key,
                    parent_pattern=parent.template.name,
                    parent_degree=parent_degree,
                    wave_label=label,
                    leg_span=right.index - left.index,
                    reason=reason,
                    leg_number=leg_index + 1,
                    evidence_bar_ids=(left.extreme_bar_id, right.extreme_bar_id) if exact else (),
                )
                if not options or _rank(link) > _rank(options[0]):
                    options[:] = [link]
        links[child_key] = tuple(sorted(options, key=_rank, reverse=True))
    return links


def certify_parent_options(
    child: Candidate,
    options: Sequence[ParentLink],
    structures: Mapping[str, ProofTree],
) -> tuple[ParentLink, ...]:
    """An exact price span alone is not evidence of a parent role."""
    if not structures or child.developing or not options:
        return tuple(options)
    result = []
    changed = False
    signature = tuple((p.extreme_bar_id, p.kind, p.price) for p in child.points)
    for option in options:
        structure = structures.get(option.parent_key) if option.parent_key is not None else None
        if (
            option.relation != "EXACT_LEG"
            or not structure
            or not can_witness_parent(structure)
            or not structure.nodes
            or option.leg_number is None
        ):
            result.append(option)
            continue
        root = structure.nodes[0]
        leg = next((leg for leg in root.child_links if leg.leg_number == option.leg_number), None)
        actual = next(
            (node for node in structure.nodes[1:] if leg and node.node_id == leg.child_node_id),
            None,
        )
        if (
            not leg
            or leg.status != "VERIFIED"
            or leg.reason_code == "BUDGET_EXHAUSTED"
            or actual is None
            or actual.status == "SEARCH_LIMITED"
            or child.template.name != actual.pattern_type
            or (child.variant is not None and actual.variant != child.variant)
            or signature
            != tuple((p.pivot.extreme_bar_id, p.pivot.kind, p.pivot.price) for p in actual.points)
        ):
            result.append(option)
            continue
        result.append(
            replace(
                option,
                status="VERIFIED",
                reason=f"子浪在父级 {root.pattern_type} 的 {leg.wave_label} 腿有完整证据",
                parent_node_id=root.node_id,
                child_node_id=actual.node_id,
                diagonal_role=actual.diagonal_role,
                parent_direction=root.direction,
                parent_witness_at=proof_witness_at(nodes=structure.nodes),
            )
        )
        changed = True
    return tuple(sorted(result, key=_rank, reverse=True)) if changed else tuple(options)


def can_witness_parent(structure: ProofTree) -> bool:
    """A witnessed prefix can situate a completed leg before its successor ends."""
    if structure.status == "VERIFIED":
        return True
    if structure.status != "PENDING" or not structure.nodes:
        return False
    root = structure.nodes[0]
    return (
        root.stage != "COMPLETE"
        and root.pattern_type in {"IMPULSE", "ZIGZAG_ABC", "FLAT"}
        and len(root.child_links) >= 2
        and root.child_links[-1].reason_code == "DEVELOPING_LEG"
        and all(leg.status == "VERIFIED" for leg in root.child_links[:-1])
        and not any(
            rule.status == "FAIL"
            or (rule.status == "PENDING" and rule.rule_id.startswith("SEGMENT_EXTREMA_"))
            for rule in root.rules
        )
    )
