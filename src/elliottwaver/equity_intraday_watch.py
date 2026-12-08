"""Issue observation-only conditions from an intraday count without a daily parent."""

from dataclasses import replace
from datetime import timedelta
from math import isfinite

from elliottwaver.brief import BriefRun
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar, session_date_at, snapshot_buffer_minutes
from elliottwaver.data.periods import coherent_bar_prices
from elliottwaver.engine.indicators import calculate
from elliottwaver.errors import DataError
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.evaluation.session_grid import SessionEvidence, SessionSlot, calendar_slots
from elliottwaver.index_guidance import TERMINAL_STATES, confirmation_evidence
from elliottwaver.schemas.equity_watch import (
    EquityIntradayWatch,
    EquityWatchTerms,
    IndependentPlanRead,
)
from elliottwaver.schemas.index_plan import (
    EquityPlanBinding,
    IndependentEquityPlanTerms,
    IndexPlan,
    IntradayPlanPolicy,
)
from elliottwaver.schemas.outlook import OutlookPeriod
from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES
from elliottwaver.util import digest


def build_equity_intraday_watch(run: BriefRun, settings: Settings) -> EquityIntradayWatch | None:
    brief, prepared = run.brief, run.prepared
    if not brief.us_equity_calendar or not brief.timeframe.endswith("m"):
        return None
    context = brief.index_context.intraday if brief.index_context else None
    info = {
        "daily_parent_present": bool(context and any(track.plan_id for track in context.tracks)),
        "background_status": brief.background_state,
    }
    if not brief.cards or brief.status not in {"OK", "UNCLEAR", "SEARCH_LIMITED"}:
        return EquityIntradayWatch(state="UNAVAILABLE", reason="NO_USABLE_INTRADAY_COUNT", **info)
    picked = brief.cards[0]
    scenario = next(
        (row for row in run.result.scenarios if row.scenario_id == picked.scenario_id), None
    )
    known = brief.evidence_as_of or brief.as_of
    proof = (
        confirmation_evidence(
            scenario,
            prepared,
            calculate(prepared.bars).atr,
            evidence_as_of=known if brief.mode == "LIVE" else None,
        )
        if scenario
        else None
    )
    if proof is None:
        return EquityIntradayWatch(state="UNAVAILABLE", reason="NO_VERIFIED_INTRADAY_PIVOT", **info)
    issued = max(known, brief.outlook.issued_at) if brief.outlook else known
    delay = snapshot_buffer_minutes(prepared, settings.data.delayed_access_buffer_minutes)
    day = session_date_at(prepared.instrument, issued)
    last = day + timedelta(days=14)
    try:
        calendar = load_calendar(prepared.instrument, day, last, clip_to_coverage=True)
    except DataError:
        return EquityIntradayWatch(state="UNAVAILABLE", reason="INTRADAY_WINDOW_UNVERIFIED", **info)
    periods = []
    for slot in calendar_slots(calendar, day, last, brief.timeframe, delay):
        if not slot.verified:
            break
        if slot.start < issued:
            continue
        periods.append(
            OutlookPeriod(
                start_at=slot.start, end_at=slot.end, end_session=slot.day, sessions=slot.sessions
            )
        )
        if len(periods) == 5:
            break
    if len(periods) < 5:
        return EquityIntradayWatch(state="UNAVAILABLE", reason="INTRADAY_WINDOW_UNVERIFIED", **info)
    conditions = tuple(
        c
        for c in picked.conditions
        if c.active_from <= known and c.coordinate_id == brief.price_coordinate_id
    )
    watch_id = digest(
        [
            "equity-intraday-watch-v1",
            brief.mode,
            prepared.instrument.instrument_id,
            brief.us_equity_calendar,
            brief.config_hash,
            brief.feed,
            brief.adjustment,
            brief.timeframe,
            picked.structure_key,
            picked.next_leg_bias,
            proof.confirmation_bar_id,
            prepared.raw_bars[-1].bar_id,
            conditions,
            picked.target_zones,
            periods,
        ]
    )[:24]
    return EquityIntradayWatch(
        state="OBSERVATION",
        reason="OBSERVATION_ONLY",
        **info,
        terms=EquityWatchTerms(
            watch_id=watch_id,
            instrument_id=prepared.instrument.instrument_id,
            source_snapshot_id=brief.source_snapshot_id,
            input_snapshot_id=brief.input_snapshot_id,
            source_raw_bar_id=prepared.raw_bars[-1].bar_id,
            scope=brief.us_equity_calendar,
            feed=brief.feed,
            adjustment=brief.adjustment,
            price_coordinate_id=brief.price_coordinate_id,
            structure_key=picked.structure_key,
            scenario_id=picked.scenario_id,
            direction=picked.next_leg_bias,
            issued_at=issued,
            timeframe=brief.timeframe,
            background_timeframe=BACKGROUND_TIMEFRAMES[brief.timeframe],
            nominal_delay_minutes=delay,
            periods=tuple(periods),
            confirmation=proof,
            conditions=conditions,
            targets=picked.target_zones,
        ),
    )


