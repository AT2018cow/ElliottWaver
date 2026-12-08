"""Market-aligned intraday windows and complete calendar-period aggregation."""

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import (
    Session,
    TradingCalendar,
    bar_window,
    instrument_bar_window,
    intraday_delay,
    load_calendar,
    scoped_snapshot_delay,
    session_date_at,
    week_key,
)
from elliottwaver.data.resample import weekly_bars
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import (
    Bar,
    Instrument,
    MarketDataBundle,
    NoTradeInterval,
    USMinuteCoverage,
    aggregate_range_source,
)
from elliottwaver.timeframes import TIMEFRAMES, minutes
from elliottwaver.util import digest

SINA_AUCTION_PROFILE = "cn_sina_1m_auction_sparse_v1"


class NoCompletePeriods(DataError):
    """The source may be available while the requested aggregate has no price bar."""

    def __init__(self, message: str, *, no_trades: tuple[NoTradeInterval, ...] = ()):
        super().__init__(message)
        self.no_trades = no_trades


def bar_available(bar: Bar, raw: Bar, live: bool) -> datetime:
    nominal = max(bar.usable_at, raw.usable_at)
    return max(nominal, raw.observed_at, bar.observed_at) if live else nominal


def coherent_bar_prices(
    bar: Bar, raw: Bar, adjustment: str, *, allow_close_only: bool = False
) -> bool:
    """Compare the prices a pair can attest without a coordinate conversion."""
    if adjustment not in {"none", "synthetic_no_actions"}:
        return True
    if allow_close_only and (bar.range_source != "OHLC" or raw.range_source != "OHLC"):
        # A missing range cannot contradict a known one or attest its wicks.
        # The caller must still require both ranges for any wick condition.
        return bar.close == raw.close
    return (bar.open, bar.high, bar.low, bar.close) == (raw.open, raw.high, raw.low, raw.close)


def daily_window(
    session: Session, bundle: MarketDataBundle, buffer: int
) -> tuple[datetime, datetime, datetime]:
    provenance = bundle.provenance
    market = bundle.instrument.market
    if (
        bundle.instrument.continuous_calendar is not None
        or bundle.instrument.us_session_profile is not None
    ):
        return instrument_bar_window(session, bundle.instrument, buffer)
    if (
        provenance.source_timeframe in TIMEFRAMES
        and provenance.source_timeframe.endswith("m")
        and provenance.aggregation == f"{provenance.source_timeframe}->1d"
    ):
        # Unlike native U.S. date labels, a derived day spans the exchange session.
        delay = timedelta(minutes=buffer if market == "US" else 0)
        return session.open_at, session.close_at, session.close_at + delay
    return bar_window(session, market, buffer)


def covers_daily_session(
    bar: Bar,
    raw: Bar,
    bundle: MarketDataBundle,
    session_date: date,
    opened: datetime,
    closed: datetime,
) -> bool:
    windows = {(opened, closed)}
    if (
        bundle.instrument.market == "US"
        and bundle.instrument.us_session_profile is None
        and (
            bundle.provenance.provider in {"alpaca", "synthetic_demo", "synthetic_fixture"}
            or bundle.provenance.feed in {"yahoo", "yahoo-index", "massive-index"}
        )
    ):
        native_start, native_end, _ = bar_window(Session(session_date, opened, closed), "US", 0)
        windows.add((native_start, native_end))
    return all(
        row.is_final and row.session_date == session_date and (row.start_at, row.end_at) in windows
        for row in (bar, raw)
    )


def has_unverified_ranges(bundle: MarketDataBundle, as_of: datetime, *, live: bool) -> bool:
    return any(
        (bar.range_source != "OHLC" or raw.range_source != "OHLC")
        and bar_available(bar, raw, live) <= as_of
        for bar, raw in zip(bundle.bars, bundle.raw_bars, strict=True)
    )


def available_pairs(
    bars: Sequence[Bar],
    raw_bars: Sequence[Bar],
    cutoff: datetime,
    *,
    through=None,
    end=None,
    observed_by: datetime | None = None,
) -> tuple[tuple[Bar, Bar], ...]:
    """Filter the already timestamp-aligned series together at the decision cutoff."""
    return tuple(
        (bar, raw)
        for bar, raw in zip(bars, raw_bars, strict=True)
        if bar.is_final
        and raw.is_final
        and max(bar.usable_at, raw.usable_at) <= cutoff
        and (observed_by is None or bar_available(bar, raw, True) <= observed_by)
        and (through is None or bar.session_date <= through)
        and (end is None or bar.end_at <= end)
    )


