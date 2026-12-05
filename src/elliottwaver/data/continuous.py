"""Calendar validation and snapshot acquisition shared by all continuous adapters."""

from datetime import UTC, date, datetime, timedelta

from pydantic import ValidationError

from elliottwaver.config import Settings
from elliottwaver.data.calendar import (
    Session,
    TradingCalendar,
    anchor_session_date,
    intraday_delay,
    load_calendar,
    session_date_at,
)
from elliottwaver.data.continuous_adapters import (
    ContinuousAdapter,
    CSVAdapter,
    candle_span,
    load_adapter,
)
from elliottwaver.data.periods import (
    as_weekly,
    expected_starts,
    intraday_windows,
    resample_bundle,
    target_session,
)
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.router import continuous_feed
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError, InputError, SourceError
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Bar,
    Instrument,
    MarketDataBundle,
    Provenance,
)
from elliottwaver.timeframes import Timeframe, minutes
from elliottwaver.util import digest

MAX_NATIVE_CANDLES = 100_000


def _native_timeframe(
    adapter: ContinuousAdapter, target: Timeframe, sessions: tuple[Session, ...], cutoff: datetime
) -> Timeframe:
    target = "1d" if target == "1w" else target
    if target == "1d" and target in adapter.native_timeframes:
        return target
    compatible = [
        period
        for period in adapter.native_timeframes
        if period.endswith("m") and candle_span(target) % candle_span(period) == timedelta()
    ]
    if not compatible:
        raise DataError(f"CONTINUOUS_TIMEFRAME_UNAVAILABLE: no source candles for {target}")
    offsets = [
        boundary - session.open_at
        for session in sessions
        if session.active_segments is not None
        for segment in session.active_segments
        for boundary in segment
        if boundary <= cutoff
    ]
    aligned = [
        period
        for period in compatible
        if all(offset % candle_span(period) == timedelta() for offset in offsets)
    ]
    # When no native grid fits, a provider can prove the clipped boundaries with explicit ends.
    return max(aligned or compatible, key=candle_span)


