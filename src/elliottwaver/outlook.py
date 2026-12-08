"""Build the short-term outlook from selected brief cards and gated projections."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from elliottwaver.data.calendar import load_calendar, week_key
from elliottwaver.data.periods import intraday_windows, uses_sparse_sina_auction
from elliottwaver.engine.projector import Projection
from elliottwaver.evaluation.events import INTRADAY_EVENTS
from elliottwaver.schemas.brief import BriefCard
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.outlook import (
    BriefOutlook,
    OutlookCase,
    OutlookCondition,
    OutlookEvent,
    OutlookPeriod,
)
from elliottwaver.schemas.wave import AnalysisResult, LevelCondition
from elliottwaver.timeframes import minutes

_SLOTS = ("PRIMARY", "ALTERNATE_1", "ALTERNATE_2")


def _intraday_periods(
    prepared: MarketDataBundle, market_asof: date, timeframe: str, issued_at: datetime
) -> tuple[tuple[OutlookPeriod, ...], int, str, int]:
    duration = minutes(timeframe)
    if duration is None:
        raise ValueError(f"intraday timeframe required: {timeframe}")
    horizon = 5
    last_error: Exception | None = None
    for days in (70, 35, 20, 15, 10):
        try:
            calendar = load_calendar(
                prepared.instrument,
                market_asof,
                market_asof + timedelta(days=days),
                clip_to_coverage=prepared.instrument.us_archive_calendar is not None,
            )
        except Exception as exc:  # calendar coverage can end before the requested window
            last_error = exc
            continue
        periods: list[OutlookPeriod] = []
        slot = 0
        auction_sparse = uses_sparse_sina_auction(
            prepared.instrument, timeframe, prepared.provenance.feed
        )
        next_unknown = min(
            (d for d in calendar.unverified_sessions if d >= market_asof), default=date.max
        )
        for session in calendar.sessions:
            if session.date >= next_unknown:
                break
            for opened, closed in intraday_windows(
                session, duration, auction_sparse=auction_sparse
            ):
                if opened < prepared.bars[-1].end_at:
                    continue
                slot += 1
                if opened < issued_at:
                    continue
                periods.append(
                    OutlookPeriod(
                        start_at=opened,
                        end_session=session.date,
                        end_at=closed,
                        sessions=(session.date,),
                    )
                )
                if len(periods) >= horizon:
                    return tuple(periods), horizon, "BARS", slot
        last_error = last_error or ValueError("insufficient future intraday windows")
    raise ValueError(f"CALENDAR_UNAVAILABLE: {last_error}")


def _schedule(
    prepared: MarketDataBundle,
    market_asof: date,
    timeframe: str,
    issued_at: datetime | None = None,
) -> tuple[tuple[OutlookPeriod, ...], int, str, int]:
    """Freeze the periods and count all trading slots through the last one."""
    issued_at = issued_at or prepared.as_of
    if minutes(timeframe) is not None:
        return _intraday_periods(prepared, market_asof, timeframe, issued_at)
    horizon = 5 if timeframe == "1d" else 2
    unit = "SESSIONS" if timeframe == "1d" else "WEEKS"
    last_error: Exception | None = None
    for days in (70, 35, 20, 15, 10):
        try:
            calendar = load_calendar(
                prepared.instrument,
                market_asof,
                market_asof + timedelta(days=days),
                clip_to_coverage=prepared.instrument.us_archive_calendar is not None,
            )
        except Exception as exc:  # calendar coverage can end before the requested window
            last_error = exc
            continue
        next_unknown = min(
            (d for d in calendar.unverified_sessions if d > market_asof), default=date.max
        )
        if timeframe == "1d":
            future = (
                session
                for session in calendar.sessions
                if market_asof < session.date < next_unknown
            )
            selected = [
                (slot, session)
                for slot, session in enumerate(future, 1)
                if session.first_trade_at >= issued_at
            ][:horizon]
            periods = tuple(
                OutlookPeriod(
                    start_at=session.first_trade_at,
                    end_session=session.date,
                    end_at=session.close_at,
                    sessions=(session.date,),
                )
                for _, session in selected
            )
        else:
            current_week = week_key(market_asof, prepared.instrument.week_start)
            groups: list[tuple[tuple[int, int], list]] = []
            for session in calendar.sessions:
                if session.date <= market_asof:
                    continue
                if week_key(session.date, prepared.instrument.week_start) >= week_key(
                    next_unknown, prepared.instrument.week_start
                ):
                    break
                week = week_key(session.date, prepared.instrument.week_start)
                if week == current_week:
                    continue
                if groups and groups[-1][0] == week:
                    groups[-1][1].append(session)
                else:
                    groups.append((week, [session]))
            selected = [
                (slot, sessions)
                for slot, (_, sessions) in enumerate(groups, 1)
                if sessions[0].first_trade_at >= issued_at
            ][:horizon]
            periods = tuple(
                OutlookPeriod(
                    start_at=sessions[0].first_trade_at,
                    end_session=sessions[-1].date,
                    end_at=sessions[-1].close_at,
                    sessions=tuple(session.date for session in sessions),
                )
                for _, sessions in selected
            )
        if len(periods) >= horizon:
            return periods, horizon, unit, selected[-1][0]
        last_error = last_error or ValueError("insufficient future sessions")
    raise ValueError(f"CALENDAR_UNAVAILABLE: {last_error}")


def _periods(
    prepared: MarketDataBundle,
    market_asof: date,
    timeframe: str,
    issued_at: datetime | None = None,
) -> tuple[tuple[OutlookPeriod, ...], int, str]:
    periods, horizon, unit, _ = _schedule(prepared, market_asof, timeframe, issued_at)
    return periods, horizon, unit


def _fallback_role(condition: LevelCondition) -> str:
    if condition.kind == "INVALIDATION":
        return "INVALIDATION"
    if condition.kind == "STAGE_EXIT":
        return "STAGE_EXIT"
    return "CURRENT_EVIDENCE"


def _conditions(card: BriefCard, projection: Projection | None) -> tuple[OutlookCondition, ...]:
    if projection is not None:
        return projection.conditions
    if card.pattern_type == "WXY" and card.variant == "DOUBLE_THREE" and card.stage != "COMPLETE":
        return ()
    return tuple(
        OutlookCondition(
            role=_fallback_role(condition),
            condition=condition,
            source_index=index,
        )
        for index, condition in enumerate(card.conditions)
    )


def _target(
    card: BriefCard, projection: Projection | None, current: float
) -> tuple[object | None, str]:
    zones = projection.zones if projection is not None else card.target_zones
    if card.variant == "DOUBLE_THREE" or not zones:
        return None, "UNKNOWN"
    zone = zones[0]
    if zone.low > current:
        return zone, "UP"
    if zone.high < current:
        return zone, "DOWN"
    return None, "UNKNOWN"


def _event(event_id: str, available: bool, reason: str) -> OutlookEvent:
    return OutlookEvent(
        event_id=event_id,
        state="DEFINED" if available else "UNDEFINED",
        reason=None if available else reason,
    )


def _case(
    card: BriefCard,
    slot: str,
    projection: Projection | None,
    current: float,
    horizon_unit: str,
    timeframe: str = "1d",
    *,
    typed_audit: bool = False,
    event_horizon: int | None = None,
) -> OutlookCase:
    conditions = _conditions(card, projection)
    stop = any(item.role in {"INVALIDATION", "STAGE_EXIT"} for item in conditions)
    advance = any(item.role == "ADVANCE" for item in conditions)
    target, target_direction = _target(card, projection, current)
    current_direction = projection.current_leg_direction if projection else "UNKNOWN"
    advance_direction = projection.advance_direction if projection else "UNKNOWN"
    stop_hit = bool(projection is not None and projection.stop_hit)
    advance_pending = bool(projection is not None and projection.advance_pending)
    short_window = (
        projection is not None
        and projection.max_event_bars is not None
        and event_horizon is not None
        and projection.max_event_bars < event_horizon
    )
    if target is None or stop_hit:
        target_mode = "NONE"
    elif advance_pending or (
        current_direction != "UNKNOWN"
        and target_direction != "UNKNOWN"
        and current_direction != target_direction
    ):
        target_mode = "AFTER_ADVANCE"
    else:
        target_mode = "ACTIVE"
    if horizon_unit == "BARS":
        advance_id, target_id = INTRADAY_EVENTS[timeframe]
    else:
        suffix = "5D" if horizon_unit == "SESSIONS" else "2W"
        advance_id, target_id = f"ADVANCE_FIRST_{suffix}_V1", f"OUTLOOK_TARGET_FIRST_{suffix}_V1"
    advance_event = _event(
        advance_id,
        advance and stop and not stop_hit and not short_window,
        "STOP_ALREADY_HIT"
        if stop_hit
        else "THRUST_WINDOW_SHORTER_THAN_HORIZON"
        if short_window
        else "NO_ADVANCE_GATE"
        if not advance
        else "NO_STOP",
    )
    target_ready = (
        target is not None
        and stop
        and not stop_hit
        and not short_window
        and (target_mode != "AFTER_ADVANCE" or advance)
    )
    target_reason = (
        "STOP_ALREADY_HIT"
        if stop_hit
        else "THRUST_WINDOW_SHORTER_THAN_HORIZON"
        if short_window
        else "NO_VALID_TARGET"
        if target is None
        else "NO_STOP"
        if not stop
        else "NO_ADVANCE_GATE"
    )
    return OutlookCase(
        scenario_id=card.scenario_id,
        structure_key=card.structure_key,
        slot=slot,
        active_wave=projection.active_wave if projection else None,
        current_leg_direction=current_direction,
        advance_direction=advance_direction,
        condition_audit_version="typed-v1" if typed_audit else None,
        conditions=conditions,
        target_mode=target_mode,
        target_direction=target_direction,
        target=target,
        events=(
            advance_event,
            _event(target_id, target_ready, target_reason),
        ),
    )


def _fallback_shape(timeframe: str) -> tuple[int, str, str]:
    if minutes(timeframe) is not None:
        return 5, "BARS", "1.1"
    if timeframe == "1d":
        return 5, "SESSIONS", "1.0"
    return 2, "WEEKS", "1.0"


def build_outlook(
    cards: tuple[BriefCard, ...],
    result: AnalysisResult,
    prepared: MarketDataBundle,
    projections: dict[str, Projection],
    *,
    issued_at: datetime | None = None,
) -> BriefOutlook:
    """Freeze the next observation window and per-card conditions."""
    issued_at = issued_at or result.as_of
    coordinate_id = result.price_coordinate_id
    version = "1.1" if minutes(result.timeframe) is not None else "1.0"
    try:
        periods, horizon, unit, last_slot = _schedule(
            prepared, result.market_asof, result.timeframe, issued_at
        )
    except Exception as exc:  # calendar coverage is optional evidence, not a hard failure
        horizon, unit, version = _fallback_shape(result.timeframe)
        return BriefOutlook(
            version=version,
            issued_at=issued_at,
            price_coordinate_id=coordinate_id,
            horizon=horizon,
            horizon_unit=unit,
            periods=(),
            status="UNAVAILABLE",
            reason=f"CALENDAR_UNAVAILABLE: {exc}",
        )
    if len(periods) < horizon:
        return BriefOutlook(
            version=version,
            issued_at=issued_at,
            price_coordinate_id=coordinate_id,
            horizon=horizon,
            horizon_unit=unit,
            periods=periods,
            status="UNAVAILABLE",
            reason="INSUFFICIENT_CALENDAR: 没有足够的后续完整交易期",
        )
    if result.status not in {"OK", "UNCLEAR"}:
        return BriefOutlook(
            version=version,
            issued_at=issued_at,
            price_coordinate_id=coordinate_id,
            horizon=horizon,
            horizon_unit=unit,
            periods=periods,
            status="UNAVAILABLE",
            reason=f"RESULT_{result.status}: 当前分析状态不允许发行短期事件",
        )
    if not cards:
        return BriefOutlook(
            version=version,
            issued_at=issued_at,
            price_coordinate_id=coordinate_id,
            horizon=horizon,
            horizon_unit=unit,
            periods=periods,
            status="UNAVAILABLE",
            reason="OUTLOOK_UNAVAILABLE: 没有可发行卡片",
        )
    cases = tuple(
        _case(
            card,
            _SLOTS[index] if index < len(_SLOTS) else "ALTERNATE_2",
            projections.get(card.scenario_id),
            result.latest_price,
            unit,
            result.timeframe,
            typed_audit=result.engine_version.endswith("/classical_v1"),
            event_horizon=last_slot,
        )
        for index, card in enumerate(cards[:3])
    )
    return BriefOutlook(
        version=version,
        issued_at=issued_at,
        price_coordinate_id=coordinate_id,
        horizon=horizon,
        horizon_unit=unit,
        periods=periods,
        status="AVAILABLE",
        cases=cases,
    )
