"""Point-in-time inputs and output for single-index market context."""

from datetime import date, datetime
from math import isclose
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.index_plan import EquityIntradayLifecycle, PublishedEquityLifecycle
from elliottwaver.schemas.market import Contract, USHaltInterval
from elliottwaver.timeframes import IntradayTimeframe, Timeframe
from elliottwaver.util import digest


class ConstituentVersion(Contract):
    symbol: str = Field(min_length=1)
    revision: int = Field(ge=1)
    announced_at: AwareDatetime
    received_at: AwareDatetime
    effective_from: date
    effective_through: date | None = None
    weight: float = Field(ge=0, le=1)
    withdrawn: bool = False

    @model_validator(mode="after")
    def ordered(self):
        if self.effective_through and self.effective_through < self.effective_from:
            raise ValueError("constituent coverage dates reversed")
        return self


class ConstituentClose(Contract):
    symbol: str = Field(min_length=1)
    session: date
    usable_at: AwareDatetime
    close: float = Field(gt=0)
    basis: str = Field(min_length=1)


class WaveConstituentWeight(Contract):
    symbol: str = Field(min_length=1)
    weight: float = Field(gt=0, le=1)


class WaveConstituentRoster(Contract):
    source: str = Field(min_length=1)
    revision: int = Field(ge=1)
    announced_at: AwareDatetime
    received_at: AwareDatetime
    effective_from: date
    effective_through: date
    members: tuple[WaveConstituentWeight, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def complete_scope(self):
        if (
            self.effective_through < self.effective_from
            or self.received_at < self.announced_at
            or len({m.symbol for m in self.members}) != len(self.members)
            or not isclose(sum(m.weight for m in self.members), 1.0, abs_tol=1e-6)
        ):
            raise ValueError("wave roster requires complete, unique normalized membership")
        return self

    @property
    def evidence_id(self) -> str:
        return digest(self)


class WaveConstituentBar(Contract):
    symbol: str = Field(min_length=1)
    source: str = Field(min_length=1)
    revision: int = Field(ge=1)
    timeframe: Timeframe
    session: date
    start_at: AwareDatetime
    end_at: AwareDatetime
    available_at: AwareDatetime
    received_at: AwareDatetime
    is_final: bool = True
    basis: str = Field(min_length=1)
    close: float | None = Field(default=None, gt=0)
    volume: float | None = Field(default=None, ge=0)
    volume_unit: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def timed_input(self):
        if (
            self.start_at >= self.end_at
            or (self.is_final and min(self.available_at, self.received_at) < self.end_at)
            or (self.close is None and self.volume is None)
            or (self.volume is None) != (self.volume_unit is None)
        ):
            raise ValueError("constituent bar needs market boundaries, source clocks and units")
        return self

    @property
    def evidence_id(self) -> str:
        return digest(self)


class WaveConstituentWindow(Contract):
    bar_ids: tuple[str, ...] = Field(min_length=1)
    start_at: AwareDatetime
    end_at: AwareDatetime
    trading_minutes: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.start_at >= self.end_at or len(set(self.bar_ids)) != len(self.bar_ids):
            raise ValueError("wave window requires distinct market bars")
        return self


class WaveConstituentMemberEvidence(Contract):
    symbol: str = Field(min_length=1)
    weight: float = Field(gt=0, le=1)
    input_ids: tuple[str, ...] = Field(min_length=2)
    source: str = Field(min_length=1)
    basis: str = Field(min_length=1)
    volume_unit: str | None = Field(default=None, min_length=1)
    reference: float = Field(gt=0)
    compared: float = Field(gt=0)
    known_at: AwareDatetime


class WaveConstituentEvidence(Contract):
    scenario_id: str = Field(min_length=1)
    method: Literal["LEG_BREADTH", "VOLUME_PROXY_3_VS_1", "VOLUME_PROXY_5_VS_3"]
    label: str = Field(min_length=1)
    timeframe: Timeframe
    dataset_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal[
        "OBSERVED",
        "MISSING_ROSTER",
        "MEMBERSHIP_CHANGED",
        "UNMATCHED_DURATION",
        "MIXED_SOURCE",
        "INSUFFICIENT_COVERAGE",
    ]
    windows: tuple[WaveConstituentWindow, WaveConstituentWindow]
    roster_ids: tuple[str, ...] = ()
    members: int = Field(default=0, ge=0)
    partial_members: int = Field(default=0, ge=0)
    samples: tuple[WaveConstituentMemberEvidence, ...] = ()
    coverage: float | None = Field(default=None, ge=0, le=1)
    weight_coverage: float | None = Field(default=None, ge=0, le=1)
    min_coverage: float = Field(ge=0, le=1)
    direction: Literal["UP", "DOWN"] | None = None
    value: float | None = Field(default=None, ge=0)
    known_at: AwareDatetime

    @model_validator(mode="after")
    def reconciles_value_and_samples(self):
        left, right = self.windows
        breadth = self.method == "LEG_BREADTH"
        if (
            left.end_at > right.start_at
            or set(left.bar_ids) & set(right.bar_ids)
            or right.end_at > self.known_at
            or len(set(self.roster_ids)) != len(self.roster_ids)
            or (self.direction is not None) != breadth
            or (not breadth and (len(left.bar_ids), len(right.bar_ids)) != (3, 3))
            or (breadth and (len(left.bar_ids), len(right.bar_ids)) != (1, 1))
        ):
            raise ValueError("wave constituent evidence needs ordered matching windows")
        if self.status in {
            "MISSING_ROSTER",
            "MEMBERSHIP_CHANGED",
            "UNMATCHED_DURATION",
            "MIXED_SOURCE",
        }:
            if (
                self.samples
                or self.value is not None
                or self.members
                or self.partial_members
                or any(v is not None for v in (self.coverage, self.weight_coverage))
            ):
                raise ValueError("unverified cohort cannot claim a numeric constituent result")
            return self
        if (
            not self.roster_ids
            or not self.members
            or len(self.samples) + self.partial_members > self.members
            or len({row.symbol for row in self.samples}) != len(self.samples)
            or self.coverage is None
            or self.weight_coverage is None
            or not isclose(self.coverage, len(self.samples) / self.members)
            or not isclose(self.weight_coverage, min(1.0, sum(row.weight for row in self.samples)))
            or any(
                row.known_at > self.known_at
                or len(row.input_ids) != (2 if breadth else 6)
                or len(set(row.input_ids)) != len(row.input_ids)
                or (row.volume_unit is None) != breadth
                for row in self.samples
            )
            or len({row.source for row in self.samples}) > 1
            or (
                not breadth
                and (
                    left.trading_minutes is None
                    or left.trading_minutes != right.trading_minutes
                    or len({(row.source, row.volume_unit) for row in self.samples}) > 1
                )
            )
        ):
            raise ValueError("constituent result must keep the exact source coverage")
        admitted = (
            bool(self.samples) and min(self.coverage, self.weight_coverage) >= self.min_coverage
        )
        if (self.status == "OBSERVED") != admitted or (self.value is not None) != admitted:
            raise ValueError("insufficient constituent coverage cannot produce an estimate")
        if not admitted:
            return self
        if breadth:
            direction = 1 if self.direction == "UP" else -1
            expected = sum(direction * (row.compared - row.reference) > 0 for row in self.samples)
            expected /= len(self.samples)
        else:
            weight = sum(row.weight for row in self.samples)
            expected = sum(
                (row.weight / weight) * (row.compared / row.reference) for row in self.samples
            )
        if not isclose(self.value, expected):
            raise ValueError("constituent value disagrees with the recorded inputs")
        return self


class EventVersion(Contract):
    event_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    symbol: str = Field(min_length=1)
    kind: Literal["REBALANCE", "EARNINGS"]
    announcement_at: AwareDatetime
    received_at: AwareDatetime
    expected_at: AwareDatetime
    effective_at: AwareDatetime | None = None
    source: str = Field(min_length=1)
    withdrawn: bool = False

    def window_timestamp(self, cutoff: datetime) -> datetime:
        if self.effective_at is not None and self.effective_at <= cutoff:
            return self.effective_at
        return self.expected_at


class EventCoverage(Contract):
    kind: Literal["REBALANCE", "EARNINGS"]
    source: str = Field(min_length=1)
    known_at: AwareDatetime
    start: date
    end: date
    symbols: tuple[str, ...] = ()

    @model_validator(mode="after")
    def ordered(self):
        if self.start > self.end:
            raise ValueError("event coverage dates reversed")
        return self


class IndexContextDataset(Contract):
    version: Literal["1.0", "1.1"] = "1.0"
    symbol: str = Field(min_length=1)
    subject_role: Literal["STOCK", "ETF", "INDEX"] | None = Field(
        None, exclude_if=lambda v: v is None
    )
    session_profile: str | None = Field(None, min_length=1, exclude_if=lambda v: v is None)
    membership: tuple[ConstituentVersion, ...] = ()
    closes: tuple[ConstituentClose, ...] = ()
    events: tuple[EventVersion, ...] = ()
    event_coverage: tuple[EventCoverage, ...] = ()
    wave_rosters: tuple[WaveConstituentRoster, ...] = Field((), exclude_if=lambda v: not v)
    wave_bars: tuple[WaveConstituentBar, ...] = Field((), exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def unique_versions(self):
        if self.version == "1.1":
            if not (self.subject_role and self.session_profile) or self.membership or self.closes:
                raise ValueError(
                    "scoped context requires its role and session profile and whole rosters"
                )
            if self.subject_role == "STOCK" and (self.wave_rosters or self.wave_bars):
                raise ValueError("individual stocks do not have constituent or holding rosters")
        elif self.subject_role or self.session_profile:
            raise ValueError("role and session profile require context version 1.1")
        for keys in (
            [(row.symbol, row.effective_from, row.revision) for row in self.membership],
            [(row.symbol, row.session, row.usable_at) for row in self.closes],
            [(row.event_id, row.revision) for row in self.events],
            [(row.source, row.effective_from, row.revision) for row in self.wave_rosters],
            [
                (row.symbol, row.source, row.timeframe, row.start_at, row.end_at, row.revision)
                for row in self.wave_bars
            ],
        ):
            if len(keys) != len(set(keys)):
                raise ValueError("duplicate context revision")
        identities = {}
        for row in self.events:
            if identities.setdefault(row.event_id, (row.symbol, row.kind)) != (
                row.symbol,
                row.kind,
            ):
                raise ValueError("event revisions cannot change subject or kind")
        return self


class IndexTrend(Contract):
    status: str
    start: date | None = None
    end: date | None = None
    sessions: int
    return_pct: float | None = None
    volatility: float | None = None
    volatility_percentile: float | None = None
    latest_overnight_gap_pct: float | None = None
    prior_windows: int = 0


class IndexReference(Contract):
    status: str
    symbol: str | None = None
    feed: str | None = None
    adjustment: str | None = None
    coordinate_id: str | None = None
    snapshot_id: str | None = None
    latest_usable_at: AwareDatetime | None = None
    start: date | None = None
    end: date | None = None
    main_return_pct: float | None = None
    reference_return_pct: float | None = None
    spread_pp: float | None = None


class IndexBreadth(Contract):
    status: str
    session: date | None = None
    members: int = 0
    comparable: int = 0
    rising: int = 0
    member_coverage: float | None = None
    weight_coverage: float | None = None
    rising_fraction: float | None = None


class EventWindow(Contract):
    horizon: Literal["SHORT", "SWING"]
    start: date
    end: date
    calendar_status: str
    next_open_at: AwareDatetime | None = None
    closed_weekdays: tuple[date, ...] = ()
    rebalance_status: str
    earnings_status: str
    earnings_covered_weight: float | None = None
    earnings_event_weight: float | None = None
    events: tuple[EventVersion, ...] = ()
    subject_role: Literal["STOCK", "ETF", "INDEX"] | None = Field(
        None, exclude_if=lambda v: v is None
    )
    unverified_sessions: tuple[date, ...] = Field((), exclude_if=lambda v: not v)


class SessionGap(Contract):
    kind: Literal[
        "NIGHT_FROM_FULL_CLOSE", "NIGHT_FROM_OFFICIAL_CLOSE", "REGULAR_FROM_OFFICIAL_CLOSE"
    ]
    status: Literal[
        "AVAILABLE", "NOT_DUE", "MISSING_OPEN", "MISSING_BASELINE", "PRICE_BASIS_UNVERIFIED"
    ]
    session: date
    phase_opens_at: AwareDatetime
    first_priced_at: AwareDatetime | None = None
    opening_bar_id: str | None = None
    base_evidence_id: str | None = None
    known_at: AwareDatetime | None = None
    comparable_open: float | None = Field(None, gt=0)
    comparable_close: float | None = Field(None, gt=0)
    gap_pct: float | None = None

    @model_validator(mode="after")
    def checked_gap(self):
        if self.status == "AVAILABLE":
            if (
                None
                in (
                    self.first_priced_at,
                    self.opening_bar_id,
                    self.base_evidence_id,
                    self.known_at,
                    self.comparable_open,
                    self.comparable_close,
                    self.gap_pct,
                )
                or self.first_priced_at < self.phase_opens_at
                or self.known_at < self.first_priced_at
                or not isclose(
                    self.gap_pct,
                    100 * (self.comparable_open / self.comparable_close - 1),
                    abs_tol=1e-10,
                )
            ):
                raise ValueError("market gap must match its two visible price witnesses")
        elif self.gap_pct is not None:
            raise ValueError("an unavailable gap cannot report a percentage")
        return self


class IntradayInput(Contract):
    timeframe: Timeframe
    snapshot_id: str
    feed: str
    adjustment: str
    coordinate_id: str
    last_bar_id: str
    last_bar_usable_at: AwareDatetime
    last_bar_end_at: AwareDatetime
    max_age_minutes: int | None = None


class IntradayVariant(Contract):
    method: Literal["TOUCH", "CLOSE", "RETEST"]
    status: str
    raw_bar_id: str | None = None
    bar_end_at: AwareDatetime | None = None
    observable_at: AwareDatetime | None = None
    price: float | None = None
    transition_id: str | None = None


class IntradayTrack(Contract):
    horizon: Literal["SHORT", "SWING"]
    plan_id: str | None = None
    revision: int | None = None
    parent_brief_digest: str | None = None
    plan_digest: str | None = Field(
        None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None
    )
    selected_method: Literal["TOUCH", "CLOSE", "RETEST"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    confirmation_timeframe: IntradayTimeframe = Field(
        "15m", exclude_if=lambda value: value == "15m"
    )
    parent_visible_at: AwareDatetime | None = None
    deadline: AwareDatetime | None = None
    status: str
    threshold: float | None = None
    price_basis: str | None = None
    basis_sessions: tuple[date, ...] = ()
    basis_observable_at: AwareDatetime | None = None
    # Earliest qualifying index crossing under each frozen rule.
    variants: tuple[IntradayVariant, ...] = ()
    lifecycle: EquityIntradayLifecycle | None = Field(None, exclude_if=lambda value: value is None)
    prior_lifecycle: PublishedEquityLifecycle | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def scoped_lifecycle(self):
        prior = self.prior_lifecycle.lifecycle if self.prior_lifecycle else None
        for lifecycle in (self.lifecycle, prior):
            if lifecycle is not None and (
                not self.plan_id
                or not self.plan_digest
                or not self.parent_brief_digest
                or any(
                    (event.plan_id, event.plan_digest, event.revision, event.horizon)
                    != (self.plan_id, self.plan_digest, self.revision, self.horizon)
                    for event in lifecycle.transitions
                )
            ):
                raise ValueError("intraday lifecycle does not match the exact issued plan")
        return self


class IntradayVolume(Contract):
    status: str
    sample_days: int = 0
    value: float | None = None
    phase: str | None = Field(None, exclude_if=lambda v: v is None)
    phase_slot: int | None = Field(None, ge=1, exclude_if=lambda v: v is None)
    eligible_days: int | None = Field(None, ge=0, exclude_if=lambda v: v is None)


class IndexIntraday(Contract):
    version: Literal["1.0"] = "1.0"
    selected_method: Literal["TOUCH", "CLOSE", "RETEST"]
    policy_hash: str
    inputs: tuple[IntradayInput, ...] = ()
    background_bias: Literal["UP", "DOWN", "UNKNOWN"] = "UNKNOWN"
    volume: IntradayVolume
    tracks: tuple[IntradayTrack, IntradayTrack]


class IndexContext(Contract):
    version: Literal["1.0"] = "1.0"
    as_of: AwareDatetime
    main_snapshot_id: str
    daily_snapshot_id: str | None = None
    dataset_sha256: str | None = None
    dataset_status: str | None = None
    trend: IndexTrend | None = None
    reference: IndexReference | None = None
    reference_evidence_as_of: AwareDatetime | None = Field(
        None, exclude_if=lambda value: value is None
    )
    breadth: IndexBreadth | None = None
    events: tuple[EventWindow, ...] = ()
    intraday: IndexIntraday | None = None
    wave_constituents: tuple[WaveConstituentEvidence, ...] = Field((), exclude_if=lambda v: not v)
    session_gaps: tuple[SessionGap, ...] = Field((), exclude_if=lambda v: not v)
    known_us_halts: tuple[USHaltInterval, ...] = Field((), exclude_if=lambda v: not v)
    event_evidence_as_of: AwareDatetime | None = Field(None, exclude_if=lambda v: v is None)
