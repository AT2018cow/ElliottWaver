"""Causal lifecycle using the cadence frozen on scoped stock, ETF and spot-index plans."""

from datetime import datetime, timedelta

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import (
    available_pairs,
    bar_available,
    coherent_bar_prices,
    intraday_windows,
)
from elliottwaver.errors import DataError
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.index_guidance import (
    TERMINAL_STATES,
    WAIT_STATES,
    _transition,
    _wait_state,
    compatible_scoped_intraday_series,
    target_distance,
)
from elliottwaver.schemas.index_plan import EquityIntradayLifecycle, IndexPlan, PlanObservation
from elliottwaver.schemas.market import WICK_UNVERIFIED, Bar, MarketDataBundle
from elliottwaver.schemas.wave import LevelCondition
from elliottwaver.util import digest


def _hit(condition: LevelCondition, wick: Bar | None, close: Bar | None, at: datetime) -> bool:
    price = close if condition.side == "CLOSE" else wick
    return price is not None and condition.active_from <= at and condition_hit(condition, price)


def observe_equity_intraday(
    plan: IndexPlan,
    child: MarketDataBundle,
    hourly: MarketDataBundle | None,
    *,
    receipt_cutoff: datetime,
    parent_visible_at: datetime,
    basis_visible_at: datetime,
    stop_before: datetime | None = None,
    through_bar_end_at: datetime | None = None,
) -> EquityIntradayLifecycle:
    """Read the complete eligible prefix in market order, without manufacturing an entry or fill."""
    policy, binding = plan.intraday_policy, plan.intraday_binding
    if binding is None or policy is None or child.timeframe != plan.confirmation_timeframe:
        raise DataError("EQUITY_PLAN_INTRADAY_UNSUPPORTED")
    if not compatible_scoped_intraday_series(plan, child) or (
        hourly is not None
        and (
            hourly.timeframe != plan.intraday_background_timeframe
            or not compatible_scoped_intraday_series(plan, hourly)
        )
    ):
        raise DataError("EQUITY_PLAN_SOURCE_MISMATCH")
    if parent_visible_at > receipt_cutoff or basis_visible_at > receipt_cutoff:
        raise DataError("EQUITY_PLAN_EVIDENCE_NOT_VISIBLE")
    live = plan.mode == "LIVE"
    down = plan.direction == "DOWN"
    independent = plan.independent_equity is not None
    entry_deadline = plan.daily_activation_cutoff if independent else plan.activation_deadline
    scan_from = max(plan.issued_at, parent_visible_at, binding.intraday_start_at)
    periods = plan.intraday_periods
    delay = plan.activation_nominal_available_at - plan.activation_deadline
    calendar = load_calendar(child.instrument, periods[0].end_session, periods[-1].end_session)
    session_by_date = {s.date: s for s in calendar.sessions}
    pairs = {
        (bar.start_at, bar.end_at): (bar, raw)
        for bar, raw in available_pairs(child.bars, child.raw_bars, child.as_of)
    }
    empty = {(row.start_at, row.end_at): row for row in child.no_trade_intervals}
    hourly_bars = (
        available_pairs(hourly.bars, hourly.raw_bars, min(hourly.as_of, child.as_of))
        if hourly is not None
        else ()
    )
    max_trigger_age = timedelta(minutes=policy.max_age_minutes)
    max_background_age = timedelta(minutes=policy.background_max_age_minutes)
    full_entry_days = {period.end_session for period in plan.periods[: plan.activation_sessions]}
    last_entry_day = plan.periods[plan.activation_sessions - 1].end_session
    prefix_at = max(scan_from, basis_visible_at)
    opening_state = _wait_state(plan, plan.reference_price)
    observation = PlanObservation(state=opening_state)
    prefix = []
    transitions = []
    through = None
    breakout_end = None
    pending = None
    background_wait = False

    for period_index, period in enumerate(periods):
        session = session_by_date.get(period.end_session)
        if period.start_at >= child.as_of:
            break
        if session is None or (session.open_at, session.close_at) != (
            period.start_at,
            period.end_at,
        ):
            pending = "CALENDAR_NOT_COVERED"
            break
        if observation.state in WAIT_STATES and period.end_session > last_entry_day:
            break
        last_price: tuple[Bar, Bar] | None = None
        for opened, closed in intraday_windows(session, int(plan.confirmation_timeframe[:-1])):
            if opened < scan_from:
                continue
            if through_bar_end_at is not None and closed > through_bar_end_at:
                break
            nominal = closed + delay
            if nominal > child.as_of or nominal > receipt_cutoff:
                break
            key = (opened, closed)
            pair = pairs.get(key)
            if pair is not None:
                ready = bar_available(*pair, live)
                raw_id = pair[1].bar_id
                witness = (pair[0].bar_id, raw_id)
            elif (proof := empty.get(key)) is not None:
                ready = proof.usable_at if live or proof.halt_evidence_ids else proof.available_at
                raw_id = None
                witness = ("NO_TRADE", proof.receipt_sha256)
            else:
                pending = f"MISSING_{plan.confirmation_timeframe.upper()}_SLOT"
                break
            ready = max(ready, nominal, prefix_at)
            # A published revision may supersede an unactivated plan. No later
            # receipt may resurrect it, including one for an older bar.
            if (
                stop_before is not None
                and observation.state in WAIT_STATES
                and ready >= stop_before
            ):
                break
            if ready > receipt_cutoff:
                pending = "RECEIPT_NOT_VISIBLE"
                break
            if pair and any(b.range_source != "OHLC" for b in pair):
                pending = WICK_UNVERIFIED
                break
            if pair and not coherent_bar_prices(*pair, plan.adjustment):
                pending = "PRICE_BASIS_UNVERIFIED"
                break
            prefix_at = ready
            prefix.append((opened, closed, witness))
            through = closed
            patch = {
                "through_session": session.date,
                "through_observed_at": ready,
                "through_bar_id": raw_id,
            }
            state, reason = observation.state, observation.reason
            if pair is not None:
                last_price = pair

            at_close = closed == session.close_at
            # An activation that was not yet observable at an interval's open
            # cannot use that interval's unsequenced extremes as exit evidence.
            price_is_eligible = (
                observation.activation_at is None or opened >= observation.activation_at
            )
            price = pair[0] if pair and price_is_eligible else None
            close_bar = (
                last_price[0]
                if at_close
                and last_price is not None
                and (
                    observation.activation_at is None
                    or last_price[0].end_at >= observation.activation_at
                )
                else None
            )
            if (
                independent
                and pair is not None
                and (
                    observation.activation_at is None or pair[0].end_at >= observation.activation_at
                )
            ):
                close_bar = pair[0]

            hard = any(_hit(condition, price, close_bar, ready) for condition in plan.invalidations)
            stage = any(_hit(condition, price, close_bar, ready) for condition in plan.stage_exits)
            if state in WAIT_STATES and ready > plan.daily_activation_cutoff:
                hard = stage = False
            target = price is not None and (
                price.low <= plan.targets[0].high if down else price.high >= plan.targets[0].low
            )
            if state == "TRIGGERED":
                if target and (hard or stage):
                    state = "AMBIGUOUS"
                    reason = (
                        "SAME_BAR_TARGET_AND_EXIT" if hard else "SAME_BAR_TARGET_AND_STAGE_EXIT"
                    )
                elif hard or stage:
                    state, reason = (
                        ("INVALIDATED", "HARD_INVALIDATION")
                        if hard
                        else ("STAGE_EXIT", "STAGE_EXIT")
                    )
                elif target:
                    state, reason = "TARGET_REACHED", "INDEX_TARGET_REACHED"
            else:
                closes = price is not None and condition_hit(plan.trigger, price)
                touches = price is not None and condition_hit(
                    plan.trigger.model_copy(update={"side": "LOW" if down else "HIGH"}), price
                )
                retests = (
                    closes
                    and breakout_end is not None
                    and breakout_end <= opened
                    and abs((price.high if down else price.low) - plan.trigger.price)
                    <= policy.retest_tolerance_points
                )
                crossing = {"TOUCH": touches, "CLOSE": closes, "RETEST": retests}[policy.method]
                background_ready = (
                    any(
                        bar.end_at <= closed
                        and ready - bar.end_at <= max_background_age
                        and bar.range_source == raw.range_source == "OHLC"
                        and coherent_bar_prices(bar, raw, plan.adjustment)
                        and bar_available(bar, raw, live) <= ready
                        for bar, raw in reversed(hourly_bars)
                    )
                    if crossing
                    else False
                )
                intraday_hit = (
                    crossing
                    and plan.trigger.active_from <= ready <= entry_deadline
                    and ready - closed <= max_trigger_age
                    and background_ready
                )
                if crossing and ready <= entry_deadline and independent:
                    background_wait = not background_ready
                full_close_hit = (
                    not independent
                    and at_close
                    and session.date in full_entry_days
                    and ready <= plan.daily_activation_cutoff
                    and _hit(plan.trigger, price, close_bar, ready)
                )
                enters = intraday_hit or full_close_hit
                entry_at_touch = intraday_hit and policy.method == "TOUCH"
                if enters and (hard or stage):
                    state, reason = "AMBIGUOUS", "SAME_BAR_TRIGGER_AND_EXIT"
                elif hard or stage:
                    state, reason = (
                        ("INVALIDATED", "HARD_INVALIDATION")
                        if hard
                        else ("STAGE_EXIT", "STAGE_EXIT")
                    )
                elif enters:
                    candidate = pair or last_price
                    assert candidate is not None
                    trade, raw = candidate
                    raw_id = raw.bar_id
                    # A gap opening beyond the cap is not a threshold-price entry.
                    extreme = min if down else max
                    chase_price = (
                        extreme(trade.open, trade.close) if entry_at_touch else trade.close
                    )
                    if plan.beyond_chase_limit(chase_price):
                        state, reason = "CANCELLED", "INDEX_CHASE_LIMIT"
                    elif entry_at_touch and target:
                        state, reason = "AMBIGUOUS", "SAME_BAR_TRIGGER_AND_TARGET"
                    else:
                        entry_reference = (
                            extreme(plan.trigger.price, trade.open)
                            if entry_at_touch
                            else trade.close
                        )
                        due = periods[period_index + plan.holding_sessions - 1]
                        state = "TRIGGERED"
                        reason = (
                            f"INTRADAY_{policy.method}_TRIGGER"
                            if intraday_hit
                            else "FULL_SESSION_CLOSE_TRIGGER"
                        )
                        patch.update(
                            activation_session=session.date,
                            activation_at=ready,
                            activation_bar_id=raw_id,
                            activation_price=entry_reference,
                            due_session=due.end_session,
                            due_at=due.end_at,
                            activation_target_distance=target_distance(
                                plan.targets[0], entry_reference, plan.atr, plan.direction
                            ),
                        )
                if closes and ready <= entry_deadline and breakout_end is None:
                    breakout_end = closed

            if at_close and state in WAIT_STATES and session.date == last_entry_day:
                state, reason = "EXPIRED", "ACTIVATION_DEADLINE"
            elif (
                at_close
                and state == "TRIGGERED"
                and session.date == (observation.due_session or patch.get("due_session"))
            ):
                state, reason = "EXPIRED", "HOLDING_DEADLINE"
            if state in TERMINAL_STATES:
                patch["exit_session"] = session.date
            if state != observation.state:
                transitions.append(
                    _transition(
                        plan,
                        observation.state,
                        state,
                        reason,
                        period,
                        ready,
                        raw_id,
                        effective_at=closed,
                    )
                )
            observation = observation.model_copy(update={**patch, "state": state, "reason": reason})
            if state in TERMINAL_STATES:
                break
        if pending is not None or observation.state in TERMINAL_STATES:
            break

    if prefix:
        observation = observation.model_copy(update={"through_evidence": digest(prefix)})
    if not pending and background_wait and observation.state in WAIT_STATES:
        pending = f"BACKGROUND_{plan.intraday_background_timeframe.upper()}_NOT_READY"
    if pending:
        observation = observation.model_copy(update={"quality": "DATA_PENDING", "reason": pending})
    return EquityIntradayLifecycle(
        snapshot_id=child.snapshot_id,
        observation=observation,
        through_bar_end_at=through,
        transitions=tuple(transitions),
    )


def verify_equity_prefix(
    plan: IndexPlan,
    recorded: EquityIntradayLifecycle,
    source: MarketDataBundle,
    hourly: MarketDataBundle | None,
    *,
    receipt_cutoff: datetime,
    parent_visible_at: datetime,
    basis_visible_at: datetime,
) -> None:
    if (prior_at := recorded.observation.through_observed_at) is None:
        return
    if (
        receipt_cutoff < prior_at
        or recorded.through_bar_end_at is None
        or source.as_of < recorded.through_bar_end_at
        or basis_visible_at > prior_at
    ):
        raise DataError("EQUITY_PLAN_INTRADAY_OBSERVATION_UNCOVERED")
    checked = observe_equity_intraday(
        plan,
        source,
        hourly,
        receipt_cutoff=prior_at,
        parent_visible_at=parent_visible_at,
        basis_visible_at=basis_visible_at,
        through_bar_end_at=recorded.through_bar_end_at,
    )
    if (
        checked.observation.through_evidence != recorded.observation.through_evidence
        or checked.observation.state != recorded.observation.state
        or checked.transitions != recorded.transitions
    ):
        raise DataError("EQUITY_PLAN_INTRADAY_PREFIX_REVISED")
