"""Shared deterministic analysis facade used by CLI and replay."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from elliottwaver import CLASSICAL_RULES_ID, ENGINE_VERSION
from elliottwaver.config import CLASSICAL_STRATIFIED_ID, Settings
from elliottwaver.data.adjustment import adjust_to_basis, factor_price_digest
from elliottwaver.data.alpaca_provider import (
    EXTENDED_MINUTE_PARSER_VERSION,
    INTRADAY_PARSER_VERSION,
)
from elliottwaver.data.calendar import anchor_session_date
from elliottwaver.data.periods import as_weekly, available_pairs, background_bundle, bar_available
from elliottwaver.data.quality import missing_intervals, proof_gap_times
from elliottwaver.data.resample import weekly_bars
from elliottwaver.data.router import route_symbol, validate_snapshot_session
from elliottwaver.data.tushare_provider import PARSER_VERSION as TUSHARE_PARSER_VERSION
from elliottwaver.engine.classical_guidance import (
    ALTERNATION_EVIDENCE_ID,
    CHANNEL_PROOF_SCOPE_ID,
    CHANNEL_SEQUENCE_ID,
    CORRECTION_RATIO_EVIDENCE_ID,
    DIAGONAL_RETRACEMENT_ID,
    GOLDEN_SECTION_ID,
    PERIOD_B_TRIANGLE_RATIO_ID,
    RATIO_EVIDENCE_ID,
    RETRACEMENT_EVIDENCE_ID,
    WAVE_MULTIPLES_ID,
    build_classical_guidance,
)
from elliottwaver.engine.component_bounds import (
    CAPACITY_REASON,
    COMPONENT_BOUNDS_ID,
    REQUIRED_LAYER_BOUNDS_ID,
)
from elliottwaver.engine.compound_stages import COMPOUND_STAGE_DETAILS_ID, retain_compound_stages
from elliottwaver.engine.degree import DEGREE_EVIDENCE_ID, DegreeEstimator, wave_degree
from elliottwaver.engine.extensions import EXTENSION_EVIDENCE_ID
from elliottwaver.engine.hierarchical import (
    COMPOUND_ENDPOINT_EVIDENCE_ID,
    FLAT_ENDPOINT_EVIDENCE_ID,
    INTERVAL_MEMO_ID,
    LEG_EVIDENCE_ID,
    NESTED_TRIANGLE_EVIDENCE_ID,
    OUTLINE_LEG_ID,
    AssembledStructure,
    BoundedIntervalCache,
    ProofTree,
    assemble_structure,
    build_structure,
)
from elliottwaver.engine.impulse_details import IMPULSE_DETAILS_ID, retain_impulse_details
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.intraday_link import INTRADAY_PROOF_MEMO_ID, INTRADAY_PROOF_SCHEDULE_ID
from elliottwaver.engine.leading_retracement import (
    LEADING_WAVE2_EVIDENCE_ID,
    attach_leading_wave2_evidence,
)
from elliottwaver.engine.matcher import (
    ROOT_FRONTIER_ID,
    Candidate,
    SearchBudget,
    deduplicate_candidates,
    search,
)
from elliottwaver.engine.parents import (
    ParentLink,
    attach_parent_context,
    can_witness_parent,
    certify_parent_options,
    parent_contexts,
)
from elliottwaver.engine.period_evidence import PERIOD_EVIDENCE_ID
from elliottwaver.engine.projector import (
    Projection,
    gate_projection,
    project,
    project_completed_triangle,
)
from elliottwaver.engine.proof_frontier import (
    PROOF_FRONTIER_ID,
    ProofCache,
    ProofFrontier,
    proof_schedule,
)
from elliottwaver.engine.rules import (
    COMPOUND_PROOF,
    MOTIVE_LENGTH_ID,
    RUNNING_FLAT_PROOF,
    SHORT_C_PROOF,
    TRIANGLE_EXPANSION_RULE_ID,
    TRIANGLE_PREFIX_RULE_ID,
)
from elliottwaver.engine.scorer import (
    ScoreDraft,
    ScoringRanges,
    score,
    score_draft,
    weight_scenarios,
)
from elliottwaver.engine.span_selector import require_history, select_anchor_details
from elliottwaver.engine.structure_identity import CLASSICAL_HISTORY_ID, distinct_structure_ranks
from elliottwaver.engine.subwaves import SubwaveCertification, certify_subwaves
from elliottwaver.engine.target_confluence import PERIOD_CONFLUENCE_ID
from elliottwaver.engine.templates import TRIANGLE_PLACEMENT_ID, variant_allowed_in_parent
from elliottwaver.engine.timeframe_link import (
    PARENT_ROLE_DISCOVERY_ID,
    PERIOD_COMPOUND_ENDING_ID,
    PERIOD_COMPOUND_TRIANGLE_ID,
    PERIOD_EXPANDING_ACTION_CLUE_ID,
    PERIOD_NESTING_ID,
    PERIOD_TRIANGLE_ROLES_ID,
    PERIOD_TRIPLE_PROOF_ID,
    PERIOD_WAVE4_ID,
)
from elliottwaver.engine.triangle_thrust import TRIANGLE_THRUST_ID
from elliottwaver.engine.wave_appearance import (
    WAVE_APPEARANCE_ID,
    apply_appearance_rank,
)
from elliottwaver.engine.wave_character import WAVE_CHARACTER_ID, WaveCharacterTape
from elliottwaver.engine.wave_timing import WAVE_TIMING_ID
from elliottwaver.engine.zigzag import (
    ZIGZAG_AMBIGUITY_ID,
    ZIGZAG_AMBIGUITY_WARNING,
    ZigZagResult,
    ambiguity_evidence,
    extract,
    is_confirmed,
)
from elliottwaver.errors import DataError, InputError
from elliottwaver.schemas.brief import BriefAnchor
from elliottwaver.schemas.index_plan import PLAN_BINDING_ID
from elliottwaver.schemas.market import WICK_UNVERIFIED, AnalysisRequest, Bar, MarketDataBundle
from elliottwaver.schemas.wave import (
    PROOF_CLOCK_ID,
    TRIANGLE_STRUCTURE_CONTRACT_ID,
    AnalysisResult,
    SearchDiagnostics,
    SubwaveLegEvidence,
    WaveLabel,
    WaveObservationScope,
    WaveScenario,
    observation_purpose,
)
from elliottwaver.util import digest

TEMPLATE_LABELS = {
    "IMPULSE": "推动",
    "ZIGZAG_ABC": "锯齿ABC",
    "TRIANGLE": "三角形",
    "FLAT": "平台",
    "DIAGONAL": "楔形",
    "WXY": "双锯齿WXY",
    "WXYXZ": "三重复合调整WXYXZ",
}


def engine_rules_version(settings: Settings) -> str:
    if settings.analysis.engine_profile == "classical_v1":
        retention = (
            f"/{CLASSICAL_STRATIFIED_ID}"
            if settings.search.classical_retention_policy == "stratified_v1"
            else ""
        )
        return (
            f"{ENGINE_VERSION}/{CLASSICAL_RULES_ID}/{PROOF_FRONTIER_ID}/{DEGREE_EVIDENCE_ID}"
            f"/live-receipt-clock-v1/{INTERVAL_MEMO_ID}/{COMPONENT_BOUNDS_ID}/{ROOT_FRONTIER_ID}"
            f"/{REQUIRED_LAYER_BOUNDS_ID}/{INTRADAY_PROOF_MEMO_ID}/{INTRADAY_PROOF_SCHEDULE_ID}"
            f"/{CLASSICAL_HISTORY_ID}/{LEG_EVIDENCE_ID}/{OUTLINE_LEG_ID}/observed-range-v1"
            f"/{ZIGZAG_AMBIGUITY_ID}"
            f"/{PERIOD_EVIDENCE_ID}/{PARENT_ROLE_DISCOVERY_ID}/typed-outlook-v1/{PLAN_BINDING_ID}"
            f"/{CHANNEL_SEQUENCE_ID}/{CHANNEL_PROOF_SCOPE_ID}/{TRIANGLE_THRUST_ID}/{PERIOD_WAVE4_ID}"
            f"/{WAVE_TIMING_ID}/{WAVE_CHARACTER_ID}/{MOTIVE_LENGTH_ID}/{EXTENSION_EVIDENCE_ID}"
            f"/{FLAT_ENDPOINT_EVIDENCE_ID}/{TRIANGLE_PREFIX_RULE_ID}/{TRIANGLE_EXPANSION_RULE_ID}"
            f"/{NESTED_TRIANGLE_EVIDENCE_ID}/{TRIANGLE_PLACEMENT_ID}/{COMPOUND_ENDPOINT_EVIDENCE_ID}"
            f"/{PERIOD_TRIPLE_PROOF_ID}/{RATIO_EVIDENCE_ID}/{ALTERNATION_EVIDENCE_ID}"
            f"/{RETRACEMENT_EVIDENCE_ID}/{DIAGONAL_RETRACEMENT_ID}/{CORRECTION_RATIO_EVIDENCE_ID}"
            f"/{WAVE_APPEARANCE_ID}/{GOLDEN_SECTION_ID}/{IMPULSE_DETAILS_ID}/{WAVE_MULTIPLES_ID}"
            f"/{PERIOD_CONFLUENCE_ID}/{TRIANGLE_STRUCTURE_CONTRACT_ID}/{PERIOD_NESTING_ID}"
            f"/{PERIOD_TRIANGLE_ROLES_ID}/{PERIOD_B_TRIANGLE_RATIO_ID}/{PERIOD_COMPOUND_TRIANGLE_ID}"
            f"/{PERIOD_COMPOUND_ENDING_ID}/{COMPOUND_STAGE_DETAILS_ID}/{PERIOD_EXPANDING_ACTION_CLUE_ID}"
            f"/{LEADING_WAVE2_EVIDENCE_ID}/timeframe-observation-v1/orthodox-excursion-v2"
            f"/{PROOF_CLOCK_ID}/replay-slot-scope-v1/calendar-padding-v1/classical-evidence-repair-v1"
            f"/session-receipt-boundaries-v1/index-decision-pool-v1{retention}"
        )
    if settings.analysis.engine_profile == "hierarchical_v1":
        return f"{ENGINE_VERSION}/hierarchical-rules-v3"
    return ENGINE_VERSION


def _analysis_availability(
    bars: tuple[Bar, ...], pairs: tuple[tuple[Bar, Bar], ...]
) -> tuple[Bar, ...]:
    """Derived prices become usable only after both source legs are available."""
    adjusted = []
    for bar, (analysis, raw) in zip(bars, pairs, strict=True):
        available = max(analysis.usable_at, raw.usable_at)
        adjusted.append(
            bar.model_copy(update={"available_at": available}) if bar.usable_at < available else bar
        )
    return tuple(adjusted)


def _provider_receipt_version(bundle: MarketDataBundle) -> str | None:
    if bundle.instrument.us_native_index_calendar:
        from elliottwaver.data.us_native_index import NATIVE_VIX_PARSER

        return NATIVE_VIX_PARSER
    if bundle.provenance.provider == "alpaca" and bundle.instrument.us_equity_calendar is not None:
        return EXTENDED_MINUTE_PARSER_VERSION
    if bundle.provenance.provider == "tushare":
        return TUSHARE_PARSER_VERSION
    if bundle.provenance.provider == "alpaca" and bundle.timeframe.endswith("m"):
        return INTRADAY_PARSER_VERSION
    return None


def prepare_bundle(
    request: AnalysisRequest,
    bundle: MarketDataBundle,
    *,
    historical_receipt_cutoff: datetime | None = None,
) -> MarketDataBundle:
    if historical_receipt_cutoff is not None and request.mode != "FROZEN_DATA_REPLAY":
        raise InputError("Historical receipt filtering requires a frozen replay")
    validate_snapshot_session(bundle.instrument, request.session)
    if request.timeframe != bundle.timeframe:
        if request.timeframe == "1w" and bundle.timeframe == "1d":
            daily = prepare_bundle(
                request.model_copy(update={"timeframe": "1d"}),
                bundle,
                historical_receipt_cutoff=historical_receipt_cutoff,
            )
            return prepare_bundle(
                request, as_weekly(daily), historical_receipt_cutoff=historical_receipt_cutoff
            )
        raise InputError(
            f"Snapshot timeframe {bundle.timeframe} does not match {request.timeframe}"
        )
    instrument = (
        bundle.instrument
        if (
            bundle.instrument.continuous_calendar is not None
            or bundle.instrument.us_archive_calendar is not None
        )
        and request.symbol.strip().upper() == bundle.instrument.canonical_symbol
        else route_symbol(request.symbol)
    )
    if (
        instrument.canonical_symbol != bundle.instrument.canonical_symbol
        or instrument.market != bundle.instrument.market
    ):
        raise InputError("Snapshot security identity does not match the requested symbol")
    anchor_session_date(request, bundle.instrument)
    if request.feed and request.feed != bundle.provenance.feed:
        raise InputError("Requested feed does not match the frozen snapshot feed")
    if request.mode == "POINT_IN_TIME_REPLAY":
        raise InputError("PIT replay is not certified; use explicitly labeled FROZEN_DATA_REPLAY")
    provenance = bundle.provenance
    if request.mode == "LIVE" and provenance.frozen_source:
        raise InputError("Continuous historical files require FROZEN_DATA_REPLAY")
    tushare_factors = provenance.provider == "tushare" and provenance.adjustment == "basis_date_qfq"
    observed_by = request.evidence_as_of or historical_receipt_cutoff
    if origin := provenance.us_history:
        observed_by = origin.receipts_at(bundle.as_of, request.as_of, observed_by)
        if origin.revision_floor is not None and observed_by < origin.revision_floor:
            raise DataError("US_HISTORY_REVISION_REWIND_UNAVAILABLE: use the original versions")
    if request.mode == "LIVE" and (version := _provider_receipt_version(bundle)) is not None:
        if provenance.parser_version != version or (
            tushare_factors
            and (not bundle.factors or any(p.known_at is None for p in bundle.factors))
        ):
            raise DataError("SOURCE_RECEIPT_UNVERIFIED: refresh the source before LIVE analysis")
        observed_by = request.knowledge_cutoff
    if request.mode == "LIVE" and instrument.continuous_calendar is not None:
        observed_by = request.knowledge_cutoff
    beyond_coverage = request.as_of > bundle.as_of
    if beyond_coverage and not request.allow_stale:
        raise DataError(
            "STALE_DATA: requested as-of exceeds the frozen snapshot coverage; use --allow-stale explicitly"
        )
    pairs = available_pairs(
        bundle.bars,
        bundle.raw_bars,
        request.as_of,
        through=request.end,
        end=request.bar_end_at,
        observed_by=observed_by,
    )
    if not pairs:
        raise DataError("No completed available bars at the requested time")
    bars, raw = zip(*pairs, strict=True)
    daily = available_pairs(
        bundle.daily_context,
        bundle.raw_daily_context,
        request.as_of,
        end=raw[-1].end_at,
        observed_by=observed_by,
    )
    context, raw_context = zip(*daily, strict=True) if daily else ((), ())
    if bundle.timeframe == "1w" and bundle.raw_daily_context:
        complete = {
            bar.start_at
            for bar in weekly_bars(
                raw_context, bundle.sessions, week_start=bundle.instrument.week_start
            )
        }
        pairs = tuple((bar, original) for bar, original in pairs if bar.start_at in complete)
        if not pairs:
            raise DataError("No complete weeks are available")
        bars, raw = zip(*pairs, strict=True)
        daily = tuple((bar, original) for bar, original in daily if bar.end_at <= raw[-1].end_at)
        context, raw_context = zip(*daily, strict=True) if daily else ((), ())
    # Tushare known_at is when this factor version was downloaded. A frozen
    # replay can use that retrospective version but it is not LIVE evidence.
    factor_cutoff = observed_by if tushare_factors else request.as_of
    factors = tuple(
        point
        for point in bundle.factors
        if point.effective_date <= raw[-1].session_date
        and (factor_cutoff is None or point.known_at is None or point.known_at <= factor_cutoff)
    )
    tail_pending = any(
        raw[-1].end_at < bar.end_at
        and max(bar.usable_at, original.usable_at) <= request.as_of
        and (request.end is None or bar.session_date <= request.end)
        and (request.bar_end_at is None or bar.end_at <= request.bar_end_at)
        for bar, original in zip(bundle.bars, bundle.raw_bars, strict=True)
    )
    if (beyond_coverage or tail_pending) and "STALE_SNAPSHOT" not in provenance.warnings:
        provenance = provenance.model_copy(
            update={"warnings": provenance.warnings + ("STALE_SNAPSHOT",)}
        )
    if provenance.adjustment == "basis_date_qfq":
        if bundle.timeframe == "1w":
            if not raw_context:
                raise DataError(
                    "Weekly QFQ requires original daily bars; cannot adjust aggregated raw OHLC"
                )
            context = adjust_to_basis(raw_context, factors, basis_date=raw[-1].session_date)
            selected = {bar.start_at for bar in raw}
            bars = tuple(
                bar
                for bar in weekly_bars(
                    context, bundle.sessions, week_start=bundle.instrument.week_start
                )
                if bar.start_at in selected
            )
            raw = tuple(
                bar
                for bar in weekly_bars(
                    raw_context, bundle.sessions, week_start=bundle.instrument.week_start
                )
                if bar.start_at in selected
            )
        else:
            bars = adjust_to_basis(raw, factors)
            if raw_context:
                context = adjust_to_basis(raw_context, factors, basis_date=raw[-1].session_date)
        factor_hash = factor_price_digest(factors) if tushare_factors else digest(factors)
        provenance = provenance.model_copy(
            update={
                "basis_date": raw[-1].session_date,
                "factor_hash": factor_hash,
                "price_coordinate_id": digest(["sina", raw[-1].session_date, factor_hash]),
            }
        )
    elif provenance.basis_date != bars[-1].session_date:
        provenance = provenance.model_copy(update={"basis_date": bars[-1].session_date})
    bars = _analysis_availability(bars, pairs)
    context = _analysis_availability(context, daily)
    if (
        bundle.instrument.us_equity_calendar
        and provenance.adjustment == "provider_all"
        and provenance.provider_adjustment_generation
    ):
        # The source snapshot can hold a later prefix. Seal only the prices
        # admitted to this decision, while retaining the verified scale generation.
        prefix_basis = digest([[b.bar_id for b in raw], [b.bar_id for b in bars]])
        provenance = provenance.model_copy(
            update={
                "factor_hash": prefix_basis,
                "price_coordinate_id": digest(
                    [
                        "scoped-equity-prefix-basis-v1",
                        bundle.instrument.instrument_id,
                        provenance.provider_adjustment_generation,
                        bundle.timeframe,
                        prefix_basis,
                    ]
                ),
            }
        )
    us_halts = tuple(
        row
        for row in bundle.us_halts
        if row.resume.effective_at <= request.as_of
        and row.known_at <= (observed_by or request.as_of)
    )
    halt_ids = {row.evidence_id for row in us_halts}
    empty = tuple(
        row
        for row in bundle.no_trade_intervals
        if row.available_at <= request.as_of
        and (request.end is None or row.session_date <= request.end)
        and (request.bar_end_at is None or row.end_at <= request.bar_end_at)
        and (observed_by is None or row.usable_at <= observed_by)
        and set(row.halt_evidence_ids) <= halt_ids
    )
    last_expected = max(bars[-1].start_at, empty[-1].start_at) if empty else bars[-1].start_at
    return MarketDataBundle(
        instrument=bundle.instrument,
        timeframe=bundle.timeframe,
        as_of=request.as_of,
        bars=bars,
        raw_bars=raw,
        factors=factors,
        provenance=provenance,
        sessions=bundle.sessions,
        auxiliary=tuple(
            b
            for b in bundle.auxiliary
            if b.usable_at <= request.as_of
            and b.end_at <= raw[-1].end_at
            and (observed_by is None or b.observed_at <= observed_by)
        ),
        daily_context=context,
        raw_daily_context=raw_context,
        expected_bar_starts=tuple(t for t in bundle.expected_bar_starts if t <= last_expected),
        no_trade_intervals=empty,
        us_official_closes=tuple(
            row
            for row in bundle.us_official_closes
            if row.source_at <= request.as_of
            and row.observed_at <= (observed_by or request.as_of)
            and (request.end is None or row.session_date <= request.end)
            and (request.bar_end_at is None or row.source_at <= request.bar_end_at)
        ),
        us_halts=us_halts,
        native_index_boundary_points=tuple(
            row
            for row in bundle.native_index_boundary_points
            if row.nominal_at <= request.as_of
            and (observed_by is None or max(row.nominal_at, row.observed_at) <= observed_by)
            and (request.end is None or row.session_date <= request.end)
            and (request.bar_end_at is None or row.source_at <= request.bar_end_at)
        ),
    )


@dataclass(frozen=True)
class AnalysisContext:
    result: AnalysisResult
    qualified: tuple[WaveScenario, ...]
    anchors: tuple[BriefAnchor, ...]
    zigzags: tuple[ZigZagResult, ...] = ()
    projections: dict[str, Projection] = field(default_factory=dict)
    ranked_before_display: tuple[WaveScenario, ...] = ()


class AnalysisService:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or Settings()

    @staticmethod
    def restamp(result: AnalysisResult) -> AnalysisResult:
        """Assign the two non-business fields for this invocation."""
        return result.model_copy(update={"run_id": uuid4().hex, "analyzed_at": datetime.now(UTC)})

    def with_receipt_cutoff(
        self,
        request: AnalysisRequest,
        completed_fetch_at: datetime | None = None,
        *,
        bundle: MarketDataBundle | None = None,
    ) -> AnalysisRequest:
        """Freeze the evidence clock separately from the requested market window."""
        if request.mode != "LIVE" or (
            self.settings.analysis.engine_profile != "classical_v1"
            and (
                bundle is None
                or (
                    _provider_receipt_version(bundle) is None
                    and bundle.instrument.continuous_calendar is None
                    and bundle.instrument.scoped_us_calendar is None
                )
            )
        ):
            return request
        if request.evidence_as_of is not None:
            return request
        cutoff = completed_fetch_at if completed_fetch_at is not None else request.as_of
        if cutoff < request.as_of:
            raise DataError("LIVE evidence clock precedes the requested market window")
        return request.model_copy(update={"evidence_as_of": cutoff})

    def analyze(self, request: AnalysisRequest) -> AnalysisResult:
        from elliottwaver.data.workflow import fetch_bundle

        bundle = fetch_bundle(request, self.settings)
        return self.analyze_bundle(
            self.with_receipt_cutoff(request, datetime.now(UTC), bundle=bundle), bundle
        )

    def analyze_bundle(self, request: AnalysisRequest, bundle: MarketDataBundle) -> AnalysisResult:
        request = self.with_receipt_cutoff(
            request,
            bundle=bundle
            if bundle.instrument.continuous_calendar is not None
            or bundle.instrument.scoped_us_calendar
            else None,
        )
        return self.analyze_prepared(request, prepare_bundle(request, bundle))

    def analyze_prepared(
        self, request: AnalysisRequest, bundle: MarketDataBundle
    ) -> AnalysisResult:
        return self.analyze_with_context(request, bundle).result

    def weekly_background(self, request: AnalysisRequest, source: MarketDataBundle):
        request = self.with_receipt_cutoff(
            request, bundle=source if source.instrument.scoped_us_calendar else None
        )
        weekly_request = request.model_copy(
            update={"timeframe": "1w", "anchor": None, "anchor_at": None}
        )
        prepared = prepare_bundle(weekly_request, source)
        return self.analyze_with_context(weekly_request, prepared), prepared

    def background(self, request: AnalysisRequest, source: MarketDataBundle):
        from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES

        request = self.with_receipt_cutoff(
            request, bundle=source if source.instrument.scoped_us_calendar else None
        )
        target = BACKGROUND_TIMEFRAMES.get(request.timeframe)
        if target is None:
            return None
        derived = background_bundle(source, target, as_of=request.as_of)
        background_request = request.model_copy(
            update={"timeframe": target, "anchor": None, "anchor_at": None}
        )
        prepared = prepare_bundle(background_request, derived)
        return self.analyze_with_context(background_request, prepared), prepared

    def analyze_with_context(
        self,
        request: AnalysisRequest,
        bundle: MarketDataBundle,
        *,
        shared_budget: SearchBudget | None = None,
        summarize_short_history: bool = False,
    ) -> AnalysisContext:
        bars = bundle.bars
        config = self.settings
        classical = config.analysis.engine_profile == "classical_v1"
        advanced = config.analysis.engine_profile != "classic_v4"
        scoped = bundle.instrument.scoped_us_calendar is not None
        request = self.with_receipt_cutoff(request, bundle=bundle if scoped else None)
        live_evidence = (classical or scoped) and request.mode == "LIVE"
        proof_at = request.knowledge_cutoff if live_evidence else request.as_of
        if live_evidence and any(
            bar_available(bar, raw, True) > proof_at
            or max(bar.usable_at, raw.usable_at) > request.as_of
            for bar, raw in zip(bars, bundle.raw_bars, strict=True)
        ):
            raise DataError("LIVE prepared input exceeds the frozen market or receipt cutoff")
        if classical:
            if shared_budget is None:
                shared_budget = SearchBudget(
                    config.search.max_expansions, live_evidence=live_evidence
                )
            elif shared_budget.live_evidence != live_evidence:
                raise ValueError("search budget and evidence clocks disagree")
        short = len(bars) < 60 and summarize_short_history
        if not short:
            require_history(bars)
        anchor_details, warnings = select_anchor_details(bundle, request, config.analysis)
        anchors = tuple(sorted({item.date for item in anchor_details}))
        anchor_values = tuple(item.at or item.date for item in anchor_details)
        warnings = list(bundle.provenance.warnings + warnings)
        if short:
            warnings.append(f"SHORT_HISTORY: {len(bars)} of 60 completed bars; search not run")
        if len(bars) > config.analysis.max_analysis_bars:
            warnings.append(
                f"ANALYSIS_WINDOW_TRUNCATED: {len(bars)} bars available; "
                f"anchor search uses the latest {config.analysis.max_analysis_bars}"
            )
        if request.start and bars[0].session_date > request.start:
            warnings.append(
                f"DATA_START_CLIPPED: requested {request.start}; first bar {bars[0].session_date}"
            )
        if len(bars) < config.analysis.warmup_bars + config.analysis.min_anchor_bars:
            warnings.append("WARMUP_TRUNCATED: 可用历史不足完整预热与分析跨度")
        if not bundle.instrument.identity_verified:
            warnings.append("IDENTITY_UNVERIFIED: 证券身份来自离线输入，未经在线核实")
        gaps = missing_intervals(bundle, min(anchors))
        evidence_gaps = proof_gap_times(bundle, min(anchors)) if classical and gaps else ()
        if gaps:
            if request.allow_gaps:
                warnings.append(
                    f"ALLOWED_GAPS: {len(gaps)} unknown gaps, analysis continued by --allow-gaps"
                )
            else:
                warnings.append(f"UNKNOWN_SESSION_GAPS: 分析范围有{len(gaps)}个未知行情缺口")
        stale = "STALE_SNAPSHOT" in bundle.provenance.warnings
        if request.end and bundle.timeframe == "1d":
            eligible = [day for day in bundle.sessions if day <= request.end]
            stale = stale or bool(eligible and eligible[-1] != bars[-1].session_date)
        bad_range = (
            shared_budget.price_extents(bars, bundle.raw_bars).first_unverified(0, len(bars) - 1)
            if classical and shared_budget is not None
            else None
        )
        if bad_range is not None:
            raw, price = bundle.raw_bars[bad_range], bars[bad_range]
            sources = "/".join(dict.fromkeys((raw.range_source, price.range_source)))
            warnings.append(
                f"{WICK_UNVERIFIED}: {price.session_date} 行情的高低价口径为 {sources}，"
                "只展示收盘，不验证数浪或影线"
            )
        indicators = calculate(bars)
        zigzags = [
            extract(
                bars,
                indicators.atr,
                scale,
                bundle.instrument.tick_size,
                prefix_availability=classical,
                receipt_bars=bundle.raw_bars if live_evidence else None,
                record_conflicts=classical,
            )
            for scale in (config.analysis.scales if bad_range is None and not short else ())
        ]
        ambiguity_rows = ambiguity_evidence(zigzags, bundle.raw_bars, proof_at) if classical else ()
        if ambiguity_rows:
            warnings.append(
                f"{ZIGZAG_AMBIGUITY_WARNING}: 有 {len(ambiguity_rows)} 根 K 线的双向条件同时满足，"
                "未据此确定先后或起始方向。"
            )
        depth = config.search.max_subwave_depth
        interval_cache: ProofCache = (
            BoundedIntervalCache(config.search.classical_interval_cache_weight) if classical else {}
        )

        def certify(
            candidate: Candidate, work: SearchBudget, cache: ProofCache, variant: str | None
        ) -> ProofTree:
            builder = assemble_structure if classical else build_structure
            return builder(
                candidate,
                bars,
                zigzags,
                as_of=proof_at,
                coordinate_id=bundle.provenance.price_coordinate_id,
                depth=depth,
                budget=work,
                timeframe=request.timeframe,
                variant=variant,
                raw_bars=bundle.raw_bars,
                tick_size=bundle.instrument.tick_size,
                interval_cache=cache,
                classical=classical,
                gaps=evidence_gaps,
            )

        frontier = (
            ProofFrontier(
                lambda c, work, cache: certify(c, work, cache, c.variant),
                interval_cache,
                stratified=config.search.classical_retention_policy == "stratified_v1",
            )
            if isinstance(interval_cache, BoundedIntervalCache)
            else None
        )
        initial_expansions = shared_budget.expansions if shared_budget else 0
        initial_anchor_pruned = shared_budget.anchor_pruned if shared_budget else 0
        initial_rule_hits = shared_budget.interval_rule_cache_hits if shared_budget else 0
        initial_grammar_hits = shared_budget.interval_grammar_cache_hits if shared_budget else 0
        initial_stop_hits = shared_budget.interval_stop_cache_hits if shared_budget else 0
        initial_capacity_stops = shared_budget.mandatory_capacity_stops if shared_budget else 0
        initial_deferred = shared_budget.root_paths_deferred if shared_budget else 0
        initial_resumed = shared_budget.root_paths_resumed if shared_budget else 0
        initial_dead_ends = shared_budget.root_dead_ends if shared_budget else 0
        initial_shared_backbones = shared_budget.orthodox_backbones_reused if shared_budget else 0
        candidates, budget = (
            search(
                bars,
                zigzags,
                anchor_values,
                config.search,
                exact_anchor=request.anchor is not None or request.anchor_at is not None,
                tick_size=bundle.instrument.tick_size,
                advanced=advanced,
                budget=shared_budget,
                classical_as_of=proof_at if classical else None,
                evidence_bars=bundle.raw_bars if classical else None,
                gaps=evidence_gaps,
                on_proof_frontier=frontier,
            )
            if not short and bad_range is None and (not gaps or request.allow_gaps)
            else ([], None)
        )
        at_geometry_end = budget.expansions if budget else initial_expansions
        early_expansions = frontier.expansions if frontier is not None else 0
        geometry_expansions = at_geometry_end - initial_expansions - early_expansions
        deferred_compounds = budget.compound_outlines_deferred if classical and budget else ()
        if deferred_compounds:
            deferred_count = sum(row.outlines for row in deferred_compounds)
            warnings.append(
                f"{CAPACITY_REASON}: {deferred_count} 个复合调整轮廓的固定组件缺少同周期已确认拐点，暂不进入候选排名"
            )
        if bad_range is None and (request.anchor or request.anchor_at) and not candidates:
            warnings.append("EXPLICIT_ANCHOR_UNMATCHED: 指定锚点没有匹配合法的当前计数")
        parent_options = (
            parent_contexts(
                candidates,
                request.timeframe,
                classical=True,
                budget=budget,
                max_exact_links=config.search.classical_max_exact_parent_links,
            )
            if classical and candidates
            else {}
        )
        potential_parents = {
            link.parent_key
            for options in parent_options.values()
            for link in options
            if link.relation == "EXACT_LEG"
        }
        parent_links = {} if classical else attach_parent_context(candidates, request.timeframe)
        scenarios = []
        projections: dict[str, Projection] = {}
        excluded: list[tuple[float, float, str, Candidate]] = []
        structural_rejections = 0
        structure_proofs: dict[str, ProofTree] = {}
        proof_order = (
            proof_schedule(
                candidates, stratified=config.search.classical_retention_policy == "stratified_v1"
            )
            if classical
            else candidates
        )
        scoring_ranges = ScoringRanges(bars, indicators) if classical else None
        for candidate in proof_order:
            candidate_key = candidate.key
            options = parent_options.get(candidate_key, ())
            if classical:
                parent = options[0] if options else ParentLink()
            else:
                parent = parent_links[candidate_key]
            scenario_variant = candidate.variant if advanced else None
            structure = None
            if advanced:
                if candidate.template.name == "DIAGONAL" and parent.status == "VERIFIED":
                    if parent.wave_label in {"1", "A"}:
                        scenario_variant = "LEADING_DIAGONAL"
                    elif parent.wave_label in {"5", "C"}:
                        scenario_variant = "ENDING_DIAGONAL"
                confirmed_ends = all(is_confirmed(p, proof_at) for p in candidate.completed)
                if (
                    scenario_variant == "TRUNCATED_FIFTH"
                    or (not classical and scenario_variant == "DOUBLE_THREE")
                ) and (
                    candidate.developing
                    or (depth == 0 and not (classical and scenario_variant == "TRUNCATED_FIFTH"))
                    or not confirmed_ends
                ):
                    continue
                if parent.status == "VERIFIED" and not variant_allowed_in_parent(
                    scenario_variant, parent.parent_pattern, parent.wave_label
                ):
                    structural_rejections += 1
                    continue
                structure = frontier.completed(candidate) if frontier is not None else None
                if structure is None:
                    structure = certify(candidate, budget, interval_cache, scenario_variant)
                if structure.status == "REJECTED":
                    structural_rejections += 1
                    continue
                if (
                    classical
                    and candidate_key in potential_parents
                    and can_witness_parent(structure)
                ):
                    structure_proofs[candidate_key] = structure
                root = structure.nodes[0]
                if scenario_variant == "TRUNCATED_FIFTH":
                    nodes = {node.node_id: node for node in structure.nodes}
                    if not any(
                        leg.wave_label == "5"
                        and leg.status == "VERIFIED"
                        and leg.child_node_id in nodes
                        and nodes[leg.child_node_id].pattern_type in {"IMPULSE", "DIAGONAL"}
                        for leg in root.child_links
                    ):
                        continue
                verified_depth = root.verified_depth
                if not classical and scenario_variant == "DOUBLE_THREE" and verified_depth < 1:
                    continue
                if scenario_variant == "RUNNING_FLAT":
                    if not classical and verified_depth < 1:
                        continue
                    if classical and not any(
                        rule.rule_id == RUNNING_FLAT_PROOF and rule.status == "PASS"
                        for rule in root.rules
                    ):
                        scenario_variant = None
                short_c_proven = scenario_variant == "SHORT_C_ZIGZAG" and any(
                    rule.rule_id == SHORT_C_PROOF and rule.status == "PASS" for rule in root.rules
                )
                compound_proven = any(
                    rule.rule_id == COMPOUND_PROOF and rule.status == "PASS" for rule in root.rules
                )
                if (
                    scenario_variant not in {"TRUNCATED_FIFTH", "CONTRACTING_DIAGONAL"}
                    and verified_depth < 1
                    and not (classical and candidate.template.name == "DIAGONAL")
                    and not short_c_proven
                    and not compound_proven
                ):
                    scenario_variant = None
                # Scoring needs the fit, not the outer report or its display rows.
                # Resolve every proof and retain eligible parent witnesses before scoring.
                subwave = (
                    sum(leg.status == "VERIFIED" for leg in root.child_links)
                    / len(root.child_links)
                    if any(leg.status != "PENDING" for leg in root.child_links)
                    else None
                )
            else:
                certification = (
                    certify_subwaves(candidate, zigzags, config.analysis.scales, depth, bars)
                    if depth > 0
                    else SubwaveCertification("UNAVAILABLE", None, (), 0)
                )
                subwave = certification.fit
            breakdown = (
                score_draft(
                    candidate,
                    scoring_ranges,
                    volume_comparable=bundle.provenance.volume_comparable,
                    profile=config.scoring.profile,
                    subwave_fit=subwave,
                    impulse_alternation="G01" not in config.classical_guidance.disabled,
                )
                if scoring_ranges is not None
                else score(
                    candidate,
                    bars,
                    indicators,
                    volume_comparable=bundle.provenance.volume_comparable,
                    profile=config.scoring.profile,
                    subwave_fit=subwave,
                )
            )
            groups = {e.group for e in breakdown.evidence if e.status == "AVAILABLE"}
            reasons = []
            if breakdown.quality_score < config.scoring.min_quality:
                reasons.append("quality")
            if breakdown.coverage < config.scoring.min_coverage:
                reasons.append("coverage")
            if len(groups) < 2:
                reasons.append("groups")
            if reasons:
                if (
                    not any(rule.status == "FAIL" for rule in candidate.rules)
                    and breakdown.coverage >= config.scoring.min_coverage
                ):
                    excluded.append(
                        (
                            breakdown.quality_score,
                            breakdown.coverage,
                            "+".join(reasons),
                            candidate,
                        )
                    )
                continue
            if isinstance(breakdown, ScoreDraft):
                breakdown = breakdown.materialize()
            if structure is not None:
                if isinstance(structure, AssembledStructure):
                    structure = structure.materialize()
                nodes = {node.node_id: node for node in structure.nodes}
                evidence = tuple(
                    SubwaveLegEvidence(
                        leg=leg.wave_label,
                        status=(
                            "VERIFIED"
                            if leg.status == "VERIFIED"
                            else "UNAVAILABLE"
                            if leg.status == "PENDING"
                            else "UNVERIFIED"
                        ),
                        pattern=nodes[leg.child_node_id].pattern_type
                        if leg.child_node_id in nodes
                        else None,
                        point_count=len(nodes[leg.child_node_id].points)
                        if leg.child_node_id in nodes
                        else 0,
                        depth=depth,
                        reason=leg.reason_code or "子浪端点和硬规则通过",
                    )
                    for leg in structure.nodes[0].child_links
                )
                certification = SubwaveCertification(
                    "VERIFIED"
                    if structure.status == "VERIFIED"
                    else "UNAVAILABLE"
                    if subwave is None
                    else "UNVERIFIED",
                    subwave,
                    evidence,
                    structure.verified_depth,
                )
            observation_anchors = []
            conditions, zones, path = project(
                candidate,
                bars,
                float(indicators.atr[-1]),
                bundle.provenance.price_coordinate_id,
                proof_at,
                bundle.instrument.tick_size,
                timeframe=request.timeframe,
                exact_percentages=classical,
                observation_anchors=observation_anchors if classical else None,
            )
            projection = gate_projection(
                candidate,
                bars,
                bundle.provenance.price_coordinate_id,
                proof_at,
                bundle.instrument.tick_size,
                (conditions, zones, path),
                variant=scenario_variant,
                observation_anchors=observation_anchors,
            )
            completed_triangle = (
                classical
                and candidate.template.name == "TRIANGLE"
                and (candidate.stage == "COMPLETE")
            )
            if completed_triangle:
                conditions, zones, path = (), (), ()
                projection = project_completed_triangle(
                    None,
                    bars,
                    bundle.provenance.price_coordinate_id,
                    proof_at,
                    bundle.instrument.tick_size,
                    request.timeframe,
                )
            projections[candidate.key] = projection
            if projection.stop_hit:
                zones, path = (), ()
            bias = -candidate.direction if candidate.stage == "COMPLETE" else candidate.direction
            structure_status = structure.status if structure is not None else certification.status
            if config.search.max_subwave_depth == 0 and not (
                classical and structure_status == "VERIFIED"
            ):
                note = ("未启用子浪认证；当前为端点与价格规则候选",)
            elif structure_status == "VERIFIED" or certification.status == "VERIFIED":
                note = ("子浪规则认证通过",)
            elif structure_status in {"UNVERIFIED", "PENDING", "SEARCH_LIMITED", "REJECTED"}:
                note = ("子浪规则认证未完全通过，查看 subwave_evidence",)
            else:
                note = ("子浪证据不足，当前为端点与价格规则候选",)
            if advanced and structure is not None:
                note += (f"HIERARCHICAL_STRUCTURE: {structure.status}",)
            if parent.status == "PROVISIONAL":
                note += (f"PARENT_CONTEXT_PROVISIONAL: {parent.reason}",)
            if not zones:
                note += ("NO_FEASIBLE_TARGET: 当前没有符合方向及硬边界的未触及目标",)
            scenarios.append(
                WaveScenario(
                    scenario_id=candidate.key,
                    name=(
                        f"{'上涨' if candidate.direction > 0 else '下跌'}"
                        f"{TEMPLATE_LABELS.get(candidate.template.name, candidate.template.name)}"
                        f" · {candidate.stage}"
                    ),
                    pattern_type=candidate.template.name,
                    pattern_direction="UP" if candidate.direction > 0 else "DOWN",
                    next_leg_bias="UNKNOWN" if completed_triangle else "UP" if bias > 0 else "DOWN",
                    stage=candidate.stage,
                    degree="UNKNOWN"
                    if classical
                    else wave_degree(candidate.points, request.timeframe),
                    parent_context=parent.status,
                    parent_relation=parent.relation,
                    parent_scenario_id=parent.parent_key,
                    parent_pattern=parent.parent_pattern,
                    parent_degree=parent.parent_degree,
                    parent_wave_label=parent.wave_label,
                    parent_options=(),
                    subwave_status=(
                        "VERIFIED"
                        if structure is not None and structure.status == "VERIFIED"
                        else certification.status
                    ),
                    subwave_evidence=certification.evidence,
                    completed_waves=tuple(
                        WaveLabel(label=label, pivot=pivot)
                        for label, pivot in zip(
                            candidate.template.labels, candidate.completed, strict=False
                        )
                    ),
                    developing_tip=candidate.tip,
                    rules=structure.nodes[0].rules if classical and structure else candidate.rules,
                    score=breakdown,
                    conditions=conditions,
                    target_zones=zones,
                    projected_path=path,
                    discovered_scales=candidate.scales,
                    warnings=note,
                    structure=structure,
                    variant=scenario_variant,
                )
            )
        seen_excluded = set()
        for quality, coverage, reason, candidate in sorted(excluded, key=lambda item: -item[0])[:3]:
            points = " ".join(
                f"{label}={pivot.price:.2f}"
                for label, pivot in zip(candidate.template.labels, candidate.points, strict=False)
            )
            span = (
                f"{candidate.points[0].extreme_at.date()}→{candidate.points[-1].extreme_at.date()}"
            )
            message = (
                f"EXCLUDED_STRUCTURE: {candidate.template.name}/{candidate.stage} "
                f"q={quality:.1f} cov={coverage:.2f} reason={reason}; {span} {points}"
            )
            if message not in seen_excluded:
                seen_excluded.add(message)
                warnings.append(message)
        if classical and scenarios:
            by_key = {candidate.key: candidate for candidate in candidates}
            witnessed_scenarios = []
            option_models = {}
            option_rows_cache = {}
            for scenario in scenarios:
                options = certify_parent_options(
                    by_key[scenario.scenario_id],
                    parent_options[scenario.scenario_id],
                    structure_proofs,
                )
                parent_options[scenario.scenario_id] = options
                verified_roles = {
                    (link.parent_pattern, link.wave_label)
                    for link in options
                    if link.status == "VERIFIED"
                }
                parent = options[0] if options and len(verified_roles) <= 1 else ParentLink()
                # Same endpoint evidence often applies to several counts.
                # Reuse their immutable report rows rather than duplicating references.
                options_id = id(options)
                if options_id not in option_rows_cache:
                    option_rows = []
                    for link in options:
                        key = link.relation, link.parent_key, link.leg_number, link.child_node_id
                        if key not in option_models:
                            option_models[key] = link.option()
                        option_rows.append(option_models[key])
                    option_rows_cache[options_id] = (options, tuple(option_rows))
                witnessed_scenarios.append(
                    scenario.model_copy(
                        update={
                            "parent_context": parent.status,
                            "parent_relation": parent.relation,
                            "parent_scenario_id": parent.parent_key,
                            "parent_pattern": parent.parent_pattern,
                            "parent_degree": parent.parent_degree,
                            "parent_wave_label": parent.wave_label,
                            "parent_options": option_rows_cache[options_id][1],
                        }
                    )
                )
            scenarios = witnessed_scenarios
        if advanced and scenarios:
            ranked = {scenario.scenario_id: scenario for scenario in scenarios}
            retained = deduplicate_candidates(
                [candidate for candidate in candidates if candidate.key in ranked],
                tick_size=bundle.instrument.tick_size,
                ranked=ranked,
                exact_structure=classical,
            )
            scenarios = [
                ranked[candidate.key].model_copy(update={"discovered_scales": candidate.scales})
                for candidate in retained
            ]
        if structural_rejections:
            warnings.append(
                f"STRUCTURES_REJECTED: {structural_rejections} 个候选违反已核验子浪条件"
            )
        if (
            classical
            and scenarios
            and "G14" not in config.classical_guidance.disabled
            and config.classical_guidance.appearance_rank_weight > 0
        ):
            scenarios = apply_appearance_rank(
                scenarios,
                bundle,
                weight=config.classical_guidance.appearance_rank_weight,
                as_of=proof_at,
                market_at=request.as_of,
                live=live_evidence,
            )
        qualified, _ = weight_scenarios(
            scenarios, config.scoring.temperature, max(1, len(scenarios))
        )
        ranked_before_display = qualified
        display_limit = request.top_k or config.analysis.top_k
        index_decision = classical and bundle.instrument.asset_type == "INDEX"
        # A presentation limit must not change the proof budget left for window checks.
        proof_limit = 20 if classical else display_limit
        proof_rows = qualified[:proof_limit]
        leading_wave2_expansions = 0
        if (
            classical
            and proof_rows
            and budget is not None
            and "G16" not in config.classical_guidance.disabled
        ):
            before = budget.expansions
            proof_rows = attach_leading_wave2_evidence(
                proof_rows,
                bundle,
                zigzags,
                proof_at,
                budget,
                interval_cache,
                evidence_gaps,
            )
            leading_wave2_expansions = budget.expansions - before
            qualified = proof_rows + qualified[len(proof_rows) :]
        if classical and qualified:
            estimator = DegreeEstimator(bundle, live=live_evidence)
            estimates = {}

            def estimate(key: str):
                points = by_key[key].points
                endpoints = points[0], points[-1]
                if endpoints not in estimates:
                    estimates[endpoints] = estimator.estimate(*endpoints, proof_at)
                return estimates[endpoints]

            enriched = []
            character_tape = WaveCharacterTape(bundle, indicators)
            decision_ranks = distinct_structure_ranks(qualified, bundle) if index_decision else {}
            for pos, scenario in enumerate(qualified):
                # A near-scoring complete triangle needs the same thrust projection even
                # when its card is hidden. Others already have their typed projection.
                triangle = scenario.pattern_type == "TRIANGLE" and scenario.stage == "COMPLETE"
                if pos >= display_limit and not (
                    index_decision
                    and (
                        pos + 1 in decision_ranks
                        or (
                            triangle
                            and config.index_guidance.competing_score(
                                qualified[0].score.quality_score,
                                scenario.score.quality_score,
                                scenario.score.coverage,
                            )
                        )
                    )
                ):
                    enriched.append(scenario)
                    continue
                scenario = scenario.model_copy(
                    update={
                        "degree_estimate": estimate(scenario.scenario_id),
                        "parent_options": tuple(
                            option.model_copy(
                                update={"parent_degree_estimate": estimate(option.parent_key)}
                            )
                            if option.status == "VERIFIED"
                            else option
                            for option in scenario.parent_options
                        ),
                    }
                )
                guidance = build_classical_guidance(
                    scenario,
                    bundle,
                    as_of=proof_at,
                    disabled=config.classical_guidance.disabled,
                    live=live_evidence,
                    market_at=request.as_of,
                    character_tape=character_tape,
                )
                updates = {"classical_guidance": guidance}
                if triangle:
                    projection = project_completed_triangle(
                        guidance,
                        bars,
                        bundle.provenance.price_coordinate_id,
                        proof_at,
                        bundle.instrument.tick_size,
                        request.timeframe,
                    )
                    projections[scenario.scenario_id] = projection
                    updates.update(
                        next_leg_bias=projection.advance_direction,
                        conditions=tuple(item.condition for item in projection.conditions),
                        target_zones=() if projection.stop_hit else projection.zones,
                        projected_path=() if projection.stop_hit else projection.path,
                    )
                enriched.append(scenario.model_copy(update=updates))
            qualified = tuple(enriched)
        displayed = qualified[:display_limit]
        impulse_details, eligible_details = (
            retain_impulse_details(
                qualified,
                len(displayed),
                bundle,
                as_of=proof_at,
                market_at=request.as_of,
                live=live_evidence,
                include_g17="G17" not in config.classical_guidance.disabled,
            )
            if classical and len(qualified) > len(displayed)
            else ((), 0)
        )
        compound_stages, eligible_stages = (
            retain_compound_stages(qualified) if classical else ((), 0)
        )
        omitted = max(0, 1 - sum(s.relative_weight for s in displayed)) if qualified else 0
        warnings.extend(
            f"PARENT_CONTEXT_PROVISIONAL: {scenario.scenario_id} "
            + (
                parent_options[scenario.scenario_id][0].reason
                if classical
                else parent_links[scenario.scenario_id].reason
            )
            for scenario in displayed
            if scenario.parent_context == "PROVISIONAL"
        )
        degrees = {scenario.degree for scenario in displayed if scenario.degree != "UNKNOWN"}
        if len(degrees) > 1:
            warnings.append(
                "MIXED_DEGREE_SCENARIOS: "
                + ", ".join(sorted(degrees))
                + "; compare counts within the same degree"
            )
        status = (
            "OK"
            if displayed and displayed[0].score.quality_score >= config.scoring.unclear_below
            else "UNCLEAR"
        )
        if budget and budget.truncated:
            status = "SEARCH_LIMITED"
        if bad_range is not None or (gaps and not request.allow_gaps):
            status = "INSUFFICIENT_DATA"
        if stale and not short:
            status = "STALE_DATA"
        if short:
            status = "INSUFFICIENT_DATA"
        ambiguity = "HIGH"
        if len(displayed) == 1 and displayed[0].score.quality_score >= 70:
            ambiguity = "MEDIUM"
        elif len(displayed) > 1:
            margin = displayed[0].score.quality_score - displayed[1].score.quality_score
            if displayed[0].score.quality_score >= 70 and margin >= 15 and status == "OK":
                ambiguity = "LOW"
        diagnostics = SearchDiagnostics(
            expansions=budget.expansions if budget else 0,
            geometry_expansions=geometry_expansions if classical else None,
            compound_outlines_deferred=deferred_compounds,
            root_paths_deferred=budget.root_paths_deferred - initial_deferred
            if classical and budget
            else None,
            root_paths_resumed=budget.root_paths_resumed - initial_resumed
            if classical and budget
            else None,
            root_dead_ends=budget.root_dead_ends - initial_dead_ends
            if classical and budget
            else None,
            orthodox_backbones_reused=budget.orthodox_backbones_reused - initial_shared_backbones
            if classical and budget
            else None,
            root_frontier_stop=budget.root_frontier_stop if classical and budget else None,
            root_retention=budget.root_retention if classical and budget else None,
            proof_expansions=(budget.expansions - at_geometry_end + early_expansions)
            if classical and budget
            else None,
            frontier_proof_expansions=early_expansions if frontier is not None else None,
            leading_wave2_proof_expansions=leading_wave2_expansions,
            frontier_proof_attempts=frontier.attempted if frontier is not None else None,
            frontier_proof_group_count=(
                len(frontier.groups_attempted)
                if frontier is not None and frontier.stratified
                else None
            ),
            frontier_proofs_reused=frontier.reused if frontier is not None else None,
            interval_rule_cache_hits=budget.interval_rule_cache_hits - initial_rule_hits
            if classical and budget
            else None,
            interval_grammar_cache_hits=budget.interval_grammar_cache_hits - initial_grammar_hits
            if classical and budget
            else None,
            interval_stop_cache_hits=budget.interval_stop_cache_hits - initial_stop_hits
            if classical and budget
            else None,
            mandatory_capacity_stops=budget.mandatory_capacity_stops - initial_capacity_stops
            if classical and budget
            else None,
            anchor_unreachable_branches=budget.anchor_pruned - initial_anchor_pruned
            if classical and budget
            else None,
            pruned=budget.pruned if budget else 0,
            search_truncated=budget.truncated if budget else False,
            cache_hits=budget.cache_hits if advanced and budget else 0,
            truncation_reason=(
                ",".join(sorted(budget.cutoffs)) if advanced and budget and budget.cutoffs else None
            ),
            candidates_found=len(candidates),
            candidates_qualified=len(scenarios),
            anchors=anchors,
            anchor_times=tuple(item.at for item in anchor_details if item.at),
            pivot_counts={
                str(scale): len(zz.confirmed)
                for scale, zz in zip(config.analysis.scales, zigzags, strict=True)
            }
            if bad_range is None and not short
            else {},
            zigzag_ambiguities=ambiguity_rows,
        )
        engine_profile = f"/{config.analysis.engine_profile}" if advanced else ""
        result = AnalysisResult(
            run_id=uuid4().hex,
            result_digest="",
            last_bar_end_at=bundle.raw_bars[-1].end_at,
            schema_version="1.1" if advanced else "1.0",
            engine_version=f"{engine_rules_version(config)}/{config.scoring.profile}{engine_profile}",
            config_hash=config.computation_hash,
            input_snapshot_id=bundle.snapshot_id,
            instrument=bundle.instrument,
            timeframe=request.timeframe,
            as_of=request.as_of,
            evidence_as_of=request.evidence_as_of if live_evidence else None,
            market_asof=bars[-1].session_date,
            analyzed_at=datetime.now(UTC),
            mode=request.mode,
            status=status,
            ambiguity=ambiguity,
            latest_price=bars[-1].close,
            latest_raw_close=bundle.raw_bars[-1].close,
            price_coordinate_id=bundle.provenance.price_coordinate_id,
            feed=bundle.provenance.feed,
            adjustment=bundle.provenance.adjustment,
            observation_scope=WaveObservationScope(
                timeframe=request.timeframe,
                purpose=observation_purpose(request.timeframe),
                start_at=bundle.raw_bars[0].start_at,
                end_at=bundle.raw_bars[-1].end_at,
                last_session=bundle.raw_bars[-1].session_date,
                bar_count=len(bars),
                first_raw_bar_id=bundle.raw_bars[0].bar_id,
                last_raw_bar_id=bundle.raw_bars[-1].bar_id,
            )
            if classical
            else None,
            scenarios=displayed,
            impulse_details=impulse_details,
            impulse_details_eligible=eligible_details,
            compound_stage_details=compound_stages,
            compound_stages_eligible=eligible_stages,
            omitted_weight=omitted,
            diagnostics=diagnostics,
            warnings=tuple(warnings),
        )
        identity = digest(
            result.model_dump(
                mode="json", exclude={"run_id", "result_digest", "analyzed_at", "mode"}
            )
        )
        return AnalysisContext(
            result.model_copy(update={"result_digest": identity}),
            qualified,
            anchor_details,
            tuple(zigzags),
            projections,
            ranked_before_display=ranked_before_display,
        )