def uses_sparse_sina_auction(instrument: Instrument, timeframe: str, feed: str) -> bool:
    return (
        timeframe == "1m"
        and feed == "sina"
        and instrument.market == "CN"
        and instrument.asset_type == "EQUITY"
    )


def sina_auction_empty(opened: datetime) -> bool:
    local = opened.astimezone(ZoneInfo("Asia/Shanghai"))
    return local.date() >= date(2018, 8, 20) and local.time() in {time(14, 57), time(14, 58)}


def intraday_windows(session: Session, duration_minutes: int, *, auction_sparse=False):
    if duration_minutes < 1:
        raise ValueError("positive interval required")
    span = timedelta(minutes=duration_minutes)
    for start, end in session.trading_segments:
        # Keep the source's normal clock grid through a continuous-market halt.
        # A boundary bucket can have one trading fragment on either side.
        while start < end:
            remaining = span
            if session.active_segments is not None:
                remaining -= (start - session.open_at) % span
            closed = min(start + remaining, end)
            if not (auction_sparse and duration_minutes == 1 and sina_auction_empty(start)):
                yield start, closed
            start = closed


def intraday_gap_bounds(
    bundle: MarketDataBundle, starts: Sequence[datetime]
) -> tuple[tuple[datetime, datetime], ...]:
    """Use verified slot ends when a gap may be a halt-clipped candle."""
    duration = minutes(bundle.timeframe)
    if not starts or duration is None:
        return ()
    step = timedelta(minutes=duration)
    days = {session_date_at(bundle.instrument, stamp) for stamp in starts}
    try:
        calendar = load_calendar(bundle.instrument, min(days), max(days))
    except DataError:
        ends = {}
    else:
        wanted = set(starts)
        ends = {
            opened: closed
            for session in calendar.sessions
            if session.date in days
            for opened, closed in intraday_windows(session, duration)
            if opened in wanted
        }
    return tuple((stamp, ends.get(stamp, stamp + step)) for stamp in starts)


def target_session(
    calendar: TradingCalendar, instrument: Instrument, as_of, timeframe, end, buffer_minutes=20
):
    duration = minutes(timeframe)
    eligible = []
    if duration:
        delay = intraday_delay(instrument, buffer_minutes)
        eligible = [
            s.date
            for s in calendar.sessions
            if s.date <= end
            and any(closed + delay <= as_of for _, closed in intraday_windows(s, duration))
        ]
    elif timeframe == "1w":
        groups = {}
        for s in calendar.sessions:
            groups.setdefault(week_key(s.date, instrument.week_start), []).append(s)
        unknown = {week_key(day, instrument.week_start) for day in calendar.unverified_sessions}
        eligible = [
            group[-1].date
            for week, group in groups.items()
            if week not in unknown
            and group[-1].date <= end
            and instrument_bar_window(group[-1], instrument, buffer_minutes)[2] <= as_of
        ]
    else:
        eligible = [
            s.date
            for s in calendar.sessions
            if s.date <= end and instrument_bar_window(s, instrument, buffer_minutes)[2] <= as_of
        ]
    if not eligible:
        raise DataError("No completed available bar for this timeframe")
    return max(eligible)


def expected_starts(
    calendar,
    instrument,
    as_of,
    timeframe,
    *,
    buffer_minutes=20,
    through=None,
    since=None,
    auction_sparse=False,
):
    duration = minutes(timeframe)
    if not duration:
        return ()
    delay = intraday_delay(instrument, buffer_minutes)
    return tuple(
        opened
        for s in calendar.sessions
        if (through is None or s.date <= through) and (since is None or s.date >= since)
        for opened, closed in intraday_windows(
            s, duration, auction_sparse=auction_sparse and instrument.market == "CN"
        )
        if closed + delay <= as_of
    )


