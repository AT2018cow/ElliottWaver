"""Compare only observable levels of two live interpretations in one frozen input."""

from bisect import bisect_right
from collections import defaultdict

from elliottwaver.schemas.comparison import BranchEvent, Consequence, RoleContrast
from elliottwaver.util import digest

EXITS = {"INVALIDATION", "STAGE_EXIT"}
ACTIVE = {"OBSERVABLE", "BOUNDARY"}


def group(c):
    return c.coordinate_id, c.side, c.op[0]


def threshold(c):
    return (c.price if c.op[0] == ">" else -c.price, len(c.op) == 1)


def implies(a, b):
    return group(a) == group(b) and threshold(a) >= threshold(b)


class ConditionIndex:
    """Sorted by increasing strength, strict after inclusive at the same price."""

    def __init__(self, levels):
        buckets = defaultdict(list)
        for level in levels:
            buckets[group(level.condition)].append(level)
        self.sorted = {}
        for key, items in buckets.items():
            ordered = sorted(items, key=lambda x: (threshold(x.condition), x.level_id))
            self.sorted[key] = ([threshold(x.condition) for x in ordered], ordered)

    def implied(self, condition):
        keys, items = self.sorted.get(group(condition), ((), ()))
        return items[: bisect_right(keys, threshold(condition))]


def effect(owner, anchor, index):
    items = index.implied(anchor.condition)
    exact = any(threshold(x.condition) == threshold(anchor.condition) for x in items)
    return Consequence(
        scenario_id=owner.scenario_id,
        levels=tuple(x.level_id for x in items),
        relation="EXACT" if exact else "IMPLIED" if items else "UNKNOWN",
    ), {x.role for x in items}


def outcomes(a, b):
    if not a or not b:
        return "ONE_SIDED"
    if ("ADVANCE" in a and b & EXITS and not a & EXITS and "ADVANCE" not in b) or (
        "ADVANCE" in b and a & EXITS and not b & EXITS and "ADVANCE" not in a
    ):
        return "OPPOSITE"
    return "COMMON" if a == b else "DIFFERENT"


def enabled(row, start):
    if row.tier not in ACTIVE or row.remaining_bars == 0:
        return []
    return [x for x in row.levels if x.witness and x.condition.active_from <= start]


def same_pivot(a, b):
    return bool(
        a.endpoint
        and b.endpoint
        and (a.endpoint.extreme, a.endpoint.confirmation)
        == (b.endpoint.extreme, b.endpoint.confirmation)
    )


def first_event(rows, reading, periods):
    if not reading.representatives or len(periods) < reading.sessions:
        return None
    subject = next(r for r in rows if r.scenario_id == reading.representatives[0])
    start = periods[0].start_at
    own = enabled(subject, start)
    if not own:
        return None
    index = ConditionIndex(own)
    best = None
    key = None
    for other in rows:
        if other.scenario_id == subject.scenario_id:
            continue
        levels = enabled(other, start)
        if not levels:
            continue
        match = same_pivot(subject, other)
        alternative = ConditionIndex(levels)
        n = min(
            [reading.sessions]
            + [r.remaining_bars for r in (subject, other) if r.remaining_bars is not None]
        )
        for anchor in own + levels:
            a, u = effect(subject, anchor, index)
            b, v = effect(other, anchor, alternative)
            kind = outcomes(u, v)
            if not (match or other.near or kind in ("OPPOSITE", "DIFFERENT")):
                continue
            if (
                kind == "ONE_SIDED"
                and subject.structure_key == other.structure_key
                and subject.advance == other.advance
            ):
                continue
            distance = next(d for d in anchor.distances if d.sessions == reading.sessions)
            direct = "EXACT" == a.relation == b.relation
            priority = (
                ("OPPOSITE", "DIFFERENT", "ONE_SIDED", "COMMON").index(kind),
                not other.near,
                not match,
                not direct,
                distance.tier,
                abs(distance.percent),
                other.rank,
                anchor.level_id,
            )
            if key is None or priority < key:
                key = priority
                best = dict(
                    anchor=anchor.level_id,
                    sessions=reading.sessions,
                    starts=start,
                    ends=periods[n - 1].end_at,
                    effects=(a, b),
                    kind=kind,
                    reason="NEAR" if other.near else "SAME_WITNESS" if match else "CONFLICT",
                    direct=direct,
                    far=distance.tier == 1,
                )
    if best:
        return BranchEvent(event_id=digest(best), **best)
    return None


def static_contrasts(rows):
    """Find exact opposing roles even when the primary lacks successor evidence."""
    if not rows:
        return ()
    first = min(rows, key=lambda r: r.rank)
    if first.tier == "ENDED":
        return ()
    own = {(group(x.condition), threshold(x.condition)): x for x in first.levels if x.witness}
    pairs = []
    for other in sorted(rows, key=lambda r: r.rank):
        if other.rank == first.rank or other.tier == "ENDED":
            continue
        for x in other.levels:
            y = own.get((group(x.condition), threshold(x.condition)))
            if y and x.witness and outcomes({x.role}, {y.role}) == "OPPOSITE":
                pairs.append(
                    RoleContrast(
                        left=first.scenario_id,
                        right=other.scenario_id,
                        left_level=y.level_id,
                        right_level=x.level_id,
                        enabled=first.tier in ACTIVE and other.tier in ACTIVE,
                    )
                )
    return tuple(pairs)
