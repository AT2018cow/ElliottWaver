"""Group conditional references only on an exact, coexisting price-basis proof."""

from datetime import datetime
from fractions import Fraction
from functools import lru_cache
from math import isfinite

from elliottwaver.data.periods import bar_available
from elliottwaver.engine.period_evidence import compatible_source, pivot_matches
from elliottwaver.engine.rules import wave5_length_cap
from elliottwaver.engine.wave_timing import TimingClock
from elliottwaver.schemas.classical_guidance import (
    GuidelineAnchor,
    PeriodAnchorOrigin,
    PeriodTargetConfluence,
    ratio_price,
)
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import PivotPoint, WaveRelation

PERIOD_CONFLUENCE_ID = "wave-target-confluence-v1"


def attach_period_target_confluence(
    relations: tuple[WaveRelation, ...],
    lower: MarketDataBundle,
    upper: MarketDataBundle,
    *,
    atr: float,
    market_at: datetime,
    cutoff: datetime,
    live: bool,
) -> tuple[WaveRelation, ...]:
    """Compare W1 length and the proved W4 triangle only within their own W5 reading."""
    coordinate = lower.provenance.price_coordinate_id
    empty = tuple(
        row.model_copy(update={"target_confluence": None}) if row.target_confluence else row
        for row in relations
    )
    if (
        (upper.timeframe, lower.timeframe) != ("1w", "1d")
        or not compatible_source(upper, lower)
        or upper.provenance.price_coordinate_id != coordinate
        or not any(
            row.classical_guidance and row.classical_guidance.triangle_thrust for row in relations
        )
    ):
        return empty
    lower_last = len(lower.bars) - 1
    upper_last = len(upper.bars) - 1
    distance = max(0.5 * atr if isfinite(atr) else 0, 2 * lower.instrument.tick_size)
    raw_lower = {
        raw.bar_id: (bar, raw) for bar, raw in zip(lower.bars, lower.raw_bars, strict=True)
    }
    upper_ids = {bar.bar_id: i for i, bar in enumerate(upper.bars)}
    receipts = []
    for bar, raw in zip(upper.bars, upper.raw_bars, strict=True):
        if not bar.is_final or not raw.is_final or bar_available(bar, raw, False) > market_at:
            return empty
        at = bar_available(bar, raw, live)
        receipts.append(max(receipts[-1], at) if receipts else at)
    evaluation_at = receipts[-1]
    for bar, raw in zip(lower.bars, lower.raw_bars, strict=True):
        if not bar.is_final or not raw.is_final or bar_available(bar, raw, False) > market_at:
            return empty
        evaluation_at = max(evaluation_at, bar_available(bar, raw, live))
    if evaluation_at > cutoff:
        return empty
    clock = TimingClock(upper, upper_last, as_of=cutoff, market_at=market_at, live=live, gaps=())

    @lru_cache(maxsize=256)
    def origin(pivot: PivotPoint) -> PeriodAnchorOrigin | None:
        if not pivot_matches(pivot, upper) or pivot.confirmed_at is None:
            return None
        i = upper_ids.get(pivot.confirmed_bar_id)
        if i is None or i < pivot.index:
            return None
        anchor = GuidelineAnchor(
            bar_id=upper.raw_bars[pivot.index].bar_id,
            bar_index=pivot.index,
            price=pivot.price,
            known_at=max(pivot.confirmed_at, receipts[i]),
        )
        mapped = clock.date_anchor(anchor, pivot.kind)
        if mapped is None:
            return None
        _, raw_id, known = mapped
        pair = raw_lower.get(raw_id)
        if (
            pair is None
            or pair[1].end_at > market_at
            or getattr(pair[0], pivot.kind.lower()) != pivot.price
            or known > cutoff
        ):
            return None
        return PeriodAnchorOrigin(
            aggregate_bar_id=pivot.extreme_bar_id,
            source_bar_id=raw_id,
            source_end_at=pair[1].end_at,
            known_at=known,
        )

    def confluence(row: WaveRelation) -> PeriodTargetConfluence | None:
        guide, parent = row.classical_guidance, row.parent_evidence
        thrust = guide.triangle_thrust if guide else None
        if (
            thrust is None
            or thrust.state not in {"WAITING_BREAKOUT", "ACTIVE"}
            or thrust.observed_through_bar != lower_last
            or thrust.anchor.bar_index >= lower_last
            or thrust.known_at > cutoff
            or parent is None
            or parent.stage != "W5_DEVELOPING"
            or parent.timeframe != upper.timeframe
            or parent.price_coordinate_id != coordinate
            or (root := row.wave4_triangle_root()) is None
        ):
            return None
        zero, one, two, three, four = (w.pivot for w in parent.waves[:5])
        if not four.index < upper_last < four.index + 21:
            return None
        start, end, base = origin(zero), origin(one), origin(four)
        if (
            start is None
            or end is None
            or base is None
            or {start.source_bar_id, end.source_bar_id} & {point.bar_id for point in root.points}
            or (base.source_bar_id, four.price) != (thrust.anchor.bar_id, thrust.anchor.price)
        ):
            return None
        sign = 1 if parent.direction == "UP" else -1
        cap = wave5_length_cap(
            [p.price for p in (zero, one, two, three, four)], sign, exact_percentages=True
        )
        # Never show a price as prospective after any already-visible wick
        # reached it, even if the current close has returned inside the band.
        advance = max(
            sign * (bar.high if sign > 0 else bar.low)
            for bar in lower.bars[thrust.anchor.bar_index + 1 :]
        )

        def prospective(price: float) -> bool:
            return sign * price > advance and (cap is None or sign * (price - cap) <= 0)

        if not prospective(thrust.reference_price):
            return None
        matches = []
        for pct in (False, True):
            for ratio in (0.618, 1.0):
                price = ratio_price(four.price, zero.price, one.price, ratio, sign, pct=pct)
                gap = abs(Fraction(str(price)) - Fraction(str(thrust.reference_price)))
                if price > 0 and prospective(price) and gap <= Fraction(str(distance)):
                    matches.append((gap, pct, ratio, price))
        if not matches:
            return None
        _, pct, ratio, price = min(matches)
        return PeriodTargetConfluence(
            parent_relation_key=row.guidance_owner,
            child_node_id=root.node_id,
            coordinate_id=coordinate,
            parent_axis="PERCENTAGE" if pct else "POINTS",
            parent_ratio=ratio,
            parent_price=price,
            child_price=thrust.reference_price,
            parent_origins=(start, end, base),
            evaluated_parent_index=upper_last,
            evaluation_known_at=evaluation_at,
            max_distance=distance,
            known_at=max(
                thrust.known_at, start.known_at, end.known_at, base.known_at, evaluation_at
            ),
        )

    return tuple(
        row.model_copy(update={"target_confluence": item})
        if (item := confluence(row)) != row.target_confluence
        else row
        for row in relations
    )
