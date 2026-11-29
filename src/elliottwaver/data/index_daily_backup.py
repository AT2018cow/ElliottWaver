"""Fail-closed live routing for an independently qualified CN index daily feed."""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field

from elliottwaver.config import DataConfig
from elliottwaver.data.calendar import TradingCalendar, bar_window, load_calendar
from elliottwaver.data.daily_readiness import DailyBarUnavailable, DailySourceFailed
from elliottwaver.data.eastmoney_daily import FEED, EastmoneyDailyProvider
from elliottwaver.data.index_daily_evidence import (
    CAPTURE_CALENDAR_LOOKBACK_DAYS,
    POLICY,
    PRIMARY_FEED,
    REPRESENTATIVES,
    compare_daily_basis,
    native_rows,
)
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Contract,
    DailyFallbackAudit,
    Instrument,
    MarketDataBundle,
)
from elliottwaver.util import atomic_write, canonical_json, digest

PrimaryFailure = DailyBarUnavailable | DailySourceFailed
SHA256 = r"^[0-9a-f]{64}$"


class _Received(Contract):
    state: Literal["RECEIVED"]
    started_at: AwareDatetime
    finished_at: AwareDatetime
    observed_at: AwareDatetime
    latest_session: date
    last_bar_id: str = Field(pattern=r"^[0-9a-f]{24}$")
    snapshot_id: str = Field(pattern=SHA256)


class _Comparison(Contract):
    sessions: tuple[date, ...]
    max_delta: Decimal = Field(ge=0)


class _Capture(Contract):
    schema_version: Literal["1.0"]
    state: Literal["OBSERVED_NORMAL_PAIR"]
    policy: Literal["sina-eastmoney-index-daily-v1"]
    source_sha256: str = Field(pattern=SHA256)
    symbol: str
    exchange: str
    timezone: str
    start: date
    target: date
    calendar_version: str
    buffer_minutes: int
    eligible_at: AwareDatetime
    market_cutoff: AwareDatetime
    evidence_cutoff: AwareDatetime
    responses: dict[str, _Received]
    comparison: _Comparison
    issue: None


@dataclass(frozen=True)
class QualifiedPair:
    target: date
    comparison_start: date
    receipt_sha256: str
    receipt_document: str
    primary: MarketDataBundle
    candidate: MarketDataBundle


def read_qualified_pair(
    path: Path,
    instrument: Instrument,
    *,
    known_by: datetime,
    buffer_minutes: int,
) -> QualifiedPair:
    """Recheck the receipt, time ordering and two independent snapshot originals."""
    try:
        raw = json.loads(path.read_bytes())
        captured_sha = raw.pop("receipt_sha256")
        if captured_sha != digest(raw):
            raise ValueError("capture checksum mismatch")
        if raw.get("state") != "OBSERVED_NORMAL_PAIR":
            raise ValueError("capture did not observe both newly arrived daily bars")
        receipt = _Capture.model_validate(raw)
        if (
            instrument.canonical_symbol not in REPRESENTATIVES
            or receipt.symbol != instrument.canonical_symbol
            or receipt.exchange != instrument.exchange
            or receipt.timezone != instrument.timezone
            or set(receipt.responses) != {PRIMARY_FEED, FEED}
            or receipt.buffer_minutes != buffer_minutes
            or not receipt.eligible_at
            <= receipt.market_cutoff
            <= receipt.evidence_cutoff
            <= known_by
        ):
            raise ValueError("capture identity, scope, or receipt cutoff does not apply")
        zone = ZoneInfo(instrument.timezone)
        calendar = load_calendar(
            instrument,
            receipt.target - timedelta(days=CAPTURE_CALENDAR_LOOKBACK_DAYS),
            receipt.target,
        )
        eligible = bar_window(calendar.session(receipt.target), instrument.market, buffer_minutes)[
            2
        ]
        if (
            eligible != receipt.eligible_at
            or receipt.calendar_version != calendar.version
            or receipt.market_cutoff.astimezone(zone).date() != receipt.target
        ):
            raise ValueError("capture did not request the same eligible session")
        first = receipt.responses[PRIMARY_FEED]
        second = receipt.responses[FEED]
        if first.finished_at > second.started_at:
            raise ValueError("source receipt sequence is invalid")
        source_root = path.parent / "source"
        if not all(
            (source_root / "snapshots" / response.snapshot_id).is_dir()
            for response in (first, second)
        ):
            raise ValueError("capture is missing a preserved source snapshot")
        store = SnapshotStore(source_root)
        primary = store.load(first.snapshot_id)
        candidate = store.load(second.snapshot_id)
        source_calendar_version = load_calendar(instrument, receipt.start, receipt.target).version
        for response, bundle in ((first, primary), (second, candidate)):
            tail = bundle.raw_bars[-1]
            if (
                not receipt.market_cutoff
                <= response.started_at
                <= response.observed_at
                <= response.finished_at
                <= receipt.evidence_cutoff
                or response.observed_at.astimezone(zone).date() != receipt.target
                or response.observed_at != bundle.provenance.fetched_at
                or response.observed_at != tail.observed_at
                or not receipt.target == response.latest_session == tail.session_date
                or response.last_bar_id != tail.bar_id
                or bundle.as_of != receipt.market_cutoff
                or bundle.provenance.requested_end != receipt.target
                or bundle.provenance.requested_start != receipt.start
                or bundle.provenance.calendar_version != source_calendar_version
                or bundle.provenance.daily_fallback is not None
            ):
                raise ValueError("receipt does not match the preserved native daily response")
        match = compare_daily_basis(
            primary,
            candidate,
            instrument,
            start=receipt.start,
            end=receipt.target,
            receipt_cutoff=receipt.evidence_cutoff,
            buffer_minutes=buffer_minutes,
        )
        if (match.sessions, match.max_delta) != (
            receipt.comparison.sessions,
            receipt.comparison.max_delta,
        ):
            raise ValueError("capture comparison does not match the source originals")
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        raise DataError(f"INDEX_DAILY_QUALIFICATION_UNVERIFIED: {exc}") from exc
    return QualifiedPair(
        receipt.target,
        receipt.start,
        captured_sha,
        canonical_json({**raw, "receipt_sha256": captured_sha}),
        primary,
        candidate,
    )


