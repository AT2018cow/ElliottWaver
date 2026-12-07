"""Offline decision grid and outcome evaluation for briefs."""

from __future__ import annotations

import hashlib
import json
import re
import statistics
from collections import Counter
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

from elliottwaver.brief import BriefRun, build_brief, compare_decisions
from elliottwaver.config import Settings
from elliottwaver.data.adjustment import provider_price_scale
from elliottwaver.data.calendar import load_calendar, session_date_at, session_label_cutoff
from elliottwaver.data.periods import as_weekly, sina_auction_empty, uses_sparse_sina_auction
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.zigzag import extract
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation.events import EVENT_SPECS, INTRADAY_EVENTS
from elliottwaver.evaluation.features import (
    FEATURE_VERSION,
    INTRADAY_FEATURE_VERSIONS,
    SUPPORTED_FEATURE_VERSIONS,
    candidate_features,
    decision_features,
    feature_version_matches_engine,
    intraday_outlook_features,
    outlook_features,
)
from elliottwaver.evaluation.forward import (
    LiveReport,
    live_receipt_key,
    live_reports,
    matches_issued_analysis,
)
from elliottwaver.evaluation.outcomes import (
    OutcomeWindow,
    close_band,
    evaluate_outlook_event,
    first_touch,
    intraday_outlook_window,
    live_legacy_window,
    outcome_window,
    outlook_window,
    period_dates,
)
from elliottwaver.evaluation.session_grid import SessionEvidence, calendar_slots
from elliottwaver.forecast import (
    ModelRegistry,
    forecasts_for_brief,
    load_model,
    validate_approval_time,
)
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.outlook import OutlookCase, OutlookPeriod
from elliottwaver.service import engine_rules_version
from elliottwaver.timeframes import TIMEFRAMES
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest

SUPPORTED_EVENTS = set(EVENT_SPECS)
DAILY_EVENTS = {event_id for event_id, spec in EVENT_SPECS.items() if spec.timeframe == "1d"}
WEEKLY_EVENTS = {event_id for event_id, spec in EVENT_SPECS.items() if spec.timeframe == "1w"}
CLEAR_EVENTS = {"TARGET_FIRST", "INVALIDATED_FIRST", "CONFIRMED_FIRST", "EXPIRED"}
EVENT_SUCCESS = {
    event_id: (spec.success_label, spec.scored_states)
    for event_id, spec in EVENT_SPECS.items()
    if spec.scope == "CARD"
}
INTRADAY_EVENT_IDS = {event for pair in INTRADAY_EVENTS.values() for event in pair}
_FORWARD_STATUS = "SEALED_FORWARD_HOLDOUT"
_RECEIPT_EVIDENCE = "VERIFIED_ISSUANCE_RECEIPTS"
_FROZEN_EVIDENCE = "FROZEN_DATA_REPLAY"
_FROZEN_DIAGNOSTIC = "FROZEN_DIAGNOSTIC"
_SESSION_SCOPE_KEYS = (
    "profile",
    "instrument_id",
    "feed",
    "adjustment",
    "calendar_version",
    "nominal_delay_minutes",
)


def _evaluation_plan(protocol: dict, *, frozen_diagnostic: bool) -> tuple[dict, str]:
    """Separate the requested forward grid from its effective evaluation mode."""
    sealed = protocol.get("data_status") == _FORWARD_STATUS
    if frozen_diagnostic:
        if not sealed:
            raise InputError("Frozen diagnostic requires a sealed forward holdout protocol")
        return {**protocol, "data_status": _FROZEN_DIAGNOSTIC}, _FROZEN_DIAGNOSTIC
    if protocol.get("data_status") == _FROZEN_DIAGNOSTIC:
        raise InputError("Use the original sealed protocol with --frozen-diagnostic")
    return protocol, _RECEIPT_EVIDENCE if sealed else _FROZEN_EVIDENCE


def _receipt_count(rows, *, allow_zero: bool = False) -> int:
    count = 0
    for row in rows:
        if row.get("mode") != "LIVE":
            if row.get("analyzable") or row.get("issued_brief_digest"):
                raise InputError("Forward evaluation contains a decision without a live receipt")
            continue
        if not all(
            row.get(key)
            for key in (
                "decision_id",
                "issued_brief_digest",
                "issued_source_snapshot_id",
                "issued_readable_at",
            )
        ):
            raise InputError("Forward evaluation contains an incomplete issuance receipt")
        count += 1
    if not count and not allow_zero:
        raise InputError("Forward evaluation has no matched live decision receipts")
    return count


def _scoped_only(protocol: dict) -> bool:
    return bool(protocol["samples"]) and all("session_scope" in row for row in protocol["samples"])


def _parse_cutoff(value: str | None) -> date | datetime | None:
    if not value:
        return None
    text = str(value)
    if "T" in text:
        cutoff = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if cutoff.utcoffset() is None:
            raise InputError("Exact outcome_as_of must include a timezone")
        return cutoff
    return date.fromisoformat(text)


def _load_protocol(path: Path) -> dict:
    try:
        protocol = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise InputError(f"Invalid protocol: {exc}") from exc
    for key in ("protocol_version", "samples", "grid", "events"):
        if key not in protocol:
            raise InputError(f"Protocol is missing {key}")
    if protocol["protocol_version"] != "1":
        raise InputError("Unsupported protocol_version")
    if "protocol_id" in protocol and (
        not isinstance(protocol["protocol_id"], str) or not protocol["protocol_id"].strip()
    ):
        raise InputError("protocol_id must be a non-empty string")
    feature_version = str(protocol.get("feature_version", FEATURE_VERSION))
    if feature_version not in SUPPORTED_FEATURE_VERSIONS:
        raise InputError("Unsupported feature_version")
    engine = engine_rules_version(Settings(**protocol.get("settings", {})))
    if not feature_version_matches_engine(feature_version, engine):
        raise InputError("Evaluation feature version does not match the engine")
    if not protocol["samples"]:
        raise InputError("Protocol has no samples")
    for sample in protocol["samples"]:
        for key in ("symbol", "asset_type", "source_timeframe", "snapshot_id"):
            if key not in sample:
                raise InputError(f"Protocol sample is missing {key}")
        if not re.fullmatch(r"[a-f0-9]{64}", sample["snapshot_id"]):
            raise InputError(f"Invalid snapshot_id for {sample['symbol']}")
        if sample["source_timeframe"] not in TIMEFRAMES:
            raise InputError(f"Unsupported source_timeframe for {sample['symbol']}")
        if "session_scope" in sample:
            scope = sample["session_scope"]
            if (
                not isinstance(scope, dict)
                or set(scope) != set(_SESSION_SCOPE_KEYS)
                or any(
                    not isinstance(scope[key], str) or not scope[key]
                    for key in _SESSION_SCOPE_KEYS[:-1]
                )
                or type(scope["nominal_delay_minutes"]) is not int
                or not 0 <= scope["nominal_delay_minutes"] <= 120
                or not scope["calendar_version"].startswith(f"{scope['profile']}/")
            ):
                raise InputError(f"Invalid session_scope for {sample['symbol']}")
    if set(protocol["events"]) - SUPPORTED_EVENTS:
        raise InputError("Protocol contains unsupported events")
    grid = protocol["grid"]
    if grid.get("cadence") not in {"EVERY_SESSION", "LAST_SESSION_OF_WEEK", "EVERY_BAR"}:
        raise InputError("Unsupported grid cadence")
    start, end = (date.fromisoformat(grid[key]) for key in ("start", "end"))
    if start > end:
        raise InputError("Grid start follows end")
    if grid.get("cadence") == "EVERY_BAR":
        if int(grid.get("step", 1)) < 1:
            raise InputError("Grid step must be positive")
    if grid.get("outcome_as_of"):
        _parse_cutoff(grid["outcome_as_of"])
    for sample in protocol["samples"]:
        if "session_scope" not in sample:
            continue
        expected_cadence = {
            "1d": "EVERY_SESSION",
            "1w": "LAST_SESSION_OF_WEEK",
        }.get(sample["source_timeframe"], "EVERY_BAR")
        if grid["cadence"] != expected_cadence:
            raise InputError(
                f"Scoped {sample['source_timeframe']} evaluation requires {expected_cadence}"
            )
        if protocol.get("data_status") == _FORWARD_STATUS:
            grace = grid.get("receipt_grace_minutes")
            if (
                type(grace) is not int
                or not 0 <= grace <= 1440
                or not isinstance(_parse_cutoff(grid.get("outcome_as_of")), datetime)
            ):
                raise InputError(
                    "Scoped forward grid requires receipt_grace_minutes and exact outcome_as_of"
                )
    if "splits" in protocol:
        split_windows(protocol)
    return protocol


