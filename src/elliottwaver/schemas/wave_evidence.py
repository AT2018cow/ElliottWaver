"""Versioned current-path evidence. Never used to authorize an index plan."""

from collections import Counter
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.comparison import (
    BranchEvent,
    RankingExplanation,
    RankingSide,
    RoleContrast,
)
from elliottwaver.schemas.index_plan import PlanStructureEvidence
from elliottwaver.schemas.market import Contract
from elliottwaver.schemas.outlook import ConditionRole, OutlookDirection
from elliottwaver.schemas.wave import LevelCondition, Pattern, StructureStatus
from elliottwaver.util import digest

Tier = Literal["OBSERVABLE", "BOUNDARY", "PENDING", "ENDED"]


class PathWitness(Contract):
    extreme: str
    confirmation: str
    extreme_end: AwareDatetime
    confirmation_end: AwareDatetime
    known_at: AwareDatetime
    price: float = Field(gt=0)
    bars_from_extreme: int = Field(ge=0)
    bars_from_confirmation: int = Field(ge=0)
    seconds_from_extreme: float = Field(ge=0)
    seconds_from_confirmation: float = Field(ge=0)

    @model_validator(mode="after")
    def ordered(self):
        if not (
            self.extreme_end < self.confirmation_end <= self.known_at
            and self.extreme != self.confirmation
            and self.bars_from_extreme >= self.bars_from_confirmation
        ):
            raise ValueError("invalid terminal evidence order")
        return self


class PathCrossing(Contract):
    raw_id: str
    end_at: AwareDatetime
    observable_at: AwareDatetime
    after_gap: bool
    phase: Literal["BY_CONFIRMATION", "AFTER_CONFIRMATION"]


class DistanceBand(Contract):
    sessions: int = Field(gt=0)
    samples: int = Field(ge=0, le=60)
    typical_atr: float | None = Field(ge=0)
    distance_atr: float | None = Field(ge=0)
    percent: float

    @property
    def tier(self) -> int:
        if self.typical_atr is None or self.distance_atr is None:
            return 2
        return int(self.distance_atr > self.typical_atr)

    @model_validator(mode="after")
    def populated(self):
        if (self.samples >= 20) != (self.typical_atr is not None):
            raise ValueError("invalid distance sample")
        return self


class StaticWitness(Contract):
    pivot_id: str
    extreme: str
    confirmation: str
    known_at: AwareDatetime


class AssessedLevel(Contract):
    level_id: str
    role: ConditionRole
    condition: LevelCondition
    witness: StaticWitness | None = None
    hit: PathCrossing | None = None
    distances: tuple[DistanceBand, ...] = ()
    reason: str | None = None

    @model_validator(mode="after")
    def applicable(self):
        if self.witness:
            if self.hit or self.reason or self.witness.known_at > self.condition.active_from:
                raise ValueError("a static reference must be known and unspent")
        elif self.distances or not self.reason:
            raise ValueError("unavailable levels need an explanation")
        return self


def level_key(scenario_id, role, condition):
    return digest([scenario_id, role, condition])[:24]


class CountAssessment(Contract):
    scenario_id: str
    rank: int = Field(gt=0)
    structure_key: str
    count_key: str
    pattern: Pattern
    variant: str | None
    stage: str
    direction: Literal["UP", "DOWN"]
    active_wave: str | None
    current: OutlookDirection
    advance: OutlookDirection
    quality: float = Field(ge=0, le=100)
    coverage: float = Field(ge=0, le=1)
    weight: float = Field(ge=0, le=1)
    proof: StructureStatus
    near: bool
    tier: Tier
    reasons: tuple[str, ...]
    endpoint: PathWitness | None
    has_gap: bool
    successors: tuple[str, ...] = ()
    sequence: tuple[tuple[str, str, str | None], ...] = ()
    scales: tuple[float, ...] = ()
    proved: PlanStructureEvidence | None = None
    parent_slots: tuple[tuple[str, int], ...] = ()
    proof_at: AwareDatetime | None = None
    explained_through: str | None = None
    unaccounted_from: str | None = None
    levels: tuple[AssessedLevel, ...] = ()
    remaining_bars: int | None = Field(None, ge=0)

    @model_validator(mode="after")
    def bind(self):
        if len({x.level_id for x in self.levels}) != len(self.levels):
            raise ValueError("duplicate level identity")
        if any(x.level_id != level_key(self.scenario_id, x.role, x.condition) for x in self.levels):
            raise ValueError("level belongs to a different candidate or threshold")
        if self.tier in {"OBSERVABLE", "BOUNDARY"}:
            roles = {x.role for x in self.levels if x.witness}
            if not roles or self.has_gap or not self.endpoint or self.proof == "REJECTED":
                raise ValueError("missing active path evidence")
            if bool(roles & {"ADVANCE", "CURRENT_EVIDENCE"}) != (self.tier == "OBSERVABLE"):
                raise ValueError("incorrect observation tier")
        elif not self.reasons:
            raise ValueError("missing explanation")
        for x in self.levels:
            if hit := x.hit:
                if (
                    not self.endpoint
                    or hit.end_at <= self.endpoint.extreme_end
                    or hit.observable_at < hit.end_at
                ):
                    raise ValueError("invalid crossing")
                if (hit.phase == "BY_CONFIRMATION") != (
                    hit.end_at <= self.endpoint.confirmation_end
                ):
                    raise ValueError("wrong confirmation phase")
                if x.role in {"STAGE_EXIT", "INVALIDATION"} and self.tier != "ENDED":
                    raise ValueError("known breach cannot be reused")
        return self