def aggregate_intraday(
    bars: Sequence[Bar],
    calendar: TradingCalendar,
    instrument: Instrument,
    timeframe: str,
    as_of: datetime,
    buffer_minutes=20,
    *,
    auction_sparse=False,
) -> tuple[Bar, ...]:
    duration = minutes(timeframe)
    if duration is None:
        raise ValueError("intraday timeframe required")
    result = []
    i = 0
    delay = intraday_delay(instrument, buffer_minutes)
    for session in calendar.sessions:
        for opened, closed in intraday_windows(session, duration):
            if closed + delay > as_of:
                continue
            while i < len(bars) and bars[i].start_at < opened:
                i += 1
            j = i
            group = []
            cursor = opened
            while j < len(bars) and bars[j].start_at < closed:
                bar = bars[j]
                while auction_sparse and cursor < bar.start_at and sina_auction_empty(cursor):
                    cursor += timedelta(minutes=1)
                if (
                    bar.start_at != cursor
                    or bar.end_at > closed
                    or not bar.is_final
                    or bar.usable_at > as_of
                ):
                    break
                group.append(bar)
                cursor = bar.end_at
                j += 1
            if not group or cursor != closed:
                continue
            result.append(
                Bar(
                    start_at=opened,
                    end_at=closed,
                    available_at=max(closed + delay, max(b.usable_at for b in group)),
                    observed_at=max(b.observed_at for b in group),
                    session_date=session.date,
                    open=group[0].open,
                    close=group[-1].close,
                    high=max(b.high for b in group),
                    low=min(b.low for b in group),
                    range_source=aggregate_range_source(group),
                    volume=sum(b.volume for b in group)
                    if all(b.volume is not None for b in group)
                    else None,
                    amount=sum(b.amount for b in group)
                    if all(b.amount is not None for b in group)
                    else None,
                    source_revision=digest([b.bar_id for b in group]),
                )
            )
            i = j
    return tuple(result)


def as_weekly(bundle: MarketDataBundle) -> MarketDataBundle:
    if bundle.timeframe != "1d":
        raise DataError("Weekly aggregation requires daily input")
    days = bundle.sessions
    if archive := bundle.instrument.us_archive_calendar:
        days = tuple(
            day
            for day in days
            if archive.first_day <= day - timedelta(days=day.weekday())
            and day + timedelta(days=6 - day.weekday()) <= archive.last_day
        )
    bars = weekly_bars(bundle.bars, days, week_start=bundle.instrument.week_start)
    raw = weekly_bars(bundle.raw_bars, days, week_start=bundle.instrument.week_start)
    if not bars:
        raise DataError("No complete weeks are available")
    extended = bundle.instrument.us_session_profile is not None
    provenance = bundle.provenance.model_copy(
        update={
            "basis_date": bars[-1].session_date,
            "source_timeframe": "1d" if extended else bundle.provenance.source_timeframe or "1d",
            **({"aggregation": "1d->1w"} if extended else {}),
        }
    )
    groups = {}
    for day in days:
        groups.setdefault(week_key(day, bundle.instrument.week_start), []).append(day)
    if extended:
        calendar = load_calendar(bundle.instrument, bundle.sessions[0], bundle.sessions[-1])
        by_day = {session.date: session.open_at for session in calendar.sessions}
        expected = tuple(
            by_day[group[0]]
            for group in groups.values()
            if group[-1] <= bars[-1].session_date and group[0] in by_day
        )
    else:
        zone = ZoneInfo(bundle.instrument.timezone)
        start_time = bundle.bars[0].start_at.astimezone(zone).timetz()
        expected = tuple(
            datetime.combine(group[0], start_time)
            for group in groups.values()
            if group[-1] <= bars[-1].session_date
        )
    return MarketDataBundle(
        instrument=bundle.instrument,
        timeframe="1w",
        as_of=bundle.as_of,
        bars=bars,
        raw_bars=raw,
        provenance=provenance,
        sessions=bundle.sessions,
        factors=bundle.factors,
        # Retain observed daily closes even when an incomplete week has no weekly OHLC.
        daily_context=bundle.bars,
        raw_daily_context=bundle.raw_bars,
        expected_bar_starts=expected,
        us_official_closes=bundle.us_official_closes,
        us_halts=bundle.us_halts,
        native_index_boundary_points=bundle.native_index_boundary_points,
    )


