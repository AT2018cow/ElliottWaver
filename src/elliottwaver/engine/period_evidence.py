"""Shared price and receipt requirements for cross-period leg evidence."""

from collections.abc import Sequence
from datetime import datetime
from math import isclose

from elliottwaver.compound_grammar import COMBINATIONS, COMPOUND_PROOF, compound_variants
from elliottwaver.data.periods import bar_available
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.schemas.market import Bar, MarketDataBundle
from elliottwaver.schemas.wave import PivotPoint, WaveScenario, WaveStructure

PERIOD_EVIDENCE_ID = "cross-period-span-evidence-v1"
PRICE_MISMATCH = "PRICE_COORDINATE_MISMATCH"
SOURCE_MISMATCH = "PERIOD_SOURCE_MISMATCH"
PERIOD_INPUT_GAP = "INCOMPLETE_DATA"
PIVOT_MISMATCH = "PERIOD_PIVOT_MISMATCH"
COMPOUND_PARENT_PENDING = "COMPOUND_PARENT_PROOF_PENDING: 父级复合调整组件尚未证实"


def compatible_source(parent: MarketDataBundle, child: MarketDataBundle) -> bool:
    def identity(bundle):
        instrument, source = bundle.instrument, bundle.provenance
        return (
            instrument.market,
            instrument.canonical_symbol,
            instrument.currency,
            instrument.instrument_id,
            instrument.identity_verified,
            source.provider,
            source.feed,
            source.adjustment,
            source.asset_id,
        )

    return identity(parent) == identity(child)


def pivot_matches(pivot: PivotPoint, bundle: MarketDataBundle) -> bool:
    if not 0 <= pivot.index < len(bundle.bars):
        return False
    bar = bundle.bars[pivot.index]
    return (
        pivot.extreme_bar_id == bar.bar_id
        and pivot.extreme_at == bar.start_at
        and pivot.price == getattr(bar, pivot.kind.lower())
    )


def structure_matches(
    structure: WaveStructure, bundle: MarketDataBundle, pivots: tuple[PivotPoint, ...]
) -> bool:
    root = next((node for node in structure.nodes if node.node_id == structure.root_id), None)
    if root is None or tuple(point.pivot for point in root.points) != pivots:
        return False
    return all(
        point.price_coordinate_id == bundle.provenance.price_coordinate_id
        and pivot_matches(point.pivot, bundle)
        and point.bar_id == bundle.raw_bars[point.pivot.index].bar_id
        for node in structure.all_proof_nodes()
        for point in node.points
    )


def compound_parent_witness(
    parent: WaveScenario, bundle: MarketDataBundle, cutoff: datetime, *, live: bool
) -> datetime | None:
    """Only a witnessed compound partition can assign named cross-period roles."""
    tree = parent.structure
    if (
        parent.pattern_type not in COMBINATIONS
        or parent.stage != "COMPLETE"
        or parent.variant not in compound_variants(parent.pattern_type)
        or tree is None
        or tree.version != "classical_structure_v1"
        or tree.status != "VERIFIED"
        or not tree.nodes
    ):
        return None
    root = tree.nodes[0]
    if (
        root.node_id != tree.root_id
        or root.status != "VERIFIED"
        or (root.pattern_type, root.variant, root.stage)
        != (parent.pattern_type, parent.variant, parent.stage)
        or not any(
            rule.rule_id == COMPOUND_PROOF and rule.status == "PASS" and rule.known_at is not None
            for rule in root.rules
        )
    ):
        return None
    pivots = tuple(wave.pivot for wave in parent.completed_waves)
    market_at = min(bundle.as_of, cutoff)
    if not (
        structure_matches(tree, bundle, pivots)
        and tree.proof_clock_within(market_at, cutoff, live=live)
    ):
        return None
    known_at = proof_witness_at(pivots, nodes=tree.nodes)
    return known_at if known_at is not None and known_at <= cutoff else None


def ohlc(bar: Bar) -> tuple[float, float, float, float]:
    return bar.open, bar.high, bar.low, bar.close


def adjusted_prices_match(measured: tuple, reference: tuple, scale: float) -> bool:
    return all(
        isclose(value * scale, expected, rel_tol=1e-9, abs_tol=1e-10)
        for value, expected in zip(measured, reference, strict=True)
    )


def period_price_proof(
    parent: MarketDataBundle,
    child: MarketDataBundle,
    index: int,
    rows: Sequence[int],
    *,
    aligned: Sequence[Bar],
    scale: float,
    as_of: datetime,
    live: bool,
) -> tuple[str | None, datetime | None]:
    """Verify a complete parent bar on both untouched raw and analysis prices."""
    if not rows:
        return PERIOD_INPUT_GAP, None
    parent_bar, original = parent.bars[index], parent.raw_bars[index]
    known_at = max(
        bar_available(parent_bar, original, live),
        *(bar_available(child.bars[i], child.raw_bars[i], live) for i in rows),
    )
    if known_at > as_of:
        return PERIOD_INPUT_GAP, None

    def aggregate(series):
        return (
            series[rows[0]].open,
            max(series[i].high for i in rows),
            min(series[i].low for i in rows),
            series[rows[-1]].close,
        )

    if aggregate(child.raw_bars) != ohlc(original):
        return PRICE_MISMATCH, None
    if not adjusted_prices_match(aggregate(aligned), ohlc(parent_bar), scale):
        return PRICE_MISMATCH, None
    return None, known_at