def _native_bundle(
    adapter: ContinuousAdapter,
    instrument: Instrument,
    request: AnalysisRequest,
    calendar: TradingCalendar,
    start: date,
    target: date,
    native: Timeframe,
    feed: str,
    previous: MarketDataBundle | None,
    volume_unit: str,
    provider_name: str,
) -> MarketDataBundle:
    delay = intraday_delay(instrument, 0)
    span = candle_span(native)
    duration = minutes(native)
    sessions = {s.date: s for s in calendar.sessions if start <= s.date <= target}
    reused = {}
    first_fetch = min(sessions)
    if previous is not None:
        # Re-fetch the last two sessions. Preserve previously verified candles
        # that a short response omitted along with their original receipt times.
        first_fetch = max(first_fetch, previous.bars[-1].session_date - timedelta(days=1))
        reused = {
            b.start_at: b
            for b in previous.bars
            if b.session_date in sessions and b.usable_at <= request.as_of
        }
    opened = min(s.open_at for day, s in sessions.items() if day >= first_fetch)
    closed = min(sessions[target].close_at, request.as_of - delay)
    if request.bar_end_at is not None:
        closed = min(closed, request.bar_end_at)
    # Request only complete slots. The adapter may still return a boundary bucket.
    has_halts = any(s.active_segments is not None for s in sessions.values())
    if duration is None or not has_halts:
        closed = opened + max(0, (closed - opened) // span) * span
    fetch_ranges = [(opened, closed)]
    if previous is not None:
        # One bounded backfill request for older interior gaps, plus the rolling tail.
        # Do not treat sessions before the provider's first observed bar as holes.
        gap_days = {
            session_date_at(instrument, gap) if isinstance(gap, datetime) else gap
            for gap in missing_intervals(previous)
        }
        historical = [s for day, s in sessions.items() if day in gap_days and day < first_fetch]
        if historical:
            fetch_ranges.insert(0, (historical[0].open_at, historical[-1].close_at))
    clipped_grids = {}
    new = {}
    for fetch_start, fetch_end in fetch_ranges:
        if fetch_start >= fetch_end:
            continue
        for candle in adapter.candles(native, fetch_start, fetch_end):
            if not candle.is_final:
                continue
            for value in (candle.start_at, candle.observed_at, candle.available_at, candle.end_at):
                if value is not None and value.utcoffset() is None:
                    raise SourceError("Continuous adapters must return timezone-aware timestamps")
            stamp = candle.start_at.astimezone(UTC)
            if not fetch_start <= stamp < fetch_end:
                continue
            end = candle.end_at.astimezone(UTC) if candle.end_at is not None else stamp + span
            if end > fetch_end:
                continue
            session = sessions.get(session_date_at(instrument, stamp))
            if session is None:
                raise DataError(
                    f"Continuous source supplied a candle in a closed session at {stamp}"
                )
            if duration is not None and session.active_segments is not None:
                if session.date not in clipped_grids:
                    clipped_grids[session.date] = dict(intraday_windows(session, duration))
                aligned = clipped_grids[session.date].get(stamp) == end
            else:
                aligned = (
                    stamp - session.open_at
                ) % span == timedelta() and end == stamp + span <= session.close_at
            if not aligned:
                raise DataError(f"Continuous candle at {stamp} is off the configured {native} grid")
            if candle.available_at is not None and candle.available_at < end:
                raise SourceError(f"Continuous candle availability precedes its end at {stamp}")
            available = max(end + delay, candle.available_at or end)
            if available > request.as_of or (
                request.bar_end_at is not None and end > request.bar_end_at
            ):
                continue
            if not adapter.historical_only and candle.observed_at < end:
                raise DataError(f"Continuous source received an unfinished candle at {stamp}")
            try:
                bar = Bar(
                    start_at=stamp,
                    end_at=end,
                    available_at=available,
                    observed_at=candle.observed_at,
                    session_date=session.date,
                    open=candle.open,
                    high=candle.high,
                    low=candle.low,
                    close=candle.close,
                    volume=candle.volume,
                    range_source=candle.range_source,
                )
            except ValidationError as exc:
                raise SourceError(f"Invalid continuous candle at {stamp}: {exc}") from exc
            prior = new.get(stamp)
            if prior is not None and prior.bar_id != bar.bar_id:
                raise DataError(f"Conflicting continuous candles at {stamp}")
            prior = prior or reused.get(stamp)
            if (
                prior is not None
                and prior.bar_id == bar.bar_id
                and prior.observed_at <= bar.observed_at
            ):
                bar = prior
            new[stamp] = bar
    bars = tuple(sorted((reused | new).values(), key=lambda b: b.start_at))
    if not bars:
        raise DataError(
            f"No completed continuous {native} candles for {instrument.canonical_symbol}"
        )
    expected = expected_starts(
        calendar,
        instrument,
        request.as_of,
        native,
        since=bars[0].session_date,
        through=bars[-1].session_date,
    )
    return MarketDataBundle(
        instrument=instrument.model_copy(
            update={"identity_verified": getattr(adapter, "verified", False)}
        ),
        timeframe=native,
        as_of=request.as_of,
        bars=bars,
        raw_bars=bars,
        sessions=calendar.dates,
        expected_bar_starts=tuple(
            stamp for stamp in expected if bars[0].start_at <= stamp <= bars[-1].start_at
        ),
        provenance=Provenance(
            provider=provider_name,
            feed=feed,
            adjustment="none",
            price_coordinate_id=digest(["continuous-no-adjustment-v1", instrument.instrument_id]),
            basis_date=bars[-1].session_date,
            session_profile="continuous_utc_v1",
            calendar_version=calendar.version,
            parser_version=adapter.parser_version,
            source_timeframe=native,
            aggregation="none",
            coverage_start=bars[0].session_date,
            coverage_end=bars[-1].session_date,
            coverage_reason="CONTINUOUS_SOURCE",
            asset_id=instrument.instrument_id,
            fetched_at=datetime.now(UTC),
            requested_start=start,
            requested_end=target,
            volume_unit=volume_unit,
            volume_comparable=volume_unit != "unknown",
            frozen_source=adapter.historical_only,
        ),
    )


def fetch_continuous(
    request: AnalysisRequest,
    settings: Settings,
    instrument: Instrument,
    *,
    refresh=False,
    adapter: ContinuousAdapter | None = None,
) -> MarketDataBundle:
    if request.feed:
        raise InputError("--feed sip/iex applies only to Alpaca US equities")
    spec = settings.continuous_instruments[instrument.canonical_symbol]
    anchor = anchor_session_date(request, instrument)
    adapter = adapter or load_adapter(instrument, spec, settings.data)
    timeframe = request.timeframe
    feed = continuous_feed(spec.adapter, instrument)
    if isinstance(adapter, CSVAdapter):
        if not (tail := adapter.last_available_at(request.as_of, intraday_delay(instrument, 0))):
            raise DataError("No completed continuous candles in the CSV at this cutoff")
        end = min(request.end or date.max, session_date_at(instrument, tail))
    else:
        end = min(request.end or date.max, session_date_at(instrument, request.as_of))
    lookback = (
        spec.intraday_history_days if minutes(timeframe) else 366 * settings.analysis.history_years
    )
    first = min((day for day in (anchor, request.start) if day is not None), default=None)
    if first is not None and first > end:
        raise InputError("Requested continuous start or anchor follows the input coverage")
    start = min(end - timedelta(days=lookback), first or end)
    calendar = load_calendar(instrument, start, end)
    target = target_session(calendar, instrument, request.as_of, timeframe, end, 0)
    cutoff = request.as_of - intraday_delay(instrument, 0)
    if request.bar_end_at is not None:
        cutoff = min(cutoff, request.bar_end_at)
    native = _native_timeframe(
        adapter,
        timeframe,
        tuple(s for s in calendar.sessions if start <= s.date <= target),
        cutoff,
    )
    max_days = MAX_NATIVE_CANDLES // (timedelta(days=1) // candle_span(native)) - 1
    cap_start = end - timedelta(days=max_days)
    if first is not None and first < cap_start:
        raise InputError(
            f"Requested continuous range exceeds {MAX_NATIVE_CANDLES:,} source candles"
        )
    if start < cap_start:
        start = cap_start
        calendar = load_calendar(instrument, start, end)
    if target < start:
        raise DataError("No completed continuous session in the requested range")
    store = SnapshotStore(settings.cache.directory)
    live = request.mode == "LIVE" and not adapter.historical_only and request.bar_end_at is None
    key = digest(
        [
            "continuous-native-v1",
            feed,
            instrument.canonical_symbol,
            timeframe,
            native,
            adapter.parser_version,
        ]
    )
    with store.lock(key):
        previous = store.lookup(key, datetime.now(UTC), 7 * 86400) if live and not refresh else None
        if previous is not None and (
            previous.instrument.instrument_id != instrument.instrument_id
            or previous.instrument.canonical_symbol != instrument.canonical_symbol
            or previous.provenance.feed != feed
            or previous.provenance.frozen_source
            or previous.timeframe != native
            or previous.as_of > request.as_of
            or previous.provenance.requested_start > start
            or previous.bars[-1].session_date > target
        ):
            previous = None
        source = _native_bundle(
            adapter,
            instrument,
            request,
            calendar,
            start,
            target,
            native,
            feed,
            previous,
            spec.volume_unit,
            f"continuous-plugin:{spec.adapter}" if spec.uses_plugin else spec.adapter,
        )
        output = source
        intermediate = "1d" if timeframe == "1w" else timeframe
        if native != intermediate:
            output = resample_bundle(source, intermediate)
        if timeframe == "1w":
            output = as_weekly(output)
        if live:
            duration = minutes(timeframe)
            latest = (
                expected_starts(
                    calendar, instrument, request.as_of, timeframe, since=target, through=target
                )[-1]
                if duration
                else None
            )
            last = output.bars[-1]
            if last.session_date != target or (latest is not None and last.start_at != latest):
                raise DataError(f"STALE_CONTINUOUS: missing latest complete {timeframe} candle")
            store.remember(key, source)
        if timeframe == "60m" and "1d" in adapter.native_timeframes:
            daily_request = request.model_copy(update={"timeframe": "1d", "start": None})
            try:
                # Use the same feed and calendar, including its separate daily cache.
                daily = fetch_continuous(
                    daily_request, settings, instrument, refresh=refresh, adapter=adapter
                )
            except (DataError, SourceError):
                daily = None
            if daily is not None:
                output = output.model_copy(
                    update={"daily_context": daily.bars, "raw_daily_context": daily.raw_bars}
                )
        store.save(output)
        return output