def split_windows(protocol: dict) -> dict[str, tuple[date, date]]:
    windows = {
        name: tuple(date.fromisoformat(protocol["splits"][name][key]) for key in ("start", "end"))
        for name in ("train", "calibration", "test")
    }
    previous_end = date.min
    for start, end in windows.values():
        if not previous_end < start <= end:
            raise InputError("Train, calibration and test must be ordered and disjoint")
        previous_end = end
    return windows


def _decision_bars(bundle: MarketDataBundle, grid: dict, timeframe: str):
    start, end = (date.fromisoformat(grid[key]) for key in ("start", "end"))
    if timeframe.endswith("m"):
        bars = [bar for bar in bundle.bars if start <= bar.session_date <= end]
        if grid.get("cadence") == "EVERY_BAR":
            step = int(grid.get("step", 1))
            sparse = uses_sparse_sina_auction(bundle.instrument, timeframe, bundle.provenance.feed)
            schedule = [
                opened
                for opened in bundle.expected_bar_starts
                if start <= session_date_at(bundle.instrument, opened) <= end
                and not (sparse and sina_auction_empty(opened))
            ]
            observed = {bar.start_at: bar for bar in bars}
            return [(opened, observed.get(opened)) for opened in schedule[::step]]
        by_date = {bar.session_date: bar for bar in bars}
        return [(day, by_date[day]) for day in sorted(by_date)]
    sessions = bundle.sessions
    if sessions and (start < sessions[0] or end > sessions[-1]):
        if bundle.provenance.provider != "synthetic_demo":
            calendar = load_calendar(bundle.instrument, start, end)
            sessions = tuple(sorted(set(sessions) | set(calendar.dates)))
    dates = period_dates(
        sessions,
        weekly=timeframe == "1w" or grid["cadence"] == "LAST_SESSION_OF_WEEK",
        week_start=bundle.instrument.week_start,
    )
    by_date = {bar.session_date: bar for bar in bundle.bars}
    return [(day, by_date.get(day)) for day in dates if start <= day <= end]


def _scoped_source_matches(source: MarketDataBundle, scope: dict) -> bool:
    return (
        source.instrument.identity_verified
        and source.instrument.scoped_us_calendar == scope["profile"]
        and source.instrument.instrument_id == scope["instrument_id"]
        and source.provenance.feed == scope["feed"]
        and source.provenance.adjustment == scope["adjustment"]
        and source.provenance.nominal_session_delay_minutes == scope["nominal_delay_minutes"]
    )


def _scoped_decision_bars(bundle, grid, scope, *, live):
    start, end = (date.fromisoformat(grid[key]) for key in ("start", "end"))
    calendar = load_calendar(bundle.instrument, start, end)
    if calendar.version != scope["calendar_version"]:
        raise InputError("Scoped decision grid calendar differs from the registered schedule")
    evidence = SessionEvidence(bundle)
    outcome_cutoff = _parse_cutoff(grid.get("outcome_as_of"))
    if isinstance(outcome_cutoff, date) and not isinstance(outcome_cutoff, datetime):
        outcome_cutoff = session_label_cutoff(
            bundle.instrument, outcome_cutoff, scope["nominal_delay_minutes"]
        )
    received_by = outcome_cutoff if live else None
    ordinal = 0
    for slot in calendar_slots(
        calendar,
        start,
        end,
        bundle.timeframe,
        scope["nominal_delay_minutes"],
        week_start=bundle.instrument.week_start,
    ):
        if slot.verified:
            sampled = ordinal % int(grid.get("step", 1)) == 0
            ordinal += 1
            if not sampled:
                continue
        seen = evidence.observe(slot, market_by=outcome_cutoff, received_by=received_by)
        marker = slot.start if bundle.timeframe.endswith("m") and slot.verified else slot.day
        yield marker, seen.analysis, slot, seen


def _confirmation_index(bars, pivot) -> int | None:
    if pivot.confirmed_at is None:
        return None
    for index, bar in enumerate(bars):
        if bar.usable_at >= pivot.confirmed_at:
            return index
    return None


def _confirmed_pivots(
    bars, raw_bars, atr, scales, tick_size, *, classical=False, live=False
) -> list[dict]:
    rows = []
    positions = {bar.bar_id: index for index, bar in enumerate(bars)} if classical else {}
    for scale in scales:
        zigzag = extract(
            bars,
            atr,
            scale,
            tick_size,
            prefix_availability=classical,
            receipt_bars=raw_bars if classical and live else None,
        )
        for pivot in zigzag.confirmed:
            confirm_index = (
                positions.get(pivot.confirmed_bar_id)
                if classical
                else _confirmation_index(bars, pivot)
            )
            raw_bar = raw_bars[pivot.index] if 0 <= pivot.index < len(raw_bars) else None
            raw_id = raw_bar.bar_id if raw_bar is not None else pivot.extreme_bar_id
            raw_price = pivot.price
            if raw_bar is not None:
                raw_price = raw_bar.high if pivot.kind == "HIGH" else raw_bar.low
            rows.append(
                {
                    "pivot_key": digest([raw_id, pivot.kind, str(scale)])[:24],
                    "pivot_id": pivot.pivot_id,
                    "scale": str(scale),
                    "state": pivot.state,
                    "kind": pivot.kind,
                    "index": pivot.index,
                    "extreme_date": pivot.extreme_at.date().isoformat(),
                    "confirmed_at": (
                        pivot.confirmed_at.isoformat() if pivot.confirmed_at else None
                    ),
                    "bars_to_confirm": (
                        None if confirm_index is None else max(0, confirm_index - pivot.index)
                    ),
                    "price": pivot.price,
                    "raw_price": raw_price,
                    **(
                        {"raw_confirmation_bar_id": raw_bars[confirm_index].bar_id}
                        if classical and confirm_index is not None
                        else {}
                    ),
                }
            )
    return rows


def _pivot_rewrite_counts(previous: list[dict], current: list[dict]) -> tuple[int, int]:
    previous_map = {pivot["pivot_key"]: pivot for pivot in previous}
    current_map = {pivot["pivot_key"]: pivot for pivot in current}
    removed = set(previous_map) - set(current_map)
    changed = {
        pivot_key
        for pivot_key in set(previous_map) & set(current_map)
        if (
            previous_map[pivot_key]["raw_price"],
            previous_map[pivot_key]["extreme_date"],
        )
        != (
            current_map[pivot_key]["raw_price"],
            current_map[pivot_key]["extreme_date"],
        )
    }
    return len(removed) + len(changed), len(set(current_map) - set(previous_map))


def _distribution(values: list[int]) -> dict:
    if not values:
        return {"count": 0, "mean": None, "median": None, "p90": None, "max": None}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "mean": statistics.mean(ordered),
        "median": statistics.median(ordered),
        "p90": ordered[int(0.9 * (len(ordered) - 1))],
        "max": ordered[-1],
    }


