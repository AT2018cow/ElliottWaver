"""Local extension interpretations form a DAG through the witnessed child counts."""

from collections.abc import Sequence
from itertools import combinations
from statistics import median

from elliottwaver.schemas.wave import ExtensionBracket, ExtensionWitness, StructureNode

EXTENSION_EVIDENCE_ID = "extension-local-proof-v1"


def extension_brackets(
    root: StructureNode, descendants: Sequence[StructureNode]
) -> tuple[ExtensionBracket, ...]:
    """Enumerate legal single- and two-leg brackets, with soft scale evidence.

    Merely long action legs are not extensions. A child must actually display its
    own five confirmed swings. Ratios help compare interpretations, but are not a
    separate hard filter. Each child can retain its own alternative brackets.
    A verified direct leg proves that child's own count. The child's tree
    can still be pending for a requested deeper, optional subdivision.
    """
    if root.pattern_type != "IMPULSE" or len(root.points) < 3:
        return ()
    expanded = {node.node_id: node for node in descendants}
    action_legs = (1, 3, 5)
    known_action_spans = {
        i: (
            abs(root.points[i].pivot.price - root.points[i - 1].pivot.price),
            root.points[i].pivot.index - root.points[i - 1].pivot.index,
        )
        for i in action_legs
        if i < len(root.points) - (root.stage != "COMPLETE")
    }
    witnesses = []
    for leg in root.child_links:
        number = leg.leg_number
        child = expanded.get(leg.child_node_id or "")
        if (
            number not in known_action_spans
            or child is None
            or leg.status != "VERIFIED"
            or leg.relative_degree is None
            or child.pattern_type != "IMPULSE"
            or child.status not in {"VERIFIED", "PENDING"}
            or child.stage != "COMPLETE"
            or len(child.points) != 6
            or (child.points[0], child.points[-1]) != tuple(root.points[number - 1 : number + 1])
            or (leg.left_id, leg.right_id) != (child.points[0].point_id, child.points[-1].point_id)
            or not child.rules
            or any(rule.status != "PASS" for rule in child.rules)
        ):
            continue
        points = [point.pivot for point in child.points]
        if any(point.state != "CONFIRMED" or point.confirmed_at is None for point in points):
            continue
        peers = [span for i, span in known_action_spans.items() if i != number]
        if not peers:
            continue
        price = median(abs(points[i].price - points[i - 1].price) for i in action_legs)
        bars = median(points[i].index - points[i - 1].index for i in action_legs)
        if min(price, bars, *(value for pair in peers for value in pair)) <= 0:
            continue
        known_at = max(
            *(point.confirmed_at for point in points),
            *(rule.known_at for rule in child.rules if rule.known_at is not None),
        )
        witnesses.append(
            ExtensionWitness(
                leg_number=number,
                child_node_id=child.node_id,
                price_ratio=price / median(p[0] for p in peers),
                bar_ratio=bars / median(p[1] for p in peers),
                known_at=known_at,
            )
        )
    witnesses.sort(key=lambda w: w.leg_number)
    return tuple(
        ExtensionBracket(witnesses=bracket)
        for cardinality in (1, 2)
        for bracket in combinations(witnesses, cardinality)
    )
