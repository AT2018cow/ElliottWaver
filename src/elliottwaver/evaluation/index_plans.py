"""Index-only settlement and descriptive competing-event statistics."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from elliottwaver.data.periods import background_bundle
from elliottwaver.equity_intraday_plan import observe_equity_intraday, verify_equity_prefix
from elliottwaver.errors import DataError
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.index_guidance import (
    TERMINAL_STATES,
    compatible_plan_input,
    observe_plan,
    plan_bar_pairs,
    plan_prefix_evidence,
    transition_plan_digest,
)
from elliottwaver.index_intraday import ParentIssuance, verify_price_basis
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.index_context import IntradayTrack
from elliottwaver.schemas.index_plan import IndexPlan, IndexTrack, PlanTransition
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.util import digest

Event = Literal["TARGET", "INVALIDATION", "OTHER", "UNKNOWN", "TARGET_OR_STAGE_EXIT", "CENSORED"]
HORIZONS = (2, 5, 10, 20, 30)


@dataclass(frozen=True)
class TimedOutcome:
    sessions: int
    event: Event


def settle_equity_intraday_track(
    plan: IndexPlan,
    track: IntradayTrack,
    origin: ParentIssuance,
    source: MarketDataBundle,
    *,
    receipt_cutoff: datetime,
    cancellation: PlanTransition | None = None,
) -> dict:
    """Reproduce the report's prefix before issuing a new holding or exit observation."""
    recorded = track.lifecycle
    if (
        plan.intraday_binding is None
        or recorded is None
        or source.timeframe != plan.confirmation_timeframe
        or (track.plan_id, track.revision, track.plan_digest, track.parent_brief_digest)
        != (plan.plan_id, plan.revision, digest(plan), origin.digest)
    ):
        raise DataError("EQUITY_PLAN_INTRADAY_ORIGIN_MISMATCH")
    basis, _, proof_at = verify_price_basis(plan, origin, source, observed_cutoff=receipt_cutoff)
    if basis == "PRICE_BASIS_UNVERIFIED" or proof_at is None:
        raise DataError("EQUITY_PLAN_INTRADAY_BASIS_UNVERIFIED")
    try:
        hourly = background_bundle(source, plan.intraday_background_timeframe, as_of=source.as_of)
    except DataError:
        hourly = None
    cancelled_at = cancellation.observable_at if cancellation else None
    verify_equity_prefix(
        plan,
        recorded,
        source,
        hourly,
        receipt_cutoff=receipt_cutoff,
        parent_visible_at=origin.visible_at,
        basis_visible_at=proof_at,
    )
    settled = observe_equity_intraday(
        plan,
        source,
        hourly,
        receipt_cutoff=receipt_cutoff,
        parent_visible_at=origin.visible_at,
        basis_visible_at=proof_at,
        stop_before=cancelled_at,
    )
    row = {
        "symbol": plan.symbol,
        "mode": plan.mode,
        "feed": plan.feed,
        "adjustment": plan.adjustment,
        "policy_hash": plan.policy_hash,
        "config_hash": plan.analysis_config_hash,
        "engine_version": plan.engine_version,
        "coordinate_id": plan.index_coordinate_id,
        "horizon": plan.horizon,
        "holding_sessions": plan.holding_sessions,
        "plan_id": plan.plan_id,
        "plan_digest": digest(plan),
        "revision": plan.revision,
        "source_snapshot_id": source.snapshot_id,
        "issuance_snapshot_id": plan.input_snapshot_id,
        "parent_brief_digest": origin.digest,
        "source_timeframe": source.timeframe,
        **(
            {
                "direction": plan.direction,
                "formation": plan.independent_equity.model_dump(mode="json"),
            }
            if plan.independent_equity
            else {}
        ),
        **(
            {"native_index_calendar": plan.native_index_calendar}
            if plan.native_index_calendar
            else {}
        ),
        "observation": settled.observation.model_dump(mode="json"),
        "transitions": [event.model_dump(mode="json") for event in settled.transitions],
        "period_sessions": [p.end_session.isoformat() for p in plan.intraday_periods],
    }
    return (
        apply_published_cancellation(row, cancellation)
        if cancellation is not None and cancellation.observable_at <= receipt_cutoff
        else row
    )


