"""Tie received shadow OHLC and halt evidence to preserved tool snapshots."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from elliottwaver.data.alpaca_provider import EXTENDED_MINUTE_PARSER_VERSION
from elliottwaver.data.periods import bar_available
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError, InputError
from elliottwaver.schemas.index_execution import ToolQuote, USShadowArchive
from elliottwaver.schemas.market import USHaltInterval


@dataclass(frozen=True, slots=True)
class ShadowPrices:
    bars: tuple[ToolQuote, ...]
    halted: tuple[USHaltInterval, ...]
    revisions: int


def read_shadow_prices(
    archive: USShadowArchive,
    store: SnapshotStore,
    start: datetime,
    cutoff: datetime,
    *,
    sealed_at: datetime,
) -> ShadowPrices:
    """Keep the first witnessed raw version. Later corrections invalidate qualification."""
    rows = {}
    revised = set()
    halts = {}
    for key in archive.price_snapshot_ids:
        source = store.load(key)
        instrument, provenance = source.instrument, source.provenance
        if (
            source.timeframe != archive.bar_timeframe
            or not instrument.identity_verified
            or instrument.instrument_id != archive.mapping.tool_instrument_id
            or instrument.canonical_symbol != archive.mapping.tool_symbol
            or instrument.us_equity_calendar != archive.mapping.tool_profile
            or instrument.currency != "USD"
            or provenance.provider != "alpaca"
            or provenance.feed != archive.mapping.tool_feed
            or provenance.parser_version != EXTENDED_MINUTE_PARSER_VERSION
            or provenance.frozen_source
        ):
            raise InputError(
                "Preserved OHLC snapshot does not match the received shadow tool evidence"
            )
        for halting in source.us_halts:
            if (
                halting.halt.feed == "sip"
                and sealed_at < halting.halt.observed_at
                and halting.known_at <= cutoff
            ):
                halts[halting.evidence_id] = halting
        for bar, raw in zip(source.bars, source.raw_bars, strict=True):
            if not (bar.is_final and raw.is_final and raw.range_source == "OHLC"):
                continue
            arrived = bar_available(bar, raw, True)
            if not (start <= raw.start_at and sealed_at < raw.start_at and arrived <= cutoff):
                continue
            # Raw OHLC is witnessed by a receipt, not by a final snapshot cut.
            if not (
                raw.end_at <= raw.observed_at <= provenance.fetched_at
                and bar.end_at <= bar.observed_at <= provenance.fetched_at
            ):
                raise DataError("Shadow tool bar receipt contradicts its close or preserved fetch")
            point = ToolQuote(
                quote_id=raw.bar_id,
                session=raw.session_date,
                start_at=raw.start_at,
                end_at=raw.end_at,
                observed_at=arrived,
                **{
                    field: Decimal(str(getattr(raw, field)))
                    for field in ("open", "high", "low", "close")
                },
            )
            slot = raw.session_date, raw.start_at, raw.end_at
            original = rows.get(slot)
            if original is not None and original.quote_id != point.quote_id:
                revised.add(slot)
            if original is None or (arrived, point.quote_id) < (
                original.observed_at,
                original.quote_id,
            ):
                rows[slot] = point
    return ShadowPrices(
        tuple(rows[key] for key in sorted(rows)),
        tuple(sorted(halts.values(), key=lambda h: (h.halt.effective_at, h.evidence_id))),
        len(revised),
    )
