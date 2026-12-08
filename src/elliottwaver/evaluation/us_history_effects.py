"""Historical study labels, with explicit incomparable and unobservable states."""

from collections import Counter
from datetime import timedelta

from elliottwaver.data.calendar import load_calendar, session_date_at, snapshot_buffer_minutes
from elliottwaver.data.periods import (
    available_pairs,
    bar_available,
    coherent_bar_prices,
    covers_daily_session,
    intraday_windows,
)
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.evaluation.session_grid import SessionEvidence, SessionSlot
from elliottwaver.util import digest


def paired_window_result(pair):
    """Don't equate matching pattern names with matching confirmed extrema."""
    if "sides" not in pair:
        return {
            "state": "INPUT_MISSING",
            "ranks_matched": [],
            "missing_ranks": 6,
            "search_limited_sides": 0,
        }
    left, right = (side["rows"][1]["decision"] for side in pair["sides"])
    different_scopes = pair["sides"][0]["session_profile"] != pair["sides"][1]["session_profile"]
    status = [left["status"], right["status"]]
    lhs, rhs = left["ranked"], right["ranked"]
    omitted = 6 - len(lhs) - len(rhs)
    common = {
        "missing_ranks": omitted,
        "search_limited_sides": status.count("SEARCH_LIMITED"),
        "left_status": status[0],
        "right_status": status[1],
        "different_scopes": different_scopes,
        "left_scope": pair["sides"][0].get("equity_scope"),
        "right_scope": pair["sides"][1].get("equity_scope"),
    }
    left_bias, right_bias = (ranks[0]["direction"] if ranks else None for ranks in (lhs, rhs))
    state = (
        "DIAGNOSTIC_SAME_SERIES"
        if not different_scopes
        else "NOT_COMPARABLE"
        if pair["pair_state"] != "COMPARABLE"
        else "SEARCH_LIMITED"
        if "SEARCH_LIMITED" in status
        else "DIRECTION_UNAVAILABLE"
        if not all(side in {"UP", "DOWN"} for side in (left_bias, right_bias))
        else "COMPARABLE"
    )

    def key(rank):
        points = rank["verified_extrema"]
        if not points or any(not p["raw_bar_id"] for p in points):
            return None
        return (
            rank["pattern"],
            rank["variant"],
            rank["stage"],
            rank["direction"],
            tuple(
                (
                    p["kind"],
                    p["label"],
                    p["at"],
                    p["raw_bar_id"],
                    p["confirmation_raw_id"] if not different_scopes else None,
                )
                for p in points
            ),
        )

    ranks = []
    unused = rhs.copy()
    if (
        state == "COMPARABLE"
        or state == "DIAGNOSTIC_SAME_SERIES"
        and pair["pair_state"] == "COMPARABLE"
    ):
        for lrank in lhs:
            if (proof := key(lrank)) is not None and (
                match := next((rrank for rrank in unused if key(rrank) == proof), None)
            ) is not None:
                ranks.append({"left": lrank["rank"], "right": match["rank"]})
                unused.remove(match)
    return {
        **common,
        "state": state,
        "left_bias": left_bias,
        "right_bias": right_bias,
        "direction_changed": left_bias != right_bias if state == "COMPARABLE" else None,
        "ranks_matched": ranks,
        "unmatched_ranked": len(lhs) + len(rhs) - 2 * len(ranks),
        "reasons": pair.get("reasons", []),
    }


