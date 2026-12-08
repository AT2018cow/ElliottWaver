"""Exact decision slots for the versioned New York market series."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from elliottwaver.data.calendar import TradingCalendar, week_key
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.scoped_forecast_calendar import signal_phase
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import Bar, MarketDataBundle, NoTradeInterval
from elliottwaver.timeframes import minutes


@dataclass(frozen=True, slots=True)
class SessionSlot:
    day: date
    start: datetime | None
    end: datetime | None
    nominal_at: datetime | None
    sessions: tuple[date, ...] = ()
    phase: str | None = None

    @property
    def verified(self) -> bool:
        return self.start is not None


@dataclass(frozen=True, slots=True)
class SlotEvidence:
    status: str
    analysis: Bar | None = None
    raw: Bar | None = None
    empty: NoTradeInterval | None = None
    available: datetime | None = None


def calendar_slots(
    calendar: TradingCalendar,
    start: date,
    end: date,
    timeframe: str,
    delay_minutes: int | None,
    *,
    week_start: int = 0,
) -> Iterator[SessionSlot]:
    delay = timedelta(minutes=delay_minutes) if delay_minutes is not None else None

    def slot(day, opened, closed, members=(), phase=None):
        return SessionSlot(
            day,
            opened,
            closed,
            closed + delay if delay is not None else None,
            members or (day,),
            phase,
        )

    frame = minutes(timeframe)
    unverified = set(calendar.unverified_sessions)
    dates = calendar.dates
    sessions = {session.date: session for session in calendar.sessions}
    if timeframe == "1w":
        weeks: dict[tuple[int, int], list[date]] = {}
        for day in dates:
            weeks.setdefault(week_key(day, week_start), []).append(day)
        for days in weeks.values():
            if not start <= days[-1] <= end:
                continue
            if any(day in unverified for day in days):
                yield SessionSlot(days[-1], None, None, None)
            else:
                yield slot(
                    days[-1],
                    sessions[days[0]].open_at,
                    sessions[days[-1]].close_at,
                    tuple(days),
                    "WEEK",
                )
        return
    for day in dates:
        if not start <= day <= end:
            continue
        if day in unverified:
            yield SessionSlot(day, None, None, None)
        elif frame is None:
            yield slot(day, sessions[day].open_at, sessions[day].close_at, phase="SESSION")
        else:
            session = sessions[day]
            for opened, closed in intraday_windows(session, frame):
                yield slot(day, opened, closed, phase=signal_phase(session, opened))


class SessionEvidence:
    def __init__(self, bundle: MarketDataBundle):
        self.bundle = bundle
        self.pairs = {
            (bar.session_date, bar.start_at, bar.end_at): (bar, raw)
            for bar, raw in zip(bundle.bars, bundle.raw_bars, strict=True)
            if bar.is_final
            and raw.is_final
            and (bar.session_date, bar.start_at, bar.end_at)
            == (raw.session_date, raw.start_at, raw.end_at)
        }
        self.empty = {
            (row.session_date, row.start_at, row.end_at): row for row in bundle.no_trade_intervals
        }
        self.archived_starts = frozenset(bundle.expected_bar_starts)
        self.halts = {row.evidence_id: row for row in bundle.us_halts if row.halt.sip_wide_stop}

    def fully_halted(self, empty, slot):
        intervals = sorted(
            (halt.halt.effective_at, halt.resume.effective_at)
            for identity in empty.halt_evidence_ids
            if (halt := self.halts.get(identity)) is not None
        )
        covered = slot.start
        for start, end in intervals:
            if start > covered:
                break
            covered = max(covered, end)
            if covered >= slot.end:
                return True
        return False

    def observe(
        self,
        slot: SessionSlot,
        *,
        market_by: datetime | None = None,
        received_by: datetime | None = None,
    ) -> SlotEvidence:
        if not slot.verified:
            return SlotEvidence("CALENDAR_UNVERIFIED")
        cutoff = min(market_by or self.bundle.as_of, self.bundle.as_of)
        origin = self.bundle.provenance.us_history
        if (
            origin
            and origin.revision_floor is not None
            and (origin.receipts_at(self.bundle.as_of, cutoff, received_by) < origin.revision_floor)
        ):
            raise DataError("US_HISTORY_REVISION_REWIND_UNAVAILABLE: use the original versions")
        key = (slot.day, slot.start, slot.end)
        pair = self.pairs.get(key)
        empty = self.empty.get(key)
        if slot.nominal_at is None:
            if slot.start not in self.archived_starts and pair is None and empty is None:
                return SlotEvidence("UNARCHIVED_SLOT")
        elif slot.nominal_at > cutoff:
            return SlotEvidence("SLOT_NOT_DUE")
        if pair:
            bar, raw = pair
            nominal = max(bar.usable_at, raw.usable_at)
            actual = max(nominal, bar.observed_at, raw.observed_at)
            if nominal > cutoff or received_by is not None and actual > received_by:
                return SlotEvidence("BAR_PENDING")
            return SlotEvidence(
                "PRICED", bar, raw, available=actual if received_by is not None else nominal
            )
        if empty is not None:
            actual = empty.usable_at if received_by is not None or empty.halt_evidence_ids else None
            if (
                empty.available_at > cutoff
                or actual is not None
                and actual > (received_by or cutoff)
            ):
                return SlotEvidence("BAR_PENDING")
            return SlotEvidence(
                "VERIFIED_NO_TRADE", empty=empty, available=actual or empty.available_at
            )
        return SlotEvidence("MISSING_BAR")
