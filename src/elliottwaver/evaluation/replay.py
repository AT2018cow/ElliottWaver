"""Recompute each historical prefix; future outcomes are attached afterwards."""

from collections.abc import Iterator
from datetime import date, datetime

from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService


def replay_requests(
    bundle: MarketDataBundle,
    *,
    start: date | None = None,
    start_bar_end_at: datetime | None = None,
    end: date | None = None,
    step: int = 1,
    allow_gaps: bool = False,
) -> Iterator[AnalysisRequest]:
    if step < 1:
        raise ValueError("replay step must be positive")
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
) -> Iterator[AnalysisResult]:
    for request in replay_requests(
        bundle,
        start=start,
        start_bar_end_at=start_bar_end_at,
        end=end,
        step=step,
        allow_gaps=allow_gaps,
    ):
        yield service.analyze_bundle(request, bundle)
