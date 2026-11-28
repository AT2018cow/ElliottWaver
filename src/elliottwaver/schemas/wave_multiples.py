"""Registered same-count measurements. Reference ratios are not hard filters."""

from datetime import datetime
from typing import TYPE_CHECKING

from elliottwaver.schemas.classical_guidance import GuidelineAnchor, WaveMultiple
from elliottwaver.util import digest

if TYPE_CHECKING:
    from elliottwaver.schemas.wave import StructureNode


def multiple_node_eligible(root: "StructureNode") -> bool:
    return (
        root.stage == "COMPLETE"
        and root.pattern_type in {"IMPULSE", "ZIGZAG_ABC", "FLAT", "TRIANGLE", "WXY", "WXYXZ"}
        and root.status in {"VERIFIED", "PENDING"}
        and bool(root.rules)
        and all(r.status == "PASS" for r in root.rules)
        and all(
            p.pivot.state == "CONFIRMED" and p.pivot.confirmed_at is not None for p in root.points
        )
        and (root.status == "VERIFIED" or root.pattern_type in {"IMPULSE", "ZIGZAG_ABC", "FLAT"})
    )


def multiple_evidence_floor(root: "StructureNode") -> datetime:
    stamps = [p.pivot.confirmed_at for p in root.points]
    stamps.extend(r.known_at for r in root.rules if r.known_at is not None)
    if root.pattern_type in {"TRIANGLE", "WXY", "WXYXZ"} or root.variant == "RUNNING_FLAT":
        stamps.extend(
            leg.relative_degree.known_at
            for leg in root.child_links
            if leg.status == "VERIFIED" and leg.relative_degree is not None
        )
    return max(stamps)


def extension_clocks_at(root: "StructureNode", known_at: datetime) -> dict[int, datetime]:
    edges = {
        (leg.leg_number, leg.child_node_id): leg.relative_degree.known_at
        for leg in root.child_links
        if leg.status == "VERIFIED" and leg.relative_degree is not None
    }
    visible = {}
    for group in root.extension_brackets:
        stamps = []
        for w in group.witnesses:
            step = edges.get((w.leg_number, w.child_node_id))
            if step is None or max(w.known_at, step) > known_at:
                break
            stamps.append(max(w.known_at, step))
        else:
            for w in group.witnesses:
                stamp = max(stamps)
                visible[w.leg_number] = min(visible.get(w.leg_number, stamp), stamp)
    return visible