def regular_direction_label(bundle, *, decision_at, outcome_at, received_by=None):
    """Use one vendor's native regular series for both close prices, not the after-hours tape."""
    if (
        bundle.timeframe != "1d"
        or bundle.instrument.market != "US"
        or bundle.instrument.us_session_profile is not None
        or bundle.provenance.session_profile != "provider_native_daily"
    ):
        return {"state": "REGULAR_CLOSE_SERIES_UNVERIFIED"}
    instrument = bundle.instrument
    day = session_date_at(instrument, decision_at)
    calendar = load_calendar(instrument, day - timedelta(days=30), day + timedelta(days=14))
    later = next((s for s in calendar.sessions if s.open_at > decision_at), None)
    before = {s.date: s for s in calendar.sessions if s.close_at <= decision_at}
    expiry = min(bundle.as_of, outcome_at)
    eligible = available_pairs(
        bundle.bars, bundle.raw_bars, min(decision_at, bundle.as_of), observed_by=received_by
    )
    prior = next(((b, raw) for b, raw in reversed(eligible) if b.session_date in before), None)
    descriptor = {
        "close_definition": "SAME_VENDOR_NATIVE_REGULAR_SESSION_CLOSE",
        "snapshot_id": bundle.snapshot_id,
        "symbol": instrument.canonical_symbol,
        "feed": bundle.provenance.feed,
        "adjustment": bundle.provenance.adjustment,
        "price_coordinate": bundle.provenance.price_coordinate_id,
        "due_session": later.date if later else None,
        "due_market_close": later.close_at if later else None,
        "outcome_cutoff": outcome_at,
        "data_as_of": bundle.as_of,
    }
    if later is None or later.close_at > outcome_at:
        return {**descriptor, "state": "RIGHT_CENSORED"}
    if prior is None:
        return {**descriptor, "state": "PREVIOUS_CLOSE_MISSING"}

    def valid(pair, session):
        return covers_daily_session(
            *pair, bundle, session.date, session.open_at, session.close_at
        ) and coherent_bar_prices(*pair, bundle.provenance.adjustment, allow_close_only=True)

    if not valid(prior, before[prior[0].session_date]):
        return {**descriptor, "state": "PREVIOUS_CLOSE_UNVERIFIED"}
    got = next(
        (
            (b, raw)
            for b, raw in available_pairs(bundle.bars, bundle.raw_bars, expiry)
            if b.session_date == later.date
        ),
        None,
    )
    if got is None:
        return {**descriptor, "state": "FOLLOWUP_CLOSE_MISSING", "previous_raw_id": prior[1].bar_id}
    if not valid(got, later):
        return {
            **descriptor,
            "state": "FOLLOWUP_CLOSE_UNVERIFIED",
            "previous_raw_id": prior[1].bar_id,
        }
    now, then = prior[0].close, got[0].close
    return {
        **descriptor,
        "state": "FLAT" if now == then else "LABELLED",
        "direction": "UP" if then > now else "DOWN" if then < now else None,
        "previous_close": now,
        "previous_raw_id": prior[1].bar_id,
        "previous_session": prior[1].session_date,
        "followup_close": then,
        "followup_raw_id": got[1].bar_id,
        "label_available_at": bar_available(*got, False),
    }


def matched_accuracy(comparison, label):
    if label["state"] != "LABELLED":
        return label["state"]
    if comparison["state"] != "COMPARABLE":
        return comparison["state"]
    by_scope = {
        comparison[f"{side}_scope"]: comparison[f"{side}_bias"] for side in ("left", "right")
    }
    if by_scope.keys() != {"REGULAR", "EXTENDED"}:
        return "SESSION_SCOPES_UNVERIFIED"
    regular, extended = (by_scope[scope] == label["direction"] for scope in ("REGULAR", "EXTENDED"))
    return {
        (True, True): "BOTH_CORRECT",
        (True, False): "REGULAR_ONLY_CORRECT",
        (False, True): "EXTENDED_ONLY_CORRECT",
        (False, False): "BOTH_WRONG",
    }[regular, extended]