def _structure_stats(decisions: list[dict]) -> dict:
    analyzable = [row for row in decisions if row["analyzable"]]
    with_primary = [row for row in analyzable if row.get("first_structure_key")]
    comparable = [row for row in decisions if row.get("primary_switch") is not None]
    switches = sum(bool(row["primary_switch"]) for row in comparable)
    rewrite_pairs = [row for row in decisions if row.get("pivot_rewrite_count") is not None]
    rewrites = sum(int(row["pivot_rewrite_count"]) for row in rewrite_pairs)
    pairs_with_rewrite = sum(1 for row in rewrite_pairs if int(row["pivot_rewrite_count"]) > 0)
    new_pivots = sum(int(row.get("pivot_new_count") or 0) for row in rewrite_pairs)
    unique_pivots: dict[str, dict] = {}
    for row in decisions:
        pivots = row.get("new_pivots")
        if pivots is None:
            pivots = row.get("confirmed_pivots", [])
        for pivot in pivots:
            key = pivot.get("pivot_key") or pivot.get("pivot_id")
            if key is not None:
                unique_pivots.setdefault(key, pivot)
    delays = [
        pivot["bars_to_confirm"]
        for pivot in unique_pivots.values()
        if pivot.get("bars_to_confirm") is not None
    ]
    delays_by_scale: dict[str, list[int]] = {}
    for pivot in unique_pivots.values():
        if pivot.get("bars_to_confirm") is None:
            continue
        delays_by_scale.setdefault(pivot["scale"], []).append(pivot["bars_to_confirm"])
    return {
        "confirmed_pivots": len(unique_pivots),
        "confirmed_pivot_observations": sum(
            int(
                row.get(
                    "confirmed_pivot_count",
                    len(row.get("confirmed_pivots", [])),
                )
            )
            for row in decisions
        ),
        "pivot_rewrite_pairs": len(rewrite_pairs),
        "pivot_rewrites": rewrites,
        "pivot_rewrites_per_pair": (rewrites / len(rewrite_pairs) if rewrite_pairs else None),
        "pivot_rewrite_rate": (pairs_with_rewrite / len(rewrite_pairs) if rewrite_pairs else None),
        "new_pivots": new_pivots,
        "confirmation_delay": _distribution(delays),
        "confirmation_delay_by_scale": {
            scale: _distribution(values) for scale, values in sorted(delays_by_scale.items())
        },
        "signals": len(with_primary),
        "prediction_coverage": len(with_primary) / len(analyzable) if analyzable else None,
        "no_signal": len(analyzable) - len(with_primary),
        "primary_switches": switches,
        "comparable_primary_pairs": len(comparable),
        "primary_switch_rate": switches / len(comparable) if comparable else None,
        "search_truncated": sum(bool(row.get("search_truncated")) for row in decisions),
        "hierarchical": {
            "decisions": sum(1 for row in analyzable if row.get("first_structure_status")),
            "verified_primary": sum(
                row.get("first_structure_status") == "VERIFIED" for row in analyzable
            ),
            "statuses": dict(
                Counter(
                    row.get("first_structure_status")
                    for row in analyzable
                    if row.get("first_structure_status")
                )
            ),
            "verified_depth": _distribution(
                [
                    int(row["first_structure_verified_depth"])
                    for row in analyzable
                    if row.get("first_structure_verified_depth") is not None
                ]
            ),
        },
    }


def _window_source_hash(
    window, outcome, *, close_horizon: int | None = None, bind_slots: bool = False
) -> str:
    if close_horizon is not None:
        used = (window.close_bar(close_horizon),) if outcome.value is not None else ()
    else:
        used = window.observed_bars(outcome)
    prefix = [
        bar.model_dump(mode="json", exclude={"observed_at"}) for bar in used if bar is not None
    ]
    if not bind_slots:
        return digest(prefix)
    return digest(
        {
            "outcome_prefix": prefix,
            "slot_starts": window.period_starts,
            "slot_ends": window.period_ends,
            "raw_ids": window.source_bar_ids,
            "price_available_at": [
                bar.usable_at if bar is not None else None for bar in window.bars
            ],
            "no_trade_receipts": window.no_trade_receipts,
            "no_trade_visible_at": window.no_trade_visible_at,
            "halt_receipts": window.halt_receipts,
        }
    )


def _complete_label_clock(window: OutcomeWindow, horizon: int, *, known_empty: bool = False):
    if len(window.bars) != horizon:
        return None
    times = []
    for i, bar in enumerate(window.bars):
        if bar is not None:
            times.append(bar.usable_at)
        elif (
            known_empty and window.no_trade_visible_at and window.no_trade_visible_at[i] is not None
        ):
            times.append(window.no_trade_visible_at[i])
        else:
            return None
    if window.period_ends:
        times.append(window.period_ends[-1])
    return max(times).isoformat()


def _event_rows(
    protocol,
    decision,
    source,
    prepared,
    qualified,
    atr,
    *,
    price_scale=1.0,
    issued: LiveReport | None = None,
):
    rows = []
    legacy_windows: dict[int, OutcomeWindow] = {}
    feature_version = str(protocol.get("feature_version", FEATURE_VERSION))
    outlook = decision.get("outlook") or {}
    frozen_periods = tuple(
        OutlookPeriod.model_validate(period) for period in (outlook.get("periods") or ())
    )
    has_condition_audit = any(
        case.get("condition_audit_version") for case in outlook.get("cases", ())
    )
    intraday = prepared.timeframe.endswith("m")
    allowed = (
        set(INTRADAY_EVENTS[prepared.timeframe])
        if intraday
        else DAILY_EVENTS
        if prepared.timeframe == "1d"
        else WEEKLY_EVENTS
    )
    for event_id in protocol["events"]:
        if event_id not in allowed:
            continue
        spec = EVENT_SPECS[event_id]
        horizon = spec.horizon
        cutoff = _parse_cutoff(protocol["grid"].get("outcome_as_of"))
        frozen_event = event_id == "CLOSE_BAND_2W_V1" or spec.outlook
        if frozen_event and (outlook.get("status") != "AVAILABLE" or not frozen_periods):
            continue
        if frozen_event and frozen_periods:
            if intraday:
                window = intraday_outlook_window(
                    source,
                    prepared.bars[-1].session_date,
                    frozen_periods,
                    horizon,
                    issuance_factors=prepared.factors,
                    outcome_as_of=cutoff,
                    price_scale=price_scale or 1.0,
                    require_actual_receipt=decision.get("mode") == "LIVE",
                )
            else:
                audit_conditions = spec.outlook and has_condition_audit
                window = outlook_window(
                    source,
                    prepared.bars[-1].session_date,
                    frozen_periods,
                    horizon,
                    issuance_factors=prepared.factors,
                    outcome_as_of=cutoff,
                    price_scale=price_scale or 1.0,
                    audit_conditions=audit_conditions,
                    require_actual_receipt=(audit_conditions or cutoff is not None)
                    and decision.get("mode") == "LIVE",
                )
        elif decision.get("mode") == "LIVE" or source.instrument.scoped_us_calendar:
            if horizon not in legacy_windows:
                is_live = decision.get("mode") == "LIVE"
                legacy_windows[horizon] = live_legacy_window(
                    source,
                    prepared.bars[-1].session_date,
                    horizon,
                    readable_at=(
                        issued.readable_at
                        if issued is not None
                        else _parse_cutoff(outlook.get("issued_at"))
                    ),
                    issuance_dates=(
                        issued.brief.outcome_dates
                        if issued is not None
                        else tuple(
                            date.fromisoformat(day) for day in decision.get("outcome_dates", ())
                        )
                    ),
                    issuance_factors=prepared.factors,
                    outcome_as_of=cutoff,
                    price_scale=price_scale or 1.0,
                    require_actual_receipt=is_live,
                )
            window = legacy_windows[horizon]
        else:
            window = outcome_window(
                source,
                prepared.bars[-1].session_date,
                horizon,
                outcome_as_of=cutoff,
            )
        if price_scale is None:
            window = replace(
                window,
                bars=(None,) * len(window.dates),
                closing_bars=(None,) * len(window.dates),
                source_bar_ids=(),
                no_trade_receipts=(),
                no_trade_visible_at=(),
                halt_receipts=(),
                price_basis_unverified=True,
            )
        current = prepared.bars[-1].close
        is_close = event_id.startswith("CLOSE_BAND_")
        targets = [(0, None)] if is_close else enumerate(qualified, 1)
        due_date = window.dates[-1] if len(window.dates) == horizon else None
        due_at = (
            window.period_ends[-1].isoformat()
            if window.period_ends and len(window.period_ends) == horizon
            else None
        )
        due_bar = (
            window.close_bar(horizon)
            if is_close
            else (window.bars[horizon - 1] if due_date is not None else None)
        )
        label_available_at = due_bar.usable_at.isoformat() if due_bar is not None else None
        if (
            intraday
            or (spec.outlook and has_condition_audit)
            or (decision.get("mode") == "LIVE" and not frozen_event)
        ):
            # A typed window is mature only once its entire prefix is observable.
            label_available_at = _complete_label_clock(window, horizon)
        if spec.outlook:
            outlook = decision.get("outlook") or {}
            by_id = {scenario.scenario_id: scenario for scenario in qualified}
            for case_data in outlook.get("cases", []):
                case = OutlookCase.model_validate(case_data)
                outcome = evaluate_outlook_event(spec, case, window)
                scoped_intraday = intraday and source.instrument.scoped_us_calendar is not None
                case_label_at = (
                    _complete_label_clock(window, horizon, known_empty=True)
                    if scoped_intraday and spec.label(outcome.status) is not None
                    else label_available_at
                )
                scenario = by_id.get(case.scenario_id)
                features = None
                if scenario is not None:
                    features = candidate_features(
                        scenario,
                        current,
                        atr,
                        rank=("PRIMARY", "ALTERNATE_1", "ALTERNATE_2").index(case.slot) + 1,
                        feature_version=feature_version,
                    )
                    features.update(
                        outlook_features(
                            case,
                            scenario,
                            current,
                            atr,
                            wave_relations=decision.get("wave_relations", ()),
                            window_state=(decision.get("window_comparison") or {}).get("state"),
                        )
                    )
                    if intraday and feature_version in INTRADAY_FEATURE_VERSIONS:
                        features.update(
                            intraday_outlook_features(
                                case,
                                current,
                                atr,
                                prepared,
                                decision["price_coordinate_id"],
                                decision.get("cross_timeframe"),
                            )
                        )
                rows.append(
                    {
                        "decision_id": decision["decision_id"],
                        "symbol": decision["symbol"],
                        "as_of": decision["as_of"],
                        "event_id": event_id,
                        "horizon": horizon,
                        "horizon_unit": spec.unit,
                        "due_date": str(due_date) if due_date is not None else None,
                        "due_at": due_at,
                        "label_available_at": case_label_at,
                        "candidate_key": case.scenario_id,
                        "structure_key": case.structure_key,
                        "slot": case.slot,
                        "outlook_version": outlook.get("version"),
                        "event_state": next(
                            (item.state for item in case.events if item.event_id == event_id),
                            "UNDEFINED",
                        ),
                        "reason": next(
                            (item.reason for item in case.events if item.event_id == event_id),
                            None,
                        ),
                        "status": outcome.status,
                        "session": str(outcome.session) if outcome.session else None,
                        "trigger_start_at": outcome.start_at.isoformat()
                        if outcome.start_at
                        else None,
                        "trigger_end_at": outcome.end_at.isoformat() if outcome.end_at else None,
                        "trigger_bar_id": outcome.bar_id,
                        "value": outcome.value,
                        "triggers": list(outcome.evidence),
                        **(
                            {"condition_audit": outcome.condition_audit.model_dump(mode="json")}
                            if outcome.condition_audit is not None
                            else {}
                        ),
                        "period_sessions": [list(item) for item in window.period_sessions],
                        "period_starts": [item.isoformat() for item in window.period_starts],
                        "period_ends": [item.isoformat() for item in window.period_ends],
                        "source_hash": _window_source_hash(
                            window, outcome, bind_slots=scoped_intraday
                        ),
                        "features": features,
                    }
                )
            continue
        for rank, scenario in targets:
            outcome = (
                close_band(window, current, atr, horizon)
                if is_close
                else first_touch(
                    scenario, window, horizon, confirmation=event_id.startswith("CONFIRM_")
                )
            )
            rows.append(
                {
                    "decision_id": decision["decision_id"],
                    "symbol": decision["symbol"],
                    "as_of": decision["as_of"],
                    "event_id": event_id,
                    "horizon": horizon,
                    "horizon_unit": spec.unit,
                    "due_date": str(due_date) if due_date is not None else None,
                    "due_at": due_at,
                    "label_available_at": label_available_at,
                    "candidate_key": scenario.scenario_id if scenario else None,
                    "status": outcome.status,
                    "session": str(outcome.session) if outcome.session else None,
                    "trigger_start_at": outcome.start_at.isoformat() if outcome.start_at else None,
                    "trigger_end_at": outcome.end_at.isoformat() if outcome.end_at else None,
                    "trigger_bar_id": outcome.bar_id,
                    "value": outcome.value,
                    "triggers": list(outcome.evidence),
                    "period_sessions": [list(item) for item in window.period_sessions],
                    "period_starts": [item.isoformat() for item in window.period_starts],
                    "period_ends": [item.isoformat() for item in window.period_ends],
                    "source_hash": _window_source_hash(
                        window, outcome, close_horizon=horizon if is_close else None
                    ),
                    "features": candidate_features(
                        scenario, current, atr, rank=rank, feature_version=feature_version
                    )
                    if scenario
                    else None,
                }
            )
    return rows


