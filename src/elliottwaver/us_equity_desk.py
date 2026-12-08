"""Read both equity series without using one as the other's wave or trigger evidence."""

from dataclasses import replace
from operator import ge, gt, le, lt
from pathlib import Path

from elliottwaver.brief import BriefRun
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar, session_date_at
from elliottwaver.data.periods import as_weekly, background_bundle, bar_available
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation.session_grid import SessionEvidence, calendar_slots
from elliottwaver.evaluation.us_history_windows import _price_basis
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.us_desk import (
    DeskScope,
    USDeskPeriod,
    USEquityDesk,
    USOvernightChange,
    USOvernightWitness,
)
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES, Timeframe
from elliottwaver.util import digest

COMPARE = {"<": lt, "<=": le, ">": gt, ">=": ge}


def equity_scope(source: MarketDataBundle) -> DeskScope | None:
    inst = source.instrument
    if (
        inst.market != "US"
        or inst.asset_type != "EQUITY"
        or inst.continuous_calendar
        or inst.us_archive_calendar
        or inst.us_native_index_calendar
    ):
        return None
    return "EXCHANGE_23H" if inst.us_equity_calendar else "REGULAR"


def compatible_equity_reference(
    source: MarketDataBundle, other: MarketDataBundle, scope: DeskScope
) -> bool:
    return equity_scope(other) == scope and (
        source.instrument.instrument_id == other.instrument.instrument_id
        and source.instrument.canonical_symbol == other.instrument.canonical_symbol
    )


def report_link(artifact: Path, subject: str) -> str | None:
    folder = artifact if artifact.is_dir() else artifact.parent
    for parent in folder.parents:
        if (parent.name, parent.parent.name, parent.parent.parent.name) == (
            "brief",
            "archive",
            subject,
        ):
            for name in ("index.html", "report.md", "brief.json"):
                if (folder / name).is_file():
                    return (folder / name).relative_to(parent.parent.parent).as_posix()
    return None


def _reading(
    source, prepared, status, reason, direction, market, known, recorded, start=None, archived=None
):
    scope = equity_scope(source)
    fields = {
        "scope": scope,
        "instrument_id": source.instrument.instrument_id,
        "timeframe": prepared.timeframe,
        "state": status,
        "reason": reason,
        "source_snapshot_id": source.snapshot_id,
        "input_snapshot_id": prepared.snapshot_id,
        "market_cutoff": market,
    }
    raw, adjusted = prepared.raw_bars[-1], prepared.bars[-1]
    available = bar_available(adjusted, raw, recorded)
    if raw.end_at > market or available > known:
        return USDeskPeriod(
            **(fields | {"state": "UNAVAILABLE", "reason": "PRICE_NOT_VISIBLE_AT_CUTOFF"})
        )
    if archived:
        prior, path = archived
        fields.update(report_digest=prior.brief_digest, report_link=report_link(path, prior.symbol))
    frame = prepared.timeframe
    definition = (
        "EXCHANGE_LAST_TRADE"
        if scope == "EXCHANGE_23H"
        else "NATIVE_DAILY"
        if frame == "1d"
        else "NATIVE_WEEKLY"
        if frame == "1w"
        else "REGULAR_INTERVAL"
    )
    return USDeskPeriod(
        **fields,
        count=len(prepared.raw_bars),
        feed=prepared.provenance.feed,
        adjustment=prepared.provenance.adjustment,
        direction=direction,
        last_raw_bar_id=raw.bar_id,
        last_bar_end_at=raw.end_at,
        last_bar_available_at=available,
        price=raw.close,
        price_definition=definition,
        analysis_start_at=start,
    )


def _unavailable(source, scope, frame, reason, *, status="UNAVAILABLE"):
    return USDeskPeriod(
        scope=scope,
        timeframe=frame,
        instrument_id=source.instrument.instrument_id,
        state=status,
        reason=reason,
    )


def _direction(status, candidates):
    return (
        candidates[0].next_leg_bias
        if candidates and status in {"OK", "UNCLEAR", "SEARCH_LIMITED"}
        else None
    )


