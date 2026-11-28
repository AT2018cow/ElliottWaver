"""Stable interpretation identities, apart from the evidence receipt or display rank."""

from collections.abc import Sequence

from elliottwaver.schemas.index_plan import PlanStructureEvidence, PlanSubdivisionFact
from elliottwaver.schemas.wave import StructureNode, WaveParentOption, WaveStructure
from elliottwaver.util import digest

CLASSICAL_HISTORY_ID = "classical-history-continuity-v2"


def _proved_nodes(structure: WaveStructure | None) -> dict[tuple[str, ...], StructureNode]:
    if structure is None or structure.version != "classical_structure_v1" or not structure.nodes:
        return {}
    by_id = {node.node_id: node for node in structure.nodes}
    logical = {}
    pending = [((), structure.root_id, frozenset())]
    while pending:
        path, node_id, lineage = pending.pop()
        if node_id in lineage or (node := by_id.get(node_id)) is None:
            continue
        logical[path] = node
        for link in node.child_links:
            if link.status == "VERIFIED" and link.child_node_id:
                pending.append(
                    (
                        (*path, link.wave_label),
                        link.child_node_id,
                        lineage | {node_id},
                    )
                )
    return logical


def _subtype(node: StructureNode) -> tuple:
    return (
        node.variant,
        node.diagonal_geometry,
        node.diagonal_role,
        node.diagonal_subdivision,
        node.fifth_ending,
    )


def classical_root_subtype(structure: WaveStructure | None) -> tuple | None:
    root = structure and next(
        (node for node in structure.nodes if node.node_id == structure.root_id), None
    )
    return _subtype(root) if root is not None else None


def _core(node: StructureNode) -> tuple:
    return (
        node.pattern_type,
        node.direction,
        node.stage,
        [(point.bar_id, point.pivot.kind) for point in node.points],
    )


def classical_partition(structure: WaveStructure | None) -> dict[tuple[str, ...], str]:
    """Key proved subdivisions by their labelled path and original endpoint bars."""
    logical = {}
    for path, node in _proved_nodes(structure).items():
        if path:
            *first, endpoints = _core(node)
            logical[path] = digest([*first, *_subtype(node), endpoints])[:24]
    return logical


def classical_partition_conflict(
    earlier: WaveStructure | None, latest: WaveStructure | None
) -> tuple[str, ...] | None:
    """Locate a change to a known count, not the first proof of an attribute."""
    a, b = _proved_nodes(earlier), _proved_nodes(latest)
    for path in sorted(a.keys() & b.keys()):
        if (path and _core(a[path]) != _core(b[path])) or any(
            x is not None and y is not None and x != y
            for x, y in zip(_subtype(a[path]), _subtype(b[path]), strict=True)
        ):
            return path
    return None


def classical_roles(options: Sequence[WaveParentOption]) -> frozenset[tuple]:
    return frozenset(
        (
            item.parent_pattern,
            item.leg_number,
            item.parent_direction or "",
            item.diagonal_role or "",
        )
        for item in options
        if item.status == "VERIFIED"
    )


def plan_structure_evidence(
    count_key: str | None,
    variant: str | None,
    structure: WaveStructure | None,
    options: Sequence[WaveParentOption],
) -> PlanStructureEvidence | None:
    nodes = _proved_nodes(structure)
    if not count_key or not nodes:
        return None
    return PlanStructureEvidence(
        count_key=count_key,
        variant=variant,
        subdivisions=tuple(
            PlanSubdivisionFact(
                leg_path=path,
                partition_id=digest(_core(node)) if path else None,
                subtype=_subtype(node),
            )
            for path, node in sorted(nodes.items())
        ),
        parent_roles=tuple(sorted(digest(role) for role in classical_roles(options))),
    )


def compare_plan_structure(
    earlier: PlanStructureEvidence,
    latest: PlanStructureEvidence,
) -> tuple[bool, bool]:
    """Return compatibility and whether the latest report retains all prior facts."""
    if earlier.count_key != latest.count_key:
        return False, False
    a = {node.leg_path: node for node in earlier.subdivisions}
    b = {node.leg_path: node for node in latest.subdivisions}
    prior_roles, new_roles = set(earlier.parent_roles), set(latest.parent_roles)
    if not (prior_roles <= new_roles or new_roles <= prior_roles):
        return False, False
    retains = a.keys() <= b.keys() and prior_roles <= new_roles
    properties = [(earlier.variant, latest.variant)]
    for path in a.keys() & b.keys():
        if a[path].partition_id != b[path].partition_id:
            return False, False
        properties.extend(zip(a[path].subtype, b[path].subtype, strict=True))
    for old, new in properties:
        if old is not None:
            if new is not None and old != new:
                return False, False
            retains &= new is not None
    return True, retains
