"""Keep distinctly witnessed impulse counts available outside the ranked cards."""

from collections.abc import Sequence
from datetime import datetime
from typing import get_args

from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.schemas.classical_guidance import GuidelineId
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import (
    IMPULSE_DETAIL_LIMIT,
    IMPULSE_DETAIL_NODE_LIMIT,
    ImpulseDetail,
    WaveScenario,
    impulse_detail_clock,
    impulse_detail_root,
    impulse_fourth_excursion,
)

IMPULSE_DETAILS_ID = "qualified-impulse-details-v1"
_G17_ONLY = tuple(clause for clause in get_args(GuidelineId) if clause != "G17")


def retain_impulse_details(
    qualified: Sequence[WaveScenario],
    displayed: int,
    bundle: MarketDataBundle,
    *,
    as_of: datetime,
    market_at: datetime,
    live: bool,
    include_g17: bool,
) -> tuple[tuple[ImpulseDetail, ...], int]:
    # A count already displayed is available through its own card. Reserve
    # detail space for structurally different evidence, not near duplicates.
    shown_spans = {
        (root.points[0].bar_id, root.points[-1].bar_id)
        for row in qualified[:displayed]
        if (root := impulse_detail_root(row.structure)) is not None
    }
    eligible = []
    for rank in range(displayed + 1, len(qualified) + 1):
        row = qualified[rank - 1]
        root = impulse_detail_root(row.structure)
        if root is None:
            continue
        tree = row.structure
        excursion = impulse_fourth_excursion(root)
        has_excursion = bool(
            excursion
            and any(
                leg.leg_number == 4
                and leg.child_node_id == excursion
                and leg.status == "VERIFIED"
                and leg.relative_degree is not None
                for leg in root.child_links
            )
        )
        if (excursion and not has_excursion) or not (root.extension_brackets or has_excursion):
            continue
        known = impulse_detail_clock(tree)
        if known > as_of:
            continue
        owned = {w.child_node_id for bracket in root.extension_brackets for w in bracket.witnesses}
        nested = any(node.node_id in owned and node.extension_brackets for node in tree.nodes)
        multiple = any(len(bracket.witnesses) == 2 for bracket in root.extension_brackets)
        span = (root.points[0].bar_id, root.points[-1].bar_id)
        order = (not has_excursion, not nested, not multiple, span not in shown_spans, rank)
        eligible.append((order, rank, row, known))

    used = 0
    details = []
    for _, rank, row, known in sorted(eligible, key=lambda candidate: candidate[0]):
        tree = row.structure
        size = sum(1 for _ in tree.all_proof_nodes())
        if used + size > IMPULSE_DETAIL_NODE_LIMIT:
            continue
        targets = multiples = ()
        if include_g17:
            guidance = build_classical_guidance(
                row,
                bundle,
                as_of=as_of,
                market_at=market_at,
                live=live,
                disabled=_G17_ONLY,
            )
            targets = tuple(t for t in guidance.targets if t.golden_section is not None)
            multiples = guidance.multiples
        details.append(
            ImpulseDetail(
                scenario_id=row.scenario_id,
                qualified_rank=rank,
                structure=tree,
                known_at=max(
                    (known, *(t.known_at for t in targets), *(m.known_at for m in multiples))
                ),
                golden_sections=targets,
                ratio_multiples=multiples,
            )
        )
        used += size
        if len(details) == IMPULSE_DETAIL_LIMIT:
            break
    return tuple(sorted(details, key=lambda detail: detail.qualified_rank)), len(eligible)