def _event_stats(events: list[dict], analyzable: int) -> dict[str, dict]:
    output = {}
    for event_id in sorted({row["event_id"] for row in events}):
        subset = [row for row in events if row["event_id"] == event_id]
        statuses = Counter(row["status"] for row in subset)
        success_status, clear_statuses = EVENT_SUCCESS.get(event_id, (None, set()))
        success = statuses[success_status] if success_status is not None else 0
        clear = sum(statuses[status] for status in (clear_statuses or {"UP", "RANGE", "DOWN"}))
        decision_count = len({row["decision_id"] for row in subset})
        hit_decisions = len(
            {row["decision_id"] for row in subset if row["status"] == success_status}
        )
        output[event_id] = {
            "rows": len(subset),
            "coverage": decision_count / analyzable if analyzable else None,
            "statuses": dict(statuses),
            "status_rates": {status: count / len(subset) for status, count in statuses.items()}
            if subset
            else {},
            "success_status": success_status,
            "success_count": success,
            "target_first": success if success_status == "TARGET_FIRST" else None,
            "clear_outcomes": clear,
            "success_per_100_decisions": 100 * hit_decisions / analyzable
            if analyzable and success_status
            else None,
            "conditional_hit_rate": success / clear if clear and success_status else None,
        }
    return output


def _model_usage(decisions: list[dict]) -> dict:
    with_model = [row for row in decisions if row.get("model_id")]
    retrospective = [row for row in decisions if row.get("retrospective")]
    if not with_model:
        study_mode = "NONE"
    elif retrospective:
        study_mode = "RETROSPECTIVE"
    else:
        study_mode = "DECISION_TIME"
    return {
        "study_mode": study_mode,
        "decisions_with_model": len(with_model),
        "decisions_without_model": len(decisions) - len(with_model),
        "retrospective_decisions": len(retrospective),
        "model_ids": sorted({row["model_id"] for row in with_model if row.get("model_id")}),
    }


def _breakdown(decisions: list[dict], events: list[dict]) -> dict:
    analyzable = [row for row in decisions if row["analyzable"]]
    metrics = {
        "decisions": len(decisions),
        "analyzable": len(analyzable),
        "excluded": dict(Counter(row["status"] for row in decisions if not row["analyzable"])),
        "structure": _structure_stats(decisions),
        "model_usage": _model_usage(decisions),
        "events": _event_stats(events, len(analyzable)),
    }
    scoped = [row for row in decisions if "session_scope" in row]
    if scoped:
        by_phase = {}
        for row in scoped:
            by_phase.setdefault(row.get("grid_phase") or "UNVERIFIED", []).append(row)
        metrics["scoped_grid"] = {
            "rows": len(scoped),
            "market_evidence": dict(Counter(row["grid_signal_state"] for row in scoped)),
            "issuance": dict(
                Counter(
                    row["status"] if row["mode"] != "LIVE" else "RECEIPT_VERIFIED"
                    for row in scoped
                    if "grid_readable_by" in row or row["mode"] == "LIVE"
                )
            ),
            "by_phase": {
                phase: dict(Counter(row["grid_signal_state"] for row in rows))
                for phase, rows in sorted(by_phase.items())
            },
        }
    return metrics


