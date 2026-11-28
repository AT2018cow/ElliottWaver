"""Observe a proved wave-4 triangle against its own time-varying B–D rail."""

from bisect import bisect_right
from collections.abc import Callable
from datetime import datetime

from elliottwaver.data.periods import bar_available
from elliottwaver.schemas.classical_guidance import (
    GuidelineChannel,
    GuidelineTarget,
    TriangleThrust,
    TriangleThrustEvent,
)
from elliottwaver.schemas.market import MarketDataBundle

TRIANGLE_THRUST_ID = "triangle-thrust-v1"


def observe_triangle_thrust(
    target: GuidelineTarget,
    rail: GuidelineChannel,
    bundle: MarketDataBundle,
    price_at: Callable[[int], float | None],
    *,
    as_of: datetime,
    confirmed_end: datetime,
    visible_count: int,
    gap_times: tuple[datetime, ...],
    received_at: tuple[datetime, ...] = (),
    relation_key: str | None = None,
    child_node_id: str | None = None,
) -> TriangleThrust:
    """Retain first evidence, never use a newer rail quote to rescore an older bar."""
    sign = 1 if target.direction == "UP" else -1
    tick = bundle.instrument.tick_size
    anchor, reference = target.anchor, target.price
    bars, originals = bundle.bars, bundle.raw_bars
    events = []
    state = "RAIL_UNAVAILABLE"
    through = anchor.bar_index
    missing = None
    breakout = touched = extended = terminal = False
    prefix_at = target.known_at
    gap_index = bisect_right(gap_times, bars[anchor.bar_index].start_at)
    gap = gap_times[gap_index] if gap_index < len(gap_times) else None

    def usable_threshold(price: float | None) -> bool:
        return (
            price is not None
            and sign * (price - anchor.price) >= tick
            and sign * (reference - price) >= tick
        )

    def record(kind, index, threshold, field, value):
        raw = originals[index]
        events.append(
            TriangleThrustEvent(
                kind=kind,
                bar_id=raw.bar_id,
                bar_index=index,
                bar_end_at=raw.end_at,
                known_at=prefix_at,
                price_field=field,
                threshold=threshold,
                observed_price=value,
            )
        )

    for index in range(anchor.bar_index + 1, min(len(bars), target.expires_after_bar)):
        bar, raw = bars[index], originals[index]
        if index >= visible_count:
            if bar.end_at <= as_of:
                missing = bar.start_at
            break
        if gap is not None and gap <= bar.start_at:
            missing = gap
            break
        through = index
        prefix_at = max(
            prefix_at,
            received_at[index] if received_at else bar_available(bar, raw, False),
        )
        if bar.end_at < confirmed_end:
            continue
        verified_range = bar.range_source == raw.range_source == "OHLC"
        if not verified_range:
            # The close alone cannot exclude an earlier reference touch or
            # E breach. Keep prior evidence but do not bridge this range.
            missing = bar.start_at
            through = index - 1
            break
        favorable, adverse = ("HIGH", "LOW") if sign > 0 else ("LOW", "HIGH")
        good = getattr(bar, favorable.lower())
        bad = getattr(bar, adverse.lower())
        reference_touch = sign * (good - reference) >= 0
        if sign * (bad - anchor.price) < 0:
            # Before a first breakout, an E breach ends the count even if the
            # bar later closes outside the rail. After a breakout, same-bar
            # wicks alone do not place the first target touch before the exit.
            if breakout and not touched and reference_touch:
                record("REFERENCE_TOUCH", index, reference, favorable, good)
                state = "AMBIGUOUS"
            else:
                state = "STAGE_EXIT"
            record("E_EXIT", index, anchor.price, adverse, bad)
            terminal = True
            break
        if not breakout:
            threshold = price_at(index)
            state = "WAITING_BREAKOUT" if usable_threshold(threshold) else "RAIL_UNAVAILABLE"
            if state != "WAITING_BREAKOUT" or sign * (bar.close - threshold) <= 0:
                continue
            record("BREAKOUT", index, threshold, "CLOSE", bar.close)
            breakout = True
            state = "ACTIVE"
            # A wick on the breakout bar may precede the confirming close.
            reference_touch = sign * (bar.close - reference) >= 0
            favorable, good = "CLOSE", bar.close
        if not touched and reference_touch:
            record("REFERENCE_TOUCH", index, reference, favorable, good)
            touched = True
            state = "REFERENCE_TOUCHED"
        if not extended and touched and sign * (bar.close - reference) > 0:
            record("EXTENSION_CLOSE", index, reference, "CLOSE", bar.close)
            extended = True
            state = "EXTENSION_POSSIBLE"

    if not terminal:
        if missing is not None:
            state = "INCOMPLETE"
        elif visible_count - 1 >= target.expires_after_bar:
            state = "EXPIRED"
    return TriangleThrust(
        parent_node_id=target.parent_node_id,
        parent_relation_key=relation_key,
        child_node_id=child_node_id,
        rail_id=rail.channel_id,
        reference_group=target.group,
        coordinate_id=rail.coordinate_id,
        direction=target.direction,
        state=state,
        anchor=anchor,
        reference_price=reference,
        known_at=target.known_at,
        expires_after_bar=target.expires_after_bar,
        observed_through_bar=through,
        current_rail_price=price_at(through),
        missing_from=missing,
        events=tuple(events),
    )
