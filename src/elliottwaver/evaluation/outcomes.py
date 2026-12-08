"""Fixed-horizon outcomes on the exchange calendar and the issuance price basis."""

import math
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from elliottwaver.data.adjustment import adjust_from_issuance, adjust_to_basis
from elliottwaver.data.calendar import (
    load_calendar,
    scoped_snapshot_delay,
    session_label_cutoff,
    week_key,
)
from elliottwaver.data.periods import (
    available_pairs,
    bar_available,
    coherent_bar_prices,
    covers_daily_session,
    intraday_windows,
)
from elliottwaver.data.resample import weekly_bars
from elliottwaver.errors import DataError
from elliottwaver.evaluation.events import EventSpec, condition_hit
from elliottwaver.evaluation.session_grid import calendar_slots
from elliottwaver.schemas.market import Bar, FactorPoint, MarketDataBundle
from elliottwaver.schemas.outlook import (
    OutlookCase,
    OutlookCondition,
    OutlookConditionAudit,
    OutlookConditionObservation,
    OutlookPeriod,
)
from elliottwaver.schemas.wave import PriceZone, WaveScenario
from elliottwaver.timeframes import minutes


@dataclass(frozen=True)
class Outcome:
    status: str
    session: date | None = None
    value: float | None = None
    evidence: tuple[str, ...] = ()
    bar_id: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    condition_audit: OutlookConditionAudit | None = None


@dataclass(frozen=True)
class OutcomeWindow:
    dates: tuple[date, ...]
    bars: tuple[Bar | None, ...]
    observed_through: date
    closing_bars: tuple[Bar | None, ...] = ()
    period_sessions: tuple[tuple[date, ...], ...] = ()
    calendar_mismatches: frozenset[date] = frozenset()
    price_basis_unverified: bool = False
    period_starts: tuple[datetime, ...] = ()
    period_ends: tuple[datetime, ...] = ()
    observed_at: datetime | None = None
    mismatch_indices: frozenset[int] = frozenset()
    incomplete_indices: frozenset[int] = frozenset()
    source_bar_ids: tuple[str | None, ...] = ()
    unverified_range_indices: frozenset[int] = frozenset()
    no_trade_receipts: tuple[str | None, ...] = ()
    no_trade_visible_at: tuple[datetime | None, ...] = ()
    halt_receipts: tuple[str | None, ...] = ()

    def close_bar(self, horizon: int) -> Bar | None:
        if 0 < horizon <= len(self.dates):
            return (self.closing_bars or self.bars)[horizon - 1]
        return None

    def missing(self, day: date) -> Outcome:
        if self.price_basis_unverified:
            return Outcome("PRICE_BASIS_UNVERIFIED", day)
        if day in self.calendar_mismatches:
            return Outcome("SETTLEMENT_CALENDAR_MISMATCH", day)
        incomplete = day <= self.observed_through or any(
            self.dates[index] == day for index in self.incomplete_indices
        )
        return Outcome("INCOMPLETE_DATA" if incomplete else "RIGHT_CENSORED", day)

    def missing_index(self, index: int) -> Outcome:
        day = self.dates[index] if 0 <= index < len(self.dates) else None
        if self.price_basis_unverified:
            return Outcome("PRICE_BASIS_UNVERIFIED", day)
        if index in self.mismatch_indices:
            return Outcome("SETTLEMENT_CALENDAR_MISMATCH", day)
        if (
            0 <= index < len(self.no_trade_receipts)
            and (receipt := self.no_trade_receipts[index]) is not None
        ):
            code = (
                "MARKET_HALT_CLOSE_UNAVAILABLE"
                if self.halt_receipts and self.halt_receipts[index] is not None
                else "NO_TRADE_CLOSE_UNAVAILABLE"
            )
            return Outcome("INCOMPLETE_DATA", day, evidence=(code, receipt))
        if index in self.incomplete_indices:
            return Outcome("INCOMPLETE_DATA", day)
        if self.period_starts:
            return Outcome("RIGHT_CENSORED", day)
        if day is None:
            return Outcome("RIGHT_CENSORED")
        return Outcome("INCOMPLETE_DATA" if day <= self.observed_through else "RIGHT_CENSORED", day)

    def observed_bars(self, outcome: Outcome) -> tuple[Bar, ...]:
        return tuple(
            bar
            for day, bar in zip(self.dates, self.bars, strict=True)
            if bar is not None
            and (
                bar.start_at <= outcome.start_at
                if self.period_starts and outcome.start_at is not None
                else outcome.session is None or day <= outcome.session
            )
        )


def period_dates(
    sessions: tuple[date, ...], *, weekly: bool, week_start: int = 0
) -> tuple[date, ...]:
    if not weekly:
        return sessions
    return tuple({week_key(day, week_start): day for day in sessions}.values())


def scheduled_dates(bundle: MarketDataBundle, decision: date, horizon: int) -> tuple[date, ...]:
    weekly = bundle.timeframe == "1w"
    sessions = bundle.sessions
    dates = tuple(
        day
        for day in period_dates(sessions, weekly=weekly, week_start=bundle.instrument.week_start)
        if day > decision
    )
    if len(dates) < horizon and bundle.provenance.provider != "synthetic_demo":
        from elliottwaver.data.calendar import load_calendar

        try:
            calendar = load_calendar(
                bundle.instrument,
                decision,
                decision + timedelta(days=horizon * (9 if weekly else 3)),
            )
            sessions = tuple(sorted(set(sessions) | set(calendar.dates)))
            dates = tuple(
                day
                for day in period_dates(
                    sessions, weekly=weekly, week_start=bundle.instrument.week_start
                )
                if day > decision
            )
        except DataError:
            pass
    return dates[:horizon]


