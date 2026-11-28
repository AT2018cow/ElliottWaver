"""The implemented template registry; unsupported patterns are never auto-renamed."""

from dataclasses import dataclass
from functools import lru_cache

from elliottwaver.compound_grammar import (
    COMBINATIONS as COMBINATIONS,
)
from elliottwaver.compound_grammar import (
    COMPOUND_LABELS,
    triangle_parent_slot,
)
from elliottwaver.compound_grammar import (
    compound_profiles as compound_profiles,
)
from elliottwaver.compound_grammar import (
    compound_variants as compound_variants,
)
from elliottwaver.schemas.wave import DiagonalRole, Pattern


@dataclass(frozen=True)
class PatternTemplate:
    name: Pattern
    labels: tuple[str, ...]
    developing_stages: dict[int, str]
    complete_points: int


IMPULSE = PatternTemplate(
    "IMPULSE",
    ("0", "1", "2", "3", "4", "5"),
    {2: "W2_DEVELOPING", 3: "W3_DEVELOPING", 4: "W4_DEVELOPING", 5: "W5_DEVELOPING"},
    6,
)
ZIGZAG = PatternTemplate(
    "ZIGZAG_ABC",
    ("0", "A", "B", "C"),
    {2: "B_DEVELOPING", 3: "C_DEVELOPING"},
    4,
)
TRIANGLE = PatternTemplate(
    "TRIANGLE",
    ("0", "A", "B", "C", "D", "E"),
    {2: "B_DEVELOPING", 3: "C_DEVELOPING", 4: "D_DEVELOPING", 5: "E_DEVELOPING"},
    6,
)
FLAT = PatternTemplate(
    "FLAT",
    ("0", "A", "B", "C"),
    {2: "B_DEVELOPING", 3: "C_DEVELOPING"},
    4,
)
DIAGONAL = PatternTemplate(
    "DIAGONAL",
    ("0", "1", "2", "3", "4", "5"),
    {2: "W2_DEVELOPING", 3: "W3_DEVELOPING", 4: "W4_DEVELOPING", 5: "W5_DEVELOPING"},
    6,
)
WXY = PatternTemplate(
    "WXY",
    ("0", *COMPOUND_LABELS["WXY"]),
    {2: "X_DEVELOPING", 3: "Y_DEVELOPING"},
    4,
)
TEMPLATES = (IMPULSE, ZIGZAG, TRIANGLE, FLAT, DIAGONAL, WXY)
WXYXZ = PatternTemplate(
    "WXYXZ",
    ("0", *COMPOUND_LABELS["WXYXZ"]),
    {2: "X1_DEVELOPING", 3: "Y_DEVELOPING", 4: "X2_DEVELOPING", 5: "Z_DEVELOPING"},
    6,
)
CLASSICAL_TEMPLATES = (*TEMPLATES, WXYXZ)
TRIANGLE_PLACEMENT_ID = "triangle-final-connector-grammar-v1"


@dataclass(frozen=True)
class ParentSlot:
    """One entry of a root-to-leaf placement, using one-based wave numbers."""

    pattern: Pattern
    leg_number: int
    variant: str | None = None
    stage: str = "COMPLETE"


ParentPath = tuple[ParentSlot, ...]


def grammar_path(path: ParentPath) -> ParentPath:
    """Keep all combination ancestors plus the operative direct placement.

    Non-combination ancestors outside the immediate parent do not alter the
    current child grammar. Their independently witnessed trees remain distinct.
    """
    return (*[slot for slot in path[:-1] if slot.pattern in COMBINATIONS], *path[-1:])


def diagonal_role_at(path: ParentPath) -> DiagonalRole | None:
    if not path:
        return None
    slot = path[-1]
    placement = slot.pattern, slot.leg_number
    if placement in {("IMPULSE", 1), ("ZIGZAG_ABC", 1)}:
        return "LEADING"
    if placement not in {("IMPULSE", 5), ("ZIGZAG_ABC", 3), ("FLAT", 3)}:
        return None
    return None if _blocks_ending_diagonal(path[:-1]) else "ENDING"


def _blocks_ending_diagonal(path: ParentPath) -> bool:
    return any(
        slot.pattern in COMBINATIONS
        and (slot.stage != "COMPLETE" or slot.leg_number != (3 if slot.pattern == "WXY" else 5))
        for slot in path
    )


