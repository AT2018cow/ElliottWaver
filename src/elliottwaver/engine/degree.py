"""Legacy degree buckets and classical duration/structure evidence."""

from bisect import bisect_left
from collections.abc import Iterable, Sequence
from datetime import datetime
from itertools import accumulate

from elliottwaver.data.calendar import week_key
from elliottwaver.data.periods import bar_available
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.engine.zigzag import is_confirmed
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import (
    Degree,
    DegreeEstimate,
    PivotPoint,
    RelativeDegree,
    StructureNode,
    WaveStructure,
)

CLASSICAL_DEGREES: tuple[Degree, ...] = (
    "SUBMINUETTE",
    "MINUETTE",
    "MINUTE",
    "MINOR",
    "INTERMEDIATE",
    "PRIMARY",
    "CYCLE",
    "SUPERCYCLE",
    "GRAND_SUPERCYCLE",
)
DEGREE_RANK = {degree: rank for rank, degree in enumerate(CLASSICAL_DEGREES, 1)}
DEGREE_EVIDENCE_ID = "session-span-hint-v1"
_SESSION_BANDS: tuple[tuple[int, Degree], ...] = (
    (5, "MINUTE"),
    (60, "MINOR"),
    (250, "INTERMEDIATE"),
    (1250, "PRIMARY"),
    (2500, "CYCLE"),
    (12500, "SUPERCYCLE"),
)


def session_span_label(session_count: int, *, trading_minutes: float | None = None) -> Degree:
    """Named project bands for display, never canonical durations or rules."""
    if trading_minutes is not None and session_count == 1:
        return "SUBMINUETTE" if trading_minutes <= 60 else "MINUETTE"
    return next(
        (label for upper, label in _SESSION_BANDS if session_count <= upper), "GRAND_SUPERCYCLE"
    )


class DegreeEstimator:
    """Audit a span against the visible, aligned source and its exchange sessions."""

    def __init__(self, bundle: MarketDataBundle, *, live: bool):
        self.bundle = bundle
        self.gaps = proof_gap_times(bundle)
        self.session_index = {day: i for i, day in enumerate(bundle.sessions)}
        self.intraday = bundle.timeframe.endswith("m")
        self.minutes = (
            tuple(
                accumulate(
                    ((b.end_at - b.start_at).total_seconds() / 60 for b in bundle.bars), initial=0.0
                )
            )
            if self.intraday
            else ()
        )
        self.week_ids = (
            {week_key(bar.session_date, bundle.instrument.week_start) for bar in bundle.bars}
            if bundle.timeframe == "1w" and not bundle.expected_bar_starts
            else None
        )
        self.available = tuple(
            bar_available(bar, raw, live)
            for bar, raw in zip(bundle.bars, bundle.raw_bars, strict=True)
        )

    def estimate(
        self, start: PivotPoint, end: PivotPoint, as_of: datetime
    ) -> DegreeEstimate | None:
        bundle = self.bundle
        i, j = start.index, end.index
        if not (0 <= i < j < len(bundle.bars) and is_confirmed(start, as_of)):
            return None
        confirmed_end = is_confirmed(end, as_of)
        if not confirmed_end and (end.state != "DEVELOPING" or end.extreme_at > as_of):
            return None
        first, last = bundle.bars[i], bundle.bars[j]
        raw_first, raw_last = bundle.raw_bars[i], bundle.raw_bars[j]
        if (
            start.extreme_bar_id != first.bar_id
            or end.extreme_bar_id != last.bar_id
            or start.extreme_at != first.start_at
            or end.extreme_at != last.start_at
            or start.price != getattr(first, start.kind.lower())
            or end.price != getattr(last, end.kind.lower())
            or raw_first.session_date != first.session_date
            or raw_last.session_date != last.session_date
        ):
            return None
        level_i = self.session_index.get(first.session_date)
        level_j = self.session_index.get(last.session_date)
        if level_i is None or level_j is None or level_i > level_j:
            return None
        gap = bisect_left(self.gaps, first.start_at)
        if gap < len(self.gaps) and self.gaps[gap] < last.end_at:
            return None
        grid = bundle.expected_bar_starts
        if self.intraday and (not grid or grid[0] > first.start_at or grid[-1] < last.start_at):
            return None
        if self.week_ids is not None and any(
            week_key(day, bundle.instrument.week_start) not in self.week_ids
            for day in bundle.sessions[level_i : level_j + 1]
        ):
            return None
        observed = max(self.available[i : j + 1])
        known_at = max(observed, start.confirmed_at, end.confirmed_at if confirmed_end else as_of)
        if known_at > as_of:
            return None
        count = level_j - level_i + 1
        traded = self.minutes[j + 1] - self.minutes[i + 1] if self.minutes else None
        return DegreeEstimate(
            label=session_span_label(count, trading_minutes=traded),
            timeframe=bundle.timeframe,
            anchor_status="CONFIRMED" if confirmed_end else "DEVELOPING",
            start_session=first.session_date,
            end_session=last.session_date,
            bar_steps=j - i,
            session_count=count,
            trading_minutes=traded,
            endpoint_bar_ids=(raw_first.bar_id, raw_last.bar_id),
            price_coordinate_id=bundle.provenance.price_coordinate_id,
            calendar_version=bundle.provenance.calendar_version,
            known_at=known_at,
        )


def proof_witness_at(
    pivots: Iterable[PivotPoint] = (),
    *,
    nodes: Sequence[StructureNode] = (),
    containing_witness_at: datetime | None = None,
) -> datetime | None:
    times = [p.confirmed_at for p in pivots if p.confirmed_at is not None]
    if containing_witness_at is not None:
        times.append(containing_witness_at)
    for node in nodes:
        times.extend(p.pivot.confirmed_at for p in node.points if p.pivot.confirmed_at is not None)
        times.extend(r.known_at for r in node.rules if r.known_at is not None)
    return max(times, default=None)


def relative_degree_witness(
    pivots: Iterable[PivotPoint],
    *,
    structure: WaveStructure | None = None,
    containing_witness_at: datetime | None = None,
) -> RelativeDegree | None:
    """Clock a step which the caller has already proved by position and endpoints."""
    stamp = proof_witness_at(
        pivots,
        nodes=structure.nodes if structure is not None else (),
        containing_witness_at=containing_witness_at,
    )
    return RelativeDegree(known_at=stamp) if stamp is not None else None


def wave_degree(points: Sequence[PivotPoint], timeframe: str) -> Degree:
    """Unchanged heuristic used only by the released legacy analysis modes."""
    if len(points) < 2:
        return "UNKNOWN"
    span = points[-1].index - points[0].index
    if timeframe == "1w":
        thresholds = (13, 52, 260, 520)
    elif timeframe == "1d":
        thresholds = (60, 250, 1000, 2500)
    elif timeframe.endswith("m"):
        thresholds = (100, 500, 2000, 4000)
    else:
        return "UNKNOWN"
    if span <= thresholds[0]:
        return "MINOR"
    if span <= thresholds[1]:
        return "INTERMEDIATE"
    if span <= thresholds[2]:
        return "PRIMARY"
    if span <= thresholds[3]:
        return "CYCLE"
    return "SUPERCYCLE"
