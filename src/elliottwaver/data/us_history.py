"""Import portable U.S. price and coverage archives without enrolling any live source."""

import hashlib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.data.calendar import load_calendar, session_date_at
from elliottwaver.data.periods import (
    bar_available,
    coherent_bar_prices,
    intraday_windows,
    resample_bundle,
)
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.us_index_series import registered_archive_mapping
from elliottwaver.errors import DataError, InputError
from elliottwaver.schemas.market import (
    Bar,
    Contract,
    MarketDataBundle,
    NativeIndexBoundaryPoint,
    NoTradeInterval,
    USHaltInterval,
    USHistoricalOrigin,
    USMinuteCoverage,
    USOfficialClose,
)
from elliottwaver.timeframes import Timeframe, minutes
from elliottwaver.util import digest

SHA256_PATTERN = r"^[0-9a-f]{64}$"


class HistoryPart(Contract):
    kind: Literal["snapshot", "bundle", "minute-coverage"]
    path: Path
    sha256: str = Field(pattern=SHA256_PATTERN)
    snapshot_id: str | None = Field(None, pattern=SHA256_PATTERN)

    @model_validator(mode="after")
    def original_file(self):
        if (self.kind == "snapshot") != (self.snapshot_id is not None):
            raise ValueError("snapshot parts require the original snapshot ID")
        if self.path.is_absolute() or ".." in self.path.parts:
            raise ValueError("history part must be relative to the manifest")
        return self


class HistoryRevision(Contract):
    start_at: AwareDatetime
    known_at: AwareDatetime
    before: tuple[str, str]
    replacement: tuple[str, str]

    @model_validator(mode="after")
    def distinct_revision(self):
        if self.before == self.replacement or any(
            len(bar_id) != 24 or any(c not in "0123456789abcdef" for c in bar_id)
            for bar_id in (*self.before, *self.replacement)
        ):
            raise ValueError("a revision must identify different original bar pairs")
        return self


class CalendarEvidenceFile(Contract):
    path: Path
    sha256: str = Field(pattern=SHA256_PATTERN)

    @model_validator(mode="after")
    def relative(self):
        if self.path.is_absolute() or ".." in self.path.parts:
            raise ValueError("calendar evidence must be relative to the manifest")
        return self


class USHistoryManifest(Contract):
    version: Literal["us-history-v1"]
    symbol: str
    asset_id: str
    provider: str
    feed: str
    series_id: str = Field(min_length=1, max_length=128)
    session_profile: str
    adjustment: Literal["none", "provider_raw", "unadjusted", "provider_all"]
    source_timeframe: Timeframe
    clock: Literal["NOMINAL", "RECORDED_RECEIPTS"]
    nominal_delay_minutes: int = Field(strict=True, ge=0, le=120)
    market_cutoff: AwareDatetime
    receipt_cutoff: AwareDatetime | None = None
    first_session: date
    last_session: date
    parts: tuple[HistoryPart, ...] = Field(min_length=1)
    revisions: tuple[HistoryRevision, ...] = ()
    calendar_evidence: CalendarEvidenceFile | None = None

    @model_validator(mode="after")
    def valid_receipt_policy(self):
        if (
            self.first_session > self.last_session
            or (self.clock == "RECORDED_RECEIPTS") != (self.receipt_cutoff is not None)
            or minutes(self.source_timeframe) is None
            or len({row.start_at for row in self.revisions}) != len(self.revisions)
        ):
            raise ValueError(
                "history import requires an intraday archive, dates and explicit clocks"
            )
        return self


def _read_part(root: Path, part: HistoryPart) -> MarketDataBundle | USMinuteCoverage:
    path = (root / part.path).resolve()
    if not path.is_relative_to(root):
        raise InputError("history part resolves outside its manifest directory")
    if part.kind == "snapshot":
        assert part.snapshot_id is not None
        return SnapshotStore.read_archive(path, part.snapshot_id, manifest_sha256=part.sha256)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != part.sha256:
        raise DataError(f"US_HISTORY_CHECKSUM_MISMATCH: {part.path}")
    if part.kind == "minute-coverage":
        return USMinuteCoverage.model_validate_json(data)
    return MarketDataBundle.model_validate_json(data)


