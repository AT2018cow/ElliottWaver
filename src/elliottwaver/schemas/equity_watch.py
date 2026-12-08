"""Frozen same-series intraday observations, distinct from parent plans."""

from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.index_plan import (
    ConfirmationEvidence,
    EquityIntradayLifecycle,
    Horizon,
    IndexPlan,
)
from elliottwaver.schemas.market import Contract
from elliottwaver.schemas.outlook import OutlookPeriod
from elliottwaver.schemas.wave import LevelCondition, PriceZone
from elliottwaver.timeframes import IntradayTimeframe, Timeframe


class EquityWatchTerms(Contract):
    version: Literal["equity-intraday-watch-v1"] = "equity-intraday-watch-v1"
    watch_id: str
    instrument_id: str
    source_snapshot_id: str
    input_snapshot_id: str
    source_raw_bar_id: str
    scope: str
    feed: str
    adjustment: str
    price_coordinate_id: str
    structure_key: str
    scenario_id: str
    direction: Literal["UP", "DOWN", "UNKNOWN"]
    issued_at: AwareDatetime
    timeframe: IntradayTimeframe
    background_timeframe: Timeframe
    nominal_delay_minutes: int = Field(ge=0)
    periods: tuple[OutlookPeriod, ...] = Field(min_length=5, max_length=5)
    confirmation: ConfirmationEvidence
    conditions: tuple[LevelCondition, ...]
    targets: tuple[PriceZone, ...]

    @model_validator(mode="after")
    def ordered_visible_periods(self):
        if (
            self.confirmation.confirmed_at > self.issued_at
            or self.periods[0].start_at < self.issued_at
            or any(
                a.end_at > b.start_at for a, b in zip(self.periods, self.periods[1:], strict=False)
            )
            or any(
                c.coordinate_id != self.price_coordinate_id or c.active_from > self.issued_at
                for c in self.conditions
            )
        ):
            raise ValueError("intraday watch evidence or periods exceed the frozen decision")
        return self


class EquityIntradayWatch(Contract):
    state: Literal["OBSERVATION", "UNAVAILABLE"]
    reason: str
    daily_parent_present: bool = False
    background_status: Literal["AVAILABLE", "INSUFFICIENT_DATA", "NOT_REQUESTED"]
    terms: EquityWatchTerms | None = None
    formal_policy: Literal["INDEPENDENT_LONG", "INDEPENDENT_BIDIRECTIONAL"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    formal_reason: str | None = Field(None, exclude_if=lambda value: value is None)
    plans: tuple[IndexPlan, ...] = Field((), max_length=2, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def requires_explicit_witness(self):
        if (self.state == "OBSERVATION") != (self.terms is not None):
            raise ValueError("an intraday watch requires the originating count and calendar slots")
        if self.plans and (
            not self.formal_policy
            or self.terms is None
            or any(
                plan.independent_equity is None
                or plan.independent_equity.watch_id != self.terms.watch_id
                or (
                    plan.source_snapshot_id,
                    plan.input_snapshot_id,
                    plan.signal_bar_id,
                    plan.direction,
                )
                != (
                    self.terms.source_snapshot_id,
                    self.terms.input_snapshot_id,
                    self.terms.source_raw_bar_id,
                    self.terms.direction,
                )
                or (plan.direction == "DOWN" and self.formal_policy != "INDEPENDENT_BIDIRECTIONAL")
                for plan in self.plans
            )
            or len({plan.horizon for plan in self.plans}) != len(self.plans)
        ):
            raise ValueError("formal plans must use the exact originating observation and policy")
        return self


class IndependentPlanRead(Contract):
    plan_id: str
    plan_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(ge=1)
    horizon: Horizon
    direction: Literal["UP", "DOWN"]
    timeframe: IntradayTimeframe
    origin_brief_digest: str
    origin_readable_at: AwareDatetime
    last_possible_deadline: AwareDatetime
    status: str
    lifecycle: EquityIntradayLifecycle | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def anchored_to_origin(self):
        if self.lifecycle and any(
            (row.plan_id, row.plan_digest, row.revision, row.horizon)
            != (self.plan_id, self.plan_digest, self.revision, self.horizon)
            or row.observable_at < self.origin_readable_at
            for row in self.lifecycle.transitions
        ):
            raise ValueError(
                "the independent observation must preserve its exact plan identity and clock"
            )
        return self
