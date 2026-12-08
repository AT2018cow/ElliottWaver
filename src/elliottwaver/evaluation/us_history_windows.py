"""Compare frozen intraday search windows without treating missing slots as prices."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isclose

from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar, session_date_at
from elliottwaver.data.router import route_symbol
from elliottwaver.errors import DataError
from elliottwaver.evaluation.session_grid import SessionEvidence, calendar_slots
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.wave import WaveScenario
from elliottwaver.service import AnalysisService, prepare_bundle

DATE_POLICY = "us-trading-dates-v1"
BAR_POLICY = "configured-price-bars-v1"
HARD_BAR_LIMIT = 5000


@dataclass(frozen=True, slots=True)
class FrozenIntradaySide:
    source: MarketDataBundle
    bar_end_at: datetime
    archive_from: date | None = None

    def for_replay(self) -> MarketDataBundle:
        if self.archive_from is None:
            return self.source
        source = self.source

        def date_for(stamp):
            return session_date_at(source.instrument, stamp)

        return source.model_copy(
            update={
                "bars": tuple(b for b in source.bars if b.session_date >= self.archive_from),
                "raw_bars": tuple(
                    b for b in source.raw_bars if b.session_date >= self.archive_from
                ),
                "expected_bar_starts": tuple(
                    stamp
                    for stamp in source.expected_bar_starts
                    if date_for(stamp) >= self.archive_from
                ),
                "no_trade_intervals": tuple(
                    row
                    for row in source.no_trade_intervals
                    if row.session_date >= self.archive_from
                ),
                "provenance": source.provenance.model_copy(
                    update={
                        "coverage_start": max(
                            self.archive_from,
                            source.provenance.coverage_start or source.bars[0].session_date,
                        )
                    }
                ),
            }
        )


def _days(left, right, cutoff, count, start, end):
    label = max(session_date_at(side.source.instrument, cutoff) for side in (left, right))
    end = min(end, label) if end is not None else label
    start = start or end - timedelta(days=count * 3 + 14)
    if end < start:
        raise ValueError("The requested comparison dates have not begun")
    canonical = route_symbol(left.source.instrument.canonical_symbol)
    calendar = load_calendar(canonical, start, end)
    return tuple(day for day in calendar.dates if start <= day <= end)[-count:]


def _coverage(source, days, cutoff, received_by, bar_end, buffer, *, first_slot=None):
    if not days:
        return (), 0, 0
    sessions = defaultdict(list)
    delay = source.provenance.nominal_session_delay_minutes
    try:
        calendar = load_calendar(source.instrument, days[0], days[-1], clip_to_coverage=True)
    except DataError:
        calendar = None
    evidence = SessionEvidence(source)
    coverage_from = source.provenance.coverage_start or (
        source.bars[0].session_date if source.bars else date.max
    )
    if calendar is not None:
        for slot in calendar_slots(
            calendar, days[0], days[-1], source.timeframe, buffer if delay is None else delay
        ):
            if not slot.verified:
                sessions[slot.day] = None
            else:
                sessions[slot.day].append(slot)
    rows = []
    for day in days:
        day_slots = sessions.get(day)
        slots = tuple(
            slot for slot in day_slots or () if first_slot is None or slot.start >= first_slot
        )
        counts = Counter()
        for slot in slots or ():
            if slot.nominal_at > cutoff:
                state = "NOT_DUE"
            elif (
                slot.end > bar_end
                or day < coverage_from
                or not (
                    slot.start in evidence.archived_starts
                    or (day, slot.start, slot.end) in evidence.pairs
                    or (day, slot.start, slot.end) in evidence.empty
                )
            ):
                state = "OUTSIDE_ARCHIVED_INPUT"
            else:
                value = evidence.observe(slot, market_by=cutoff, received_by=received_by)
                state = (
                    "HALTED"
                    if value.empty and evidence.fully_halted(value.empty, slot)
                    else value.status
                )
            counts[state] += 1
        complete = (
            bool(slots)
            and len(slots) == len(day_slots)
            and counts["PRICED"] + counts["VERIFIED_NO_TRADE"] + counts["HALTED"] == len(slots)
        )
        rows.append(
            {
                "day": day,
                "calendar": "UNVERIFIED"
                if day_slots is None and day in sessions
                else "IN_SCOPE"
                if day_slots
                else "OUTSIDE_SESSION_REGIME",
                "phase_of_day": (
                    "NOT_OPEN"
                    if cutoff < slots[0].start
                    else "COMPLETE"
                    if cutoff >= slots[-1].end
                    else "IN_PROGRESS"
                )
                if slots
                else None,
                "scheduled_slots": len(slots or ()),
                "complete_coverage": complete,
                "counts": dict(counts),
            }
        )
    return (
        tuple(rows),
        sum(row["scheduled_slots"] for row in rows),
        sum(row["complete_coverage"] for row in rows),
    )


def _price_basis(left, right):
    lp, rp = left.provenance, right.provenance
    if (lp.provider, lp.feed, lp.adjustment) != (rp.provider, rp.feed, rp.adjustment):
        return {"status": "SOURCE_OR_ADJUSTMENT_MISMATCH", "shared_range_bars": 0}
    left_ranges = {
        (r.start_at, r.end_at): (p, r) for p, r in zip(left.bars, left.raw_bars, strict=True)
    }
    generation_conflict = bool(
        lp.provider_adjustment_generation
        and rp.provider_adjustment_generation
        and lp.provider_adjustment_generation != rp.provider_adjustment_generation
    )
    checked = 0
    mismatch = generation_conflict
    for p, r in zip(right.bars, right.raw_bars, strict=True):
        other = left_ranges.get((r.start_at, r.end_at))
        if other is None or any(bar.range_source != "OHLC" for bar in (*other, p, r)):
            continue
        checked += 1
        for attr in ("open", "high", "low", "close"):
            previous_raw, current_raw = getattr(other[1], attr), getattr(r, attr)
            previous, current = getattr(other[0], attr), getattr(p, attr)
            mismatch |= not (
                isclose(previous_raw, current_raw, rel_tol=1e-9)
                and isclose(previous / previous_raw, current / current_raw, rel_tol=1e-9)
            )
    return {
        "status": "PRICE_BASIS_MISMATCH"
        if mismatch
        else "SHARED_OHLC_VERIFIED"
        if checked
        else "PRICE_BASIS_UNVERIFIED",
        "shared_range_bars": checked,
    }


def _scenario(rank: int, item: WaveScenario, identities: dict[str, str]) -> dict:
    return {
        "rank": rank,
        "pattern": item.pattern_type,
        "variant": item.variant,
        "stage": item.stage,
        "direction": item.next_leg_bias,
        "parent_slot": item.parent_wave_label,
        "verified_extrema": [
            {
                "at": wave.pivot.extreme_at,
                "kind": wave.pivot.kind,
                "label": wave.label,
                "raw_bar_id": identities.get(wave.pivot.extreme_bar_id),
                "confirmation_raw_id": identities.get(wave.pivot.confirmed_bar_id),
            }
            for wave in item.completed_waves
            if wave.pivot.state == "CONFIRMED"
        ],
    }


def _row(policy, request, prepared, settings, bar_limit, days):
    all_raw = prepared.raw_bars if prepared else ()
    eligible = tuple(bar for bar in all_raw if not days or bar.session_date >= days[0])
    scope = eligible[-bar_limit:]
    anchor_at = request.anchor_at
    if anchor_at is not None or request.anchor is not None:
        if not any(
            bar.start_at == anchor_at
            if anchor_at is not None
            else bar.session_date == request.anchor
            for bar in scope
        ):
            raise ValueError("The explicit anchor falls outside the eligible search window")
    warmup = tuple(bar for bar in all_raw if scope and bar.start_at < scope[0].start_at)
    result = {
        "policy": policy,
        "bar_limit": bar_limit,
        "window_prices": len(scope),
        "window_start": scope[0].start_at if scope else None,
        "window_end": scope[-1].end_at if scope else None,
        "priced_dates": len({bar.session_date for bar in scope}),
        "price_bars_trimmed_by_cap": len(eligible) - len(scope),
        "indicator_prefix": {
            "bars": len(warmup),
            "from": warmup[0].start_at if warmup else None,
            "through": warmup[-1].end_at if warmup else None,
        },
        "signal_raw_bar_id": scope[-1].bar_id if scope else None,
        "decision": {
            "status": "INSUFFICIENT_DATA",
            "reason": "FEWER_THAN_60_WINDOW_PRICES",
            "ranked": [],
        },
    }
    if len(scope) < 60:
        return result
    run_settings = settings.model_copy(
        update={
            "analysis": settings.analysis.model_copy(
                update={
                    "max_analysis_bars": bar_limit,
                    "min_anchor_bars": min(bar_limit, settings.analysis.min_anchor_bars),
                }
            )
        }
    )
    context = AnalysisService(run_settings).analyze_with_context(request, prepared)
    wave = context.result
    identities = {
        bar.bar_id: raw.bar_id for bar, raw in zip(prepared.bars, prepared.raw_bars, strict=True)
    }
    result["decision"] = {
        "status": wave.status,
        "engine": wave.engine_version,
        "config_hash": wave.config_hash,
        "expansions": wave.diagnostics.expansions,
        "qualified": wave.diagnostics.candidates_qualified,
        "anchors": [item.model_dump(mode="json") for item in context.anchors],
        "ranked": [
            _scenario(rank, item, identities) for rank, item in enumerate(wave.scenarios[:3], 1)
        ],
    }
    return result


def compare_intraday_windows(
    left: FrozenIntradaySide,
    right: FrozenIntradaySide,
    settings: Settings,
    *,
    cutoff: datetime,
    received_by: datetime | None = None,
    count: int = 23,
    start: date | None = None,
    end: date | None = None,
    anchor_at: datetime | None = None,
    anchor: date | None = None,
) -> dict:
    """Use common exchange-date labels, same search settings, and separate provider grids."""
    if not 1 <= count <= 60 or (anchor is not None and anchor_at is not None):
        raise ValueError("Invalid trading-date span or explicit anchor")
    if (
        any(
            side.source.instrument.market != "US"
            or side.source.instrument.asset_type != "EQUITY"
            or side.source.timeframe != "15m"
            or side.bar_end_at > cutoff
            or cutoff > side.source.as_of
            for side in (left, right)
        )
        or left.source.instrument.instrument_id != right.source.instrument.instrument_id
    ):
        raise ValueError("Window comparison requires matching U.S. equity or ETF 15-minute inputs")
    days = _days(left, right, cutoff, count, start, end)
    if not days:
        raise ValueError("The requested range contains no New York trading dates")
    display_limit = settings.analysis.top_k
    settings = settings.model_copy(
        update={"analysis": settings.analysis.model_copy(update={"top_k": max(3, display_limit)})}
    )
    explicit_limit = (
        settings.analysis.max_analysis_bars
        if "max_analysis_bars" in settings.analysis.model_fields_set
        else HARD_BAR_LIMIT
    )
    sides = []
    prepared_inputs = []
    for side in (left, right):
        source = side.for_replay()
        receipt = received_by
        if (origin := source.provenance.us_history) and origin.receipt_cutoff is not None:
            receipt = origin.receipts_at(source.as_of, cutoff, receipt)
        request = AnalysisRequest(
            symbol=source.instrument.canonical_symbol,
            as_of=cutoff,
            bar_end_at=side.bar_end_at,
            end=days[-1],
            start=start,
            timeframe="15m",
            anchor=anchor,
            anchor_at=anchor_at,
            mode="FROZEN_DATA_REPLAY",
            top_k=settings.analysis.top_k,
        )
        try:
            prepared = prepare_bundle(request, source, historical_receipt_cutoff=receipt)
        except DataError as exc:
            if "No completed available bars" not in str(exc):
                raise
            prepared = None
        prepared_inputs.append(prepared)
        coverage, expected, complete = _coverage(
            source,
            days,
            cutoff,
            receipt,
            side.bar_end_at,
            settings.data.delayed_access_buffer_minutes,
        )
        date_request = request.model_copy(update={"start": days[0], "window_policy": DATE_POLICY})
        limit = max(60, min(expected, explicit_limit, HARD_BAR_LIMIT))
        rows = (
            _row(
                BAR_POLICY,
                request,
                prepared,
                settings,
                settings.analysis.max_analysis_bars,
                (start,) if start else (),
            ),
            _row(DATE_POLICY, date_request, prepared, settings, limit, days),
        )
        fixed = rows[0]
        if stamp := fixed["window_start"]:
            calendar_start = session_date_at(source.instrument, stamp)
            calendar_end = min(days[-1], session_date_at(source.instrument, side.bar_end_at))
            calendar = load_calendar(
                source.instrument, calendar_start, calendar_end, clip_to_coverage=True
            )
            fixed_days = tuple(
                day for day in calendar.dates if calendar_start <= day <= calendar_end
            )
            fixed["coverage"], fixed["scheduled_slots"], fixed["complete_covered_dates"] = (
                _coverage(
                    source,
                    fixed_days,
                    cutoff,
                    receipt,
                    side.bar_end_at,
                    settings.data.delayed_access_buffer_minutes,
                    first_slot=stamp,
                )
            )
        else:
            fixed["coverage"], fixed["scheduled_slots"], fixed["complete_covered_dates"] = (), 0, 0
        totals = Counter()
        for day in coverage:
            totals.update(day["counts"])
        sides.append(
            {
                "snapshot_id": side.source.snapshot_id,
                "session_profile": source.provenance.session_profile,
                "equity_scope": "EXTENDED"
                if source.instrument.us_equity_calendar
                else "REGULAR"
                if source.instrument.us_session_profile is None
                else "OTHER",
                "calendar_version": source.provenance.calendar_version,
                "price_coordinate": source.provenance.price_coordinate_id,
                "bar_end_at": side.bar_end_at,
                "effective_receipt_cutoff": receipt,
                "physical_first_date": side.archive_from,
                "coverage": coverage,
                "scheduled_slots": expected,
                "complete_covered_dates": complete,
                "totals": dict(totals),
                "rows": rows,
            }
        )
    basis = (
        _price_basis(*prepared_inputs)
        if all(prepared_inputs)
        else {"status": "PRICE_BASIS_UNVERIFIED", "shared_range_bars": 0}
    )
    left_row, right_row = (side["rows"][1] for side in sides)
    date_pairs = tuple(zip(*(s["coverage"] for s in sides), strict=True))
    common_dates = sum(a["complete_coverage"] and b["complete_coverage"] for a, b in date_pairs)
    closed_dates = sum(
        "COMPLETE" in states
        and not states & {"NOT_OPEN", "IN_PROGRESS"}
        and not any(row["counts"].get("NOT_DUE") for row in (a, b))
        for a, b in date_pairs
        if (states := {a["phase_of_day"], b["phase_of_day"]})
    )
    same_scope = sides[0]["session_profile"] == sides[1]["session_profile"]
    reasons = []
    if common_dates < closed_dates or not closed_dates:
        reasons.append("INSUFFICIENT_COMMON_HISTORY")
    if any(
        row["calendar"] == "UNVERIFIED"
        or sum(
            row["counts"].get(state, 0)
            for state in ("PRICED", "VERIFIED_NO_TRADE", "HALTED", "NOT_DUE")
        )
        != row["scheduled_slots"]
        for side in sides
        for row in side["coverage"]
    ):
        reasons.append("DUE_SLOT_EVIDENCE_INCOMPLETE")
    if same_scope and any(
        left_row[key] != right_row[key] for key in ("window_start", "window_end", "window_prices")
    ):
        reasons.append("PRICE_WINDOW_MISMATCH")
    if basis["status"] != "SHARED_OHLC_VERIFIED":
        reasons.append(basis["status"])
    if sides[0]["effective_receipt_cutoff"] != sides[1]["effective_receipt_cutoff"]:
        reasons.append("RECEIPT_CLOCK_MISMATCH")
    if any(row["price_bars_trimmed_by_cap"] for row in (left_row, right_row)):
        reasons.append("DATE_WINDOW_BAR_CAP")
    comparisons = []
    for left_policy, right_policy in zip(*(side["rows"] for side in sides), strict=True):
        lhs, rhs = (row["decision"]["ranked"] for row in (left_policy, right_policy))
        comparisons.append(
            {
                "policy": left_policy["policy"],
                "same_signal_raw_bar": (
                    left_policy["signal_raw_bar_id"] == right_policy["signal_raw_bar_id"]
                    if left_policy["signal_raw_bar_id"] and right_policy["signal_raw_bar_id"]
                    else None
                ),
                "same_ranked_witnesses": lhs == rhs if lhs and rhs and not reasons else None,
                "rank_availability": [
                    {
                        "rank": rank,
                        "left_available": len(lhs) >= rank,
                        "right_available": len(rhs) >= rank,
                    }
                    for rank in range(1, 4)
                ],
            }
        )
    return {
        "version": DATE_POLICY,
        "market_cutoff": cutoff,
        "evidence_cutoff": received_by,
        "clock": (
            "MIXED_CLOCKS"
            if sides[0]["effective_receipt_cutoff"] != sides[1]["effective_receipt_cutoff"]
            else "RECORDED_RECEIPTS"
            if sides[0]["effective_receipt_cutoff"] is not None
            else "NOMINAL_AVAILABILITY"
        ),
        "requested_dates": count,
        "date_labels": days,
        "common_complete_dates": common_dates,
        "closed_dates_to_compare": closed_dates,
        "configured_display_depth": display_limit,
        "comparison_ranks_examined": 3,
        "candidate_budget": settings.search.max_expansions,
        "equal_date_cap": explicit_limit,
        "price_basis": basis,
        "pair_state": "NOT_COMPARABLE" if reasons else "COMPARABLE",
        "reasons": reasons,
        "rank_comparisons": comparisons,
        "sides": sides,
    }