def scoped_following_periods(
    bundle: MarketDataBundle, decision: date, horizon: int, eligible_from: datetime
) -> tuple[OutlookPeriod, ...]:
    """Do not start a daily or weekly study inside a running or unknown period."""
    step = 10 if bundle.timeframe == "1w" else 3
    end = decision + timedelta(days=horizon * step)
    try:
        calendar = load_calendar(bundle.instrument, decision, end, clip_to_coverage=True)
    except DataError:
        return ()
    result = []
    for slot in calendar_slots(
        calendar,
        decision + timedelta(days=1),
        end,
        bundle.timeframe,
        None,
        week_start=bundle.instrument.week_start,
    ):
        if not slot.verified:
            break
        assert slot.start is not None and slot.end is not None
        if bundle.timeframe == "1w":
            week_end = slot.day + timedelta(days=4 - slot.day.weekday())
            if week_end > calendar.verified_through:
                break
        if slot.start < eligible_from:
            continue
        result.append(
            OutlookPeriod(
                start_at=slot.start,
                end_at=slot.end,
                end_session=slot.day,
                sessions=slot.sessions,
            )
        )
        if len(result) == horizon:
            break
    return tuple(result)


def _result_date_cutoff(bundle: MarketDataBundle, day: date) -> datetime:
    delay = scoped_snapshot_delay(bundle)
    if delay is not None:
        return session_label_cutoff(bundle.instrument, day, delay)
    return session_label_cutoff(bundle.instrument, day)


def _check_historical_revision(bundle, market_cutoff, receipt_cutoff):
    if (origin := bundle.provenance.us_history) is not None and origin.revision_floor is not None:
        known = origin.receipts_at(bundle.as_of, market_cutoff, receipt_cutoff)
        if known < origin.revision_floor:
            raise DataError("US_HISTORY_REVISION_REWIND_UNAVAILABLE: use the original versions")


def outcome_window(
    bundle: MarketDataBundle,
    decision: date,
    horizon: int,
    *,
    issuance_factors: tuple[FactorPoint, ...] | None = None,
    outcome_as_of: date | datetime | None = None,
    require_actual_receipt: bool = False,
    received_by: datetime | None = None,
    issuance_dates: tuple[date, ...] = (),
    price_scale: float = 1.0,
) -> OutcomeWindow:
    weekly = bundle.timeframe == "1w"
    proposed = scheduled_dates(bundle, decision, horizon) if len(issuance_dates) < horizon else ()
    dates = (issuance_dates or proposed)[:horizon]
    if issuance_dates and len(issuance_dates) < horizon:
        if proposed[: len(issuance_dates)] != issuance_dates:
            raise DataError("SETTLEMENT_CALENDAR_MISMATCH")
        dates = proposed
    bars, raw = bundle.bars, bundle.raw_bars
    daily, raw_daily = bundle.daily_context, bundle.raw_daily_context
    if outcome_as_of is not None:
        through = None
        if isinstance(outcome_as_of, datetime):
            cutoff = outcome_as_of
        else:
            through = outcome_as_of
            cutoff = _result_date_cutoff(bundle, through)
        _check_historical_revision(bundle, min(cutoff, bundle.as_of), received_by or cutoff)

        def visible(analysis, original):
            pairs = available_pairs(
                analysis,
                original,
                min(cutoff, bundle.as_of),
                through=through,
                observed_by=(received_by or cutoff) if require_actual_receipt else None,
            )
            scoped = []
            for bar, raw_bar in pairs:
                ready = bar_available(bar, raw_bar, require_actual_receipt)
                scoped.append(
                    tuple(
                        row.model_copy(update={"available_at": ready})
                        if ready > row.usable_at
                        else row
                        for row in (bar, raw_bar)
                    )
                )
            return tuple(scoped)

        pairs = visible(bars, raw)
        bars, raw = zip(*pairs, strict=True) if pairs else ((), ())
        if weekly and raw_daily:
            context = visible(daily, raw_daily)
            daily, raw_daily = zip(*context, strict=True) if context else ((), ())
            # A weekly high/low is not observable through an incomplete set of daily bars.
            complete = {
                bar.session_date
                for bar in weekly_bars(
                    raw_daily, bundle.sessions, week_start=bundle.instrument.week_start
                )
            }
            bars = tuple(bar for bar in bars if bar.session_date in complete)
            raw = tuple(bar for bar in raw if bar.session_date in complete)
    observed_series = raw_daily if weekly and raw_daily else bars
    observed = observed_series[-1].session_date if observed_series else decision
    if not dates:
        return OutcomeWindow((), (), observed)

    raw_for_range = raw
    if bundle.provenance.adjustment == "basis_date_qfq":
        raw = raw_daily if weekly else raw
        future = tuple(
            bar for bar in raw if decision < bar.session_date <= min(dates[-1], observed)
        )
        factors = bundle.factors
        if issuance_factors is not None:
            factors = (*issuance_factors, *(p for p in factors if p.effective_date > decision))
        try:
            adjusted = adjust_to_basis(future, factors, basis_date=decision) if future else ()
        except DataError:
            adjusted = ()
        bars = (
            weekly_bars(adjusted, bundle.sessions, week_start=bundle.instrument.week_start)
            if weekly
            else adjusted
        )
        daily = adjusted if weekly else ()
        if weekly:
            raw_for_range = weekly_bars(
                future, bundle.sessions, week_start=bundle.instrument.week_start
            )

    def relevant(series):
        by_date = {}
        wanted = set(dates)
        for bar in series:
            if bar.session_date not in wanted or bar.session_date > observed:
                continue
            if price_scale != 1.0:
                bar = Bar.model_validate(
                    {
                        **bar.model_dump(),
                        **{
                            field: getattr(bar, field) * price_scale
                            for field in ("open", "high", "low", "close")
                        },
                    }
                )
            by_date[bar.session_date] = bar
        return by_date

    by_date = relevant(bars)
    closing = relevant(daily)
    raw_ranges = {bar.session_date: bar.range_source for bar in raw_for_range}
    return OutcomeWindow(
        dates,
        tuple(by_date.get(day) for day in dates),
        observed,
        tuple(closing.get(day) or by_date.get(day) for day in dates) if weekly else (),
        unverified_range_indices=frozenset(
            i
            for i, day in enumerate(dates)
            if (bar := by_date.get(day)) is not None
            and (bar.range_source != "OHLC" or raw_ranges.get(day) != "OHLC")
        ),
    )


