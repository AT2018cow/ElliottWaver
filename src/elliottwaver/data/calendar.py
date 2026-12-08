"""Explicit exchange sessions; no weekday approximation on the live path."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from importlib.metadata import version
from typing import Literal
from zoneinfo import ZoneInfo

from elliottwaver.data.us_equity_calendar import (
    ARCA_23H_EARLY_CLOSES,
    ARCA_23H_FIRST_SESSION,
    ARCA_23H_VERIFIED_THROUGH,
    arca_23h_is_session,
)
from elliottwaver.data.us_index_calendar import (
    VIX_CLOSED,
    VIX_FIRST_VERIFIED,
    VIX_GTH,
    VIX_PUBLICATION_PROFILE,
    VIX_RTH,
    VIX_UNVERIFIED,
    VIX_VERIFIED_THROUGH,
)
from elliottwaver.errors import DataError, InputError
from elliottwaver.schemas.market import (
    AnalysisRequest,
    ContinuousCalendar,
    Instrument,
    MarketDataBundle,
    USArchiveCalendar,
    USArchivePhase,
)
from elliottwaver.util import digest

XSHG_MIN_DATE = date(1991, 1, 2)
NEW_YORK = ZoneInfo("America/New_York")
SessionPhase = Literal["OVERNIGHT", "PRE_MARKET", "REGULAR", "POST_MARKET"]


@dataclass(frozen=True)
class PhaseWindow:
    phase: USArchivePhase
    open_at: datetime
    close_at: datetime


@dataclass(frozen=True)
class Session:
    date: date
    open_at: datetime
    close_at: datetime
    break_start: datetime | None = None
    break_end: datetime | None = None
    active_segments: tuple[tuple[datetime, datetime], ...] | None = None
    phases: tuple[PhaseWindow, ...] = ()

    @property
    def trading_segments(self) -> tuple[tuple[datetime, datetime], ...]:
        if self.active_segments is not None:
            return self.active_segments
        if self.phases:
            return tuple((phase.open_at, phase.close_at) for phase in self.phases)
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
    unverified_sessions: tuple[date, ...] = ()

    @property
    def dates(self) -> tuple[date, ...]:
        days = tuple(s.date for s in self.sessions)
        return (
            tuple(sorted((*days, *self.unverified_sessions))) if self.unverified_sessions else days
        )

    def session(self, day: date) -> Session:
        if day in self.unverified_sessions:
            if self.version.startswith("us-archive-v1:"):
                raise DataError(f"US_ARCHIVE_WINDOW_UNVERIFIED: {day} has no verified schedule")
            raise DataError(f"NATIVE_INDEX_WINDOW_UNVERIFIED: {day} has no verified spot schedule")
        result = next((s for s in self.sessions if s.date == day), None)
        if result is None:
            raise DataError(f"Date {day} is not in the verified exchange calendar")
        return result

    def session_at(self, stamp: datetime) -> Session | None:
        return next(
            (
                session
                for session in self.sessions
                if session.open_at <= stamp < session.close_at
                and any(a <= stamp < b for a, b in session.trading_segments)
            ),
            None,
        )


def load_calendar(
    instrument: Instrument, start: date, end: date, *, clip_to_coverage: bool = False
) -> TradingCalendar:
    if instrument.us_equity_calendar is not None:
        return _arca_23h_calendar(start, end, clip_to_coverage=clip_to_coverage)
    if instrument.us_native_index_calendar:
        return _vix_spot_calendar(start, end, clip_to_coverage=clip_to_coverage)
    if archive := instrument.us_archive_calendar:
        return _archive_us_calendar(archive, start, end, clip_to_coverage=clip_to_coverage)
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


def _archive_us_calendar(
    policy: USArchiveCalendar,
    start: date,
    end: date,
    *,
    clip_to_coverage: bool,
) -> TradingCalendar:
    if (
        start > end
        or end < policy.first_day
        or start > policy.last_day
        or (end > policy.last_day and not clip_to_coverage)
    ):
        raise DataError("CALENDAR_UNAVAILABLE: date is outside the supplied U.S. archive schedule")
    first = max(policy.first_day, start - timedelta(days=40))
    last = min(policy.last_day, end + timedelta(days=14))
    return TradingCalendar(
        tuple(
            Session(
                row.day,
                row.windows[0].start_at,
                row.windows[-1].end_at,
                phases=tuple(PhaseWindow(w.phase, w.start_at, w.end_at) for w in row.windows),
            )
            for row in policy.sessions
            if first <= row.day <= last
        ),
        f"{policy.profile}/{digest(policy)[:16]}",
        last,
        tuple(day for day in policy.unverified_days if first <= day <= last),
    )


def sessions_payload(sessions):
    return [(s.date, s.open_at, s.close_at, s.break_start, s.break_end) for s in sessions]


def _dates(first: date, last: date):
    return (first + timedelta(days=i) for i in range((last - first).days + 1))


def _arca_23h_calendar(start: date, end: date, *, clip_to_coverage: bool) -> TradingCalendar:
    if (
        start > end
        or end < ARCA_23H_FIRST_SESSION
        or start > ARCA_23H_VERIFIED_THROUGH
        or (end > ARCA_23H_VERIFIED_THROUGH and not clip_to_coverage)
    ):
        raise DataError("CALENDAR_UNAVAILABLE: outside the published NYSE Arca 23-hour schedule")
    first = max(ARCA_23H_FIRST_SESSION, max(start, ARCA_23H_FIRST_SESSION) - timedelta(days=40))
    last = min(ARCA_23H_VERIFIED_THROUGH, min(end, ARCA_23H_VERIFIED_THROUGH) + timedelta(days=14))
    sessions = tuple(
        _arca_23h_session(day) for day in _dates(first, last) if arca_23h_is_session(day)
    )
    identity = digest(
        [(s.date, [(p.phase, p.open_at, p.close_at) for p in s.phases]) for s in sessions]
    )
    return TradingCalendar(sessions, f"nyse-arca-23h-v1/{identity[:16]}", last)


def _arca_23h_session(day: date) -> Session:
    early = day in ARCA_23H_EARLY_CLOSES
    opened = datetime.combine(day - timedelta(days=1), time(21), NEW_YORK).astimezone(UTC)
    edges = (time(4), time(9, 30), time(13 if early else 16), time(17 if early else 20))
    overnight_end, core_open, core_close, closed = (
        datetime.combine(day, edge, NEW_YORK).astimezone(UTC) for edge in edges
    )
    return Session(
        day,
        opened,
        closed,
        phases=(
            PhaseWindow("OVERNIGHT", opened, overnight_end),
            PhaseWindow("PRE_MARKET", overnight_end, core_open),
            PhaseWindow("REGULAR", core_open, core_close),
            PhaseWindow("POST_MARKET", core_close, closed),
        ),
    )


def _vix_spot_calendar(start: date, end: date, *, clip_to_coverage: bool) -> TradingCalendar:
    if (
        start > end
        or end < VIX_FIRST_VERIFIED
        or start > VIX_VERIFIED_THROUGH
        or (end > VIX_VERIFIED_THROUGH and not clip_to_coverage)
    ):
        raise DataError("CALENDAR_UNAVAILABLE: outside the published VIX spot schedule")
    first = max(VIX_FIRST_VERIFIED, start - timedelta(days=40))
    last = min(VIX_VERIFIED_THROUGH, end + timedelta(days=14))
    sessions, unknown = [], []
    for day in _dates(first, last):
        if day in VIX_CLOSED or day.weekday() >= 5:
            continue
        if day in VIX_UNVERIFIED:
            unknown.append(day)
            continue
        begin, gate, reopen, closed = (
            datetime.combine(day, edge, NEW_YORK).astimezone(UTC) for edge in (*VIX_GTH, *VIX_RTH)
        )
        sessions.append(Session(day, begin, closed, gate, reopen))
    token = digest([sessions_payload(sessions), unknown])[:16]
    return TradingCalendar(
        tuple(sessions), f"{VIX_PUBLICATION_PROFILE}/{token}", last, tuple(unknown)
    )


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
    local = at.astimezone(ZoneInfo(instrument.timezone))
    day = local.date()
    if archive := instrument.us_archive_calendar:
        index = bisect_left(archive.sessions, day, key=lambda row: row.day)
        for row in archive.sessions[index : index + 2]:
            if row.windows[0].start_at <= at < row.windows[-1].end_at:
                return row.day
        return day
    if instrument.us_equity_calendar is not None and local.hour >= 21:
        tomorrow = day + timedelta(days=1)
        if arca_23h_is_session(tomorrow):
            return tomorrow
    return day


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


def scoped_snapshot_delay(bundle: MarketDataBundle | None) -> int | None:
    """Read the frozen nominal delay of a versioned U.S. session, including zero."""
    if bundle is None or bundle.instrument.us_session_profile is None:
        return None
    return bundle.provenance.nominal_session_delay_minutes


def snapshot_buffer_minutes(bundle: MarketDataBundle | None, configured_minutes: int) -> int:
    delay = scoped_snapshot_delay(bundle)
    return configured_minutes if delay is None else delay


def instrument_bar_window(
    session: Session, instrument: Instrument, buffer_minutes: int
) -> tuple[datetime, datetime, datetime]:
    if instrument.continuous_calendar is not None or instrument.us_session_profile is not None:
        delay = intraday_delay(instrument, buffer_minutes)
        return session.open_at, session.close_at, session.close_at + delay
    return bar_window(session, instrument.market, buffer_minutes)


def session_label_cutoff(instrument: Instrument, day: date, buffer_minutes: int = 20) -> datetime:
    if instrument.continuous_calendar is not None:
        return continuous_session_open(instrument, day + timedelta(days=1)) + intraday_delay(
            instrument, 0
        )
    if instrument.us_session_profile is not None:
        session = load_calendar(instrument, day, day).session(day)
        return instrument_bar_window(session, instrument, buffer_minutes)[2]
    return datetime.combine(day, time.max, ZoneInfo(instrument.timezone))


def bar_window(
    session: Session, market: str, buffer_minutes: int = 20
) -> tuple[datetime, datetime, datetime]:
    if market == "US":
        start = datetime.combine(session.date, time.min, NEW_YORK)
        end = datetime.combine(session.date + timedelta(days=1), time.min, NEW_YORK)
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
            elif instrument.us_session_profile is not None:
                result = session_label_cutoff(instrument, day, buffer_minutes)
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
    except (DataError, ValueError) as exc:
        raise InputError(f"Invalid --as-of: {exc}") from exc