def attach_equity_intraday_watch(
    run: BriefRun,
    settings: Settings,
    prior: tuple[IndependentPlanRead, ...] = (),
) -> BriefRun:
    watch = build_equity_intraday_watch(run, settings)
    if watch is None:
        return run
    watch = issue_independent_plans(watch, run, settings)
    active = {
        read.horizon
        for read in prior
        if read.status not in TERMINAL_STATES and read.last_possible_deadline >= run.brief.as_of
    }
    if watch.plans and any(plan.horizon in active for plan in watch.plans):
        watch = watch.model_copy(
            update={
                "plans": tuple(plan for plan in watch.plans if plan.horizon not in active),
                "formal_reason": "PREVIOUS_FORMAL_TERMS_PRESERVED",
            }
        )
    brief = run.brief.model_copy(
        update={"equity_intraday_watch": watch, "equity_independent_tracks": prior}
    )
    identity = digest(brief.model_dump(mode="json", exclude={"brief_digest", "generated_at"}))
    return replace(run, brief=brief.model_copy(update={"brief_digest": identity}))


def issue_independent_plans(
    watch: EquityIntradayWatch, run: BriefRun, settings: Settings
) -> EquityIntradayWatch:
    policy = settings.index_guidance
    mode = policy.equity_independent_policy
    if not policy.enabled or mode == "OBSERVATION_ONLY":
        return watch

    def pending(reason):
        return watch.model_copy(update={"formal_policy": mode, "formal_reason": reason})

    terms, brief, source = watch.terms, run.brief, run.prepared
    if brief.retrospective:
        return pending("RETROSPECTIVE_MODEL_RUN")
    if terms is None:
        return pending("NO_INDEPENDENT_OBSERVATION")
    if brief.timeframe != policy.intraday_trigger_timeframe:
        return pending("TRACKING_TIMEFRAME_MISMATCH")
    direction = terms.direction
    if direction == "UNKNOWN" or (direction == "DOWN" and mode != "INDEPENDENT_BIDIRECTIONAL"):
        return pending("DIRECTION_NOT_ENABLED")
    card = next((c for c in brief.cards if c.scenario_id == terms.scenario_id), None)
    if (
        brief.status != "OK"
        or card is None
        or card.structure is None
        or card.structure.status != "VERIFIED"
    ):
        return pending("UNVERIFIED_INTRADAY_STRUCTURE")
    inst, provenance = source.instrument, source.provenance
    generation = provenance.provider_adjustment_generation
    adjusted, raw = source.bars[-1], source.raw_bars[-1]
    if (
        not inst.identity_verified
        or not inst.instrument_id.startswith("alpaca:")
        or not generation
        or (terms.feed, terms.adjustment) != ("sip", "provider_all")
        or not coherent_bar_prices(adjusted, raw, terms.adjustment)
    ):
        return pending("PRICE_BASIS_UNVERIFIED")
    down = direction == "DOWN"
    advance = {"<", "<="} if down else {">", ">="}
    against = {">", ">="} if down else {"<", "<="}
    sign = -1 if down else 1
    trigger = next(
        (
            c
            for c in terms.conditions
            if c.kind == "CONFIRMATION"
            and c.op in advance
            and sign * (c.price - adjusted.close) >= 0
        ),
        None,
    )
    if trigger is None:
        return pending("ADVANCE_BOUNDARY_MISSING")
    invalidations = tuple(
        c
        for c in terms.conditions
        if c.kind == "INVALIDATION" and c.op in against and sign * (adjusted.close - c.price) > 0
    )
    if not invalidations:
        return pending("INVALIDATION_BOUNDARY_MISSING")
    atr = brief.decision_atr
    if atr is None or not isfinite(atr) or atr <= 0:
        return pending("VOLATILITY_UNAVAILABLE")
    targets = sorted(
        (
            t
            for t in terms.targets
            if sign * ((t.high if down else t.low) - trigger.price) >= inst.tick_size
        ),
        key=lambda t: sign * (t.high if down else t.low),
    )
    if not targets:
        return pending("TARGET_UNAVAILABLE")
    nearest = targets[0].high if down else targets[0].low
    chase = trigger.price + sign * min(
        policy.max_chase_atr * atr, max(0, sign * (nearest - trigger.price) - inst.tick_size)
    )
    first = terms.periods[0]
    days = policy.activation_sessions + max(policy.short_sessions, policy.swing_sessions) - 1
    try:
        calendar = load_calendar(
            inst,
            first.end_session,
            first.end_session + timedelta(days=days * 2 + 14),
            clip_to_coverage=True,
        )
    except DataError:
        return pending("INTRADAY_WINDOW_UNVERIFIED")
    periods = tuple(
        OutlookPeriod(
            start_at=session.open_at,
            end_at=session.close_at,
            end_session=session.date,
            sessions=(session.date,),
        )
        for session in calendar.sessions
        if session.date >= first.end_session
    )[:days]
    if len(periods) < days or periods[0].end_session != first.end_session:
        return pending("INTRADAY_WINDOW_UNVERIFIED")
    tracking = IntradayPlanPolicy(
        method=policy.intraday_trigger,
        retest_tolerance_points=policy.retest_tolerance_points,
        max_age_minutes=policy.intraday_max_age_minutes,
        background_max_age_minutes=policy.background_max_age_minutes,
        confirmation_timeframe=terms.timeframe,
        required_background_timeframe=terms.background_timeframe,
    )
    policy_hash = digest(
        [
            "equity-independent-plan-v1",
            mode,
            tracking,
            policy.policy_hash_for(terms.nominal_delay_minutes),
        ]
    )
    binding = EquityPlanBinding(
        asset_id=inst.instrument_id,
        session_profile=brief.us_equity_calendar,
        price_generation=generation,
        signal_analysis_bar_id=adjusted.bar_id,
        close_rule="INTRADAY_CLOSES",
        intraday_start_at=first.start_at,
    )
    formation = IndependentEquityPlanTerms(
        watch_id=terms.watch_id, formation_timeframe=terms.timeframe, signal_end_at=raw.end_at
    )
    deadline = periods[policy.activation_sessions - 1].end_at
    nominal = deadline + timedelta(minutes=terms.nominal_delay_minutes)
    plans = tuple(
        IndexPlan(
            plan_id=digest(
                [
                    formation,
                    binding,
                    policy_hash,
                    horizon,
                    direction,
                    trigger,
                    invalidations,
                    targets,
                    chase,
                ]
            )[:24],
            revision=1,
            symbol=brief.symbol,
            mode=brief.mode,
            horizon=horizon,
            holding_sessions=holding,
            structure_key=terms.structure_key,
            scenario_id=terms.scenario_id,
            policy_hash=policy_hash,
            engine_version=brief.engine_version,
            analysis_config_hash=brief.config_hash,
            decision_at=brief.as_of,
            issued_at=terms.issued_at,
            decision_session=raw.session_date,
            source_snapshot_id=brief.source_snapshot_id,
            input_snapshot_id=brief.input_snapshot_id,
            signal_bar_id=raw.bar_id,
            feed=terms.feed,
            adjustment=terms.adjustment,
            index_coordinate_id=terms.price_coordinate_id,
            calendar_version=calendar.version,
            periods=periods[: policy.activation_sessions + holding - 1],
            activation_sessions=policy.activation_sessions,
            activation_deadline=deadline,
            activation_nominal_available_at=nominal,
            activation_receipt_deadline=nominal
            + timedelta(minutes=policy.daily_receipt_grace_minutes),
            trigger=trigger.model_copy(update={"side": "CLOSE", "active_from": terms.issued_at}),
            invalidations=invalidations,
            stage_exits=tuple(c for c in terms.conditions if c.kind == "STAGE_EXIT"),
            targets=tuple(targets),
            reference_price=adjusted.close,
            atr=atr,
            max_chase_atr=policy.max_chase_atr,
            near_atr=policy.near_atr,
            max_entry_index_price=None if down else chase,
            min_entry_index_price=chase if down else None,
            direction=direction,
            confirmation=terms.confirmation,
            intraday_policy=tracking,
            equity=binding,
            independent_equity=formation,
        )
        for horizon, holding in (("SHORT", policy.short_sessions), ("SWING", policy.swing_sessions))
    )
    return EquityIntradayWatch.model_validate(
        watch.model_dump()
        | {"plans": plans, "formal_policy": mode, "formal_reason": "FORMAL_PRICE_PATH_ONLY"}
    )