def outlook_window(
    bundle: MarketDataBundle,
    decision: date,
    periods: tuple[OutlookPeriod, ...],
    horizon: int,
    *,
    issuance_factors: tuple[FactorPoint, ...] | None = None,
    outcome_as_of: date | datetime | None = None,
    price_scale: float = 1.0,
    audit_conditions: bool = False,
    require_actual_receipt: bool = False,
) -> OutcomeWindow:
    """Observe only available bars in the sessions frozen by the issuing brief."""
    selected = tuple(periods[:horizon])
    dates = tuple(period.end_session for period in selected)
    period_sessions = tuple(period.sessions for period in selected)
    receipt_cutoff = bundle.as_of
    if isinstance(outcome_as_of, datetime):
        receipt_cutoff = outcome_as_of
    elif outcome_as_of is not None:
        receipt_cutoff = _result_date_cutoff(bundle, outcome_as_of)
    cutoff = min(bundle.as_of, receipt_cutoff)
    _check_historical_revision(
        bundle, cutoff, receipt_cutoff if outcome_as_of is not None else None
    )
    weekly = bundle.timeframe == "1w"
    qfq = bundle.provenance.adjustment == "basis_date_qfq"
    analyzed_daily = bundle.daily_context if weekly else bundle.bars
    raw_daily = bundle.raw_daily_context if weekly else bundle.raw_bars
    daily = raw_daily if qfq else analyzed_daily
    paired_clock = audit_conditions or require_actual_receipt or outcome_as_of is not None
    daily_pairs = (
        {bar.session_date: (bar, raw) for bar, raw in zip(analyzed_daily, raw_daily, strict=True)}
        if paired_clock
        else {}
    )

    def available(bar: Bar, pair: tuple[Bar, Bar] | None = None) -> datetime | None:
        if not paired_clock:
            return bar.usable_at if bar.is_final and bar.usable_at <= cutoff else None
        pair = pair or daily_pairs.get(bar.session_date)
        if pair is None or not all(row.is_final for row in pair):
            return None
        nominal = max(row.usable_at for row in pair)
        if nominal > cutoff:
            return None
        if not require_actual_receipt:
            return nominal
        receipt = max(nominal, *(row.observed_at for row in pair))
        return receipt if receipt <= receipt_cutoff else None

    observed_dates = (
        (bar.session_date for bar in daily if available(bar) is not None)
        if not weekly or daily
        else (
            bar.session_date
            for bar, raw in zip(bundle.bars, bundle.raw_bars, strict=True)
            if available(bar, (bar, raw)) is not None
        )
    )
    observed = max(observed_dates, default=decision)
    expected = {day for period in selected for day in period.sessions}
    coverage = {p.end_session: (p.start_at, p.end_at) for p in selected} if not weekly else {}
    continuous = bundle.instrument.continuous_calendar is not None
    timing_mismatches = set()
    if (weekly or continuous) and expected:
        try:
            calendar = load_calendar(bundle.instrument, min(expected), max(expected))
        except DataError:
            if continuous:
                coverage = {}
                timing_mismatches.update(p.end_session for p in selected)
        else:
            sessions = {s.date: s for s in calendar.sessions if s.date in expected}
            # Native continuous candles keep their nominal label even when the
            # frozen observation window cannot start until the opening halt ends.
            coverage = {
                day: (session.open_at, session.close_at) for day, session in sessions.items()
            }
            if continuous:
                for period in selected:
                    first = sessions.get(period.sessions[0])
                    last = sessions.get(period.end_session)
                    if (
                        first is None
                        or last is None
                        # Older archives froze nominal opens. Keep their issued schedule.
                        or period.start_at not in {first.open_at, first.first_trade_at}
                        or period.end_at != last.close_at
                    ):
                        timing_mismatches.add(period.end_session)
    physical_pairs = {
        bar.session_date: (bar, raw)
        for bar, raw in zip(analyzed_daily, raw_daily, strict=True)
        if bar.session_date in expected
    }
    eligible = tuple(
        bar.model_copy(update={"available_at": ready}) if ready > bar.usable_at else bar
        for bar in daily
        if (bounds := coverage.get(bar.session_date)) is not None
        and (pair := physical_pairs.get(bar.session_date)) is not None
        and covers_daily_session(*pair, bundle, bar.session_date, *bounds)
        and coherent_bar_prices(*pair, bundle.provenance.adjustment, allow_close_only=True)
        and (ready := available(bar)) is not None
    )
    if qfq and eligible:
        factors = bundle.factors
        if issuance_factors is not None:
            factors = (
                *issuance_factors,
                *(point for point in factors if point.effective_date > decision),
            )
        try:
            eligible = adjust_to_basis(eligible, factors, basis_date=decision)
        except DataError:
            missing_bars = (None,) * len(dates)
            return OutcomeWindow(
                dates,
                missing_bars,
                observed,
                missing_bars,
                period_sessions,
                price_basis_unverified=True,
            )
    if price_scale != 1.0:
        eligible = tuple(
            bar.model_copy(
                update={
                    field: getattr(bar, field) * price_scale
                    for field in ("open", "high", "low", "close")
                }
            )
            for bar in eligible
        )
    by_date = {bar.session_date: bar for bar in eligible}
    declared_weeks: dict[tuple[int, int], list[date]] = {}
    for day in bundle.sessions:
        declared_weeks.setdefault(week_key(day, bundle.instrument.week_start), []).append(day)
    bars: list[Bar | None] = []
    closing: list[Bar | None] = []
    source_ids: list[str | None] = []
    unverified_ranges: set[int] = set()
    mismatches = set()
    for period in selected:
        day = period.end_session
        declared = tuple(declared_weeks.get(week_key(day, bundle.instrument.week_start), ()))
        if not weekly:
            declared = (day,) if day in declared else ()
        if day in timing_mismatches or (day <= observed and declared != period.sessions):
            mismatches.add(day)
            bars.append(None)
            closing.append(None)
            source_ids.append(None)
            continue
        close_bar = by_date.get(day)
        closing.append(close_bar)
        if weekly:
            members = tuple(by_date[day] for day in period.sessions if day in by_date)
            aggregates = (
                weekly_bars(members, period.sessions, week_start=bundle.instrument.week_start)
                if members
                else ()
            )
            bars.append(aggregates[0] if aggregates else None)
        else:
            bars.append(close_bar)
        if not audit_conditions or bars[-1] is None:
            source_ids.append(None)
        elif weekly:
            raw_week = weekly_bars(
                tuple(daily_pairs[d][1] for d in period.sessions),
                period.sessions,
                week_start=bundle.instrument.week_start,
            )
            source_ids.append(raw_week[0].bar_id if raw_week else None)
        else:
            source_ids.append(daily_pairs[day][1].bar_id)
        if (
            audit_conditions
            and bars[-1] is not None
            and any(row.range_source != "OHLC" for d in period.sessions for row in daily_pairs[d])
        ):
            unverified_ranges.add(len(bars) - 1)
    delay = scoped_snapshot_delay(bundle)
    return OutcomeWindow(
        dates,
        tuple(bars),
        observed,
        tuple(closing),
        period_sessions,
        frozenset(mismatches),
        period_starts=tuple(period.start_at for period in selected) if audit_conditions else (),
        period_ends=tuple(period.end_at for period in selected) if audit_conditions else (),
        mismatch_indices=frozenset(i for i, day in enumerate(dates) if day in mismatches)
        if audit_conditions
        else frozenset(),
        incomplete_indices=frozenset(
            i
            for i, (period, bar) in enumerate(zip(selected, bars, strict=True))
            if bar is None
            and period.end_session not in mismatches
            and (
                audit_conditions
                and period.end_session <= observed
                or delay is not None
                and period.end_at + timedelta(minutes=delay) <= cutoff
            )
        )
        if audit_conditions or delay is not None
        else frozenset(),
        source_bar_ids=tuple(source_ids) if audit_conditions else (),
        unverified_range_indices=frozenset(unverified_ranges),
    )