def _check_source(manifest: USHistoryManifest, source: MarketDataBundle | USMinuteCoverage) -> None:
    inst, prov = source.instrument, source.provenance
    if (
        inst.market != "US"
        or not inst.identity_verified
        or inst.timezone != "America/New_York"
        or (inst.canonical_symbol, inst.instrument_id) != (manifest.symbol, manifest.asset_id)
        or (prov.provider, prov.feed, prov.session_profile, prov.adjustment)
        != (manifest.provider, manifest.feed, manifest.session_profile, manifest.adjustment)
        or source.timeframe != manifest.source_timeframe
        or (prov.asset_id and prov.asset_id != inst.instrument_id)
        or prov.provider in {"synthetic", "synthetic_demo"}
        or (prov.us_history is not None and prov.us_history.series_id != manifest.series_id)
        or (
            prov.nominal_session_delay_minutes is not None
            and prov.nominal_session_delay_minutes != manifest.nominal_delay_minutes
        )
    ):
        raise DataError("US_HISTORY_SERIES_MISMATCH: archive identity, price or clock changed")


def _visible(manifest: USHistoryManifest, nominal: datetime, observed: datetime) -> bool:
    return nominal <= manifest.market_cutoff and (
        manifest.receipt_cutoff is None or max(nominal, observed) <= manifest.receipt_cutoff
    )


def _merge_pair(
    previous: tuple[Bar, Bar],
    current: tuple[Bar, Bar],
    revision: HistoryRevision | None,
    cutoff: datetime | None,
) -> tuple[Bar, Bar]:
    if revision is not None and cutoff is not None and revision.known_at <= cutoff:
        witnessed = {tuple(bar.bar_id for bar in pair): pair for pair in (previous, current)}
        if (
            (before := witnessed.get(revision.before)) is not None
            and (replacement := witnessed.get(revision.replacement)) is not None
            and bar_available(*before, True)
            < bar_available(*replacement, True)
            <= revision.known_at
        ):
            return replacement
    merged = []
    for first, next_bar in zip(previous, current, strict=True):
        # Original source revision IDs can differ when the same interval was
        # pulled as part of a different request. Retain the earliest identical
        # observation, but never choose one of two distinct prices implicitly.
        ignore = {"source_revision", "observed_at"}
        if first.model_dump(exclude=ignore) != next_bar.model_dump(exclude=ignore):
            raise DataError(f"US_HISTORY_REVISION_CONFLICT: {first.start_at.isoformat()}")
        merged.append(min((first, next_bar), key=lambda bar: (bar.observed_at, bar.bar_id)))
    return merged[0], merged[1]