def wave_multiples(
    root: "StructureNode",
    refs: tuple[GuidelineAnchor, ...],
    owner: str,
    *,
    known_at: datetime,
    extension_legs: frozenset[int] = frozenset(),
) -> tuple[WaveMultiple, ...]:
    """Calculate only relationships suited to this particular proved partition."""
    if not multiple_node_eligible(root) or len(refs) != len(root.points):
        return ()
    pattern, variant = root.pattern_type, root.variant
    impulse_ratios = (0.382, 0.618, 1.0, 1.618, 2.618)
    zigzag_ratios = (0.618, 1.0, 1.618)
    axes = ("POINTS",)
    if pattern == "IMPULSE" and len(refs) == 6:
        axes = ("POINTS", "PERCENTAGE")
        specs = [
            ("wave3_vs_wave1", (0, 1, 2, 3), impulse_ratios),
            ("wave5_vs_wave1", (0, 1, 4, 5), impulse_ratios),
            ("wave5_vs_wave3", (2, 3, 4, 5), impulse_ratios),
            ("wave4_vs_wave2_net", (1, 2, 3, 4), (0.618, 1.0, 1.618)),
        ]
        if 1 in extension_legs:
            specs.append(("net_3_to_5_vs_extended_1", (0, 1, 2, 5), impulse_ratios))
        if 5 in extension_legs:
            specs.append(("extended_5_vs_net_0_to_3", (0, 3, 4, 5), (1.618,)))
        if 5 not in extension_legs or 3 in extension_legs:
            specs.append(("ordinary_5_vs_net_0_to_3", (0, 3, 4, 5), (0.382, 0.618)))
    elif pattern == "ZIGZAG_ABC":
        specs = [("zigzag_c_vs_a", (0, 1, 2, 3), zigzag_ratios)]
    elif pattern == "FLAT":
        specs = (
            [("expanded_flat_c_vs_a", (0, 1, 2, 3), (1.618, 2.618))]
            if variant == "EXPANDED_FLAT"
            else [
                (
                    {
                        "RUNNING_FLAT": "running_flat_c_vs_a",
                        "REGULAR_FLAT": "regular_flat_c_vs_a",
                    }.get(variant, "unclassified_flat_c_vs_a"),
                    (0, 1, 2, 3),
                    (1.0,) if variant == "REGULAR_FLAT" else (),
                )
            ]
        )
        specs.append(
            (
                "flat_b_vs_a",
                (0, 1, 1, 2),
                {
                    "REGULAR_FLAT": (1.0,),
                    "RUNNING_FLAT": (1.236, 1.382),
                    "EXPANDED_FLAT": (1.236, 1.382),
                }.get(variant, ()),
            )
        )
    elif pattern == "TRIANGLE" and variant in {
        "CONTRACTING_TRIANGLE",
        "BARRIER_TRIANGLE",
        "EXPANDING_TRIANGLE",
    }:
        ratios = (1.618,) if variant == "EXPANDING_TRIANGLE" else (0.618,)
        specs = [
            ("triangle_c_vs_a", (0, 1, 2, 3), ratios),
            ("triangle_d_vs_b", (1, 2, 3, 4), ratios),
            ("triangle_e_vs_c", (2, 3, 4, 5), ratios),
        ]
    elif variant in {"DOUBLE_ZIGZAG", "TRIPLE_ZIGZAG", "DOUBLE_THREE", "TRIPLE_THREE"}:
        style = "zigzag" if variant.endswith("ZIGZAG") else "three"
        ratios = zigzag_ratios if style == "zigzag" else (0.618, 1.0)
        specs = [(f"{style}_y_vs_w", (0, 1, 2, 3), ratios)]
        if pattern == "WXYXZ":
            specs.append((f"{style}_z_vs_y", (2, 3, 4, 5), ratios))
    else:
        return ()
    rows = []
    for method, indices, ratios in specs:
        if len(refs) <= max(indices):
            continue
        a, b, c, d = (refs[i] for i in indices)
        if (b.price - a.price) * (d.price - c.price) * (-1 if method == "flat_b_vs_a" else 1) <= 0:
            continue
        source = digest([owner, a.bar_id, b.bar_id])[:16]
        for axis in axes:
            rows.append(
                WaveMultiple(
                    method=method,
                    axis=axis,
                    base=(a, b),
                    compared=(c, d),
                    references=ratios,
                    source_group=source,
                    known_at=max(known_at, a.known_at, b.known_at, c.known_at, d.known_at),
                )
            )
    return tuple(rows)


def verify_wave_multiples(
    root: "StructureNode | None",
    rows: tuple[WaveMultiple, ...],
    owner: str,
    *,
    context_at: datetime | None = None,
) -> None:
    if not rows:
        return
    if root is None or not multiple_node_eligible(root):
        raise ValueError("wave multiples require a completed proof of their own partition")
    known = rows[0].known_at
    points = {p.pivot.index: p for p in root.points}
    anchors = {}
    for row in rows:
        for anchor in (*row.base, *row.compared):
            point = points.get(anchor.bar_index)
            if (
                point is None
                or anchor.bar_id != point.bar_id
                or anchor.price != point.pivot.price
                or anchor.known_at < point.pivot.confirmed_at
                or (point.pivot.index in anchors and anchors[point.pivot.index] != anchor)
            ):
                raise ValueError("wave multiple anchors do not match the count's original bars")
            anchors[point.pivot.index] = anchor
    floor = multiple_evidence_floor(root)
    if context_at is not None:
        floor = max(floor, context_at)
    if known < floor:
        raise ValueError("wave multiple precedes its structural evidence")
    refs = tuple(
        anchors.get(p.pivot.index)
        or GuidelineAnchor(
            bar_id=p.bar_id,
            bar_index=p.pivot.index,
            price=p.pivot.price,
            known_at=p.pivot.confirmed_at,
        )
        for p in root.points
    )
    if rows != wave_multiples(
        root,
        refs,
        owner,
        known_at=known,
        extension_legs=frozenset(extension_clocks_at(root, known)),
    ):
        raise ValueError("wave multiple does not match registered ratios for this partition")
