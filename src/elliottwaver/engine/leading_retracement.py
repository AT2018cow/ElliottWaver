"""Find an independent leading/zigzag pair without replacing the ranked count."""

from collections.abc import MutableMapping, Sequence
from datetime import datetime

from elliottwaver.engine.component_bounds import component_floor
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.engine.hierarchical import IntervalMatch, match_interval
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.templates import ParentSlot, diagonal_min_intervals
from elliottwaver.engine.zigzag import ZigZagResult
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import LeadingWave2Evidence, WaveScenario

LEADING_WAVE2_EVIDENCE_ID = "leading-wave2-alternate-proof-v1"
# Scope optional local rechecks within the original shared expansion budget.
_LEG_PAIR_MAX_EXPANSIONS = 192
_DETAIL_PASS_MAX_EXPANSIONS = 384


def attach_leading_wave2_evidence(
    scenarios: Sequence[WaveScenario],
    bundle: MarketDataBundle,
    zigzags: Sequence[ZigZagResult],
    as_of: datetime,
    budget: SearchBudget,
    cache: MutableMapping[tuple, IntervalMatch],
    gaps: tuple[datetime, ...],
) -> tuple[WaveScenario, ...]:
    if budget.expansions >= budget.limit:
        return tuple(scenarios)
    capacity = budget.component_capacity(zigzags, as_of)
    available = min(_DETAIL_PASS_MAX_EXPANSIONS, budget.limit - budget.expansions)
    kept = []
    attempts = {}
    for row in scenarios:
        tree = row.structure
        if (
            row.pattern_type != "IMPULSE"
            or len(row.completed_waves) < 3
            or tree is None
            or tree.leading_wave2_pair() is not None
        ):
            kept.append(row)
            continue
        zero, one, two = points = tuple(w.pivot for w in row.completed_waves[:3])
        if capacity.transitions(zero.index, one.index) < diagonal_min_intervals(
            "LEADING"
        ) or capacity.transitions(one.index, two.index) < component_floor("ZIGZAG_ABC"):
            kept.append(row)
            continue
        key = points, row.stage, row.variant
        if key not in attempts:
            work = budget.proof_slice(min(_LEG_PAIR_MAX_EXPANSIONS, available))
            attempts[key] = None
            parts = []
            for leg, pattern in ((1, "DIAGONAL"), (2, "ZIGZAG_ABC")):
                if work.expansions >= work.limit:
                    break
                match = match_interval(
                    points[leg - 1],
                    points[leg],
                    (pattern,),
                    bundle.bars,
                    zigzags,
                    as_of=as_of,
                    depth=2,
                    required_layers=2,
                    budget=work,
                    tick_size=bundle.instrument.tick_size,
                    coordinate_id=bundle.provenance.price_coordinate_id,
                    timeframe=bundle.timeframe,
                    raw_bars=bundle.raw_bars,
                    interval_cache=cache,
                    classical=True,
                    gaps=gaps,
                    parent_path=(ParentSlot("IMPULSE", leg, row.variant, row.stage),),
                )
                if match.status != "VERIFIED" or match.search_limited or match.structure is None:
                    break
                parts.append(match.structure)
            budget.charge_proof_slice(work)
            available -= work.expansions
            if len(parts) == 2:
                known = proof_witness_at(
                    points, nodes=tuple(n for t in parts for n in t.all_proof_nodes())
                )
                if known is not None and known <= as_of:
                    attempts[key] = LeadingWave2Evidence(
                        wave1=parts[0], wave2=parts[1], known_at=known
                    )
        if (evidence := attempts[key]) is not None:
            scoped = tree.model_copy(update={"leading_wave2_evidence": evidence})
            if scoped.leading_wave2_pair() is not None:
                row = row.model_copy(update={"structure": scoped})
        kept.append(row)
    return tuple(kept)
