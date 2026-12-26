"""Scoped, non-authorizing subwave queries. These never mutate a parent proof."""

from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.market import Contract
from elliottwaver.schemas.wave import Pattern, StructurePoint, StructureStatus
from elliottwaver.util import digest


class LegQuestion(Contract):
    owner: str
    snapshot: str
    timeframe: Literal["1d", "60m"]
    pattern: Pattern
    variant: str | None
    stage: str
    label: str
    number: int = Field(ge=1)
    allowed: tuple[Pattern, ...]
    left: StructurePoint
    right: StructurePoint
    status: StructureStatus
    parent_known: AwareDatetime | None
    required_depth: int = Field(ge=1)

    @property
    def key(self):
        return digest(self)

    @property
    def closed(self):
        return self.left.pivot.state == "CONFIRMED" and self.right.pivot.state == "CONFIRMED"

    @model_validator(mode="after")
    def order(self):
        if (
            self.left.pivot.index >= self.right.pivot.index
            or self.left.price_coordinate_id != self.right.price_coordinate_id
        ):
            raise ValueError("invalid leg endpoints")
        return self


class LegCheck(Contract):
    question: str
    child: str | None
    status: Literal[
        "VERIFIED", "CONTRADICTED", "PENDING", "MISSING_INPUT", "NOT_COMPARABLE", "BUDGET_LIMITED"
    ]
    reason: str
    known_at: AwareDatetime | None = None
    mapping: tuple[str, str] | None = None
    confirmations: tuple[str, str] | None = None
    components: str | None = None
    proof: str | None = None
    matched: Pattern | None = None
    layers: int = Field(0, ge=0)
    spent: int = Field(0, ge=0)
    allowance: int = Field(0, ge=0)
    reused: bool = False


class LegReview(Contract):
    version: Literal["1.0"] = "1.0"
    context: Literal["DAILY", "INTRADAY", "RECAP"]
    signal_input: str
    cutoff: AwareDatetime
    parent_digest: str | None = None
    parent_readable: AwareDatetime | None = None
    sources: tuple[str, ...]
    questions: tuple[LegQuestion, ...] = Field(max_length=4)
    checks: tuple[LegCheck, ...]
    budget: int = Field(ge=0, le=5000)
    reason: str
    weekly_scope: tuple[tuple[str, str, str], ...] = ()

    @model_validator(mode="after")
    def scoped(self):
        if self.signal_input not in self.sources or sum(c.spent for c in self.checks) > self.budget:
            raise ValueError("missing signal or exceeded subwave budget")
        if (self.parent_digest is None) != (self.parent_readable is None) or (
            self.parent_readable and (self.context == "DAILY" or self.parent_readable > self.cutoff)
        ):
            raise ValueError("daily parent not readable")
        if len({q.key for q in self.questions}) != len(self.questions):
            raise ValueError("duplicate subwave question")
        for q, c in zip(self.questions, self.checks, strict=True):
            if (
                q.key != c.question
                or q.snapshot not in self.sources
                or (c.child and c.child not in self.sources)
            ):
                raise ValueError("wrong subwave proof scope")
            if c.spent > c.allowance or any(
                t and t > self.cutoff
                for t in (
                    q.left.pivot.confirmed_at,
                    q.right.pivot.confirmed_at,
                    q.parent_known,
                    c.known_at,
                )
            ):
                raise ValueError("invalid subwave clock or budget")
            if c.status == "VERIFIED" and not (
                q.closed
                and c.child
                and c.known_at
                and c.mapping
                and c.confirmations
                and c.components
                and c.proof
                and c.matched in q.allowed
                and c.layers >= q.required_depth
            ):
                raise ValueError("incomplete closed leg proof")
            if c.status == "CONTRADICTED" and not (q.closed and c.proof and c.known_at):
                raise ValueError("unproved rejection")
        return self