def settle_index_track(
    track: IndexTrack,
    source: MarketDataBundle,
    *,
    receipt_cutoff: datetime | None = None,
) -> dict:
    plan = track.plan
    assert plan is not None
    if track.intraday_witness is not None:
        raise DataError(
            "EQUITY_PLAN_INTRADAY_REPORT_REQUIRED: settle the verified 15-minute report"
        )
    prior = track.observation
    recorded_at = max(
        filter(
            None,
            (
                plan.issued_at,
                prior.through_observed_at,
                prior.activation_at,
                prior.next_index_price.available_at if prior.next_index_price else None,
                *(item.observable_at for item in track.transitions),
            ),
        )
    )
    observed_session = prior.exit_session or prior.through_session
    period = next((item for item in plan.periods if item.end_session == observed_session), None)
    if (receipt_cutoff or source.as_of) < recorded_at or (period and source.as_of < period.end_at):
        raise DataError(
            "INDEX_SETTLEMENT_OBSERVATION_UNCOVERED: snapshot cannot substantiate the recorded observation"
        )
    signal = next((b for b in source.raw_bars if b.session_date == plan.decision_session), None)
    if not compatible_plan_input(plan, source):
        observation = prior.model_copy(
            update={"quality": "NOT_COMPARABLE", "reason": "PRICE_COORDINATE_CHANGED"}
        )
        changes = ()
    elif signal is None or signal.bar_id != plan.signal_bar_id:
        observation = prior.model_copy(
            update={
                "quality": "NOT_COMPARABLE" if signal is None else "DATA_REVISED",
                "reason": "NOT_COMPARABLE" if signal is None else "DATA_REVISED",
            }
        )
        changes = ()
    else:
        pairs = plan_bar_pairs(source)
        suspensions = set(source.provenance.known_suspensions)
        ids_by_session = {
            day: pairs[day][1].bar_id
            for day in (prior.through_session, prior.activation_session)
            if day in pairs
        }
        if (
            (
                prior.through_bar_id
                and ids_by_session.get(prior.through_session) != prior.through_bar_id
            )
            or (
                prior.through_session
                and prior.through_session not in pairs
                and prior.through_session not in suspensions
            )
            or (
                prior.activation_bar_id
                and ids_by_session.get(prior.activation_session) != prior.activation_bar_id
            )
            or (
                prior.next_index_price
                and not any(
                    raw.bar_id == prior.next_index_price.bar_id for _, raw in pairs.values()
                )
            )
            or (
                prior.through_evidence
                and prior.through_session
                and plan_prefix_evidence(plan, prior.through_session, pairs, suspensions)
                != prior.through_evidence
            )
        ):
            raise DataError(
                "INDEX_SETTLEMENT_OBSERVATION_UNCOVERED: snapshot cannot substantiate the recorded observation"
            )
        observation, changes = observe_plan(plan, source, prior, receipt_cutoff=receipt_cutoff)
        if observation.reason == "SAME_BAR_TARGET_AND_EXIT" and observation.exit_session in pairs:
            bar, _ = pairs[observation.exit_session]
            at = observation.through_observed_at or bar.usable_at
            if not any(at >= c.active_from and condition_hit(c, bar) for c in plan.invalidations):
                observation = observation.model_copy(
                    update={"reason": "SAME_BAR_TARGET_AND_STAGE_EXIT"}
                )
    return {
        "symbol": plan.symbol,
        "mode": plan.mode,
        "feed": plan.feed,
        "adjustment": plan.adjustment,
        "policy_hash": plan.policy_hash,
        "config_hash": plan.analysis_config_hash,
        "engine_version": plan.engine_version,
        "coordinate_id": plan.index_coordinate_id,
        "horizon": plan.horizon,
        "holding_sessions": plan.holding_sessions,
        "plan_id": plan.plan_id,
        "plan_digest": digest(plan),
        "revision": plan.revision,
        "source_snapshot_id": source.snapshot_id,
        "observation": observation.model_dump(mode="json"),
        "transitions": [t.model_dump(mode="json") for t in changes],
        "period_sessions": [p.end_session.isoformat() for p in plan.periods],
    }


