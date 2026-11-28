"""Necessary same-frame evidence capacity for classical structure proofs.

The bound is not a price rule or a confirmation. It forgets all price and
alternation constraints and only counts distinct observable interior pivot
positions. A larger/finer input may supply evidence a current prefix lacks.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise

from elliottwaver.compound_grammar import compound_triangle_profiles
from elliottwaver.engine.templates import (
    CLASSICAL_TEMPLATES,
    COMBINATIONS,
    ParentSlot,
    allowed_child_templates_classical,
    compound_profiles,
)
from elliottwaver.schemas.wave import DiagonalRole, Pattern, PivotPoint

COMPONENT_BOUNDS_ID = "compound-evidence-capacity-v1"
CAPACITY_REASON = "COMPOUND_COMPONENT_EVIDENCE_NOT_READY"
REQUIRED_LAYER_REASON = "MANDATORY_SUBDIVISION_EVIDENCE_NOT_READY"
REQUIRED_LAYER_BOUNDS_ID = "mandatory-proof-span-v1"
_LEGS = {template.name: template.complete_points - 1 for template in CLASSICAL_TEMPLATES}


@lru_cache(maxsize=8)
def _simple_spans(pattern: Pattern) -> tuple[int, ...]:
    # A component needs two verified layers. Each immediate child needs at
    # least the number of endpoint-to-endpoint transitions in its template.
    return tuple(
        min(_LEGS[child] for child in allowed_child_templates_classical(ParentSlot(pattern, leg)))
        for leg in range(1, _LEGS[pattern] + 1)
    )


@lru_cache(maxsize=16)
def two_layer_spans(pattern: Pattern, role: DiagonalRole | None = None) -> tuple[int, ...]:
    """A necessary, possibly relaxed, capacity partition for a complete proof."""
    if pattern in {"IMPULSE", "ZIGZAG_ABC", "FLAT"}:
        return _simple_spans(pattern)
    zigzag = sum(_simple_spans("ZIGZAG_ABC"))
    if pattern == "DIAGONAL" and role != "ENDING":
        # The shortest leading sequence is 5-3-5-3-5. The alternate
        # all-zigzag sequence (or as-yet unknown role) cannot undercut it.
        return tuple(_LEGS["IMPULSE"] if leg % 2 == 0 else zigzag for leg in range(_LEGS[pattern]))
    if pattern in {"TRIANGLE", "DIAGONAL"}:
        # A complex triangle leg cannot be shorter than a simple zigzag.
        return (zigzag,) * _LEGS[pattern]
    if pattern in COMBINATIONS:
        return (min(sum(_simple_spans("FLAT")), zigzag),) * _LEGS[pattern]
    raise ValueError(f"unsupported proof template {pattern}")


def component_floor(pattern: Pattern) -> int:
    return sum(two_layer_spans(pattern))


@lru_cache(maxsize=16)
def compound_triangle_spans(pattern: Pattern, variant: str, number: int) -> tuple[int, ...]:
    """Necessary capacity when one specific component must be a triangle."""
    profiles = compound_triangle_profiles(pattern, variant, number)
    return (
        tuple(
            min(component_floor(child) for options in column for child in options)
            for column in zip(*profiles, strict=True)
        )
        if profiles
        else ()
    )


@lru_cache(maxsize=4)
def terminal_diagonal_spans(pattern: Pattern) -> tuple[int, ...]:
    """Relaxed spans for a final component C with a proved ending diagonal."""
    if pattern in {"ZIGZAG_ABC", "FLAT"}:
        return (*two_layer_spans(pattern)[:2], sum(two_layer_spans("DIAGONAL", "ENDING")))
    if pattern in COMBINATIONS:
        # The compound variant and therefore the simple component type may
        # not yet be known. The exact profile is checked during assembly.
        prior = min(component_floor("FLAT"), component_floor("ZIGZAG_ABC"))
        last = min(sum(terminal_diagonal_spans(name)) for name in ("FLAT", "ZIGZAG_ABC"))
        return (prior,) * (_LEGS[pattern] - 1) + (last,)
    raise ValueError(f"unsupported terminal diagonal scope {pattern}")


@lru_cache(maxsize=64)
def profile_floors(pattern: Pattern, variant: str | None, legs: int) -> tuple[tuple[int, ...], ...]:
    return tuple(
        tuple(min(map(component_floor, allowed)) for allowed in profile)
        for profile in compound_profiles(pattern, variant, legs)
    )


@dataclass(frozen=True, slots=True)
class CapacityAssessment:
    available: tuple[int, ...]
    required: tuple[tuple[int, ...], ...]

    def possible(self, requirements: tuple[int, ...]) -> bool:
        return all(have >= need for have, need in zip(self.available, requirements, strict=True))

    @property
    def has_profile(self) -> bool:
        return any(self.possible(row) for row in self.required)


@dataclass(frozen=True, slots=True)
class EvidenceCapacity:
    positions: tuple[int, ...]

    @classmethod
    def from_confirmed(cls, pivots: Sequence[PivotPoint]) -> "EvidenceCapacity":
        return cls(tuple(sorted({point.index for point in pivots})))

    def transitions(self, left: int, right: int) -> int:
        if left >= right:
            return 0
        # Adjacent proof legs may share an endpoint, but cannot print two
        # consecutive pivots in the same bar or borrow positions outside it.
        inner = bisect_left(self.positions, right) - bisect_right(self.positions, left)
        return min(right - left, 1 + inner)

    def assess(
        self, pattern: Pattern, variant: str | None, fixed_points: Sequence[PivotPoint]
    ) -> CapacityAssessment:
        return CapacityAssessment(
            tuple(self.transitions(a.index, b.index) for a, b in pairwise(fixed_points)),
            profile_floors(pattern, variant, len(fixed_points) - 1),
        )