def _summary(decisions: list[dict], events: list[dict]) -> dict:
    output = _breakdown(decisions, events)
    output["by_symbol"] = {}
    for symbol in sorted({row["symbol"] for row in decisions}):
        output["by_symbol"][symbol] = _breakdown(
            [row for row in decisions if row["symbol"] == symbol],
            [row for row in events if row["symbol"] == symbol],
        )
    output["by_asset_type"] = {}
    for asset_type in sorted({row["asset_type"] for row in decisions}):
        output["by_asset_type"][asset_type] = _breakdown(
            [row for row in decisions if row["asset_type"] == asset_type],
            [
                row
                for row in events
                if row["symbol"]
                in {
                    decision["symbol"]
                    for decision in decisions
                    if decision["asset_type"] == asset_type
                }
            ],
        )
    output["by_timeframe"] = {}
    for timeframe in sorted({row["timeframe"] for row in decisions}):
        output["by_timeframe"][timeframe] = _breakdown(
            [row for row in decisions if row["timeframe"] == timeframe],
            [
                row
                for row in events
                if row["decision_id"]
                in {
                    decision["decision_id"]
                    for decision in decisions
                    if decision["timeframe"] == timeframe
                }
            ],
        )
    output["by_pattern"] = {}
    by_id = {row["decision_id"]: row for row in decisions if row.get("decision_id")}
    patterns = {row.get("first_pattern") or "NONE" for row in decisions}
    patterns.update(row["features"]["pattern"] for row in events if row.get("candidate_key"))
    for pattern in sorted(patterns):
        subset = [
            row
            for row in events
            if (
                (row.get("features") or {}).get("pattern")
                or by_id[row["decision_id"]].get("first_pattern")
                or "NONE"
            )
            == pattern
        ]
        keys = {row["decision_id"] for row in subset}
        output["by_pattern"][pattern] = _breakdown(
            [
                row
                for row in decisions
                if row.get("decision_id") in keys or (row.get("first_pattern") or "NONE") == pattern
            ],
            subset,
        )
    output["by_horizon"] = {}
    for horizon in sorted({row["horizon"] for row in events}):
        subset = [row for row in events if row["horizon"] == horizon]
        output["by_horizon"][str(horizon)] = _event_stats(subset, output["analyzable"])
    return output


