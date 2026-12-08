"""Describe evidence coverage for the active U.S. trading session or week."""

from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from elliottwaver.data.calendar import load_calendar, scoped_snapshot_delay, session_date_at
from elliottwaver.data.periods import bar_available
from elliottwaver.errors import DataError
from elliottwaver.evaluation.session_grid import SessionEvidence, SessionSlot, calendar_slots
from elliottwaver.schemas.market import MarketDataBundle, USCoverage, USPhaseCoverage
from elliottwaver.timeframes import TIMEFRAMES


def _stage_state(evidence: SessionEvidence, slot: SessionSlot, market, received):
    if slot.nominal_at > market or (received is not None and slot.nominal_at > received):
        return "NOT_DUE", None
    value = evidence.observe(slot, market_by=market, received_by=received)
    if value.status == "PRICED":
        return "PRICED", value.available
    if value.empty is not None:
        return (
            "HALTED" if evidence.fully_halted(value.empty, slot) else "NO_ELIGIBLE_PRICE",
            value.available,
        )
    return "UNKNOWN", None


def _target_state(slot, seed, starts, states, market, received):
    if slot.nominal_at > market or (received is not None and slot.nominal_at > received):
        return "NOT_DUE", None
    left = bisect_left(starts, slot.start)
    right = bisect_left(starts, slot.end)
    children = seed[left:right]
    if (
        not children
        or children[0].start != slot.start
        or children[-1].end != slot.end
        or any(child.end > slot.end for child in children)
    ):
        return "UNKNOWN", None
    outcomes = states[left:right]
    flags = {state for state, _ in outcomes}
    if flags & {"UNKNOWN", "NOT_DUE"}:
        return "UNKNOWN", None
    state = (
        "PRICED" if "PRICED" in flags else "HALTED" if flags == {"HALTED"} else "NO_ELIGIBLE_PRICE"
    )
    return state, max(time for _, time in outcomes)


def _contiguous_tail(slots, states):
    first = last = None
    for slot, (state, _) in reversed(list(zip(slots, states, strict=True))):
        if state in {"UNKNOWN", "NOT_DUE"}:
            if last is not None:
                break
            continue
        last = last or slot.end
        first = slot.start
    return first, last


def us_coverage(
    source: MarketDataBundle,
    *,
    market: datetime,
    received: datetime | None = None,
    through: date | None = None,
    buffer_minutes: int = 20,
    all_frames: bool = False,
) -> tuple[USCoverage, ...]:
    if source.instrument.us_session_profile is None:
        return ()
    if received is None and source.provenance.us_history is not None:
        bound = source.provenance.us_history.receipt_cutoff
        if bound is not None:
            received = bound if market == source.as_of else min(bound, market)
    delay = scoped_snapshot_delay(source)
    delay = buffer_minutes if delay is None else delay
    instrument = source.instrument
    local_day = session_date_at(instrument, market)
    if through is not None:
        local_day = min(local_day, through)
    try:
        calendar = load_calendar(
            instrument, local_day - timedelta(days=10), local_day, clip_to_coverage=True
        )
    except DataError:
        return ()
    if local_day in calendar.unverified_sessions:
        return ()
    latest = next(
        (s for s in reversed(calendar.sessions) if s.date <= local_day and s.open_at <= market),
        None,
    )
    if latest is None:
        return ()
    week_start = latest.date - timedelta(days=(latest.date.weekday() - instrument.week_start) % 7)
    week_end = week_start + timedelta(days=6)
    source_frame = source.timeframe
    seed = (
        tuple(
            slot
            for slot in calendar_slots(
                calendar,
                week_start,
                week_end,
                source_frame,
                delay,
                week_start=instrument.week_start,
            )
            if slot.verified
        )
        if all_frames
        else ()
    )
    starts = [slot.start for slot in seed]
    evidence = SessionEvidence(source)
    states = [_stage_state(evidence, slot, market, received) for slot in seed]
    last_price = next(
        (
            raw.end_at
            for bar, raw in zip(reversed(source.bars), reversed(source.raw_bars), strict=True)
            if raw.session_date <= local_day
            and bar_available(bar, raw, False) <= market
            and (received is None or bar_available(bar, raw, True) <= received)
        ),
        None,
    )
    results = []
    for frame in TIMEFRAMES if all_frames else (source_frame,):
        if TIMEFRAMES.index(frame) < TIMEFRAMES.index(source_frame):
            continue
        # A five-minute source cannot prove a half-hour end straddling one of
        # its own bars. _target_state checks exact child endpoints.
        scope = tuple(
            slot
            for slot in calendar_slots(
                calendar,
                week_start if frame == "1w" else latest.date,
                week_end if frame == "1w" else latest.date,
                frame,
                delay,
                week_start=instrument.week_start,
            )
            if slot.verified
            and (
                (frame == "1w" and latest.date in slot.sessions)
                or (frame != "1w" and latest.date == slot.day)
            )
        )
        totals: dict[str, Counter] = defaultdict(Counter)
        resolved = []
        for slot in scope:
            result = (
                _stage_state(evidence, slot, market, received)
                if frame == source_frame
                else _target_state(slot, seed, starts, states, market, received)
            )
            totals[slot.phase or "REGULAR"][result[0]] += 1
            resolved.append(result)
        left, right = _contiguous_tail(scope, resolved)
        results.append(
            USCoverage(
                timeframe=frame,
                clock="RECORDED_RECEIPTS" if received is not None else "NOMINAL",
                nominal_delay_minutes=delay,
                last_price_end_at=last_price,
                latest_evidence_at=max((t for _, t in resolved if t is not None), default=None),
                contiguous_start_at=left,
                contiguous_end_at=right,
                phases=tuple(
                    USPhaseCoverage(
                        phase=phase,
                        slots=sum(counts.values()),
                        priced=counts["PRICED"],
                        no_eligible_price=counts["NO_ELIGIBLE_PRICE"],
                        halted=counts["HALTED"],
                        unknown=counts["UNKNOWN"],
                        not_due=counts["NOT_DUE"],
                    )
                    for phase, counts in totals.items()
                ),
            )
        )
    return tuple(results)