def _aggregate_covered_us_periods(
    bundle: MarketDataBundle | USMinuteCoverage,
    calendar: TradingCalendar,
    target: str,
    cutoff: datetime,
    buffer_minutes: int,
) -> tuple[tuple[Bar, ...], tuple[Bar, ...], tuple[NoTradeInterval, ...], tuple[datetime, ...]]:
    """An interval can be covered by trades, empty receipts, or a mixture."""
    source_minutes = minutes(bundle.timeframe)
    if source_minutes is None:
        raise DataError("An intraday series is required to aggregate no-trade receipts")
    duration = minutes(target)
    delay = intraday_delay(bundle.instrument, buffer_minutes)
    pairs = (
        {p[0].start_at: p for p in available_pairs(bundle.bars, bundle.raw_bars, cutoff)}
        if isinstance(bundle, MarketDataBundle)
        else {}
    )
    empty = {
        row.start_at: row
        for row in bundle.no_trade_intervals
        if row.available_at <= cutoff and (not row.halt_evidence_ids or row.usable_at <= cutoff)
    }
    bars: list[Bar] = []
    raw: list[Bar] = []
    no_trades: list[NoTradeInterval] = []
    proposed = []
    for session in calendar.sessions:
        source_grid = tuple(intraday_windows(session, source_minutes))
        target_grid = (
            tuple(intraday_windows(session, duration))
            if duration is not None
            else ((session.open_at, session.close_at),)
        )
        position = 0
        for opened, closed in target_grid:
            nominal = closed + delay
            if nominal > cutoff:
                break
            proposed.append(opened)
            group = []
            missing = []
            unverified = False
            while position < len(source_grid) and source_grid[position][0] < closed:
                first, last = source_grid[position]
                position += 1
                if first < opened or last > closed:
                    unverified = True
                elif (pair := pairs.get(first)) is not None and all(
                    bar.end_at == last for bar in pair
                ):
                    group.append(pair)
                elif (proof := empty.get(first)) is not None and proof.end_at == last:
                    missing.append(proof)
                else:
                    unverified = True
            if unverified or not (group or missing):
                continue
            receipt_ids = [row.receipt_sha256 for row in missing]
            halt_ids = tuple(sorted({key for row in missing for key in row.halt_evidence_ids}))
            available = max(
                [nominal, *(row.available_at for row in missing)]
                + [bar.usable_at for pair in group for bar in pair]
                + [row.usable_at for row in missing if row.halt_evidence_ids]
            )
            observed = max(
                [row.observed_at for row in missing]
                + [bar.observed_at for pair in group for bar in pair]
            )
            if not group:
                no_trades.append(
                    NoTradeInterval(
                        start_at=opened,
                        end_at=closed,
                        session_date=session.date,
                        available_at=available,
                        observed_at=observed,
                        receipt_sha256=digest([opened, closed, receipt_ids]),
                        excluded_prints=sum(row.excluded_prints for row in missing),
                        halt_evidence_ids=halt_ids,
                    )
                )
                continue
            for side, output in zip(zip(*group, strict=True), (bars, raw), strict=True):
                output.append(
                    Bar(
                        start_at=opened,
                        end_at=closed,
                        session_date=session.date,
                        available_at=available,
                        observed_at=observed,
                        open=side[0].open,
                        high=max(bar.high for bar in side),
                        low=min(bar.low for bar in side),
                        close=side[-1].close,
                        volume=sum(bar.volume for bar in side)
                        if all(bar.volume is not None for bar in side)
                        else None,
                        amount=sum(bar.amount for bar in side)
                        if all(bar.amount is not None for bar in side)
                        else None,
                        range_source=aggregate_range_source(side),
                        source_revision=digest([[bar.bar_id for bar in side], receipt_ids]),
                    )
                )
    latest = max((row.start_at for row in (*bars, *no_trades)), default=None)
    expected = (
        tuple(at for at in proposed if latest is not None and at <= latest) if duration else ()
    )
    return tuple(bars), tuple(raw), tuple(no_trades), expected


def resample_empty_minutes(
    coverage: USMinuteCoverage,
    calendar: TradingCalendar,
    target: str,
    buffer_minutes: int,
) -> tuple[NoTradeInterval, ...]:
    """Use the priced resampler's exact proof rules without inventing a source bar."""
    if target == "1m":
        return coverage.no_trade_intervals
    return _aggregate_covered_us_periods(
        coverage, calendar, target, coverage.as_of, buffer_minutes
    )[2]