def evaluate_protocol(
    protocol_path: Path,
    output_dir: Path,
    *,
    model_registry: Path | None = None,
    model: Path | None = None,
    model_approved_at: str | None = None,
    issued_reports: Path | None = None,
    frozen_diagnostic: bool = False,
) -> dict:
    protocol, evidence_mode = _evaluation_plan(
        _load_protocol(protocol_path), frozen_diagnostic=frozen_diagnostic
    )
    if evidence_mode == _RECEIPT_EVIDENCE and issued_reports is None:
        raise InputError(
            "Sealed forward holdout requires --live-reports; "
            "use --frozen-diagnostic for replay without receipts"
        )
    if issued_reports is not None and evidence_mode != _RECEIPT_EVIDENCE:
        raise InputError("Live reports require a sealed forward holdout, not a frozen diagnostic")
    if issued_reports is not None and _scoped_only(protocol) and not issued_reports.is_dir():
        raise InputError(f"Live report directory does not exist: {issued_reports}")
    receipts = (
        live_reports(issued_reports, allow_empty=_scoped_only(protocol))
        if issued_reports is not None
        else None
    )
    protocol_hash = hashlib.sha256(protocol_path.read_bytes()).hexdigest()
    source_sha256 = package_source_digest()
    protocol_identity = protocol.get("protocol_id") or protocol_hash
    cache_root = Path(protocol.get("cache_root", ".cache/elliottwaver"))
    settings = Settings(**protocol.get("settings", {}))
    audit_cutoff = _parse_cutoff(protocol["grid"].get("outcome_as_of"))
    store = SnapshotStore(cache_root)
    advanced = settings.analysis.engine_profile != "classic_v4"
    forced_model = load_model(Path(model), operational=True) if model else None
    registry = ModelRegistry(Path(model_registry)) if model_registry else None
    if model_approved_at and forced_model is None:
        raise InputError("An approval date requires --model")
    try:
        forced_approved_at = (
            validate_approval_time(forced_model, model_approved_at) if model_approved_at else None
        )
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    decisions = []
    events = []
    for sample in protocol["samples"]:
        symbol = sample["symbol"]
        snapshot_id = sample["snapshot_id"]
        source_timeframe = sample.get("source_timeframe", "1d")
        if source_timeframe not in TIMEFRAMES:
            raise InputError(f"Unsupported source_timeframe for {symbol}")
        bundle = store.load(snapshot_id)
        if (
            bundle.instrument.canonical_symbol != symbol
            or bundle.instrument.asset_type != sample["asset_type"]
        ):
            raise InputError(f"Snapshot identity mismatch for {symbol}")
        scope = sample.get("session_scope")
        if bool(bundle.instrument.scoped_us_calendar) != bool(scope) or (
            scope is not None and not _scoped_source_matches(bundle, scope)
        ):
            raise InputError(f"Snapshot session scope mismatch for {symbol}")
        if scope is not None and receipts is not None and bundle.provenance.frozen_source:
            raise InputError(
                f"Scoped forward outcomes require non-frozen receipt evidence for {symbol}"
            )
        if source_timeframe == "1w":
            if bundle.timeframe == "1d":
                bundle = as_weekly(bundle)
            elif bundle.timeframe != "1w":
                raise InputError(f"Snapshot timeframe is not daily or weekly for {symbol}")
        elif bundle.timeframe != source_timeframe:
            raise InputError(
                f"{source_timeframe} evaluation requires a matching snapshot for {symbol}"
            )
        timeframe = source_timeframe
        raw_signal = {bar.start_at: bar for bar in bundle.raw_bars}
        superseded = set()
        if timeframe.endswith("m") and receipts is None and scope is None:
            next_available = None
            for bar in reversed(bundle.bars):
                paired = max(bar.usable_at, raw_signal[bar.start_at].usable_at)
                if next_available is not None and next_available <= paired:
                    superseded.add(bar.start_at)
                next_available = paired if next_available is None else min(paired, next_available)
        previous_pivots: list[dict] | None = None
        previous_decision: dict | None = None
        previous_run: BriefRun | None = None
        previous_visible_at: datetime | None = None
        grid = (
            _scoped_decision_bars(bundle, protocol["grid"], scope, live=receipts is not None)
            if scope is not None
            else (
                (day, bar, None, None)
                for day, bar in _decision_bars(bundle, protocol["grid"], timeframe)
            )
        )
        for decision_day, decision_bar, slot, slot_evidence in grid:
            available_at = (
                slot_evidence.available
                if slot_evidence is not None
                else max(decision_bar.usable_at, raw_signal[decision_bar.start_at].usable_at)
                if decision_bar is not None
                else None
            )
            signal_start = (
                (decision_bar.start_at if decision_bar is not None else decision_day)
                if timeframe.endswith("m")
                else None
            )
            decision_marker = (
                signal_start.isoformat() if isinstance(signal_start, datetime) else decision_day
            )
            session_day = (
                slot.day
                if slot is not None
                else signal_start.astimezone(ZoneInfo(bundle.instrument.timezone)).date()
                if isinstance(signal_start, datetime)
                else decision_day
            )
            decision_id = digest(
                [protocol_identity, symbol, decision_marker, timeframe, snapshot_id]
                + ([scope] if scope is not None else [])
            )[:24]
            identity = {
                "decision_id": decision_id,
                "symbol": symbol,
                "asset_type": bundle.instrument.asset_type,
                "market": bundle.instrument.market,
                "timeframe": timeframe,
                "mode": "FROZEN_DATA_REPLAY",
                "feed": bundle.provenance.feed,
                "adjustment": bundle.provenance.adjustment,
                "decision_date": str(session_day),
                "decision_at": (
                    available_at.isoformat()
                    if timeframe.endswith("m")
                    and available_at is not None
                    and decision_bar is not None
                    else None
                ),
                "source_snapshot_id": snapshot_id,
                "as_of": available_at.isoformat()
                if available_at is not None and decision_bar is not None
                else None,
            }
            if isinstance(signal_start, datetime):
                identity["last_bar_end_at"] = (
                    decision_bar.end_at.isoformat() if decision_bar else None
                )
                identity["signal_bar_start_at"] = signal_start.isoformat()
                identity["grid_signal_bar_id"] = (
                    raw_signal[signal_start].bar_id if decision_bar else None
                )
            issued = None
            if slot is not None:
                assert slot_evidence is not None and scope is not None
                identity.update(
                    session_scope=scope,
                    grid_signal_state=slot_evidence.status,
                    grid_phase=slot.phase,
                    grid_slot_start_at=slot.start.isoformat() if slot.start else None,
                    grid_slot_end_at=slot.end.isoformat() if slot.end else None,
                    grid_nominal_at=slot.nominal_at.isoformat() if slot.nominal_at else None,
                    grid_evidence_at=available_at.isoformat() if available_at else None,
                    grid_no_trade_receipt=slot_evidence.empty.receipt_sha256
                    if slot_evidence.empty
                    else None,
                )
                excluded = None
                if not slot.verified:
                    excluded = slot_evidence.status
                elif receipts is None:
                    if slot_evidence.status != "PRICED":
                        excluded = slot_evidence.status
                else:
                    assert slot.nominal_at is not None and isinstance(audit_cutoff, datetime)
                    deadline = slot.nominal_at + timedelta(
                        minutes=protocol["grid"]["receipt_grace_minutes"]
                    )
                    identity["grid_readable_by"] = deadline.isoformat()
                    issued = receipts.get(
                        live_receipt_key(symbol, timeframe, slot.day, slot.end, session_scope=scope)
                    )
                    if issued is None or issued.readable_at > audit_cutoff:
                        excluded = (
                            "ISSUANCE_MISSED" if deadline <= audit_cutoff else "ISSUANCE_PENDING"
                        )
                    elif issued.readable_at > deadline:
                        identity["late_brief_digest"] = issued.brief.brief_digest
                        identity["late_readable_at"] = issued.readable_at.isoformat()
                        excluded = "ISSUANCE_LATE"
                    elif issued.readable_at < slot.nominal_at:
                        raise InputError(
                            f"Live receipt precedes its registered slot for {symbol} at {decision_marker}"
                        )
                if excluded is not None:
                    decisions.append(
                        {**identity, "status": excluded, "analyzable": False, "features": None}
                    )
                    if excluded != "VERIFIED_NO_TRADE":
                        previous_pivots = previous_decision = None
                    continue
            if decision_bar is not None and decision_bar.start_at in superseded:
                decisions.append(
                    {
                        **identity,
                        "status": "SUPERSEDED",
                        "analyzable": False,
                        "error": "A later interval was already usable",
                        "features": None,
                    }
                )
                continue
            if slot is None and decision_bar is None:
                decisions.append(
                    {
                        **identity,
                        "status": "INPUT_UNAVAILABLE",
                        "analyzable": False,
                        "error": "Missing scheduled bar",
                        "features": None,
                    }
                )
                previous_pivots = previous_decision = None
                continue
            if slot is None:
                issued = (
                    receipts.get(
                        live_receipt_key(
                            symbol, timeframe, decision_bar.session_date, decision_bar.end_at
                        )
                    )
                    if receipts
                    else None
                )
            receipt = issued.brief if issued is not None else None
            if receipts is not None and receipt is None:
                raise InputError(f"No live decision receipt for {symbol} at {decision_marker}")
            issue_source = store.load(receipt.source_snapshot_id) if receipt is not None else bundle
            decision_cutoff = receipt.as_of if receipt is not None else available_at
            if slot is not None and issued is not None:
                assert scope is not None and receipt is not None
                if timeframe == "1w" and issue_source.timeframe == "1d":
                    issue_source = as_weekly(issue_source)
                if issue_source.provenance.frozen_source or not _scoped_source_matches(
                    issue_source, scope
                ):
                    raise InputError(
                        f"Live issuance source is not the registered series for {symbol}"
                    )
                seen_at_issue = SessionEvidence(issue_source).observe(
                    slot,
                    market_by=receipt.as_of,
                    received_by=receipt.evidence_as_of or receipt.as_of,
                )
                if (
                    seen_at_issue.raw is None
                    or receipt.last_bar_end_at != slot.end
                    or issued.readable_at < (receipt.evidence_as_of or receipt.as_of)
                ):
                    raise InputError(
                        f"Live receipt lacks exact slot evidence for {symbol} at {decision_marker}"
                    )
            request = AnalysisRequest(
                symbol=symbol,
                as_of=decision_cutoff,
                evidence_as_of=receipt.evidence_as_of if receipt is not None else None,
                end=session_day if receipt is None else None,
                bar_end_at=(slot.end if slot else decision_bar.end_at)
                if timeframe.endswith("m")
                else None,
                mode="LIVE" if receipt is not None else "FROZEN_DATA_REPLAY",
                timeframe=timeframe,
                allow_gaps=protocol.get("allow_gaps", False),
            )
            if previous_run is not None and slot is not None:
                knowledge_at = issued.readable_at if issued else request.as_of
                previous_known = previous_visible_at or previous_run.brief.as_of
                if previous_known >= knowledge_at:
                    # Slot order is not a receipt order. Don't show knowledge from
                    # a preceding physical slot that arrived at or after this one.
                    previous_pivots = previous_decision = previous_run = previous_visible_at = None
            try:
                run = build_brief(
                    request,
                    issue_source,
                    settings,
                    outlook_issued_at=receipt.outlook.issued_at
                    if receipt is not None and receipt.outlook is not None
                    else None,
                    include_weekly=receipt is None or receipt.weekly_state != "NOT_REQUESTED",
                    check_windows=advanced
                    if receipt is None
                    else (
                        receipt.window_comparison is not None
                        and receipt.window_comparison.reason != "未启用换窗复核"
                    ),
                )
                if (slot is not None or timeframe.endswith("m")) and (
                    run.prepared.raw_bars[-1].end_at != (slot.end if slot else decision_bar.end_at)
                    or (
                        receipt is None
                        and run.prepared.raw_bars[-1].bar_id
                        != raw_signal[decision_bar.start_at].bar_id
                    )
                ):
                    raise DataError(
                        "SIGNAL_INTERVAL_UNAVAILABLE: analysis did not use the registered bar"
                    )
                if issued is not None:
                    weekly = run.brief.weekly
                    if (
                        weekly is not None
                        and issued.weekly_analysis is not None
                        and run.weekly_result is not None
                        and matches_issued_analysis(run.weekly_result, issued.weekly_analysis)
                    ):
                        weekly = weekly.model_copy(
                            update={"result_digest": issued.weekly_analysis.result_digest}
                        )
                    if (
                        not matches_issued_analysis(run.result, issued.analysis)
                        or (
                            run.result.result_digest != receipt.result_digest
                            and run.result.last_bar_end_at != receipt.last_bar_end_at
                        )
                        or run.brief.outlook != receipt.outlook
                        or run.brief.window_comparison != receipt.window_comparison
                        or run.brief.wave_relations != receipt.wave_relations
                        or weekly != receipt.weekly
                        or run.brief.cross_timeframe != receipt.cross_timeframe
                        or (slot is not None and run.brief.last_bar_id != receipt.last_bar_id)
                        or (
                            receipt.forecast_market is not None
                            and run.brief.forecast_market != receipt.forecast_market
                        )
                        or receipt.feed != bundle.provenance.feed
                        or receipt.adjustment != bundle.provenance.adjustment
                    ):
                        raise InputError(
                            f"Live decision differs from evaluation inputs for {symbol} on {decision_day}"
                        )
                prepared, result, weekly = run.prepared, run.result, run.weekly_result
                analyzable = result.status not in {"INSUFFICIENT_DATA", "STALE_DATA"}
                indicators = calculate(prepared.bars)
                filters = dict(
                    engine_version=engine_rules_version(settings),
                    config_hash=settings.computation_hash,
                    timeframe=timeframe,
                    asset_type=bundle.instrument.asset_type,
                    feed=bundle.provenance.feed,
                    adjustment=bundle.provenance.adjustment,
                    market=bundle.instrument.market,
                    symbol=bundle.instrument.canonical_symbol,
                    session_profile=bundle.instrument.scoped_us_calendar,
                    instrument_id=bundle.instrument.instrument_id,
                    nominal_delay_minutes=bundle.provenance.nominal_session_delay_minutes,
                )
                active_models: tuple[dict, ...] = ()
                model_cutoff = (
                    receipt.evidence_as_of or decision_cutoff
                    if scope is not None and receipt is not None
                    else decision_cutoff
                )
                if forced_model is not None and ModelRegistry._compatible(forced_model, **filters):
                    active_models = (forced_model,)
                    active_approved_at = (
                        forced_approved_at.isoformat() if forced_approved_at else None
                    )
                    retrospective = forced_approved_at is None or model_cutoff < forced_approved_at
                elif registry is not None:
                    active = registry.active_models_at(model_cutoff, **filters)
                    active_models = tuple(item["model"] for item in active)
                    active_approved_at = active[0]["approved_at"] if active else None
                    retrospective = False
                else:
                    active_approved_at = None
                    retrospective = False
                forecasts = forecasts_for_brief(
                    result,
                    prepared,
                    indicators,
                    models=active_models,
                    qualified=run.qualified,
                    weekly=weekly,
                    cross_timeframe=run.brief.cross_timeframe,
                    engine_version=engine_rules_version(settings),
                    outlook=run.brief.outlook,
                    issued_at=issued.readable_at if issued is not None else None,
                    wave_relations=tuple(
                        item.model_dump(mode="json") for item in run.brief.wave_relations
                    ),
                    window_state=(
                        run.brief.window_comparison.state
                        if run.brief.window_comparison is not None
                        else None
                    ),
                )
                pivots = _confirmed_pivots(
                    prepared.bars,
                    prepared.raw_bars,
                    indicators.atr,
                    settings.analysis.scales,
                    prepared.instrument.tick_size,
                    classical=settings.analysis.engine_profile == "classical_v1",
                    live=receipt is not None,
                )
                pivot_rewrite_count = None
                pivot_new_count = None
                new_pivots = pivots
                if previous_pivots is not None:
                    pivot_rewrite_count, pivot_new_count = _pivot_rewrite_counts(
                        previous_pivots, pivots
                    )
                    previous_keys = {pivot["pivot_key"] for pivot in previous_pivots}
                    new_pivots = [
                        pivot for pivot in pivots if pivot["pivot_key"] not in previous_keys
                    ]
                scenario = result.scenarios[0] if result.scenarios else None
                first_key = run.brief.cards[0].structure_key if run.brief.cards else None
                primary_switch = None
                if (
                    previous_decision is not None
                    and previous_decision.get("analyzable")
                    and analyzable
                    and previous_decision.get("first_structure_key")
                    and first_key
                ):
                    primary_switch = previous_decision["first_structure_key"] != first_key
                comparison = (
                    compare_decisions(
                        previous_run.brief,
                        run.brief,
                        previous_result=previous_run.result,
                        current_result=result,
                        previous_source=previous_run.source,
                        current_source=run.source,
                        previous_visible_at=previous_visible_at,
                    )
                    if previous_run is not None
                    else None
                )
                structural_key_changed = primary_switch
                if (
                    settings.analysis.engine_profile == "classical_v1"
                    and primary_switch is not None
                ):
                    primary_switch = (
                        comparison.structure_change in {"COUNT_CHANGED", "ALTERNATE_PROMOTED"}
                        if comparison is not None
                        and comparison.input_change == "NONE"
                        and comparison.change != "SEARCH_LIMITED"
                        else None
                    )
                decision = {
                    **identity,
                    **({"last_bar_end_at": slot.end.isoformat()} if slot is not None else {}),
                    "decision_at": (issued.readable_at if issued else decision_cutoff).isoformat(),
                    "input_snapshot_id": prepared.snapshot_id,
                    "signal_bar_id": prepared.raw_bars[-1].bar_id,
                    "status": result.status,
                    "analyzable": analyzable,
                    "engine_version": result.engine_version,
                    "engine_profile": settings.analysis.engine_profile,
                    "first_structure_key": first_key,
                    "first_pattern": scenario.pattern_type if scenario is not None else None,
                    "first_stage": scenario.stage if scenario is not None else None,
                    "first_pattern_direction": (
                        scenario.pattern_direction if scenario is not None else None
                    ),
                    "first_subwave_status": (
                        scenario.subwave_status if scenario is not None else None
                    ),
                    "first_conditions": (
                        [item.model_dump(mode="json") for item in scenario.conditions]
                        if scenario is not None
                        else []
                    ),
                    "config_hash": result.config_hash,
                    "first_structure_status": (
                        scenario.structure.status
                        if scenario is not None and scenario.structure is not None
                        else None
                    ),
                    "first_structure_verified_depth": (
                        scenario.structure.verified_depth
                        if scenario is not None and scenario.structure is not None
                        else None
                    ),
                    "structure_verified_count": sum(
                        item.structure is not None and item.structure.status == "VERIFIED"
                        for item in result.scenarios
                    ),
                    "candidate_keys": [item.scenario_id for item in result.scenarios],
                    "anchors": [str(day) for day in result.diagnostics.anchors],
                    "price_coordinate_id": result.price_coordinate_id,
                    "cross_timeframe": (
                        run.brief.cross_timeframe.model_dump(mode="json")
                        if run.brief.cross_timeframe
                        else None
                    ),
                    "search_truncated": result.diagnostics.search_truncated,
                    "confirmed_pivot_count": len(pivots),
                    "new_pivots": new_pivots,
                    "pivot_rewrite_count": pivot_rewrite_count,
                    "pivot_new_count": pivot_new_count,
                    "primary_switch": primary_switch,
                    **(
                        {"primary_structure_key_changed": structural_key_changed}
                        if settings.analysis.engine_profile == "classical_v1"
                        else {}
                    ),
                    "previous_change": comparison.change if comparison else None,
                    "previous_reason": comparison.reason if comparison else None,
                    "previous_events": comparison.events if comparison else (),
                    **(
                        {
                            "previous_grouping_followups": tuple(
                                item.model_dump(mode="json")
                                for item in comparison.grouping_followups
                            ),
                        }
                        if comparison and comparison.grouping_followups
                        else {}
                    ),
                    "previous_input_change": comparison.input_change if comparison else None,
                    "previous_structure_change": comparison.structure_change
                    if comparison
                    else None,
                    "wave_relations": tuple(
                        item.model_dump(mode="json") for item in run.brief.wave_relations
                    ),
                    "outlook": (
                        run.brief.outlook.model_dump(mode="json")
                        if run.brief.outlook is not None
                        else None
                    ),
                    **(
                        {"outcome_dates": [str(day) for day in run.brief.outcome_dates]}
                        if slot is not None
                        else {}
                    ),
                    "window_comparison": (
                        run.brief.window_comparison.model_dump(mode="json")
                        if run.brief.window_comparison is not None
                        else None
                    ),
                    "model_id": (active_models[0].get("model_id") if active_models else None),
                    "model_ids": [item.get("model_id") for item in active_models],
                    "model_approved_at": active_approved_at,
                    "retrospective": retrospective,
                    "forecasts": [item.model_dump(mode="json") for item in forecasts],
                    "features": decision_features(
                        result, prepared, indicators, qualified=run.qualified, weekly=weekly
                    ),
                }
                if receipt is not None:
                    decision.update(
                        as_of=decision_cutoff.isoformat(),
                        mode="LIVE",
                        evidence_as_of=receipt.evidence_as_of.isoformat()
                        if receipt.evidence_as_of
                        else None,
                        issued_brief_digest=receipt.brief_digest,
                        issued_source_snapshot_id=receipt.source_snapshot_id,
                        issued_readable_at=issued.readable_at.isoformat(),
                        result_digest=receipt.result_digest,
                    )
                    if result.result_digest != receipt.result_digest:
                        decision["recomputed_result_digest"] = result.result_digest
                if analyzable and result.status != "SEARCH_LIMITED":
                    price_scale = 1.0
                    if receipt is not None and receipt.adjustment == "provider_all":
                        bridge = provider_price_scale(prepared, bundle, result.market_asof)
                        if bridge is None and scope is None:
                            raise DataError("PRICE_BASIS_UNVERIFIED")
                        price_scale = bridge
                        if bridge is None:
                            decision["outcome_basis_status"] = "PRICE_BASIS_UNVERIFIED"
                    events.extend(
                        _event_rows(
                            protocol,
                            decision,
                            bundle,
                            prepared,
                            run.qualified,
                            float(indicators.atr[-1]),
                            price_scale=price_scale,
                            issued=issued,
                        )
                    )
                decisions.append(decision)
                previous_pivots = pivots
                previous_decision = decision
                previous_run = run
                previous_visible_at = issued.readable_at if issued is not None else None
            except DataError as exc:
                decisions.append(
                    {
                        **identity,
                        "status": "INPUT_UNAVAILABLE",
                        "analyzable": False,
                        "features": None,
                        "error": str(exc),
                    }
                )
                previous_pivots = None
                previous_decision = None
    return _write_artifacts(
        protocol,
        protocol_hash,
        decisions,
        events,
        output_dir,
        settings,
        source_sha256=source_sha256,
        evidence_mode=evidence_mode,
    )


