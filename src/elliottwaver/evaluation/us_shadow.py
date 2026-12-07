"""Calendar and receipt admission for raw US shadow books (no broker access)."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import groupby

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.router import route_symbol
from elliottwaver.errors import InputError
from elliottwaver.schemas.index_execution import (
    ExecutionPolicy,
    ExecutionSignal,
    ExitPolicy,
    FeeSchedule,
    USShadowArchive,
    USShadowClock,
    USShadowObservation,
)
from elliottwaver.timeframes import minutes


@dataclass(frozen=True, slots=True)
class BookAdmission:
    observation: USShadowObservation
    status: str


@dataclass(frozen=True, slots=True)
class ShadowTape:
    session_opens: tuple[tuple[date, datetime], ...]
    nav_slots: tuple[tuple[date, datetime], ...]
    points: tuple[BookAdmission, ...]
    execution_windows: tuple[tuple[date, datetime, datetime, str], ...]
    price_intervals: dict[date, tuple[tuple[datetime, datetime], ...]]


def prepare_shadow_tape(
    archive: USShadowArchive, clock: USShadowClock, first_day: date, last_day: date
) -> ShadowTape:
    """Freeze admissible book points separately from physical price intervals."""
    tool = route_symbol(archive.mapping.tool_symbol)
    if tool.market != "US" or tool.asset_type != "EQUITY":
        raise InputError("Shadow execution needs a US equity or ETF tool")
    tool = tool.model_copy(update={"us_equity_calendar": archive.mapping.tool_profile})
    calendar = load_calendar(tool, first_day, last_day)
    if archive.calendar_version != calendar.version:
        raise InputError("Shadow tape calendar differs from its registered window")
    sessions = {row.date: row for row in calendar.sessions if first_day <= row.date <= last_day}
    frame = minutes(archive.bar_timeframe)
    assert frame is not None
    intervals = {
        day: tuple(intraday_windows(sessions[day], frame))
        for day in {row.session for row in archive.price_bars}
        if day in sessions
    }
    interval_keys = {day: frozenset(rows) for day, rows in intervals.items()}
    for row in archive.price_bars:
        session = sessions.get(row.session)
        if session is None:
            raise InputError("Shadow price bar is outside the registered sessions")
        if (row.start_at, row.end_at) not in interval_keys[row.session]:
            raise InputError("Shadow price bar is not a full calendar interval")
    if any(
        bar.start_at < action.effective_at < bar.end_at
        for bar in archive.price_bars
        for action in archive.actions
    ):
        raise InputError("Corporate action inside an indivisible shadow price interval")

    seen = set()
    admission = []
    halts = tuple(row for row in archive.halts if row.halt.sip_wide_stop)
    latest_source = None
    for _, same_receipt in groupby(archive.book_observations, key=lambda row: row.observed_at):
        rows = tuple(same_receipt)
        newest = max(row.source_at for row in rows)
        distinct = {_book_key(row) for row in rows if row.source_at == newest}
        for row in rows:
            witness = _book_key(row)
            status = _admit_book(row, clock, sessions, halts)
            if witness in seen:
                status = "DUPLICATE_BOOK"
            elif status in {"OBSERVABLE_BOOK", "ZERO_SIZE"}:
                if (
                    row.source_at < newest
                    or latest_source is not None
                    and row.source_at <= latest_source
                ):
                    status = "SUPERSEDED_BOOK"
                elif len(distinct) > 1:
                    status = "AMBIGUOUS_BOOK"
            seen.add(witness)
            admission.append(BookAdmission(row, status))
        latest_source = max(latest_source or newest, newest)
    return ShadowTape(
        session_opens=tuple((row.date, row.open_at) for row in sessions.values()),
        nav_slots=tuple(
            (row.date, phase.close_at)
            for row in sessions.values()
            for phase in row.phases
            if phase.phase == clock.nav_mark
        ),
        points=tuple(admission),
        execution_windows=tuple(
            (session.date, phase.open_at, phase.close_at, phase.phase)
            for session in sessions.values()
            for phase in session.phases
            if phase.phase in clock.allowed_phases
        ),
        price_intervals=intervals,
    )


def quote_bin_coverage(tape: ShadowTape, start: datetime, end: datetime, seconds: int) -> dict:
    """Count completed phase-anchored buckets even if no quote was received."""
    span = timedelta(seconds=seconds)
    phases = {}
    bounds = {}
    by_quote = {}
    for day, opened, closed, phase in tape.execution_windows:
        if closed <= start or opened >= end:
            continue
        row = phases.setdefault(phase, {"expected": 0, "bid": 0, "ask": 0, "both": 0})
        first = max(0, -((opened - start) // span))
        last = -((opened - closed) // span) if closed <= end else (end - opened) // span
        if first < last:
            bounds[(day, phase)] = opened, first, last
            row["expected"] += last - first
    for event in tape.points:
        point = event.observation
        key = point.session, point.phase
        if event.status != "OBSERVABLE_BOOK" or key not in bounds or point.observed_at >= end:
            continue
        opened, first, last = bounds[key]
        slot = (point.observed_at - opened) // span
        if first <= slot < last:
            identifier = (*key, slot)
            side = int(bool(point.bid_size)) | (2 * int(bool(point.ask_size)))
            by_quote[identifier] = by_quote.get(identifier, 0) | side
    for (_, phase, _), side in by_quote.items():
        phases[phase]["bid"] += bool(side & 1)
        phases[phase]["ask"] += bool(side & 2)
        phases[phase]["both"] += side == 3
    return {phase: row for phase, row in sorted(phases.items()) if row["expected"]}


def _book_key(row):
    return (
        row.source_at,
        row.bid,
        row.ask,
        row.bid_size,
        row.ask_size,
        row.bid_venue,
        row.ask_venue,
    )


def _admit_book(row, clock, sessions, halts):
    session = sessions.get(row.session)
    phase = (
        next((phase for phase in session.phases if phase.phase == row.phase), None)
        if session
        else None
    )
    if phase is None or not phase.open_at <= row.source_at < phase.close_at:
        raise InputError("Shadow observation has an invalid phase or trading day")
    if row.phase not in clock.allowed_phases:
        return "PHASE_DISABLED"
    if row.observed_at >= phase.close_at:
        return "RECEIVED_AFTER_PHASE"
    if row.observed_at - row.source_at > timedelta(seconds=clock.max_quote_age_seconds):
        return "STALE_BOOK"
    if any(
        halt.halt.observed_at <= row.observed_at
        and halt.halt.effective_at <= row.observed_at
        and (row.source_at < halt.resume.effective_at or row.observed_at < halt.resume.observed_at)
        for halt in halts
    ):
        return "MARKET_HALT"
    return "OBSERVABLE_BOOK" if row.ask_size or row.bid_size else "ZERO_SIZE"


def replay_shadow_execution(
    archive: USShadowArchive,
    clock: USShadowClock,
    first_day: date,
    last_day: date,
    rules: tuple[FeeSchedule, ...],
    policy: ExecutionPolicy,
    signals: tuple[ExecutionSignal, ...],
    *,
    alternative: ExitPolicy = "FIXED",
    target_first: bool = False,
    cost_multiplier: int = 1,
    execution_delay: int = 0,
    price_proxy: bool = False,
    hold_only: bool = False,
    fixed_entries: dict[str, tuple[str, int]] | None = None,
) -> dict:
    """Replay evidence under research assumptions without placing orders."""
    from elliottwaver.evaluation.index_execution import replay_execution

    return replay_execution(
        archive,
        rules,
        policy,
        signals,
        shadow_tape=prepare_shadow_tape(archive, clock, first_day, last_day),
        shadow_proxy=price_proxy,
        alternative=alternative,
        target_first=target_first,
        cost_multiplier=cost_multiplier,
        execution_delay=execution_delay,
        hold_only=hold_only,
        fixed_entries=fixed_entries,
    )