def _reject(primary: PrimaryFailure, explanation: str) -> PrimaryFailure:
    if isinstance(primary, DailyBarUnavailable):
        return DailyBarUnavailable(
            primary.readiness, partial=primary.partial, backup_issue=explanation
        )
    return DailySourceFailed(
        primary.readiness, primary.cause, retryable=primary.retryable, backup_issue=explanation
    )


def alternate_daily_snapshot(
    request: AnalysisRequest,
    config: DataConfig,
    instrument: Instrument,
    *,
    start: date,
    target: date,
    calendar: TradingCalendar,
    store: SnapshotStore,
    primary: PrimaryFailure,
    started_at: datetime,
    finished_at: datetime,
) -> MarketDataBundle | None:
    """Return no fallback outside qualified live requests; never overwrite the main cache key."""
    path = config.cn_index_daily_backup_evidence.get(instrument.canonical_symbol)
    if (
        path is None
        or instrument.canonical_symbol not in REPRESENTATIVES
        or request.mode != "LIVE"
        or request.end is not None
        or request.timeframe != "1d"
        or primary.readiness.feed != PRIMARY_FEED
        or primary.readiness.expected_session != target
        or (isinstance(primary, DailySourceFailed) and not primary.retryable)
    ):
        return None
    zone = ZoneInfo(instrument.timezone)
    buffer = config.delayed_access_buffer_minutes
    _, target_end, eligible = bar_window(calendar.session(target), instrument.market, buffer)
    if (
        not eligible <= request.as_of <= started_at <= finished_at
        or (request.bar_end_at is not None and request.bar_end_at < target_end)
        or primary.readiness.eligible_at != eligible
        or primary.readiness.timezone != instrument.timezone
        or request.as_of.astimezone(zone).date() != target
        or finished_at.astimezone(zone).date() != target
    ):
        return None

    try:
        if isinstance(primary, DailyBarUnavailable) and (
            primary.readiness.observed_at is None
            or not started_at <= primary.readiness.observed_at <= finished_at
            or (primary.readiness.latest_session is None) != (primary.partial is None)
            or (
                primary.readiness.latest_session is not None
                and primary.readiness.latest_session >= target
            )
        ):
            raise DataError("INDEX_DAILY_PRIMARY_UNVERIFIED: invalid primary response receipt")
        qualified = read_qualified_pair(
            path, instrument, known_by=request.as_of, buffer_minutes=buffer
        )
        prior = max(day for day in calendar.dates if day < target)
        if qualified.target not in {prior, target}:
            raise DataError(
                "INDEX_DAILY_QUALIFICATION_STALE: evidence misses the latest completed session"
            )
        candidate_started = datetime.now(UTC)
        if request.evidence_as_of is not None and candidate_started > request.evidence_as_of:
            raise DataError(
                "INDEX_DAILY_BACKUP_TOO_LATE: receipt cutoff passed before alternate fetch"
            )
        candidate = EastmoneyDailyProvider(config).fetch(instrument, start, target, request.as_of)
        completed_at = datetime.now(UTC)
        receipt_cutoff = min(completed_at, request.evidence_as_of or completed_at)
        candidate_received = candidate.provenance.fetched_at
        if (
            not finished_at <= candidate_started <= candidate_received <= receipt_cutoff
            or candidate_received.astimezone(zone).date() != target
            or candidate.as_of != request.as_of
            or candidate.raw_bars[-1].observed_at != candidate_received
        ):
            raise DataError("INDEX_DAILY_BACKUP_TOO_LATE: wrong receipt window or analysis cutoff")
        if (
            candidate.raw_bars[-1].session_date != target
            or candidate.raw_bars[0].session_date < start
            or candidate.provenance.requested_start != start
            or candidate.provenance.requested_end != target
            or candidate.provenance.daily_fallback is not None
        ):
            raise DataError("INDEX_DAILY_BASIS_UNVERIFIED: wrong requested scope or mixed snapshot")
        native_rows(
            candidate,
            instrument,
            feed=FEED,
            start=start,
            end=target,
            receipt_cutoff=receipt_cutoff,
            buffer_minutes=buffer,
        )
        reference = qualified.primary
        comparison = compare_daily_basis(
            reference,
            candidate,
            instrument,
            start=qualified.comparison_start,
            end=qualified.target,
            receipt_cutoff=receipt_cutoff,
            buffer_minutes=buffer,
        )
        original_partial = primary.partial if isinstance(primary, DailyBarUnavailable) else None
        if original_partial is not None:
            if (
                original_partial.raw_bars[-1].session_date != primary.readiness.latest_session
                or original_partial.provenance.fetched_at != primary.readiness.observed_at
                or original_partial.as_of != request.as_of
            ):
                raise DataError(
                    "INDEX_DAILY_PRIMARY_UNVERIFIED: partial response does not match its receipt"
                )
            # If the source did respond, it must corroborate the live candidate too.
            reference = original_partial
            comparison = compare_daily_basis(
                reference,
                candidate,
                instrument,
                start=qualified.comparison_start,
                end=prior,
                receipt_cutoff=receipt_cutoff,
                buffer_minutes=buffer,
            )
        store.save(qualified.primary)
        store.save(qualified.candidate)
        atomic_write(
            store.root / "index-daily-basis" / f"{qualified.receipt_sha256}.json",
            qualified.receipt_document,
        )
        audit = DailyFallbackAudit(
            policy=POLICY,
            session=target,
            primary_status="MISSING_SESSION"
            if isinstance(primary, DailyBarUnavailable)
            else "RETRYABLE_SOURCE_FAILURE",
            primary_started_at=started_at,
            primary_finished_at=finished_at,
            primary_latest_session=primary.readiness.latest_session,
            primary_received_at=primary.readiness.observed_at,
            primary_partial_snapshot_id=store.save(original_partial) if original_partial else None,
            candidate_snapshot_id=store.save(candidate),
            candidate_started_at=candidate_started,
            candidate_received_at=candidate_received,
            market_cutoff=request.as_of,
            evidence_cutoff=receipt_cutoff,
            qualification_sha256=qualified.receipt_sha256,
            qualification_session=qualified.target,
            reference_snapshot_id=reference.snapshot_id,
            comparison_start=comparison.sessions[0],
            comparison_end=comparison.sessions[-1],
            max_price_difference=float(comparison.max_delta),
        )
        provenance = candidate.provenance.model_copy(
            update={
                "daily_fallback": audit,
                "warnings": (
                    *candidate.provenance.warnings,
                    "INDEX_DAILY_BACKUP_USED: 本次使用独立的东方财富日线快照",
                ),
            }
        )
        result = candidate.model_copy(update={"provenance": provenance})
        store.save(result)
        return result
    except (DataError, SourceError, OSError, ValueError) as exc:
        raise _reject(primary, str(exc)) from exc
