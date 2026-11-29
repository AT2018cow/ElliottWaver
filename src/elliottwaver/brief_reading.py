"""Presentation evidence. These records never feed a plan or an outcome label."""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import Session, TradingCalendar, bar_window, load_calendar
from elliottwaver.data.periods import bar_available, intraday_windows, uses_sparse_sina_auction
from elliottwaver.engine.projector import Projection
from elliottwaver.errors import DataError
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.schemas.brief import (
    BriefCard,
    BriefMarketReading,
    BriefReading,
    BriefSearchReading,
    ObservationReference,
)
from elliottwaver.schemas.market import WICK_UNVERIFIED, AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.timeframes import TIMEFRAMES, minutes


class _BarInterval(NamedTuple):
    session: date
    start: datetime
    end: datetime


class _ExpectedInterval(NamedTuple):
    bar: _BarInterval
    daily_components: tuple[_BarInterval, ...] = ()


def _reading_calendar(source: MarketDataBundle, start: date, end: date) -> TradingCalendar | None:
    try:
        calendar = load_calendar(source.instrument, start, end)
    except DataError:
        return None
    # The calendar digest includes the queried range. Compare generator versions.
    if source.provenance.calendar_version.split("/")[:2] != calendar.version.split("/")[:2]:
        return None
    return calendar


def _daily_window(
    session: Session, bundle: MarketDataBundle, buffer: int
) -> tuple[datetime, datetime, datetime]:
    provenance = bundle.provenance
    market = bundle.instrument.market
    if (
        provenance.source_timeframe in TIMEFRAMES
        and provenance.source_timeframe.endswith("m")
        and provenance.aggregation == f"{provenance.source_timeframe}->1d"
    ):
        # Unlike native U.S. date labels, a derived day spans the exchange session.
        delay = timedelta(minutes=buffer if market == "US" else 0)
        return session.open_at, session.close_at, session.close_at + delay
    return bar_window(session, market, buffer)


def _weeks(calendar: TradingCalendar) -> dict[tuple[int, int], list[Session]]:
    weeks: dict[tuple[int, int], list[Session]] = {}
    for row in calendar.sessions:
        weeks.setdefault(row.date.isocalendar()[:2], []).append(row)
    return weeks


def _week_interval(week: list[Session], bundle: MarketDataBundle, buffer: int) -> _ExpectedInterval:
    daily = tuple(_BarInterval(row.date, *_daily_window(row, bundle, buffer)[:2]) for row in week)
    return _ExpectedInterval(_BarInterval(week[-1].date, daily[0].start, daily[-1].end), daily)


def _intraday_intervals(
    session: Session, bundle: MarketDataBundle, duration: int
) -> tuple[_BarInterval, ...]:
    return tuple(
        _BarInterval(session.date, start, end)
        for start, end in intraday_windows(
            session,
            duration,
            auction_sparse=uses_sparse_sina_auction(
                bundle.instrument, bundle.timeframe, bundle.provenance.feed
            ),
        )
    )


def _expected_interval(
    request: AnalysisRequest, source: MarketDataBundle, prepared: MarketDataBundle, buffer: int
) -> _ExpectedInterval | None:
    instrument = prepared.instrument
    through = request.end or request.as_of.astimezone(ZoneInfo(instrument.timezone)).date()
    last = prepared.raw_bars[-1]
    duration = minutes(request.timeframe)
    calendar = _reading_calendar(source, min(last.session_date, through), through)
    if calendar is None:
        return None
    cap = request.bar_end_at or request.as_of
    sessions = calendar.sessions
    market = instrument.market
    delay = timedelta(minutes=buffer if market == "US" else 0)
    if request.timeframe == "1w":
        if not sessions or sessions[-1].date <= through:
            return None  # Cannot prove that the end of the final week is present.
        for week in reversed(_weeks(calendar).values()):
            last_session = week[-1]
            if last_session.date > through:
                continue
            _, end, usable = _daily_window(last_session, prepared, buffer)
            if end <= cap and usable <= request.as_of:
                return _week_interval(week, prepared, buffer)
        return None

    for session in reversed(sessions):
        if session.date > through:
            continue
        if duration:
            for bar in reversed(_intraday_intervals(session, prepared, duration)):
                if bar.end <= cap and bar.end + delay <= request.as_of:
                    return _ExpectedInterval(bar)
        else:
            start, end, usable = _daily_window(session, prepared, buffer)
            if end <= cap and usable <= request.as_of:
                return _ExpectedInterval(_BarInterval(session.date, start, end))
    return None


