"""Read frozen U.S. market evidence and evaluate historical decision slots offline."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.brief import build_brief
from elliottwaver.cli.daily import daily_index_rules
from elliottwaver.config import load_settings
from elliottwaver.data.calendar import NEW_YORK, load_calendar, session_date_at
from elliottwaver.data.periods import background_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.equity_intraday_plan import observe_equity_intraday
from elliottwaver.equity_intraday_watch import attach_equity_intraday_watch
from elliottwaver.errors import DataError
from elliottwaver.evaluation.events import EVENT_SPECS
from elliottwaver.evaluation.index_plans import settle_index_track
from elliottwaver.evaluation.outcomes import (
    close_band,
    evaluate_outlook_event,
    intraday_outlook_window,
    outlook_window,
)
from elliottwaver.evaluation.session_grid import SessionEvidence, calendar_slots
from elliottwaver.evaluation.us_history_effects import (
    matched_accuracy,
    night_open_confirmation,
    outcome_counts,
    paired_window_result,
    regular_direction_label,
)
from elliottwaver.evaluation.us_history_windows import FrozenIntradaySide, compare_intraday_windows
from elliottwaver.index_guidance import index_observation_periods
from elliottwaver.index_intraday import ParentIssuance, verify_price_basis
from elliottwaver.schemas.market import AnalysisRequest, Contract, MarketDataBundle
from elliottwaver.service import prepare_bundle
from elliottwaver.timeframes import Timeframe, minutes
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest

SHA256 = r"^[0-9a-f]{64}$"
KEY = r"^[a-z0-9][a-z0-9-]{0,63}$"


class SnapshotInput(Contract):
    id: str = Field(pattern=KEY)
    group: Literal["H1", "H2", "H3", "H4", "H5"]
    subject: Literal["EQUITY", "ETF", "INDEX"]
    instrument_id: str
    symbol: str
    timeframe: Timeframe
    snapshot_id: str = Field(pattern=SHA256)
    snapshot_manifest_sha256: str = Field(pattern=SHA256)
    feed: str
    adjustment: str
    price_coordinate: str
    session_profile: str
    calendar_version: str
    market_cutoff: AwareDatetime
    bar_end_at: AwareDatetime
    evidence_cutoff: AwareDatetime | None = None
    analysis: bool = True
    diagnostic: bool = False
    derived_from: str | None = Field(None, pattern=SHA256)
    horizons: tuple[Literal[5, 20], ...] = (5, 20)


class SourceRecord(Contract):
    id: str = Field(pattern=KEY)
    path: Path
    sha256: str = Field(pattern=SHA256)


class WindowComparison(Contract):
    id: str = Field(pattern=KEY)
    left: str = Field(pattern=KEY)
    right: str = Field(pattern=KEY)
    sessions: int = Field(23, ge=1, le=60)
    start: date | None = None
    end: date | None = None
    anchor: date | None = None
    anchor_at: AwareDatetime | None = None
    left_available_from: date | None = None
    right_available_from: date | None = None
    phase: Literal["OVERNIGHT", "PRE_MARKET", "REGULAR", "POST_MARKET"] = "OVERNIGHT"
    close_series: str | None = Field(None, pattern=KEY)
    primary_for_date: bool = False


class EffectCell(Contract):
    id: str = Field(pattern=KEY)
    source: str = Field(pattern=KEY)
    outcome_source: str = Field(pattern=KEY)
    issued_market_at: AwareDatetime
    evidence_at: AwareDatetime | None = None
    outcome_cutoff: AwareDatetime
    phase: Literal["DAILY", "OVERNIGHT", "PRE_MARKET", "REGULAR", "POST_MARKET"]
    reference_only: bool = False
    horizons: tuple[Literal[5, 20], ...] = (5, 20)


class HistoricalStudy(Contract):
    version: Literal[1]
    market_through: AwareDatetime
    baseline_revision: str
    snapshot_store: Path
    config: Path
    rows: tuple[SnapshotInput, ...] = Field(min_length=1)
    records: tuple[SourceRecord, ...] = ()
    comparisons: tuple[WindowComparison, ...] = ()
    effect_cells: tuple[EffectCell, ...] = ()

    @model_validator(mode="after")
    def validate_registration(self):
        keys = [
            item.id for item in (*self.rows, *self.records, *self.comparisons, *self.effect_cells)
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("Historical study IDs must be unique")
        paths = (self.snapshot_store, self.config, *(item.path for item in self.records))
        if any(path.is_absolute() or ".." in path.parts for path in paths):
            raise ValueError("Historical study paths must stay relative to the manifest directory")
        for row in self.rows:
            if not row.bar_end_at <= row.market_cutoff <= self.market_through or (
                row.evidence_cutoff is not None
                and not row.bar_end_at <= row.evidence_cutoff <= self.market_through
            ):
                raise ValueError(f"{row.id}: cutoff falls outside the registered history")
            if len(set(row.horizons)) != len(row.horizons):
                raise ValueError(f"{row.id}: outcome horizons must be unique")
        by_id = {row.id: row for row in self.rows}
        primary_dates = set()
        for pair in self.comparisons:
            left, right = by_id.get(pair.left), by_id.get(pair.right)
            if (
                left is None
                or right is None
                or (left.market_cutoff, left.evidence_cutoff)
                != (right.market_cutoff, right.evidence_cutoff)
                or left.instrument_id != right.instrument_id
                or left.subject != right.subject
                or left.subject == "INDEX"
                or left.timeframe != "15m"
                or right.timeframe != "15m"
            ):
                raise ValueError(
                    f"{pair.id}: comparison requires same instrument and dual cutoff on 15m inputs"
                )
            if pair.close_series and (
                pair.close_series not in by_id
                or by_id[pair.close_series].instrument_id != left.instrument_id
                or by_id[pair.close_series].timeframe != "1d"
            ):
                raise ValueError(f"{pair.id}: common closes require the same registered instrument")
            if pair.primary_for_date:
                local = left.market_cutoff.astimezone(NEW_YORK)
                clock = (left.instrument_id, local.date() + timedelta(days=local.hour >= 21))
                if clock in primary_dates:
                    raise ValueError("only one primary directional comparison per trading date")
                primary_dates.add(clock)
        for cell in self.effect_cells:
            origin, outcome = by_id.get(cell.source), by_id.get(cell.outcome_source)
            if (
                origin is None
                or outcome is None
                or origin.instrument_id != outcome.instrument_id
                or not cell.issued_market_at <= origin.market_cutoff
                or not (cell.evidence_at or cell.issued_market_at)
                <= cell.outcome_cutoff
                <= self.market_through
                or (cell.evidence_at is not None and cell.evidence_at < cell.issued_market_at)
                or len(cell.horizons) != len(set(cell.horizons))
                or not cell.horizons
            ):
                raise ValueError(
                    f"{cell.id}: research cell does not bind its decision and outcome evidence"
                )
        return self


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _validate_snapshot(row: SnapshotInput, source: MarketDataBundle, through: datetime) -> None:
    instrument = source.instrument
    provenance = source.provenance
    expected_identity = (
        row.instrument_id,
        row.symbol,
        "INDEX" if row.subject == "INDEX" else "EQUITY",
        row.timeframe,
        row.feed,
        row.adjustment,
        row.price_coordinate,
        row.session_profile,
        row.calendar_version,
    )
    actual_identity = (
        instrument.instrument_id,
        instrument.canonical_symbol,
        instrument.asset_type,
        source.timeframe,
        provenance.feed,
        provenance.adjustment,
        provenance.price_coordinate_id,
        provenance.session_profile,
        provenance.calendar_version,
    )
    if (
        instrument.market != "US"
        or provenance.provider in {"synthetic", "synthetic_demo"}
        or actual_identity != expected_identity
        or source.as_of > through
        or row.market_cutoff > source.as_of
    ):
        raise ValueError(f"{row.id}: snapshot does not match its frozen market identity or cutoff")


def load_registered(store, row, through):
    path = store.root / "snapshots" / row.snapshot_id / "manifest.json"
    if not path.is_file():
        return None
    if _sha(path) != row.snapshot_manifest_sha256:
        raise ValueError(f"{row.id}: snapshot manifest checksum changed")
    source = store.load(row.snapshot_id)
    _validate_snapshot(row, source, through)
    return source


def _formal_effects(run, child, cutoff):
    brief = run.brief
    daily = (
        tuple(track for track in brief.index_guidance.tracks if track.plan)
        if brief.index_guidance
        else ()
    )
    watch = brief.equity_intraday_watch
    plans = watch.plans if watch is not None else ()
    result = []
    for track in daily:
        plan = track.plan
        row = {
            "plan_digest": digest(plan),
            "horizon": plan.holding_sessions,
            "direction": plan.direction,
            "plan_id": plan.plan_id,
            "origin": "DAILY",
            "activation_id": None,
        }
        try:
            settled = settle_index_track(track, child, receipt_cutoff=cutoff)
        except DataError as exc:
            settled = {"observation": {"state": "INCOMPLETE_DATA", "reason": str(exc)}}
        result.append({**row, "settlement": settled})
    for plan in plans:
        key = digest(plan)
        row = {
            "plan_digest": key,
            "horizon": plan.holding_sessions,
            "direction": plan.direction,
            "plan_id": plan.plan_id,
            "origin": "INTRADAY",
            "activation_id": None,
        }
        try:
            origin = ParentIssuance(brief.brief_digest, plan.issued_at, run.prepared, key)
            _, _, proof = verify_price_basis(plan, origin, child, observed_cutoff=cutoff)
            if proof is None:
                raise DataError("PRICE_BASIS_UNVERIFIED")
            try:
                background = background_bundle(
                    child, plan.intraday_background_timeframe, as_of=cutoff
                )
            except DataError:
                background = None
            lifecycle = observe_equity_intraday(
                plan,
                child,
                background,
                receipt_cutoff=cutoff,
                parent_visible_at=plan.issued_at,
                basis_visible_at=proof,
            )
        except DataError as exc:
            result.append(
                {
                    **row,
                    "settlement": {"observation": {"state": "INCOMPLETE_DATA", "reason": str(exc)}},
                }
            )
            continue
        night = None
        if child.instrument.us_equity_calendar:
            try:
                matched = (
                    child
                    if child.timeframe == "15m"
                    else background_bundle(child, "15m", as_of=cutoff)
                )
            except DataError:
                matched = None
            if matched is not None:
                night = night_open_confirmation(plan, lifecycle, matched, outcome_at=cutoff)
        result.append(
            {**row, "settlement": lifecycle.model_dump(mode="json"), "opening_confirmation": night}
        )
    return result


def _record_effect_cell(spec, rows, study, store, settings):
    seed, follow = (
        load_registered(store, rows[key], study.market_through)
        for key in (spec.source, spec.outcome_source)
    )
    asset = rows[spec.source]
    base = {
        "id": spec.id,
        "symbol": asset.symbol,
        "timeframe": asset.timeframe,
        "session_profile": asset.session_profile,
        "phase": spec.phase,
        "reference_only": spec.reference_only,
        "as_of": spec.issued_market_at,
        "evidence_at": spec.evidence_at,
        "outcome_cutoff": spec.outcome_cutoff,
        "source_snapshot": asset.snapshot_id,
        "outcome_snapshot": rows[spec.outcome_source].snapshot_id,
    }
    if seed is None or follow is None:
        return base | {"state": "INPUT_MISSING", "close_labels": [], "formal_plans": []}
    request = AnalysisRequest(
        symbol=seed.instrument.canonical_symbol,
        timeframe=seed.timeframe,
        as_of=spec.issued_market_at,
        mode="FROZEN_DATA_REPLAY",
        bar_end_at=min(asset.bar_end_at, spec.issued_market_at),
    )
    decision_settings, _ = daily_index_rules(settings, seed.instrument, frozen=True)
    known = spec.evidence_at or request.as_of
    try:
        inputs = prepare_bundle(request, seed, historical_receipt_cutoff=spec.evidence_at)
        run = build_brief(
            request,
            inputs,
            decision_settings,
            include_weekly=False,
            check_windows=False,
            outlook_issued_at=known,
            summarize_short_history=True,
        )
        run = attach_equity_intraday_watch(run, decision_settings)
    except DataError as exc:
        return base | {
            "state": "ANALYSIS_UNAVAILABLE",
            "reason": str(exc),
            "close_labels": [],
            "formal_plans": [],
        }
    brief = run.brief
    cutoff = min(follow.as_of, spec.outcome_cutoff)
    target = follow if follow.as_of == cutoff else follow.model_copy(update={"as_of": cutoff})
    base |= {
        "state": "DECISION_REPLAYED",
        "analysis_status": brief.status,
        "signal_raw_id": run.prepared.raw_bars[-1].bar_id,
        "direction": brief.cards[0].next_leg_bias if brief.cards else None,
        "observation_id": (
            brief.equity_intraday_watch.terms.watch_id
            if brief.equity_intraday_watch and brief.equity_intraday_watch.terms
            else None
        ),
    }
    close_labels, event_labels = [], []
    if brief.timeframe == "1d":
        decision = run.prepared.raw_bars[-1]
        witness = next(
            (raw for raw in target.raw_bars if raw.session_date == decision.session_date), None
        )
        comparable = (
            target.timeframe == "1d"
            and target.provenance.feed == brief.feed
            and target.provenance.adjustment == brief.adjustment
            and target.instrument.us_session_profile == run.prepared.instrument.us_session_profile
            and witness is not None
            and witness.bar_id == decision.bar_id
            and (
                run.prepared.provenance.adjustment != "provider_all"
                or seed.provenance.price_coordinate_id == follow.provenance.price_coordinate_id
            )
        )
        if comparable:
            expiry, _ = index_observation_periods(
                run.prepared, known, max(spec.horizons), allow_partial=True
            )
            for horizon in spec.horizons:
                window = outlook_window(
                    target, brief.market_asof, expiry, horizon, outcome_as_of=cutoff
                )
                result = close_band(window, brief.latest_price, brief.decision_atr or 0.0, horizon)
                close_labels.append(
                    {
                        "horizon": horizon,
                        "outcome": asdict(result),
                        "expected_last_session": window.dates[-1]
                        if len(window.dates) == horizon
                        else None,
                        "expected_slots": len(window.dates),
                        "priced_slots": sum(bar is not None for bar in window.bars),
                        "result_raw_id": next(
                            (
                                bar.bar_id
                                for bar in target.raw_bars
                                if bar.session_date == result.session
                            ),
                            None,
                        )
                        if result.value is not None
                        else None,
                        "decision_close": brief.latest_price,
                        "decision_atr": brief.decision_atr,
                    }
                )
            if brief.outlook is not None:
                case = next((item for item in brief.outlook.cases if item.slot == "PRIMARY"), None)
                for event in case.events if case else ():
                    definition = EVENT_SPECS.get(event.event_id)
                    if definition is not None and definition.horizon in spec.horizons:
                        window = outlook_window(
                            target,
                            brief.market_asof,
                            brief.outlook.periods,
                            definition.horizon,
                            outcome_as_of=cutoff,
                            audit_conditions=True,
                        )
                        event_labels.append(
                            {
                                "event": event.event_id,
                                "horizon": definition.horizon,
                                "outcome": asdict(evaluate_outlook_event(definition, case, window)),
                            }
                        )
        else:
            close_labels = [
                {"horizon": horizon, "outcome": {"status": "PRICE_BASIS_UNVERIFIED"}}
                for horizon in spec.horizons
            ]
    elif minutes(brief.timeframe) and brief.outlook is not None:
        signal = run.prepared.raw_bars[-1]
        comparable = any(
            raw.bar_id == signal.bar_id and bar.bar_id == run.prepared.bars[-1].bar_id
            for bar, raw in zip(target.bars, target.raw_bars, strict=True)
        )
        comparable = (
            comparable
            and target.timeframe == brief.timeframe
            and target.provenance.feed == brief.feed
            and target.provenance.adjustment == brief.adjustment
            and target.instrument.us_session_profile == run.prepared.instrument.us_session_profile
            and target.provenance.provider_adjustment_generation
            == run.prepared.provenance.provider_adjustment_generation
        )
        case = next((item for item in brief.outlook.cases if item.slot == "PRIMARY"), None)
        for event in case.events if case else ():
            definition = EVENT_SPECS.get(event.event_id)
            if definition is None or definition.unit != "BARS":
                continue
            label = {"status": "PRICE_BASIS_UNVERIFIED"}
            if comparable:
                window = intraday_outlook_window(
                    target,
                    brief.market_asof,
                    brief.outlook.periods,
                    definition.horizon,
                    outcome_as_of=cutoff,
                )
                label = asdict(evaluate_outlook_event(definition, case, window))
            event_labels.append(
                {
                    "event": event.event_id,
                    "horizon": definition.horizon,
                    "unit": "BARS",
                    "outcome": label,
                }
            )
    return base | {
        "close_labels": close_labels,
        "outlook_labels": event_labels,
        "formal_plans": _formal_effects(run, target, cutoff),
    }


def _coverage(source: MarketDataBundle, row: SnapshotInput) -> dict:
    evidence = SessionEvidence(source)
    counts: dict[str, Counter] = defaultdict(Counter)
    priced = []
    first_day = source.provenance.coverage_start or source.bars[0].session_date
    last_day = source.provenance.coverage_end or source.bars[-1].session_date
    is_intraday = minutes(source.timeframe) is not None
    if is_intraday and source.expected_bar_starts:
        registered_first = session_date_at(source.instrument, source.expected_bar_starts[0])
        first_day = registered_first if source.instrument.us_session_profile else first_day
        last_day = session_date_at(source.instrument, source.expected_bar_starts[-1])
        calendar = load_calendar(source.instrument, first_day, last_day)
        # The archived grid records intentional crops. Periods outside it
        # cannot be treated as missing history of the crop.
        unmapped = {start for start in evidence.archived_starts if start < row.bar_end_at}
        for slot in calendar_slots(
            calendar,
            first_day,
            last_day,
            source.timeframe,
            source.provenance.nominal_session_delay_minutes,
            week_start=source.instrument.week_start,
        ):
            if slot.start not in unmapped:
                continue
            unmapped.remove(slot.start)
            if slot.end > row.bar_end_at:
                continue
            value = evidence.observe(
                slot, market_by=row.market_cutoff, received_by=row.evidence_cutoff
            )
            state = value.status
            if value.empty and evidence.fully_halted(value.empty, slot):
                state = "HALTED"
            counts[slot.phase or "UNSPECIFIED"][state] += 1
            if value.raw:
                priced.append(value.raw)
        outside = sum(session_date_at(source.instrument, start) < first_day for start in unmapped)
        if outside:
            counts["UNSPECIFIED"]["BEFORE_ADVERTISED_COVERAGE"] = outside
        if len(unmapped) > outside:
            counts["UNSPECIFIED"]["UNRESOLVED_GRID"] = len(unmapped) - outside
    else:
        # Vendor-native daily labels have their own clock and interval bounds.
        # Use each archive's original interval and keep gaps unassessed here.
        for bar, raw in evidence.pairs.values():
            if bar.end_at > row.bar_end_at:
                continue
            nominal = max(bar.usable_at, raw.usable_at)
            actual = max(nominal, bar.observed_at, raw.observed_at)
            if nominal > row.market_cutoff or (
                row.evidence_cutoff is not None and actual > row.evidence_cutoff
            ):
                counts["ARCHIVED"]["BAR_PENDING"] += 1
            else:
                counts["ARCHIVED"]["PRICED"] += 1
                priced.append(raw)
    totals = Counter()
    for states in counts.values():
        totals.update(states)
    return {
        "grid": "ARCHIVED_INTRADAY_SLOTS"
        if is_intraday and source.expected_bar_starts
        else "ARCHIVED_PRICE_INTERVALS",
        "total_slots": sum(totals.values()),
        "totals": dict(totals),
        "by_phase": dict(counts),
        "first_priced_at": priced[0].start_at if priced else None,
        "last_priced_at": priced[-1].end_at if priced else None,
        "last_raw_bar_id": priced[-1].bar_id if priced else None,
        "sessions_priced": len({bar.session_date for bar in priced}),
        "coverage_start": first_day,
        "coverage_end": last_day,
    }


def _read_decision(row: SnapshotInput, source: MarketDataBundle, settings) -> dict:
    request = AnalysisRequest(
        symbol=row.symbol,
        timeframe=row.timeframe,
        as_of=row.market_cutoff,
        bar_end_at=row.bar_end_at,
        mode="FROZEN_DATA_REPLAY",
    )
    settings, _ = daily_index_rules(settings, source.instrument, frozen=True)
    prepared = source
    try:
        if row.evidence_cutoff is not None:
            prepared = prepare_bundle(
                request, source, historical_receipt_cutoff=row.evidence_cutoff
            )
        run = build_brief(
            request,
            prepared,
            settings,
            outlook_issued_at=max(request.as_of, row.evidence_cutoff or request.as_of),
        )
    except DataError as exc:
        return {"status": "ANALYSIS_UNAVAILABLE", "reason": str(exc)}
    brief = run.brief
    return brief.model_dump(
        mode="json",
        include={
            "status",
            "as_of",
            "market_asof",
            "window",
            "timeframe",
            "engine_version",
            "last_bar_end_at",
            "last_bar_id",
            "latest_price",
            "cards",
            "outlook",
            "issues",
            "background_state",
            "weekly_state",
            "index_guidance",
        },
    )


def _record(
    store: SnapshotStore,
    row: SnapshotInput,
    through: datetime,
    settings,
    output: Path,
    identity: str,
) -> dict:
    case = {
        "id": row.id,
        "source": row.model_dump(mode="json"),
        "mode": "FROZEN_DATA_REPLAY",
        "clock": "RECORDED_RECEIPTS" if row.evidence_cutoff is not None else "NOMINAL_AVAILABILITY",
    }
    path = store.root / "snapshots" / row.snapshot_id / "manifest.json"
    if not path.is_file():
        return {**case, "state": "INPUT_MISSING"}
    if _sha(path) != row.snapshot_manifest_sha256:
        raise ValueError(f"{row.id}: snapshot manifest checksum changed")
    source = store.load(row.snapshot_id)
    _validate_snapshot(row, source, through)
    checkpoint = output / "rows" / f"{row.id}.json"
    signature = digest([identity, case])
    if checkpoint.is_file():
        receipt = json.loads(checkpoint.read_text())
        if receipt.get("signature") != signature or receipt.get("row_sha256") != digest(
            receipt.get("row")
        ):
            raise ValueError(f"{row.id}: invalid saved historical result")
        return receipt["row"]
    result = {**case, "state": "RECORDED", "coverage": _coverage(source, row)}
    if row.analysis:
        result["decision"] = _read_decision(row, source, settings)
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(
        checkpoint,
        canonical_json(
            {
                "signature": signature,
                "row": result,
                "row_sha256": digest(result),
            }
        ),
    )
    return result


def _record_comparison(store, spec, rows, study, settings, output, identity):
    signature = digest([identity, spec])
    path = output / "comparisons" / f"{spec.id}.json"
    inputs = []
    missing = []
    for key, start in (
        (spec.left, spec.left_available_from),
        (spec.right, spec.right_available_from),
    ):
        row = rows[key]
        archive = store.root / "snapshots" / row.snapshot_id / "manifest.json"
        if not archive.is_file():
            missing.append(key)
            continue
        if _sha(archive) != row.snapshot_manifest_sha256:
            raise ValueError(f"{key}: snapshot manifest checksum changed")
        source = store.load(row.snapshot_id)
        _validate_snapshot(row, source, study.market_through)
        inputs.append(FrozenIntradaySide(source, row.bar_end_at, start))
    if missing:
        return {
            "id": spec.id,
            "pair_state": "INPUT_MISSING",
            "inputs_missing": sorted(set(missing)),
        }
    if path.is_file():
        receipt = json.loads(path.read_text())
        if receipt.get("signature") != signature or receipt.get("pair_sha256") != digest(
            receipt.get("pair")
        ):
            raise ValueError(f"{spec.id}: invalid saved comparison")
        return receipt["pair"]
    settings, _ = daily_index_rules(settings, inputs[0].source.instrument, frozen=True)
    pair = {
        "id": spec.id,
        **compare_intraday_windows(
            *inputs,
            settings,
            cutoff=rows[spec.left].market_cutoff,
            received_by=rows[spec.left].evidence_cutoff,
            count=spec.sessions,
            start=spec.start,
            end=spec.end,
            anchor=spec.anchor,
            anchor_at=spec.anchor_at,
        ),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(
        path, canonical_json({"signature": signature, "pair": pair, "pair_sha256": digest(pair)})
    )
    return json.loads(canonical_json(pair))


def _study_effects(study, root, store, settings, pairs, output, binding):
    by_id = {row.id: row for row in study.rows}
    cells = []
    for spec in study.effect_cells:
        path = output / "effects" / f"{spec.id}.json"
        signature = digest([binding, spec])
        if path.is_file():
            sealed = json.loads(path.read_bytes())
            if sealed.get("signature") != signature or sealed.get("row_sha256") != digest(
                sealed.get("row")
            ):
                raise ValueError(f"{spec.id}: invalid saved outcome study result")
            for key in (spec.source, spec.outcome_source):
                if load_registered(store, by_id[key], study.market_through) is None:
                    raise ValueError(f"{spec.id}: saved result lost a source archive")
            row = sealed["row"]
        else:
            row = _record_effect_cell(spec, by_id, study, store, settings)
            if row["state"] != "INPUT_MISSING":
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(
                    path,
                    canonical_json({"signature": signature, "row_sha256": digest(row), "row": row}),
                )
        cells.append(json.loads(canonical_json(row)))
    paired = []
    for reg, comparison in zip(study.comparisons, pairs, strict=True):
        row = by_id[reg.left]
        differences = paired_window_result(comparison)
        differences.setdefault(
            "different_scopes", row.session_profile != by_id[reg.right].session_profile
        )
        label = {"state": "NO_REGISTERED_CLOSE_SERIES"}
        if reg.close_series:
            source = load_registered(store, by_id[reg.close_series], study.market_through)
            label = (
                regular_direction_label(
                    source,
                    decision_at=row.market_cutoff,
                    outcome_at=study.market_through,
                    received_by=row.evidence_cutoff,
                )
                if source
                else {"state": "INPUT_MISSING"}
            )
        paired.append(
            {
                "id": reg.id,
                "symbol": row.symbol,
                "timeframe": row.timeframe,
                "phase": reg.phase,
                "primary_for_date": reg.primary_for_date,
                "close_label": label,
                "window": differences,
                "session_date": comparison["date_labels"][-1]
                if comparison.get("date_labels")
                else None,
                "accuracy_state": matched_accuracy(differences, label),
            }
        )
    research_pairs = [row for row in paired if row["window"]["different_scopes"]]
    paired_groups = defaultdict(list)
    for row in research_pairs:
        paired_groups[(row["symbol"], row["phase"], row["timeframe"])].append(row["accuracy_state"])
    scopes = defaultdict(
        lambda: {
            "close": Counter(),
            "outlook": Counter(),
            "plans": Counter(),
            "decisions": Counter(),
            "activation": 0,
            "complete": 0,
        }
    )
    latest_plans, nights = {}, {}
    for cell in cells:
        common = (
            cell["symbol"],
            cell["phase"],
            cell["timeframe"],
            cell["session_profile"],
            "REFERENCE_ONLY" if cell["reference_only"] else "RESEARCH",
        )
        scopes[(*common, cell.get("direction"), None)]["decisions"][cell["state"]] += 1
        for label in cell["close_labels"]:
            scopes[(*common, cell.get("direction"), label["horizon"])]["close"][
                label["outcome"]["status"]
            ] += 1
        for label in cell.get("outlook_labels", ()):
            scopes[(*common, cell.get("direction"), label["horizon"])]["outlook"][
                label["outcome"]["status"]
            ] += 1
        for plan in cell["formal_plans"]:
            key = (common[-1], plan["plan_digest"])
            obs = plan["settlement"]["observation"]
            origin, final = latest_plans.get(key, (cell, cell))
            if cell["as_of"] < origin["as_of"]:
                origin = cell
            if key in latest_plans:
                last = next(p for p in final["formal_plans"] if p["plan_digest"] == key[1])
                other = last["settlement"]["observation"]
                if (
                    (v := obs.get("activation_bar_id"))
                    and (w := other.get("activation_bar_id"))
                    and v != w
                ):
                    raise ValueError(f"{plan['plan_id']}: replay disagrees on the first witness")
                if (bool(other.get("activation_bar_id")), final["outcome_cutoff"]) > (
                    bool(obs.get("activation_bar_id")),
                    cell["outcome_cutoff"],
                ):
                    latest_plans[key] = origin, final
                    continue
            latest_plans[key] = origin, cell
    for (role, digest_key), (origin, final) in latest_plans.items():
        plan = next(p for p in final["formal_plans"] if p["plan_digest"] == digest_key)
        common = (
            origin["symbol"],
            origin["phase"],
            origin["timeframe"],
            origin["session_profile"],
            role,
        )
        obs = plan["settlement"]["observation"]
        group = scopes[(*common, plan["direction"], plan["horizon"])]
        status = obs["state"]
        if status in {"WAITING", "NEAR", "TRIGGERED"}:
            status = (
                "INCOMPLETE_DATA" if obs.get("quality") not in {None, "OK"} else "RIGHT_CENSORED"
            )
        group["plans"][status] += 1
        group["activation"] += bool(obs.get("activation_at"))
        group["complete"] += status in {
            "TARGET_REACHED",
            "INVALIDATED",
            "STAGE_EXIT",
            "EXPIRED",
            "AMBIGUOUS",
            "CANCELLED",
        }
        if (
            role == "RESEARCH"
            and (note := plan.get("opening_confirmation"))
            and note.get("activation_id")
        ):
            nights.setdefault(note["activation_id"], note)
    grouped = []
    for (symbol, phase, frame, scope, role, direction, horizon), values in scopes.items():
        grouped.append(
            {
                "symbol": symbol,
                "phase": phase,
                "timeframe": frame,
                "session_profile": scope,
                "cohort_role": role,
                "direction": direction,
                "horizon": horizon,
                "denominators": {
                    "decision_cells": sum(values["decisions"].values()),
                    "close_labels": sum(values["close"].values()),
                    "outlook_labels": sum(values["outlook"].values()),
                    "formal_plans": sum(values["plans"].values()),
                    "activated": values["activation"],
                    "formal_resolved": values["complete"],
                },
                "status_counts": {
                    field: dict(values[field])
                    for field in ("decisions", "close", "outlook", "plans")
                },
            }
        )
    book_rows = []
    if note := next(
        (item for item in study.records if item.id == "archived-book-permissions"), None
    ):
        file = root / note.path
        if file.is_file():
            book_rows = [
                {
                    "symbol": symbol,
                    "phase": value["phase"],
                    "http_status": value["http_status"],
                    "receipt_id": value["receipt_id"],
                    "usable_quote_count": 0,
                }
                for symbol, value in json.loads(file.read_bytes())["results"].items()
                if value.get("http_status") == 403 and value.get("book_points_available") == 0
            ]
    compared = [x for x in research_pairs if x["window"]["state"] == "COMPARABLE"]
    result = {
        "schema_version": "us23h-historical-effects-v1",
        "mode": "FROZEN_DATA_REPLAY",
        "market_through": study.market_through,
        "manifest_sha256": binding["input_sha256"],
        "config_sha256": binding["config_sha256"],
        "package_sha256": binding["package_sha256"],
        "coverage": {
            "registered_outcome_cells": len(study.effect_cells),
            "observed_decision_cells": sum(c["state"] == "DECISION_REPLAYED" for c in cells),
            "registered_pairs": len(paired),
            "cross_scope_pairs": len(research_pairs),
            "comparable_pairs": len(compared),
            "direction_disagreements": sum(x["window"]["direction_changed"] for x in compared),
            "matched_candidate_ranks": sum(len(x["window"]["ranks_matched"]) for x in compared),
            "missing_ranks": sum(x["window"]["missing_ranks"] for x in research_pairs),
            "search_limited_sides": sum(
                x["window"]["search_limited_sides"] for x in research_pairs
            ),
        },
        "accuracy": outcome_counts(
            x["accuracy_state"] for x in research_pairs if x["primary_for_date"]
        ),
        "accuracy_by_phase": [
            {"symbol": s, "phase": p, "timeframe": f, **outcome_counts(values)}
            for (s, p, f), values in paired_groups.items()
        ],
        "opening_confirmation": {
            "registered_unique_activations": len(nights),
            "counts": dict(Counter(r["state"] for r in nights.values())),
            "rows": list(nights.values()),
            "reason": None if nights else "NO_NATURAL_PREFROZEN_OVERNIGHT_ACTIVATION",
        },
        "execution": {
            "status": "INSUFFICIENT_QUOTES",
            "observed_quote_points": 0,
            "recorded_requests": len(book_rows),
            "rows": book_rows,
        },
        "forecast_status": "NOT_AN_APPROVAL",
        "paired_rows": paired,
        "groups": grouped,
        "cells": cells,
    }
    return json.loads(canonical_json(result))


def _effects_report(result):
    coverage = result["coverage"]
    lines = [
        "# 美股全时段历史效果复验",
        "",
        f"市场时间上限 {result['market_through']}（冻结历史，非实收前向认证）。",
        "",
        f"- 判断格 {coverage['observed_decision_cells']} / {coverage['registered_outcome_cells']}",
        f"- 真实跨口径等窗可比 {coverage['comparable_pairs']} / {coverage['cross_scope_pairs']}",
        f"- 共同收盘方向可评分 {result['accuracy']['assessed']} / {result['accuracy']['registered']}",
        f"- 夜盘自然突破 {result['opening_confirmation']['registered_unique_activations']}，{result['opening_confirmation']['reason'] or '见逐笔结果'}",
        f"- 可核报价 {result['execution']['observed_quote_points']}，旧请求 {result['execution']['recorded_requests']}，无执行价格结论。",
        "",
        "## 逐格结果",
        "",
    ]
    for pair in result["paired_rows"]:
        lines.append(f"- {pair['id']} · {pair['window']['state']} · {pair['close_label']['state']}")
    for cell in result["cells"]:
        prefix = "常规参考算法验算" if cell["reference_only"] else "历史研究"
        labels = ", ".join(
            f"{label['horizon']}日 {label['outcome']['status']}" for label in cell["close_labels"]
        )
        labels = labels or "未产生可核 5／20 日收盘标签"
        lines.append(
            f"- {cell['id']} · {prefix} · {cell['state']} · {labels} · 正式预案 {len(cell['formal_plans'])}"
        )
    lines += [
        "",
        "相同的数据范围和价档才参与比较。无分母不报胜率。历史条件结果不代表概率审批或真实成交。",
        "",
    ]
    return "\n".join(lines)


def evaluate(manifest: Path, output: Path, *, only_comparisons: bool = False) -> dict:
    manifest = manifest.resolve()
    root = manifest.parent
    study = HistoricalStudy.model_validate_json(manifest.read_text())
    settings = load_settings(root / study.config)
    store = SnapshotStore(root / study.snapshot_store)
    output.mkdir(parents=True, exist_ok=True)
    binding = {
        "input_sha256": _sha(manifest),
        "config_sha256": digest(settings.model_dump(mode="json")),
        "evaluator_sha256": _sha(Path(__file__)),
        "package_sha256": package_source_digest(),
    }
    if only_comparisons:
        binding["only_comparisons"] = True
    records = {}
    for record in study.records:
        path = root / record.path
        records[record.id] = "VERIFIED" if path.is_file() else "INPUT_MISSING"
        if path.is_file() and _sha(path) != record.sha256:
            raise ValueError(f"{record.id}: original evidence checksum changed")
    journal = output / "manifest.json"
    if journal.exists() and json.loads(journal.read_text()) != binding:
        raise ValueError("Historical study inputs, configuration or implementation changed")
    atomic_write(journal, canonical_json(binding))
    rows = (
        []
        if only_comparisons
        else [
            _record(store, row, study.market_through, settings, output, digest(binding))
            for row in study.rows
        ]
    )
    summary = {
        "mode": "FROZEN_DATA_REPLAY",
        "expected": len(study.rows),
        "results": dict(Counter(row["state"] for row in rows)),
        "records": records,
        "rows": rows,
    }
    pairs = []
    if study.comparisons:
        by_id = {row.id: row for row in study.rows}
        pairs = [
            _record_comparison(store, spec, by_id, study, settings, output, digest(binding))
            for spec in study.comparisons
        ]
        summary["window_comparisons"] = pairs
    if not only_comparisons and (study.comparisons or study.effect_cells):
        effects = _study_effects(study, root, store, settings, pairs, output, binding)
        effects_receipt = {**effects, "result_sha256": digest(effects)}
        atomic_write(output / "historical-effects.json", canonical_json(effects_receipt))
        atomic_write(output / "report.md", _effects_report(effects))
        summary["historical_effects"] = effects_receipt
    if only_comparisons:
        summary["rows_skipped_for_comparison_only"] = len(study.rows)
    atomic_write(output / "summary.json", canonical_json(summary))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--only-comparisons", action="store_true")
    args = parser.parse_args()
    try:
        evaluate(args.manifest, args.output_dir, only_comparisons=args.only_comparisons)
    except (DataError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(args.output_dir / "summary.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