def live_legacy_window(
    bundle: MarketDataBundle,
    decision: date,
    horizon: int,
    *,
    readable_at: datetime | None,
    issuance_dates: tuple[date, ...] = (),
    outcome_as_of: date | datetime | None = None,
    issuance_factors: tuple[FactorPoint, ...] | None = None,
    price_scale: float = 1.0,
    require_actual_receipt: bool = True,
) -> OutcomeWindow:
    """Keep the issued event schedule, but require LIVE evidence for its full sessions."""
    dates = issuance_dates[:horizon]
    if bundle.timeframe not in {"1d", "1w"} or readable_at is None:
        return OutcomeWindow(dates, (None,) * len(dates), decision)
    if bundle.instrument.us_session_profile:
        if not dates:
            return OutcomeWindow((), (), decision)
        periods = scoped_following_periods(bundle, decision, horizon, readable_at)
        expected = tuple(row.end_session for row in periods)
        if expected[: len(dates)] != dates:
            return OutcomeWindow(
                dates,
                (None,) * len(dates),
                decision,
                calendar_mismatches=frozenset(dates),
            )
        return outlook_window(
            bundle,
            decision,
            periods,
            horizon,
            issuance_factors=issuance_factors,
            outcome_as_of=outcome_as_of,
            require_actual_receipt=require_actual_receipt,
            audit_conditions=True,
            price_scale=price_scale,
        )
    weekly = bundle.timeframe == "1w"
    try:
        calendar = load_calendar(
            bundle.instrument,
            decision,
            dates[-1]
            if len(dates) == horizon
            else max(
                dates[-1] if dates else decision,
                decision + timedelta(days=horizon * (9 if weekly else 3)),
            ),
            clip_to_coverage=True,
        )
    except DataError:
        return OutcomeWindow(
            dates, (None,) * len(dates), decision, calendar_mismatches=frozenset(dates)
        )
    following = tuple(session for session in calendar.sessions if session.date > decision)
    if weekly:
        grouped = {}
        for session in following:
            week = week_key(session.date, bundle.instrument.week_start)
            last_weekday = (
                (bundle.instrument.week_start - 1) % 7
                if bundle.instrument.continuous_calendar
                else 4
            )
            week_end = session.date + timedelta(
                days=(last_weekday - session.date.weekday()) % 7
                if bundle.instrument.continuous_calendar
                else last_weekday - session.date.weekday()
            )
            if (
                week != week_key(decision, bundle.instrument.week_start)
                and week_end <= calendar.verified_through
            ):
                grouped.setdefault(week, []).append(session)
        members = tuple(grouped.values())[:horizon]
    else:
        members = tuple((session,) for session in following[:horizon])
    official = {
        group[-1].date: OutlookPeriod(
            start_at=group[0].first_trade_at,
            end_at=group[-1].close_at,
            end_session=group[-1].date,
            sessions=tuple(session.date for session in group),
        )
        for group in members
    }
    ordered = tuple(official)
    dates = (*dates, *ordered[len(dates) :])
    mismatches = frozenset(
        day for index, day in enumerate(dates) if index >= len(ordered) or ordered[index] != day
    )
    elapsed = frozenset(
        day for day in dates if day in official and official[day].start_at < readable_at
    )
    # Do not shift an issued legacy horizon when publication missed its start.
    selected = tuple(official[day] for day in dates if day not in mismatches) if not elapsed else ()
    checked = outlook_window(
        bundle,
        decision,
        selected,
        horizon,
        issuance_factors=issuance_factors,
        outcome_as_of=outcome_as_of,
        require_actual_receipt=True,
        audit_conditions=True,
        price_scale=price_scale,
    )
    by_day = dict(zip(checked.dates, checked.bars, strict=True))
    unverified = {checked.dates[index] for index in checked.unverified_range_indices}
    return OutcomeWindow(
        dates=dates,
        bars=tuple(by_day.get(day) for day in dates),
        observed_through=max(checked.observed_through, *elapsed)
        if elapsed
        else checked.observed_through,
        calendar_mismatches=mismatches | checked.calendar_mismatches,
        price_basis_unverified=checked.price_basis_unverified,
        unverified_range_indices=frozenset(i for i, day in enumerate(dates) if day in unverified),
    )