def _run_periods(run, request, persist):
    brief = run.brief
    market, known = request.as_of, request.knowledge_cutoff
    recorded = request.mode == "LIVE"
    rows = [
        _reading(
            run.source,
            run.prepared,
            brief.status,
            "FEWER_THAN_60_CLOSED_BARS" if len(run.prepared.bars) < 60 else "",
            _direction(brief.status, brief.cards),
            market,
            known,
            recorded,
            brief.window.start_at,
        )
    ]
    for period, prepared in (
        (brief.weekly, run.weekly_prepared),
        (brief.background, run.background_prepared),
    ):
        if period is not None and prepared is not None:
            persist(prepared)
            rows.append(
                _reading(
                    run.source,
                    prepared,
                    period.status,
                    "",
                    _direction(period.status, period.cards),
                    market,
                    known,
                    recorded,
                    period.window.start_at,
                )
            )
    if brief.background is None and brief.timeframe.endswith("m"):
        target = BACKGROUND_TIMEFRAMES.get(brief.timeframe)
        if run.background_prepared is not None and len(run.background_prepared.bars) < 60:
            persist(run.background_prepared)
            rows.append(
                _reading(
                    run.source,
                    run.background_prepared,
                    "INSUFFICIENT_DATA",
                    "FEWER_THAN_60_CLOSED_BARS",
                    None,
                    market,
                    known,
                    recorded,
                )
            )
        elif target is not None:
            rows.append(
                _unavailable(
                    run.source,
                    equity_scope(run.source),
                    target,
                    "NO_COMPLETE_BACKGROUND_BARS",
                    status="INSUFFICIENT_DATA",
                )
            )
    return rows


def _derive(source, frame, cutoff):
    if source.timeframe == frame:
        return source
    if frame == "1w":
        daily = (
            source if source.timeframe == "1d" else background_bundle(source, "1d", as_of=cutoff)
        )
        return as_weekly(daily)
    return background_bundle(source, frame, as_of=cutoff)


def _independent(main, source, frame, scope, request, settings, archived, persist):
    if source is None:
        return _unavailable(main, scope, frame, "NO_INDEPENDENT_SNAPSHOT")
    if not compatible_equity_reference(main, source, scope):
        return _unavailable(main, scope, frame, "REFERENCE_SECURITY_OR_SESSION_MISMATCH")
    recorded = request.mode == "LIVE"

    def prepare(candidate, prior=None):
        cutoff = min(request.as_of, candidate.as_of, prior.as_of if prior else request.as_of)
        derived = _derive(candidate, frame, cutoff)
        ask = AnalysisRequest(
            symbol=candidate.instrument.canonical_symbol,
            as_of=cutoff,
            bar_end_at=prior.last_bar_end_at if prior else None,
            timeframe=frame,
            mode=request.mode,
            evidence_as_of=(
                prior.evidence_as_of or prior.as_of if prior else request.knowledge_cutoff
            )
            if recorded
            else None,
        )
        return ask, prepare_bundle(ask, derived)

    selected = prior_evidence = None
    reason = "NO_COMPLETE_BACKGROUND_BARS"
    if not archived or source is not archived[2]:
        try:
            selected = prepare(source)
        except (DataError, InputError) as exc:
            reason = str(exc)
    if archived:
        prior, path, prior_source = archived
        try:
            prior_evidence = prepare(prior_source, prior)
        except (DataError, InputError) as exc:
            reason = str(exc)
        else:
            if prior.timeframe == frame and prior_evidence[1].bars[-1].bar_id != prior.last_bar_id:
                prior_evidence = None
                reason = "ARCHIVE_SIGNAL_WITNESS_MISMATCH"
    use_archive = prior_evidence is not None and (
        selected is None
        or prior_evidence[1].bars[-1].end_at > selected[1].bars[-1].end_at
        or (
            prior.timeframe == frame
            and prior_evidence[1].provenance.feed == selected[1].provenance.feed
            and prior_evidence[1].provenance.adjustment == selected[1].provenance.adjustment
            and all(
                tuple(bar.bar_id for bar in archived_bars)
                == tuple(bar.bar_id for bar in fresh_bars)
                for archived_bars, fresh_bars in (
                    (prior_evidence[1].bars, selected[1].bars),
                    (prior_evidence[1].raw_bars, selected[1].raw_bars),
                )
            )
        )
    )
    if use_archive:
        source, selected = prior_source, prior_evidence
    if selected is None:
        return _unavailable(main, scope, frame, reason, status="INSUFFICIENT_DATA")
    ask, prepared = selected
    persist(source)
    persist(prepared)
    if len(prepared.bars) < 60:
        return _reading(
            source,
            prepared,
            "INSUFFICIENT_DATA",
            "FEWER_THAN_60_CLOSED_BARS",
            None,
            ask.as_of,
            request.knowledge_cutoff,
            recorded,
        )
    if use_archive and prior.timeframe == frame:
        return _reading(
            source,
            prepared,
            prior.status,
            "VERIFIED_ARCHIVE",
            _direction(prior.status, prior.cards),
            ask.as_of,
            request.knowledge_cutoff,
            recorded,
            prior.window.start_at,
            (prior, path),
        )
    result = AnalysisService(settings).analyze_prepared(ask, prepared)
    return _reading(
        source,
        prepared,
        result.status,
        "SEPARATE_SERIES_ANALYSIS",
        _direction(result.status, result.scenarios),
        ask.as_of,
        request.knowledge_cutoff,
        recorded,
    )