def diagonal_profiles(
    role: DiagonalRole | None, legs: int
) -> tuple[tuple[tuple[Pattern, ...], ...], ...]:
    zigzag: tuple[Pattern, ...] = ("ZIGZAG_ABC",)
    motive: tuple[Pattern, ...] = ("IMPULSE",)
    threes = (zigzag,) * legs
    mixed = tuple(motive if index % 2 == 0 else zigzag for index in range(legs))
    return (threes,) if role == "ENDING" else (threes, mixed)


def diagonal_min_intervals(role: DiagonalRole | None) -> int:
    """A 5–3–5 leg needs 13 intervals; a simple impulse needs at least five."""
    return 65 if role == "ENDING" else 41


def triangle_placement(path: ParentPath, geometry: str | None) -> bool | None:
    if not path:
        return None
    slot = path[-1]
    return triangle_parent_slot(slot.pattern, slot.leg_number, slot.variant, slot.stage, geometry)


_MOTIVE = ("IMPULSE", "DIAGONAL")
_CORRECTION = ("ZIGZAG_ABC", "FLAT", "WXY")
_WITH_TRIANGLE = (*_CORRECTION, "TRIANGLE")
# Four legs are three-wave corrections. A rare E-leg nested triangle is
# permitted only as a provisional parent link; parents.py never marks it VERIFIED.
_TRIANGLE_LEG = ("ZIGZAG_ABC", "FLAT", "WXY")
_CHILD_TEMPLATES: dict[Pattern, tuple[tuple[Pattern, ...], ...]] = {
    "IMPULSE": (_MOTIVE, _CORRECTION, ("IMPULSE",), _WITH_TRIANGLE, _MOTIVE),
    "ZIGZAG_ABC": (_MOTIVE, _WITH_TRIANGLE, _MOTIVE),
    "FLAT": (_CORRECTION, _WITH_TRIANGLE, _MOTIVE),
    "TRIANGLE": (*(_TRIANGLE_LEG,) * 4, (*_TRIANGLE_LEG, "TRIANGLE")),
    "WXY": (("ZIGZAG_ABC",), _WITH_TRIANGLE, ("ZIGZAG_ABC",)),
}


def allowed_child_templates_advanced(
    parent: Pattern, leg_index: int, variant: str | None = None
) -> tuple[Pattern, ...]:
    """Advanced profiles: WXY combinations and diagonal 3-3-3-3-3/5-3-5-3-5."""
    if parent == "WXY" and variant != "DOUBLE_ZIGZAG":
        return (
            (
                ("ZIGZAG_ABC", "FLAT"),
                ("ZIGZAG_ABC", "FLAT", "TRIANGLE", "WXY"),
                ("ZIGZAG_ABC", "FLAT", "TRIANGLE"),
            )[leg_index]
            if 0 <= leg_index < 3
            else ()
        )
    if parent == "DIAGONAL":
        if not 0 <= leg_index < 5:
            return ()
        # Ending diagonals are 3-3-3-3-3. Leading diagonals accept both the
        # classic 3-3-3-3-3 and the 5-3-5-3-5 subdivision.
        if variant == "LEADING_DIAGONAL" and leg_index in {0, 2, 4}:
            return (*_MOTIVE, *_CORRECTION)
        return _CORRECTION
    return allowed_child_templates(parent, leg_index)


def allowed_child_templates(parent: Pattern, leg_index: int) -> tuple[Pattern, ...]:
    """Return the templates for a direct child, indexed from the first parent leg.

    The endpoint-only DIAGONAL does not identify the leading or ending subtype,
    so its internal legs have no certification profile.
    """
    positions = _CHILD_TEMPLATES.get(parent)
    if positions is None or not 0 <= leg_index < len(positions):
        return ()
    return positions[leg_index]


def allowed_child_templates_classical(slot: ParentSlot) -> tuple[Pattern, ...]:
    index = slot.leg_number - 1
    if slot.pattern in COMBINATIONS:
        if index not in range(3 if slot.pattern == "WXY" else 5):
            return ()
        sequences = compound_profiles(slot.pattern, slot.variant, index + 1)
        return tuple(dict.fromkeys(name for profile in sequences for name in profile[index]))
    if slot.pattern == "TRIANGLE":
        return ("ZIGZAG_ABC", "WXY", "WXYXZ") + (
            ("TRIANGLE",) if slot.variant == "CONTRACTING_TRIANGLE" and index in {2, 3, 4} else ()
        )
    if slot.pattern == "DIAGONAL":
        return ("ZIGZAG_ABC",)
    allowed = allowed_child_templates_advanced(slot.pattern, index, slot.variant)
    return (*allowed, "WXYXZ") if "WXY" in allowed else allowed