def resample_bundle(
    bundle: MarketDataBundle,
    target_timeframe: str,
    *,
    as_of: datetime | None = None,
    buffer_minutes: int | None = None,
    calendar: TradingCalendar | None = None,
) -> MarketDataBundle:
    """Derive a coarser intraday/daily background from the same source bundle."""
    target_timeframe = str(target_timeframe)
    source_timeframe = bundle.timeframe
    if target_timeframe == source_timeframe:
        return bundle
    if source_timeframe == "1d" and target_timeframe == "1w":
        return as_weekly(bundle)
    cutoff = as_of or bundle.as_of
    extended = bundle.instrument.us_session_profile is not None
    if buffer_minutes is None:
        buffer_minutes = scoped_snapshot_delay(bundle) or 0
    if extended:
        cutoff = min(cutoff, bundle.as_of)
        if (origin := bundle.provenance.us_history) and origin.receipt_cutoff is not None:
            received = origin.receipts_at(bundle.as_of, cutoff)
            if origin.revision_floor is not None and received < origin.revision_floor:
                raise DataError("US_HISTORY_REVISION_REWIND_UNAVAILABLE: use the original versions")
            if received < origin.receipt_cutoff:
                pairs = available_pairs(bundle.bars, bundle.raw_bars, cutoff, observed_by=received)
                if not pairs:
                    raise NoCompletePeriods(
                        "Not enough historical receipts for background aggregation"
                    )
                prices, raw_prices = zip(*pairs, strict=True)
                bundle = bundle.model_copy(
                    update={
                        "bars": prices,
                        "raw_bars": raw_prices,
                        "no_trade_intervals": tuple(
                            row for row in bundle.no_trade_intervals if row.usable_at <= received
                        ),
                        "native_index_boundary_points": tuple(
                            row
                            for row in bundle.native_index_boundary_points
                            if row.observed_at <= received
                        ),
                        "provenance": bundle.provenance.model_copy(
                            update={
                                "us_history": origin.model_copy(
                                    update={"receipt_cutoff": received}
                                ),
                            }
                        ),
                    }
                )
        if target_timeframe == "1w":
            return as_weekly(
                resample_bundle(
                    bundle, "1d", as_of=cutoff, buffer_minutes=buffer_minutes, calendar=calendar
                )
            )
    if calendar is None:
        calendar = load_calendar(bundle.instrument, bundle.sessions[0], bundle.sessions[-1])
    auction_sparse = uses_sparse_sina_auction(
        bundle.instrument, source_timeframe, bundle.provenance.feed
    )
    duration = minutes(target_timeframe)
    no_trades = ()
    if (
        extended
        and bundle.no_trade_intervals
        and (duration is not None or target_timeframe == "1d")
    ):
        bars, raw, no_trades, expected = _aggregate_covered_us_periods(
            bundle, calendar, target_timeframe, cutoff, buffer_minutes
        )
        aggregation = f"{source_timeframe}->{target_timeframe}"
    elif duration is not None:
        pairs = available_pairs(bundle.bars, bundle.raw_bars, cutoff)
        analysis_input, raw_input = zip(*pairs, strict=True) if pairs else ((), ())
        bars = aggregate_intraday(
            analysis_input,
            calendar,
            bundle.instrument,
            target_timeframe,
            cutoff,
            buffer_minutes=buffer_minutes,
            auction_sparse=auction_sparse,
        )
        raw = aggregate_intraday(
            raw_input,
            calendar,
            bundle.instrument,
            target_timeframe,
            cutoff,
            buffer_minutes=buffer_minutes,
            auction_sparse=auction_sparse,
        )
        expected = expected_starts(
            calendar,
            bundle.instrument,
            cutoff,
            target_timeframe,
            buffer_minutes=buffer_minutes,
            since=bundle.sessions[0],
        )
        if bars:
            expected = tuple(item for item in expected if item <= bars[-1].start_at)
        aggregation = f"{source_timeframe}->{target_timeframe}"
    elif target_timeframe == "1d":
        source_duration = minutes(source_timeframe)
        if source_duration is None:
            raise DataError("Daily background requires intraday source bars")
        bars = []
        raw = []
        by_session = {}
        for pair in available_pairs(bundle.bars, bundle.raw_bars, cutoff):
            by_session.setdefault(pair[0].session_date, []).append(pair)

        def daily_row(group, session):
            available = max(bar.usable_at for bar in group)
            if bundle.instrument.continuous_calendar is not None or extended:
                available = max(
                    available,
                    instrument_bar_window(session, bundle.instrument, buffer_minutes)[2],
                )
            return Bar(
                start_at=session.open_at,
                end_at=session.close_at,
                available_at=available,
                observed_at=max(bar.observed_at for bar in group),
                session_date=session.date,
                open=group[0].open,
                close=group[-1].close,
                high=max(bar.high for bar in group),
                low=min(bar.low for bar in group),
                range_source=aggregate_range_source(group),
                volume=sum(bar.volume for bar in group)
                if all(bar.volume is not None for bar in group)
                else None,
                amount=sum(bar.amount for bar in group)
                if all(bar.amount is not None for bar in group)
                else None,
                source_revision=digest([bar.bar_id for bar in group]),
            )

        for session in calendar.sessions:
            if (
                bundle.instrument.continuous_calendar is not None or extended
            ) and instrument_bar_window(session, bundle.instrument, buffer_minutes)[2] > cutoff:
                continue
            windows = tuple(
                intraday_windows(session, source_duration, auction_sparse=auction_sparse)
            )
            pairs = by_session.get(session.date)
            if not windows or not pairs:
                continue
            group, raw_group = zip(*pairs, strict=True)
            if any(
                tuple((bar.start_at, bar.end_at) for bar in side) != windows
                for side in (group, raw_group)
            ):
                continue
            bars.append(daily_row(group, session))
            raw.append(daily_row(raw_group, session))
        expected = ()
        aggregation = f"{source_timeframe}->1d"
    else:
        raise DataError(f"Unsupported background resample: {source_timeframe}->{target_timeframe}")
    if not bars:
        raise NoCompletePeriods(
            f"Background resample produced no {target_timeframe} bars", no_trades=no_trades
        )
    if len(bars) != len(raw):
        raise DataError("Background raw and adjusted bars do not align")
    provenance = bundle.provenance.model_copy(
        update={
            "source_timeframe": source_timeframe,
            "aggregation": aggregation,
            "coverage_start": bars[0].session_date,
            "coverage_end": bars[-1].session_date,
            "coverage_reason": "DERIVED_BACKGROUND",
            "price_coordinate_id": (
                bundle.provenance.price_coordinate_id
                if bundle.instrument.us_native_index_calendar
                else digest(["background", bundle.provenance.price_coordinate_id, aggregation])
            ),
            "basis_date": bars[-1].session_date,
            "warnings": (*bundle.provenance.warnings, f"DERIVED_BACKGROUND: {aggregation}"),
        }
    )
    return bundle.model_copy(
        update={
            "timeframe": target_timeframe,
            "bars": tuple(bars),
            "raw_bars": tuple(raw),
            "sessions": calendar.dates,
            "expected_bar_starts": expected,
            "no_trade_intervals": no_trades,
            "provenance": provenance,
            **(
                {
                    "as_of": cutoff,
                    "us_official_closes": tuple(
                        row for row in bundle.us_official_closes if row.source_at <= cutoff
                    ),
                    "us_halts": tuple(
                        row for row in bundle.us_halts if row.resume.effective_at <= cutoff
                    ),
                    "native_index_boundary_points": tuple(
                        row
                        for row in bundle.native_index_boundary_points
                        if row.nominal_at <= cutoff
                    ),
                }
                if extended
                else {}
            ),
        }
    )