def _last_night(run, request, prior: tuple[Brief, MarketDataBundle] | None):
    brief, source = run.brief, run.source
    if equity_scope(source) != "EXCHANGE_23H" or not brief.timeframe.endswith("m"):
        return USOvernightChange(state="NOT_APPLICABLE", reason="NEEDS_EXCHANGE_INTRADAY_SERIES")
    day = session_date_at(source.instrument, request.as_of)
    try:
        session = load_calendar(source.instrument, day, day).session(day)
    except DataError:
        return USOvernightChange(state="NOT_APPLICABLE", reason="NO_VERIFIED_OVERNIGHT_SESSION")
    night = next((phase for phase in session.phases if phase.phase == "OVERNIGHT"), None)
    if night is None or request.as_of < night.open_at:
        return USOvernightChange(state="NOT_APPLICABLE", reason="OVERNIGHT_NOT_OPEN")
    bounds = {"session_open": night.open_at, "overnight_end": night.close_at}
    if prior is None:
        return USOvernightChange(
            state="PRIOR_UNAVAILABLE", reason="NO_PREFROZEN_SAME_SERIES_DECISION", **bounds
        )
    previous, old_source = prior
    if (
        previous.as_of > night.open_at
        or (previous.evidence_as_of or previous.as_of) > night.open_at
        or not previous.last_bar_id
        or not previous.cards
        or not compatible_equity_reference(source, old_source, "EXCHANGE_23H")
        or previous.timeframe != brief.timeframe
        or previous.engine_version != brief.engine_version
        or previous.config_hash != brief.config_hash
    ):
        return USOvernightChange(
            state="NOT_ATTRIBUTABLE", reason="PRIOR_CLOCK_OR_POLICY_MISMATCH", **bounds
        )
    bounds.update(prior_digest=previous.brief_digest, prior_cutoff=previous.as_of)
    try:
        old = prepare_bundle(
            AnalysisRequest(
                symbol=previous.symbol,
                as_of=previous.as_of,
                timeframe=previous.timeframe,
                mode=previous.mode,
                evidence_as_of=previous.evidence_as_of,
                bar_end_at=previous.last_bar_end_at,
            ),
            old_source,
        )
    except (DataError, InputError):
        return USOvernightChange(
            state="NOT_ATTRIBUTABLE", reason="PRIOR_SOURCE_UNVERIFIABLE", **bounds
        )
    if (
        old.bars[-1].bar_id != previous.last_bar_id
        or _price_basis(old, run.prepared)["status"] != "SHARED_OHLC_VERIFIED"
    ):
        return USOvernightChange(
            state="NOT_ATTRIBUTABLE", reason="PRICE_BASIS_OR_PAST_RANGES_CHANGED", **bounds
        )
    bounds["prior_signal_raw_id"] = old.raw_bars[-1].bar_id
    old_rows = {
        (bar.start_at, bar.end_at): (bar.bar_id, raw.bar_id)
        for bar, raw in zip(old.bars, old.raw_bars, strict=True)
    }
    new_rows = {
        (bar.start_at, bar.end_at): (bar.bar_id, raw.bar_id)
        for bar, raw in zip(run.prepared.bars, run.prepared.raw_bars, strict=True)
    }
    if any(
        new_rows.get(key) != values
        for key, values in old_rows.items()
        if key[0] >= run.prepared.bars[0].start_at
    ):
        return USOvernightChange(
            state="NOT_ATTRIBUTABLE", reason="PREEXISTING_BAR_REVISED", **bounds
        )
    delay = source.provenance.nominal_session_delay_minutes
    evidence = SessionEvidence(source)
    witnessed = {}
    gaps = set()
    prefix_at = {}
    conditions = tuple(
        dict.fromkeys(
            (c.kind, c.side, c.op, c.price, c.active_from, c.coordinate_id)
            for c in previous.cards[0].conditions
        )
    )
    clock = request.knowledge_cutoff if request.mode == "LIVE" else None
    if source.provenance.us_history and source.provenance.us_history.receipt_cutoff:
        clock = min(request.knowledge_cutoff, source.provenance.us_history.receipt_cutoff)
    for slot in calendar_slots(
        load_calendar(source.instrument, day, day), day, day, source.timeframe, delay
    ):
        if (
            slot.phase != "OVERNIGHT"
            or slot.end > (request.bar_end_at or request.as_of)
            or (slot.nominal_at and slot.nominal_at > request.as_of)
        ):
            continue
        item = evidence.observe(slot, market_by=request.as_of, received_by=clock)
        active_conditions = tuple(
            cond
            for cond in conditions
            if cond[5] == previous.price_coordinate_id and slot.end > cond[4]
        )
        if item.available is not None:
            for cond in active_conditions:
                if cond not in witnessed:
                    prefix_at[cond] = max(prefix_at.get(cond, cond[4]), item.available)
        if item.empty:
            gaps.update(cond for cond in active_conditions if cond[1] == "CLOSE")
            continue
        if item.raw is None:
            if item.status != "SLOT_NOT_DUE":
                gaps.update(active_conditions)
            continue
        for cond in active_conditions:
            kind, side, op, level, active, basis = cond
            if cond in witnessed:
                continue
            if slot.start < active and side != "CLOSE":
                gaps.add(cond)
                continue
            if side != "CLOSE" and (
                item.raw.range_source != "OHLC" or item.analysis.range_source != "OHLC"
            ):
                gaps.add(cond)
                continue
            value = getattr(item.analysis, side.lower())
            if COMPARE[op](value, level):
                witnessed[cond] = USOvernightWitness(
                    condition=kind,
                    side=side,
                    operator=op,
                    level=level,
                    value=value,
                    raw_bar_id=item.raw.bar_id,
                    bar_end_at=item.raw.end_at,
                    available_at=prefix_at[cond],
                    after_gap=cond in gaps,
                )
    moved = next(
        (
            key
            for key in new_rows
            if key not in old_rows and not night.open_at <= key[0] < night.close_at
        ),
        None,
    )
    window_changed = (previous.window.start_at, previous.window.anchor_times) != (
        brief.window.start_at,
        brief.window.anchor_times,
    )
    if (
        moved
        or window_changed
        or gaps
        or not brief.cards
        or brief.status in {"SEARCH_LIMITED", "INSUFFICIENT_DATA", "STALE_DATA"}
    ):
        reason = (
            "OTHER_PHASE_BARS"
            if moved
            else "WINDOW_OR_ANCHOR_CHANGED"
            if window_changed
            else "OVERNIGHT_EVIDENCE_GAP"
            if gaps
            else "CURRENT_COUNT_UNRESOLVED"
        )
        return USOvernightChange(
            state="NOT_ATTRIBUTABLE", reason=reason, witnesses=tuple(witnessed.values()), **bounds
        )
    before, after = previous.cards[0].structure_key, brief.cards[0].structure_key
    count = (
        "SAME_PRIMARY"
        if before == after
        else (
            "PRIMARY_ALTERNATE_SWAP"
            if before in {c.structure_key for c in brief.cards[1:]}
            and after in {c.structure_key for c in previous.cards[1:]}
            else "CHANGED_PRIMARY"
        )
    )
    return USOvernightChange(
        state="COMPARABLE",
        reason="NEW_BARS_IN_OVERNIGHT_ONLY",
        count_change=count,
        witnesses=tuple(witnessed.values()),
        **bounds,
    )


