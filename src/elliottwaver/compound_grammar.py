"""Classical compound grammar shared by search and archived proof validation."""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from elliottwaver.schemas.wave import Pattern

COMPOUND_PROOF = "COMPOUND_COMPONENT_SUBDIVISION"
COMPOUND_LABELS = {"WXY": ("W", "X", "Y"), "WXYXZ": ("W", "X1", "Y", "X2", "Z")}
COMBINATIONS = frozenset(COMPOUND_LABELS)


def compound_variants(pattern: Pattern) -> tuple[str, str]:
    if pattern == "WXY":
        return "DOUBLE_ZIGZAG", "DOUBLE_THREE"
    if pattern == "WXYXZ":
        return "TRIPLE_ZIGZAG", "TRIPLE_THREE"
    raise ValueError(f"unsupported compound template {pattern}")


def compound_profiles(
    pattern: Pattern, variant: str | None, legs: int
) -> tuple[tuple[tuple[Pattern, ...], ...], ...]:
    """Compatible action-component assignments, not independent per-leg unions."""
    zigzag: tuple[Pattern, ...] = ("ZIGZAG_ABC",)
    flat: tuple[Pattern, ...] = ("FLAT",)
    triangle: tuple[Pattern, ...] = ("TRIANGLE",)
    connector: tuple[Pattern, ...] = ("ZIGZAG_ABC", "FLAT", "WXY", "WXYXZ")
    final_connector = (*connector, "TRIANGLE")
    if pattern == "WXYXZ":
        action = flat if variant == "TRIPLE_THREE" else zigzag
        return ((action, connector, action, final_connector, action)[:legs],)
    if variant != "DOUBLE_THREE":
        return ((zigzag, final_connector, zigzag)[:legs],)
    return tuple(
        (w, final_connector, y)[:legs]
        for w, y in (
            (zigzag, flat),
            (flat, zigzag),
            (flat, flat),
            (zigzag, triangle),
            (flat, triangle),
        )
    )


def compound_triangle_slot(
    pattern: Pattern, leg_number: int, variant: str | None, geometry: str | None
) -> bool:
    return leg_number == (2 if pattern == "WXY" else 4) or (
        pattern == "WXY"
        and variant == "DOUBLE_THREE"
        and leg_number == 3
        and geometry != "EXPANDING_TRIANGLE"
    )


@lru_cache(maxsize=16)
def compound_triangle_profiles(
    pattern: Pattern, variant: str, leg_number: int
) -> tuple[tuple[tuple[Pattern, ...], ...], ...]:
    """Keep whole compound profiles that can independently prove this triangle role."""
    labels = COMPOUND_LABELS.get(pattern)
    if (
        labels is None
        or not 1 <= leg_number <= len(labels)
        or variant not in compound_variants(pattern)
        or not compound_triangle_slot(pattern, leg_number, variant, "CONTRACTING_TRIANGLE")
    ):
        return ()
    return tuple(
        tuple(("TRIANGLE",) if i == leg_number else allowed for i, allowed in enumerate(profile, 1))
        for profile in compound_profiles(pattern, variant, len(labels))
        if "TRIANGLE" in profile[leg_number - 1]
    )


def triangle_parent_slot(
    pattern: Pattern, leg_number: int, variant: str | None, stage: str, geometry: str | None
) -> bool | None:
    """Whether a triangle can be proved in an already identified parent leg."""
    if (pattern, leg_number) in {("IMPULSE", 4), ("ZIGZAG_ABC", 2), ("FLAT", 2)}:
        return True
    if pattern in COMBINATIONS:
        if not compound_triangle_slot(pattern, leg_number, variant, geometry):
            return False
        return True if stage == "COMPLETE" else None
    if pattern == "TRIANGLE":
        return (
            variant == "CONTRACTING_TRIANGLE"
            and leg_number in {3, 4, 5}
            and geometry in {"CONTRACTING_TRIANGLE", "BARRIER_TRIANGLE"}
        )
    return False