def background_bundle(
    bundle: MarketDataBundle, target_timeframe: str, *, as_of: datetime
) -> MarketDataBundle:
    """Use the source's native daily bars for the hourly brief's background."""
    if target_timeframe != "1d":
        return resample_bundle(bundle, target_timeframe, as_of=as_of)
    if bundle.instrument.us_session_profile is not None:
        return resample_bundle(bundle, "1d", as_of=as_of)
    pairs = available_pairs(bundle.daily_context, bundle.raw_daily_context, as_of)
    if not pairs:
        if bundle.instrument.continuous_calendar is not None:
            return resample_bundle(bundle, "1d", as_of=as_of)
        raise DataError("NATIVE_DAILY_UNAVAILABLE: 截止时刻没有可用的原生日线")
    bars, raw = zip(*pairs, strict=True)
    calendar = load_calendar(bundle.instrument, bars[0].session_date, bars[-1].session_date)
    provenance = bundle.provenance.model_copy(
        update={
            "source_timeframe": "1d",
            "aggregation": "none",
            "coverage_start": bars[0].session_date,
            "coverage_end": bars[-1].session_date,
            "coverage_reason": "NATIVE_DAILY_BACKGROUND",
            "session_profile": "provider_native_daily",
            "calendar_version": calendar.version,
            "price_coordinate_id": digest(
                ["native-daily-background", bundle.provenance.price_coordinate_id, bars]
            ),
            "basis_date": bars[-1].session_date,
        }
    )
    return bundle.model_copy(
        update={
            "timeframe": "1d",
            "bars": bars,
            "raw_bars": raw,
            "sessions": calendar.dates,
            "expected_bar_starts": (),
            "provenance": provenance,
        }
    )