def evaluate_watch_window(terms, origin, source, *, received_by=None):
    """Read the five frozen slots. A recorded hit after a gap does not establish first touch."""
    if (
        (
            source.instrument.instrument_id,
            source.instrument.us_equity_calendar,
            source.provenance.feed,
            source.provenance.adjustment,
            source.timeframe,
        )
        != (terms.instrument_id, terms.scope, terms.feed, terms.adjustment, terms.timeframe)
        or origin.snapshot_id != terms.input_snapshot_id
        or origin.raw_bars[-1].bar_id != terms.source_raw_bar_id
        or (
            origin.provenance.provider_adjustment_generation is not None
            and origin.provenance.provider_adjustment_generation
            != source.provenance.provider_adjustment_generation
        )
    ):
        raise DataError("EQUITY_WATCH_SOURCE_MISMATCH")
    evidence = SessionEvidence(source)
    raw_signal = origin.raw_bars[-1]
    seed = evidence.pairs.get((raw_signal.session_date, raw_signal.start_at, raw_signal.end_at))
    if not seed or (seed[0].bar_id, seed[1].bar_id) != (origin.bars[-1].bar_id, raw_signal.bar_id):
        raise DataError("EQUITY_WATCH_SIGNAL_UNVERIFIED")
    window = []
    hits = []
    seen = set()
    gaps = set()
    conditions = {digest(condition): condition for condition in terms.conditions}
    pending = False
    prefix_at = terms.issued_at
    for period in terms.periods:
        nominal = period.end_at + timedelta(minutes=terms.nominal_delay_minutes)
        observed = evidence.observe(
            SessionSlot(
                period.end_session, period.start_at, period.end_at, nominal, period.sessions
            ),
            market_by=source.as_of,
            received_by=received_by,
        )
        window.append(
            {
                "start_at": period.start_at,
                "end_at": period.end_at,
                "status": observed.status,
                "raw_bar_id": observed.raw.bar_id if observed.raw else None,
                "available_at": observed.available,
            }
        )
        if observed.status == "SLOT_NOT_DUE":
            pending = True
            continue
        if observed.available is not None:
            prefix_at = max(prefix_at, observed.available)
        if observed.empty:
            gaps.update(key for key, cond in conditions.items() if cond.side == "CLOSE")
            continue
        if observed.raw is None or not coherent_bar_prices(
            observed.analysis, observed.raw, terms.adjustment, allow_close_only=True
        ):
            gaps.update(conditions)
            continue
        paired_range = observed.raw.range_source == observed.analysis.range_source == "OHLC"
        for key, cond in conditions.items():
            if cond.side != "CLOSE" and not paired_range:
                gaps.add(key)
                continue
            if key not in seen and condition_hit(cond, observed.analysis):
                seen.add(key)
                hits.append(
                    {
                        "kind": cond.kind,
                        "condition": cond,
                        "price": getattr(observed.analysis, cond.side.lower()),
                        "raw_bar_id": observed.raw.bar_id,
                        "available_at": prefix_at,
                        "after_gap": key in gaps,
                    }
                )
    proven_kinds = {
        hit["kind"]
        for hit in hits
        if hit["raw_bar_id"] == hits[0]["raw_bar_id"] and not hit["after_gap"]
    }
    status = (
        "NO_OBSERVABLE_CONDITION"
        if not terms.conditions
        else "TOUCH_AFTER_GAP"
        if hits and not proven_kinds
        else "AMBIGUOUS"
        if len(proven_kinds) > 1
        else "TOUCHED"
        if hits
        else "INCOMPLETE"
        if gaps
        else "WAITING"
        if pending
        else "EXPIRED"
    )
    return {
        "watch_id": terms.watch_id,
        "source_snapshot_id": source.snapshot_id,
        "status": status,
        "slots": window,
        "hits": hits,
    }