def _write_artifacts(
    protocol: dict,
    protocol_hash: str,
    decisions: list[dict],
    events: list[dict],
    output_dir: Path,
    settings: Settings,
    *,
    source_sha256: str,
    merged_from: list[str] | None = None,
    evidence_mode: str = _FROZEN_EVIDENCE,
) -> dict:
    receipt_count = (
        _receipt_count(decisions, allow_zero=_scoped_only(protocol))
        if evidence_mode == _RECEIPT_EVIDENCE
        else 0
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / "decisions.jsonl").open("w") as stream:
        for row in decisions:
            stream.write(canonical_json(row) + "\n")
    columns = sorted({key for row in events for key in row})
    pq.write_table(
        pa.table({key: [row.get(key) for row in events] for key in columns}),
        output_dir / "events.parquet",
    )
    summary = _summary(decisions, events)
    evidence = {"mode": evidence_mode, "matched_receipts": receipt_count}
    if evidence_mode == _FROZEN_DIAGNOSTIC:
        evidence["requested_data_status"] = _FORWARD_STATUS
    summary["evidence"] = evidence
    atomic_write(output_dir / "summary.json", canonical_json(summary) + "\n")
    files = ["decisions.jsonl", "events.parquet", "summary.json"]
    manifest = {
        "schema_version": "1.1",
        "feature_version": str(protocol.get("feature_version", FEATURE_VERSION)),
        "protocol": protocol,
        "protocol_sha256": protocol_hash,
        "evidence": evidence,
        "source_sha256": source_sha256,
        "engine_version": engine_rules_version(settings),
        "engine_profile": settings.analysis.engine_profile,
        "config_hash": settings.computation_hash,
        "model_usage": summary["model_usage"],
        "samples": protocol["samples"],
        "files": {
            name: hashlib.sha256((output_dir / name).read_bytes()).hexdigest() for name in files
        },
    }
    if merged_from:
        manifest["merged_from"] = merged_from
    atomic_write(output_dir / "manifest.json", canonical_json(manifest) + "\n")
    return summary


