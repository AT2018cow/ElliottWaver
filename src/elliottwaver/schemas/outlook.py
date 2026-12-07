"""Strict contracts for the short-term wave outlook."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.market import Contract
from elliottwaver.schemas.wave import LevelCondition, PriceZone

ConditionRole = Literal["ADVANCE", "CURRENT_EVIDENCE", "INVALIDATION", "STAGE_EXIT"]
ConditionAuditVersion = Literal["typed-v1"]
OutlookStatus = Literal["AVAILABLE", "UNAVAILABLE"]
OutlookEventState = Literal["DEFINED", "UNDEFINED"]
OutlookSlot = Literal["PRIMARY", "ALTERNATE_1", "ALTERNATE_2"]
OutlookTargetMode = Literal["ACTIVE", "AFTER_ADVANCE", "NONE"]
OutlookDirection = Literal["UP", "DOWN", "UNKNOWN"]


class OutlookPeriod(Contract):
    start_at: AwareDatetime
    end_session: date
    end_at: AwareDatetime
    sessions: tuple[date, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def ordered_interval(self):
        if self.start_at >= self.end_at:
            raise ValueError("outlook period must have a positive interval")
        return self


class OutlookCondition(Contract):
    role: ConditionRole
    condition: LevelCondition
    source_index: int | None = Field(None, ge=0)


class OutlookConditionObservation(Contract):
    """Independent first touch of one frozen condition, or why it cannot be settled."""

    frozen: OutlookCondition
    status: Literal[
        "TRIGGERED",
        "NOT_TOUCHED",
        "NOT_ACTIVE",
        "RIGHT_CENSORED",
        "INCOMPLETE_DATA",
        "PRICE_BASIS_UNVERIFIED",
        "SETTLEMENT_CALENDAR_MISMATCH",
    ]
    session: date | None = None
    bar_id: str | None = None
    start_at: AwareDatetime | None = None
    end_at: AwareDatetime | None = None
    observable_at: AwareDatetime | None = None
    observed_price: float | None = Field(None, gt=0)


class OutlookConditionAudit(Contract):
    version: ConditionAuditVersion = "typed-v1"
    available_bar_ids: tuple[str | None, ...] = ()
    no_trade_receipts: tuple[str | None, ...] = Field((), exclude_if=lambda value: not any(value))
    halt_receipts: tuple[str | None, ...] = Field((), exclude_if=lambda value: not any(value))
    first_touches: tuple[OutlookConditionObservation, ...] = ()
    decision_bar_conditions: tuple[OutlookCondition, ...] = ()


class OutlookEvent(Contract):
    event_id: str
    state: OutlookEventState
    reason: str | None = None


class OutlookCase(Contract):
    scenario_id: str
    structure_key: str
    slot: OutlookSlot
    active_wave: str | None = None
    current_leg_direction: OutlookDirection = "UNKNOWN"
    advance_direction: OutlookDirection = "UNKNOWN"
    condition_audit_version: ConditionAuditVersion | None = Field(
        None, exclude_if=lambda value: value is None
    )
    conditions: tuple[OutlookCondition, ...] = ()
    target_mode: OutlookTargetMode = "NONE"
    target_direction: OutlookDirection = "UNKNOWN"
    target: PriceZone | None = None
    events: tuple[OutlookEvent, ...] = ()

    @model_validator(mode="after")
    def roles_match_their_frozen_conditions(self):
        if self.condition_audit_version is not None:
            for item in self.conditions:
                kind = "CONFIRMATION" if item.role in {"ADVANCE", "CURRENT_EVIDENCE"} else item.role
                if item.condition.kind != kind:
                    raise ValueError("outlook role contradicts its frozen level kind")
        return self


class BriefOutlook(Contract):
    version: Literal["1.0", "1.1"] = "1.0"
    issued_at: AwareDatetime | None = None
    price_coordinate_id: str | None = None
    horizon: int = Field(ge=1)
    horizon_unit: Literal["SESSIONS", "WEEKS", "BARS"]
    periods: tuple[OutlookPeriod, ...]
    status: OutlookStatus
    reason: str | None = None
    cases: tuple[OutlookCase, ...] = ()

    @model_validator(mode="after")
    def frozen_coordinate(self):
        if any(
            item.condition.coordinate_id != self.price_coordinate_id
            for case in self.cases
            if case.condition_audit_version is not None
            for item in case.conditions
        ):
            raise ValueError("typed outlook conditions must use the frozen price coordinate")
        return self
