"""One-pass ATR ZigZag. An extreme is not known until a later reversal bar."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import numpy as np

from elliottwaver.data.periods import bar_available
from elliottwaver.schemas.market import Bar
from elliottwaver.schemas.wave import PivotPoint, ZigZagAmbiguityEvidence, ZigZagScaleConflict
from elliottwaver.util import digest

ZIGZAG_AMBIGUITY_ID = "zigzag-intrabar-evidence-v1"
ZIGZAG_AMBIGUITY_WARNING = "ZIGZAG_INTRABAR_AMBIGUITY"


@dataclass(frozen=True, slots=True)
class ZigZagConflict:
    bar_index: int
    kind: Literal["INITIAL_BOTH_DIRECTIONS", "EXTENSION_AND_REVERSAL"]
    scale: float
    known_at: datetime
    up_reference: int
    down_reference: int
    up_gate: float
    down_gate: float


@dataclass(frozen=True)
class ZigZagResult:
    confirmed: tuple[PivotPoint, ...]
    tip: PivotPoint | None
    ambiguous_bars: int = 0
    conflicts: tuple[ZigZagConflict, ...] = ()


def ambiguity_evidence(
    zigzags: Sequence[ZigZagResult], raw: Sequence[Bar], as_of: datetime
) -> tuple[ZigZagAmbiguityEvidence, ...]:
    """Merge scale tests by original bar, retaining when all inputs became visible."""
    grouped: dict[int, list[ZigZagConflict]] = defaultdict(list)
    for zigzag in zigzags:
        for conflict in zigzag.conflicts:
            if conflict.known_at <= as_of:
                grouped[conflict.bar_index].append(conflict)
    ids: dict[int, str] = {}

    def bar_id(index: int) -> str:
        if index not in ids:
            ids[index] = raw[index].bar_id
        return ids[index]

    return tuple(
        ZigZagAmbiguityEvidence(
            bar_index=index,
            bar_id=bar_id(index),
            bar_end_at=raw[index].end_at,
            known_at=max(row.known_at for row in rows),
            conflicts=tuple(
                ZigZagScaleConflict(
                    kind=row.kind,
                    scale=row.scale,
                    up_reference_bar_id=bar_id(row.up_reference),
                    down_reference_bar_id=bar_id(row.down_reference),
                    up_gate=row.up_gate,
                    down_gate=row.down_gate,
                )
                for row in sorted(rows, key=lambda row: row.scale)
            ),
        )
        for index, rows in sorted(grouped.items())
    )


def is_confirmed(point: PivotPoint, as_of: datetime) -> bool:
    return (
        point.state == "CONFIRMED"
        and point.confirmed_at is not None
        and point.extreme_at <= point.confirmed_at <= as_of
    )


def merged_confirmed(zigzags: Sequence[ZigZagResult], as_of: datetime) -> tuple[PivotPoint, ...]:
    """Promote observed pivots without equating distinct prices or same-bar high and low."""
    by_endpoint: dict[tuple, PivotPoint] = {}
    for zigzag in zigzags:
        for point in zigzag.confirmed:
            if not is_confirmed(point, as_of):
                continue
            key = (point.index, point.kind, point.extreme_bar_id, point.price)
            previous = by_endpoint.get(key)
            if previous is None or (point.confirmed_at, point.scale, point.pivot_id) < (
                previous.confirmed_at,
                previous.scale,
                previous.pivot_id,
            ):
                by_endpoint[key] = point
    return tuple(by_endpoint[key] for key in sorted(by_endpoint))


def extract(
    bars: Sequence[Bar],
    atr: Sequence[float],
    scale: float,
    tick_size: float = 0.01,
    *,
    prefix_availability: bool = False,
    receipt_bars: Sequence[Bar] | None = None,
    record_conflicts: bool = False,
) -> ZigZagResult:
    if scale <= 0 or tick_size <= 0 or not np.isfinite([scale, tick_size]).all():
        raise ValueError("scale and tick must be finite and positive")
    if len(bars) != len(atr):
        raise ValueError("ATR and bar lengths differ")
    start = next((i for i, value in enumerate(atr) if np.isfinite(value)), None)
    if start is None:
        return ZigZagResult((), None)
    pivots: list[PivotPoint] = []
    state = "INIT"
    lo = hi = start
    extreme = start
    ambiguous = 0
    conflicts: list[ZigZagConflict] = []
    available = (
        [bar_available(bar, raw, True) for bar, raw in zip(bars, receipt_bars, strict=True)]
        if receipt_bars is not None
        else [bar.usable_at for bar in bars]
    )
    if prefix_availability or receipt_bars is not None or record_conflicts:
        for i in range(1, len(available)):
            available[i] = max(available[i - 1], available[i])

    def threshold(i: int) -> float:
        return max(scale * float(atr[i]), 2 * tick_size)

    def pivot(i: int, kind: str, status: str, confirm: int | None = None) -> PivotPoint:
        price = bars[i].high if kind == "HIGH" else bars[i].low
        return PivotPoint(
            pivot_id=digest([bars[i].bar_id, kind, scale])[:24],
            index=i,
            extreme_bar_id=bars[i].bar_id,
            extreme_at=bars[i].start_at,
            confirmed_at=available[confirm] if confirm is not None else None,
            confirmed_bar_id=bars[confirm].bar_id if confirm is not None else None,
            price=price,
            kind=kind,
            state=status,
            scale=scale,
            threshold_at_extreme=threshold(i),
        )

    for i in range(start + 1, len(bars)):
        bar = bars[i]
        if not np.isfinite(atr[i]):
            raise ValueError("ATR has an internal invalid value")
        if state == "INIT":
            if bar.low < bars[lo].low:
                lo = i
            if bar.high > bars[hi].high:
                hi = i
            up_gate = bars[lo].low + threshold(lo) if lo < i else None
            down_gate = bars[hi].high - threshold(hi) if hi < i else None
            up = up_gate is not None and bar.close >= up_gate
            down = down_gate is not None and bar.close <= down_gate
            if up and down:
                ambiguous += 1
                if record_conflicts:
                    conflicts.append(
                        ZigZagConflict(
                            i,
                            "INITIAL_BOTH_DIRECTIONS",
                            scale,
                            available[i],
                            lo,
                            hi,
                            up_gate,
                            down_gate,
                        )
                    )
            elif up:
                pivots.append(pivot(lo, "LOW", "SEED", i))
                state, extreme = "UP", i
            elif down:
                pivots.append(pivot(hi, "HIGH", "SEED", i))
                state, extreme = "DOWN", i
        elif state == "UP":
            if bar.high > bars[extreme].high:
                if record_conflicts:
                    up_gate = bars[extreme].high
                    down_gate = up_gate - threshold(extreme)
                    if bar.low <= down_gate < bar.open <= up_gate:
                        conflicts.append(
                            ZigZagConflict(
                                i,
                                "EXTENSION_AND_REVERSAL",
                                scale,
                                available[i],
                                extreme,
                                extreme,
                                up_gate,
                                down_gate,
                            )
                        )
                extreme = i
            elif bar.close <= bars[extreme].high - threshold(extreme):
                pivots.append(pivot(extreme, "HIGH", "CONFIRMED", i))
                state, extreme = "DOWN", i
        else:
            if bar.low < bars[extreme].low:
                if record_conflicts:
                    down_gate = bars[extreme].low
                    up_gate = down_gate + threshold(extreme)
                    if down_gate <= bar.open < up_gate <= bar.high:
                        conflicts.append(
                            ZigZagConflict(
                                i,
                                "EXTENSION_AND_REVERSAL",
                                scale,
                                available[i],
                                extreme,
                                extreme,
                                up_gate,
                                down_gate,
                            )
                        )
                extreme = i
            elif bar.close >= bars[extreme].low + threshold(extreme):
                pivots.append(pivot(extreme, "LOW", "CONFIRMED", i))
                state, extreme = "UP", i
    tip = (
        pivot(extreme, "HIGH" if state == "UP" else "LOW", "DEVELOPING")
        if state != "INIT"
        else None
    )
    return ZigZagResult(tuple(pivots), tip, ambiguous, tuple(conflicts))