def competing_risks(outcomes: Iterable[TimedOutcome]) -> dict:
    """Aalen–Johansen cumulative incidence on a trading-session clock."""
    grouped = defaultdict(Counter)
    for outcome in outcomes:
        if outcome.sessions < 0:
            raise ValueError("follow-up must count nonnegative sessions")
        grouped[outcome.sessions][outcome.event] += 1
    counts = sum(grouped.values(), Counter())
    n = sum(counts.values())

    def curve(unknown_as: Event):
        risk, survival = n - sum(grouped[0].values()), 1.0
        target, invalid = 0.0, 0.0
        result = {}
        for day in range(1, max(HORIZONS) + 1):
            daily = grouped[day]
            if day in HORIZONS:
                result[str(day)] = {"at_risk": risk}
            if risk:
                target_today = daily["TARGET"]
                if unknown_as == "TARGET":
                    target_today += daily["UNKNOWN"] + daily["TARGET_OR_STAGE_EXIT"]
                invalid_today = daily["INVALIDATION"] + (
                    daily["UNKNOWN"] if unknown_as == "INVALIDATION" else 0
                )
                competing = daily["TARGET"] + daily["INVALIDATION"] + daily["OTHER"]
                if unknown_as != "CENSORED":
                    competing += daily["UNKNOWN"] + daily["TARGET_OR_STAGE_EXIT"]
                target += survival * target_today / risk
                invalid += survival * invalid_today / risk
                survival *= 1 - competing / risk
                risk -= sum(daily.values())
            if day in HORIZONS:
                result[str(day)].update(target=target, invalidation=invalid)
        return result

    center = curve("CENSORED")
    lower = curve("OTHER")
    target_upper = curve("TARGET")
    invalid_upper = curve("INVALIDATION")
    for day, estimates in center.items():
        estimates["target_ambiguity_range"] = [lower[day]["target"], target_upper[day]["target"]]
        estimates["invalidation_ambiguity_range"] = [
            lower[day]["invalidation"],
            invalid_upper[day]["invalidation"],
        ]
        if not n or n == sum(grouped[0].values()):
            for key in (
                "target",
                "invalidation",
                "target_ambiguity_range",
                "invalidation_ambiguity_range",
            ):
                estimates[key] = None
    return {"count": n, "counts": dict(counts), "by_session": center}


def _timed_outcome(row: dict, *, from_activation: bool) -> TimedOutcome | None:
    observed = row["observation"]
    sessions = row["period_sessions"]
    activation = observed["activation_session"]
    if from_activation and activation is None:
        return None
    first_index = sessions.index(activation) if from_activation else 0
    # A concurrent data issue never overwrites an already observed terminal event.
    last = observed["exit_session"] or observed["through_session"]
    if last in sessions:
        duration = max(0, sessions.index(last) + 1 - first_index)
    else:
        duration = sum(session <= last for session in sessions[first_index:]) if last else 0
    state = observed["state"]
    event = {
        "TARGET_REACHED": "TARGET",
        "INVALIDATED": "INVALIDATION",
        "AMBIGUOUS": {
            "SAME_BAR_TARGET_AND_EXIT": "UNKNOWN",
            "SAME_BAR_TARGET_AND_STAGE_EXIT": "TARGET_OR_STAGE_EXIT",
        }.get(observed["reason"], "OTHER"),
    }.get(state, "OTHER" if state in TERMINAL_STATES else "CENSORED")
    return TimedOutcome(duration, event if duration else "CENSORED")


def summarize_index_plans(rows: Iterable[dict], issuance_keys: Iterable[tuple] = ()) -> list[dict]:
    groups: dict[tuple, dict] = defaultdict(dict)
    for row in rows:
        key = tuple(
            row[k]
            for k in (
                "symbol",
                "mode",
                "feed",
                "adjustment",
                "policy_hash",
                "config_hash",
                "engine_version",
                "coordinate_id",
                "horizon",
                "holding_sessions",
            )
        )
        groups[key][row.get("plan_digest") or (row["plan_id"], row["revision"])] = row
    counts = Counter(key for key, _ in set(issuance_keys))
    for key in counts:
        groups.setdefault(key, {})
    return [
        {
            "cohort": key,
            "status": "RESEARCH_ONLY" if group else "NO_ISSUED_PLAN",
            "daily_decisions_observed": counts[key],
            "issued_plans": len(group),
            "activated_plans": sum(
                row["observation"]["activation_session"] is not None for row in group.values()
            ),
            "data_pending": sum(row["observation"]["quality"] != "OK" for row in group.values()),
            "from_issuance": competing_risks(
                item
                for row in group.values()
                if (item := _timed_outcome(row, from_activation=False)) is not None
            ),
            "from_activation": competing_risks(
                item
                for row in group.values()
                if (item := _timed_outcome(row, from_activation=True)) is not None
            ),
        }
        for key, group in sorted(groups.items())
    ]


