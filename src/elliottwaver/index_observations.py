"""Issue and revisit conditional wave readings separately from executable plans."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from elliottwaver.config import DEFAULT_DELAYED_ACCESS_BUFFER_MINUTES
from elliottwaver.data.calendar import Session
from elliottwaver.data.periods import bar_available, coherent_bar_prices, daily_window
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.evaluation.outcomes import outlook_window
from elliottwaver.index_guidance import index_observation_periods
from elliottwaver.schemas.brief import (
    Brief,
    DecisionCount,
    DecisionEvent,
    HypothesisWatch,
    IndexDecision,
    ObservationReference,
    WatchTerms,
    WatchTouch,
)
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.util import digest

if TYPE_CHECKING:
    from elliottwaver.config import IndexGuidanceConfig
    from elliottwaver.schemas.index_plan import IndexCompetition


def consequence(ref: ObservationReference) -> str:
    if ref.advances_stage:
        return "推进"
    return {"CONFIRMATION": "观察", "STAGE_EXIT": "重数", "INVALIDATION": "失效"}[
        ref.condition.kind
    ]


def _events(counts: tuple[DecisionCount, ...], price: float) -> tuple[DecisionEvent, ...]:
    refs = {(c.scenario_id, i): r for c in counts for i, r in enumerate(c.references)}
    events = [
        DecisionEvent(
            owner=owner,
            reference_index=i,
            implications=tuple(key for key, other in refs.items() if ref.implies(other)),
        )
        for (owner, i), ref in refs.items()
    ]

    ranks = {count.scenario_id: count.rank for count in counts}

    def priority(event):
        ref = refs[event.owner, event.reference_index]
        effects = {consequence(refs[key]) for key in event.implications}
        return (
            "推进" not in effects,
            len(effects) == 1 and len({owner for owner, _ in event.implications}) == len(counts),
            abs(ref.condition.price - price),
            ranks[event.owner],
            event.reference_index,
        )

    return tuple(sorted(events, key=priority))


def issue_decision(
    brief: Brief,
    prepared: MarketDataBundle,
    policy: IndexGuidanceConfig,
    competition: IndexCompetition,
    counts: tuple[DecisionCount, ...],
    policy_hash: str,
    daily_buffer_minutes: int,
) -> IndexDecision:
    issued = brief.outlook.issued_at if brief.outlook else brief.evidence_as_of or brief.as_of
    periods, _ = index_observation_periods(prepared, issued, policy.swing_sessions)
    watches = []
    for count in counts:
        if not periods or not count.references:
            continue
        terms = WatchTerms(
            symbol=brief.symbol,
            mode=brief.mode,
            retrospective=brief.retrospective,
            feed=brief.feed,
            adjustment=brief.adjustment,
            policy_hash=policy_hash,
            origin_session=brief.market_asof,
            origin_snapshot=brief.source_snapshot_id,
            signal_raw_bar_id=prepared.raw_bars[-1].bar_id,
            issued_at=issued,
            count=count,
            short_sessions=policy.short_sessions,
            periods=periods,
            daily_buffer_minutes=daily_buffer_minutes,
        )
        watches.append(HypothesisWatch(watch_id=digest(terms), terms=terms))
    return IndexDecision(
        policy_hash=policy_hash,
        competition=competition,
        counts=counts,
        short_sessions=policy.short_sessions,
        swing_sessions=policy.swing_sessions,
        periods=periods,
        events=_events(counts, brief.latest_price),
        watches=tuple(watches),
    )


def observe_watch(
    watch: HypothesisWatch,
    brief: Brief,
    prepared: MarketDataBundle,
    visible_at: datetime | None,
    *,
    raw_ids: set[str] | None = None,
) -> HypothesisWatch:
    terms = watch.terms
    cutoff = brief.evidence_as_of or brief.as_of
    live = terms.mode == "LIVE"
    scope = (terms.symbol, terms.feed, terms.adjustment, terms.mode, terms.retrospective)
    if scope != (brief.symbol, brief.feed, brief.adjustment, brief.mode, brief.retrospective):
        return watch.model_copy(update={"state": "NOT_COMPARABLE", "short_state": "NOT_COMPARABLE"})
    if live and (
        visible_at is None or visible_at > cutoff or visible_at > terms.periods[0].start_at
    ):
        return watch.model_copy(update={"state": "NOT_COMPARABLE", "short_state": "NOT_COMPARABLE"})
    pairs = {b.session_date: (b, r) for b, r in zip(prepared.bars, prepared.raw_bars, strict=True)}
    source = pairs.get(terms.origin_session)
    if source is None or (
        terms.adjustment not in {"none", "synthetic_no_actions"}
        and any(
            ref.price_coordinate_id != brief.price_coordinate_id for ref in terms.count.references
        )
    ):
        return watch.model_copy(update={"state": "NOT_COMPARABLE", "short_state": "NOT_COMPARABLE"})
    if source[1].bar_id != terms.signal_raw_bar_id:
        return watch.model_copy(update={"state": "REVISED", "short_state": "REVISED"})
    if raw_ids is None:
        raw_ids = {raw.bar_id for raw in prepared.raw_bars}
    if any(
        r.extreme_raw_bar_id not in raw_ids or r.confirmation_raw_bar_id not in raw_ids
        for r in terms.count.references
    ):
        return watch.model_copy(update={"state": "NOT_COMPARABLE", "short_state": "NOT_COMPARABLE"})
    window = outlook_window(
        prepared,
        terms.origin_session,
        terms.periods,
        len(terms.periods),
        outcome_as_of=cutoff,
        audit_conditions=True,
        require_actual_receipt=live,
    )
    gap = False
    gap_reason = None
    buffer = terms.daily_buffer_minutes or DEFAULT_DELAYED_ACCESS_BUFFER_MINUTES
    declared_sessions = set(prepared.sessions)
    prefix_at = max(terms.issued_at, visible_at or terms.issued_at)
    through = None
    hits = []
    for i, (period, bar) in enumerate(zip(terms.periods, window.bars, strict=True)):
        session = Session(period.end_session, period.start_at, period.end_at)
        if daily_window(session, prepared, buffer)[2] > brief.as_of:
            break
        pair = pairs.get(period.end_session)
        if (
            bar is None
            or pair is None
            or not window.source_bar_ids[i]
            or not coherent_bar_prices(*pair, brief.adjustment)
        ):
            if gap_reason is None:
                missing_receipt = live and (
                    pair is not None
                    and bar_available(*pair, live=True) > cutoff
                    or brief.reading is not None
                    and brief.reading.market.expected_session == period.end_session
                    and "RECEIPT_NOT_AVAILABLE" in brief.reading.market.limitations
                )
                if missing_receipt:
                    gap_reason = "RECEIPT_NOT_AVAILABLE"
                elif pair is None or period.end_session not in declared_sessions:
                    gap_reason = "SESSION_MISSING"
                else:
                    gap_reason = "UNVERIFIED_BAR"
            gap = True
            continue
        prefix_at = max(prefix_at, bar.usable_at)
        for j, ref in enumerate(terms.count.references):
            if i in window.unverified_range_indices and ref.condition.side != "CLOSE":
                gap = True
                gap_reason = gap_reason or "UNVERIFIED_BAR"
            elif condition_hit(ref.condition, bar):
                hits.append(
                    WatchTouch(
                        reference_index=j,
                        session=period.end_session,
                        raw_bar_id=window.source_bar_ids[i],
                        observable_at=prefix_at,
                    )
                )
        if not gap:
            through = period.end_session
        if hits:
            break
    state = "WAITING"
    if gap:
        state = "INCOMPLETE"
    elif hits:
        # A close is ordered after the bar's range; two unlike wick events have no order.
        wick_effects = {
            consequence(terms.count.references[h.reference_index])
            for h in hits
            if terms.count.references[h.reference_index].condition.side != "CLOSE"
        }
        sides = {terms.count.references[h.reference_index].condition.side for h in hits}
        state = "AMBIGUOUS" if {"HIGH", "LOW"} <= sides and len(wick_effects) > 1 else "TOUCHED"
    elif through == terms.periods[-1].end_session:
        state = "EXPIRED"
    short_end = terms.periods[terms.short_sessions - 1].end_session
    if hits and hits[0].session <= short_end:
        short_state = state
    elif through is not None and through >= short_end:
        short_state = "EXPIRED"
    else:
        short_state = "INCOMPLETE" if gap else "WAITING"
    return watch.model_copy(
        update={
            "state": state,
            "short_state": short_state,
            "touches": tuple(hits),
            "checked_through": through,
            "checked_snapshot": brief.input_snapshot_id,
            "origin_readable_at": visible_at if live else None,
            "first_gap_reason": gap_reason,
        }
    )


def reconcile_watches(
    brief: Brief,
    previous: Brief | None,
    prepared: MarketDataBundle,
    visible_at: datetime | None,
    *,
    input_change: str,
    data_revision: str,
) -> IndexDecision | None:
    decision = brief.index_decision
    if not decision or not previous or not previous.index_decision:
        return decision
    if (brief.symbol, brief.mode, brief.retrospective) != (
        previous.symbol,
        previous.mode,
        previous.retrospective,
    ):
        return decision
    watches = []
    retained = set()
    incomplete_through = {}
    raw_ids = {r.bar_id for r in prepared.raw_bars} if previous.index_decision.watches else set()
    for old in previous.index_decision.watches:
        terms = old.terms
        if old.state not in {"WAITING", "INCOMPLETE"}:
            continue
        if data_revision == "REVISED":
            checked = old.model_copy(update={"state": "REVISED", "short_state": "REVISED"})
        elif data_revision == "NOT_COMPARABLE" or input_change in {"SCOPE", "NOT_COMPARABLE"}:
            checked = old.model_copy(
                update={"state": "NOT_COMPARABLE", "short_state": "NOT_COMPARABLE"}
            )
        elif input_change == "CONFIG_CHANGED" or decision.policy_hash != terms.policy_hash:
            checked = old.model_copy(
                update={"state": "POLICY_CHANGED", "short_state": "POLICY_CHANGED"}
            )
        else:
            receipt = old.origin_readable_at
            if (
                receipt is None
                and previous.source_snapshot_id == terms.origin_snapshot
                and previous.market_asof == terms.origin_session
            ):
                receipt = visible_at
            checked = observe_watch(old, brief, prepared, receipt, raw_ids=raw_ids)
        watches.append(checked)
        key = terms.count.continuity_key
        if checked.state == "INCOMPLETE":
            end = terms.periods[-1].end_at
            incomplete_through[key] = max(end, incomplete_through.get(key, end))
        elif checked.state in {"WAITING", "TOUCHED", "AMBIGUOUS"}:
            retained.add(key)
    known = {w.watch_id for w in watches}
    watches.extend(
        w
        for w in decision.watches
        if w.terms.count.continuity_key not in retained
        and w.watch_id not in known
        and (
            (end := incomplete_through.get(w.terms.count.continuity_key)) is None
            or w.terms.periods[0].start_at > end
        )
    )
    return decision.model_copy(update={"watches": tuple(watches)})