def _read_minutes(
    manifest: USHistoryManifest, parts: list[MarketDataBundle | USMinuteCoverage]
) -> MarketDataBundle:
    instrument = parts[0].instrument
    first, last = manifest.first_session, manifest.last_session
    if (archive := instrument.us_archive_calendar) is not None and (
        first < archive.first_day or last > archive.last_day
    ):
        raise DataError("US_HISTORY_INTERVAL_MISMATCH: request exceeds the verified venue grid")
    registration = archive.index_definition if archive else None
    if registration and (
        manifest.calendar_evidence is None
        or manifest.calendar_evidence.sha256 != registration.calendar_evidence_sha256
        or manifest.series_id != registration.publisher_series_id
        or manifest.adjustment != "none"
        or not registered_archive_mapping(
            manifest.series_id, manifest.feed, registration.provider_symbol
        )
    ):
        raise DataError(
            "US_HISTORY_NATIVE_REGISTRATION_MISMATCH: original series, feed and calendar evidence required"
        )
    if manifest.calendar_evidence and not registration:
        raise DataError(
            "US_HISTORY_NATIVE_REGISTRATION_MISMATCH: no registered index definition on original"
        )
    calendar = load_calendar(instrument, first, last)
    delay = timedelta(minutes=manifest.nominal_delay_minutes)
    duration = minutes(manifest.source_timeframe)
    assert duration is not None
    grid = {
        start: (session.date, end)
        for session in calendar.sessions
        if first <= session.date <= last
        for start, end in intraday_windows(session, duration)
    }
    priced: dict[datetime, tuple[Bar, Bar]] = {}
    empty: dict[datetime, NoTradeInterval] = {}
    halts: dict[str, USHaltInterval] = {}
    closes: dict[str, USOfficialClose] = {}
    boundary: dict[datetime, NativeIndexBoundaryPoint] = {}
    generations = set()
    revisions = {row.start_at: row for row in manifest.revisions}
    revision_floors = []
    for source in parts:
        _check_source(manifest, source)
        if (origin := source.provenance.us_history) and origin.revision_floor is not None:
            if manifest.receipt_cutoff is None or manifest.receipt_cutoff < origin.revision_floor:
                raise DataError("US_HISTORY_REVISION_REWIND_UNAVAILABLE: use the original versions")
            revision_floors.append(origin.revision_floor)
        if (
            source.instrument.model_copy(
                update={"input_symbol": instrument.input_symbol, "name": instrument.name}
            )
            != instrument
        ):
            raise DataError("US_HISTORY_SERIES_MISMATCH: listing or currency changed")
        for halt in source.us_halts:
            if first <= session_date_at(instrument, halt.halt.effective_at) <= last and _visible(
                manifest, max(halt.resume.effective_at, halt.known_at), halt.known_at
            ):
                halts[halt.evidence_id] = halt
        for receipt in source.no_trade_intervals:
            if not first <= receipt.session_date <= last:
                continue
            if grid.get(receipt.start_at) != (receipt.session_date, receipt.end_at):
                raise DataError(f"US_HISTORY_INTERVAL_MISMATCH: {receipt.start_at.isoformat()}")
            nominal = receipt.available_at
            if nominal < receipt.end_at + delay:
                raise DataError(f"US_HISTORY_CLOCK_MISMATCH: {receipt.start_at.isoformat()}")
            if not _visible(
                manifest,
                max(nominal, receipt.observed_at) if receipt.halt_evidence_ids else nominal,
                receipt.observed_at,
            ):
                continue
            prior = empty.get(receipt.start_at)
            if prior and prior.excluded_prints != receipt.excluded_prints:
                raise DataError(f"US_HISTORY_COVERAGE_CONFLICT: {receipt.start_at.isoformat()}")
            empty[receipt.start_at] = min(
                (prior or receipt, receipt),
                key=lambda row: (row.usable_at, row.receipt_sha256, row.halt_evidence_ids),
            )
        if isinstance(source, USMinuteCoverage):
            continue
        generations.add(source.provenance.provider_adjustment_generation)
        for point in source.native_index_boundary_points:
            if first <= point.session_date <= last and _visible(
                manifest, point.nominal_at, point.observed_at
            ):
                prior_point = boundary.get(point.source_at)
                if prior_point is not None and (
                    prior_point.price != point.price or prior_point.nominal_at != point.nominal_at
                ):
                    raise DataError(f"US_HISTORY_BOUNDARY_CONFLICT: {point.source_at.isoformat()}")
                boundary[point.source_at] = min(
                    (prior_point or point, point), key=lambda row: row.observed_at
                )
        for close in source.us_official_closes:
            if first <= close.session_date <= last and _visible(
                manifest, max(close.source_at, close.observed_at), close.observed_at
            ):
                closes[close.evidence_id] = close
        for bar, raw in zip(source.bars, source.raw_bars, strict=True):
            if not first <= bar.session_date <= last:
                continue
            if grid.get(bar.start_at) != (bar.session_date, bar.end_at):
                raise DataError(f"US_HISTORY_INTERVAL_MISMATCH: {bar.start_at.isoformat()}")
            nominal = bar_available(bar, raw, False)
            if nominal < bar.end_at + delay:
                raise DataError(f"US_HISTORY_CLOCK_MISMATCH: {bar.start_at.isoformat()}")
            if not _visible(manifest, nominal, max(bar.observed_at, raw.observed_at)):
                continue
            revision = revisions.get(bar.start_at)
            if (
                revision is not None
                and manifest.receipt_cutoff is not None
                and (bar.bar_id, raw.bar_id) == revision.replacement
                and manifest.receipt_cutoff < revision.known_at
            ):
                continue
            if manifest.adjustment != "provider_all" and not coherent_bar_prices(
                bar, raw, "none", allow_close_only=True
            ):
                raise DataError(f"US_HISTORY_BASIS_MISMATCH: {bar.start_at.isoformat()}")
            # Retain the original bar identities and clamp admission, not the
            # preserved price or observed timestamps.
            pair = bar, raw
            prior = priced.get(bar.start_at)
            priced[bar.start_at] = (
                _merge_pair(prior, pair, revision, manifest.receipt_cutoff) if prior else pair
            )
    if (
        manifest.adjustment == "provider_all"
        and len(parts) > 1
        and (len(generations) != 1 or None in generations)
    ):
        raise DataError("US_HISTORY_BASIS_UNVERIFIED: adjusted parts lack a common generation")
    empty = {
        start: receipt
        for start, receipt in empty.items()
        if set(receipt.halt_evidence_ids) <= halts.keys()
    }
    if overlap := priced.keys() & empty.keys():
        raise DataError(f"US_HISTORY_COVERAGE_CONFLICT: {min(overlap).isoformat()}")
    if not priced:
        raise DataError("US_HISTORY_NO_PRICE_BARS: no verified price interval at the cutoff")
    revision_floors.extend(
        revision.known_at
        for start, revision in revisions.items()
        if start in priced and tuple(bar.bar_id for bar in priced[start]) == revision.replacement
    )
    bars, raw = zip(*(priced[start] for start in sorted(priced)), strict=True)
    empty_rows = tuple(empty[start] for start in sorted(empty))
    generation = digest(
        [
            "us-historical-series-v1",
            manifest.series_id,
            manifest.asset_id,
            manifest.provider,
            manifest.feed,
            manifest.adjustment,
            manifest.session_profile,
            manifest.nominal_delay_minutes,
            sorted(generations, key=str),
        ]
    )
    source_provenance = parts[0].provenance
    provenance = source_provenance.model_copy(
        update={
            "frozen_source": True,
            "alpaca_account_binding": None,
            "us_history": USHistoricalOrigin(
                series_id=manifest.series_id,
                input_sha256=tuple(
                    sorted(
                        {part.sha256 for part in manifest.parts}
                        | (
                            {manifest.calendar_evidence.sha256}
                            if manifest.calendar_evidence
                            else set()
                        )
                    )
                ),
                receipt_cutoff=manifest.receipt_cutoff,
                revision_floor=max(revision_floors, default=None),
            ),
            "nominal_session_delay_minutes": manifest.nominal_delay_minutes,
            "calendar_version": calendar.version,
            "source_timeframe": manifest.source_timeframe,
            "provider_adjustment_generation": generation
            if manifest.adjustment == "provider_all"
            else None,
            "price_coordinate_id": digest(
                [generation, [bar.bar_id for bar in raw], [bar.bar_id for bar in bars]]
            ),
            "basis_date": bars[-1].session_date,
            "coverage_start": bars[0].session_date,
            "coverage_end": bars[-1].session_date,
            "coverage_reason": "US_HISTORY_IMPORT",
            "requested_start": first,
            "requested_end": last,
            "fetched_at": max(part.provenance.fetched_at for part in parts),
            "warnings": tuple(sorted(set(source_provenance.warnings) | {"US_HISTORY_IMPORT"})),
        }
    )
    tail = max(priced.keys() | empty.keys())
    start_of_archive = min(
        (
            instant
            for part in parts
            for instant in part.expected_bar_starts
            if instant in grid and instant <= tail
        ),
        default=min(priced.keys() | empty.keys()),
    )
    return MarketDataBundle(
        instrument=instrument,
        timeframe=manifest.source_timeframe,
        bars=bars,
        raw_bars=raw,
        as_of=manifest.market_cutoff,
        sessions=calendar.dates,
        provenance=provenance,
        expected_bar_starts=tuple(
            sorted(start for start in grid if start_of_archive <= start <= tail)
        ),
        no_trade_intervals=empty_rows,
        native_index_boundary_points=tuple(boundary[stamp] for stamp in sorted(boundary)),
        us_halts=tuple(
            sorted(halts.values(), key=lambda row: (row.halt.effective_at, row.evidence_id))
        ),
        us_official_closes=tuple(
            sorted(
                closes.values(), key=lambda row: (row.session_date, row.source_at, row.evidence_id)
            )
        ),
    )


