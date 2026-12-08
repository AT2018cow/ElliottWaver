"""Frozen single-index guidance and append-only observation contracts."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.market import Contract, USEquityCalendar, USNativeIndexCalendar
from elliottwaver.schemas.outlook import OutlookPeriod
from elliottwaver.schemas.wave import LevelCondition, PriceZone
from elliottwaver.timeframes import IntradayTimeframe, Timeframe
from elliottwaver.util import digest

PLAN_BINDING_ID = "exact-index-plan-binding-v1"

Horizon = Literal["SHORT", "SWING"]
PlanState = Literal[
    "WAITING",
    "NEAR",
    "TRIGGERED",
    "TARGET_REACHED",
    "INVALIDATED",
    "STAGE_EXIT",
    "EXPIRED",
    "CANCELLED",
    "AMBIGUOUS",
]


class IndexSizingInput(Contract):
    instrument: str = Field(min_length=1)
    as_of: AwareDatetime
    valid_until: AwareDatetime
    risk_budget: Decimal = Field(ge=0)
    risk_per_unit: Decimal = Field(gt=0)
    cost_per_unit: Decimal = Field(gt=0)
    cash: Decimal = Field(ge=0)
    liquidity_limit: int = Field(ge=0)
    lot_size: int = Field(gt=0)
    sellable_quantity: int = Field(ge=0)

    @model_validator(mode="after")
    def valid_window(self):
        if self.as_of > self.valid_until:
            raise ValueError("sizing snapshot expires before its timestamp")
        return self


class IndexSizing(Contract):
    inputs: IndexSizingInput
    buy_limit: int = Field(ge=0)
    sell_limit: int = Field(ge=0)


class TargetDistance(Contract):
    zone: PriceZone
    boundary: float
    points: float
    atr: float | None
    location: Literal["AHEAD", "IN_ZONE", "PASSED"]


class ConfirmationEvidence(Contract):
    pivot_id: str
    extreme_at: AwareDatetime
    extreme_price: float
    confirmed_at: AwareDatetime
    engine_confirmed_at: AwareDatetime
    confirmation_bar_id: str
    confirmation_price: float
    confirmation_atr: float | None
    extreme_to_confirmation_seconds: float = Field(ge=0)


class NextIndexPrice(Contract):
    bar_id: str
    available_at: AwareDatetime
    price: float
    confirmation_to_price_seconds: float = Field(ge=0)
    moved_points: float
    moved_atr: float | None
    remaining: TargetDistance


class DevelopingEvidence(Contract):
    pivot_id: str
    kind: Literal["HIGH", "LOW"]
    extreme_at: AwareDatetime
    extreme_price: float
    first_seen_at: AwareDatetime
    reference_price: float
    target: PriceZone | None = None
    early_eligible: bool = False
    comparable_entry_ceiling: float | None = None
    hard_boundary: LevelCondition | None = None

    @model_validator(mode="after")
    def require_comparable_early_inputs(self):
        if self.early_eligible and (
            self.target is None
            or self.hard_boundary is None
            or self.comparable_entry_ceiling is None
        ):
            raise ValueError("eligible early observation requires its frozen inputs")
        return self


class IntradayPlanPolicy(Contract):
    method: Literal["TOUCH", "CLOSE", "RETEST"]
    retest_tolerance_points: float = Field(ge=0)
    max_age_minutes: int = Field(ge=15)
    background_max_age_minutes: int = Field(ge=60)
    confirmation_timeframe: IntradayTimeframe = Field(
        "15m", exclude_if=lambda value: value == "15m"
    )
    required_background_timeframe: Timeframe | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def frozen_frame_pair(self):
        if self.confirmation_timeframe != "15m" and self.required_background_timeframe is None:
            raise ValueError("non-default confirmation timeframes must freeze their background")
        if (
            self.required_background_timeframe is not None
            and self.required_background_timeframe not in {"5m", "60m", "1d"}
        ):
            raise ValueError("unsupported background for a scoped intraday plan")
        return self

    @property
    def background_timeframe(self) -> Timeframe:
        return self.required_background_timeframe or "60m"


class EquityPlanBinding(Contract):
    """The market series and close rule frozen for a single-stock or ETF plan."""

    asset_id: str = Field(pattern=r"^alpaca:.+$")
    session_profile: USEquityCalendar
    price_generation: str = Field(pattern=r"^[0-9a-f]{64}$")
    signal_analysis_bar_id: str = Field(pattern=r"^[0-9a-f]{24}$")
    close_rule: Literal["FULL_SESSION_CLOSE", "INTRADAY_CLOSES"] = "FULL_SESSION_CLOSE"
    intraday_start_at: AwareDatetime
    opening_partial_session: OutlookPeriod | None = Field(
        None, exclude_if=lambda value: value is None
    )


class NativeIndexPlanBinding(Contract):
    asset_id: Literal["US_INDEX:VIX"]
    session_profile: USNativeIndexCalendar
    signal_analysis_bar_id: str = Field(pattern=r"^[0-9a-f]{24}$")
    close_rule: Literal["LAST_COMPLETE_IN_WINDOW_MINUTE"] = "LAST_COMPLETE_IN_WINDOW_MINUTE"
    intraday_start_at: AwareDatetime
    opening_partial_session: OutlookPeriod | None = Field(
        None, exclude_if=lambda value: value is None
    )


class IndependentEquityPlanTerms(Contract):
    version: Literal["equity-independent-plan-v1"] = "equity-independent-plan-v1"
    watch_id: str
    formation_timeframe: IntradayTimeframe
    signal_end_at: AwareDatetime


class ArchiveIndexPlanBinding(Contract):
    version: Literal["archived-index-daily-v1"] = "archived-index-daily-v1"
    asset_id: str
    publisher_series_id: str
    session_profile: str = Field(pattern=r"^us-archive-v1:INDEX_PUBLICATION:")
    calendar_evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    close_rule: Literal["LAST_COMPLETE_IN_WINDOW_MINUTE"]
    signal_analysis_bar_id: str = Field(pattern=r"^[0-9a-f]{24}$")

    @model_validator(mode="after")
    def identity(self):
        if self.asset_id != f"US_INDEX_ARCHIVE:{self.publisher_series_id}":
            raise ValueError("archived index plan requires the registered asset lineage")
        return self


class IndexPlan(Contract):
    plan_id: str
    revision: int = Field(ge=1)
    parent_plan_id: str | None = None
    symbol: str
    mode: Literal["LIVE", "FROZEN_DATA_REPLAY"]
    horizon: Horizon
    holding_sessions: int = Field(ge=1)
    structure_key: str
    scenario_id: str
    policy_hash: str
    engine_version: str
    analysis_config_hash: str
    decision_at: AwareDatetime
    issued_at: AwareDatetime
    decision_session: date
    source_snapshot_id: str
    input_snapshot_id: str
    signal_bar_id: str
    feed: str
    adjustment: str
    index_coordinate_id: str
    calendar_version: str
    periods: tuple[OutlookPeriod, ...] = Field(min_length=1)
    activation_sessions: int = Field(ge=1)
    activation_deadline: AwareDatetime
    activation_nominal_available_at: AwareDatetime | None = Field(
        None, exclude_if=lambda value: value is None
    )
    activation_receipt_deadline: AwareDatetime | None = Field(
        None, exclude_if=lambda value: value is None
    )
    trigger: LevelCondition
    invalidations: tuple[LevelCondition, ...] = Field(min_length=1)
    stage_exits: tuple[LevelCondition, ...] = ()
    targets: tuple[PriceZone, ...] = Field(min_length=1)
    reference_price: float = Field(gt=0)
    atr: float = Field(gt=0)
    atr_window: Literal[14] = 14
    max_chase_atr: float = Field(ge=0)
    near_atr: float = Field(ge=0)
    max_entry_index_price: float | None = Field(None, gt=0, exclude_if=lambda value: value is None)
    min_entry_index_price: float | None = Field(None, gt=0, exclude_if=lambda value: value is None)
    direction: Literal["UP", "DOWN"] = Field("UP", exclude_if=lambda value: value == "UP")
    confirmation: ConfirmationEvidence
    intraday_policy: IntradayPlanPolicy | None = Field(None, exclude_if=lambda value: value is None)
    equity: EquityPlanBinding | None = Field(None, exclude_if=lambda value: value is None)
    independent_equity: IndependentEquityPlanTerms | None = Field(
        None, exclude_if=lambda value: value is None
    )
    native_index_calendar: USNativeIndexCalendar | None = Field(
        None, exclude_if=lambda value: value is None
    )
    native_index_binding: NativeIndexPlanBinding | None = Field(
        None, exclude_if=lambda value: value is None
    )
    archive_index: ArchiveIndexPlanBinding | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def verify_policy(self):
        nominal, receipt = self.activation_nominal_available_at, self.activation_receipt_deadline
        independent = self.independent_equity
        if independent is not None and (
            self.equity is None
            or self.intraday_policy is None
            or self.equity.opening_partial_session is not None
            or self.equity.close_rule != "INTRADAY_CLOSES"
            or independent.signal_end_at > self.decision_at
        ):
            raise ValueError(
                "independent equity formation requires scoped proof and a frozen policy"
            )
        if self.equity and independent is None and self.equity.close_rule != "FULL_SESSION_CLOSE":
            raise ValueError("a daily parent keeps its full-session close policy")
        if (nominal is None) != (receipt is None) or (
            nominal is not None and not self.activation_deadline <= nominal <= receipt
        ):
            raise ValueError(
                "daily close receipt deadline must follow its frozen nominal availability"
            )
        if self.equity and (
            self.feed != "sip"
            or self.adjustment != "provider_all"
            or not self.calendar_version.startswith(f"{self.equity.session_profile}/")
            or self.issued_at > self.equity.intraday_start_at
            or nominal is None
        ):
            raise ValueError("the equity plan is not bound to its full-session market and clocks")
        if self.native_index_calendar and (
            self.equity is not None
            or self.symbol != "VIX"
            or self.feed != "yahoo-index"
            or self.adjustment != "none"
            or nominal is None
            or not self.calendar_version.startswith(f"{self.native_index_calendar}/")
        ):
            raise ValueError(
                "the native VIX plan is not bound to its publication market and clocks"
            )
        if (
            self.native_index_binding
            and self.native_index_binding.session_profile != self.native_index_calendar
        ):
            raise ValueError("the native-index intraday terms do not match the daily series")
        if self.archive_index and (
            self.native_index_calendar
            or self.equity
            or self.mode != "FROZEN_DATA_REPLAY"
            or self.symbol != self.archive_index.publisher_series_id
            or self.adjustment != "none"
            or nominal is None
            or not self.calendar_version.startswith(f"{self.archive_index.session_profile}/")
        ):
            raise ValueError("archived native plan must preserve its registered close policy")
        terms = self.intraday_binding
        if terms and not (
            self.issued_at <= terms.intraday_start_at
            and (
                self.periods[0].start_at <= terms.intraday_start_at < self.periods[0].end_at
                if independent
                else terms.intraday_start_at <= self.periods[0].start_at
            )
        ):
            raise ValueError("the first intraday slot must follow issuance")
        if terms and (first := terms.opening_partial_session):
            if (
                first.sessions != (first.end_session,)
                or not self.decision_session < first.end_session < self.periods[0].end_session
                or not first.start_at <= terms.intraday_start_at < first.end_at
                or first.end_at >= self.periods[0].start_at
            ):
                raise ValueError("invalid opening session for the frozen intraday plan")
        if (
            len(self.periods) < self.activation_sessions + self.holding_sessions - 1
            or self.activation_deadline != self.periods[self.activation_sessions - 1].end_at
            or (not independent and self.issued_at > self.periods[0].start_at)
            or self.decision_at > self.issued_at
            or self.trigger.side != "CLOSE"
            or not self.valid_entry_bounds
            or any(
                condition.coordinate_id != self.index_coordinate_id
                for condition in (self.trigger, *self.invalidations, *self.stage_exits)
            )
        ):
            raise ValueError("invalid frozen single-index policy")
        if any(
            len(period.sessions) != 1
            or period.sessions[0] != period.end_session
            or (
                period.end_session < self.decision_session
                if independent
                else period.end_session <= self.decision_session
            )
            or (period.start_at < self.issued_at and (not independent or pos != 0))
            for pos, period in enumerate(self.periods)
        ) or any(
            a.end_at >= b.start_at for a, b in zip(self.periods, self.periods[1:], strict=False)
        ):
            raise ValueError("index plan requires ordered full trading sessions")
        return self

    @property
    def daily_activation_cutoff(self) -> datetime:
        return self.activation_receipt_deadline or self.activation_deadline

    @property
    def intraday_binding(self) -> EquityPlanBinding | NativeIndexPlanBinding | None:
        return self.equity or self.native_index_binding

    @property
    def scoped_session_profile(self) -> USEquityCalendar | USNativeIndexCalendar | None:
        return self.equity.session_profile if self.equity else self.native_index_calendar

    @property
    def intraday_periods(self) -> tuple[OutlookPeriod, ...]:
        terms = self.intraday_binding
        first = terms.opening_partial_session if terms else None
        return (first, *self.periods) if first else self.periods

    @property
    def confirmation_timeframe(self) -> IntradayTimeframe:
        return self.intraday_policy.confirmation_timeframe if self.intraday_policy else "15m"

    @property
    def intraday_background_timeframe(self) -> Timeframe:
        return self.intraday_policy.background_timeframe if self.intraday_policy else "60m"

    @property
    def valid_entry_bounds(self) -> bool:
        if self.direction == "DOWN":
            return (
                self.independent_equity is not None
                and self.trigger.op in {"<", "<="}
                and self.max_entry_index_price is None
                and self.min_entry_index_price is not None
                and self.targets[0].high < self.min_entry_index_price <= self.trigger.price
            )
        return (
            self.trigger.op in {">", ">="}
            and self.min_entry_index_price is None
            and self.max_entry_index_price is not None
            and self.trigger.price <= self.max_entry_index_price < self.targets[0].low
        )

    def beyond_chase_limit(self, price: float) -> bool:
        limit = (
            self.min_entry_index_price if self.direction == "DOWN" else self.max_entry_index_price
        )
        if limit is None:
            raise ValueError("unverified chase boundary")
        return price < limit if self.direction == "DOWN" else price > limit


class PlanObservation(Contract):
    state: PlanState = "WAITING"
    through_session: date | None = None
    through_observed_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    through_bar_id: str | None = Field(None, exclude_if=lambda value: value is None)
    through_evidence: str | None = Field(None, exclude_if=lambda value: value is None)
    quality: Literal["OK", "DATA_PENDING", "DATA_REVISED", "NOT_COMPARABLE"] = "OK"
    reason: str = "WAIT_FOR_CLOSE"
    activation_session: date | None = None
    activation_at: AwareDatetime | None = None
    activation_bar_id: str | None = None
    activation_price: float | None = None
    exit_session: date | None = None
    due_session: date | None = None
    due_at: AwareDatetime | None = None
    activation_target_distance: TargetDistance | None = None
    next_index_price: NextIndexPrice | None = None


class PlanTransition(Contract):
    transition_id: str
    plan_id: str
    revision: int
    horizon: Horizon
    from_state: PlanState | None
    to_state: PlanState
    reason: str
    session: date
    effective_at: AwareDatetime
    observable_at: AwareDatetime
    source_bar_id: str | None
    coordinate_id: str
    plan_digest: str | None = Field(
        None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None
    )


class EquityIntradayLifecycle(Contract):
    """One causal replay of the frozen plan, with its priced and empty prefix bound."""

    snapshot_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    observation: PlanObservation
    through_bar_end_at: AwareDatetime | None = None
    transitions: tuple[PlanTransition, ...] = ()

    @model_validator(mode="after")
    def valid_replay(self):
        cursor = self.observation
        if (
            (self.through_bar_end_at is None) != (cursor.through_evidence is None)
            or (self.through_bar_end_at is None) != (cursor.through_observed_at is None)
            or (
                self.through_bar_end_at is not None
                and self.through_bar_end_at > cursor.through_observed_at
            )
        ):
            raise ValueError("intraday observation must preserve its consumed source prefix")
        if any(
            a.observable_at > b.observable_at
            for a, b in zip(self.transitions, self.transitions[1:], strict=False)
        ):
            raise ValueError("intraday lifecycle events must be observable in sequence")
        return self


class PublishedEquityLifecycle(Contract):
    report_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    readable_at: AwareDatetime
    lifecycle: EquityIntradayLifecycle

    @model_validator(mode="after")
    def was_observable(self):
        if (
            not self.lifecycle.transitions
            or self.lifecycle.observation.state in {"WAITING", "NEAR"}
            or any(event.observable_at > self.readable_at for event in self.lifecycle.transitions)
        ):
            raise ValueError("published intraday lifecycle is not yet decisive and observable")
        return self


class PlanSubdivisionFact(Contract):
    leg_path: tuple[str, ...]
    partition_id: str | None  # The outer count has a separate identity.
    subtype: tuple[str | None, str | None, str | None, str | None, str | None]


class PlanStructureEvidence(Contract):
    """Strongest compatible interpretation seen while carrying a frozen plan."""

    count_key: str
    variant: str | None
    subdivisions: tuple[PlanSubdivisionFact, ...]
    parent_roles: tuple[str, ...]


class IndexTrack(Contract):
    horizon: Horizon
    holding_sessions: int
    plan: IndexPlan | None = None
    observation: PlanObservation = Field(default_factory=PlanObservation)
    trigger_distance_points: float | None = None
    trigger_distance_atr: float | None = None
    current_targets: tuple[TargetDistance, ...] = ()
    candidate_wait_reason: str | None = None
    pending_structure_key: str | None = None
    pending_since: AwareDatetime | None = None
    structure_evidence: PlanStructureEvidence | None = Field(
        None, exclude_if=lambda value: value is None
    )
    transitions: tuple[PlanTransition, ...] = ()
    intraday_witness: PublishedEquityLifecycle | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_carried_witness(self):
        if self.intraday_witness is not None and (
            self.plan is None
            or self.plan.intraday_binding is None
            or any(
                (row.plan_id, row.revision, row.plan_digest)
                != (self.plan.plan_id, self.plan.revision, digest(self.plan))
                for row in self.intraday_witness.lifecycle.transitions
            )
        ):
            raise ValueError("carried intraday witness belongs to another plan")
        return self


class RankedCountWitness(Contract):
    scenario_id: str
    rank: int = Field(ge=1)
    direction: Literal["UP", "DOWN", "UNKNOWN"]
    score: float = Field(ge=0, le=100)
    coverage: float = Field(ge=0, le=1)
    raw_pivot_ids: tuple[str, ...]


class IndexCompetition(Contract):
    qualified_count: int = Field(ge=0)
    primary: RankedCountWitness | None = None
    opposing: RankedCountWitness | None = None
    unresolved: RankedCountWitness | None = None

    @model_validator(mode="after")
    def ranked_witnesses(self):
        if bool(self.qualified_count) != bool(self.primary):
            raise ValueError("a nonempty qualified pool requires a primary")
        if self.primary and self.primary.rank != 1:
            raise ValueError("primary must lead the pool")
        for other in (self.opposing, self.unresolved):
            if other and (not self.primary or not 1 < other.rank <= self.qualified_count):
                raise ValueError("competitor lies outside the pool")
        if self.opposing and (
            self.primary is None
            or {self.primary.direction, self.opposing.direction} != {"UP", "DOWN"}
        ):
            raise ValueError("opposing witness must have the opposite known direction")
        if self.unresolved and self.unresolved.direction != "UNKNOWN":
            raise ValueError("unresolved witness has a known direction")
        return self


class IndexGuidance(Contract):
    version: Literal["1.0"] = "1.0"
    policy_hash: str
    direction: Literal["UP", "DOWN", "UNKNOWN"]
    prior_pool_policy_hash: str | None = Field(None, exclude_if=lambda value: value is None)
    competition: IndexCompetition | None = Field(None, exclude_if=lambda value: value is None)
    structure_key: str | None = None
    last_price: float
    last_price_age_seconds: float = Field(ge=0)
    target_distances: tuple[TargetDistance, ...] = ()
    developing: DevelopingEvidence | None = None
    confirmation: ConfirmationEvidence | None = None
    comparison: str | None = None
    sizing: IndexSizing | None = None
    tool_status: Literal["NOT_CONFIGURED", "SIZING_READY", "SIZING_INPUT_OUTSIDE_WINDOW"] = (
        "NOT_CONFIGURED"
    )
    tracks: tuple[IndexTrack, IndexTrack]
