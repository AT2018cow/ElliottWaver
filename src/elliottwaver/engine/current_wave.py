"""Read the frozen ranked pool without spending the search budget again."""

from collections import defaultdict
from collections.abc import Sequence

from elliottwaver.engine.structure_identity import classical_partition_conflict, classical_roles
from elliottwaver.engine.templates import CLASSICAL_TEMPLATES
from elliottwaver.schemas.wave import WaveScenario
from elliottwaver.schemas.wave_evidence import CountAssessment, HorizonReading

TEMPLATES = {t.name: t for t in CLASSICAL_TEMPLATES}


def root_of(row):
    tree = row.structure
    return next((n for n in tree.nodes if n.node_id == tree.root_id), None) if tree else None


def pivot_identity(point):
    return (point.bar_id, point.raw_confirmation_bar_id, point.pivot.kind, point.pivot.price)


def confirmed_prefix(root):
    return tuple(pivot_identity(p) for p in root.points if p.pivot.state != "DEVELOPING")


def valid_labels(root):
    template = TEMPLATES.get(root.pattern_type)
    if not template:
        return False
    labels = tuple(link.wave_label for link in root.child_links)
    return labels == template.labels[1 : len(root.points)] and (
        len(root.points) == template.complete_points
        if root.stage == "COMPLETE"
        else template.developing_stages.get(len(root.points) - 1) == root.stage
    )


class Extensions:
    """Only count proved extensions. A shared price alone is never a link."""

    def __init__(self, rows: Sequence[WaveScenario], verified, zigzags=()):
        self.next_pivots = {}
        self.children = {}
        for zigzag in zigzags:
            for a, b in zip(zigzag.confirmed, zigzag.confirmed[1:], strict=False):
                self.next_pivots[a.scale, a.index, a.kind] = b.index
        self.prefix = defaultdict(list)
        self.by_start = defaultdict(list)
        for row in rows:
            root = root_of(row)
            if not root or not valid_labels(root) or root.status == "REJECTED":
                continue
            points = confirmed_prefix(root)
            if len(points) < 2 or not all(verified(p) for p in root.points[: len(points)]):
                continue
            self.children[row.scenario_id] = root
            if root.status == "VERIFIED":
                self.by_start[points[0]].append(row)
            for n in range(2, len(points)):
                if root.child_links[n - 1].status == "VERIFIED":
                    self.prefix[row.pattern_type, row.pattern_direction, points[:n]].append(row)

    def successors(self, row):
        root = root_of(row)
        if not root or not valid_labels(root):
            return ()
        points = confirmed_prefix(root)
        if not points:
            return ()
        complete = row.stage == "COMPLETE"
        options = (
            self.by_start[points[-1]]
            if complete
            else self.prefix[row.pattern_type, row.pattern_direction, points]
        )
        roles = classical_roles(row.parent_options)
        parents = {
            (p.parent_key, p.leg_number) for p in row.parent_options if p.status == "VERIFIED"
        }
        result = []
        for other in options:
            if other.scenario_id == row.scenario_id or not set(row.discovered_scales).intersection(
                other.discovered_scales
            ):
                continue
            if complete:
                if not any(
                    a.status == b.status == "VERIFIED"
                    and a.relation == b.relation == "EXACT_LEG"
                    and a.parent_key == b.parent_key
                    and a.leg_number + 1 == b.leg_number
                    for a in row.parent_options
                    for b in other.parent_options
                ):
                    continue
            elif (
                roles != classical_roles(other.parent_options)
                or (
                    parents
                    and parents.isdisjoint(
                        (p.parent_key, p.leg_number)
                        for p in other.parent_options
                        if p.status == "VERIFIED"
                    )
                )
                or classical_partition_conflict(row.structure, other.structure) is not None
            ):
                continue
            start = root.points[len(points) - 1].pivot
            following = (
                self.children[other.scenario_id].points[1 if complete else len(points)].pivot
            )
            if not any(
                self.next_pivots.get((scale, start.index, start.kind), following.index)
                == following.index
                for scale in set(row.discovered_scales).intersection(other.discovered_scales)
            ):
                continue
            result.append(other.scenario_id)
        return tuple(result)

    def through(self, row, successors):
        root = root_of(row)
        n = len(confirmed_prefix(root))
        if not successors:
            return root.points[n - 1].pivot.index
        # Only claim the common verified prefix across tied legal successors.
        start = 1 if row.stage == "COMPLETE" else n
        last = root.points[n - 1].pivot.index
        for i in range(start, min(len(self.children[k].points) for k in successors)):
            nodes = [self.children[k] for k in successors]
            if any(
                t.points[i].pivot.state != "CONFIRMED" or t.child_links[i - 1].status != "VERIFIED"
                for t in nodes
            ):
                break
            if len({pivot_identity(t.points[i]) for t in nodes}) != 1:
                break
            last = nodes[0].points[i].pivot.index
        return last


def selection_key(row: CountAssessment, horizon: int):
    usable = [level for level in row.levels if level.witness]

    def priority(level):
        band = next(b for b in level.distances if b.sessions == horizon)
        return ({"ADVANCE": 0, "CURRENT_EVIDENCE": 1}.get(level.role, 2), band.tier)

    role, band = min(map(priority, usable))
    return (
        role,
        not row.successors,
        row.proof != "VERIFIED",
        band,
        -row.quality,
        row.rank,
        row.structure_key,
    )


def representatives(rows: Sequence[CountAssessment], horizon: int, limited: bool) -> HorizonReading:
    eligible = [r for r in rows if r.near and r.tier in {"OBSERVABLE", "BOUNDARY"}]
    ordered = sorted(eligible, key=lambda r: selection_key(r, horizon))
    sides = {}
    for row in ordered:
        sides.setdefault(row.advance, row)
    selected = list(sides.values())
    direction = "UNKNOWN"
    if not selected:
        reason = "NO_ELIGIBLE_COUNT"
    elif limited:
        reason = "SEARCH_LIMITED"
    elif len(selected) > 1:
        reason = "UNRESOLVED_COMPETITION"
    elif selected[0].tier == "BOUNDARY":
        reason = "BOUNDARY_ONLY"
    elif not any(item.witness and item.role == "ADVANCE" for item in selected[0].levels):
        reason = "CURRENT_ONLY"
    elif selected[0].proof != "VERIFIED" or selected[0].advance == "UNKNOWN":
        reason = "PROOF_PENDING"
    else:
        reason = "SINGLE_DIRECTION"
        direction = selected[0].advance
    return HorizonReading(
        sessions=horizon,
        representatives=tuple(r.scenario_id for r in selected),
        direction=direction,
        reason=reason,
    )