def read_evaluation_manifest(directory: Path) -> dict:
    manifest = json.loads((directory / "manifest.json").read_text())
    protocol = manifest.get("protocol")
    if (
        manifest.get("schema_version") != "1.1"
        or not isinstance(protocol, dict)
        or manifest.get("feature_version") not in SUPPORTED_FEATURE_VERSIONS
        or manifest["feature_version"] != str(protocol.get("feature_version", FEATURE_VERSION))
        or not feature_version_matches_engine(
            manifest["feature_version"], manifest.get("engine_version")
        )
        or set(manifest.get("files", {})) != {"decisions.jsonl", "events.parquet", "summary.json"}
    ):
        raise InputError(f"Unsupported evaluation manifest: {directory}")
    for name, expected in manifest["files"].items():
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != expected:
            raise InputError(f"Evaluation checksum mismatch: {directory / name}")
    evidence = manifest.get("evidence")
    summary_evidence = json.loads((directory / "summary.json").read_text()).get("evidence")
    if evidence != summary_evidence:
        raise InputError("Evaluation evidence classification differs from the recorded summary")
    status = protocol.get("data_status")
    if evidence is None:
        if status == _FROZEN_DIAGNOSTIC:
            raise InputError("Frozen diagnostic is missing its evidence classification")
        # The legacy flag alone never establishes that actual receipts were matched.
        manifest["evidence"] = {
            "mode": "UNATTESTED_LEGACY_FORWARD" if status == _FORWARD_STATUS else _FROZEN_EVIDENCE,
            "matched_receipts": 0,
        }
    elif not isinstance(evidence, dict):
        raise InputError("Invalid evaluation evidence classification")
    elif status == _FORWARD_STATUS:
        with (directory / "decisions.jsonl").open() as stream:
            count = _receipt_count(
                (json.loads(line) for line in stream), allow_zero=_scoped_only(protocol)
            )
        if evidence != {"mode": _RECEIPT_EVIDENCE, "matched_receipts": count}:
            raise InputError("Forward evidence does not match its receipt-backed decisions")
    elif status == _FROZEN_DIAGNOSTIC:
        if evidence != {
            "mode": _FROZEN_DIAGNOSTIC,
            "matched_receipts": 0,
            "requested_data_status": _FORWARD_STATUS,
        }:
            raise InputError("Invalid frozen diagnostic evidence")
    elif evidence != {"mode": _FROZEN_EVIDENCE, "matched_receipts": 0}:
        raise InputError("Invalid frozen evaluation evidence")
    return manifest


def merge_evaluations(
    protocol_path: Path,
    input_dirs: list[Path],
    output_dir: Path,
    *,
    frozen_diagnostic: bool = False,
) -> dict:
    """Merge per-sample evaluation outputs into one protocol-consistent result."""
    protocol, evidence_mode = _evaluation_plan(
        _load_protocol(protocol_path), frozen_diagnostic=frozen_diagnostic
    )
    protocol_hash = hashlib.sha256(protocol_path.read_bytes()).hexdigest()
    settings = Settings(**protocol.get("settings", {}))
    cutoff = _parse_cutoff(protocol["grid"].get("outcome_as_of"))
    decisions: dict[str | tuple, dict] = {}
    events: dict[tuple, dict] = {}
    seen_samples = set()
    source_sha256 = None
    for directory in input_dirs:
        manifest = read_evaluation_manifest(directory)
        if manifest["evidence"]["mode"] != evidence_mode:
            raise InputError(f"Incompatible evaluation evidence mode: {directory}")
        identity = manifest.get("source_sha256")
        if not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{64}", identity):
            raise InputError(f"Missing or invalid generating source fingerprint: {directory}")
        if source_sha256 is not None and source_sha256 != identity:
            raise InputError(f"Mismatched generating source fingerprint: {directory}")
        source_sha256 = identity
        partial = manifest["protocol"]
        if (
            {k: v for k, v in protocol.items() if k != "samples"}
            != {k: v for k, v in partial.items() if k != "samples"}
            or manifest["engine_version"] != engine_rules_version(settings)
            or manifest["config_hash"] != settings.computation_hash
        ):
            raise InputError(f"Incompatible evaluation protocol: {directory}")
        if any(sample not in protocol["samples"] for sample in partial["samples"]):
            raise InputError(f"Unexpected evaluation samples: {directory}")
        seen_samples.update(digest(sample) for sample in partial["samples"])
        decisions_path = directory / "decisions.jsonl"
        events_path = directory / "events.parquet"
        if not decisions_path.exists() or not events_path.exists():
            raise InputError(f"Evaluation directory is incomplete: {directory}")
        with decisions_path.open() as stream:
            for line in stream:
                row = json.loads(line)
                key = row.get("decision_id") or (
                    row["symbol"],
                    row["timeframe"],
                    row["decision_date"],
                    row.get("source_snapshot_id"),
                    row["status"],
                )
                if key in decisions and canonical_json(decisions[key]) != canonical_json(row):
                    raise InputError(f"Conflicting evaluation decision {key!r} in {directory}")
                decisions[key] = row
        for row in pq.read_table(events_path).to_pylist():
            if cutoff is not None and row.get("label_available_at"):
                ready = datetime.fromisoformat(row["label_available_at"])
                if isinstance(cutoff, datetime):
                    within_cutoff = ready <= cutoff
                else:
                    decision = decisions[row["decision_id"]]
                    zone = ZoneInfo(
                        "America/New_York" if decision["market"] == "US" else "Asia/Shanghai"
                    )
                    within_cutoff = ready.astimezone(zone).date() <= cutoff
                if not within_cutoff:
                    raise InputError(
                        f"Evaluation label timestamp is after outcome_as_of in {directory}; rerun it"
                    )
            key = (
                row.get("decision_id"),
                row.get("event_id"),
                row.get("candidate_key"),
                row.get("symbol"),
                row.get("as_of"),
            )
            if key in events and canonical_json(events[key]) != canonical_json(row):
                raise InputError(f"Conflicting evaluation event {key!r} in {directory}")
            events[key] = row
    if source_sha256 is None or seen_samples != {digest(sample) for sample in protocol["samples"]}:
        raise InputError("Merged evaluation does not cover the protocol sample")
    decision_rows = sorted(
        decisions.values(),
        key=lambda row: (
            row["decision_date"],
            row["symbol"],
            row["timeframe"],
            row.get("decision_id") or "",
        ),
    )
    event_rows = sorted(
        events.values(),
        key=lambda row: (
            row["as_of"],
            row["symbol"],
            row["event_id"],
            row.get("candidate_key") or "",
        ),
    )
    return _write_artifacts(
        protocol,
        protocol_hash,
        decision_rows,
        event_rows,
        output_dir,
        settings,
        source_sha256=source_sha256,
        merged_from=[str(directory) for directory in input_dirs],
        evidence_mode=evidence_mode,
    )
