"""Follow separate issued counts without promoting them to the trading outlook."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from elliottwaver.data.adjustment import adjust_from_issuance, provider_price_scale
from elliottwaver.data.calendar import continuous_session_open, load_calendar, session_date_at
from elliottwaver.data.periods import as_weekly, intraday_windows
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.errors import DataError
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.evaluation.outcomes import outcome_window, period_dates
from elliottwaver.schemas.brief import Brief, GroupingConditionHit, GroupingFollowup
from elliottwaver.schemas.market import Bar, MarketDataBundle
from elliottwaver.timeframes import minutes


def _intraday_gaps(
    bundle: MarketDataBundle, start: datetime, end: datetime, duration: int
) -> tuple[tuple[datetime, datetime], ...]:
    step = timedelta(minutes=duration)
    starts = tuple(gap for gap in proof_gap_times(bundle) if gap + step > start and gap < end)
    if not starts:
        return ()
    first, last = (session_date_at(bundle.instrument, stamp) for stamp in (starts[0], starts[-1]))
    try:
        calendar = load_calendar(bundle.instrument, first, last)
    except DataError:
        ends = {}
    else:
        ends = {
            a: b
            for session in calendar.sessions
            if first <= session.date <= last
            for a, b in intraday_windows(session, duration)
        }
    slots = tuple((gap, min(ends.get(gap, gap + step), end)) for gap in starts)
    return tuple((opened, closed) for opened, closed in slots if closed > start)


def _followup_bars(
    previous: Brief,
    current: Brief,
    original: MarketDataBundle,
    latest: MarketDataBundle,
    start: datetime,
) -> tuple[tuple[tuple[Bar, Bar | None], ...], tuple[tuple[datetime, datetime], ...]] | None:
    """Return raw evidence and range in the issuing coordinate, plus expected gaps."""
    scale = 1.0
    if (
        previous.adjustment == "provider_all"
        and original.provenance.price_coordinate_id != latest.provenance.price_coordinate_id
    ):
        scale = provider_price_scale(
            original, latest, previous.market_asof, issued_as_of=previous.as_of
        )
        if scale is None:
            return None
    start_bar = previous.last_bar_end_at
    end_bar = current.last_bar_end_at
    if start_bar is None or end_bar is None:
        return None
    if (duration := minutes(current.timeframe)) is not None:
        if not latest.expected_bar_starts:
            return None
        raw = tuple(bar for bar in latest.raw_bars if start_bar <= bar.start_at < end_bar)
        if previous.adjustment == "basis_date_qfq" and raw:
            try:
                priced = adjust_from_issuance(
                    raw, latest.factors, original.factors, previous.market_asof
                )
            except DataError:
                return None
        else:
            by_start = {
                bar.start_at: bar for bar in latest.bars if start_bar <= bar.start_at < end_bar
            }
            priced = tuple(
                by_start[bar.start_at].model_copy(
                    update={
                        key: getattr(by_start[bar.start_at], key) * scale
                        for key in ("open", "high", "low", "close")
                    }
                )
                for bar in raw
            )
        return tuple(zip(raw, priced, strict=True)), _intraday_gaps(
            latest, start, end_bar, duration
        )

    weekly = current.timeframe == "1w"
    if weekly and latest.timeframe == "1d":
        latest = as_weekly(latest)
    horizon = sum(
        previous.market_asof < day <= current.market_asof
        for day in period_dates(
            latest.sessions, weekly=weekly, week_start=latest.instrument.week_start
        )
    )
    if not horizon:
        return (), ()
    window = outcome_window(
        latest,
        previous.market_asof,
        horizon,
        outcome_as_of=current.market_asof,
        issuance_factors=tuple(
            point for point in original.factors if point.effective_date <= previous.market_asof
        ),
        price_scale=scale,
    )
    raw_by_day = {
        bar.session_date: bar
        for bar in latest.raw_bars
        if previous.market_asof < bar.session_date <= current.market_asof
    }
    zone = ZoneInfo(latest.instrument.timezone)
    gaps = []
    pairs = []
    for day, priced in zip(window.dates, window.bars, strict=True):
        if (raw := raw_by_day.get(day)) is None:
            opened = (
                continuous_session_open(latest.instrument, day)
                if latest.instrument.continuous_calendar is not None
                else datetime.combine(day, time.min, zone)
            )
            closed = (
                opened + timedelta(days=1)
                if latest.instrument.continuous_calendar is not None
                else datetime.combine(day + timedelta(days=1), time.min, zone)
            )
            gaps.append((opened, closed))
        else:
            pairs.append((raw, priced))
    return tuple(pairs), tuple(gaps)


def grouping_followups(
    previous: Brief,
    current: Brief,
    original: MarketDataBundle | None,
    latest: MarketDataBundle | None,
    *,
    comparable: bool,
) -> tuple[GroupingFollowup, ...]:
    """Only the named branch's own price evidence can invalidate that branch."""
    if not previous.grouping_alternatives:
        return ()
    start = max(
        previous.as_of,
        previous.evidence_as_of or previous.as_of,
        previous.last_bar_end_at or previous.as_of,
        previous.outlook.issued_at if previous.outlook else previous.as_of,
    )
    witness = (
        _followup_bars(previous, current, original, latest, start)
        if comparable
        and previous.mode == current.mode
        and previous.retrospective == current.retrospective
        and original
        and latest
        else None
    )
    seen = set()
    followups = []
    for group in previous.grouping_alternatives:
        for reading in (group.extension, group.flat):
            if reading.scenario_id in seen:
                continue
            seen.add(reading.scenario_id)
            hits = []
            status = "NOT_COMPARABLE"
            if witness is not None:
                bars, gaps = witness
                active_from = min(
                    max(start, condition.active_from) for condition in reading.conditions
                )
                gaps = [(opened, closed) for opened, closed in gaps if closed > active_from]
                prefix_at = active_from
                observed_any = False
                tested: set[int] = set()
                unknown_range: set[int] = set()
                for raw, bar in bars:
                    if raw.end_at <= active_from:
                        continue
                    if (
                        bar is None
                        or not raw.is_final
                        or max(raw.usable_at, bar.usable_at) > current.as_of
                        or (current.last_bar_end_at and raw.end_at > current.last_bar_end_at)
                        or (
                            current.mode == "LIVE"
                            and max(raw.observed_at, bar.observed_at)
                            > (current.evidence_as_of or current.as_of)
                        )
                    ):
                        gaps.append((raw.start_at, raw.end_at))
                        continue
                    prefix_at = max(prefix_at, raw.usable_at, bar.usable_at)
                    if current.mode == "LIVE":
                        prefix_at = max(prefix_at, raw.observed_at, bar.observed_at)
                    for i, condition in enumerate(reading.conditions):
                        active = max(start, condition.active_from)
                        tick = raw.end_at if condition.side == "CLOSE" else raw.start_at
                        if i in tested or raw.end_at <= active:
                            continue
                        if condition.side != "CLOSE" and (
                            tick < active
                            or raw.range_source != "OHLC"
                            or bar.range_source != "OHLC"
                        ):
                            unknown_range.add(i)
                            continue
                        observed_any = True
                        if not condition_hit(condition, bar):
                            continue
                        tested.add(i)
                        hits.append(
                            GroupingConditionHit(
                                condition=condition,
                                bar_id=raw.bar_id,
                                session=raw.session_date,
                                observable_at=prefix_at,
                                observed=getattr(bar, condition.side.lower()),
                                after_gap=i in unknown_range
                                or any(
                                    closed > active and opened < raw.end_at
                                    for opened, closed in gaps
                                ),
                            )
                        )
                invalidation = next(
                    (
                        hit
                        for hit in hits
                        if not hit.after_gap and hit.condition.kind == "INVALIDATION"
                    ),
                    None,
                )
                if invalidation and any(
                    not hit.after_gap
                    and hit.condition.kind != "INVALIDATION"
                    and hit.bar_id == invalidation.bar_id
                    for hit in hits
                ):
                    status = "AMBIGUOUS"
                elif invalidation:
                    status = "INVALIDATED"
                elif gaps or unknown_range:
                    status = "INCOMPLETE"
                elif hits:
                    status = "OBSERVED"
                else:
                    status = "NO_HIT" if observed_any else "INCOMPLETE"
            followups.append(
                GroupingFollowup(
                    scenario_id=reading.scenario_id,
                    count_key=reading.count_key,
                    pattern_type=reading.pattern_type,
                    stage=reading.stage,
                    status=status,
                    hits=tuple(hits),
                )
            )
    return tuple(followups)
