"""Evidence for an ordering and for the consequences of one observable event."""

from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.market import Contract
from elliottwaver.schemas.wave import ScoreBreakdown, StructureStatus
from elliottwaver.util import digest


class LabeledPivot(Contract):
    label: str
    extreme: str
    confirmation: str
    known_at: AwareDatetime
    price: float = Field(gt=0)
    subdivision: StructureStatus | None
    missing: str | None


class RuleFact(Contract):
    name: str
    status: Literal["PASS", "FAIL", "PENDING"]
    observed: float | None
    boundary: float | None
    bars: tuple[str, ...]


class RankingSide(Contract):
    scenario_id: str
    score: ScoreBreakdown
    denominator: float = Field(ge=0)
    contributions: tuple[float | None, ...]
    pivots: tuple[LabeledPivot, ...]
    parents: tuple[tuple[str, int], ...]
    rules: tuple[RuleFact, ...]
    reconciled: bool


class RankingExplanation(Contract):
    purpose: Literal["ORIGINAL", "CHALLENGER", "TODAY"]
    left: str
    right: str | None
    sessions: int | None = None
    order_by: Literal["SCORE", "COVERAGE", "ID", "UNVERIFIED", "ONLY", "SAME"]
    appearance_reversal: bool = False
    selection_by: str | None = None
    comparable: tuple[str, ...] = ()
    different_basis: tuple[str, ...] = ()
    strongest: tuple[str, float] | None = None
    counter: tuple[str, float] | None = None
    first_difference: tuple[str | None, str | None] | None = None
    shared_roles: tuple[tuple[str, str, str], ...] = ()
    different_rule: str | None = None


class Consequence(Contract):
    scenario_id: str
    levels: tuple[str, ...]
    relation: Literal["EXACT", "IMPLIED", "UNKNOWN"]


class BranchEvent(Contract):
    event_id: str
    anchor: str
    sessions: int = Field(gt=0)
    starts: AwareDatetime
    ends: AwareDatetime
    effects: tuple[Consequence, Consequence]
    kind: Literal["OPPOSITE", "DIFFERENT", "ONE_SIDED", "COMMON"]
    reason: Literal["NEAR", "SAME_WITNESS", "CONFLICT"]
    direct: bool
    far: bool

    @model_validator(mode="after")
    def binding(self):
        if self.starts >= self.ends or self.event_id != digest(
            self.model_dump(exclude={"event_id"})
        ):
            raise ValueError("event terms changed")
        if self.effects[0].scenario_id == self.effects[1].scenario_id:
            raise ValueError("event requires distinct interpretations")
        return self


class RoleContrast(Contract):
    """A static difference is not an enabled event."""

    left: str
    right: str
    left_level: str
    right_level: str
    enabled: bool