def intraday_outlook_window(
    bundle: MarketDataBundle,
    decision: date,
    periods: tuple[OutlookPeriod, ...],
    horizon: int,
    *,
    issuance_factors: tuple[FactorPoint, ...] | None = None,
    outcome_as_of: date | datetime | None = None,
    price_scale: float = 1.0,
    require_actual_receipt: bool = False,
) -> OutcomeWindow:
    """Observe exact intraday slots frozen by the issuing brief."""
    selected = tuple(periods[:horizon])
    receipt_cutoff = bundle.as_of
    if isinstance(outcome_as_of, datetime):
        receipt_cutoff = outcome_as_of
    elif outcome_as_of is not None:
        receipt_cutoff = _result_date_cutoff(bundle, outcome_as_of)
    bar_cutoff = min(bundle.as_of, receipt_cutoff)
    _check_historical_revision(
        bundle, bar_cutoff, receipt_cutoff if outcome_as_of is not None else None
    )
    dates = tuple(period.end_session for period in selected)
    period_sessions = tuple(period.sessions for period in selected)
    starts = tuple(period.start_at for period in selected)
    ends = tuple(period.end_at for period in selected)
    qfq = bundle.provenance.adjustment == "basis_date_qfq"
    wanted = {(period.start_at, period.end_at, period.end_session) for period in selected}
    empty = {
        (row.start_at, row.end_at, row.session_date): (
            row.receipt_sha256,
            row.usable_at if require_actual_receipt or row.halt_evidence_ids else row.available_at,
        )
        for row in bundle.no_trade_intervals
        if row.available_at <= bar_cutoff
        and (
            not (require_actual_receipt or row.halt_evidence_ids) or row.usable_at <= receipt_cutoff
        )
        and (row.start_at, row.end_at, row.session_date) in wanted
    }
    observed = []
    eligible = []
    source_ids = {}
    unverified_starts = set()
    for bar, raw in zip(bundle.bars, bundle.raw_bars, strict=True):
        available = max(bar.usable_at, raw.usable_at)
        if not bar.is_final or not raw.is_final or available > bar_cutoff:
            continue
        if require_actual_receipt:
            available = max(available, bar.observed_at, raw.observed_at)
            if available > receipt_cutoff:
                continue
        observed.append((bar, available))
        if (
            (bar.start_at, bar.end_at, bar.session_date) in wanted
            and (bar.start_at, bar.end_at, bar.session_date)
            == (raw.start_at, raw.end_at, raw.session_date)
            and coherent_bar_prices(bar, raw, bundle.provenance.adjustment, allow_close_only=True)
        ):
            selected_bar = raw if qfq else bar
            eligible.append(selected_bar.model_copy(update={"available_at": available}))
            source_ids[bar.start_at] = raw.bar_id
            if bar.range_source != "OHLC" or raw.range_source != "OHLC":
                unverified_starts.add(bar.start_at)
    observed_through = max((bar.session_date for bar, _ in observed), default=decision)
    observed_at = max((available for _, available in observed), default=None)
    observed_end = max((bar.end_at for bar, _ in observed), default=None)
    if qfq and eligible:
        try:
            eligible = adjust_from_issuance(
                eligible,
                bundle.factors,
                bundle.factors if issuance_factors is None else issuance_factors,
                decision,
            )
        except DataError:
            missing = (None,) * len(dates)
            return OutcomeWindow(
                dates,
                missing,
                observed_through,
                missing,
                period_sessions,
                price_basis_unverified=True,
                period_starts=starts,
                period_ends=ends,
                observed_at=observed_at,
            )
    if price_scale != 1.0:
        eligible = tuple(
            bar.model_copy(
                update={
                    field: getattr(bar, field) * price_scale
                    for field in ("open", "high", "low", "close")
                }
            )
            for bar in eligible
        )
    by_start = {bar.start_at: bar for bar in eligible}
    halted_slots = {}
    conflicting_slots = set()
    if bundle.us_halts:
        for period in selected:
            slot = (period.start_at, period.end_at, period.end_session)
            proofs = [
                row
                for row in bundle.us_halts
                if row.halt.sip_wide_stop
                and row.halt.effective_at
                <= period.start_at
                < period.end_at
                <= row.resume.effective_at
                and row.resume.effective_at <= bar_cutoff
                and row.known_at <= receipt_cutoff
            ]
            if not proofs:
                continue
            if any(
                bar.start_at < period.end_at and period.start_at < bar.end_at for bar, _ in observed
            ):
                # Two sources disagree about a tradable interval. Neither can
                # silently turn this slot into a hit or a verified empty slot.
                conflicting_slots.add(slot)
                empty.pop(slot, None)
                continue
            proof = min(proofs, key=lambda row: (row.known_at, row.evidence_id))
            empty[slot] = (proof.evidence_id, proof.known_at)
            halted_slots[slot] = proof.evidence_id
    expected: set[tuple[datetime, datetime, date]] = set()
    calendar_ok = True
    if selected:
        try:
            calendar = load_calendar(bundle.instrument, min(dates), max(dates))
            duration = minutes(bundle.timeframe)
            if duration is None:
                raise DataError("intraday timeframe required")
            for session in calendar.sessions:
                if session.date in dates:
                    expected.update(
                        (opened, closed, session.date)
                        for opened, closed in intraday_windows(session, duration)
                    )
        except DataError:
            calendar_ok = False
    bars: list[Bar | None] = []
    closing: list[Bar | None] = []
    mismatch_indices: set[int] = set()
    incomplete_indices: set[int] = set()
    empty_receipts: list[str | None] = [None] * len(selected)
    empty_visible: list[datetime | None] = [None] * len(selected)
    halt_receipts: list[str | None] = [None] * len(selected)
    evidence_ends = [
        period.end_at
        for period in selected
        if (period.start_at, period.end_at, period.end_session) in expected
        and (period.start_at, period.end_at, period.end_session) in empty
    ]
    if observed_end is not None:
        evidence_ends.append(observed_end)
    observed_end = max(evidence_ends, default=None)
    delay = scoped_snapshot_delay(bundle)
    for index, period in enumerate(selected):
        slot = (period.start_at, period.end_at, period.end_session)
        if not calendar_ok or slot not in expected:
            mismatch_indices.add(index)
            bars.append(None)
            closing.append(None)
            continue
        if slot in conflicting_slots:
            incomplete_indices.add(index)
            source_ids.pop(period.start_at, None)
            bars.append(None)
            closing.append(None)
            continue
        bar = by_start.get(period.start_at)
        if bar is None or bar.end_at != period.end_at:
            if proof := empty.get(slot):
                empty_receipts[index], empty_visible[index] = proof
                halt_receipts[index] = halted_slots.get(slot)
                observed_through = max(observed_through, period.end_session)
                observed_at = max(observed_at or proof[1], proof[1])
            elif (observed_end is not None and period.end_at <= observed_end) or (
                delay is not None and period.end_at + timedelta(minutes=delay) <= bar_cutoff
            ):
                incomplete_indices.add(index)
            bars.append(None)
            closing.append(None)
            continue
        bars.append(bar)
        closing.append(bar)
    return OutcomeWindow(
        dates,
        tuple(bars),
        observed_through,
        tuple(closing),
        period_sessions,
        frozenset(dates[index] for index in mismatch_indices),
        period_starts=starts,
        period_ends=ends,
        observed_at=observed_at,
        mismatch_indices=frozenset(mismatch_indices),
        incomplete_indices=frozenset(incomplete_indices),
        source_bar_ids=tuple(source_ids.get(start) for start in starts),
        unverified_range_indices=frozenset(
            i for i, start in enumerate(starts) if start in unverified_starts
        ),
        no_trade_receipts=tuple(empty_receipts) if any(empty_receipts) else (),
        no_trade_visible_at=tuple(empty_visible) if any(empty_visible) else (),
        halt_receipts=tuple(halt_receipts) if any(halt_receipts) else (),
    )