def import_us_history(
    path: Path,
    store: SnapshotStore,
    *,
    timeframe: Timeframe | None = None,
    now: datetime | None = None,
) -> MarketDataBundle:
    path = path.resolve()
    try:
        manifest = USHistoryManifest.model_validate_json(path.read_bytes())
        when = now or datetime.now(UTC)
        if manifest.market_cutoff > when or (
            manifest.receipt_cutoff is not None and manifest.receipt_cutoff > when
        ):
            raise InputError("US_HISTORY_FUTURE_CUTOFF: the registered history has not elapsed")
        if manifest.calendar_evidence:
            original = (path.parent / manifest.calendar_evidence.path).resolve()
            if (
                not original.is_relative_to(path.parent)
                or hashlib.sha256(original.read_bytes()).hexdigest()
                != manifest.calendar_evidence.sha256
            ):
                raise DataError("US_HISTORY_CHECKSUM_MISMATCH: native calendar evidence")
        # A repeated original contributes just one set of intervals.
        parts = {
            part.sha256: _read_part(path.parent, part)
            for part in sorted(set(manifest.parts), key=lambda part: (part.sha256, part.path))
        }
        source = _read_minutes(manifest, list(parts.values()))
        target_duration = minutes(timeframe) if timeframe is not None else None
        base_duration = minutes(source.timeframe)
        assert base_duration is not None
        if target_duration is not None and target_duration % base_duration:
            raise InputError("US_HISTORY_INTERVAL_MISMATCH: target does not align with source bars")
        bundle = resample_bundle(
            source, timeframe or source.timeframe, buffer_minutes=manifest.nominal_delay_minutes
        )
    except (OSError, ValueError) as exc:
        raise InputError(f"US_HISTORY_IMPORT_INVALID: {exc}") from exc
    store.save(bundle)
    return bundle