def running_flat_placement(path: ParentPath) -> bool | None:
    """Running flats follow the classical flat grammar, including compound role.

    Frequency or adjoining strength is not a new hard placement rule.
    A missing parent is not itself evidence for or against the intrinsic shape.
    """
    return "FLAT" in allowed_child_templates_classical(path[-1]) if path else None


@lru_cache(maxsize=512)
def interval_grammar(path: ParentPath) -> tuple:
    """Observable grammar state, without the identity of a particular parent tree.

    During descent the direct slot becomes an ancestor. Only a non-final or
    unfinished combination can then affect the new direct slot's rules. Use the
    original path when emitting proof nodes, even for equivalent rule states.
    """
    return (
        bool(path),
        diagonal_role_at(path),
        tuple(
            triangle_placement(path, variant)
            for variant in (None, "CONTRACTING_TRIANGLE", "BARRIER_TRIANGLE", "EXPANDING_TRIANGLE")
        ),
        running_flat_placement(path),
        bool(path and path[-1].pattern == "TRIANGLE"),
        _blocks_ending_diagonal(path),
    )


_CORRECTION_POSITIONS = {
    ("IMPULSE", "2"),
    ("IMPULSE", "4"),
    ("ZIGZAG_ABC", "B"),
    ("FLAT", "B"),
    ("TRIANGLE", "B"),
    ("TRIANGLE", "D"),
    ("WXY", "X"),
    ("WXY", "Y"),
}
_DIAGONAL_POSITIONS = {
    ("IMPULSE", "1"),
    ("IMPULSE", "3"),
    ("IMPULSE", "5"),
    ("ZIGZAG_ABC", "A"),
    ("ZIGZAG_ABC", "C"),
    ("FLAT", "A"),
    ("FLAT", "C"),
    ("WXY", "W"),
    ("WXY", "Y"),
}
VARIANT_PARENT_POSITIONS: dict[str, set[tuple[Pattern, str]]] = {
    "REGULAR_FLAT": _CORRECTION_POSITIONS,
    "EXPANDED_FLAT": _CORRECTION_POSITIONS,
    "RUNNING_FLAT": {
        ("IMPULSE", "2"),
        ("ZIGZAG_ABC", "B"),
        ("FLAT", "B"),
        ("WXY", "X"),
    },
    "BARRIER_TRIANGLE": {
        ("IMPULSE", "4"),
        ("ZIGZAG_ABC", "B"),
        ("FLAT", "B"),
        ("WXY", "X"),
        ("WXY", "Y"),
    },
    "CONTRACTING_DIAGONAL": _DIAGONAL_POSITIONS,
    "EXPANDING_DIAGONAL": _DIAGONAL_POSITIONS,
    "LEADING_DIAGONAL": {
        ("IMPULSE", "1"),
        ("ZIGZAG_ABC", "A"),
    },
    "ENDING_DIAGONAL": {
        ("IMPULSE", "5"),
        ("ZIGZAG_ABC", "C"),
        ("FLAT", "C"),
    },
    "TRUNCATED_FIFTH": {
        ("IMPULSE", "5"),
        ("ZIGZAG_ABC", "C"),
        ("FLAT", "C"),
        ("WXY", "Y"),
    },
    "DOUBLE_ZIGZAG": _CORRECTION_POSITIONS,
    "DOUBLE_THREE": _CORRECTION_POSITIONS,
}


def variant_allowed_in_parent(
    variant: str | None,
    parent_pattern: Pattern | None,
    parent_wave_label: str | None,
) -> bool:
    """Check the parent-position matrix; unknown parents keep generic geometry."""
    if variant is None:
        return True
    if parent_pattern is None or parent_wave_label is None:
        return True
    positions = VARIANT_PARENT_POSITIONS.get(variant)
    if positions is None:
        return True
    return (parent_pattern, parent_wave_label) in positions