def close_band(window: OutcomeWindow, decision_close: float, atr: float, horizon: int) -> Outcome:
    if horizon < 1 or not math.isfinite(atr) or atr <= 0:
        return Outcome("UNDEFINED_EVENT")
    if len(window.dates) < horizon:
        return Outcome("RIGHT_CENSORED")
    bar = window.close_bar(horizon)
    if bar is None:
        if window.no_trade_receipts and window.no_trade_receipts[horizon - 1]:
            return window.missing_index(horizon - 1)
        return window.missing(window.dates[horizon - 1])
    upper = decision_close + atr
    lower = decision_close - atr
    status = "UP" if bar.close > upper else "DOWN" if bar.close < lower else "RANGE"
    return Outcome(status, bar.session_date, bar.close)


def target_hit(target: PriceZone, bias: str, bar: Bar) -> bool:
    return (
        (bar.high >= target.low and bar.low <= target.high)
        or (bias == "UP" and bar.low > target.high)
        or (bias == "DOWN" and bar.high < target.low)
    )


def first_touch(
    scenario: WaveScenario, window: OutcomeWindow, horizon: int, *, confirmation: bool
) -> Outcome:
    invalidations = [c for c in scenario.conditions if c.kind == "INVALIDATION"]
    confirmations = [c for c in scenario.conditions if c.kind == "CONFIRMATION"]
    if not invalidations or not (confirmations if confirmation else scenario.target_zones):
        return Outcome("UNDEFINED_EVENT")
    for index, (day, bar) in enumerate(
        zip(window.dates[:horizon], window.bars[:horizon], strict=True)
    ):
        if bar is None:
            return window.missing(day)
        uses_wicks = not confirmation or any(
            c.side != "CLOSE" for c in (*invalidations, *confirmations)
        )
        if uses_wicks and not _verified_range(window, index, bar):
            return Outcome("INCOMPLETE_DATA", day)
        invalidated = any(condition_hit(condition, bar) for condition in invalidations)
        if confirmation:
            hit = any(condition_hit(condition, bar) for condition in confirmations)
        else:
            hit = target_hit(scenario.target_zones[0], scenario.next_leg_bias, bar)
        if hit and invalidated:
            return Outcome("AMBIGUOUS_SAME_BAR", day)
        if hit:
            return Outcome("CONFIRMED_FIRST" if confirmation else "TARGET_FIRST", day)
        if invalidated:
            return Outcome("INVALIDATED_FIRST", day)
    if len(window.dates) < horizon:
        return Outcome("RIGHT_CENSORED")
    return Outcome("EXPIRED", window.dates[horizon - 1])


