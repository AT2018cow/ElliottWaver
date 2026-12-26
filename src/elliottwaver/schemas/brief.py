"""Strict contract for the one-page close brief."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.classical_guidance import ClassicalGuidance
from elliottwaver.schemas.equity_watch import EquityIntradayWatch, IndependentPlanRead
from elliottwaver.schemas.index_context import IndexContext
from elliottwaver.schemas.index_plan import IndexCompetition, IndexGuidance, PlanStructureEvidence
from elliottwaver.schemas.leg_check import LegReview
from elliottwaver.schemas.market import (
    Contract,
    DailyFallbackAudit,
    USCoverage,
    USEquityCalendar,
    USNativeIndexCalendar,
    USOfficialClose,
)
from elliottwaver.schemas.outlook import BriefOutlook, OutlookPeriod
from elliottwaver.schemas.us_desk import USEquityDesk
from elliottwaver.schemas.us_index_desk import USIndexDesk
from elliottwaver.schemas.wave import (
    Degree,
    DegreeEstimate,
    LevelCondition,
    ParentContext,
    Pattern,
    PivotPoint,
    PriceZone,
    StructureStatus,
    SubwaveStatus,
    WaveLabel,
    WaveObservationScope,
    WaveParentOption,
    WaveRelation,
    WaveStructure,
    pivot_within,
    scoped_proof_clock,
    verify_leading_wave2_reference,
    verify_scenario_channel_scope,
    verify_scenario_diagonal_targets,
    verify_scenario_golden_sections,
    verify_scenario_retracement_scope,
    verify_scenario_wave_multiples,
    verify_triangle_thrust_parent,
    wave_multiple_scope,
)
from elliottwaver.schemas.wave_evidence import WaveEvidence
from elliottwaver.timeframes import Timeframe
from elliottwaver.util import digest


class BriefAnchor(Contract):
    date: date
    origin: Literal["EXPLICIT", "MACRO_HIGH", "MACRO_LOW", "FALLBACK"]
    background_timeframe: Timeframe | Literal["1mo"] | None = None
    at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    confirmed_at: AwareDatetime | None = None


class BriefWindow(Contract):
    start: date
    end: date
    bar_count: int = Field(ge=1)
    anchors: tuple[date, ...]
    anchor_details: tuple[BriefAnchor, ...] = ()
    anchor_times: tuple[AwareDatetime, ...] = Field((), exclude_if=lambda value: not value)
    start_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    end_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    fallback: bool = False
    primary_pattern_start: date | None = None


class BriefCard(Contract):
    scenario_id: str
    original_rank: int = Field(ge=1)
    structure_key: str
    count_key: str | None = Field(None, exclude_if=lambda value: value is None)
    role: Literal["PRIMARY", "ALTERNATE"]
    difference: str
    name: str
    pattern_type: Pattern
    variant: str | None = Field(None, exclude_if=lambda value: value is None)
    pattern_direction: Literal["UP", "DOWN"]
    next_leg_bias: Literal["UP", "DOWN", "UNKNOWN"]
    stage: str
    degree: Degree
    degree_estimate: DegreeEstimate | None = Field(None, exclude_if=lambda value: value is None)
    parent_context: ParentContext
    parent_pattern: Pattern | None = None
    parent_degree: Degree | None = None
    parent_wave_label: str | None = None
    parent_options: tuple[WaveParentOption, ...] = Field((), exclude_if=lambda value: not value)
    subwave_status: SubwaveStatus
    quality_score: float = Field(ge=0, le=100)
    appearance_rank_bonus: float = Field(0, ge=0, le=5, exclude_if=lambda value: value == 0)
    coverage: float = Field(ge=0, le=1)
    relative_weight: float = Field(ge=0, le=1)
    conditions: tuple[LevelCondition, ...] = ()
    target_zones: tuple[PriceZone, ...] = ()
    warnings: tuple[str, ...] = ()
    structure: WaveStructure | None = Field(None, exclude_if=lambda value: value is None)
    classical_guidance: ClassicalGuidance | None = Field(
        None, exclude_if=lambda value: value is None
    )
    forecasts: tuple["BriefForecast", ...] = Field((), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def verify_channel_tree(self):
        verify_scenario_channel_scope(self.structure, self.classical_guidance)
        verify_scenario_retracement_scope(self.structure, self.classical_guidance)
        verify_leading_wave2_reference(self.structure, self.classical_guidance)
        verify_scenario_diagonal_targets(
            self.structure, self.classical_guidance, self.parent_options
        )
        verify_scenario_golden_sections(self.structure, self.classical_guidance)
        verify_scenario_wave_multiples(self.structure, self.classical_guidance, self.scenario_id)
        if self.classical_guidance is not None and any(
            leg.pattern is not None and leg.pattern != self.pattern_type
            for leg in self.classical_guidance.leg_character
        ):
            raise ValueError("wave character must use its own issued pattern")
        verify_triangle_thrust_parent(
            self.classical_guidance, self.pattern_type, self.stage, self.parent_options
        )
        return self


class BriefIssue(Contract):
    code: str
    scope: str
    message: str


class BriefMarketReading(Contract):
    state: Literal["CHECKED", "LATE", "STALE", "GAPS", "RANGE_UNVERIFIED", "UNKNOWN"]
    last_end_at: AwareDatetime
    expected_session: date | None = None
    expected_end_at: AwareDatetime | None = None
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def coherent_calendar_reading(self):
        if (self.expected_session is None) != (self.expected_end_at is None):
            raise ValueError("market reading needs a complete expected interval")
        if self.state == "CHECKED" and (
            self.last_end_at != self.expected_end_at or self.limitations
        ):
            raise ValueError("a checked market reading requires the expected input")
        return self


class BriefSearchReading(Contract):
    state: Literal["NOT_TRUNCATED", "TRUNCATED", "NOT_RUN"]
    reasons: tuple[str, ...] = ()
    root_phase: str | None = None

    @model_validator(mode="after")
    def coherent_limits(self):
        if self.state != "TRUNCATED" and (self.reasons or self.root_phase):
            raise ValueError("search limits require a truncated search")
        return self


class ObservationReference(Contract):
    """A static report annotation, not a runtime trigger or plan."""

    scenario_id: str
    timeframe: Timeframe
    snapshot_id: str
    price_coordinate_id: str
    pivot_id: str
    extreme_raw_bar_id: str
    confirmation_raw_bar_id: str
    known_at: AwareDatetime
    condition: LevelCondition
    advances_stage: Literal[True] | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def advancing_condition(self):
        if self.advances_stage and self.condition.kind != "CONFIRMATION":
            raise ValueError("a static advance must cite a confirmation condition")
        return self

    def implies(self, other: "ObservationReference") -> bool:
        a, b = self.condition, other.condition
        if (self.timeframe, self.snapshot_id, a.coordinate_id, a.side, a.op[0]) != (
            other.timeframe,
            other.snapshot_id,
            b.coordinate_id,
            b.side,
            b.op[0],
        ):
            return False
        if a.price == b.price:
            return a.op == b.op or len(a.op) == 1
        return a.price > b.price if a.op.startswith(">") else a.price < b.price


class DecisionCount(Contract):
    scenario_id: str
    structure_key: str
    rank: int = Field(ge=1)
    pattern: Pattern
    stage: str
    direction: Literal["UP", "DOWN", "UNKNOWN"]
    proof: StructureStatus | None
    root_witnesses: tuple[tuple[str, str | None], ...] = ()
    references: tuple[ObservationReference, ...] = ()

    @model_validator(mode="after")
    def owned_references(self):
        if any(r.scenario_id != self.scenario_id or r.timeframe != "1d" for r in self.references):
            raise ValueError("observation belongs to a different count or timeframe")
        return self

    @property
    def continuity_key(self) -> str:
        # Routine refreshes can change the coordinate and re-stamp witness receipts.
        # Re-observing the same still-active terms keeps the original clock.
        # A changed price, operator, role, or confirmed witness starts a different watch.
        return digest(
            [
                self.structure_key,
                self.direction,
                self.root_witnesses,
                [
                    (
                        r.condition.kind,
                        r.condition.side,
                        r.condition.op,
                        r.condition.price,
                        r.advances_stage,
                        r.extreme_raw_bar_id,
                        r.confirmation_raw_bar_id,
                    )
                    for r in self.references
                ],
            ]
        )


class WatchTerms(Contract):
    symbol: str
    feed: str
    adjustment: str
    mode: Literal["LIVE", "FROZEN_DATA_REPLAY", "POINT_IN_TIME_REPLAY"]
    retrospective: bool
    policy_hash: str
    origin_session: date
    origin_snapshot: str
    signal_raw_bar_id: str
    issued_at: AwareDatetime
    count: DecisionCount
    short_sessions: int = Field(ge=1)
    periods: tuple[OutlookPeriod, ...] = Field(min_length=1)
    daily_buffer_minutes: int | None = Field(
        ge=15, le=120, default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def frozen_window(self):
        if (
            not self.count.references
            or self.short_sessions > len(self.periods)
            or self.periods[0].start_at < self.issued_at
            or self.periods[0].end_session <= self.origin_session
            or any(p.sessions != (p.end_session,) for p in self.periods)
            or any(
                a.end_at >= b.start_at for a, b in zip(self.periods, self.periods[1:], strict=False)
            )
            or any(
                r.known_at > self.issued_at or r.condition.active_from > self.issued_at
                for r in self.count.references
            )
        ):
            raise ValueError("hypothesis requires witnessed conditions and full future sessions")
        return self


class WatchTouch(Contract):
    reference_index: int = Field(ge=0)
    session: date
    raw_bar_id: str
    observable_at: AwareDatetime


WatchState = Literal[
    "WAITING",
    "TOUCHED",
    "EXPIRED",
    "AMBIGUOUS",
    "INCOMPLETE",
    "REVISED",
    "NOT_COMPARABLE",
    "POLICY_CHANGED",
]


class HypothesisWatch(Contract):
    watch_id: str
    terms: WatchTerms
    state: WatchState = "WAITING"
    short_state: WatchState = "WAITING"
    touches: tuple[WatchTouch, ...] = ()
    checked_through: date | None = None
    checked_snapshot: str | None = None
    origin_readable_at: AwareDatetime | None = None
    first_gap_reason: (
        Literal["SESSION_MISSING", "RECEIPT_NOT_AVAILABLE", "UNVERIFIED_BAR"] | None
    ) = Field(None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def bound_evidence(self):
        ends = {period.end_session: period.end_at for period in self.terms.periods}
        if self.watch_id != digest(self.terms) or any(
            h.reference_index >= len(self.terms.count.references)
            or h.session not in ends
            or h.observable_at < ends[h.session]
            for h in self.touches
        ):
            raise ValueError("observation identity or hit outside its issuing terms")
        if self.state in {"TOUCHED", "AMBIGUOUS"} and not self.touches:
            raise ValueError("an observed change requires a source bar")
        return self


class InterpretationChange(Contract):
    lineage: str
    first_session: date
    first_rank: int = Field(ge=1)
    origin: str | None = None
    prior: str | None = None
    previous_owner: str | None = None
    previous_rank: int | None = Field(None, ge=1)
    owner: str | None
    rank: int | None = Field(ge=1)
    watch_id: str | None
    kind: Literal[
        "NEW",
        "CONTINUES",
        "PROMOTED",
        "SUPPORTED",
        "THINNER",
        "SUCCESSOR",
        "BRANCHED",
        "CONFLICT",
        "CHALLENGED",
        "NOT_REPRODUCED",
        "SEARCH_LIMITED",
        "REVISED",
        "NOT_COMPARABLE",
        "POLICY_CHANGED",
        "TERMS_CHANGED",
    ]
    earlier_state: WatchState | None = None
    short_state: WatchState | None = None
    swing_state: WatchState | None = None
    known_at: AwareDatetime | None = None
    proof_changes: tuple[str, ...] = ()
    branches: tuple[str, ...] = ()


class WaveHistory(Contract):
    version: Literal["1.0"] = "1.0"
    previous: str | None
    changes: tuple[InterpretationChange, ...]
    additional: tuple[HypothesisWatch, ...] = ()

    def bind(self, b):
        decision = b.index_decision
        if (
            not decision
            or not b.wave_evidence
            or self.previous != (b.previous.previous_digest if b.previous else None)
        ):
            raise ValueError("missing wave history parent")
        watches = {w.watch_id: w for w in (*decision.watches, *self.additional)}
        if len(watches) != len(decision.watches) + len(self.additional):
            raise ValueError("duplicate wave observation")
        for w in self.additional:
            t = w.terms
            if (t.symbol, t.feed, t.mode, t.adjustment, t.retrospective) != (
                b.symbol,
                b.feed,
                b.mode,
                b.adjustment,
                b.retrospective,
            ):
                raise ValueError("foreign wave terms")
        seen = set()
        for c in self.changes:
            if (
                c.lineage in seen
                or c.first_session > b.market_asof
                or (c.known_at and c.known_at > (b.evidence_as_of or b.as_of))
            ):
                raise ValueError("duplicate or future interpretation")
            seen.add(c.lineage)
            if c.watch_id:
                w = watches.get(c.watch_id)
                # A scope change can close an old observation without importing foreign terms.
                if (
                    w is None
                    and c.kind == c.short_state == c.swing_state == "NOT_COMPARABLE"
                    and c.earlier_state in {"WAITING", "INCOMPLETE"}
                    and c.owner is None
                    and c.rank is None
                    and self.previous
                    and c.prior
                    and c.origin
                    and len(c.watch_id) == 64
                ):
                    continue
                if not w or (w.short_state, w.state) != (c.short_state, c.swing_state):
                    raise ValueError("wrong interpretation watch")


class DecisionEvent(Contract):
    owner: str
    reference_index: int = Field(ge=0)
    # Each pair names the count and its own witnessed condition implied by this event.
    implications: tuple[tuple[str, int], ...]


class IndexDecision(Contract):
    policy_hash: str
    version: Literal["1.0"] = "1.0"
    competition: IndexCompetition
    counts: tuple[DecisionCount, ...]
    short_sessions: int = Field(ge=1)
    swing_sessions: int = Field(ge=1)
    periods: tuple[OutlookPeriod, ...]
    events: tuple[DecisionEvent, ...] = ()
    watches: tuple[HypothesisWatch, ...] = ()

    @model_validator(mode="after")
    def complete_window(self):
        if self.short_sessions > self.swing_sessions or (
            self.periods and len(self.periods) != self.swing_sessions
        ):
            raise ValueError("decision horizons do not match their frozen sessions")
        if len({w.watch_id for w in self.watches}) != len(self.watches):
            raise ValueError("duplicate observation in history")
        by_rank = {c.rank: c for c in self.counts}
        refs = {c.scenario_id: c.references for c in self.counts}
        if len(refs) != len(self.counts) or len(by_rank) != len(self.counts):
            raise ValueError("duplicate decision rank or candidate")
        for item in (
            self.competition.primary,
            self.competition.opposing,
            self.competition.unresolved,
        ):
            if item and (
                item.rank not in by_rank
                or (by_rank[item.rank].scenario_id, by_rank[item.rank].direction)
                != (item.scenario_id, item.direction)
            ):
                raise ValueError("decision count does not match its ranked witness")
        anchors = {
            (owner, i): ref
            for owner, conditions in refs.items()
            for i, ref in enumerate(conditions)
        }
        emitted = [(e.owner, e.reference_index) for e in self.events]
        if len(emitted) != len(anchors) or set(emitted) != set(anchors):
            raise ValueError("each frozen reference requires one observation event")
        for event in self.events:
            trigger = anchors[event.owner, event.reference_index]
            implied = tuple(key for key, other in anchors.items() if trigger.implies(other))
            if event.implications != implied:
                raise ValueError("observation consequences do not follow the frozen inequalities")
        return self


class BriefReading(Contract):
    version: Literal["1.0"] = "1.0"
    market: BriefMarketReading
    search: BriefSearchReading
    observation_references: tuple[ObservationReference, ...] = ()


class BriefPeriod(Contract):
    timeframe: Timeframe
    status: Literal["OK", "UNCLEAR", "INSUFFICIENT_DATA", "STALE_DATA", "SEARCH_LIMITED"]
    market_asof: date
    input_snapshot_id: str
    result_digest: str
    price_coordinate_id: str
    window: BriefWindow
    observation_scope: WaveObservationScope | None = Field(
        None, exclude_if=lambda value: value is None
    )
    cards: tuple[BriefCard, ...] = ()
    omitted_weight: float = Field(0, ge=0, le=1)
    omitted_top_k_count: int | None = Field(None, ge=0)
    omitted_top_k_weight: float | None = Field(None, ge=0, le=1)
    issues: tuple[BriefIssue, ...] = ()
    reading: BriefReading | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def no_background_observation_references(self):
        if self.reading and self.reading.observation_references:
            raise ValueError("static observation references belong to the main timeframe")
        return self


class BriefCrossTimeframe(Contract):
    state: Literal["ALIGNED", "CONFLICT", "UNDETERMINED", "NOT_AVAILABLE"]
    primary_bias: Literal["UP", "DOWN", "UNKNOWN"]
    weekly_bias: Literal["UP", "DOWN", "UNKNOWN"] | None = None
    primary_market_asof: date
    weekly_market_asof: date | None = None
    background_timeframe: Timeframe | Literal["1mo"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    background_bias: Literal["UP", "DOWN", "UNKNOWN"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    background_market_asof: date | None = Field(None, exclude_if=lambda value: value is None)
    reason: str


ForecastSignalPhase = Literal[
    "OVERNIGHT", "PRE_MARKET", "REGULAR", "POST_MARKET", "INDEX_GTH", "INDEX_RTH", "SESSION", "WEEK"
]


class ForecastMarketEvidence(Contract):
    instrument_id: str = Field(min_length=1)
    nominal_delay_minutes: int = Field(ge=0, le=120)
    signal_phase: ForecastSignalPhase
    signal_start_at: AwareDatetime


class BriefForecast(Contract):
    event_id: str
    status: Literal[
        "APPROVED",
        "UNCALIBRATED",
        "INSUFFICIENT_EVIDENCE",
        "OUT_OF_SCOPE",
        "UNDEFINED_EVENT",
        "UNSUPPORTED_BIN",
        "MODEL_INVALID",
    ]
    horizon_sessions: int = Field(ge=1)
    horizon_unit: Literal["SESSIONS", "WEEKS", "BARS"] = "SESSIONS"
    probabilities: dict[str, float] | None = None
    model_id: str | None = None
    model_expires_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    reason: str | None = None
    scenario_id: str | None = None
    outlook_version: str | None = Field(None, exclude_if=lambda value: value is None)
    outlook_slot: str | None = Field(None, exclude_if=lambda value: value is None)
    sample_count: int | None = None
    calibration_end: date | None = None
    scope: dict | None = None
    signal_phase: ForecastSignalPhase | None = Field(None, exclude_if=lambda value: value is None)


BriefCard.model_rebuild()


class GroupingReading(Contract):
    """A qualified reading kept for a shared endpoint, apart from the outlook ranking."""

    scenario_id: str
    count_key: str
    structure_key: str | None = Field(None, exclude_if=lambda value: value is None)
    structure_evidence: PlanStructureEvidence | None = Field(
        None, exclude_if=lambda value: value is None
    )
    original_rank: int | None = Field(None, ge=1)
    pattern_type: Literal["IMPULSE", "FLAT"]
    stage: Literal["W3_DEVELOPING", "W5_DEVELOPING", "C_DEVELOPING"]
    proof_status: StructureStatus
    fixed_waves: tuple[WaveLabel, ...]
    shared_point: PivotPoint
    conditions: tuple[LevelCondition, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def evidence_matches_count(self):
        if self.structure_evidence is not None and (
            self.structure_key is None or self.structure_evidence.count_key != self.count_key
        ):
            raise ValueError("grouping evidence must identify the issued count and structure")
        return self


class GroupingAlternative(Contract):
    """The same price extreme used as a developing tip or a confirmed flat B."""

    bar_id: str
    extension: GroupingReading
    flat: GroupingReading

    @model_validator(mode="after")
    def shared_extreme(self):
        a, b = self.extension, self.flat
        if (
            (a.pattern_type, b.pattern_type) != ("IMPULSE", "FLAT")
            or a.stage not in {"W3_DEVELOPING", "W5_DEVELOPING"}
            or b.stage != "C_DEVELOPING"
            or a.scenario_id == b.scenario_id
            or a.count_key == b.count_key
            or any(r.proof_status == "REJECTED" for r in (a, b))
            or a.shared_point.state != "DEVELOPING"
            or b.shared_point.state != "CONFIRMED"
            or len(b.fixed_waves) != 3
            or b.fixed_waves[-1].label != "B"
            or b.fixed_waves[-1].pivot != b.shared_point
            or (
                a.shared_point.index,
                a.shared_point.extreme_bar_id,
                a.shared_point.extreme_at,
                a.shared_point.kind,
                a.shared_point.price,
            )
            != (
                b.shared_point.index,
                b.shared_point.extreme_bar_id,
                b.shared_point.extreme_at,
                b.shared_point.kind,
                b.shared_point.price,
            )
        ):
            raise ValueError("grouping alternatives must use the same extreme in different roles")
        return self


class GroupingConditionHit(Contract):
    condition: LevelCondition
    bar_id: str
    session: date
    observed: float = Field(gt=0)
    observable_at: AwareDatetime
    after_gap: bool = False


class GroupingFollowup(Contract):
    scenario_id: str
    count_key: str
    pattern_type: Literal["IMPULSE", "FLAT"]
    stage: Literal["W3_DEVELOPING", "W5_DEVELOPING", "C_DEVELOPING"]
    status: Literal[
        "NO_HIT", "OBSERVED", "INVALIDATED", "AMBIGUOUS", "INCOMPLETE", "NOT_COMPARABLE"
    ]
    hits: tuple[GroupingConditionHit, ...] = ()


class BriefPrevious(Contract):
    change: Literal[
        "FIRST_RECORD",
        "SAME_COUNT",
        "ALTERNATE_PROMOTED",
        "STAGE_ADVANCED",
        "COUNT_CHANGED",
        "TIP_MOVED",
        "HARD_INVALIDATED",
        "EVIDENCE_CHANGED",
        "SEARCH_LIMITED",
        "CONFIG_CHANGED",
        "DATA_REVISED",
        "NOT_COMPARABLE",
    ]
    reason: str
    previous_digest: str | None = None
    previous_market_asof: date | None = None
    previous_as_of: AwareDatetime | None = None
    previous_last_bar_end_at: AwareDatetime | None = Field(
        None, exclude_if=lambda value: value is None
    )
    previous_path: str | None = None
    structure_change: str | None = None
    data_revision: Literal["NONE", "REVISED", "NOT_COMPARABLE"] = "NONE"
    revision_count: int = Field(0, ge=0)
    factor_revision_count: int = Field(0, ge=0)
    triggered_conditions: tuple[LevelCondition, ...] = ()
    events: tuple[dict, ...] = Field((), exclude_if=lambda value: not value)
    input_change: str | None = Field(None, exclude_if=lambda value: value is None)
    grouping_followups: tuple[GroupingFollowup, ...] = Field((), exclude_if=lambda value: not value)


class WindowParticipant(Contract):
    start: date
    scenario_id: str | None = None
    structure_key: str | None = None
    next_leg_bias: Literal["UP", "DOWN", "UNKNOWN"] = "UNKNOWN"
    status: str
    reason: str


class BriefWindowComparison(Contract):
    state: Literal[
        "SAME_COUNT",
        "CHANGED_COUNT_SAME_BIAS",
        "CHANGED_BIAS",
        "INCONCLUSIVE",
        "NOT_APPLICABLE",
    ]
    primary_scenario_id: str | None = None
    alternate_scenario_id: str | None = None
    alternate_start: date | None = None
    alternate_bar_count: int | None = Field(None, ge=1)
    participants: tuple[WindowParticipant, ...] = Field((), exclude_if=lambda value: not value)
    total_expansions: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    search_limits: tuple[str, ...] = Field((), exclude_if=lambda value: not value)
    reason: str


class USCoreCloseView(Contract):
    state: Literal["AVAILABLE", "CONFLICT", "UNVERIFIED"]
    evidence: USOfficialClose | None = None

    @model_validator(mode="after")
    def has_evidence_when_available(self):
        if (self.state == "AVAILABLE") != (self.evidence is not None):
            raise ValueError("official close state disagrees with its evidence")
        return self


class Brief(Contract):
    schema_version: Literal["1.0", "1.1", "1.2", "1.3", "1.4"] = "1.1"
    brief_digest: str
    source_snapshot_id: str
    symbol: str
    continuous_instrument_id: str | None = Field(None, exclude_if=lambda value: value is None)
    us_equity_calendar: USEquityCalendar | None = Field(
        None, exclude_if=lambda value: value is None
    )
    us_native_index_calendar: USNativeIndexCalendar | None = Field(
        None, exclude_if=lambda value: value is None
    )
    us_archive_profile: str | None = Field(
        None, pattern=r"^us-archive-v1:[^/]+$", exclude_if=lambda value: value is None
    )
    us_archive_series: str | None = Field(None, exclude_if=lambda value: value is None)
    as_of: AwareDatetime
    evidence_as_of: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    mode: str
    issuance_required: Literal[True] | None = Field(None, exclude_if=lambda value: value is None)
    engine_version: str
    config_hash: str
    generated_at: AwareDatetime
    timeframe: Timeframe
    timeframe_reason: str
    status: Literal["OK", "UNCLEAR", "INSUFFICIENT_DATA", "STALE_DATA", "SEARCH_LIMITED"]
    market_asof: date
    input_snapshot_id: str
    result_digest: str
    price_coordinate_id: str
    feed: str
    adjustment: str
    daily_fallback: DailyFallbackAudit | None = Field(None, exclude_if=lambda value: value is None)
    us_core_close: USCoreCloseView | None = Field(None, exclude_if=lambda value: value is None)
    us_coverage: tuple[USCoverage, ...] = Field((), exclude_if=lambda value: not value)
    us_equity_desk: USEquityDesk | None = Field(None, exclude_if=lambda value: value is None)
    us_index_desk: USIndexDesk | None = Field(None, exclude_if=lambda value: value is None)
    us_index_archive_receipt_cutoff: AwareDatetime | None = Field(
        None, exclude_if=lambda value: value is None
    )
    equity_intraday_watch: EquityIntradayWatch | None = Field(
        None, exclude_if=lambda value: value is None
    )
    equity_independent_tracks: tuple[IndependentPlanRead, ...] = Field(
        (), exclude_if=lambda value: not value
    )
    latest_price: float = Field(gt=0)
    last_bar_end_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    last_bar_id: str | None = Field(None, exclude_if=lambda value: value is None)
    last_bar_available_at: AwareDatetime | None = Field(
        None, exclude_if=lambda value: value is None
    )
    last_bar_observed_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    window: BriefWindow
    observation_scope: WaveObservationScope | None = Field(
        None, exclude_if=lambda value: value is None
    )
    cards: tuple[BriefCard, ...] = ()
    grouping_alternatives: tuple[GroupingAlternative, ...] = Field(
        (), max_length=2, exclude_if=lambda value: not value
    )
    omitted_weight: float = Field(0, ge=0, le=1)
    omitted_top_k_count: int | None = Field(None, ge=0)
    omitted_top_k_weight: float | None = Field(None, ge=0, le=1)
    issues: tuple[BriefIssue, ...] = ()
    reading: BriefReading | None = Field(None, exclude_if=lambda value: value is None)
    weekly_state: Literal["NOT_REQUESTED", "AVAILABLE", "INSUFFICIENT_DATA"] = "NOT_REQUESTED"
    weekly: BriefPeriod | None = None
    background_state: Literal["NOT_REQUESTED", "AVAILABLE", "INSUFFICIENT_DATA"] = Field(
        "NOT_REQUESTED", exclude_if=lambda value: value == "NOT_REQUESTED"
    )
    background: BriefPeriod | None = Field(None, exclude_if=lambda value: value is None)
    cross_timeframe: BriefCrossTimeframe | None = None
    window_comparison: BriefWindowComparison | None = None
    previous: BriefPrevious | None = None
    forecasts: tuple[BriefForecast, ...] = ()
    forecast_market: ForecastMarketEvidence | None = Field(
        None, exclude_if=lambda value: value is None
    )
    forecast_status: Literal["UNCALIBRATED", "APPROVED", "INSUFFICIENT_EVIDENCE"] = "UNCALIBRATED"
    model_approved_at: AwareDatetime | None = None
    retrospective: bool = False
    decision_atr: float | None = Field(None, ge=0)
    outcome_dates: tuple[date, ...] = ()
    wave_relations: tuple[WaveRelation, ...] = Field((), exclude_if=lambda value: not value)
    outlook: BriefOutlook | None = Field(None, exclude_if=lambda value: value is None)
    index_context: IndexContext | None = Field(None, exclude_if=lambda value: value is None)
    index_guidance: IndexGuidance | None = Field(None, exclude_if=lambda value: value is None)
    evolution: WaveHistory | None = Field(None, exclude_if=lambda value: value is None)
    leg_review: LegReview | None = Field(None, exclude_if=lambda value: value is None)
    wave_evidence: WaveEvidence | None = Field(None, exclude_if=lambda value: value is None)
    index_decision: IndexDecision | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def scoped_reading(self):
        as_known = self.evidence_as_of or self.as_of
        if self.evolution:
            self.evolution.bind(self)
        if legs := self.leg_review:
            if (
                legs.context == "RECAP"
                or legs.cutoff != as_known
                or legs.signal_input != self.input_snapshot_id
                or (
                    legs.context == "DAILY"
                    and (
                        self.timeframe != "1d"
                        or not self.wave_evidence
                        or any(
                            q.owner not in {c.scenario_id for c in self.wave_evidence.counts}
                            or q.snapshot != self.input_snapshot_id
                            for q in legs.questions
                        )
                    )
                )
                or (legs.context == "INTRADAY" and self.timeframe != "15m")
            ):
                raise ValueError("leg evidence is not bound to this brief")
        if evidence := self.wave_evidence:
            d = self.index_decision
            if (
                not d
                or not self.reading
                or evidence.snapshot != self.input_snapshot_id
                or evidence.coordinate != self.price_coordinate_id
                or evidence.signal != self.last_bar_id
                or evidence.cutoff != as_known
                or evidence.market != self.reading.market.state
                or evidence.search != self.status
                or evidence.pool != d.competition.qualified_count
                or tuple(h.sessions for h in evidence.horizons)
                != (d.short_sessions, d.swing_sessions)
            ):
                raise ValueError("current evidence must bind to the frozen decision")
            evidence.check_schedule(d.periods)
            ranks = {c.rank: c for c in evidence.counts}
            if any(
                c.rank not in ranks or ranks[c.rank].scenario_id != c.scenario_id for c in d.counts
            ):
                raise ValueError("current evidence differs from decision witnesses")
        archive_receipt = self.us_index_archive_receipt_cutoff
        if archive_receipt is not None and (
            self.mode != "FROZEN_DATA_REPLAY"
            or self.us_index_desk is None
            or self.us_index_desk.receipt_cutoff != archive_receipt
        ):
            raise ValueError("historical receipt cutoff requires its frozen native series reading")
        if (desk := self.us_index_desk) is not None and (
            desk.native.symbol != self.symbol
            or desk.native.feed != self.feed
            or desk.native.snapshot_id != self.input_snapshot_id
            or desk.native.timeframe != self.timeframe
            or desk.market_cutoff != self.as_of
            or (desk.receipt_cutoff or self.as_of) > (archive_receipt or as_known)
            or (
                desk.next_native_condition
                and desk.next_native_condition.coordinate_id != self.price_coordinate_id
            )
            or self.us_equity_calendar is not None
            or self.continuous_instrument_id is not None
        ):
            raise ValueError("index reading must bind to the report's native series and cutoff")
        if self.us_equity_desk is not None:
            if (
                self.us_native_index_calendar
                or self.us_archive_profile
                or self.continuous_instrument_id
            ):
                raise ValueError("the U.S. equity desk requires the listed security's own series")
            self.us_equity_desk.validate_cutoffs(self.as_of, as_known)
        if watch := self.equity_intraday_watch:
            if not self.us_equity_calendar or not self.timeframe.endswith("m"):
                raise ValueError("an independent equity watch requires a scoped intraday brief")
            if (terms := watch.terms) is not None and (
                (
                    terms.scope,
                    terms.feed,
                    terms.adjustment,
                    terms.timeframe,
                    terms.price_coordinate_id,
                    terms.input_snapshot_id,
                    terms.source_snapshot_id,
                )
                != (
                    self.us_equity_calendar,
                    self.feed,
                    self.adjustment,
                    self.timeframe,
                    self.price_coordinate_id,
                    self.input_snapshot_id,
                    self.source_snapshot_id,
                )
                or terms.confirmation.confirmed_at > as_known
                or not any(
                    (card.scenario_id, card.structure_key)
                    == (terms.scenario_id, terms.structure_key)
                    for card in self.cards
                )
            ):
                raise ValueError("an independent watch must use the brief's own evidence and scope")
        if self.equity_independent_tracks and (
            not self.us_equity_calendar
            or not self.timeframe.endswith("m")
            or len({track.plan_digest for track in self.equity_independent_tracks})
            != len(self.equity_independent_tracks)
            or any(
                track.timeframe != self.timeframe
                or track.origin_readable_at > as_known
                or (
                    track.lifecycle is not None
                    and (
                        track.lifecycle.snapshot_id != self.input_snapshot_id
                        or any(t.observable_at > as_known for t in track.lifecycle.transitions)
                    )
                )
                for track in self.equity_independent_tracks
            )
        ):
            raise ValueError(
                "independent tracking exceeds its market series, timeframe or receipt cutoff"
            )
        if self.index_context is not None:
            context = self.index_context
            if context.session_gaps or context.known_us_halts or context.event_evidence_as_of:
                if (
                    context.as_of != self.as_of
                    or (
                        context.event_evidence_as_of is not None
                        and context.event_evidence_as_of != as_known
                    )
                    or (
                        not self.us_equity_calendar
                        and (context.session_gaps or context.known_us_halts)
                    )
                    or any(
                        row.known_at is not None and row.known_at > as_known
                        for row in context.session_gaps
                    )
                    or any(
                        row.halt.symbol != self.symbol
                        or row.known_at > as_known
                        or row.resume.effective_at > self.as_of
                        for row in context.known_us_halts
                    )
                    or any(
                        max(event.announcement_at, event.received_at) > as_known
                        for window in context.events
                        for event in window.events
                    )
                ):
                    raise ValueError(
                        "market context uses evidence outside the declared report cutoff"
                    )
        if self.index_guidance is not None and any(
            track.intraday_witness is not None and track.intraday_witness.readable_at > as_known
            for track in self.index_guidance.tracks
        ):
            raise ValueError("carried intraday observation was not yet published")
        tracking = self.index_context.intraday if self.index_context is not None else None
        if tracking is not None and any(
            track.prior_lifecycle is not None and track.prior_lifecycle.readable_at > as_known
            for track in tracking.tracks
        ):
            raise ValueError("prior intraday observation was not yet published")
        if (
            self.index_context is not None
            and self.index_context.intraday is not None
            and any(
                lifecycle is not None
                and (
                    not (self.us_equity_calendar or self.us_native_index_calendar)
                    or self.timeframe != track.confirmation_timeframe
                    or (self.us_native_index_calendar and self.timeframe != "15m")
                    or lifecycle.snapshot_id != self.input_snapshot_id
                    or any(
                        event.observable_at > (self.evidence_as_of or self.as_of)
                        for event in lifecycle.transitions
                    )
                )
                for track in self.index_context.intraday.tracks
                if (lifecycle := track.lifecycle) is not None
            )
        ):
            raise ValueError("scoped intraday lifecycle is outside the report evidence")
        if self.index_guidance is not None and any(
            plan is not None
            and (
                (plan.equity.session_profile if plan.equity else None) != self.us_equity_calendar
                or plan.native_index_calendar != self.us_native_index_calendar
                or (plan.archive_index.session_profile if plan.archive_index else None)
                != self.us_archive_profile
                or (
                    plan.archive_index is not None
                    and plan.archive_index.publisher_series_id != self.us_archive_series
                )
                or (
                    (plan.intraday_binding is not None or plan.archive_index is not None)
                    and (plan.symbol, plan.feed, plan.adjustment)
                    != (self.symbol, self.feed, self.adjustment)
                )
            )
            for plan in (track.plan for track in self.index_guidance.tracks)
        ):
            raise ValueError("plan market scope does not match the brief")
        if self.us_native_index_calendar and (
            self.symbol != "VIX"
            or self.us_equity_calendar is not None
            or self.continuous_instrument_id is not None
            or self.feed != "yahoo-index"
            or self.adjustment != "none"
        ):
            raise ValueError("native index brief has non-native evidence")
        profile = self.us_equity_calendar or self.us_native_index_calendar
        if (self.us_archive_profile is None) != (self.us_archive_series is None) or (
            self.us_archive_profile is not None
            and (
                profile
                or self.mode != "FROZEN_DATA_REPLAY"
                or (
                    self.index_guidance is not None
                    and not self.us_archive_profile.startswith("us-archive-v1:INDEX_PUBLICATION:")
                )
            )
        ):
            raise ValueError("archive reports must retain their own frozen observational scope")
        forecast_market = self.forecast_market
        if forecast_market is not None:
            from elliottwaver.data.scoped_forecast_calendar import forecast_signal_phase

            if (
                profile is None
                or self.last_bar_end_at is None
                or self.last_bar_end_at > self.as_of
                or forecast_signal_phase(
                    self.symbol,
                    profile,
                    self.timeframe,
                    self.market_asof,
                    forecast_market.signal_start_at,
                    self.last_bar_end_at,
                )
                != forecast_market.signal_phase
            ):
                raise ValueError("forecast signal is outside the declared market interval")
        for item in self.forecasts:
            scope = item.scope or {}
            if scope.get("session_profile") != profile or (
                profile is not None
                and (
                    forecast_market is None
                    or item.signal_phase != forecast_market.signal_phase
                    or scope.get("nominal_delay_minutes") != forecast_market.nominal_delay_minutes
                    or (scope.get("instrument_ids") or {}).get(self.symbol)
                    != forecast_market.instrument_id
                    or self.timeframe not in scope.get("timeframes", ())
                    or self.feed not in scope.get("feed", ())
                    or self.adjustment not in scope.get("adjustment", ())
                    or (item.status == "APPROVED") != bool(item.probabilities)
                )
            ):
                raise ValueError("probability model scope does not match the brief signal")
        if close := self.us_core_close:
            if self.us_equity_calendar is None or (
                close.evidence is not None
                and (
                    close.evidence.symbol != self.symbol
                    or close.evidence.session_date != self.market_asof
                    or close.evidence.source_at > self.as_of
                    or close.evidence.observed_at > (self.evidence_as_of or self.as_of)
                )
            ):
                raise ValueError("official close lies outside the brief subject or evidence cutoff")
        if decision := self.index_decision:
            if not self.reading or self.timeframe != "1d":
                raise ValueError("index decision requires a daily evidence reading")
            if any(
                r.snapshot_id != self.input_snapshot_id
                or r.price_coordinate_id != self.price_coordinate_id
                or r.condition.coordinate_id != r.price_coordinate_id
                or not r.known_at <= r.condition.active_from <= (self.evidence_as_of or self.as_of)
                or self.reading.market.state != "CHECKED"
                for c in decision.counts
                for r in c.references
            ):
                raise ValueError("index count conditions outside the decision evidence")
            if any(
                (w.terms.symbol, w.terms.mode, w.terms.retrospective)
                != (self.symbol, self.mode, self.retrospective)
                for w in decision.watches
            ):
                raise ValueError("hypothesis belongs to another symbol or lineage")
            if any(
                h.observable_at > (self.evidence_as_of or self.as_of)
                for watch in decision.watches
                for h in watch.touches
            ):
                raise ValueError("observation touch lies beyond the evidence cutoff")
            if self.index_guidance and self.index_guidance.competition != decision.competition:
                raise ValueError("formal and observational readings use different pools")
        if self.reading is None:
            return self
        cutoff = self.evidence_as_of or self.as_of
        if self.reading.market.last_end_at != self.last_bar_end_at:
            raise ValueError("market reading is not from the brief tail")
        for view in (self, self.weekly, self.background):
            if view is None or view.reading is None:
                continue
            market = view.reading.market
            if market.last_end_at > self.as_of or (
                market.expected_end_at is not None and market.expected_end_at > self.as_of
            ):
                raise ValueError("market reading extends beyond its decision")
            if view is not self and view.window.end_at not in (None, market.last_end_at):
                raise ValueError("market reading is not from the background tail")
        cards = {card.scenario_id: card for card in self.cards}
        seen = set()
        for ref in self.reading.observation_references:
            card = cards.get(ref.scenario_id)
            root = (
                next(
                    (
                        node
                        for node in card.structure.nodes
                        if node.node_id == card.structure.root_id
                    ),
                    None,
                )
                if card is not None and card.structure
                else None
            )
            key = (ref.scenario_id, ref.condition)
            if (
                key in seen
                or self.reading.market.state != "CHECKED"
                or ref.timeframe != self.timeframe
                or ref.snapshot_id != self.input_snapshot_id
                or ref.condition.coordinate_id != ref.price_coordinate_id
                or ref.price_coordinate_id != self.price_coordinate_id
                or not ref.known_at <= ref.condition.active_from <= cutoff
                or card is None
                or ref.condition not in card.conditions
                or root is None
                or not any(
                    point.pivot.pivot_id == ref.pivot_id
                    and point.pivot.state in {"CONFIRMED", "SEED"}
                    and point.pivot.confirmed_at == ref.known_at
                    and point.pivot.price == ref.condition.price
                    and point.price_coordinate_id == ref.price_coordinate_id
                    and point.bar_id == ref.extreme_raw_bar_id
                    and point.raw_confirmation_bar_id == ref.confirmation_raw_bar_id
                    and point.confirmation_bar_end_at is not None
                    for point in root.points
                )
            ):
                raise ValueError(
                    "static observation reference lacks its issuing condition and proof"
                )
            seen.add(key)
        return self

    @model_validator(mode="after")
    def valid_evidence_window(self):
        if (fallback := self.daily_fallback) is not None and (
            self.feed != fallback.selected_feed
            or self.timeframe != "1d"
            or (
                self.mode == "LIVE"
                and (
                    self.as_of != fallback.market_cutoff
                    or self.market_asof != fallback.session
                    or fallback.evidence_cutoff > (self.evidence_as_of or self.generated_at)
                    or self.last_bar_observed_at not in (None, fallback.candidate_received_at)
                )
            )
        ):
            raise ValueError("daily fallback audit does not match the issuing brief")
        if (scope := self.observation_scope) is not None and (
            not scope.matches(self.timeframe, self.market_asof, self.as_of)
            or scope.end_at != self.last_bar_end_at
        ):
            raise ValueError("observation scope is outside its issuing window")
        for period in (self.weekly, self.background):
            if (
                period is not None
                and (scope := period.observation_scope) is not None
                and (not scope.matches(period.timeframe, period.market_asof, self.as_of))
            ):
                raise ValueError("background observation scope is outside its issuing window")
        if self.evidence_as_of is not None and (
            self.mode != "LIVE"
            or self.evidence_as_of < self.as_of
            or self.last_bar_observed_at is None
            or self.last_bar_observed_at > self.evidence_as_of
        ):
            raise ValueError("invalid LIVE evidence window")
        if self.last_bar_observed_at is not None and self.evidence_as_of is None:
            raise ValueError("receipt evidence needs its LIVE cutoff")
        if scoped_proof_clock(self.engine_version):
            cutoff = self.evidence_as_of or self.as_of
            live = self.mode == "LIVE"
            trees = (
                card.structure
                for view in (self, self.weekly, self.background)
                if view is not None
                for card in view.cards
            )
            if (
                any(
                    tree is not None and not tree.proof_clock_within(self.as_of, cutoff, live=live)
                    for tree in trees
                )
                or any(
                    (
                        row.structure is not None
                        and not row.structure.proof_clock_within(self.as_of, cutoff, live=live)
                    )
                    or (
                        row.parent_evidence is not None
                        and any(
                            not pivot_within(wave.pivot, self.as_of, cutoff)
                            for wave in row.parent_evidence.waves
                        )
                    )
                    for row in self.wave_relations
                )
                or any(
                    not pivot_within(pivot, self.as_of, cutoff)
                    for pair in self.grouping_alternatives
                    for reading in (pair.extension, pair.flat)
                    for pivot in (
                        reading.shared_point,
                        *(wave.pivot for wave in reading.fixed_waves),
                    )
                )
            ):
                raise ValueError("wave proof is outside the issuing market or receipt cutoff")
        if self.grouping_alternatives and not self.engine_version.endswith("/classical_v1"):
            raise ValueError("alternative groupings require the classical profile")
        for group in self.grouping_alternatives:
            for reading in (group.extension, group.flat):
                if any(
                    condition.coordinate_id != self.price_coordinate_id
                    for condition in reading.conditions
                ):
                    raise ValueError("grouping conditions must use the issuing price coordinate")
                if reading is group.flat and (
                    reading.shared_point.confirmed_at is None
                    or reading.shared_point.confirmed_at > (self.evidence_as_of or self.as_of)
                ):
                    raise ValueError("the flat B endpoint must be confirmed by issuance")
        for relation in self.wave_relations:
            if relation.structure is not None and (
                clue := relation.structure.expanding_action_clue()
            ):
                cutoff = self.evidence_as_of or self.as_of
                if (
                    self.timeframe != "1d"
                    or clue.known_at > cutoff
                    or relation.parent_evidence is None
                    or any(
                        wave.pivot.extreme_at > self.as_of
                        or (
                            wave.pivot.confirmed_at is not None and wave.pivot.confirmed_at > cutoff
                        )
                        for wave in relation.parent_evidence.waves
                    )
                    or any(
                        p.price_coordinate_id != self.price_coordinate_id
                        or p.pivot.extreme_at > self.as_of
                        or (
                            self.mode == "LIVE"
                            and any(
                                t is not None and t > cutoff
                                for t in (p.extreme_observed_at, p.confirmation_observed_at)
                            )
                        )
                        for p in clue.points
                    )
                ):
                    raise ValueError("expanding action clue is outside the issuing evidence scope")
            if (b_ratio := relation.triangle_b_retracement) is not None and (
                b_ratio.coordinate_id != self.price_coordinate_id
                or b_ratio.known_at > (self.evidence_as_of or self.as_of)
            ):
                raise ValueError("B retracement is outside the issuing evidence scope")
            if (triangle := relation.owned_triangle_root()) is not None and (
                triangle.timeframe != self.timeframe
                or relation.relative_degree.known_at > (self.evidence_as_of or self.as_of)
                or any(
                    p.price_coordinate_id != self.price_coordinate_id
                    or p.pivot.extreme_at > self.as_of
                    for p in triangle.points
                )
            ):
                raise ValueError("cross-period triangle is outside the issuing evidence scope")
            if (confluence := relation.target_confluence) is not None and (
                self.timeframe != "1d"
                or self.weekly is None
                or self.weekly.timeframe != "1w"
                or confluence.coordinate_id != self.price_coordinate_id
                or confluence.coordinate_id != self.weekly.price_coordinate_id
                or confluence.known_at > (self.evidence_as_of or self.as_of)
                or any(origin.source_end_at > self.as_of for origin in confluence.parent_origins)
                or self.last_bar_end_at is None
                or confluence.evaluation_known_at < self.last_bar_end_at
            ):
                raise ValueError("price confluence is outside the issuing time or price basis")
            if relation.ratio_multiples and not wave_multiple_scope(
                relation.multiple_root(),
                relation.ratio_multiples,
                timeframe=self.timeframe,
                coordinate=self.price_coordinate_id,
                market_at=self.as_of,
                cutoff=self.evidence_as_of or self.as_of,
            ):
                raise ValueError(
                    "period wave multiple is outside the issuing cutoff or price scope"
                )
            if relation.structure is not None and not relation.structure.nested_alternatives_within(
                self.price_coordinate_id, self.as_of, self.evidence_as_of or self.as_of
            ):
                raise ValueError(
                    "cross-period nested triangle is outside the issuing evidence scope"
                )
            if (guidance := relation.classical_guidance) is not None:
                cutoff = self.evidence_as_of or self.as_of
                diagonal = relation.diagonal_retracement_root() if guidance.observations else None
                if (
                    not guidance.observations_within(
                        self.price_coordinate_id, cutoff, self.feed, market_at=self.as_of
                    )
                    or (
                        diagonal is not None
                        and (
                            diagonal.timeframe != self.timeframe
                            or any(
                                point.price_coordinate_id != self.price_coordinate_id
                                or point.pivot.extreme_at > self.as_of
                                for point in diagonal.points
                            )
                        )
                    )
                    or any(
                        rail.known_at > cutoff or rail.coordinate_id != self.price_coordinate_id
                        for rail in guidance.channels
                    )
                    or any(event.known_at > cutoff for event in guidance.channel_events)
                    or (
                        guidance.triangle_thrust is not None
                        and not guidance.triangle_thrust.within(
                            self.price_coordinate_id, self.as_of, cutoff
                        )
                    )
                ):
                    raise ValueError("cross-period guidance is outside the issuing evidence scope")
        for card in self.cards:
            if card.structure is not None and not card.structure.leading_wave2_within(
                self.price_coordinate_id,
                self.timeframe,
                self.as_of,
                self.evidence_as_of or self.as_of,
                live=self.mode == "LIVE",
            ):
                raise ValueError("leading wave-2 evidence is outside the issuing evidence scope")
            if card.structure is not None and not card.structure.nested_alternatives_within(
                self.price_coordinate_id, self.as_of, self.evidence_as_of or self.as_of
            ):
                raise ValueError("nested triangle is outside the issuing evidence scope")
            if (
                observed := card.classical_guidance
            ) is not None and not observed.observations_within(
                self.price_coordinate_id,
                self.evidence_as_of or self.as_of,
                self.feed,
                market_at=self.as_of,
            ):
                raise ValueError("guidance is outside the issuing evidence scope")
            if observed is not None and observed.multiples:
                tree = card.structure
                root = (
                    next((n for n in tree.nodes if n.node_id == tree.root_id), None)
                    if tree
                    else None
                )
                if not wave_multiple_scope(
                    root,
                    observed.multiples,
                    timeframe=self.timeframe,
                    coordinate=self.price_coordinate_id,
                    market_at=self.as_of,
                    cutoff=self.evidence_as_of or self.as_of,
                ):
                    raise ValueError("wave multiple is outside the issuing cutoff or price scope")
            if (
                (guide := card.classical_guidance) is not None
                and ((thrust := guide.triangle_thrust) is not None)
                and not thrust.within(
                    self.price_coordinate_id, self.as_of, self.evidence_as_of or self.as_of
                )
            ):
                raise ValueError("triangle thrust is outside the issuing evidence scope")
        if (market := self.index_context) is not None and market.wave_constituents:
            cutoff = self.evidence_as_of or self.as_of
            cards = {card.scenario_id: card for card in self.cards}
            keys = set()
            for item in market.wave_constituents:
                card = cards.get(item.scenario_id)
                guide = card.classical_guidance if card is not None else None
                key = (item.scenario_id, item.method, item.label)
                if (
                    guide is None
                    or key in keys
                    or market.main_snapshot_id != self.input_snapshot_id
                    or item.timeframe != self.timeframe
                    or item.known_at > cutoff
                    or item.dataset_sha256 != market.dataset_sha256
                    or item.windows[-1].end_at > self.as_of
                ):
                    raise ValueError("constituent wave evidence is outside the issued count scope")
                keys.add(key)
                if item.method == "LEG_BREADTH":
                    leg = next(
                        (leg for leg in guide.leg_character if leg.label == item.label), None
                    )
                    if (
                        leg is None
                        or (item.windows[0].bar_ids, item.windows[1].bar_ids)
                        != ((leg.left.bar_id,), (leg.right.bar_id,))
                        or item.known_at < leg.known_at
                        or leg.right.price == leg.left.price
                        or item.direction != ("UP" if leg.right.price > leg.left.price else "DOWN")
                    ):
                        raise ValueError("wave breadth must use this card's exact leg evidence")
                else:
                    native = item.method.replace("VOLUME_PROXY", "NATIVE_VOLUME")
                    label = "3/1" if native.endswith("3_VS_1") else "5/3"
                    if item.label != label or not any(
                        row.method == native
                        and row.status in {"NO_VOLUME", "NONCOMPARABLE"}
                        and row.known_at is not None
                        and row.known_at <= item.known_at
                        for row in guide.character_comparisons
                    ):
                        raise ValueError(
                            "constituent proxy cannot replace an issued native observation"
                        )
        return self

    @property
    def rich_comparison(self) -> bool:
        return (
            self.schema_version == "1.2"
            or (
                self.schema_version in {"1.3", "1.4"}
                and self.engine_version.endswith(("/hierarchical_v1", "/classical_v1"))
            )
            or self.timeframe.endswith("m")
        )

    forecast_note: str = "价格概率尚未校准；当前只提供条件情景与候选权重。"


def forecast_message(status: str) -> str:
    return {
        "APPROVED": "下表显示通过发布验证的事件概率及各事件状态。",
        "INSUFFICIENT_EVIDENCE": "当前事件缺少可发布的概率证据。",
        "UNCALIBRATED": "价格概率尚未校准。当前提供条件情景和候选权重。",
    }[status]
