"""Whole, time-versioned membership for the session or holding window being read."""

from datetime import date, datetime

from elliottwaver.schemas.index_context import IndexContextDataset, WaveConstituentRoster
from elliottwaver.schemas.market import MarketDataBundle


def context_dataset_matches(dataset: IndexContextDataset, bundle: MarketDataBundle) -> bool:
    instrument = bundle.instrument
    if dataset.symbol != instrument.canonical_symbol:
        return False
    if dataset.version == "1.0":
        return instrument.scoped_us_calendar is None
    return (
        dataset.session_profile == bundle.provenance.session_profile
        and instrument.asset_type in {"INDEX", "EQUITY"}
        and (dataset.subject_role == "INDEX") == (instrument.asset_type == "INDEX")
    )


def roster_at(
    rows: tuple[WaveConstituentRoster, ...], day: date, opens_at: datetime, evidence_at: datetime
) -> WaveConstituentRoster | None:
    """Never assemble an apparently complete roster out of independent revisions."""
    cutoff = min(opens_at, evidence_at)
    by_source = {}
    for row in rows:
        if row.effective_from <= day and max(row.announced_at, row.received_at) <= cutoff:
            prior = by_source.get(row.source)
            if prior is None or (row.effective_from, row.revision) > (
                prior.effective_from,
                prior.revision,
            ):
                by_source[row.source] = row
    valid = [row for row in by_source.values() if day <= row.effective_through]
    return valid[0] if len(valid) == 1 else None