def published_plan_transitions(
    brief: Brief, archive: Mapping[str, Brief]
) -> Iterable[tuple[str, PlanTransition]]:
    """Yield transitions whose exact issued plan is preserved by the report lineage."""
    if brief.index_guidance is None:
        return
    prior = archive.get(brief.previous.previous_digest) if brief.previous else None
    known = (
        {track.horizon: track for track in prior.index_guidance.tracks}
        if prior
        and prior.index_guidance is not None
        and prior.symbol == brief.symbol
        and prior.mode == brief.mode
        and prior.retrospective == brief.retrospective
        and prior.feed == brief.feed
        and prior.adjustment == brief.adjustment
        and prior.as_of <= brief.as_of
        else {}
    )
    for track in brief.index_guidance.tracks:
        for event in track.transitions:
            if identity := transition_plan_digest(track, event, known.get(track.horizon)):
                yield identity, event


def apply_published_cancellation(row: dict, cancellation: PlanTransition) -> dict:
    """Keep a causally issued cancellation when replay spans several report directories."""
    prior = row["observation"]
    if (
        cancellation.to_state != "CANCELLED"
        or (row["plan_id"], row["revision"], row["horizon"], row["coordinate_id"])
        != (
            cancellation.plan_id,
            cancellation.revision,
            cancellation.horizon,
            cancellation.coordinate_id,
        )
        or (
            cancellation.plan_digest is not None
            and cancellation.plan_digest != row.get("plan_digest")
        )
    ):
        return row
    activated = prior.get("activation_at")
    terminal_at = prior.get("through_observed_at")
    if (activated and datetime.fromisoformat(activated) <= cancellation.observable_at) or (
        prior["state"] in TERMINAL_STATES - {"CANCELLED"}
        and terminal_at
        and datetime.fromisoformat(terminal_at) <= cancellation.observable_at
    ):
        # A publication can cancel waiting terms, but cannot erase evidence
        # that already activated or terminated the old plan.
        return row
    obs = {
        **prior,
        "state": "CANCELLED",
        "reason": cancellation.reason,
        "exit_session": cancellation.session.isoformat(),
        "through_session": cancellation.session.isoformat(),
        "through_observed_at": cancellation.observable_at.isoformat(),
        "through_bar_id": cancellation.source_bar_id,
        "quality": "OK",
        "activation_session": None,
        "activation_at": None,
        "activation_bar_id": None,
        "activation_price": None,
        "due_session": None,
        "due_at": None,
        "activation_target_distance": None,
    }
    obs.pop("through_evidence", None)
    observed_quote = obs.get("next_index_price")
    if observed_quote and observed_quote["available_at"] > cancellation.observable_at.isoformat():
        obs["next_index_price"] = None
    return {
        **row,
        "observation": obs,
        "transitions": [
            t
            for t in row["transitions"]
            if t["to_state"] in {"WAITING", "NEAR"}
            and t["observable_at"] < cancellation.observable_at.isoformat()
        ]
        + [cancellation.model_dump(mode="json")],
    }