def build_equity_desk(
    run: BriefRun,
    request: AnalysisRequest,
    settings: Settings,
    *,
    regular: MarketDataBundle | None = None,
    exchange: MarketDataBundle | None = None,
    archived: dict[tuple[DeskScope, Timeframe], tuple[Brief, Path, MarketDataBundle]] | None = None,
    previous_night: tuple[Brief, MarketDataBundle] | None = None,
    save_snapshot=None,
) -> USEquityDesk | None:
    if (scope := equity_scope(run.source)) is None:
        return None
    if regular is not None and not compatible_equity_reference(run.source, regular, "REGULAR"):
        raise InputError("The regular context snapshot is not the same equity's regular session")
    if exchange is not None and not compatible_equity_reference(
        run.source, exchange, "EXCHANGE_23H"
    ):
        raise InputError("The exchange context snapshot is not the same equity's 23-hour session")
    # Do not add empty 23-hour UI to ordinary equities with no such evidence/configuration.
    if (
        scope == "REGULAR"
        and exchange is None
        and not any(s == "EXCHANGE_23H" for s, _ in (archived or {}))
    ):
        return None
    saved = {run.source.snapshot_id, run.prepared.snapshot_id}

    def persist(bundle):
        if save_snapshot is not None and bundle.snapshot_id not in saved:
            save_snapshot(bundle)
            saved.add(bundle.snapshot_id)

    owned = {(row.scope, row.timeframe): row for row in _run_periods(run, request, persist)}
    standard = (
        ("REGULAR", "1d"),
        ("REGULAR", "1w"),
        ("EXCHANGE_23H", "15m"),
        ("EXCHANGE_23H", "60m"),
        ("EXCHANGE_23H", "1d"),
        ("EXCHANGE_23H", "1w"),
    )
    for key in standard:
        if key in owned:
            continue
        which, frame = key
        context = regular if which == "REGULAR" else exchange
        archive = (archived or {}).get(key)
        if archive is None and which != scope:
            derived_from = {
                ("REGULAR", "1w"): "1d",
                ("EXCHANGE_23H", "60m"): "15m",
                ("EXCHANGE_23H", "1d"): "15m",
                ("EXCHANGE_23H", "1w"): "1d",
            }.get(key)
            if derived_from:
                archive = (archived or {}).get((which, derived_from))
        if archive and context is None:
            context = archive[2]
        if context is None and which == scope:
            context = run.source
        owned[key] = _independent(
            run.source, context, frame, which, request, settings, archive, persist
        )
    return USEquityDesk(
        instrument_id=run.source.instrument.instrument_id,
        clock="RECORDED_RECEIPTS" if request.mode == "LIVE" else "NOMINAL_AVAILABILITY",
        periods=tuple(
            owned[key] for key in (*standard, *(key for key in owned if key not in standard))
        ),
        overnight=_last_night(run, request, previous_night),
    )


def attach_equity_desk(run: BriefRun, desk: USEquityDesk | None) -> BriefRun:
    if desk is None:
        return run
    brief = run.brief.model_copy(update={"us_equity_desk": desk})
    brief = brief.model_copy(
        update={
            "brief_digest": digest(
                brief.model_dump(mode="json", exclude={"brief_digest", "generated_at"})
            )
        }
    )
    return replace(run, brief=brief)
