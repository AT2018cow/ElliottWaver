"""Explicit exchange sessions; no weekday approximation on the live path."""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from importlib.metadata import version
from zoneinfo import ZoneInfo

from elliottwaver.errors import DataError, InputError
from elliottwaver.schemas.market import AnalysisRequest, ContinuousCalendar, Instrument
from elliottwaver.util import digest

XSHG_MIN_DATE = date(1991, 1, 2)


@dataclass(frozen=True)
class Session:
    date: date
    open_at: datetime
    close_at: datetime
    break_start: datetime | None = None
    break_end: datetime | None = None
    active_segments: tuple[tuple[datetime, datetime], ...] | None = None

    @property
    def trading_segments(self) -> tuple[tuple[datetime, datetime], ...]:
        if self.active_segments is not None:
            return self.active_segments
        if self.break_start is not None and self.break_end is not None:
            return ((self.open_at, self.break_start), (self.break_end, self.close_at))
        return ((self.open_at, self.close_at),)

    @property
    def first_trade_at(self) -> datetime:
        """Start of tradable time, distinct from a continuous daily candle's label."""
        return self.trading_segments[0][0]


@dataclass(frozen=True)
class TradingCalendar:
    sessions: tuple[Session, ...]
    version: str
    verified_through: date = date.max

    @property
    def dates(self) -> tuple[date, ...]:
        return tuple(s.date for s in self.sessions)

    def session(self, day: date) -> Session:
        result = next((s for s in self.sessions if s.date == day), None)
        if result is None:
            raise DataError(f"Date {day} is not in the verified exchange calendar")
        return result


def load_calendar(
    instrument: Instrument, start: date, end: date, *, clip_to_coverage: bool = False
) -> TradingCalendar:
    if policy := instrument.continuous_calendar:
        first, last = start - timedelta(days=40), end + timedelta(days=14)
        closed = set(policy.closed_dates)
        halts = _planned_windows(policy, first, last)
        halt_ends = tuple(end_at for _, end_at in halts)
        sessions = tuple(
            session
            for day in _dates(first, last)
            if day not in closed
            and (session := _continuous_session(policy, day, halts, halt_ends)) is not None
        )
        if not sessions:
            raise DataError(
                "CALENDAR_UNAVAILABLE: no open continuous sessions in the requested range"
            )
        return TradingCalendar(sessions, f"continuous-utc-v1/{digest(policy)[:16]}", last)
    try:
        import exchange_calendars as xcals
        import pandas as pd

        extended_end = end + timedelta(days=21)
        if instrument.market == "CN":
            from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar

            # The extra days are convenient for callers, not required data.
            # Providers already return a padded calendar. Resampling such an
            # input near the last known year must not invalidate covered days.
            through = XSHGExchangeCalendar.bound_max().date()
            if end > through and (not clip_to_coverage or start > through):
                raise ValueError("requested date exceeds the published XSHG holiday calendar")
            end = min(end, through)
            extended_end = min(extended_end, through)
        verified_through = min(end + timedelta(days=14), extended_end)
        calendar = xcals.get_calendar(
            "XNYS" if instrument.market == "US" else "XSHG",
            start=(
                max(start - timedelta(days=50), XSHG_MIN_DATE)
                if instrument.market == "CN"
                else start - timedelta(days=50)
            ),
            end=extended_end,
        )
        labels = calendar.sessions_in_range(
            max(start - timedelta(days=40), XSHG_MIN_DATE)
            if instrument.market == "CN"
            else start - timedelta(days=40),
            min(end + timedelta(days=14), calendar.last_session.date()),
        )
        sessions = tuple(
            Session(
                date=label.date(),
                open_at=calendar.session_open(label).to_pydatetime(),
                close_at=calendar.session_close(label).to_pydatetime(),
                break_start=calendar.session_break_start(label).to_pydatetime()
                if pd.notna(calendar.session_break_start(label))
                else None,
                break_end=calendar.session_break_end(label).to_pydatetime()
                if pd.notna(calendar.session_break_end(label))
                else None,
            )
            for label in labels
        )
        if not sessions:
            raise ValueError("calendar returned no sessions")
        identity = f"exchange-calendars/{version('exchange-calendars')}/{digest(sessions_payload(sessions))[:16]}"
        return TradingCalendar(sessions, identity, verified_through)
    except (ImportError, ValueError, KeyError, OverflowError) as exc:
        raise DataError(
            "CALENDAR_UNAVAILABLE: install exchange-calendars and verify its date coverage"
        ) from exc


def sessions_payload(sessions):
    return [(s.date, s.open_at, s.close_at, s.break_start, s.break_end) for s in sessions]


def _dates(first: date, last: date):
    return (first + timedelta(days=i) for i in range((last - first).days + 1))


