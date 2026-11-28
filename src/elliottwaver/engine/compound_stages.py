"""Retain bounded, separately witnessed compound phases outside the ranked cards."""

from collections import defaultdict
from collections.abc import Sequence

from elliottwaver.compound_grammar import COMPOUND_PROOF
from elliottwaver.schemas.wave import (
    COMPOUND_STAGE_DETAIL_LIMIT,
    COMPOUND_STAGE_NODE_LIMIT,
    CompoundStageDetail,
    WaveScenario,
    compound_prefix_key,
)

COMPOUND_STAGE_DETAILS_ID = "qualified-compound-stages-v1"
_PHASES = {("WXYXZ", "X2_DEVELOPING"), ("WXYXZ", "Z_DEVELOPING"), ("WXYXZ", "COMPLETE")}


def retain_compound_stages(
    qualified: Sequence[WaveScenario],
) -> tuple[tuple[CompoundStageDetail, ...], int]:
    # One primary witness per exact set of points. An independently verified
    # reading beats the same outline, but cannot replace a different phase.
    distinct = {}
    for rank, row in enumerate(qualified, 1):
        if (row.pattern_type, row.stage) not in _PHASES | {("WXY", "COMPLETE")}:
            continue
        tree = row.structure
        if tree is None or not tree.nodes or tree.status == "REJECTED":
            continue
        root = tree.nodes[0]
        key = row.pattern_type, row.stage, compound_prefix_key(root.points)
        pending = not any(r.rule_id == COMPOUND_PROOF and r.status == "PASS" for r in root.rules)
        if key not in distinct or (pending, rank) < distinct[key][:2]:
            distinct[key] = pending, rank, row

    closures = {key[2]: entry for key, entry in distinct.items() if key[0] == "WXY"}
    by_stage = defaultdict(list)
    eligible = set()
    for (pattern, stage, points), (_, rank, row) in distinct.items():
        if pattern != "WXYXZ":
            continue
        paired = closures.get(points[:4]) if stage == "X2_DEVELOPING" else None
        choices = ((paired[1], paired[2]), (rank, row)) if paired else ((rank, row),)
        eligible.update(alt.scenario_id for _, alt in choices)
        by_stage[stage].append((not paired, rank, choices))

    # Give each observed phase a turn, so near-identical X2 paths cannot use
    # the entire detail section. A shared-prefix pair is charged atomically.
    stages = tuple(sorted(by_stage))
    for groups in by_stage.values():
        groups.sort(key=lambda row: (row[0], row[1]))
    kept = {}
    used = 0
    for i in range(max(map(len, by_stage.values()), default=0)):
        for stage in stages:
            if i >= len(by_stage[stage]):
                continue
            _, _, choices = by_stage[stage][i]
            fresh = [(rank, row) for rank, row in choices if row.scenario_id not in kept]
            size = sum(1 for _, row in fresh for _ in row.structure.all_proof_nodes())
            if (
                len(kept) + len(fresh) > COMPOUND_STAGE_DETAIL_LIMIT
                or used + size > COMPOUND_STAGE_NODE_LIMIT
            ):
                continue
            for rank, row in fresh:
                kept[row.scenario_id] = CompoundStageDetail(
                    scenario_id=row.scenario_id,
                    qualified_rank=rank,
                    structure=row.structure,
                )
            used += size
        if len(kept) == COMPOUND_STAGE_DETAIL_LIMIT or used == COMPOUND_STAGE_NODE_LIMIT:
            break
    return tuple(sorted(kept.values(), key=lambda row: row.qualified_rank)), len(eligible)
