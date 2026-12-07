"""Acquire native VIX windows and combine them with matching retained receipts."""

import math
from datetime import UTC, date, datetime, timedelta

from elliottwaver.config import Settings
from elliottwaver.data.calendar import NEW_YORK, TradingCalendar, load_calendar
from elliottwaver.data.native_index_evidence import (
    IndexObservation,
    NativeIndexEvidence,
    close_observations,
    overlay,
)
from elliottwaver.data.periods import (
    as_weekly,
    expected_starts,
    intraday_windows,
    resample_bundle,
    target_session,
)
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.us_index_calendar import VIX_FIRST_VERIFIED
from elliottwaver.data.yahoo_provider import YahooIndexProvider
from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Bar,
    Instrument,
    MarketDataBundle,
    NativeIndexBoundaryPoint,
    Provenance,
)
from elliottwaver.util import digest

NATIVE_VIX_PARSER = "yahoo-native-vix-minute-v1"
MAX_ANALYSIS_MINUTE_DAYS = 75


def _price(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _acquire_minutes(
    request: AnalysisRequest,
    instrument: Instrument,
    provider: YahooIndexProvider,
    calendar: TradingCalendar,
    recent_start: date,
    end: date,
    delay: timedelta,
) -> tuple[tuple[IndexObservation, ...], datetime]:
    result = provider.native_vix_chart(instrument)
    received = datetime.now(UTC)
    cutoff = min(received, request.as_of)
    try:
        stamps = result["timestamp"]
        (columns,) = result["indicators"]["quote"]
        if any(type(stamp) is not int for stamp in stamps) or stamps != sorted(set(stamps)):
            raise ValueError("index timestamps are not unique and ordered")
        rows = tuple(
            (datetime.fromtimestamp(stamp, UTC), values)
            for stamp, *values in zip(
                stamps, *(columns[k] for k in ("open", "high", "low", "close")), strict=True
            )
        )
    except (KeyError, OSError, OverflowError, TypeError, ValueError) as exc:
        raise SourceError("NATIVE_INDEX_RESPONSE: malformed Yahoo minute observations") from exc
    windows = {}
    boundaries = {}
    for session in calendar.sessions:
        if recent_start <= session.date <= end:
            windows.update(
                {opened: (closed, session.date) for opened, closed in intraday_windows(session, 1)}
            )
            boundaries.update({stop: session.date for _, stop in session.trading_segments})
    observations = []
    for instant, prices in rows:
        opening, high, low, close = prices
        if (day := boundaries.get(instant)) and instant + delay <= cutoff:
            revision = digest([int(instant.timestamp()), *prices]) if _price(close) else "missing"
            point = (
                NativeIndexBoundaryPoint(
                    source_at=instant,
                    session_date=day,
                    nominal_at=instant + delay,
                    observed_at=received,
                    price=close,
                    row_sha256=revision,
                )
                if _price(close)
                else None
            )
            observations.append(IndexObservation("edge", day, instant, revision, point))
        if not (slot := windows.get(instant)) or slot[0] + delay > cutoff:
            continue
        closed, day = slot
        # An explicit invalid row withdraws this slot from the latest version.
        # A date/slot omitted by the response is not such a withdrawal.
        if (
            not all(map(_price, prices))
            or not low <= min(opening, close) <= max(opening, close) <= high
        ):
            observations.append(IndexObservation("1m", day, instant, "missing", None))
            continue
        revision = digest([int(instant.timestamp()), *prices])
        observations.append(
            IndexObservation(
                "1m",
                day,
                instant,
                revision,
                Bar(
                    start_at=instant,
                    end_at=closed,
                    session_date=day,
                    available_at=closed + delay,
                    observed_at=received,
                    open=opening,
                    high=high,
                    low=low,
                    close=close,
                    volume=None,
                    source_revision=revision,
                ),
            )
        )
    return tuple(observations), received


def _bundle(
    observations, lane, request, settings, instrument, calendar, start, end, fetched, warnings
) -> MarketDataBundle:
    eligible = sorted(
        (r for r in observations.values() if r.lane == lane and start <= r.day <= end),
        key=lambda r: r.slot,
    )
    bars = tuple(
        row.value
        for row in eligible
        if isinstance(row.value, Bar) and row.value.usable_at <= request.as_of
    )
    if not bars:
        detail = warnings[-1] if warnings else ""
        raise DataError(f"NATIVE_INDEX_NO_COMPLETE_PERIOD: 无可用 VIX 栏 · {detail}")
    first = min(row.day for row in eligible if row.slot <= request.as_of)
    points = tuple(
        sorted(
            (
                row.value
                for row in observations.values()
                if isinstance(row.value, NativeIndexBoundaryPoint)
                and first <= row.day <= end
                and row.value.nominal_at <= request.as_of
            ),
            key=lambda row: row.source_at,
        )
    )
    predicted = expected_starts(
        calendar,
        instrument,
        request.as_of,
        lane,
        since=first,
        through=end,
        buffer_minutes=settings.data.delayed_access_buffer_minutes,
    )
    if unverified := tuple(day for day in calendar.unverified_sessions if first <= day <= end):
        warnings.append("NATIVE_INDEX_WINDOW_UNVERIFIED: " + ",".join(map(str, unverified)))
    if request.start and request.start < first:
        warnings.append(
            f"NATIVE_INDEX_HISTORY_CLIPPED: 请求 {request.start}，已保存证据从 {first} 开始"
        )
    return MarketDataBundle(
        instrument=instrument.model_copy(update={"identity_verified": True}),
        timeframe=lane,
        as_of=request.as_of,
        bars=bars,
        raw_bars=bars,
        sessions=tuple(day for day in calendar.dates if day >= first),
        native_index_boundary_points=points,
        expected_bar_starts=tuple(at for at in predicted if at <= bars[-1].start_at),
        provenance=Provenance(
            provider="yahoo",
            feed="yahoo-index",
            adjustment="none",
            basis_date=bars[-1].session_date,
            price_coordinate_id=digest(
                [instrument.instrument_id, instrument.us_native_index_calendar, "yahoo-index"]
            ),
            calendar_version=calendar.version,
            nominal_session_delay_minutes=settings.data.delayed_access_buffer_minutes,
            session_profile=instrument.us_native_index_calendar,
            parser_version=NATIVE_VIX_PARSER,
            source_timeframe="1m",
            aggregation="none" if lane == "1m" else "1m->1d",
            coverage_start=first,
            coverage_end=bars[-1].session_date,
            coverage_reason="NATIVE_RETAINED_AND_CURRENT_MINUTES",
            asset_id=instrument.instrument_id,
            fetched_at=fetched or max(row.observed_at for row in (*bars, *points)),
            requested_start=request.start or start,
            requested_end=end,
            volume_unit="index",
            volume_comparable=False,
            frozen_source=request.mode == "FROZEN_DATA_REPLAY",
            warnings=tuple(warnings),
        ),
    )


def fetch_native_index(
    request: AnalysisRequest, settings: Settings, instrument: Instrument, *, provider=None
) -> MarketDataBundle:
    provider = provider or YahooIndexProvider(settings.data, feed="yahoo-index")
    target = request.timeframe
    lane = "1m" if target.endswith("m") else "1d"
    end = min(request.as_of.astimezone(NEW_YORK).date(), request.end or date.max)
    days = MAX_ANALYSIS_MINUTE_DAYS if lane == "1m" else 366 * settings.analysis.history_years
    start = max(VIX_FIRST_VERIFIED, end - timedelta(days=days))
    recent_start = max(start, end - timedelta(days=14))
    calendar = load_calendar(instrument, start, end)
    if any(day in calendar.unverified_sessions for day in (end, request.anchor)):
        raise DataError("NATIVE_INDEX_WINDOW_UNVERIFIED: VIX 特殊会话的发布区间尚未经证实")
    buffer = settings.data.delayed_access_buffer_minutes
    delay = timedelta(minutes=buffer)
    store = SnapshotStore(settings.cache.directory)
    key = digest(
        [NATIVE_VIX_PARSER, instrument.instrument_id, instrument.us_native_index_calendar, buffer]
    )
    evidence = NativeIndexEvidence(settings.cache.directory, key)
    warnings = ["NATIVE_INDEX_MINUTE_WINDOW: 只使用 VIX 自身的已保存及新收分钟行情"]
    with store.lock(key):
        try:
            incoming, fetched = _acquire_minutes(
                request, instrument, provider, calendar, recent_start, end, delay
            )
        except (SourceError, DataError) as exc:
            incoming, fetched = (), None
            warnings.append(f"NATIVE_INDEX_REFRESH_FAILED: {exc}")
        if request.mode == "LIVE":
            if fetched is not None:
                evidence.record(
                    incoming,
                    calendar.sessions,
                    received_at=fetched,
                    market_cutoff=request.as_of,
                    delay=delay,
                )
            observations = evidence.read(
                (lane, "edge"), start, end, known_by=request.evidence_as_of
            )
        else:
            observations = evidence.read((lane, "edge"), start, end)
            if lane == "1d":
                if incoming:
                    recent = evidence.read(("1m",), recent_start, end)
                    overlay(recent, incoming)
                    touched = {row.day for row in incoming}
                    projected = close_observations(
                        recent,
                        tuple(s for s in calendar.sessions if s.date in touched),
                        through=request.as_of,
                        delay=delay,
                    )
                    overlay(
                        observations, (*projected, *(row for row in incoming if row.lane == "edge"))
                    )
            else:
                overlay(observations, incoming)
    bundle = _bundle(
        observations, lane, request, settings, instrument, calendar, start, end, fetched, warnings
    )
    try:
        if target == "1w":
            bundle = as_weekly(bundle)
        elif target != lane:
            bundle = resample_bundle(bundle, target, calendar=calendar, buffer_minutes=buffer)
    except DataError as exc:
        raise DataError(f"NATIVE_INDEX_NO_COMPLETE_PERIOD: {exc}") from exc
    expected_day = target_session(calendar, instrument, request.as_of, target, end, buffer)
    expected = expected_starts(
        calendar, instrument, request.as_of, target, through=end, buffer_minutes=buffer
    )
    if bundle.bars[-1].session_date != expected_day or (
        expected and bundle.bars[-1].start_at != expected[-1]
    ):
        if not request.allow_stale:
            raise DataError("STALE_DATA: VIX 缺少口径内最新已到期的行情栏")
        bundle = bundle.model_copy(
            update={
                "provenance": bundle.provenance.model_copy(
                    update={"warnings": (*bundle.provenance.warnings, "STALE_SNAPSHOT")}
                )
            }
        )
    store.save(bundle)
    return bundle