def _planned_windows(policy: ContinuousCalendar, first: date, last: date):
    windows = [(rule.start_at, rule.end_at) for rule in policy.planned_halts]
    for rule in policy.recurring_halts:
        for day in _dates(
            max(first - timedelta(days=1), rule.effective_from or date.min),
            min(last + timedelta(days=1), rule.effective_through or date.max),
        ):
            if day.weekday() not in rule.weekdays:
                continue
            end_day = day + timedelta(days=rule.end_utc < rule.start_utc)
            windows.append(
                (
                    datetime.combine(day, rule.start_utc, UTC),
                    datetime.combine(end_day, rule.end_utc, UTC),
                )
            )
    merged = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _continuous_session(policy, day, halts, halt_ends):
    opened = datetime.combine(day, time(policy.day_start_utc_hour), UTC)
    closed = opened + timedelta(days=1)
    index = bisect_right(halt_ends, opened)
    if index == len(halts) or halts[index][0] >= closed:
        return Session(day, opened, closed)
    cursor = opened
    segments = []
    while index < len(halts):
        start, end = halts[index]
        if start >= closed:
            break
        if cursor < start:
            segments.append((cursor, start))
        cursor = end
        index += 1
    if cursor < closed:
        segments.append((cursor, closed))
    return Session(day, opened, closed, active_segments=tuple(segments)) if segments else None


def continuous_session_open(instrument: Instrument, day: date) -> datetime:
    policy = instrument.continuous_calendar
    if policy is None:
        raise ValueError("A continuous session requires its calendar policy")
    return datetime.combine(day, time(policy.day_start_utc_hour), UTC)


def session_date_at(instrument: Instrument, at: datetime) -> date:
    if policy := instrument.continuous_calendar:
        return (at.astimezone(UTC) - timedelta(hours=policy.day_start_utc_hour)).date()
    return at.astimezone(ZoneInfo(instrument.timezone)).date()


def anchor_session_date(request: AnalysisRequest, instrument: Instrument) -> date | None:
    if request.anchor_at is None:
        return request.anchor
    day = session_date_at(instrument, request.anchor_at)
    if request.anchor is not None and request.anchor != day:
        raise InputError("anchor date and timestamp disagree in the instrument calendar")
    if request.start and day < request.start:
        raise InputError("anchor cannot precede start")
    if request.end and day > request.end:
        raise InputError("anchor cannot follow end")
    return day


def week_key(day: date, week_start: int = 0) -> tuple[int, int]:
    aligned = day - timedelta(days=week_start) if week_start else day
    return aligned.isocalendar()[:2]


def intraday_delay(instrument: Instrument, buffer_minutes: int) -> timedelta:
    if policy := instrument.continuous_calendar:
        return timedelta(seconds=policy.delay_seconds)
    return timedelta(minutes=buffer_minutes if instrument.market == "US" else 0)


def instrument_bar_window(
    session: Session, instrument: Instrument, buffer_minutes: int
) -> tuple[datetime, datetime, datetime]:
    if instrument.continuous_calendar is not None:
        return session.open_at, session.close_at, session.close_at + intraday_delay(instrument, 0)
    return bar_window(session, instrument.market, buffer_minutes)


def session_label_cutoff(instrument: Instrument, day: date) -> datetime:
    if instrument.continuous_calendar is not None:
        return continuous_session_open(instrument, day + timedelta(days=1)) + intraday_delay(
            instrument, 0
        )
    return datetime.combine(day, time.max, ZoneInfo(instrument.timezone))


def bar_window(
    session: Session, market: str, buffer_minutes: int = 20
) -> tuple[datetime, datetime, datetime]:
    if market == "US":
        zone = ZoneInfo("America/New_York")
        start = datetime.combine(session.date, time.min, zone)
        end = datetime.combine(session.date + timedelta(days=1), time.min, zone)
    else:
        start, end = session.open_at, session.close_at
    return (
        start.astimezone(UTC),
        end.astimezone(UTC),
        (end + timedelta(minutes=buffer_minutes)).astimezone(UTC),
    )


def latest_analyzable(
    calendar: TradingCalendar,
    instrument: Instrument,
    as_of: datetime,
    buffer_minutes: int = 20,
    *,
    through: date | None = None,
) -> date:
    eligible = [
        s.date
        for s in calendar.sessions
        if (through is None or s.date <= through)
        and instrument_bar_window(s, instrument, buffer_minutes)[2] <= as_of
    ]
    if not eligible:
        raise DataError("No completed, available session in the calendar coverage")
    return eligible[-1]


def parse_as_of(
    text: str | None, instrument: Instrument, now: datetime, buffer_minutes: int = 20
) -> datetime:
    if text is None:
        return now.astimezone(UTC)
    try:
        if len(text) == 10:
            day = date.fromisoformat(text)
            if policy := instrument.continuous_calendar:
                halts = _planned_windows(policy, day, day)
                if (
                    day in policy.closed_dates
                    or _continuous_session(policy, day, halts, tuple(end_at for _, end_at in halts))
                    is None
                ):
                    raise ValueError("the continuous session is declared closed")
                result = session_label_cutoff(instrument, day)
            elif instrument.market == "US":
                result = datetime.combine(
                    day + timedelta(days=1), time.min, ZoneInfo(instrument.timezone)
                ) + timedelta(minutes=buffer_minutes)
            else:
                result = datetime.combine(day, time(15), ZoneInfo(instrument.timezone)) + timedelta(
                    minutes=buffer_minutes
                )
        else:
            result = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if result.tzinfo is None:
                raise ValueError("timestamp must include a timezone")
        if result > now:
            raise ValueError("requested session is not complete yet")
        return result.astimezone(UTC)
    except ValueError as exc:
        raise InputError(f"Invalid --as-of: {exc}") from exc
