"""Recompute each historical prefix; future outcomes are attached afterwards."""

from collections.abc import Iterator
from datetime import date, datetime
from itertools import islice

from elliottwaver.data.calendar import load_calendar, session_date_at
from elliottwaver.evaluation.session_grid import SessionEvidence, calendar_slots
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService


def _scoped_intraday_requests(
    bundle: MarketDataBundle,
    start: date | None,
    start_bar_end_at: datetime | None,
    end: date | None,
    step: int,
    allow_gaps: bool,
    grid_counts: dict[str, int | str] | None,
) -> Iterator[AnalysisRequest]:
    if len(bundle.raw_bars) < 60:
        return
    instrument = bundle.instrument
    warmup = bundle.raw_bars[59]
    first = max(warmup.session_date, start or date.min)
    last = min(
        session_date_at(instrument, bundle.as_of), bundle.provenance.requested_end, end or date.max
    )
    if first > last:
        return
    calendar = load_calendar(instrument, first, last)
    buffer = bundle.provenance.nominal_session_delay_minutes
    clock = "FROZEN_NOMINAL_DELAY" if buffer is not None else "ARCHIVED_EXPECTED_GRID_ONLY"
    evidence = SessionEvidence(bundle)

    def eligible():
        for slot in calendar_slots(calendar, first, last, bundle.timeframe, buffer):
            if slot.start is None or slot.end is None:
                continue
            if slot.start < warmup.start_at or (start_bar_end_at and slot.end < start_bar_end_at):
                continue
            if buffer is None and slot.start not in evidence.archived_starts:
                continue
            known = evidence.observe(slot)
            if known.status != "SLOT_NOT_DUE":
                yield slot, known

    stats = grid_counts if grid_counts is not None else {}
    stats.update(
        policy=clock,
        eligible=0,
        sampled=0,
        priced=0,
        verified_empty=0,
        missing=0,
        insufficient_prefix=0,
        unverified_sessions=sum(first <= day <= last for day in calendar.unverified_sessions),
    )
    for ordinal, (slot, known) in enumerate(eligible()):
        stats["eligible"] += 1
        if ordinal % step:
            continue
        stats["sampled"] += 1
        if known.status != "PRICED":
            stats["verified_empty" if known.status == "VERIFIED_NO_TRADE" else "missing"] += 1
            continue
        cutoff, closed = known.available, slot.end
        assert cutoff is not None and closed is not None
        prefix = (
            None
            for a, r in zip(bundle.bars, bundle.raw_bars, strict=True)
            if a.end_at <= closed and max(a.usable_at, r.usable_at) <= cutoff
        )
        if sum(1 for _ in islice(prefix, 60)) < 60:
            stats["insufficient_prefix"] += 1
            continue
        stats["priced"] += 1
        yield AnalysisRequest(
            symbol=instrument.canonical_symbol,
            as_of=cutoff,
            end=slot.day,
            bar_end_at=closed,
            mode="FROZEN_DATA_REPLAY",
            timeframe=bundle.timeframe,
            allow_gaps=allow_gaps,
        )


def replay_requests(
    bundle: MarketDataBundle,
    *,
    start: date | None = None,
    start_bar_end_at: datetime | None = None,
    end: date | None = None,
    step: int = 1,
    allow_gaps: bool = False,
    grid_counts: dict[str, int | str] | None = None,
) -> Iterator[AnalysisRequest]:
    if step < 1:
        raise ValueError("replay step must be positive")
    if bundle.instrument.scoped_us_calendar and bundle.timeframe.endswith("m"):
        yield from _scoped_intraday_requests(
            bundle, start, start_bar_end_at, end, step, allow_gaps, grid_counts
        )
        return
    eligible = [
        (bar, raw)
        for i, (bar, raw) in enumerate(zip(bundle.bars, bundle.raw_bars, strict=True))
        if i >= 59
        and (start is None or bar.session_date >= start)
        and (start_bar_end_at is None or bar.end_at >= start_bar_end_at)
        and (end is None or bar.session_date <= end)
    ]
    for bar, raw in eligible[::step]:
        cutoff = max(bar.usable_at, raw.usable_at)
        if not (bar.is_final and raw.is_final) or cutoff > bundle.as_of:
            # Preserve sampling phase and do not substitute an earlier, available slot.
            continue
        yield AnalysisRequest(
            symbol=bundle.instrument.canonical_symbol,
            as_of=cutoff,
            end=bar.session_date,
            bar_end_at=bar.end_at if bundle.timeframe.endswith("m") else None,
            mode="FROZEN_DATA_REPLAY",
            timeframe=bundle.timeframe,
            allow_gaps=allow_gaps,
        )


def replay(
    bundle: MarketDataBundle,
    service: AnalysisService,
    *,
    start: date | None = None,
    start_bar_end_at: datetime | None = None,
    end: date | None = None,
    step: int = 1,
    allow_gaps: bool = False,
    grid_counts: dict[str, int | str] | None = None,
) -> Iterator[AnalysisResult]:
    for request in replay_requests(
        bundle,
        start=start,
        start_bar_end_at=start_bar_end_at,
        end=end,
        step=step,
        allow_gaps=allow_gaps,
        grid_counts=grid_counts,
    ):
        yield service.analyze_bundle(request, bundle)