def _complete_interval(
    wanted: _ExpectedInterval, bundle: MarketDataBundle, index: int = -1
) -> bool:
    provenance = bundle.provenance
    require_components = wanted.daily_components and (
        provenance.source_timeframe not in {"", "1w"} or provenance.aggregation.endswith("->1w")
    )
    for series, daily in (
        (bundle.raw_bars, bundle.raw_daily_context),
        (bundle.bars, bundle.daily_context),
    ):
        bar = series[index]
        if (bar.session_date, bar.start_at, bar.end_at) != wanted.bar:
            return False
        if wanted.daily_components and (require_components or daily):
            first, final = wanted.daily_components[0].session, wanted.daily_components[-1].session
            actual = tuple(
                (bar.session_date, bar.start_at, bar.end_at)
                for bar in daily
                if first <= bar.session_date <= final
            )
            if actual != wanted.daily_components:
                return False
    return True


def _observation_coverage(
    source: MarketDataBundle, bundle: MarketDataBundle, buffer: int
) -> Callable[[int], bool]:
    """Validate only intervals actually used as observation witnesses."""
    calendar = _reading_calendar(source, bundle.bars[0].session_date, bundle.bars[-1].session_date)
    sessions = {row.date: row for row in calendar.sessions} if calendar is not None else {}
    weeks = _weeks(calendar) if calendar is not None and bundle.timeframe == "1w" else {}
    duration = minutes(bundle.timeframe)
    checked: dict[int, bool] = {}

    def complete(index: int) -> bool:
        if index in checked:
            return checked[index]
        bar = bundle.bars[index]
        session = sessions.get(bar.session_date)
        wanted = None
        if session is not None:
            if duration:
                interval = next(
                    (
                        i
                        for i in _intraday_intervals(session, bundle, duration)
                        if i.end == bar.end_at
                    ),
                    None,
                )
                if interval is not None:
                    wanted = _ExpectedInterval(interval)
            elif bundle.timeframe == "1w":
                week = weeks.get(session.date.isocalendar()[:2])
                if week and calendar is not None and calendar.sessions[-1].date > week[-1].date:
                    wanted = _week_interval(week, bundle, buffer)
            else:
                wanted = _ExpectedInterval(
                    _BarInterval(session.date, *_daily_window(session, bundle, buffer)[:2])
                )
        checked[index] = wanted is not None and _complete_interval(wanted, bundle, index)
        return checked[index]

    return complete


def market_reading(
    request: AnalysisRequest,
    result: AnalysisResult,
    prepared: MarketDataBundle,
    source: MarketDataBundle,
    buffer: int,
) -> BriefMarketReading:
    wanted = _expected_interval(request, source, prepared, buffer)
    last = prepared.raw_bars[-1]
    codes = {line.split(":", 1)[0].strip() for line in result.warnings}
    limitations = []
    if wanted is None:
        limitations.append("EXPECTED_INTERVAL_UNVERIFIED")
    elif (last.session_date, last.end_at) != (wanted.bar.session, wanted.bar.end):
        limitations.append("EXPECTED_BAR_MISSING")
    elif not _complete_interval(wanted, prepared):
        limitations.append("INCOMPLETE_INTERVAL")
    if codes & {"UNKNOWN_SESSION_GAPS", "ALLOWED_GAPS"}:
        limitations.append("UNKNOWN_GAPS")
    if (
        WICK_UNVERIFIED in codes
        or prepared.bars[-1].range_source != "OHLC"
        or (last.range_source != "OHLC")
    ):
        limitations.append("UNVERIFIED_RANGE")
    if result.status == "INSUFFICIENT_DATA":
        limitations.append("INSUFFICIENT_DATA")
    # Report a receipt still missing at the cutoff, never inspect later receipts
    # to claim why it was missing. A physically cut prefix gives the same finding.
    late = (
        request.evidence_as_of is not None
        and "EXPECTED_BAR_MISSING" in limitations
        and source.as_of >= request.as_of
    )
    if late:
        limitations.append("RECEIPT_NOT_AVAILABLE")
    elif result.status == "STALE_DATA" or "STALE_SNAPSHOT" in codes:
        limitations.append("STALE_SNAPSHOT")
    if late:
        state = "LATE"
    elif "UNKNOWN_GAPS" in limitations:
        state = "GAPS"
    elif "UNVERIFIED_RANGE" in limitations:
        state = "RANGE_UNVERIFIED"
    elif {"STALE_SNAPSHOT", "EXPECTED_BAR_MISSING"} & set(limitations):
        state = "STALE"
    elif limitations:
        state = "UNKNOWN"
    else:
        state = "CHECKED"
    return BriefMarketReading(
        state=state,
        last_end_at=last.end_at,
        expected_session=wanted.bar.session if wanted else None,
        expected_end_at=wanted.bar.end if wanted else None,
        limitations=tuple(limitations),
    )