class HorizonReading(Contract):
    sessions: int = Field(gt=0)
    representatives: tuple[str, ...]
    direction: OutlookDirection
    reason: str


class WaveEvidence(Contract):
    version: Literal["1.0"] = "1.0"
    policy: str
    snapshot: str
    coordinate: str
    signal: str
    cutoff: AwareDatetime
    market: str
    search: str
    pool: int = Field(ge=0)
    reviewed: int = Field(ge=0)
    omitted: int = Field(ge=0)
    tiers: dict[Tier, int]
    exclusions: dict[str, int]
    counts: tuple[CountAssessment, ...]
    horizons: tuple[HorizonReading, HorizonReading]
    sides: tuple[RankingSide, ...]
    comparisons: tuple[RankingExplanation, ...]
    events: tuple[BranchEvent, ...]
    contrasts: tuple[RoleContrast, ...]

    def check_schedule(self, periods):
        from elliottwaver.engine.branch_events import first_event, static_contrasts

        if self.contrasts != static_contrasts(self.counts) or self.events != tuple(
            event for h in self.horizons if (event := first_event(self.counts, h, periods))
        ):
            raise ValueError("branch references or active window disagree")

    @model_validator(mode="after")
    def consistent(self):
        rows = {r.scenario_id: r for r in self.counts}
        ranks = [r.rank for r in self.counts]
        if (
            self.pool != self.reviewed
            or self.omitted + len(rows) != self.pool
            or len(rows) != len(ranks)
            or ranks != sorted(set(ranks))
            or (self.pool and (not ranks or ranks[0] != 1 or ranks[-1] > self.pool))
            or sum(self.tiers.values()) != self.pool
            or min((*self.tiers.values(), *self.exclusions.values(), 0)) < 0
            or Counter(r.tier for r in self.counts) - Counter(self.tiers)
        ):
            raise ValueError("candidate accounting mismatch")
        sides = {item.scenario_id: item for item in self.sides}
        if len(sides) != len(self.sides) or not sides.keys() <= rows.keys():
            raise ValueError("ranking side not registered")
        for key, side in sides.items():
            row = rows[key]
            if (row.quality, row.coverage) != (
                side.score.quality_score,
                side.score.coverage,
            ) or any(p.known_at > self.cutoff for p in side.pivots):
                raise ValueError("ranking evidence does not match the count")
        if any(
            c.left not in sides or (c.right is not None and c.right not in sides)
            for c in self.comparisons
        ):
            raise ValueError("ranking opponent missing")
        if self.pool and (
            not self.comparisons
            or self.comparisons[0].purpose != "ORIGINAL"
            or self.comparisons[0].left != self.counts[0].scenario_id
            or self.comparisons[0].right
            != (self.counts[1].scenario_id if len(self.counts) > 1 else None)
        ):
            raise ValueError("original ordering not preserved")
        sessions = tuple(h.sessions for h in self.horizons)
        for row in self.counts:
            if row.proved and row.proved.count_key != row.count_key:
                raise ValueError("proved partition belongs to another count")
            if (row.proof_at and row.proof_at > self.cutoff) or (
                row.endpoint and row.endpoint.known_at > self.cutoff
            ):
                raise ValueError("future pivot")
            for level in row.levels:
                if (
                    level.condition.coordinate_id != self.coordinate
                    or level.condition.active_from > self.cutoff
                    or (level.hit and level.hit.observable_at > self.cutoff)
                ):
                    raise ValueError("level outside frozen evidence")
                if level.witness and tuple(d.sessions for d in level.distances) != sessions:
                    raise ValueError("incomplete distance evidence")
        for h in self.horizons:
            if len(set(h.representatives)) != len(h.representatives) or any(
                k not in rows or not rows[k].near or rows[k].tier not in {"OBSERVABLE", "BOUNDARY"}
                for k in h.representatives
            ):
                raise ValueError("unqualified current representative")
            if h.direction != "UNKNOWN" and (
                self.search == "SEARCH_LIMITED"
                or len(h.representatives) != 1
                or rows[h.representatives[0]].tier != "OBSERVABLE"
                or rows[h.representatives[0]].advance != h.direction
            ):
                raise ValueError("unsupported current direction")
        return self