def night_open_confirmation(plan, lifecycle, source, *, outcome_at, default_delay=20):
    """A qualified overnight activation is checked against the exact first regular 15m bar."""
    obs = lifecycle.observation
    if obs.activation_bar_id is None or obs.activation_session is None:
        return {"state": "NOT_ACTIVATED"}
    if (
        plan.equity is None
        or source.timeframe != "15m"
        or source.instrument.instrument_id != plan.equity.asset_id
        or source.instrument.us_equity_calendar != plan.equity.session_profile
        or source.provenance.feed != plan.feed
        or source.provenance.adjustment != plan.adjustment
        or source.provenance.provider_adjustment_generation != plan.equity.price_generation
    ):
        return {"state": "SERIES_MISMATCH"}
    session = load_calendar(
        source.instrument, obs.activation_session, obs.activation_session
    ).session(obs.activation_session)
    phase = (
        next((slot for slot in session.phases if slot.phase == "REGULAR"), None)
        if session
        else None
    )
    night = (
        next((slot for slot in session.phases if slot.phase == "OVERNIGHT"), None)
        if session
        else None
    )
    activation = next((t for t in lifecycle.transitions if t.to_state == "TRIGGERED"), None)
    if (
        activation is None
        or activation.source_bar_id != obs.activation_bar_id
        or activation.observable_at > outcome_at
        or night is None
        or phase is None
        or plan.issued_at > night.open_at
        or not night.open_at < activation.effective_at <= night.close_at
    ):
        return {"state": "NO_PREFROZEN_OVERNIGHT_BREAKOUT"}
    identity = digest([digest(plan), obs.activation_bar_id])
    first = next(((a, b) for a, b in intraday_windows(session, 15) if a == phase.open_at), None)
    if first is None:
        return {"state": "FIRST_REGULAR_SLOT_UNVERIFIED", "activation_id": identity}
    start, end = first
    nominal = end + timedelta(minutes=snapshot_buffer_minutes(source, default_delay))
    evidence = SessionEvidence(source)
    answer = {
        "activation_id": identity,
        "first_regular_start_at": start,
        "first_regular_end_at": end,
        "activation_raw_id": obs.activation_bar_id,
        "regular_cutoff": outcome_at,
    }
    if outcome_at < nominal:
        return {**answer, "state": "RIGHT_CENSORED"}
    exits = [
        t
        for t in lifecycle.transitions
        if t.to_state in {"INVALIDATED", "STAGE_EXIT", "AMBIGUOUS"}
        and t.observable_at <= outcome_at
        and t.effective_at <= end
    ]
    if exits:
        t = exits[0]
        return {
            **answer,
            "state": "AMBIGUOUS"
            if t.to_state == "AMBIGUOUS" or t.effective_at == end and t.to_state != "STAGE_EXIT"
            else "FAILED_BEFORE_OPEN_CONFIRMATION",
            "exit_raw_id": t.source_bar_id,
        }
    slot = SessionSlot(session.date, start, end, nominal, (session.date,), "REGULAR")
    witness = evidence.observe(slot, market_by=outcome_at)
    if not witness.raw or not coherent_bar_prices(
        witness.analysis, witness.raw, plan.adjustment, allow_close_only=True
    ):
        return {**answer, "state": "FIRST_REGULAR_BAR_MISSING"}
    if obs.quality != "OK" and (
        lifecycle.through_bar_end_at is None or lifecycle.through_bar_end_at < end
    ):
        return {
            **answer,
            "state": "FOLLOWUP_PREFIX_UNVERIFIED",
            "regular_raw_id": witness.raw.bar_id,
        }
    compare = plan.trigger.model_copy(update={"side": "CLOSE"})
    return {
        **answer,
        "state": "CONFIRMED" if condition_hit(compare, witness.analysis) else "DID_NOT_HOLD",
        "regular_raw_id": witness.raw.bar_id,
        "regular_close": witness.analysis.close,
    }


def outcome_counts(states):
    counts = dict(sorted(Counter(states).items()))
    measurable = {"BOTH_CORRECT", "REGULAR_ONLY_CORRECT", "EXTENDED_ONLY_CORRECT", "BOTH_WRONG"}
    assessed = sum(counts.get(key, 0) for key in measurable)
    return {
        "registered": sum(counts.values()),
        "counts": counts,
        "assessed": assessed,
        "extended_minus_regular": (
            (counts.get("EXTENDED_ONLY_CORRECT", 0) - counts.get("REGULAR_ONLY_CORRECT", 0))
            / assessed
        )
        if assessed
        else None,
    }
