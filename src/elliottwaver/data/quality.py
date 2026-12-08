from collections.abc import Sequence
from datetime import datetime, time
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import (
    continuous_session_open,
    load_calendar,
    session_date_at,
    week_key,
)
from elliottwaver.data.periods import intraday_windows, sina_auction_empty, uses_sparse_sina_auction
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import Bar, Instrument, MarketDataBundle
from elliottwaver.timeframes import minutes


def stale_intraday_error(instrument: Instrument, last: Bar | None) -> DataError:
    message = "STALE_INTRADAY: 尚未收到本次需要的完整盘中 K 线。"
    if last is not None:
        zone = ZoneInfo(instrument.timezone)
        message += f" 最近一根结束于 {last.end_at.astimezone(zone):%Y-%m-%d %H:%M %Z}。"
        if last.observed_at is not None:
            message += f" 该根接收于 {last.observed_at.astimezone(zone):%Y-%m-%d %H:%M:%S %Z}。"
    return DataError(message)


def normalize_bars(bars: Sequence[Bar]) -> tuple[Bar, ...]:
    by_time = {}
    for bar in bars:
        if bar.start_at in by_time and by_time[bar.start_at].bar_id != bar.bar_id:
            raise DataError("Conflicting source revisions at the same bar timestamp")
        by_time[bar.start_at] = bar
    return tuple(by_time[key] for key in sorted(by_time))


def _matching_empty_intervals(bundle: MarketDataBundle) -> set[tuple[datetime, datetime]]:
    if not bundle.no_trade_intervals:
        return set()
    days = {row.session_date for row in bundle.no_trade_intervals}
    try:
        calendar = load_calendar(bundle.instrument, min(days), max(days))
    except DataError:
        return set()
    duration = minutes(bundle.timeframe)
    allowed = {
        (session.date, start, end)
        for session in calendar.sessions
        if session.date in days
        for start, end in (
            intraday_windows(session, duration)
            if duration is not None
            else ((session.open_at, session.close_at),)
        )
    }
    return {
        (row.start_at, row.end_at)
        for row in bundle.no_trade_intervals
        if (row.session_date, row.start_at, row.end_at) in allowed
    }


def missing_sessions(bundle: MarketDataBundle, start=None) -> tuple:
    first = start or bundle.bars[0].session_date
    last = bundle.bars[-1].session_date
    observed = {b.session_date for b in bundle.bars}
    empty = _matching_empty_intervals(bundle)
    observed.update(
        row.session_date for row in bundle.no_trade_intervals if (row.start_at, row.end_at) in empty
    )
    suspensions = set(bundle.provenance.known_suspensions)
    return tuple(
        day
        for day in bundle.sessions
        if first <= day <= last and day not in observed and day not in suspensions
    )


def missing_intervals(bundle: MarketDataBundle, start=None) -> tuple:
    if not bundle.expected_bar_starts:
        if bundle.timeframe == "1d":
            return missing_sessions(bundle, start)
        if bundle.timeframe != "1w":
            return ()
        first, last = (
            week_key(bundle.bars[0].session_date, bundle.instrument.week_start),
            week_key(bundle.bars[-1].session_date, bundle.instrument.week_start),
        )
        observed = {week_key(bar.session_date, bundle.instrument.week_start) for bar in bundle.bars}
        suspended = set(bundle.provenance.known_suspensions)
        weeks = {}
        active_weeks = set()
        for day in bundle.sessions:
            week = week_key(day, bundle.instrument.week_start)
            if first <= week <= last and week not in observed:
                weeks.setdefault(week, day)
                if day not in suspended:
                    active_weeks.add(week)
        return tuple(
            day
            for week, day in weeks.items()
            if week in active_weeks and (start is None or start <= day)
        )
    present = {b.start_at for b in bundle.bars}
    present.update(start_at for start_at, _ in _matching_empty_intervals(bundle))
    suspended = set(bundle.provenance.known_suspensions)
    auction_sparse = uses_sparse_sina_auction(
        bundle.instrument, bundle.timeframe, bundle.provenance.feed
    )
    first, last = (
        bundle.bars[0].start_at,
        (bundle.expected_bar_starts[-1] if bundle.no_trade_intervals else bundle.bars[-1].start_at),
    )
    gaps = tuple(
        stamp
        for stamp in bundle.expected_bar_starts
        if first <= stamp <= last
        and (start is None or session_date_at(bundle.instrument, stamp) >= start)
        and stamp not in present
        and session_date_at(bundle.instrument, stamp) not in suspended
        and not (auction_sparse and sina_auction_empty(stamp))
    )
    archive = bundle.instrument.us_archive_calendar
    if archive is None or minutes(bundle.timeframe) is None:
        return gaps
    first_day = max(bundle.bars[0].session_date, start or bundle.bars[0].session_date)
    last_day = bundle.bars[-1].session_date
    zone = ZoneInfo(bundle.instrument.timezone)
    unknown_days = (
        datetime.combine(day, time.min, zone)
        for day in archive.unverified_days
        if first_day <= day < last_day
    )
    return tuple(sorted((*gaps, *unknown_days)))


def proof_gap_times(bundle: MarketDataBundle, start=None) -> tuple[datetime, ...]:
    """Represent either a missing session or a missing intraday bar on the evidence clock."""
    zone = ZoneInfo(bundle.instrument.timezone)
    return tuple(
        sorted(
            gap
            if isinstance(gap, datetime)
            else (
                continuous_session_open(bundle.instrument, gap)
                if bundle.instrument.continuous_calendar
                else datetime.combine(gap, time.min, zone)
            )
            for gap in missing_intervals(bundle, start)
        )
    )
