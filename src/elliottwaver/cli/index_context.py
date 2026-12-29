"""Resolve optional market inputs and already-issued daily index plans."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from elliottwaver.brief import BriefRun
from elliottwaver.config import Settings
from elliottwaver.context_rosters import context_dataset_matches
from elliottwaver.data.calendar import snapshot_buffer_minutes
from elliottwaver.data.periods import available_pairs, background_bundle, bar_available
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.errors import ElliottWaverError
from elliottwaver.history import HistoryStore
from elliottwaver.index_context import build_market_context
from elliottwaver.index_guidance import transition_plan_digest
from elliottwaver.index_intraday import ParentIssuance, build_intraday_tracking
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.index_context import IndexContextDataset
from elliottwaver.schemas.index_plan import PublishedEquityLifecycle
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES
from elliottwaver.util import atomic_write, digest
from elliottwaver.visualization.brief_formatter import read_issuance
from elliottwaver.wave_constituents import describe_wave_constituents


@dataclass(frozen=True)
class ResolvedIndexContext:
    daily: MarketDataBundle | None = None
    hourly: MarketDataBundle | None = None
    reference: MarketDataBundle | None = None
    reference_symbol: str | None = None
    reference_status: str | None = None
    reference_evidence_as_of: datetime | None = None
    dataset: IndexContextDataset | None = None
    dataset_sha256: str | None = None
    dataset_status: str | None = None
    parent: Brief | None = None
    origins: tuple[tuple[str, ParentIssuance], ...] = ()
    prior_lifecycles: tuple[tuple[str, PublishedEquityLifecycle], ...] = ()

    @property
    def identity(self) -> str:
        return digest(
            [
                self.daily.snapshot_id if self.daily else None,
                self.hourly.snapshot_id if self.hourly else None,
                self.reference.snapshot_id if self.reference else None,
                self.reference_symbol,
                self.reference_status,
                self.reference_evidence_as_of,
                self.dataset_sha256,
                self.dataset_status,
                self.parent.brief_digest if self.parent else None,
                [(key, origin.digest, origin.visible_at) for key, origin in self.origins],
                *(
                    [
                        [
                            (key, prior.report_digest, prior.readable_at)
                            for key, prior in self.prior_lifecycles
                        ]
                    ]
                    if self.prior_lifecycles
                    else []
                ),
            ]
        )


def _parents(
    brief: Brief,
    history: HistoryStore,
    store: SnapshotStore,
) -> tuple[Brief | None, tuple[tuple[str, ParentIssuance], ...]]:
    for row, verified in history.iter_visible(
        brief.symbol,
        as_of=brief.market_asof,
        mode=brief.mode,
        timeframe="1d",
        limit=100,
        retrospective=brief.retrospective,
        visible_by=brief.as_of,
        session=(
            "native"
            if brief.us_native_index_calendar
            else "exchange-23h"
            if brief.us_equity_calendar
            else "regular"
        ),
    ):
        try:
            parent = verified or history.load(row)
            visible = read_issuance_from_row(row, parent)
        except (ElliottWaverError, OSError, ValueError):
            return None, ()
        if parent.retrospective != brief.retrospective or visible is None or visible > brief.as_of:
            continue
        if parent.index_guidance is None:
            return parent, ()
        origins = []
        for track in parent.index_guidance.tracks:
            plan = track.plan
            if plan is None:
                continue
            original = history.plan_origin(
                brief.symbol,
                brief.mode,
                plan.plan_id,
                plan.revision,
                plan=plan,
                retrospective=brief.retrospective,
            )
            if original is None:
                continue
            try:
                issued = history.load(original)
                receipt = read_issuance_from_row(original, issued)
                if (
                    receipt is None
                    or issued.retrospective != brief.retrospective
                    or receipt > brief.as_of
                    or issued.index_guidance is None
                    or not any(
                        item.plan == plan
                        and any(
                            event.reason == "PLAN_ISSUED"
                            and transition_plan_digest(item, event) == digest(plan)
                            for event in item.transitions
                        )
                        for item in issued.index_guidance.tracks
                    )
                ):
                    continue
                daily = store.load(plan.input_snapshot_id)
            except (ElliottWaverError, OSError, ValueError):
                continue
            identity = digest(plan)
            origins.append(
                (identity, ParentIssuance(issued.brief_digest, receipt, daily, identity))
            )
        return parent, tuple(origins)
    return None, ()


def read_issuance_from_row(row, brief: Brief) -> datetime | None:
    if brief.mode == "LIVE":
        if isinstance(row, dict) and row.get("expired"):
            return row["readable_at"]
        return read_issuance(Path(row["report_path"]), brief)
    if brief.mode == "FROZEN_DATA_REPLAY":
        return brief.outlook.issued_at if brief.outlook else None
    return None


def resolve_index_context(
    run: BriefRun,
    request: AnalysisRequest,
    settings: Settings,
    history: HistoryStore,
    store: SnapshotStore,
    *,
    reference_snapshot: str | None = None,
) -> ResolvedIndexContext | None:
    policy = settings.index_guidance
    brief = run.brief
    intraday = brief.timeframe == "15m" or (
        bool(brief.us_equity_calendar) and brief.timeframe.endswith("m")
    )
    if (
        not policy.enabled
        or (
            run.prepared.instrument.asset_type != "INDEX"
            and run.prepared.instrument.us_equity_calendar is None
        )
        or (brief.timeframe != "1d" and not intraday)
        or not (
            policy.market_context or policy.event_context or (intraday and policy.intraday_tracking)
        )
    ):
        return None

    daily = None
    if intraday and policy.market_context:
        try:
            daily = background_bundle(run.source, "1d", as_of=brief.as_of)
            store.save(daily)
        except (ElliottWaverError, OSError):
            daily = None
    ref = None
    reference_symbol = policy.references.get(brief.symbol)
    reference_status = None
    reference_evidence_as_of = None
    if policy.market_context and (reference_symbol or reference_snapshot):
        try:
            if reference_symbol:
                reference_symbol = route_symbol(reference_symbol).canonical_symbol
            if reference_symbol == brief.symbol:
                reference_status = "SAME_INDEX"
            elif reference_snapshot:
                ref = store.load(reference_snapshot)
                reference_symbol = reference_symbol or ref.instrument.canonical_symbol
            elif request.mode == "LIVE":
                ref_instrument = route_symbol(reference_symbol)
                match_equity_hours = (
                    run.prepared.instrument.us_equity_calendar
                    and ref_instrument.asset_type == "EQUITY"
                    and ref_instrument.market == "US"
                )
                ref = fetch_bundle(
                    AnalysisRequest(
                        symbol=reference_symbol,
                        as_of=request.as_of,
                        timeframe="1d",
                        session="exchange-23h"
                        if match_equity_hours
                        else "regular"
                        if run.prepared.instrument.scoped_us_calendar
                        else None,
                    ),
                    settings,
                )
                completed_at = datetime.now(UTC)
                main_cutoff = brief.evidence_as_of or brief.as_of
                ready = max(
                    (
                        bar_available(*pair, True)
                        for pair in available_pairs(
                            ref.bars,
                            ref.raw_bars,
                            brief.as_of,
                            observed_by=completed_at,
                        )
                    ),
                    default=main_cutoff,
                )
                # Pin the latest receipt seen by the completed fetch, not a new
                # wall-clock value on every cache hit or a new main cutoff.
                if ready > main_cutoff:
                    reference_evidence_as_of = ready
                store.save(ref)
            else:
                reference_status = "REFERENCE_SNAPSHOT_REQUIRED"
        except (ElliottWaverError, OSError, ValueError):
            reference_status = "REFERENCE_INPUT_UNAVAILABLE"

    dataset = None
    dataset_hash = None
    dataset_status = "NOT_CONFIGURED"
    if (policy.market_context or policy.event_context) and (
        path := policy.context_files.get(brief.symbol)
    ):
        try:
            data = path.read_bytes()
            dataset_hash = sha256(data).hexdigest()
            parsed = IndexContextDataset.model_validate_json(data)
            if context_dataset_matches(parsed, run.prepared):
                atomic_write(store.root / "index-context" / f"{dataset_hash}.json", data)
                dataset = parsed
                dataset_status = "AVAILABLE"
            else:
                dataset_status = (
                    "WRONG_INDEX" if parsed.symbol != brief.symbol else "DATASET_SCOPE_MISMATCH"
                )
        except (OSError, ValueError):
            dataset_status = "INPUT_UNAVAILABLE"
    parent, origins = (None, ())
    hourly = None
    prior_lifecycles = []
    if intraday and (policy.event_context or policy.intraday_tracking):
        parent, origins = _parents(brief, history, store)
    if intraday and policy.intraday_tracking:
        if (
            (brief.us_equity_calendar or brief.us_native_index_calendar)
            and parent
            and parent.index_guidance
        ):
            for track in parent.index_guidance.tracks:
                if (
                    track.plan
                    and (
                        witness := history.latest_equity_lifecycle(
                            track.plan,
                            retrospective=brief.retrospective,
                            visible_by=brief.evidence_as_of or brief.as_of,
                        )
                    )
                    is not None
                ):
                    prior_lifecycles.append((digest(track.plan), witness))
        try:
            hourly = background_bundle(
                run.prepared, BACKGROUND_TIMEFRAMES[brief.timeframe], as_of=brief.as_of
            )
            store.save(hourly)
        except (ElliottWaverError, OSError):
            hourly = None
    return ResolvedIndexContext(
        daily=daily,
        hourly=hourly,
        reference=ref,
        reference_symbol=reference_symbol,
        reference_status=reference_status,
        reference_evidence_as_of=reference_evidence_as_of,
        dataset=dataset,
        dataset_sha256=dataset_hash,
        dataset_status=dataset_status,
        parent=parent,
        origins=origins,
        prior_lifecycles=tuple(prior_lifecycles),
    )


def attach_index_context(
    run: BriefRun,
    resolved: ResolvedIndexContext | None,
    settings: Settings,
) -> BriefRun:
    brief = run.brief
    if resolved is None:
        if brief.index_context is None:
            return run
        # An exact daily decision can reuse its original guidance even when this report omits context.
        schema = (
            "1.3"
            if brief.index_guidance is not None
            else ("1.2" if settings.analysis.engine_profile == "hierarchical_v1" else "1.1")
        )
        brief = brief.model_copy(update={"schema_version": schema, "index_context": None})
        identity = digest(brief.model_dump(mode="json", exclude={"generated_at", "brief_digest"}))
        return replace(run, brief=brief.model_copy(update={"brief_digest": identity}))
    policy = settings.index_guidance
    context = build_market_context(
        brief,
        run.prepared,
        policy,
        daily=resolved.daily,
        parent=resolved.parent,
        reference=resolved.reference,
        reference_symbol=resolved.reference_symbol,
        reference_status=resolved.reference_status,
        reference_evidence_as_of=resolved.reference_evidence_as_of,
        dataset=resolved.dataset,
        dataset_sha256=resolved.dataset_sha256,
        dataset_status=resolved.dataset_status,
        buffer_minutes=snapshot_buffer_minutes(
            run.prepared, settings.data.delayed_access_buffer_minutes
        ),
    )
    if policy.market_context and resolved.dataset is not None:
        wave_constituents = describe_wave_constituents(
            brief,
            run.result,
            run.prepared,
            resolved.dataset,
            resolved.dataset_sha256,
            policy.breadth_min_coverage,
        )
        context = context.model_copy(update={"wave_constituents": wave_constituents})
    if policy.intraday_tracking and (
        brief.timeframe == "15m" or (brief.us_equity_calendar and brief.timeframe.endswith("m"))
    ):
        intraday = build_intraday_tracking(
            brief,
            run.prepared,
            resolved.parent,
            dict(resolved.origins),
            policy,
            hourly=resolved.hourly,
            prior_lifecycles=dict(resolved.prior_lifecycles),
        )
        context = context.model_copy(update={"intraday": intraday})
    brief = brief.model_copy(update={"schema_version": "1.4", "index_context": context})
    brief = brief.model_copy(
        update={
            "brief_digest": digest(
                brief.model_dump(mode="json", exclude={"generated_at", "brief_digest"})
            ),
        }
    )
    return replace(run, brief=brief)