_STOPS = frozenset({"INVALIDATION", "STAGE_EXIT"})


def _typed_hit(item: OutlookCondition, window: OutcomeWindow, index: int, bar: Bar) -> bool | None:
    level = item.condition
    # Provider daily envelopes may start at midnight and finish after the
    # exchange closes. Eligibility uses the frozen trading period instead.
    opened = window.period_starts[index] if window.period_starts else bar.start_at
    closed = window.period_ends[index] if window.period_ends else bar.end_at
    if closed <= level.active_from:
        return False
    if level.side != "CLOSE" and (
        opened < level.active_from or not _verified_range(window, index, bar)
    ):
        # Neither a partial interval nor an imputed high/low establishes
        # whether the condition was first touched while active.
        return None
    return condition_hit(level, bar)


def _verified_range(window: OutcomeWindow, index: int, bar: Bar) -> bool:
    return bar.range_source == "OHLC" and index not in window.unverified_range_indices


def _outlook_gates(
    case: OutlookCase, window: OutcomeWindow, index: int, bar: Bar, *, check_advance: bool
) -> tuple[str | None, tuple[OutlookCondition, ...], tuple[OutlookCondition, ...]]:
    typed = case.condition_audit_version is not None
    stops = []
    advances = []
    for item in case.conditions:
        if item.role not in _STOPS and not (check_advance and item.role == "ADVANCE"):
            continue
        hit = _typed_hit(item, window, index, bar) if typed else condition_hit(item.condition, bar)
        if hit is None:
            return "INCOMPLETE_DATA", (), ()
        if hit:
            (advances if item.role == "ADVANCE" else stops).append(item)
    roles = {item.role for item in stops}
    if typed and roles == _STOPS:
        stop = "AMBIGUOUS_SAME_BAR"
    elif "INVALIDATION" in roles:
        stop = "INVALIDATED_FIRST"
    elif "STAGE_EXIT" in roles:
        stop = "STAGE_EXIT_FIRST"
    else:
        stop = None
    return stop, tuple(stops), tuple(advances)


def _source_bar_id(window: OutcomeWindow, index: int, bar: Bar) -> str | None:
    return window.source_bar_ids[index] if window.source_bar_ids else bar.bar_id


def _condition_observation(
    item: OutlookCondition, window: OutcomeWindow, horizon: int
) -> OutlookConditionObservation:
    eligible = False
    observable = item.condition.active_from
    for index, bar in enumerate(window.bars[:horizon]):
        if window.period_ends and window.period_ends[index] <= item.condition.active_from:
            continue
        day = window.dates[index]
        if bar is None:
            if (
                window.no_trade_visible_at
                and (known := window.no_trade_visible_at[index]) is not None
                and item.condition.side != "CLOSE"
            ):
                eligible = True
                observable = max(observable, known)
                continue
            return OutlookConditionObservation(
                frozen=item, status=window.missing_index(index).status, session=day
            )
        hit = _typed_hit(item, window, index, bar)
        if hit is None or _source_bar_id(window, index, bar) is None:
            return OutlookConditionObservation(frozen=item, status="INCOMPLETE_DATA", session=day)
        eligible |= bar.end_at > item.condition.active_from
        observable = max(observable, bar.usable_at)
        if hit:
            return OutlookConditionObservation(
                frozen=item,
                status="TRIGGERED",
                session=day,
                bar_id=_source_bar_id(window, index, bar),
                start_at=bar.start_at,
                end_at=bar.end_at,
                observable_at=observable,
                observed_price=getattr(bar, item.condition.side.lower()),
            )
    if len(window.bars) < horizon:
        return OutlookConditionObservation(frozen=item, status="RIGHT_CENSORED")
    return OutlookConditionObservation(
        frozen=item,
        status="NOT_TOUCHED" if eligible else "NOT_ACTIVE",
        session=window.dates[horizon - 1],
        observable_at=observable if eligible else None,
    )


def _bar_outcome(
    status: str,
    window: OutcomeWindow,
    index: int,
    bar: Bar,
    evidence: tuple[str, ...] = (),
    *,
    conditions: tuple[OutlookCondition, ...] = (),
    typed: bool = False,
) -> Outcome:
    return Outcome(
        status,
        window.dates[index],
        evidence=tuple(item.condition.reason for item in conditions) + evidence,
        bar_id=_source_bar_id(window, index, bar),
        start_at=bar.start_at,
        end_at=bar.end_at,
        condition_audit=OutlookConditionAudit(decision_bar_conditions=conditions)
        if typed
        else None,
    )


