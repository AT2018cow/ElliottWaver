"""Observe frozen daily index plans on completed 15-minute bars."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isclose
from statistics import median
from zoneinfo import ZoneInfo

from elliottwaver.config import IndexGuidanceConfig
from elliottwaver.data.calendar import load_calendar, session_date_at
from elliottwaver.data.periods import (
    available_pairs,
    background_bundle,
    bar_available,
    coherent_bar_prices,
    intraday_windows,
)
from elliottwaver.equity_intraday_plan import observe_equity_intraday, verify_equity_prefix
from elliottwaver.errors import DataError
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.index_guidance import WAIT_STATES, compatible_scoped_intraday_series
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.index_context import (
    IndexIntraday,
    IntradayInput,
    IntradayTrack,
    IntradayVariant,
    IntradayVolume,
)
from elliottwaver.schemas.index_plan import IndexPlan, PublishedEquityLifecycle
from elliottwaver.schemas.market import WICK_UNVERIFIED, MarketDataBundle
from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES, minutes
from elliottwaver.util import digest

METHODS = ("TOUCH", "CLOSE", "RETEST")


@dataclass(frozen=True)
class ParentIssuance:
    digest: str
    visible_at: datetime
    daily: MarketDataBundle
    plan_digest: str | None = None


def intraday_transition_id(
    plan: IndexPlan, method: str, status: str, raw_id: str | None, *, identity: str | None = None
) -> str:
    return digest(
        [
            plan.mode,
            plan.plan_id,
            plan.revision,
            identity or digest(plan),
            method,
            status,
            None
            if status == "TRIGGERED"
            and plan.intraday_policy
            and method == plan.intraday_policy.method
            else raw_id,
        ]
    )[:24]


def _input(
    bundle: MarketDataBundle, age: int | None = None, *, live: bool = False
) -> IntradayInput:
    raw, bar = bundle.raw_bars[-1], bundle.bars[-1]
    return IntradayInput(
        timeframe=bundle.timeframe,
        snapshot_id=bundle.snapshot_id,
        feed=bundle.provenance.feed,
        adjustment=bundle.provenance.adjustment,
        coordinate_id=bundle.provenance.price_coordinate_id,
        last_bar_id=raw.bar_id,
        last_bar_usable_at=bar_available(bar, raw, live),
        last_bar_end_at=bar.end_at,
        max_age_minutes=age,
    )


def relative_volume(
    bundle: MarketDataBundle, policy: IndexGuidanceConfig, *, observed_by: datetime | None = None
) -> IntradayVolume:
    if not bundle.provenance.volume_comparable:
        return IntradayVolume(status="VOLUME_NOT_COMPARABLE")
    cutoff = bundle.as_of
    pairs = available_pairs(bundle.bars, bundle.raw_bars, cutoff, observed_by=observed_by)
    if not pairs:
        return IntradayVolume(status="NO_VISIBLE_BAR")
    current = pairs[-1][1]
    if current.volume is None:
        return IntradayVolume(status="VOLUME_NOT_COMPARABLE")
    timezone = ZoneInfo(bundle.instrument.timezone)
    slot = current.start_at.astimezone(timezone).timetz().replace(tzinfo=None)
    elapsed = current.end_at - current.start_at
    prior_dates = set(
        tuple(day for day in bundle.sessions if day < current.session_date)[
            -policy.volume_history_sessions :
        ]
    )
    scope = {}
    if bundle.instrument.us_equity_calendar:
        duration = minutes(bundle.timeframe)
        if duration is None:
            return IntradayVolume(status="VOLUME_NOT_COMPARABLE")
        try:
            calendar = load_calendar(
                bundle.instrument,
                min(prior_dates, default=current.session_date),
                current.session_date,
            )
            session = calendar.session(current.session_date)
        except DataError:
            return IntradayVolume(status="CALENDAR_UNAVAILABLE")

        def phase_slots(session, name):
            phase = next((p for p in session.phases if p.phase == name), None)
            return tuple(
                slot
                for slot in intraday_windows(session, duration)
                if phase and phase.open_at <= slot[0] < phase.close_at
            )

        phase = next(
            (p for p in session.phases if p.open_at <= current.start_at < p.close_at), None
        )
        grid = phase_slots(session, phase.phase) if phase else ()
        item = (current.start_at, current.end_at)
        if item not in grid:
            return IntradayVolume(status="PRICE_BASIS_UNVERIFIED")
        ordinal = grid.index(item)
        matches = {
            seq[ordinal]
            for row in calendar.sessions
            if row.date in prior_dates
            if len(seq := phase_slots(row, phase.phase)) > ordinal
            and seq[ordinal][1] - seq[ordinal][0] == elapsed
        }
        volumes = [
            raw.volume
            for _, raw in pairs
            if (raw.start_at, raw.end_at) in matches and raw.volume is not None
        ]
        scope = {"phase": phase.phase, "phase_slot": ordinal + 1, "eligible_days": len(matches)}
    else:
        volumes = [
            raw.volume
            for _, raw in pairs
            if raw.volume is not None
            and raw.session_date in prior_dates
            and raw.end_at - raw.start_at == elapsed
            and raw.start_at.astimezone(timezone).timetz().replace(tzinfo=None) == slot
        ]
    if len(volumes) < policy.min_volume_sessions:
        return IntradayVolume(status="INSUFFICIENT_SAMPLE", sample_days=len(volumes), **scope)
    center = median(volumes)
    if center <= 0:
        return IntradayVolume(status="ZERO_BASELINE", sample_days=len(volumes), **scope)
    return IntradayVolume(
        status="AVAILABLE", sample_days=len(volumes), value=current.volume / center, **scope
    )


def verify_price_basis(
    plan: IndexPlan,
    origin: ParentIssuance,
    child: MarketDataBundle,
    *,
    observed_cutoff: datetime | None = None,
) -> tuple[str, tuple[date, ...], datetime | None]:
    daily = origin.daily
    underlying = daily.instrument
    formation = plan.independent_equity
    if (
        (origin.plan_digest is not None and origin.plan_digest != digest(plan))
        or daily.snapshot_id != plan.input_snapshot_id
        or daily.timeframe != (formation.formation_timeframe if formation else "1d")
        or underlying.canonical_symbol != plan.symbol
        or child.instrument.canonical_symbol != plan.symbol
        or underlying.currency != child.instrument.currency
        or underlying.market != child.instrument.market
        or underlying.instrument_id != child.instrument.instrument_id
        or underlying.us_equity_calendar != child.instrument.us_equity_calendar
        or underlying.us_native_index_calendar != plan.native_index_calendar
        or child.instrument.us_native_index_calendar != plan.native_index_calendar
        or daily.provenance.feed != plan.feed
        or daily.provenance.adjustment != plan.adjustment
        or child.provenance.adjustment != plan.adjustment
        or daily.raw_bars[-1].bar_id != plan.signal_bar_id
    ):
        return "PRICE_BASIS_UNVERIFIED", (), None
    if plan.equity is not None or plan.native_index_calendar:
        upper = observed_cutoff or child.as_of
        if plan.intraday_binding and (
            not compatible_scoped_intraday_series(plan, daily)
            or not compatible_scoped_intraday_series(plan, child)
            or daily.bars[-1].bar_id != plan.intraday_binding.signal_analysis_bar_id
        ):
            return "PRICE_BASIS_UNVERIFIED", (), None
        if plan.native_index_calendar and (
            not underlying.identity_verified
            or not child.instrument.identity_verified
            or child.provenance.feed != plan.feed
            or child.provenance.price_coordinate_id != plan.index_coordinate_id
            or daily.provenance.price_coordinate_id != plan.index_coordinate_id
        ):
            return "PRICE_BASIS_UNVERIFIED", (), None
        if formation:
            signal = daily.raw_bars[-1]
            witness = next(
                (
                    (bar, raw)
                    for bar, raw in available_pairs(child.bars, child.raw_bars, child.as_of)
                    if (raw.start_at, raw.end_at, raw.session_date)
                    == (signal.start_at, formation.signal_end_at, signal.session_date)
                ),
                None,
            )
            if witness is None or any(
                incoming.bar_id != frozen.bar_id or incoming.range_source != "OHLC"
                for incoming, frozen in zip(witness, (daily.bars[-1], signal), strict=True)
            ):
                return "PRICE_BASIS_UNVERIFIED", (), None
            proof_at = max(origin.visible_at, bar_available(*witness, plan.mode == "LIVE"))
            if proof_at > upper:
                return "PRICE_BASIS_UNVERIFIED", (), None
            return "SAME_FEED", (signal.session_date,), proof_at
        try:
            derived = background_bundle(child, "1d", as_of=child.as_of)
        except DataError:
            return "PRICE_BASIS_UNVERIFIED", (), None
        witness = next(
            (
                (bar, raw)
                for bar, raw in zip(derived.bars, derived.raw_bars, strict=True)
                if bar.session_date == plan.decision_session
            ),
            None,
        )
        if witness is None or any(
            (a.start_at, a.end_at, a.range_source) != (b.start_at, b.end_at, "OHLC")
            or b.range_source != "OHLC"
            or any(
                not isclose(getattr(a, field), getattr(b, field), rel_tol=1e-10, abs_tol=1e-8)
                for field in ("open", "high", "low", "close")
            )
            for a, b in zip(witness, (daily.bars[-1], daily.raw_bars[-1]), strict=True)
        ):
            return "PRICE_BASIS_UNVERIFIED", (), None
        proof_at = max(origin.visible_at, bar_available(*witness, plan.mode == "LIVE"))
        if proof_at > upper:
            return "PRICE_BASIS_UNVERIFIED", (), None
        return "SAME_FEED", (plan.decision_session,), proof_at
    if underlying.us_equity_calendar is not None:
        return "PRICE_BASIS_UNVERIFIED", (), None
    if child.provenance.feed == plan.feed:
        if (
            plan.adjustment in {"none", "synthetic_no_actions"}
            or child.provenance.price_coordinate_id == plan.index_coordinate_id
        ):
            return "SAME_FEED", (), origin.visible_at
        return "PRICE_BASIS_UNVERIFIED", (), None
    if plan.adjustment != "none":
        return "PRICE_BASIS_UNVERIFIED", (), None
    # Require two overlapping, completely observed sessions on both feeds.
    daily_bars = {
        raw.session_date: raw
        for bar, raw in available_pairs(daily.bars, daily.raw_bars, plan.decision_at)
        if bar.range_source == raw.range_source == "OHLC"
    }
    live = plan.mode == "LIVE"
    upper = observed_cutoff or child.as_of
    child_pairs = {
        raw.start_at: (raw, bar)
        for bar, raw in available_pairs(child.bars, child.raw_bars, child.as_of)
        if bar.range_source == raw.range_source == "OHLC" and bar_available(bar, raw, live) <= upper
    }
    child_bars = {start: raw for start, (raw, _) in child_pairs.items()}
    if not child_bars or not daily_bars:
        return "PRICE_BASIS_UNVERIFIED", (), None
    try:
        first = max(min(daily_bars), min(bar.session_date for bar in child_bars.values()))
        calendar = load_calendar(underlying, first, plan.decision_session)
    except (DataError, ValueError):
        return "PRICE_BASIS_UNVERIFIED", (), None
    tolerance = max(underlying.tick_size, child.instrument.tick_size) / 2
    verified = []
    proof_at = origin.visible_at
    for session in reversed(calendar.sessions):
        if session.date not in daily_bars or not first <= session.date <= plan.decision_session:
            continue
        slots = tuple(intraday_windows(session, 15))
        bars = [child_bars.get(opened) for opened, _ in slots]
        if not bars or any(
            bar is None or bar.end_at != closed
            for bar, (_, closed) in zip(bars, slots, strict=True)
        ):
            continue
        original = daily_bars[session.date]
        actual = (
            bars[0].open,
            max(bar.high for bar in bars),
            min(bar.low for bar in bars),
            bars[-1].close,
        )
        expected = (original.open, original.high, original.low, original.close)
        if any(abs(a - b) > tolerance for a, b in zip(actual, expected, strict=True)):
            return "PRICE_BASIS_UNVERIFIED", (), None
        verified.append(session.date)
        proof_at = max(proof_at, *(bar_available(*child_pairs[start], live) for start, _ in slots))
        if len(verified) == 2:
            return "CROSS_FEED_VERIFIED", tuple(sorted(verified)), proof_at
    return "PRICE_BASIS_UNVERIFIED", (), None


def _check_track(
    plan: IndexPlan,
    origin: ParentIssuance,
    child: MarketDataBundle,
    hourly: MarketDataBundle | None,
    ready: datetime,
    prior: PublishedEquityLifecycle | None = None,
) -> IntradayTrack:
    policy = plan.intraday_policy
    base = dict(
        horizon=plan.horizon,
        plan_id=plan.plan_id,
        revision=plan.revision,
        parent_brief_digest=origin.digest,
        parent_visible_at=origin.visible_at,
        deadline=plan.activation_deadline,
        threshold=plan.trigger.price,
        plan_digest=digest(plan),
        prior_lifecycle=prior,
    )
    if origin.plan_digest is not None and origin.plan_digest != base["plan_digest"]:
        return IntradayTrack(
            horizon=plan.horizon,
            status="PARENT_RECEIPT_UNAVAILABLE",
            plan_id=plan.plan_id,
            revision=plan.revision,
            plan_digest=base["plan_digest"],
            deadline=plan.activation_deadline,
            threshold=plan.trigger.price,
        )
    if policy is None:
        return IntradayTrack(status="POLICY_NOT_FROZEN", **base)
    base["selected_method"] = policy.method
    base["confirmation_timeframe"] = policy.confirmation_timeframe
    if child.timeframe != policy.confirmation_timeframe:
        return IntradayTrack(status="TRACKING_TIMEFRAME_MISMATCH", **base)
    duration = int(policy.confirmation_timeframe[:-1])
    stale = f"STALE_{policy.confirmation_timeframe.upper()}"
    missing = f"MISSING_{policy.confirmation_timeframe.upper()}_SLOT"
    background_pending = f"BACKGROUND_{policy.background_timeframe.upper()}_NOT_READY"
    basis, basis_days, proof_at = verify_price_basis(plan, origin, child, observed_cutoff=ready)
    if basis == "PRICE_BASIS_UNVERIFIED":
        return IntradayTrack(status=basis, **base)
    base.update(price_basis=basis, basis_sessions=basis_days, basis_observable_at=proof_at)
    issue = max(origin.visible_at, plan.issued_at)
    binding = plan.intraday_binding
    scan_from = max(issue, binding.intraday_start_at) if binding else issue
    live = plan.mode == "LIVE"
    if issue > ready:
        return IntradayTrack(status="PARENT_NOT_VISIBLE", **base)
    lifecycle = None
    if binding is not None:
        try:
            if prior is not None:
                verify_equity_prefix(
                    plan,
                    prior.lifecycle,
                    child,
                    hourly,
                    receipt_cutoff=ready,
                    parent_visible_at=origin.visible_at,
                    basis_visible_at=proof_at or issue,
                )
            lifecycle = observe_equity_intraday(
                plan,
                child,
                hourly,
                receipt_cutoff=ready,
                parent_visible_at=origin.visible_at,
                basis_visible_at=proof_at or issue,
            )
        except DataError as exc:
            return IntradayTrack(status=str(exc), **base)
        base["lifecycle"] = lifecycle
    first_day = (
        session_date_at(child.instrument, binding.intraday_start_at)
        if binding is not None
        else plan.periods[0].end_session
    )
    try:
        calendar = load_calendar(
            child.instrument,
            first_day,
            plan.periods[plan.activation_sessions - 1].end_session,
        )
    except DataError:
        return IntradayTrack(status="CALENDAR_UNAVAILABLE", **base)
    paired = {
        bar.start_at: (bar, raw)
        for bar, raw in available_pairs(child.bars, child.raw_bars, child.as_of)
        if bar_available(bar, raw, live) <= ready
    }
    hours = available_pairs(hourly.bars, hourly.raw_bars, hourly.as_of) if hourly else ()
    idle_quality = (
        "RECEIPT_NOT_VISIBLE"
        if child.bars[-1].start_at not in paired
        else stale
        if ready - child.bars[-1].end_at > timedelta(minutes=policy.max_age_minutes)
        else None
    )
    last = child.bars[-1]
    nominal_delay = max(timedelta(), last.usable_at - last.end_at)
    scheduled = {period.end_session for period in plan.periods[: plan.activation_sessions]}
    scheduled.add(first_day)
    empty = {
        (row.start_at, row.end_at): row
        for row in child.no_trade_intervals
        if (row.usable_at if live or row.halt_evidence_ids else row.available_at) <= ready
    }
    results = {}
    quality = idle_quality or (background_pending if not hours else None)
    prefix_at = max(issue, proof_at or issue)
    stopped = False
    breakout_at = None
    breakout_end = None
    for session in calendar.sessions:
        if session.date not in scheduled:
            continue
        for opened, closed in intraday_windows(session, duration):
            if (
                opened < scan_from
                or closed > plan.activation_deadline
                or closed + nominal_delay > ready
            ):
                continue
            item = paired.get(opened)
            if item is None or item[0].end_at != closed:
                if plan.equity is not None and (proof := empty.get((opened, closed))) is not None:
                    prefix_at = max(
                        prefix_at,
                        proof.usable_at if live or proof.halt_evidence_ids else proof.available_at,
                    )
                    if prefix_at <= plan.activation_deadline:
                        continue
                quality = missing
                stopped = True
                break
            bar, raw = item
            if not coherent_bar_prices(bar, raw, plan.adjustment):
                if lifecycle is not None:
                    quality = "PRICE_BASIS_UNVERIFIED"
                    stopped = True
                    break
                return IntradayTrack(
                    status="PRICE_BASIS_UNVERIFIED",
                    **{
                        key: value
                        for key, value in base.items()
                        if key not in {"price_basis", "basis_sessions", "basis_observable_at"}
                    },
                )
            if bar.range_source != "OHLC" or raw.range_source != "OHLC":
                quality = WICK_UNVERIFIED
                stopped = True
                break
            prefix_at = max(prefix_at, bar_available(bar, raw, live))
            if prefix_at > plan.activation_deadline:
                stopped = True
                break
            threshold = plan.trigger.price
            touches = bar.high >= threshold
            closes = bar.close > threshold
            if plan.equity is not None or plan.native_index_calendar:
                touches = bar.high > threshold if plan.trigger.op == ">" else touches
                closes = bar.close >= threshold if plan.trigger.op == ">=" else closes
            retests = (
                breakout_at is not None
                and breakout_at <= prefix_at
                and breakout_end <= opened
                and abs(bar.low - threshold) <= policy.retest_tolerance_points
                and closes
            )
            stops = any(
                prefix_at >= c.active_from
                and (c.side != "CLOSE" or closed == session.close_at)
                and condition_hit(c, bar)
                for c in (*plan.invalidations, *plan.stage_exits)
            )
            if stops and not (touches or closes or retests):
                quality = "PARENT_INVALIDATED"
                stopped = True
                break
            with_background = any(
                (h.session_date == bar.session_date or binding is not None)
                and h.range_source == original.range_source == "OHLC"
                and bar_available(h, original, live) <= prefix_at
                and h.end_at <= bar.end_at
                and prefix_at - h.end_at <= timedelta(minutes=policy.background_max_age_minutes)
                for h, original in hours
            )
            if with_background or stops:
                for method, hit in zip(METHODS, (touches, closes, retests), strict=True):
                    if not hit or method in results:
                        continue
                    status = (
                        "AMBIGUOUS"
                        if stops
                        else "STALE_CROSSING"
                        if prefix_at - closed > timedelta(minutes=policy.max_age_minutes)
                        else "CHASE_LIMIT"
                        if plan.beyond_chase_limit(bar.close)
                        else "TRIGGERED"
                    )
                    results[method] = IntradayVariant(
                        method=method,
                        status=status,
                        raw_bar_id=raw.bar_id,
                        bar_end_at=bar.end_at,
                        observable_at=prefix_at,
                        price=threshold if method == "TOUCH" else bar.close,
                        transition_id=intraday_transition_id(
                            plan, method, status, raw.bar_id, identity=base["plan_digest"]
                        ),
                    )
            elif touches:
                quality = background_pending
            if closes and not stops and breakout_at is None:
                breakout_at, breakout_end = prefix_at, closed
            if stops:
                quality = "PARENT_INVALIDATED"
                stopped = True
                break
        if stopped:
            break
    states = tuple(
        results.get(method) or IntradayVariant(method=method, status="WAITING")
        for method in METHODS
    )
    match = results.get(policy.method)
    status = (
        "AMBIGUOUS"
        if match is not None and match.status == "AMBIGUOUS"
        else quality
        if quality in {"PARENT_INVALIDATED", missing, WICK_UNVERIFIED}
        else "PARENT_EXPIRED"
        if ready > plan.activation_deadline
        else idle_quality
        if idle_quality in {stale, "RECEIPT_NOT_VISIBLE"}
        else match.status
        if match
        else quality or "WAITING"
    )
    if lifecycle is not None:
        observation = lifecycle.observation
        if observation.state not in WAIT_STATES:
            status = observation.state
        elif observation.quality != "OK":
            status = observation.reason
        elif status not in {background_pending, stale, "RECEIPT_NOT_VISIBLE"}:
            status = "WAITING"
    return IntradayTrack(status=status, variants=states, **base)


def build_intraday_tracking(
    brief: Brief,
    prepared: MarketDataBundle,
    parent: Brief | None,
    issuances: Mapping[str, ParentIssuance],
    policy: IndexGuidanceConfig,
    *,
    hourly: MarketDataBundle | None = None,
    prior_lifecycles: Mapping[str, PublishedEquityLifecycle] | None = None,
) -> IndexIntraday:
    if hourly is None:
        try:
            hourly = background_bundle(
                prepared, BACKGROUND_TIMEFRAMES[prepared.timeframe], as_of=brief.as_of
            )
        except DataError:
            hourly = None
    live = brief.mode == "LIVE"
    ready = (
        (brief.evidence_as_of or brief.as_of)
        if live and prepared.instrument.scoped_us_calendar is not None
        else max(brief.as_of, brief.generated_at)
        if live
        else brief.as_of
    )
    evidence = {(prepared.timeframe, prepared.snapshot_id): _input(prepared, live=live)}
    if hourly is not None:
        evidence[(hourly.timeframe, hourly.snapshot_id)] = _input(hourly, live=live)
    latest = (
        {track.horizon: track for track in parent.index_guidance.tracks}
        if parent and parent.index_guidance
        else {}
    )
    tracks = []
    for horizon in ("SHORT", "SWING"):
        track = latest.get(horizon)
        plan = track.plan if track else None
        if plan is None:
            tracks.append(IntradayTrack(horizon=horizon, status="NO_DAILY_PLAN"))
            continue
        identity = digest(plan)
        origin = issuances.get(identity) or issuances.get(plan.plan_id)
        prior = (
            (prior_lifecycles or {}).get(identity, track.intraday_witness)
            if plan.intraday_binding
            else None
        )
        if prior is None and (
            track.observation.state not in WAIT_STATES or track.observation.quality != "OK"
        ):
            status = "PARENT_INACTIVE"
        elif origin is None or (origin.plan_digest is not None and origin.plan_digest != identity):
            status = "PARENT_RECEIPT_UNAVAILABLE"
        else:
            evidence[(origin.daily.timeframe, origin.daily.snapshot_id)] = _input(
                origin.daily, live=live
            )
            tracks.append(_check_track(plan, origin, prepared, hourly, ready, prior))
            continue
        tracks.append(
            IntradayTrack(
                horizon=horizon,
                status=status,
                plan_id=plan.plan_id,
                revision=plan.revision,
                plan_digest=identity,
                deadline=plan.activation_deadline,
                threshold=plan.trigger.price,
                prior_lifecycle=prior,
            )
        )
    parent_bias = brief.cross_timeframe.background_bias if brief.cross_timeframe else None
    applicable = next((track.selected_method for track in tracks if track.selected_method), None)
    return IndexIntraday(
        selected_method=applicable or policy.intraday_trigger,
        policy_hash=digest(
            [
                "index-15m-v2-exact-plan",
                [track.plan.intraday_policy if track.plan else None for track in latest.values()],
                policy.volume_history_sessions,
                policy.min_volume_sessions,
            ]
        ),
        inputs=tuple(evidence.values()),
        background_bias=parent_bias or "UNKNOWN",
        volume=relative_volume(
            prepared,
            policy,
            observed_by=ready if live and prepared.instrument.scoped_us_calendar else None,
        ),
        tracks=tuple(tracks),
    )
