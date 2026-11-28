from collections.abc import Sequence
from datetime import datetime, time
from zoneinfo import ZoneInfo

from elliottwaver.data.periods import sina_auction_empty, uses_sparse_sina_auction
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import Bar, Instrument, MarketDataBundle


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


def missing_sessions(bundle: MarketDataBundle, start=None) -> tuple:
    first = start or bundle.bars[0].session_date
    last = bundle.bars[-1].session_date
    observed = {b.session_date for b in bundle.bars}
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
            bundle.bars[0].session_date.isocalendar()[:2],
            bundle.bars[-1].session_date.isocalendar()[:2],
        )
        observed = {bar.session_date.isocalendar()[:2] for bar in bundle.bars}
        suspended = set(bundle.provenance.known_suspensions)
        weeks = {}
        active_weeks = set()
        for day in bundle.sessions:
            week = day.isocalendar()[:2]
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
    suspended = set(bundle.provenance.known_suspensions)
    zone = ZoneInfo(bundle.instrument.timezone)
    auction_sparse = uses_sparse_sina_auction(
        bundle.instrument, bundle.timeframe, bundle.provenance.feed
    )
    first, last = bundle.bars[0].start_at, bundle.bars[-1].start_at
    return tuple(
        stamp
        for stamp in bundle.expected_bar_starts
        if first <= stamp <= last
        and (start is None or stamp.astimezone(zone).date() >= start)
        and stamp not in present
        and stamp.astimezone(zone).date() not in suspended
        and not (auction_sparse and sina_auction_empty(stamp))
    )


def proof_gap_times(bundle: MarketDataBundle, start=None) -> tuple[datetime, ...]:
    """Represent either a missing session or a missing intraday bar on the evidence clock."""
    zone = ZoneInfo(bundle.instrument.timezone)
    return tuple(
        sorted(
            gap if isinstance(gap, datetime) else datetime.combine(gap, time.min, zone)
            for gap in missing_intervals(bundle, start)
        )
    )
