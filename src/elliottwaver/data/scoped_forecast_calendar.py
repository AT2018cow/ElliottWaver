"""Registered market phases used both in holdout scoring and in issued briefs."""

from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import Session, load_calendar, week_key
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.router import route_symbol
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import Instrument
from elliottwaver.timeframes import minutes

SCOPED_FORECAST_PHASES = {
    "nyse-arca-23h-v1": ("OVERNIGHT", "PRE_MARKET", "REGULAR", "POST_MARKET"),
    "cboe-vix-spot-v6": ("INDEX_GTH", "INDEX_RTH"),
}


def forecast_phases(profile: str, timeframe: str) -> tuple[str, ...]:
    return {"1d": ("SESSION",), "1w": ("WEEK",)}.get(timeframe, SCOPED_FORECAST_PHASES[profile])


@lru_cache(maxsize=256)
def forecast_instrument(symbol: str, profile: str) -> Instrument:
    instrument = route_symbol(symbol)
    if (
        profile == "nyse-arca-23h-v1"
        and instrument.market == "US"
        and instrument.asset_type == "EQUITY"
    ):
        return instrument.model_copy(update={"us_equity_calendar": profile})
    if profile == "cboe-vix-spot-v6" and instrument.canonical_symbol == "VIX":
        return instrument.model_copy(update={"us_native_index_calendar": profile})
    raise ValueError("Unknown forecast training session profile")


@lru_cache(maxsize=256)
def forecast_session_window(symbol: str, profile: str, start: date, end: date):
    instrument = forecast_instrument(symbol, profile)
    calendar = load_calendar(instrument, start, end, clip_to_coverage=True)
    opened = next((row.open_at for row in calendar.sessions if start <= row.date <= end), None)
    zone = ZoneInfo(instrument.timezone)
    fallback = datetime.combine(end + timedelta(days=1), time.min, zone)
    next_open = next((row.open_at for row in calendar.sessions if row.date > end), fallback)
    unknown = next((day for day in calendar.unverified_sessions if day > end), None)
    if unknown is not None:
        next_open = min(next_open, datetime.combine(unknown, time.min, zone))
    return opened, next_open


def signal_phase(session: Session, opened: datetime) -> str | None:
    if session.phases:
        return next(
            (phase.phase for phase in session.phases if phase.open_at <= opened < phase.close_at),
            None,
        )
    if session.break_start is not None and session.break_end is not None:
        if session.open_at <= opened < session.break_start:
            return "INDEX_GTH"
        if session.break_end <= opened < session.close_at:
            return "INDEX_RTH"
    return None


@lru_cache(maxsize=512)
def _session(symbol: str, profile: str, day: date) -> Session | None:
    try:
        instrument = forecast_instrument(symbol, profile)
        return load_calendar(instrument, day, day).session(day)
    except DataError:
        return None


def forecast_signal_phase(
    symbol: str,
    profile: str,
    timeframe: str,
    day: date,
    start: datetime,
    end: datetime,
) -> str | None:
    if timeframe == "1w":
        instrument = forecast_instrument(symbol, profile)
        monday = day - timedelta(days=(day.weekday() - instrument.week_start) % 7)
        sunday = monday + timedelta(days=6)
        try:
            calendar = load_calendar(instrument, monday, sunday, clip_to_coverage=True)
        except DataError:
            return None
        key = week_key(day, instrument.week_start)
        days = [
            row for row in calendar.sessions if week_key(row.date, instrument.week_start) == key
        ]
        if (
            days
            and calendar.verified_through >= sunday
            and not any(monday <= unknown <= sunday for unknown in calendar.unverified_sessions)
            and day == days[-1].date
            and (start, end) == (days[0].open_at, days[-1].close_at)
        ):
            return "WEEK"
        return None
    session = _session(symbol, profile, day)
    if session is None:
        return None
    if timeframe == "1d":
        return "SESSION" if (start, end) == (session.open_at, session.close_at) else None
    width = minutes(timeframe)
    if width is None:
        return None
    return (
        signal_phase(session, start) if (start, end) in intraday_windows(session, width) else None
    )