def search_reading(result: AnalysisResult) -> BriefSearchReading:
    diag = result.diagnostics
    if diag.search_truncated or result.status == "SEARCH_LIMITED":
        return BriefSearchReading(
            state="TRUNCATED",
            reasons=tuple(x for x in (diag.truncation_reason or "").split(",") if x),
            root_phase=diag.root_frontier_stop.phase if diag.root_frontier_stop else None,
        )
    if result.status in {"INSUFFICIENT_DATA", "STALE_DATA"} and diag.expansions == 0:
        return BriefSearchReading(state="NOT_RUN")
    return BriefSearchReading(state="NOT_TRUNCATED")


def _observation_references(
    request: AnalysisRequest,
    result: AnalysisResult,
    prepared: MarketDataBundle,
    source: MarketDataBundle,
    buffer: int,
    cards: tuple[BriefCard, ...],
    projections: dict[str, Projection],
) -> tuple[ObservationReference, ...]:
    ends = {bar.end_at: i for i, bar in enumerate(prepared.bars)}
    cutoff = request.knowledge_cutoff
    live = request.mode == "LIVE"
    refs = []
    complete = _observation_coverage(source, prepared, buffer)
    for card in cards:
        projection = projections.get(card.scenario_id)
        tree = card.structure
        if projection is None or projection.stop_hit or tree is None or tree.status == "REJECTED":
            continue
        root = next((node for node in tree.nodes if node.node_id == tree.root_id), None)
        if root is None or any(rule.status == "FAIL" for rule in root.rules):
            continue
        points = {point.pivot.pivot_id: point for point in root.points}
        stage_start = max(
            (
                point.pivot.index
                for point in root.points
                if (
                    point.pivot.state in {"CONFIRMED", "SEED"}
                    and point.pivot.confirmed_at is not None
                )
            ),
            default=len(prepared.bars),
        )
        stage_bars = prepared.bars[stage_start + 1 :]
        if any(
            condition_hit(item.condition, bar)
            for item in projection.conditions
            if item.role in {"INVALIDATION", "STAGE_EXIT"}
            for bar in stage_bars
        ):
            continue
        advances = {item.condition for item in projection.conditions if item.role == "ADVANCE"}
        for level, anchor in projection.observation_anchors:
            point = points.get(anchor.pivot_id)
            if (
                point is None
                or anchor.state not in {"CONFIRMED", "SEED"}
                or (known := anchor.confirmed_at) is None
                or not known <= level.active_from <= cutoff
                or point.pivot != anchor
                or anchor.price != level.price
                or level not in card.conditions
                or level.coordinate_id != result.price_coordinate_id
                or point.price_coordinate_id != level.coordinate_id
                or not 0 <= anchor.index < len(prepared.bars)
                or (confirm := ends.get(point.confirmation_bar_end_at)) is None
                or confirm <= anchor.index
                or any(condition_hit(level, bar) for bar in stage_bars)
            ):
                continue
            bar, raw = prepared.bars[anchor.index], prepared.raw_bars[anchor.index]
            confirmer, raw_confirm = prepared.bars[confirm], prepared.raw_bars[confirm]
            if (
                anchor.extreme_bar_id != bar.bar_id
                or anchor.confirmed_bar_id != confirmer.bar_id
                or raw.bar_id != point.bar_id
                or raw_confirm.bar_id != point.raw_confirmation_bar_id
                or raw.end_at != point.extreme_bar_end_at
                or raw.start_at != anchor.extreme_at
                or any(b.range_source != "OHLC" for b in (bar, raw, confirmer, raw_confirm))
                or not (complete(anchor.index) and complete(confirm))
                or getattr(bar, anchor.kind.lower()) != level.price
                or max(raw.usable_at, bar.usable_at, raw_confirm.usable_at, confirmer.usable_at)
                > request.as_of
                or max(bar_available(bar, raw, live), bar_available(confirmer, raw_confirm, live))
                > known
            ):
                continue
            refs.append(
                ObservationReference(
                    scenario_id=card.scenario_id,
                    timeframe=result.timeframe,
                    snapshot_id=result.input_snapshot_id,
                    price_coordinate_id=level.coordinate_id,
                    pivot_id=anchor.pivot_id,
                    extreme_raw_bar_id=raw.bar_id,
                    confirmation_raw_bar_id=raw_confirm.bar_id,
                    known_at=known,
                    condition=level,
                    advances_stage=True if level in advances else None,
                )
            )
    return tuple(refs)


def make_reading(
    request: AnalysisRequest,
    result: AnalysisResult,
    prepared: MarketDataBundle,
    source: MarketDataBundle,
    buffer: int,
    *,
    cards: tuple[BriefCard, ...] = (),
    projections: dict[str, Projection] | None = None,
) -> BriefReading:
    market = market_reading(request, result, prepared, source, buffer)
    return BriefReading(
        market=market,
        search=search_reading(result),
        observation_references=(
            _observation_references(request, result, prepared, source, buffer, cards, projections)
            if market.state == "CHECKED" and projections
            else ()
        ),
    )