def evaluate_outlook_event(
    spec: EventSpec,
    case: OutlookCase,
    window: OutcomeWindow,
) -> Outcome:
    """Settle the event and retain each typed condition even when no event is defined."""
    outcome = (
        Outcome("PRICE_BASIS_UNVERIFIED")
        if case.condition_audit_version is not None and window.price_basis_unverified
        else _evaluate_outlook_event(spec, case, window)
    )
    if case.condition_audit_version is None:
        return outcome
    return replace(
        outcome,
        condition_audit=OutlookConditionAudit(
            available_bar_ids=tuple(
                _source_bar_id(window, index, bar) if bar is not None else None
                for index, bar in enumerate(window.bars[: spec.horizon])
            ),
            no_trade_receipts=window.no_trade_receipts[: spec.horizon],
            halt_receipts=window.halt_receipts[: spec.horizon],
            first_touches=tuple(
                _condition_observation(item, window, spec.horizon) for item in case.conditions
            ),
            decision_bar_conditions=(
                outcome.condition_audit.decision_bar_conditions if outcome.condition_audit else ()
            ),
        ),
    )


def _evaluate_outlook_event(
    spec: EventSpec,
    case: OutlookCase,
    window: OutcomeWindow,
) -> Outcome:
    issued = next((event for event in case.events if event.event_id == spec.event_id), None)
    if issued is not None and issued.state == "UNDEFINED":
        return Outcome("UNDEFINED_EVENT", evidence=(issued.reason,) if issued.reason else ())
    typed = case.condition_audit_version is not None
    if spec.evaluator == "advance_first":
        if not any(item.role == "ADVANCE" for item in case.conditions):
            return Outcome("UNDEFINED_EVENT")
        if not any(item.role in {"INVALIDATION", "STAGE_EXIT"} for item in case.conditions):
            return Outcome("UNDEFINED_EVENT")
        for index, bar in enumerate(window.bars[: spec.horizon]):
            if bar is None:
                if _can_skip_empty_slot(case, window, index, check_advance=True):
                    continue
                return window.missing_index(index)
            if typed and _source_bar_id(window, index, bar) is None:
                return Outcome("INCOMPLETE_DATA", window.dates[index])
            stop, stops, advances = _outlook_gates(case, window, index, bar, check_advance=True)
            if stop or advances:
                status = (
                    "AMBIGUOUS_SAME_BAR"
                    if stop not in {None, "INCOMPLETE_DATA"} and advances
                    else stop or "CONFIRMED_FIRST"
                )
                return _bar_outcome(
                    status, window, index, bar, conditions=stops + advances, typed=typed
                )
        return _outlook_expiry(window, spec)
    if spec.evaluator == "target_first":
        if case.target is None or not any(
            item.role in {"INVALIDATION", "STAGE_EXIT"} for item in case.conditions
        ):
            return Outcome("UNDEFINED_EVENT")
        if case.target_mode == "AFTER_ADVANCE" and not any(
            item.role == "ADVANCE" for item in case.conditions
        ):
            return Outcome("UNDEFINED_EVENT")
        waiting = case.target_mode == "AFTER_ADVANCE"
        target_evidence = (case.target.label,)
        for index, bar in enumerate(window.bars[: spec.horizon]):
            if bar is None:
                if _can_skip_empty_slot(case, window, index, check_advance=waiting):
                    continue
                return window.missing_index(index)
            if typed and _source_bar_id(window, index, bar) is None:
                return Outcome("INCOMPLETE_DATA", window.dates[index])
            stop, stops, advances = _outlook_gates(case, window, index, bar, check_advance=waiting)
            if stop == "INCOMPLETE_DATA" or (
                typed and not _verified_range(window, index, bar) and (not waiting or advances)
            ):
                return _bar_outcome("INCOMPLETE_DATA", window, index, bar, typed=typed)
            hit = target_hit(
                case.target,
                case.target_direction if case.target_direction != "UNKNOWN" else "UP",
                bar,
            )
            if waiting:
                if stop and advances:
                    return _bar_outcome(
                        "AMBIGUOUS_SAME_BAR",
                        window,
                        index,
                        bar,
                        conditions=stops + advances,
                        typed=typed,
                    )
                if stop:
                    return _bar_outcome(stop, window, index, bar, conditions=stops, typed=typed)
                if advances and hit:
                    return _bar_outcome(
                        "AMBIGUOUS_SAME_BAR",
                        window,
                        index,
                        bar,
                        target_evidence,
                        conditions=advances,
                        typed=typed,
                    )
                if advances:
                    waiting = False
                continue
            if stop and hit:
                return _bar_outcome(
                    "AMBIGUOUS_SAME_BAR",
                    window,
                    index,
                    bar,
                    target_evidence,
                    conditions=stops,
                    typed=typed,
                )
            if stop:
                return _bar_outcome(stop, window, index, bar, conditions=stops, typed=typed)
            if hit:
                return _bar_outcome(
                    "TARGET_FIRST", window, index, bar, target_evidence, typed=typed
                )
        return _outlook_expiry(window, spec)
    return Outcome("UNDEFINED_EVENT")


def _outlook_expiry(window: OutcomeWindow, spec: EventSpec) -> Outcome:
    if len(window.dates) < spec.horizon or not window.dates:
        return Outcome("RIGHT_CENSORED")
    for index, bar in enumerate(window.bars[: spec.horizon]):
        if bar is None and not (window.no_trade_receipts and window.no_trade_receipts[index]):
            return window.missing_index(index)
    return Outcome("EXPIRED", window.dates[spec.horizon - 1])


def _can_skip_empty_slot(
    case: OutlookCase, window: OutcomeWindow, index: int, *, check_advance: bool
) -> bool:
    if not window.no_trade_receipts or window.no_trade_receipts[index] is None:
        return False
    return not any(
        item.condition.side == "CLOSE"
        and (item.role in _STOPS or (check_advance and item.role == "ADVANCE"))
        and item.condition.active_from < window.period_ends[index]
        for item in case.conditions
    )