def summarize_developing_evidence(runs: Iterable[tuple[Brief, MarketDataBundle]]) -> list[dict]:
    """Compare what each report knew at first observation with later confirmation."""
    from elliottwaver.data.periods import available_pairs
    from elliottwaver.evaluation.events import condition_hit

    groups = defaultdict(dict)
    for brief, source in runs:
        guidance = brief.index_guidance
        if guidance is None:
            continue
        key = (
            brief.symbol,
            brief.mode,
            brief.feed,
            brief.adjustment,
            brief.price_coordinate_id,
            brief.config_hash,
            brief.engine_version,
            guidance.policy_hash,
        )
        existing = groups[key].get(brief.last_bar_end_at)
        if existing is None or (brief.as_of, brief.brief_digest) > (
            existing[0].as_of,
            existing[0].brief_digest,
        ):
            groups[key][brief.last_bar_end_at] = (brief, source)
    result = []
    for key, cases in sorted(groups.items()):
        pending = {}
        seen_openings = set()
        metrics = Counter()
        delays = []
        for brief, source in sorted(cases.values(), key=lambda item: item[0].as_of):
            guidance = brief.index_guidance
            opening, confirmed = guidance.developing, guidance.confirmation
            for identity, observation in tuple(pending.items()):
                if (
                    brief.status != "OK"
                    or brief.issues
                    and any(
                        issue.code in {"ALLOWED_GAPS", "UNKNOWN_SESSION_GAPS", "STALE_SNAPSHOT"}
                        for issue in brief.issues
                    )
                ):
                    continue
                if (
                    confirmed
                    and confirmed.pivot_id == identity
                    and confirmed.confirmed_at > observation.first_seen_at
                ):
                    metrics["confirmed_after_observation"] += 1
                    delay = (confirmed.confirmed_at - observation.first_seen_at).total_seconds()
                    premium = confirmed.confirmation_price - observation.reference_price
                    within_limit = (
                        confirmed.confirmation_price <= observation.comparable_entry_ceiling
                    )
                    metrics["confirmation_within_early_price_limit"] += within_limit
                    same_coordinate = (
                        source.timeframe == "1d"
                        and source.instrument.canonical_symbol == brief.symbol
                        and source.provenance.feed == brief.feed
                        and source.provenance.adjustment == brief.adjustment
                        and source.provenance.price_coordinate_id == brief.price_coordinate_id
                    )
                    target_seen = invalidation_seen = None
                    if same_coordinate:
                        paired = available_pairs(
                            source.bars, source.raw_bars, confirmed.confirmed_at
                        )
                        observed = [
                            bar
                            for bar, raw in paired
                            if bar.end_at > observation.first_seen_at
                            and max(bar.usable_at, raw.usable_at) < confirmed.confirmed_at
                        ]
                        if observed:
                            target_seen = any(
                                bar.high >= observation.target.low for bar in observed
                            )
                            invalidation_seen = any(
                                condition_hit(observation.hard_boundary, bar) for bar in observed
                            )
                            metrics["target_observed_during_confirmation_wait"] += target_seen
                            metrics["invalidation_observed_during_confirmation_wait"] += (
                                invalidation_seen
                            )
                    delays.append(
                        {
                            "pivot_id": identity,
                            "preview_observed_at": observation.first_seen_at,
                            "confirmed_at": confirmed.confirmed_at,
                            "delay_seconds": delay,
                            "confirmed_price_minus_preview_points": premium,
                            "within_preview_limit": within_limit,
                            "target_observed_during_wait": target_seen,
                            "invalidation_observed_during_wait": invalidation_seen,
                        }
                    )
                    pending.pop(identity)
                elif (
                    opening
                    and opening.pivot_id != identity
                    and opening.extreme_at >= observation.extreme_at
                ):
                    metrics["developing_extreme_replaced"] += 1
                    pending.pop(identity)
            if opening and opening.early_eligible and opening.pivot_id not in seen_openings:
                pending[opening.pivot_id] = opening
                seen_openings.add(opening.pivot_id)
                metrics["early_observations"] += 1
        result.append(
            {
                "cohort": key,
                "status": "RESEARCH_ONLY" if metrics else "NO_EARLY_OBSERVATIONS",
                "counts": dict(metrics),
                "waiting_or_right_censored": len(pending),
                "paired": delays,
            }
        )
    return result


def summarize_plan_stability(runs: Iterable[tuple[Brief, MarketDataBundle]]) -> list[dict]:
    groups = defaultdict(dict)
    for brief, source in runs:
        guidance = brief.index_guidance
        if guidance is None:
            continue
        key = (
            brief.symbol,
            brief.mode,
            brief.feed,
            brief.adjustment,
            brief.price_coordinate_id,
            brief.config_hash,
            brief.engine_version,
            guidance.policy_hash,
        )
        old = groups[key].get(brief.market_asof)
        if old is None or (brief.as_of, brief.brief_digest) > (old[0].as_of, old[0].brief_digest):
            groups[key][brief.market_asof] = (brief, source)

    results = []
    for key, cases in sorted(groups.items()):
        previous = None
        pairs = switches = 0
        cancellations = set()
        pending_decisions = 0
        for day, (brief, source) in sorted(cases.items()):
            guidance = brief.index_guidance
            if (
                previous is not None
                and previous.index_guidance.structure_key
                and guidance.structure_key
                and brief.status == previous.status == "OK"
                and guidance.comparison
                not in {"CONFIG_CHANGED", "POLICY_CHANGED", "NOT_COMPARABLE", "DATA_REVISED"}
                and previous.market_asof in source.sessions
                and day in source.sessions
                and source.sessions.index(day) == source.sessions.index(previous.market_asof) + 1
            ):
                pairs += 1
                switches += previous.index_guidance.structure_key != guidance.structure_key
            pending_decisions += any(t.pending_structure_key is not None for t in guidance.tracks)
            cancellations.update(
                event.transition_id
                for track in guidance.tracks
                for event in track.transitions
                if event.reason in {"STRUCTURE_REPLACED", "POLICY_CHANGED"}
            )
            previous = brief
        results.append(
            {
                "cohort": key,
                "comparable_adjacent_pairs": pairs,
                "structure_switches": switches,
                "switch_rate": switches / pairs if pairs else None,
                "pending_recount_decisions": pending_decisions,
                "plan_cancellations": len(cancellations),
            }
        )
    return results
