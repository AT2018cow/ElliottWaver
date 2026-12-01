from collections.abc import Iterator, Sequence
from datetime import date, datetime
from fractions import Fraction
from itertools import pairwise
from math import isclose
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.compound_grammar import (
    COMPOUND_LABELS,
    COMPOUND_PROOF,
    compound_profiles,
    compound_triangle_slot,
    compound_variants,
    triangle_parent_slot,
)
from elliottwaver.schemas.classical_guidance import (
    NATIVE_VOLUME_WINDOWS,
    TRIANGLE_B_RATIO_BANDS,
    ClassicalGuidance,
    GuidelineChannel,
    GuidelineObservation,
    GuidelineTarget,
    PeriodBRetracement,
    PeriodTargetConfluence,
    RetracementRole,
    WaveMultiple,
    character_window_start,
    ratio_price,
)
from elliottwaver.schemas.market import Contract, Instrument
from elliottwaver.schemas.wave_multiples import multiple_node_eligible, verify_wave_multiples
from elliottwaver.timeframes import Timeframe
from elliottwaver.util import digest

Pattern = Literal["IMPULSE", "ZIGZAG_ABC", "TRIANGLE", "FLAT", "DIAGONAL", "WXY", "WXYXZ"]
Degree = Literal[
    "SUBMINUETTE",
    "MINUETTE",
    "MINUTE",
    "MINOR",
    "INTERMEDIATE",
    "PRIMARY",
    "CYCLE",
    "SUPERCYCLE",
    "GRAND_SUPERCYCLE",
    "UNKNOWN",
]
ParentContext = Literal["UNKNOWN", "VERIFIED", "PROVISIONAL"]
ParentRelation = Literal["UNKNOWN", "EXACT_LEG", "CONTAINED"]
SubwaveStatus = Literal["UNAVAILABLE", "UNVERIFIED", "VERIFIED"]
DiagonalRole = Literal["LEADING", "ENDING"]
DiagonalGeometry = Literal["CONTRACTING", "EXPANDING"]
DiagonalSubdivision = Literal["33333", "53535"]
WaveFunction = Literal["ACTIONARY", "REACTIONARY"]
WaveMode = Literal["MOTIVE", "CORRECTIVE"]
TRIANGLE_STRUCTURE_CONTRACT_ID = "triangle-whole-partition-v1"


def relative_wave_function(
    parent_direction: Literal["UP", "DOWN"], left: float, right: float
) -> WaveFunction | None:
    if left == right:
        return None
    return "ACTIONARY" if (right > left) == (parent_direction == "UP") else "REACTIONARY"


def structural_mode(pattern: Pattern) -> WaveMode:
    return "MOTIVE" if pattern in {"IMPULSE", "DIAGONAL"} else "CORRECTIVE"


class PivotPoint(Contract):
    pivot_id: str
    index: int = Field(ge=0)
    extreme_bar_id: str
    extreme_at: AwareDatetime
    confirmed_at: AwareDatetime | None = None
    confirmed_bar_id: str | None = Field(None, exclude_if=lambda value: value is None)
    price: float = Field(gt=0)
    kind: Literal["HIGH", "LOW"]
    state: Literal["SEED", "CONFIRMED", "DEVELOPING"]
    scale: float = Field(gt=0)
    threshold_at_extreme: float = Field(gt=0)


class OrthodoxQuote(Contract):
    side: Literal["LOW", "HIGH"]
    bar_index: int = Field(ge=0)
    bar_id: str = Field(min_length=1)
    price: float = Field(gt=0)


class RuleResult(Contract):
    rule_id: str
    status: Literal["PASS", "FAIL", "PENDING"]
    reason: str
    observed: float | None = None
    boundary: float | None = None
    evidence_bar_ids: tuple[str, ...] = ()
    known_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    explanation_node_id: str | None = Field(None, exclude_if=lambda value: value is None)
    excursion_quotes: tuple[OrthodoxQuote, ...] = Field(
        (), max_length=2, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def preserves_excursion_sources(self):
        if self.excursion_quotes and (
            not self.rule_id.startswith("SEGMENT_EXTREMA_")
            or self.status == "FAIL"
            or self.known_at is None
            or len({row.side for row in self.excursion_quotes}) != len(self.excursion_quotes)
            or tuple(dict.fromkeys(row.bar_id for row in self.excursion_quotes))
            != self.evidence_bar_ids
            or self.observed not in {row.price for row in self.excursion_quotes}
        ):
            raise ValueError("orthodox excursion quotes do not match the rule sources")
        return self


class WaveLabel(Contract):
    label: str
    pivot: PivotPoint


class DegreeEstimate(Contract):
    """A display-only duration hint, never proof of an absolute degree."""

    method: Literal["session-span-hint-v1"] = "session-span-hint-v1"
    label: Degree
    timeframe: Timeframe
    anchor_status: Literal["CONFIRMED", "DEVELOPING"]
    start_session: date
    end_session: date
    bar_steps: int = Field(gt=0)
    session_count: int = Field(gt=0)
    trading_minutes: float | None = Field(None, gt=0, exclude_if=lambda value: value is None)
    endpoint_bar_ids: tuple[str, str]
    price_coordinate_id: str
    calendar_version: str
    known_at: AwareDatetime

    @model_validator(mode="after")
    def valid_reference(self):
        if self.label == "UNKNOWN" or self.start_session > self.end_session:
            raise ValueError("a duration hint needs a named band and ordered sessions")
        if (self.trading_minutes is not None) != self.timeframe.endswith("m"):
            raise ValueError("trading minutes describe minute bars only")
        return self


class RelativeDegree(Contract):
    """One witnessed structural step within a specific count."""

    levels: Literal[1] = 1
    known_at: AwareDatetime


class WaveParentOption(Contract):
    parent_key: str
    parent_pattern: Pattern
    wave_label: str
    leg_number: int = Field(ge=1)
    relation: Literal["EXACT_LEG", "CONTAINED"]
    status: Literal["VERIFIED", "PROVISIONAL"]
    relative_levels: Literal[1] | None = None
    evidence_bar_ids: tuple[str, ...] = ()
    parent_node_id: str | None = Field(None, exclude_if=lambda value: value is None)
    child_node_id: str | None = Field(None, exclude_if=lambda value: value is None)
    diagonal_role: DiagonalRole | None = Field(None, exclude_if=lambda value: value is None)
    parent_direction: Literal["UP", "DOWN"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    parent_witness_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    parent_degree_estimate: DegreeEstimate | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def valid_relation(self):
        if self.relation != "EXACT_LEG" and (
            self.relative_levels is not None or self.evidence_bar_ids
        ):
            raise ValueError("only an exact leg can identify relative degree and endpoints")
        if self.status == "VERIFIED" and (
            self.relation != "EXACT_LEG"
            or self.relative_levels != 1
            or len(self.evidence_bar_ids) != 2
            or not self.parent_node_id
            or not self.child_node_id
        ):
            raise ValueError("verified parent relation requires its exact parent and child proof")
        if self.status == "PROVISIONAL" and (
            self.parent_node_id
            or self.child_node_id
            or self.diagonal_role
            or self.parent_direction
            or self.parent_witness_at
            or self.relative_levels is not None
            or self.parent_degree_estimate is not None
        ):
            raise ValueError("provisional parent relation cannot carry a verified tree witness")
        return self


class LevelCondition(Contract):
    kind: Literal["INVALIDATION", "CONFIRMATION", "STAGE_EXIT"]
    side: Literal["HIGH", "LOW", "CLOSE"]
    op: Literal["<", "<=", ">", ">="]
    price: float = Field(gt=0)
    active_from: AwareDatetime
    reason: str
    coordinate_id: str


class PriceZone(Contract):
    low: float = Field(gt=0)
    high: float = Field(gt=0)
    label: str
    methods: tuple[str, ...]
    independent_method_count: int = Field(ge=1)
    conditional: bool = True

    @model_validator(mode="after")
    def ordered(self):
        if self.low > self.high:
            raise ValueError("zone bounds reversed")
        return self


class ScoreEvidence(Contract):
    feature: str
    group: str
    weight: float = Field(ge=0)
    status: Literal["AVAILABLE", "UNAVAILABLE", "NOT_APPLICABLE"]
    value: float | None = None
    fit: float = Field(0, ge=0, le=1)
    explanation: str


class ScoreBreakdown(Contract):
    quality_score: float = Field(ge=0, le=100)
    fit_score: float = Field(ge=0, le=100)
    coverage: float = Field(ge=0, le=1)
    evidence: tuple[ScoreEvidence, ...]
    appearance_rank_bonus: float = Field(0, ge=0, le=5, exclude_if=lambda value: value == 0)

    @property
    def ranking_score(self) -> float:
        return self.quality_score + self.appearance_rank_bonus


class ProjectedPoint(Contract):
    label: str
    target_price: float = Field(gt=0)
    min_bars: int = Field(ge=1)
    reference_bars: int = Field(ge=1)
    max_bars: int = Field(ge=1)
    timeframe: Timeframe = "1d"
    conditional: bool = True


class SubwaveLegEvidence(Contract):
    leg: str
    status: SubwaveStatus
    pattern: Pattern | None = None
    point_count: int = Field(0, ge=0)
    scale: float | None = Field(None, gt=0)
    depth: int = Field(0, ge=0, le=2)
    reason: str


StructureStatus = Literal["VERIFIED", "PENDING", "SEARCH_LIMITED", "REJECTED", "UNRESOLVED"]
PROOF_CLOCK_ID = "proof-clock-v1"


def scoped_proof_clock(engine_version: str) -> bool:
    # Earlier issued artifacts retain their own receipt contract.
    return f"/{PROOF_CLOCK_ID}/" in engine_version


def pivot_within(pivot: PivotPoint, market_at: datetime, cutoff: datetime) -> bool:
    if pivot.extreme_at > market_at:
        return False
    if pivot.state == "DEVELOPING" or (pivot.state == "SEED" and pivot.confirmed_at is None):
        return pivot.confirmed_at is None and pivot.confirmed_bar_id is None
    return (
        pivot.confirmed_at is not None
        and pivot.confirmed_bar_id is not None
        and pivot.extreme_at <= pivot.confirmed_at <= cutoff
    )


class StructurePoint(Contract):
    point_id: str
    pivot: PivotPoint
    bar_id: str
    price_coordinate_id: str
    raw_confirmation_bar_id: str | None = Field(None, exclude_if=lambda value: value is None)
    extreme_observed_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    confirmation_observed_at: AwareDatetime | None = Field(
        None, exclude_if=lambda value: value is None
    )
    extreme_bar_end_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    confirmation_bar_end_at: AwareDatetime | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def valid_bar_order(self):
        if (end := self.extreme_bar_end_at) is not None and end <= self.pivot.extreme_at:
            raise ValueError("extreme bar must end after its market start")
        if (confirmation := self.confirmation_bar_end_at) is not None and (
            self.pivot.state not in {"CONFIRMED", "SEED"}
            or self.pivot.confirmed_bar_id is None
            or self.raw_confirmation_bar_id is None
            or self.confirmation_observed_at is None
            or self.pivot.confirmed_at is None
            or end is None
            or not end < confirmation <= self.pivot.confirmed_at
        ):
            raise ValueError("confirmation bar must be a later completed witnessed bar")
        return self

    def within(self, market_at: datetime, cutoff: datetime, *, live: bool) -> bool:
        if (
            not pivot_within(self.pivot, market_at, cutoff)
            or self.extreme_bar_end_at is None
            or self.extreme_observed_at is None
            or self.extreme_bar_end_at > market_at
            or (
                self.pivot.confirmed_at is not None
                and (
                    self.confirmation_bar_end_at is None or self.confirmation_bar_end_at > market_at
                )
            )
        ):
            return False
        clocks = (self.extreme_observed_at, self.confirmation_observed_at)
        return not live or all(
            stamp is None or stamp <= min(cutoff, self.pivot.confirmed_at or cutoff)
            for stamp in clocks
        )


class ExpandingActionClue(Contract):
    """Observed geometry only, without an admissible action-component proof."""

    points: tuple[StructurePoint, ...] = Field(min_length=6, max_length=6)

    @property
    def known_at(self) -> datetime:
        return max(p.pivot.confirmed_at for p in self.points)

    @model_validator(mode="after")
    def observed_expansion(self):
        pivots = tuple(p.pivot for p in self.points)
        if (
            any(p.state != "CONFIRMED" or p.confirmed_at is None for p in pivots)
            or len({p.price_coordinate_id for p in self.points}) != 1
            or not all(a.index < b.index and a.kind != b.kind for a, b in pairwise(pivots))
        ):
            raise ValueError("expanding action clue requires six confirmed, comparable pivots")
        sign = 1 if pivots[0].kind == "LOW" else -1
        a0, a, b, c, d, e = q = tuple(sign * Fraction(str(p.price)) for p in pivots)
        lengths = tuple(abs(last - first) for first, last in pairwise(q))
        if not (
            a > a0
            and b < a
            and c > a
            and d < b
            and e > c
            and e > a0
            and all(
                prev <= length <= Fraction(3, 2) * prev for prev, length in pairwise(lengths[:4])
            )
        ):
            raise ValueError("expanding action clue contradicts its observed geometry")
        return self


class StructureLeg(Contract):
    wave_label: str
    left_id: str
    right_id: str
    allowed_templates: tuple[Pattern, ...] = ()
    child_node_id: str | None = None
    status: StructureStatus = "UNRESOLVED"
    reason_code: str | None = None
    failed_rule_ids: tuple[str, ...] = ()
    leg_number: int | None = Field(None, ge=1, exclude_if=lambda value: value is None)
    relative_degree: RelativeDegree | None = Field(None, exclude_if=lambda value: value is None)
    wave_function: WaveFunction | None = Field(None, exclude_if=lambda value: value is None)
    child_mode: WaveMode | None = Field(None, exclude_if=lambda value: value is None)
    expanding_action_clue: ExpandingActionClue | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def verified_child_step(self):
        if self.expanding_action_clue is not None and (
            self.wave_label != "Y"
            or self.leg_number != 3
            or self.status != "PENDING"
            or self.child_node_id is not None
            or self.allowed_templates != ("TRIANGLE",)
        ):
            raise ValueError("expanding action clue must not be a certified child")
        if self.relative_degree is not None and (
            self.status != "VERIFIED" or not self.child_node_id
        ):
            raise ValueError("relative degree requires a verified child node")
        if self.child_mode is not None and self.relative_degree is None:
            raise ValueError("child mode requires an independently witnessed subdivision")
        return self


class ExtensionWitness(Contract):
    leg_number: Literal[1, 3, 5]
    child_node_id: str
    price_ratio: float = Field(gt=0)
    bar_ratio: float = Field(gt=0)
    known_at: AwareDatetime


class ExtensionBracket(Contract):
    witnesses: tuple[ExtensionWitness, ...] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def unique_legs(self):
        legs = tuple(w.leg_number for w in self.witnesses)
        if tuple(sorted(set(legs))) != legs:
            raise ValueError("an extension bracket requires distinct action legs in wave order")
        return self


class TriangleCourseEvidence(Contract):
    """The confirmed B endpoint relative to the origin, separate from rail geometry."""

    form: Literal["ORDINARY", "RUNNING", "UNDETERMINED"]
    b_beyond_origin: bool
    origin_bar_id: str
    origin_price: float = Field(gt=0)
    b_bar_id: str
    b_price: float = Field(gt=0)
    known_at: AwareDatetime
    classified_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def valid_course(self):
        if self.form != "UNDETERMINED" and (self.form == "RUNNING") != self.b_beyond_origin:
            raise ValueError("triangle form contradicts its B endpoint evidence")
        if (self.classified_at is None) != (self.form == "UNDETERMINED") or (
            self.classified_at is not None and self.classified_at < self.known_at
        ):
            raise ValueError("triangle geometry cannot precede the confirmed B endpoint")
        return self


def _flat_endpoint_values(points: Sequence[StructurePoint]) -> tuple[float, float, datetime] | None:
    if len(points) != 4:
        return None
    pivots = tuple(point.pivot for point in points)
    times = tuple(p.confirmed_at for p in pivots if p.state == "CONFIRMED" and p.confirmed_at)
    if len(times) != len(points):
        return None
    origin, a, b, c = (Fraction(str(p.price)) for p in pivots)
    span = abs(a - origin)
    if not span:
        return None
    return (float(abs(a - b) / span), float(abs(c - a) / span), max(times))


class FlatEndpointEvidence(Contract):
    """Observed ratios, not proof of the required ABC subdivisions."""

    b_retracement: float = Field(ge=0)
    c_distance_ratio: float = Field(ge=0)
    bar_ids: tuple[str, str, str, str]
    known_at: AwareDatetime

    @classmethod
    def observe(cls, points: Sequence[StructurePoint]) -> "FlatEndpointEvidence | None":
        values = _flat_endpoint_values(points)
        if values is None:
            return None
        b, distance, known = values
        return cls(
            b_retracement=b,
            c_distance_ratio=distance,
            bar_ids=tuple(point.bar_id for point in points),
            known_at=known,
        )


class CompoundEndpointEvidence(Contract):
    """An endpoint-only observation, never a compound acceptance condition."""

    label: Literal["X", "X1", "Y", "X2", "Z"]
    value: float
    origin_relation: Literal["INSIDE", "TOUCH", "PAST"] | None = None
    bar_ids: tuple[str, ...] = Field(min_length=2, max_length=3)
    known_at: AwareDatetime


def compound_endpoint_evidence(
    pattern: Pattern, direction: Literal["UP", "DOWN"], points: Sequence[StructurePoint]
) -> tuple[CompoundEndpointEvidence, ...]:
    if pattern not in {"WXY", "WXYXZ"}:
        return ()
    descriptions = (
        (("X", (0, 1, 2)), ("Y", (1, 3)))
        if pattern == "WXY"
        else (("X1", (0, 1, 2)), ("Y", (1, 3)), ("X2", (2, 3, 4)), ("Z", (3, 5)))
    )
    sign = 1 if direction == "UP" else -1
    rows = []
    for label, index in descriptions:
        if index[-1] >= len(points):
            break
        anchors = tuple(points[i] for i in index)
        if any(
            point.pivot.state != "CONFIRMED" or point.pivot.confirmed_at is None
            for point in anchors
        ):
            continue
        q = tuple(sign * Fraction(str(point.pivot.price)) for point in anchors)
        relation = None
        if len(q) == 3:
            start, action, connector = q
            span = action - start
            if span <= 0 or connector >= action:
                continue
            value = (action - connector) / span
            relation = "INSIDE" if connector > start else "TOUCH" if connector == start else "PAST"
        else:
            value = q[1] - q[0]
        rows.append(
            CompoundEndpointEvidence(
                label=label,
                value=float(value),
                origin_relation=relation,
                bar_ids=tuple(point.bar_id for point in anchors),
                known_at=max(point.pivot.confirmed_at for point in anchors),
            )
        )
    return tuple(rows)


class NestedTriangleEvidence(Contract):
    """A complete alternate subdivision of one parent leg, never mixed with another."""

    leg_number: Literal[3, 4, 5]
    known_at: AwareDatetime
    tree: "WaveStructure"


class StructureNode(Contract):
    node_id: str
    pattern_type: Pattern
    variant: str | None = None
    diagonal_geometry: DiagonalGeometry | None = Field(None, exclude_if=lambda value: value is None)
    diagonal_role: DiagonalRole | None = Field(None, exclude_if=lambda value: value is None)
    diagonal_subdivision: DiagonalSubdivision | None = Field(
        None, exclude_if=lambda value: value is None
    )
    fifth_ending: Literal["PROGRESS", "TRUNCATED"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    triangle_course: TriangleCourseEvidence | None = Field(
        None, exclude_if=lambda value: value is None
    )
    flat_endpoints: FlatEndpointEvidence | None = Field(
        None, exclude_if=lambda value: value is None
    )
    compound_endpoints: tuple[CompoundEndpointEvidence, ...] = Field(
        (), max_length=4, exclude_if=lambda value: not value
    )
    nested_triangle_alternatives: tuple[NestedTriangleEvidence, ...] = Field(
        (), max_length=3, exclude_if=lambda value: not value
    )
    extension_brackets: tuple[ExtensionBracket, ...] = Field((), exclude_if=lambda value: not value)
    timeframe: Timeframe
    direction: Literal["UP", "DOWN"]
    stage: str
    points: tuple[StructurePoint, ...]
    rules: tuple[RuleResult, ...] = ()
    child_links: tuple[StructureLeg, ...] = ()
    status: StructureStatus = "UNRESOLVED"
    requested_depth: int = Field(0, ge=0, le=2)
    verified_depth: int = Field(0, ge=0, le=2)
    reasons: tuple[str, ...] = ()

    @model_validator(mode="after")
    def flat_measurement_matches_its_source(self):
        if (flat := self.flat_endpoints) is not None and (
            self.pattern_type != "FLAT"
            or self.stage != "COMPLETE"
            or flat.bar_ids != tuple(point.bar_id for point in self.points)
            or _flat_endpoint_values(self.points)
            != (flat.b_retracement, flat.c_distance_ratio, flat.known_at)
        ):
            raise ValueError("flat measurements must match their four confirmed endpoints")
        return self

    @model_validator(mode="after")
    def compound_measurement_matches_its_source(self):
        if self.compound_endpoints and self.compound_endpoints != compound_endpoint_evidence(
            self.pattern_type, self.direction, self.points
        ):
            raise ValueError("compound observations must match their confirmed endpoints")
        return self

    @model_validator(mode="after")
    def triangle_course_matches_its_source(self):
        course = self.triangle_course
        if course is None:
            return self
        if self.pattern_type != "TRIANGLE" or len(self.points) < 3:
            raise ValueError("triangle course requires an origin and a confirmed B endpoint")
        origin, middle = self.points[0], self.points[2]
        a, b = origin.pivot.confirmed_at, middle.pivot.confirmed_at
        beyond = (
            middle.pivot.price < origin.pivot.price
            if self.direction == "UP"
            else middle.pivot.price > origin.pivot.price
        )
        if (
            a is None
            or b is None
            or (origin.bar_id, origin.pivot.price) != (course.origin_bar_id, course.origin_price)
            or (middle.bar_id, middle.pivot.price) != (course.b_bar_id, course.b_price)
            or course.b_beyond_origin != beyond
            or course.known_at != max(a, b)
        ):
            raise ValueError("triangle course must match its two confirmed endpoints")
        if course.classified_at is not None:
            times = tuple(point.pivot.confirmed_at for point in self.points)
            if (
                self.stage != "COMPLETE"
                or self.variant not in {"CONTRACTING_TRIANGLE", "BARRIER_TRIANGLE"}
                or len(times) != 6
                or any(at is None for at in times)
                or course.classified_at != max(at for at in times if at is not None)
            ):
                raise ValueError("triangle course classification requires confirmed closing rails")
        return self

    @property
    def is_proved_ending_diagonal(self) -> bool:
        return (
            self.pattern_type == "DIAGONAL"
            and self.diagonal_role == "ENDING"
            and self.diagonal_subdivision == "33333"
            and self.stage == "COMPLETE"
            and self.status == "VERIFIED"
            and len(self.points) == 6
        )

    def matches_ending_rail(self, rail: GuidelineChannel) -> bool:
        if not self.is_proved_ending_diagonal or rail.phase_start is None:
            return False
        return tuple(
            (anchor.bar_id, anchor.bar_index, anchor.price, rail.coordinate_id)
            for anchor in (rail.left, rail.right, rail.phase_start)
        ) == tuple(
            (p.bar_id, p.pivot.index, p.pivot.price, p.price_coordinate_id)
            for p in (self.points[1], self.points[3], self.points[4])
        )

    @property
    def proved_diagonal_role(self) -> DiagonalRole | None:
        if (
            self.pattern_type != "DIAGONAL"
            or self.stage != "COMPLETE"
            or self.status != "VERIFIED"
            or len(self.points) != 6
            or not self.rules
            or any(rule.status != "PASS" for rule in self.rules)
            or any(
                p.pivot.state != "CONFIRMED" or p.pivot.confirmed_at is None for p in self.points
            )
        ):
            return None
        if self.is_proved_ending_diagonal:
            return "ENDING"
        if self.diagonal_role == "LEADING" and self.diagonal_subdivision in {"33333", "53535"}:
            return "LEADING"
        return None

    def matches_diagonal_retracement(self, target: GuidelineTarget) -> bool:
        role = self.proved_diagonal_role
        if role is None:
            return False
        method = (
            "ending_diagonal_origin" if role == "ENDING" else "leading_diagonal_deep_correction"
        )
        fraction = Fraction(1) if role == "ENDING" else Fraction(393, 500)
        first, last = self.points[0], self.points[-1]
        start, end = Fraction(str(first.pivot.price)), Fraction(str(last.pivot.price))
        return (
            target.clause == "G06"
            and target.method == method
            and target.axis == "POINTS"
            and target.child_node_id == self.node_id
            and target.ratio == float(fraction)
            and target.direction == ("DOWN" if self.direction == "UP" else "UP")
            and target.price == float(end + fraction * (start - end))
            and target.expires_after_bar == last.pivot.index + 21
            and target.known_at
            >= max(
                *(p.pivot.confirmed_at for p in self.points),
                *(r.known_at for r in self.rules if r.known_at is not None),
            )
            and len(target.reference_anchors) == 2
            and target.anchor == target.reference_anchors[-1]
            and tuple((a.bar_id, a.bar_index, a.price) for a in target.reference_anchors)
            == tuple((p.bar_id, p.pivot.index, p.pivot.price) for p in (first, last))
        )

    def diagonal_reaction_observations(
        self, owner: str, known_at: datetime
    ) -> tuple[GuidelineObservation, ...]:
        if self.proved_diagonal_role is None or known_at < max(
            *(p.pivot.confirmed_at for p in self.points),
            *(r.known_at for r in self.rules if r.known_at is not None),
        ):
            return ()
        observations = []
        for end in (2, 4):
            sources = self.points[end - 2 : end + 1]
            first, turn, last = (Fraction(str(p.pivot.price)) for p in sources)
            numerator, denominator = abs(last - turn), abs(turn - first)
            if not denominator:
                return ()
            ids = tuple(p.bar_id for p in sources)
            observations.append(
                GuidelineObservation(
                    clause="G16",
                    method=f"diagonal_retracement_{end}",
                    group=digest([owner, "G16", ids])[:16],
                    status="OBSERVED",
                    unit="RATIO",
                    value=float(numerator / denominator),
                    numerator=float(numerator),
                    denominator=float(denominator),
                    expected_band=(0.66, 0.81),
                    known_at=known_at,
                    bar_ids=ids,
                    detail=f"楔形浪 {end} 相对前一作用腿",
                )
            )
        return tuple(observations)


class LeadingWave2Evidence(Contract):
    """An alternate pair of direct subdivisions, not a replacement of the main tree."""

    wave1: "WaveStructure"
    wave2: "WaveStructure"
    known_at: AwareDatetime


def orthodox_excursion_witness(
    rule: RuleResult,
    left: PivotPoint,
    right: PivotPoint,
    nodes: Sequence[StructureNode],
) -> bool:
    """The proved subdivision must expose the out-of-envelope original quotes."""
    low, high = sorted((left.price, right.price))
    observed = rule.observed
    if observed is None or low <= observed <= high or not rule.evidence_bar_ids:
        return False
    if rule.boundary != (low if observed < low else high):
        return False
    quotes = rule.excursion_quotes
    if any(
        not left.index < row.bar_index <= right.index
        or (row.price >= low if row.side == "LOW" else row.price <= high)
        for row in quotes
    ):
        return False
    if (
        quotes
        and observed
        != max(
            quotes,
            key=lambda row: (
                (low - row.price, False) if row.side == "LOW" else (row.price - high, True)
            ),
        ).price
    ):
        return False
    # A range statistic may cite the first of several equal prints. A legal
    # child can use another print of the same quote as its confirmed pivot.
    # Older reports stored only the most distant price, which remains checkable.
    needed = {(row.side, row.price) for row in quotes} or {
        ("LOW" if observed < low else "HIGH", observed)
    }
    ids_by_index = {row.bar_index: row.bar_id for row in quotes}
    for node in nodes:
        for point in node.points:
            p = point.pivot
            if p.index in ids_by_index and ids_by_index[p.index] != point.bar_id:
                return False
            if left.index < p.index < right.index and p.state == "CONFIRMED":
                needed.discard((p.kind, p.price))
    return not needed


class WaveStructure(Contract):
    version: Literal["hierarchical_v1", "classical_structure_v1"] = "hierarchical_v1"
    root_id: str
    status: StructureStatus = "UNRESOLVED"
    requested_depth: int = Field(0, ge=0, le=2)
    verified_depth: int = Field(0, ge=0, le=2)
    nodes: tuple[StructureNode, ...]
    reasons: tuple[str, ...] = ()
    depth_contract: Literal["linked-legs-v1"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    leading_wave2_evidence: LeadingWave2Evidence | None = Field(
        None, exclude_if=lambda value: value is None
    )

    def all_proof_nodes(self) -> Iterator[StructureNode]:
        """Walk retained material, without substituting an alternative into the main tree."""
        yield from self.nodes
        for node in self.nodes:
            for choice in node.nested_triangle_alternatives:
                yield from choice.tree.all_proof_nodes()
        if (pair := self.leading_wave2_evidence) is not None:
            for tree in (pair.wave1, pair.wave2):
                yield from tree.all_proof_nodes()

    def witnessed_depth(self) -> int:
        """Derive the common depth from connected, independently witnessed child legs."""
        lookup = {node.node_id: node for node in self.nodes}
        if len(lookup) != len(self.nodes) or self.root_id not in lookup:
            return -1
        visiting = set()
        depths = {}

        def visit(node):
            if node.node_id in visiting:
                raise ValueError("Cyclic wave subdivision")
            if node.node_id in depths:
                return depths[node.node_id]
            visiting.add(node.node_id)
            edges = {}
            for leg in node.child_links:
                if leg.status != "VERIFIED" or leg.child_node_id is None:
                    continue
                child = lookup.get(leg.child_node_id)
                if child is None or child is node or len(child.points) < 2:
                    raise ValueError("Verified wave leg must identify a valid child")
                key = leg.left_id, leg.right_id
                if (
                    key in edges
                    or key != (child.points[0].point_id, child.points[-1].point_id)
                    or child.pattern_type not in leg.allowed_templates
                    or child.status in {"REJECTED", "UNRESOLVED"}
                ):
                    raise ValueError("Verified wave leg has incompatible evidence")
                edges[key] = 1 + visit(child)
            depth = min(
                (edges.get((a.point_id, b.point_id), 0) for a, b in pairwise(node.points)),
                default=0,
            )
            visiting.remove(node.node_id)
            depths[node.node_id] = depth
            if node.verified_depth > depth:
                raise ValueError("Verified depth exceeds linked child evidence")
            return depth

        try:
            root = lookup[self.root_id]
            depth = visit(root)
            if self.verified_depth != root.verified_depth or self.status != root.status:
                return -1
            return depth
        except ValueError:
            return -1

    def proof_clock_within(self, market_at: datetime, cutoff: datetime, *, live: bool) -> bool:
        return all(
            all(point.within(market_at, cutoff, live=live) for point in node.points)
            and all(rule.known_at is None or rule.known_at <= cutoff for rule in node.rules)
            and all(
                (leg.relative_degree is None or leg.relative_degree.known_at <= cutoff)
                and (
                    leg.expanding_action_clue is None
                    or all(
                        point.within(market_at, cutoff, live=live)
                        for point in leg.expanding_action_clue.points
                    )
                )
                for leg in node.child_links
            )
            for node in self.all_proof_nodes()
        )

    def leading_wave2_pair(self) -> tuple[StructureNode, StructureNode, datetime] | None:
        """Use independently proved direct links from one impulse prefix."""
        if self.version != "classical_structure_v1" or not self.nodes:
            return None
        root = self.nodes[0]
        if (
            root.node_id != self.root_id
            or root.pattern_type != "IMPULSE"
            or len(root.points) < 3
            or any(rule.status == "FAIL" for rule in root.rules)
            or any(
                p.pivot.state != "CONFIRMED" or p.pivot.confirmed_at is None
                for p in root.points[:3]
            )
        ):
            return None
        known = max(p.pivot.confirmed_at for p in root.points[:3])
        direct = []
        if (pair := self.leading_wave2_evidence) is not None:
            for tree in (pair.wave1, pair.wave2):
                if (
                    tree.leading_wave2_evidence is not None
                    or tree.version != self.version
                    or tree.status != "VERIFIED"
                    or tree.verified_depth < 1
                    or not tree.nodes
                    or tree.nodes[0].node_id != tree.root_id
                ):
                    return None
                child_root = tree.nodes[0]
                nodes = {node.node_id: node for node in tree.nodes}
                labels = tuple("12345" if tree is pair.wave1 else "ABC")
                if tuple(link.wave_label for link in child_root.child_links) != labels:
                    return None
                for i, link in enumerate(child_root.child_links):
                    child = nodes.get(link.child_node_id)
                    if tree is pair.wave1:
                        allowed = (
                            ("IMPULSE",)
                            if child_root.diagonal_subdivision == "53535" and i % 2 == 0
                            else ("ZIGZAG_ABC",)
                        )
                    else:
                        allowed = (
                            ("IMPULSE", "DIAGONAL")
                            if i != 1
                            else ("ZIGZAG_ABC", "FLAT", "TRIANGLE", "WXY", "WXYXZ")
                        )
                    if (
                        child is None
                        or not child.points
                        or child.pattern_type not in allowed
                        or link.status != "VERIFIED"
                        or link.relative_degree is None
                        or link.leg_number != i + 1
                        or (child.points[0], child.points[-1]) != child_root.points[i : i + 2]
                    ):
                        return None
                direct.append(child_root)
                for node in tree.all_proof_nodes():
                    if node.timeframe != root.timeframe or any(
                        p.price_coordinate_id != root.points[0].price_coordinate_id
                        for p in node.points
                    ):
                        return None
                    known = max(
                        known,
                        *(
                            p.pivot.confirmed_at
                            for p in node.points
                            if p.pivot.confirmed_at is not None
                        ),
                        *(r.known_at for r in node.rules if r.known_at is not None),
                    )
            if known != pair.known_at:
                return None
        else:
            nodes = {node.node_id: node for node in self.nodes}
            for number in (1, 2):
                link = next((leg for leg in root.child_links if leg.leg_number == number), None)
                if (
                    link is None
                    or link.status != "VERIFIED"
                    or link.relative_degree is None
                    or (child := nodes.get(link.child_node_id)) is None
                ):
                    return None
                direct.append(child)
                known = max(known, link.relative_degree.known_at)
        one, two = direct
        if (
            one.proved_diagonal_role != "LEADING"
            or two.pattern_type != "ZIGZAG_ABC"
            or one.direction != root.direction
            or two.direction == root.direction
            or any(
                n.stage != "COMPLETE"
                or n.status != "VERIFIED"
                or not n.points
                or any(r.status != "PASS" for r in n.rules)
                for n in direct
            )
            or (one.points[0], one.points[-1], two.points[-1]) != root.points[:3]
            or two.points[0] != root.points[1]
        ):
            return None
        return one, two, known

    def leading_wave2_within(
        self, coordinate: str, timeframe: str, market_at: datetime, cutoff: datetime, *, live: bool
    ) -> bool:
        pair = self.leading_wave2_evidence
        return pair is None or (
            pair.known_at <= cutoff
            and all(
                node.timeframe == timeframe
                and all(
                    p.price_coordinate_id == coordinate
                    and p.pivot.extreme_at <= market_at
                    and (
                        not live
                        or all(
                            t is None or t <= cutoff
                            for t in (p.extreme_observed_at, p.confirmation_observed_at)
                        )
                    )
                    for p in node.points
                )
                for tree in (pair.wave1, pair.wave2)
                for node in tree.all_proof_nodes()
            )
        )

    def nested_alternatives_within(
        self, coordinate_id: str, market_as_of: datetime, evidence_as_of: datetime
    ) -> bool:
        return all(
            choice.known_at <= evidence_as_of
            and all(
                point.price_coordinate_id == coordinate_id
                and point.pivot.extreme_at <= market_as_of
                for child in choice.tree.nodes
                for point in child.points
            )
            and choice.tree.nested_alternatives_within(coordinate_id, market_as_of, evidence_as_of)
            for node in self.nodes
            for choice in node.nested_triangle_alternatives
        )

    def nested_ending_legs(self) -> tuple[tuple[StructureNode, StructureNode, RelativeDegree], ...]:
        if self.version != "classical_structure_v1" or self.status != "VERIFIED":
            return ()
        if not any(
            node.node_id != self.root_id and node.is_proved_ending_diagonal for node in self.nodes
        ):
            return ()
        nodes = {node.node_id: node for node in self.nodes}
        seen = {self.root_id}
        pending = [(self.root_id, False)]
        found = []
        while pending:
            parent_id, blocked = pending.pop()
            parent = nodes.get(parent_id)
            if parent is None or parent.status != "VERIFIED":
                continue
            for leg in parent.child_links:
                node = nodes.get(leg.child_node_id)
                number = leg.leg_number
                if (
                    leg.status != "VERIFIED"
                    or leg.relative_degree is None
                    or node is None
                    or node.node_id in seen
                    or node.status != "VERIFIED"
                    or not node.points
                    or number is None
                    or not 1 <= number < len(parent.points)
                    or (node.points[0], node.points[-1])
                    != tuple(parent.points[number - 1 : number + 1])
                    or (leg.left_id, leg.right_id)
                    != (node.points[0].point_id, node.points[-1].point_id)
                ):
                    continue
                nested_blocked = blocked or (
                    parent.pattern_type in {"WXY", "WXYXZ"}
                    and (
                        parent.stage != "COMPLETE"
                        or number != (3 if parent.pattern_type == "WXY" else 5)
                    )
                )
                seen.add(node.node_id)
                pending.append((node.node_id, nested_blocked))
                if (
                    not nested_blocked
                    and (parent.pattern_type, number, leg.wave_label)
                    in {("IMPULSE", 5, "5"), ("ZIGZAG_ABC", 3, "C"), ("FLAT", 3, "C")}
                    and node.is_proved_ending_diagonal
                ):
                    found.append((parent, node, leg.relative_degree))
        return tuple(found)

    def terminal_compound_diagonal(self) -> tuple[str, StructureNode] | None:
        """A complete compound's last simple component has a proved C diagonal."""
        root = next((node for node in self.nodes if node.node_id == self.root_id), None)
        if (
            root is None
            or root.pattern_type not in COMPOUND_LABELS
            or not any(r.rule_id == COMPOUND_PROOF and r.status == "PASS" for r in root.rules)
            or not root.child_links
        ):
            return None
        final = root.child_links[-1]
        for parent, diagonal, _ in self.nested_ending_legs():
            if parent.node_id == final.child_node_id and parent.pattern_type in {
                "ZIGZAG_ABC",
                "FLAT",
            }:
                return final.wave_label, diagonal
        return None

    def retracement_sources(
        self,
    ) -> dict[RetracementRole, tuple[tuple[str, ...], StructureNode, datetime]]:
        if self.version != "classical_structure_v1":
            return {}
        nodes = {node.node_id: node for node in self.nodes}
        root = nodes.get(self.root_id)
        if (
            root is None
            or root.pattern_type != "IMPULSE"
            or root.stage not in {"COMPLETE", "W4_DEVELOPING"}
            or root.status == "REJECTED"
            or any(r.status == "FAIL" for r in root.rules)
        ):
            return {}
        fixed = root.points if root.stage == "COMPLETE" else root.points[:4]
        if len(fixed) != (6 if root.stage == "COMPLETE" else 4) or any(
            p.pivot.state != "CONFIRMED" or p.pivot.confirmed_at is None for p in fixed
        ):
            return {}
        root_at = max(p.pivot.confirmed_at for p in fixed)

        def step(parent, number):
            leg = next((leg for leg in parent.child_links if leg.leg_number == number), None)
            if (
                not leg
                or leg.wave_label != str(number)
                or leg.status != "VERIFIED"
                or not leg.relative_degree
            ):
                return None
            child = nodes.get(leg.child_node_id)
            if (
                child is None
                or child is parent
                or child.timeframe != root.timeframe
                or child.stage != "COMPLETE"
                or child.status not in {"VERIFIED", "PENDING"}
                or any(row.status != "PASS" for row in child.rules)
                or len(child.points) < 2
                or any(
                    p.pivot.state != "CONFIRMED" or p.pivot.confirmed_at is None
                    for p in child.points
                )
                or (child.points[0], child.points[-1])
                != tuple(parent.points[number - 1 : number + 1])
                or (leg.left_id, leg.right_id)
                != (child.points[0].point_id, child.points[-1].point_id)
            ):
                return None
            at = max(
                leg.relative_degree.known_at,
                *(p.pivot.confirmed_at for p in child.points),
                *(r.known_at for r in child.rules if r.known_at is not None),
            )
            return child, at

        selected = {}

        def put(role, parent, number, ancestors, witness_at):
            if (result := step(parent, number)) and structural_mode(
                result[0].pattern_type
            ) == "CORRECTIVE":
                child, at = result
                selected[role] = ((*ancestors, child.node_id), child, max(root_at, witness_at, at))

        if root.stage == "W4_DEVELOPING":
            if (third := step(root, 3)) and third[0].pattern_type == "IMPULSE":
                put("WAVE4_OF_WAVE3", third[0], 4, (root.node_id, third[0].node_id), third[1])
        elif root.rules and all(rule.status == "PASS" for rule in root.rules):
            complete_at = max(
                (root_at, *(r.known_at for r in root.rules if r.known_at is not None))
            )
            put("PREVIOUS_WAVE4", root, 4, (root.node_id,), complete_at)
            if (
                root.direction == "UP"
                and (fifth := step(root, 5))
                and fifth[0].pattern_type == "IMPULSE"
            ):
                witnessed = tuple(
                    w.known_at
                    for bracket in root.extension_brackets
                    for w in bracket.witnesses
                    if w.leg_number == 5 and w.child_node_id == fifth[0].node_id
                )
                if witnessed:
                    put(
                        "EXTENDED_FIFTH_WAVE2",
                        fifth[0],
                        2,
                        (root.node_id, fifth[0].node_id),
                        max(complete_at, fifth[1], min(witnessed)),
                    )
        return selected

    @model_validator(mode="after")
    def valid_leg_evidence(self):
        if self.leading_wave2_evidence is not None and self.leading_wave2_pair() is None:
            raise ValueError("leading wave-2 evidence must use the same proved impulse prefix")
        if self.version != "classical_structure_v1":
            return self
        by_id = {node.node_id: node for node in self.nodes}
        for node in self.nodes:
            for rule in node.rules:
                if (
                    rule.explanation_node_id is not None
                    or (rule.status == "PASS" and rule.evidence_bar_ids)
                ) and rule.rule_id.startswith("SEGMENT_EXTREMA_"):
                    self._verify_orthodox_excursion(node, rule, by_id)
            if node.nested_triangle_alternatives:
                self._verify_nested_triangle_alternatives(node, by_id)
            if (
                node.pattern_type == "TRIANGLE"
                and node.stage == "COMPLETE"
                and node.status == "VERIFIED"
            ):
                self._verify_triangle_partition(node, by_id)
            if any(rule.rule_id == COMPOUND_PROOF and rule.status == "PASS" for rule in node.rules):
                self._verify_compound_partition(node, by_id)
            for leg in node.child_links:
                if (clue := leg.expanding_action_clue) is not None and (
                    node.node_id != self.root_id
                    or (node.pattern_type, node.variant, node.stage)
                    != ("WXY", "DOUBLE_THREE", "COMPLETE")
                    or self.status != "PENDING"
                    or node.status != "PENDING"
                    or len(node.points) != 4
                    or (clue.points[0], clue.points[-1]) != node.points[-2:]
                    or tuple(link.wave_label for link in node.child_links) != ("W", "X", "Y")
                    or any(
                        link.status != "VERIFIED"
                        or link.relative_degree is None
                        or (child := by_id.get(link.child_node_id)) is None
                        or child.status != "VERIFIED"
                        or child.verified_depth < 1
                        or child.stage != "COMPLETE"
                        or not child.points
                        or (child.points[0], child.points[-1]) != node.points[i : i + 2]
                        or child.pattern_type
                        not in (
                            {"ZIGZAG_ABC", "FLAT"}
                            if i == 0
                            else {"ZIGZAG_ABC", "FLAT", "WXY", "WXYXZ"}
                        )
                        for i, link in enumerate(node.child_links[:2])
                    )
                    or any(r.rule_id == COMPOUND_PROOF and r.status == "PASS" for r in node.rules)
                ):
                    raise ValueError(
                        "expanding action clue needs its unproved exact compound context"
                    )
                # Archived trees issued before explicit role evidence retain their original shape.
                if leg.wave_function is None and leg.child_mode is None:
                    continue
                number = leg.leg_number
                if number is None or not 1 <= number < len(node.points):
                    raise ValueError("wave function requires two adjacent parent endpoints")
                left, right = node.points[number - 1], node.points[number]
                if (leg.left_id, leg.right_id) != (left.point_id, right.point_id):
                    raise ValueError("leg does not share the parent endpoint IDs")
                if leg.wave_function != relative_wave_function(
                    node.direction, left.pivot.price, right.pivot.price
                ):
                    raise ValueError("wave function contradicts its parent direction")
                if leg.status == "VERIFIED":
                    child = by_id.get(leg.child_node_id)
                    if (
                        child is None
                        or child is node
                        or not child.points
                        or (child.points[0], child.points[-1]) != (left, right)
                    ):
                        raise ValueError("verified child does not share both parent endpoints")
                    if leg.child_mode is not None and (
                        child.status != "VERIFIED"
                        or leg.child_mode != structural_mode(child.pattern_type)
                    ):
                        raise ValueError("child mode contradicts its verified structure")
        # Report a violated partition rule before the aggregate depth it invalidates.
        if (
            self.depth_contract
            or (
                self.verified_depth > 0
                and any(
                    leg.wave_function is not None for node in self.nodes for leg in node.child_links
                )
            )
        ) and self.witnessed_depth() < self.verified_depth:
            raise ValueError("Verified wave depth does not match linked leg evidence")
        return self

    @staticmethod
    def _verify_orthodox_excursion(node, rule, by_id):
        number_text = rule.rule_id.removeprefix("SEGMENT_EXTREMA_")
        number = int(number_text) if number_text.isascii() and number_text.isdecimal() else 0
        link = next((leg for leg in node.child_links if leg.leg_number == number), None)
        child = by_id.get(rule.explanation_node_id)
        invalid = "orthodox excursion requires its own exact witnessed child leg"
        if (
            not 1 <= number < len(node.points)
            or rule.status != "PASS"
            or rule.known_at is None
            or link is None
            or link.status != "VERIFIED"
            or child is None
            or child.node_id == node.node_id
            or link.child_node_id != child.node_id
            or child.stage != "COMPLETE"
            or child.verified_depth < 1
            or not child.points
            or (child.points[0], child.points[-1]) != node.points[number - 1 : number + 1]
            or (link.relative_degree is not None and link.relative_degree.known_at > rule.known_at)
        ):
            raise ValueError(invalid)
        queue = [child]
        visited = {node.node_id}
        subtree = []
        coordinate = node.points[number - 1].price_coordinate_id
        while queue:
            item = queue.pop()
            if item.node_id in visited:
                raise ValueError(invalid)
            visited.add(item.node_id)
            subtree.append(item)
            if (
                item.timeframe != node.timeframe
                or any(
                    point.price_coordinate_id != coordinate
                    or point.pivot.confirmed_at is None
                    or point.pivot.confirmed_at > rule.known_at
                    for point in item.points
                )
                or any(
                    r.status == "FAIL" or (r.known_at is not None and r.known_at > rule.known_at)
                    for r in item.rules
                )
            ):
                raise ValueError(invalid)
            queue.extend(
                by_id[leg.child_node_id]
                for leg in item.child_links
                if leg.status == "VERIFIED" and leg.child_node_id in by_id
            )
        left, right = (point.pivot for point in node.points[number - 1 : number + 1])
        if not orthodox_excursion_witness(rule, left, right, subtree):
            raise ValueError(invalid)

    def expanding_action_clue(self) -> ExpandingActionClue | None:
        if self.version != "classical_structure_v1" or self.status != "PENDING" or not self.nodes:
            return None
        root = self.nodes[0]
        if root.node_id == self.root_id and root.child_links:
            return root.child_links[-1].expanding_action_clue
        return None

    @staticmethod
    def _verify_triangle_partition(node: StructureNode, by_id: dict[str, StructureNode]) -> None:
        if (
            len(node.points) != 6
            or tuple(leg.leg_number for leg in node.child_links) != (1, 2, 3, 4, 5)
            or tuple(leg.wave_label for leg in node.child_links) != tuple("ABCDE")
        ):
            raise ValueError("verified triangle requires all five named proof legs")
        complex_legs = 0
        for index, leg in enumerate(node.child_links):
            left, right = node.points[index : index + 2]
            child = by_id.get(leg.child_node_id)
            if (
                child is None
                or child is node
                or not child.points
                or child.stage != "COMPLETE"
                or child.status != "VERIFIED"
                or leg.status != "VERIFIED"
                or (child.points[0], child.points[-1]) != (left, right)
                or (leg.left_id, leg.right_id) != (left.point_id, right.point_id)
            ):
                raise ValueError("verified triangle requires exact completed child legs")
            if child.pattern_type == "ZIGZAG_ABC":
                continue
            is_zigzag_family = (child.pattern_type, child.variant) in {
                ("WXY", "DOUBLE_ZIGZAG"),
                ("WXYXZ", "TRIPLE_ZIGZAG"),
            } and any(
                rule.rule_id == COMPOUND_PROOF and rule.status == "PASS" for rule in child.rules
            )
            is_nested_triangle = (
                index in {2, 3, 4}
                and node.variant == "CONTRACTING_TRIANGLE"
                and child.pattern_type == "TRIANGLE"
                and child.variant in {"CONTRACTING_TRIANGLE", "BARRIER_TRIANGLE"}
            )
            if not (is_zigzag_family or is_nested_triangle):
                raise ValueError("verified triangle contains a disallowed complex child leg")
            complex_legs += 1
            if complex_legs > 1:
                raise ValueError("verified triangle cannot use two complex child legs")

    @staticmethod
    def _verify_compound_partition(node: StructureNode, by_id: dict[str, StructureNode]) -> None:
        labels = COMPOUND_LABELS.get(node.pattern_type)
        if (
            labels is None
            or node.variant not in compound_variants(node.pattern_type)
            or node.stage != "COMPLETE"
            or len(node.points) != len(labels) + 1
            or tuple(leg.wave_label for leg in node.child_links) != labels
            or tuple(leg.leg_number for leg in node.child_links) != tuple(range(1, len(labels) + 1))
        ):
            raise ValueError("compound proof requires a complete named partition")
        patterns = []
        for index, leg in enumerate(node.child_links):
            left, right = node.points[index : index + 2]
            child = by_id.get(leg.child_node_id) if leg.child_node_id is not None else None
            if (
                leg.status != "VERIFIED"
                or child is None
                or child is node
                or child.stage != "COMPLETE"
                or child.verified_depth < 1
                or not child.points
                or (child.points[0], child.points[-1]) != (left, right)
                or (leg.left_id, leg.right_id) != (left.point_id, right.point_id)
            ):
                raise ValueError("compound proof requires each exact witnessed component")
            if child.pattern_type == "TRIANGLE" and not compound_triangle_slot(
                node.pattern_type, index + 1, node.variant, child.variant
            ):
                raise ValueError("triangle is not allowed in this compound slot")
            patterns.append(child.pattern_type)
        if not any(
            all(pattern in allowed for pattern, allowed in zip(patterns, profile, strict=True))
            for profile in compound_profiles(node.pattern_type, node.variant, len(labels))
        ):
            raise ValueError("compound proof requires a compatible whole partition")

    @staticmethod
    def _verify_nested_triangle_alternatives(node, by_id):
        choices = node.nested_triangle_alternatives
        numbers = tuple(row.leg_number for row in choices)
        if (
            node.pattern_type != "TRIANGLE"
            or node.variant != "CONTRACTING_TRIANGLE"
            or node.stage != "COMPLETE"
            or node.status != "VERIFIED"
            or len(node.points) != 6
            or any(rule.status == "FAIL" for rule in node.rules)
            or tuple(leg.leg_number for leg in node.child_links) != (1, 2, 3, 4, 5)
            or numbers != tuple(sorted(set(numbers)))
        ):
            raise ValueError("nested triangle alternatives need a complete contracting parent")
        for choice in choices:
            tree = choice.tree
            child = next((n for n in tree.nodes if n.node_id == tree.root_id), None)
            number = choice.leg_number
            if (
                tree.version != "classical_structure_v1"
                or tree.status != "VERIFIED"
                or child is None
                or child.pattern_type != "TRIANGLE"
                or child.variant not in {"CONTRACTING_TRIANGLE", "BARRIER_TRIANGLE"}
                or child.stage != "COMPLETE"
                or child.status != "VERIFIED"
                or len(child.points) != 6
                or len(child.child_links) != 5
                or any(leg.status != "VERIFIED" for leg in child.child_links)
                or any(rule.status == "FAIL" for rule in child.rules)
                or (child.points[0], child.points[-1]) != node.points[number - 1 : number + 1]
                or child.node_id == node.child_links[number - 1].child_node_id
            ):
                raise ValueError("nested triangle alternative must own the exact proved child leg")
            times = [point.pivot.confirmed_at for point in node.points]
            for nested in tree.nodes:
                times.extend(point.pivot.confirmed_at for point in nested.points)
                times.extend(rule.known_at for rule in nested.rules if rule.known_at is not None)
            for leg in node.child_links:
                if leg.leg_number == number:
                    continue
                sibling = by_id.get(leg.child_node_id)
                if (
                    sibling is None
                    or sibling.pattern_type != "ZIGZAG_ABC"
                    or sibling.status != "VERIFIED"
                    or leg.status != "VERIFIED"
                    or leg.relative_degree is None
                ):
                    raise ValueError("nested triangle alternative needs four proved single zigzags")
                times.append(leg.relative_degree.known_at)
            if any(at is None for at in times) or choice.known_at != max(
                at for at in times if at is not None
            ):
                raise ValueError("nested triangle alternative clock must match its full proof")


def verify_scenario_channel_scope(
    structure: WaveStructure | None, guidance: ClassicalGuidance | None
) -> None:
    scoped = tuple(rail for rail in guidance.channels if rail.child_node_id) if guidance else ()
    if not scoped:
        return
    owners = {
        (parent.node_id, child.node_id): (child, step)
        for parent, child, step in (structure.nested_ending_legs() if structure else ())
    }
    for rail in scoped:
        proof = owners.get((rail.parent_node_id, rail.child_node_id))
        if (
            rail.parent_relation_key is not None
            or proof is None
            or rail.known_at < proof[1].known_at
            or not proof[0].matches_ending_rail(rail)
        ):
            raise ValueError("nested ending guidance needs its own verified parent tree")


def verify_scenario_retracement_scope(structure, guidance):
    if guidance is None or not guidance.retracements:
        return
    expected = structure.retracement_sources() if structure else {}
    for row in guidance.retracements:
        source = expected.get(row.role)
        if source is None:
            raise ValueError("retracement reference requires its own confirmed leg")
        path, child, known_at = source
        anchors = (child.points[0], child.points[-1])
        if (
            row.node_path != path
            or row.known_at < known_at
            or any(
                p.price_coordinate_id != row.coordinate_id
                or (p.bar_id, p.pivot.index, p.pivot.price)
                != (anchor.bar_id, anchor.bar_index, anchor.price)
                or anchor.known_at < p.pivot.confirmed_at
                for p, anchor in zip(anchors, (row.left, row.right), strict=True)
            )
        ):
            raise ValueError("retracement reference does not belong to its proved leg")


def verify_leading_wave2_reference(
    structure: WaveStructure | None, guidance: ClassicalGuidance | None
) -> None:
    rows = (
        tuple(r for r in guidance.observations if r.method == "leading_wave2_zigzag")
        if guidance
        else ()
    )
    if not rows:
        return
    proof = structure.leading_wave2_pair() if structure is not None else None
    if len(rows) != 1 or proof is None:
        raise ValueError("leading wave-2 reference requires two independently proved direct legs")
    row = rows[0]
    one, two, known = proof
    prefix = structure.nodes[0].points[:3]
    ids = tuple(dict.fromkeys(p.bar_id for p in (*prefix, *one.points, *two.points)))
    zero, turn, end = (Fraction(str(p.pivot.price)) for p in prefix)
    numerator, denominator = abs(turn - end), abs(turn - zero)
    if (
        not denominator
        or row.clause != "G16"
        or row.unit != "RATIO"
        or row.status != "OBSERVED"
        or row.expected_band != (0.786, 0.786)
        or row.known_at is None
        or row.known_at < known
        or row.bar_ids != ids
        or row.group != digest(["G16", ids, "RATIO"])[:16]
        or (row.numerator, row.denominator, row.value)
        != (float(numerator), float(denominator), float(numerator / denominator))
    ):
        raise ValueError("leading wave-2 reference does not match its own proved endpoints")


def verify_scenario_diagonal_targets(
    structure: WaveStructure | None,
    guidance: ClassicalGuidance | None,
    parents: tuple[WaveParentOption, ...],
) -> None:
    if guidance is None:
        return
    targets = tuple(
        t
        for t in guidance.targets
        if t.clause == "G06" and (t.child_node_id or t.parent_relation_key)
    )
    if not targets:
        return
    root = (
        next((n for n in structure.nodes if n.node_id == structure.root_id), None)
        if structure
        else None
    )
    for row in targets:
        if (
            root is None
            or row.parent_relation_key is not None
            or not root.matches_diagonal_retracement(row)
        ):
            raise ValueError("diagonal retracement requires its own verified scenario")
        roles = {
            parent.diagonal_role
            for parent in parents
            if parent.status == "VERIFIED"
            and parent.parent_witness_at is not None
            and parent.parent_witness_at <= row.known_at
        }
        if roles != {root.proved_diagonal_role} or not any(
            p.status == "VERIFIED"
            and p.parent_node_id == row.parent_node_id
            and p.child_node_id == root.node_id
            and p.diagonal_role in roles
            and p.parent_witness_at is not None
            and p.parent_witness_at <= row.known_at
            and p.evidence_bar_ids
            == (root.points[0].pivot.extreme_bar_id, root.points[-1].pivot.extreme_bar_id)
            for p in parents
        ):
            raise ValueError("diagonal retracement requires one unambiguous parent role")


def verify_scenario_golden_sections(
    structure: WaveStructure | None, guidance: ClassicalGuidance | None
) -> None:
    if guidance is None:
        return
    for target in guidance.targets:
        golden = target.golden_section
        if golden is None:
            continue
        root = (
            next((n for n in structure.nodes if n.node_id == structure.root_id), None)
            if structure is not None and structure.version == "classical_structure_v1"
            else None
        )
        if (
            root is None
            or root.pattern_type != "IMPULSE"
            or len(root.points) != 6
            or root.stage != ("COMPLETE" if golden.observed_end is not None else "W5_DEVELOPING")
            or target.direction != root.direction
            or any(r.status == "FAIL" for r in root.rules)
        ):
            raise ValueError("golden section requires its own impulse scenario")
        zero, one, two, three, four, five = root.points

        def matches(a, p):
            return (a.bar_id, a.bar_index, a.price) == (
                p.bar_id,
                p.pivot.index,
                p.pivot.price,
            ) and (p.pivot.confirmed_at is not None and a.known_at >= p.pivot.confirmed_at)

        divider = {"WAVE2_END": two, "WAVE4_START": three, "WAVE4_END": four}.get(
            golden.divider_role
        )
        stamp = tuple(p.pivot.confirmed_at for p in root.points[: 6 if golden.observed_end else 5])
        direction = 1 if target.direction == "UP" else -1
        a, b, c, d, e, wanted = (
            Fraction(str(p))
            for p in (
                zero.pivot.price,
                one.pivot.price,
                two.pivot.price,
                three.pivot.price,
                four.pivot.price,
                target.price,
            )
        )
        truncated = bool(
            golden.observed_end and direction * (golden.observed_end.price - three.pivot.price) <= 0
        )
        if (
            any(at is None or at > target.known_at for at in stamp)
            or not matches(target.reference_anchors[0], zero)
            or (divider is not None and not matches(target.anchor, divider))
            or (
                divider is None
                and not (
                    three.pivot.index < target.anchor.bar_index <= four.pivot.index
                    and direction * (target.anchor.price - four.pivot.price) < 0
                    and direction * (target.anchor.price - one.pivot.price) > 0
                    and target.anchor.known_at >= four.pivot.confirmed_at
                )
            )
            or (golden.observed_end is not None and not matches(golden.observed_end, five))
            or (
                truncated
                and not any(
                    r.rule_id == "TRUNCATED_FIFTH_SUBDIVISION"
                    and r.status == "PASS"
                    and r.known_at is not None
                    and r.known_at <= target.known_at
                    for r in root.rules
                )
            )
            or target.expires_after_bar != four.pivot.index + 21
            or direction * (wanted - e) <= 0
            or (direction * (wanted - d) <= 0) != truncated
            or (
                direction * (d - c) * a < direction * (b - a) * c
                and direction * (target.price - float(e * d / c)) > 0
            )
        ):
            raise ValueError(
                "golden section is outside the proved impulse anchors or hard boundary"
            )
        leg = {"EXTENDED_FIRST": 1, "EXTENDED_FIFTH": 5}.get(golden.basis)
        if leg is not None and not any(
            (leg != 5 or all(w.leg_number != 1 for w in bracket.witnesses))
            and any(
                w.leg_number == leg
                and w.child_node_id == golden.extension_node_id
                and w.known_at <= golden.extension_known_at
                for w in bracket.witnesses
            )
            for bracket in root.extension_brackets
        ):
            raise ValueError("golden section is missing its extension bracket evidence")


def verify_scenario_wave_multiples(
    tree: WaveStructure | None, guide: ClassicalGuidance | None, owner: str
) -> None:
    if guide is not None and guide.multiples:
        root = (
            next((n for n in tree.nodes if n.node_id == tree.root_id), None)
            if tree is not None and tree.version == "classical_structure_v1"
            else None
        )
        verify_wave_multiples(root, guide.multiples, owner)


def wave_multiple_scope(
    root: StructureNode | None,
    rows: tuple[WaveMultiple, ...],
    *,
    timeframe: Timeframe,
    coordinate: str,
    market_at: datetime,
    cutoff: datetime,
) -> bool:
    return not rows or (
        root is not None
        and root.timeframe == timeframe
        and all(
            p.price_coordinate_id == coordinate and p.pivot.extreme_at <= market_at
            for p in root.points
        )
        and all(row.known_at <= cutoff for row in rows)
    )


def verify_triangle_thrust_parent(
    guidance: ClassicalGuidance | None,
    pattern: Pattern,
    stage: str,
    parents: tuple[WaveParentOption, ...],
) -> None:
    thrust = guidance.triangle_thrust if guidance is not None else None
    if thrust is not None and (
        pattern != "TRIANGLE"
        or stage != "COMPLETE"
        or thrust.parent_relation_key is not None
        or not any(
            row.status == "VERIFIED"
            and row.parent_pattern == "IMPULSE"
            and row.wave_label == "4"
            and row.leg_number == 4
            and row.parent_node_id == thrust.parent_node_id
            and row.parent_direction == thrust.direction
            and row.parent_witness_at is not None
            and row.parent_witness_at <= thrust.known_at
            for row in parents
        )
    ):
        raise ValueError("triangle thrust requires its verified wave-4 parent")


class PeriodParentEvidence(Contract):
    """A discovered parent that may be outside the archived top-ranked counts."""

    pattern_type: Pattern
    variant: str | None = None
    stage: str
    timeframe: Timeframe
    price_coordinate_id: str
    waves: tuple[WaveLabel, ...] = Field(min_length=2)

    @property
    def direction(self) -> Literal["UP", "DOWN"]:
        return "UP" if self.waves[1].pivot.price > self.waves[0].pivot.price else "DOWN"


class WaveRelation(Contract):
    weekly_scenario_id: str | None = None
    daily_scenario_id: str | None = None
    parent_wave_label: str | None = None
    relation: Literal["EXACT_LEG", "CONTAINED", "UNDETERMINED", "INCOMPATIBLE"] = "UNDETERMINED"
    status: Literal["VERIFIED", "PROVISIONAL", "UNDETERMINED", "INCOMPATIBLE"] = "UNDETERMINED"
    weekly_point_ids: tuple[str, ...] = ()
    daily_point_ids: tuple[str, ...] = ()
    structure: WaveStructure | None = Field(None, exclude_if=lambda value: value is None)
    relative_degree: RelativeDegree | None = Field(None, exclude_if=lambda value: value is None)
    parent_evidence: PeriodParentEvidence | None = Field(
        None, exclude_if=lambda value: value is None
    )
    classical_guidance: ClassicalGuidance | None = Field(
        None, exclude_if=lambda value: value is None
    )
    ratio_multiples: tuple[WaveMultiple, ...] = Field((), exclude_if=lambda value: not value)
    triangle_b_retracement: PeriodBRetracement | None = Field(
        None, exclude_if=lambda value: value is None
    )
    target_confluence: PeriodTargetConfluence | None = Field(
        None, exclude_if=lambda value: value is None
    )
    reason: str = ""

    @property
    def guidance_owner(self) -> str:
        return digest(
            [
                self.weekly_scenario_id,
                self.parent_wave_label,
                self.weekly_point_ids,
                self.daily_point_ids,
                self.structure.root_id if self.structure is not None else None,
            ]
        )[:24]

    @property
    def ending_guidance_owner(self) -> str:
        return self.guidance_owner

    def owned_triangle_root(self) -> StructureNode | None:
        tree = self.structure
        if (
            self.parent_evidence is None
            or self.status != "VERIFIED"
            or tree is None
            or tree.version != "classical_structure_v1"
        ):
            return None
        return next(
            (n for n in tree.nodes if n.node_id == tree.root_id and n.pattern_type == "TRIANGLE"),
            None,
        )

    def proved_triangle_b_retracement(self) -> PeriodBRetracement | None:
        parent, child = self.parent_evidence, self.owned_triangle_root()
        degree = self.relative_degree
        if (
            parent is None
            or parent.pattern_type != "ZIGZAG_ABC"
            or parent.stage not in {"COMPLETE", "C_DEVELOPING"}
            or self.parent_wave_label != "B"
            or degree is None
            or child is None
            or (course := child.triangle_course) is None
            or course.classified_at is None
            or course.form not in TRIANGLE_B_RATIO_BANDS
            or tuple(wave.label for wave in parent.waves[:3]) != ("0", "A", "B")
            or any(p.price_coordinate_id != parent.price_coordinate_id for p in child.points)
        ):
            return None
        pivots = tuple(w.pivot for w in parent.waves[:3])
        if self.weekly_point_ids != tuple(p.extreme_bar_id for p in pivots[1:]) or any(
            p.state != "CONFIRMED" or p.confirmed_at is None for p in pivots
        ):
            return None
        origin, a, b = (Fraction(str(p.price)) for p in pivots)
        numerator, denominator = abs(a - b), abs(a - origin)
        if not numerator or not denominator:
            return None
        return PeriodBRetracement(
            parent_relation_key=self.guidance_owner,
            child_node_id=child.node_id,
            coordinate_id=parent.price_coordinate_id,
            form=course.form,
            parent_bar_ids=tuple(p.extreme_bar_id for p in pivots),
            triangle_bar_ids=tuple(p.bar_id for p in child.points),
            numerator=float(numerator),
            denominator=float(denominator),
            value=float(numerator / denominator),
            expected_band=TRIANGLE_B_RATIO_BANDS[course.form],
            known_at=max(degree.known_at, course.classified_at, *(p.confirmed_at for p in pivots)),
        )

    def multiple_root(self) -> StructureNode | None:
        tree = self.structure
        if (
            self.status != "VERIFIED"
            or self.relation != "EXACT_LEG"
            or self.relative_degree is None
            or tree is None
            or tree.status != "VERIFIED"
            or tree.version != "classical_structure_v1"
            or not self.weekly_scenario_id
        ):
            return None
        root = next((n for n in tree.nodes if n.node_id == tree.root_id), None)
        if (
            root is None
            or not multiple_node_eligible(root)
            or self.daily_point_ids != tuple(p.pivot.extreme_bar_id for p in root.points)
        ):
            return None
        return root

    @model_validator(mode="after")
    def verified_parent_step(self):
        if (parent := self.parent_evidence) is not None:
            parents = parent.waves
            indices = tuple(wave.pivot.index for wave in parents)
            if indices != tuple(sorted(set(indices))) or not self.weekly_scenario_id:
                raise ValueError("parent evidence requires an ordered discovered candidate")
            slots = tuple(
                (number, left.pivot, right.pivot)
                for number, (left, right) in enumerate(pairwise(parents), 1)
                if right.label == self.parent_wave_label
                and (left.pivot.extreme_bar_id, right.pivot.extreme_bar_id) == self.weekly_point_ids
            )
            if not slots:
                raise ValueError("parent evidence does not contain the referenced leg")
            if (child := self.owned_triangle_root()) is not None:
                self._verify_triangle_role(parent, child, *slots[0])
        if self.relative_degree is not None and (
            self.status != "VERIFIED"
            or self.relation != "EXACT_LEG"
            or len(self.weekly_point_ids) != 2
            or len(self.daily_point_ids) < 2
        ):
            raise ValueError("a cross-period step needs verified matching endpoints")
        if self.structure is not None and self.structure.expanding_action_clue() is not None:
            root = self.structure.nodes[0]
            if (
                self.status != "PROVISIONAL"
                or self.relation != "EXACT_LEG"
                or self.parent_evidence is None
                or self.parent_evidence.timeframe != "1w"
                or self.daily_scenario_id is not None
                or self.relative_degree is not None
                or self.daily_point_ids != tuple(p.pivot.extreme_bar_id for p in root.points)
                or self.classical_guidance is not None
                or self.ratio_multiples
                or self.triangle_b_retracement is not None
                or self.target_confluence is not None
            ):
                raise ValueError(
                    "expanding action clue must stay outside certified period relations"
                )
            _, left, right = slots[0]
            if (
                any(p.state != "CONFIRMED" or p.confirmed_at is None for p in (left, right))
                or (right.price > left.price) != (root.direction == "UP")
                or any(
                    p.price_coordinate_id == self.parent_evidence.price_coordinate_id
                    and not isclose(p.pivot.price, anchor.price, rel_tol=1e-9, abs_tol=1e-10)
                    for p, anchor in ((root.points[0], left), (root.points[-1], right))
                )
            ):
                raise ValueError("expanding action clue does not match the actual period leg")
        if self.classical_guidance is not None:
            if self.classical_guidance.triangle_thrust is not None:
                self._verify_wave4_guidance(self.classical_guidance)
            else:
                if self.classical_guidance.channels or not (
                    self.classical_guidance.targets or self.classical_guidance.observations
                ):
                    self._verify_ending_guidance(self.classical_guidance)
                if self.classical_guidance.targets or self.classical_guidance.observations:
                    self._verify_diagonal_targets(self.classical_guidance)
        if self.ratio_multiples:
            verify_wave_multiples(
                self.multiple_root(),
                self.ratio_multiples,
                self.guidance_owner,
                context_at=self.relative_degree.known_at if self.relative_degree else None,
            )
        if self.target_confluence is not None:
            self._verify_target_confluence(self.target_confluence)
        if (
            self.triangle_b_retracement is not None
            and self.triangle_b_retracement != self.proved_triangle_b_retracement()
        ):
            raise ValueError("B retracement needs its own verified triangle and parent endpoints")
        return self

    def _verify_triangle_role(
        self,
        parent: PeriodParentEvidence,
        child: StructureNode,
        number: int,
        left: PivotPoint,
        right: PivotPoint,
    ) -> None:
        labels = {
            "IMPULSE": tuple("12345"),
            "ZIGZAG_ABC": tuple("ABC"),
            "FLAT": tuple("ABC"),
            "TRIANGLE": tuple("ABCDE"),
            **COMPOUND_LABELS,
        }.get(parent.pattern_type, ())
        if (
            self.relation != "EXACT_LEG"
            or self.relative_degree is None
            or self.structure.status != "VERIFIED"
            or child.status != "VERIFIED"
            or child.stage != "COMPLETE"
            or len(child.points) != 6
            or self.daily_point_ids != tuple(p.pivot.extreme_bar_id for p in child.points)
            or not 1 <= number <= len(labels)
            or labels[number - 1] != self.parent_wave_label
            or (
                parent.pattern_type in COMPOUND_LABELS
                and (
                    parent.variant not in compound_variants(parent.pattern_type)
                    or len(parent.waves) != len(labels) + 1
                )
            )
            or triangle_parent_slot(
                parent.pattern_type, number, parent.variant, parent.stage, child.variant
            )
            is not True
            or any(
                p.state != "CONFIRMED"
                or p.confirmed_at is None
                or p.confirmed_at > self.relative_degree.known_at
                for p in (left, right, *(point.pivot for point in child.points))
            )
            or (right.price > left.price) != (child.direction == "UP")
        ):
            raise ValueError("verified cross-period triangle needs its exact legal parent role")
        same_coordinate = all(
            p.price_coordinate_id == parent.price_coordinate_id for p in child.points
        )
        if same_coordinate and any(
            not isclose(parent_pivot.price, point.pivot.price, rel_tol=1e-9, abs_tol=1e-10)
            for parent_pivot, point in ((left, child.points[0]), (right, child.points[-1]))
        ):
            raise ValueError("verified cross-period triangle price differs from the parent leg")

    def _verify_target_confluence(self, item: PeriodTargetConfluence) -> None:
        root, parent = self.wave4_triangle_root(), self.parent_evidence
        guide = self.classical_guidance
        thrust = guide.triangle_thrust if guide is not None else None
        if (
            root is None
            or parent.stage != "W5_DEVELOPING"
            or thrust is None
            or thrust.state not in {"WAITING_BREAKOUT", "ACTIVE"}
            or item.parent_relation_key != self.guidance_owner
            or item.child_node_id != root.node_id
            or item.coordinate_id != parent.price_coordinate_id
            or item.coordinate_id != thrust.coordinate_id
            or item.child_price != thrust.reference_price
            or item.known_at
            != max(
                thrust.known_at,
                item.evaluation_known_at,
                *(part.known_at for part in item.parent_origins),
            )
        ):
            raise ValueError("confluence must use the same developing W5 parent and proved W4")
        zero, one, two, three, four = (wave.pivot for wave in parent.waves[:5])
        origins = item.parent_origins
        measured = {point.bar_id for point in root.points}
        sign = 1 if parent.direction == "UP" else -1
        if (
            tuple(part.aggregate_bar_id for part in origins)
            != (zero.extreme_bar_id, one.extreme_bar_id, four.extreme_bar_id)
            or any(
                part.source_end_at <= pivot.extreme_at or part.known_at < pivot.confirmed_at
                for part, pivot in zip(origins, (zero, one, four), strict=True)
            )
            or {part.source_bar_id for part in origins[:2]} & measured
            or origins[1].source_end_at > root.points[0].pivot.extreme_at
            or origins[-1].source_end_at <= root.points[-1].pivot.extreme_at
            or (origins[-1].source_bar_id, four.price)
            != (thrust.anchor.bar_id, thrust.anchor.price)
            or not four.index < item.evaluated_parent_index < four.index + 21
            or item.parent_price
            != ratio_price(
                four.price,
                zero.price,
                one.price,
                item.parent_ratio,
                sign,
                pct=item.parent_axis == "PERCENTAGE",
            )
        ):
            raise ValueError("confluence lengths need independent raw origins and a shared base")
        p0, p1, p2, p3, p4 = (Fraction(str(p.price)) for p in (zero, one, two, three, four))
        if sign * (p1 - p0) / p0 > sign * (p3 - p2) / p2 and any(
            sign * (price - float(p4 * p3 / p2)) > 0 for price in item.band
        ):
            raise ValueError("the confluence cannot cross the hard W5 boundary")

    def wave4_triangle_root(self) -> StructureNode | None:
        parent, tree = self.parent_evidence, self.structure
        if (
            self.status != "VERIFIED"
            or self.relation != "EXACT_LEG"
            or not self.weekly_scenario_id
            or self.parent_wave_label != "4"
            or self.relative_degree is None
            or parent is None
            or parent.pattern_type != "IMPULSE"
            or parent.stage not in {"W5_DEVELOPING", "COMPLETE"}
            or tuple(w.label for w in parent.waves[:5]) != ("0", "1", "2", "3", "4")
            or any(
                w.pivot.state != "CONFIRMED"
                or w.pivot.confirmed_at is None
                or w.pivot.confirmed_at > self.relative_degree.known_at
                for w in parent.waves[:5]
            )
            or parent.waves[0].pivot.price == parent.waves[1].pivot.price
            or tree is None
            or tree.version != "classical_structure_v1"
            or tree.status != "VERIFIED"
        ):
            return None
        root = next((node for node in tree.nodes if node.node_id == tree.root_id), None)
        if (
            root is None
            or root.pattern_type != "TRIANGLE"
            or root.stage != "COMPLETE"
            or root.status != "VERIFIED"
            or root.direction == parent.direction
            or len(root.points) != 6
            or self.daily_point_ids != tuple(p.pivot.extreme_bar_id for p in root.points)
        ):
            return None
        return root

    def _verify_wave4_guidance(self, guidance: ClassicalGuidance) -> None:
        thrust = guidance.triangle_thrust
        root = self.wave4_triangle_root()
        if (
            root is None
            or thrust.parent_relation_key != self.guidance_owner
            or thrust.child_node_id != root.node_id
            or thrust.direction != self.parent_evidence.direction
            or thrust.known_at < self.relative_degree.known_at
            or guidance.observations
            or guidance.multiples
            or guidance.retracements
            or guidance.time_windows
            or guidance.session_windows
            or guidance.calendar_windows
            or guidance.duration_ratios
            or guidance.triangle_apices
            or guidance.leg_character
            or guidance.character_comparisons
            or guidance.momentum_divergence is not None
            or guidance.channel_events
            or len(guidance.targets) != 1
            or not self._valid_relation_axes(guidance)
        ):
            raise ValueError("triangle thrust needs its certified cross-period wave-4 proof")
        a, b, c, d, e = root.points[1:]
        measured = tuple(p.pivot.price for p in (a, b, c, d, e))
        sign = 1 if thrust.direction == "UP" else -1
        if (
            not isclose(
                thrust.reference_price,
                e.pivot.price + sign * (max(measured) - min(measured)),
                rel_tol=1e-12,
                abs_tol=1e-12,
            )
            or guidance.targets[0].reference_bar_ids != tuple(p.bar_id for p in root.points[1:])
            or (thrust.anchor.bar_id, thrust.anchor.bar_index, thrust.anchor.price)
            != (e.bar_id, e.pivot.index, e.pivot.price)
            or thrust.expires_after_bar != e.pivot.index + 21
            or any(p.price_coordinate_id != thrust.coordinate_id for p in root.points)
            or any(
                rail.role != "BREAKOUT"
                or rail.clause != "G10"
                or rail.coordinate_id != thrust.coordinate_id
                or tuple((x.bar_id, x.bar_index, x.price) for x in (rail.left, rail.right))
                != tuple((p.bar_id, p.pivot.index, p.pivot.price) for p in (b, d))
                for rail in guidance.channels
            )
        ):
            raise ValueError("triangle thrust prices do not match its verified child")

    def _verify_ending_guidance(self, guidance: ClassicalGuidance) -> None:
        structure = self.structure
        root = (
            next((node for node in structure.nodes if node.node_id == structure.root_id), None)
            if structure is not None and structure.version == "classical_structure_v1"
            else None
        )
        if (
            self.status != "VERIFIED"
            or self.relation != "EXACT_LEG"
            or not self.weekly_scenario_id
            or self.parent_wave_label not in {"5", "C"}
            or self.relative_degree is None
            or root is None
            or structure.status != "VERIFIED"
            or not root.is_proved_ending_diagonal
            or self.daily_point_ids != tuple(p.pivot.extreme_bar_id for p in root.points)
            or guidance.version != "classical_guidance_v2"
            or not self._valid_relation_axes(guidance)
            or guidance.multiples
            or guidance.retracements
            or guidance.time_windows
            or guidance.session_windows
            or guidance.calendar_windows
            or guidance.duration_ratios
            or guidance.triangle_apices
            or guidance.leg_character
            or guidance.character_comparisons
            or guidance.momentum_divergence is not None
        ):
            raise ValueError("ending guidance needs its verified cross-period diagonal proof")
        owner = self.ending_guidance_owner
        for rail in guidance.channels:
            if (
                rail.role != "ENDING_DIAGONAL"
                or rail.parent_relation_key != owner
                or rail.child_node_id != root.node_id
                or rail.known_at < self.relative_degree.known_at
                or not root.matches_ending_rail(rail)
            ):
                raise ValueError("ending guidance is bound to a different parent or child witness")

    def diagonal_retracement_root(self) -> StructureNode | None:
        tree = self.structure
        if (
            self.status != "VERIFIED"
            or self.relation != "EXACT_LEG"
            or not self.weekly_scenario_id
            or self.relative_degree is None
            or tree is None
            or tree.version != "classical_structure_v1"
            or tree.status != "VERIFIED"
        ):
            return None
        root = next((node for node in tree.nodes if node.node_id == tree.root_id), None)
        role = root.proved_diagonal_role if root is not None else None
        expected_labels = {"1", "A"} if role == "LEADING" else {"5", "C"}
        positions = (
            {("IMPULSE", "1"), ("ZIGZAG_ABC", "A")}
            if role == "LEADING"
            else {("IMPULSE", "5"), ("ZIGZAG_ABC", "C"), ("FLAT", "C")}
        )
        if (
            role is None
            or self.parent_wave_label not in expected_labels
            or (
                self.parent_evidence is not None
                and (self.parent_evidence.pattern_type, self.parent_wave_label) not in positions
            )
            or self.daily_point_ids != tuple(p.pivot.extreme_bar_id for p in root.points)
        ):
            return None
        return root

    def _verify_diagonal_targets(self, guidance: ClassicalGuidance) -> None:
        root = self.diagonal_retracement_root()
        if (
            root is None
            or guidance.version != "classical_guidance_v2"
            or len(guidance.targets) > 1
            or guidance.multiples
            or guidance.retracements
            or guidance.time_windows
            or guidance.session_windows
            or guidance.calendar_windows
            or guidance.duration_ratios
            or guidance.triangle_apices
            or guidance.leg_character
            or guidance.character_comparisons
            or guidance.momentum_divergence
            or (guidance.channel_events and not guidance.channels)
        ):
            raise ValueError("diagonal retracement needs its verified cross-period diagonal proof")
        for target in guidance.targets:
            if (
                target.parent_relation_key != self.guidance_owner
                or target.parent_node_id is not None
                or target.known_at < self.relative_degree.known_at
                or not root.matches_diagonal_retracement(target)
            ):
                raise ValueError(
                    "diagonal retracement is bound to a different parent or child witness"
                )
        if guidance.observations:
            known = guidance.observations[0].known_at
            if (
                known is None
                or known < self.relative_degree.known_at
                or root.diagonal_reaction_observations(self.guidance_owner, known)
                != guidance.observations
            ):
                raise ValueError("diagonal ratios are bound to a different parent or child witness")

    @staticmethod
    def _valid_relation_axes(guidance: ClassicalGuidance) -> bool:
        axes = {row.axis for row in guidance.channels}
        return len(axes) == len(guidance.channels) and axes in ({"LINEAR"}, {"LINEAR", "LOG"})


class WaveScenario(Contract):
    scenario_id: str
    name: str
    pattern_type: Pattern
    variant: str | None = Field(None, exclude_if=lambda value: value is None)
    pattern_direction: Literal["UP", "DOWN"]
    next_leg_bias: Literal["UP", "DOWN", "UNKNOWN"]
    stage: str
    degree: Degree = "UNKNOWN"
    degree_estimate: DegreeEstimate | None = Field(None, exclude_if=lambda value: value is None)
    parent_context: ParentContext = "UNKNOWN"
    parent_relation: ParentRelation = "UNKNOWN"
    parent_scenario_id: str | None = None
    parent_pattern: Pattern | None = None
    parent_degree: Degree | None = None
    parent_wave_label: str | None = None
    parent_options: tuple[WaveParentOption, ...] = Field((), exclude_if=lambda value: not value)
    subwave_status: SubwaveStatus = "UNAVAILABLE"
    subwave_evidence: tuple[SubwaveLegEvidence, ...] = ()
    relative_weight: float = Field(0, ge=0, le=1)
    calibrated_event_probability: None = None
    completed_waves: tuple[WaveLabel, ...]
    developing_tip: PivotPoint
    rules: tuple[RuleResult, ...]
    score: ScoreBreakdown
    conditions: tuple[LevelCondition, ...] = ()
    target_zones: tuple[PriceZone, ...] = ()
    projected_path: tuple[ProjectedPoint, ...] = ()
    discovered_scales: tuple[float, ...] = ()
    warnings: tuple[str, ...] = ()
    structure: WaveStructure | None = Field(None, exclude_if=lambda value: value is None)
    classical_guidance: ClassicalGuidance | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def verify_channel_tree(self):
        if self.structure is not None and self.structure.version == "classical_structure_v1":
            excursion_rules = tuple(
                r for r in self.rules if r.rule_id.startswith("SEGMENT_EXTREMA_")
            )
            root = next(
                (n for n in self.structure.nodes if n.node_id == self.structure.root_id), None
            )
            proof_rules = (
                tuple(r for r in root.rules if r.rule_id.startswith("SEGMENT_EXTREMA_"))
                if root is not None
                else ()
            )
            if excursion_rules != proof_rules and any(
                r.explanation_node_id or r.evidence_bar_ids
                for r in (*excursion_rules, *proof_rules)
            ):
                raise ValueError("scenario excursions must match its root proof")
        verify_scenario_channel_scope(self.structure, self.classical_guidance)
        verify_scenario_retracement_scope(self.structure, self.classical_guidance)
        verify_leading_wave2_reference(self.structure, self.classical_guidance)
        verify_scenario_diagonal_targets(
            self.structure, self.classical_guidance, self.parent_options
        )
        verify_scenario_golden_sections(self.structure, self.classical_guidance)
        verify_scenario_wave_multiples(self.structure, self.classical_guidance, self.scenario_id)
        verify_triangle_thrust_parent(
            self.classical_guidance, self.pattern_type, self.stage, self.parent_options
        )
        if (guide := self.classical_guidance) is not None:
            consecutive = {
                right.label: (left.pivot, right.pivot)
                for left, right in pairwise(self.completed_waves)
            }
            for leg in guide.leg_character:
                points = consecutive.get(leg.label)
                if (
                    (leg.pattern is not None and leg.pattern != self.pattern_type)
                    or points is None
                    or any(
                        pivot.confirmed_at is None
                        or (pivot.index, pivot.price) != (anchor.bar_index, anchor.price)
                        or anchor.known_at < pivot.confirmed_at
                        for pivot, anchor in zip(points, (leg.left, leg.right), strict=True)
                    )
                ):
                    raise ValueError("wave character must reference this count's confirmed legs")
            pivots = {row.label: row.pivot for row in self.completed_waves}
            for item in guide.character_comparisons:
                a, b = item.reference, item.compared
                if a is None or b is None or a.bar_indices is None:
                    continue
                labels, placements = NATIVE_VOLUME_WINDOWS.get(
                    item.method,
                    (
                        ("0", "1", "2", "3"),
                        ("START", "CENTRE"),
                    ),
                )
                if (
                    self.pattern_type not in {"IMPULSE", "DIAGONAL"}
                    or (item.clause == "G15" and self.pattern_type != "IMPULSE")
                    or any(
                        label not in pivots or pivots[label].confirmed_at is None
                        for label in labels
                    )
                ):
                    raise ValueError("character comparison requires its own fixed anchors")
                fixed = tuple(pivots[key] for key in labels)
                for window, left, right, place in zip(
                    (a, b), fixed[::2], fixed[1::2], placements, strict=True
                ):
                    start = character_window_start(left.index, right.index, place)
                    if (
                        right.index - left.index < 3
                        or window.bar_indices != tuple(range(start, start + 3))
                        or window.known_at < max(p.confirmed_at for p in fixed)
                    ):
                        raise ValueError("character comparison must use its own fixed windows")
            if guide.momentum_divergence and (
                self.pattern_type != "IMPULSE"
                or guide.momentum_divergence.direction != self.pattern_direction
            ):
                raise ValueError("momentum divergence must use the selected impulse direction")
        return self


class CompoundOutlineEvidence(Contract):
    """One representative of deferred same-frame outlines, never a verified count."""

    pattern_type: Literal["WXY", "WXYXZ"]
    variant: str
    stage: str
    direction: Literal["UP", "DOWN"]
    outlines: int = Field(ge=1)
    endpoint_bar_ids: tuple[str, ...] = Field(min_length=2)
    available_transitions: tuple[int, ...]
    required_profiles: tuple[tuple[int, ...], ...]


class RootFrontierStop(Contract):
    """First unfinished root query, not a count of the unvisited tree."""

    reason: Literal["EXPANSION_LIMIT", "CANDIDATE_RETENTION_LIMIT", "ROOT_PROOF_RESERVE"]
    phase: Literal["BACKBONE", "ORTHODOX", "RETAIN"]
    endpoint_bar_ids: tuple[str, ...] = Field(min_length=2)
    tip_bar_id: str


class RetainedCandidateGroup(Contract):
    pattern: Pattern
    direction: Literal["UP", "DOWN"]
    phase: Literal["COMPLETE", "DEVELOPING"]
    retained: int = Field(ge=0)
    replaced: int = Field(ge=0)
    declined: int = Field(ge=0)


class RootRetention(Contract):
    policy: Literal["stratified_v1"] = "stratified_v1"
    capacity: int = Field(ge=1)
    peak: int = Field(ge=0)
    proof_reserve: int = Field(ge=0)
    groups: tuple[RetainedCandidateGroup, ...] = ()

    @model_validator(mode="after")
    def bounded_accounting(self):
        keys = {(row.pattern, row.direction, row.phase) for row in self.groups}
        if len(keys) != len(self.groups) or not (
            sum(row.retained for row in self.groups) <= self.peak <= self.capacity
        ):
            raise ValueError("inconsistent root candidate retention diagnostics")
        return self


class ZigZagScaleConflict(Contract):
    kind: Literal["INITIAL_BOTH_DIRECTIONS", "EXTENSION_AND_REVERSAL"]
    scale: float = Field(gt=0)
    up_reference_bar_id: str
    down_reference_bar_id: str
    up_gate: float = Field(gt=0)
    down_gate: float = Field(gt=0)

    @model_validator(mode="after")
    def valid_gates(self):
        if self.kind == "INITIAL_BOTH_DIRECTIONS" and self.up_gate > self.down_gate:
            raise ValueError("both startup directions must be compatible with one close")
        if self.kind == "EXTENSION_AND_REVERSAL" and (
            self.up_gate <= self.down_gate or self.up_reference_bar_id != self.down_reference_bar_id
        ):
            raise ValueError("extension and reversal must refer to one prior extreme")
        return self


class ZigZagAmbiguityEvidence(Contract):
    bar_index: int = Field(ge=0)
    bar_id: str
    bar_end_at: AwareDatetime
    known_at: AwareDatetime
    conflicts: tuple[ZigZagScaleConflict, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def ordered_scales(self):
        if self.known_at < self.bar_end_at:
            raise ValueError("intrabar evidence requires a completed bar")
        scales = tuple(row.scale for row in self.conflicts)
        if scales != tuple(sorted(set(scales))):
            raise ValueError("intrabar evidence requires unique ordered scales")
        if any(
            self.bar_id in (row.up_reference_bar_id, row.down_reference_bar_id)
            for row in self.conflicts
        ):
            raise ValueError("intrabar ambiguity requires earlier gate references")
        return self


class SearchDiagnostics(Contract):
    expansions: int = 0
    geometry_expansions: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    proof_expansions: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    leading_wave2_proof_expansions: int = Field(0, ge=0, exclude_if=lambda value: not value)
    frontier_proof_expansions: int | None = Field(
        None, ge=0, exclude_if=lambda value: value is None
    )
    frontier_proof_attempts: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    frontier_proof_group_count: int | None = Field(
        None, ge=0, exclude_if=lambda value: value is None
    )
    frontier_proofs_reused: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    interval_rule_cache_hits: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    interval_grammar_cache_hits: int | None = Field(
        None, ge=0, exclude_if=lambda value: value is None
    )
    interval_stop_cache_hits: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    mandatory_capacity_stops: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    compound_outlines_deferred: tuple[CompoundOutlineEvidence, ...] = Field(
        (), exclude_if=lambda value: not value
    )
    root_paths_deferred: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    root_paths_resumed: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    root_dead_ends: int | None = Field(None, ge=0, exclude_if=lambda value: value is None)
    orthodox_backbones_reused: int | None = Field(
        None, ge=0, exclude_if=lambda value: value is None
    )
    root_frontier_stop: RootFrontierStop | None = Field(
        None, exclude_if=lambda value: value is None
    )
    root_retention: RootRetention | None = Field(None, exclude_if=lambda value: value is None)
    anchor_unreachable_branches: int | None = Field(
        None, ge=0, exclude_if=lambda value: value is None
    )
    pruned: int = 0
    candidates_found: int = 0
    candidates_qualified: int = 0
    search_truncated: bool = False
    cache_hits: int = Field(0, ge=0, exclude_if=lambda value: value == 0)
    truncation_reason: str | None = Field(None, exclude_if=lambda value: value is None)
    anchors: tuple[date, ...] = ()
    anchor_times: tuple[AwareDatetime, ...] = Field((), exclude_if=lambda value: not value)
    pivot_counts: dict[str, int] = Field(default_factory=dict)
    zigzag_ambiguities: tuple[ZigZagAmbiguityEvidence, ...] = Field(
        (), exclude_if=lambda value: not value
    )


IMPULSE_DETAIL_LIMIT = 12
IMPULSE_DETAIL_NODE_LIMIT = 512


def impulse_detail_root(tree: WaveStructure | None) -> StructureNode | None:
    if tree is None or tree.version != "classical_structure_v1":
        return None
    root = next((n for n in tree.nodes if n.node_id == tree.root_id), None)
    if (
        root is None
        or root.pattern_type != "IMPULSE"
        or root.stage != "COMPLETE"
        or root.status not in {"VERIFIED", "PENDING", "SEARCH_LIMITED"}
        or len(root.points) != 6
        or not root.rules
        or any(r.status != "PASS" for r in root.rules)
        or any(p.pivot.state != "CONFIRMED" or p.pivot.confirmed_at is None for p in root.points)
    ):
        return None
    return root


def impulse_detail_clock(tree: WaveStructure) -> datetime:
    return max(
        at
        for node in tree.all_proof_nodes()
        for at in (
            *(p.pivot.confirmed_at or p.pivot.extreme_at for p in node.points),
            *(r.known_at for r in node.rules if r.known_at is not None),
            *(
                link.relative_degree.known_at
                for link in node.child_links
                if link.relative_degree is not None
            ),
            *(w.known_at for group in node.extension_brackets for w in group.witnesses),
            *(choice.known_at for choice in node.nested_triangle_alternatives),
        )
    )


def impulse_fourth_excursion(root: StructureNode) -> str | None:
    return next(
        (
            r.explanation_node_id
            for r in root.rules
            if r.rule_id == "SEGMENT_EXTREMA_4" and r.status == "PASS" and r.explanation_node_id
        ),
        None,
    )


class ImpulseDetail(Contract):
    """A verified count available below the ranking, not a second forecast card."""

    scenario_id: str
    qualified_rank: int = Field(ge=1)
    structure: WaveStructure
    known_at: AwareDatetime
    golden_sections: tuple[GuidelineTarget, ...] = Field((), exclude_if=lambda value: not value)
    ratio_multiples: tuple[WaveMultiple, ...] = Field((), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def verify_detail_scope(self):
        root = impulse_detail_root(self.structure)
        if root is None or (not root.extension_brackets and not impulse_fourth_excursion(root)):
            raise ValueError("impulse detail requires its own completed structural proof")
        nodes = {node.node_id: node for node in self.structure.nodes}
        if len(nodes) != len(self.structure.nodes):
            raise ValueError("impulse detail proof identities must be unique")
        visits = [root]
        seen = set()
        while visits:
            node = visits.pop()
            if node.node_id in seen:
                continue
            seen.add(node.node_id)
            exact = {
                leg.leg_number: nodes.get(leg.child_node_id)
                for leg in node.child_links
                if leg.status == "VERIFIED" and leg.relative_degree is not None
            }
            visits.extend(child for child in exact.values() if child is not None)
            for bracket in node.extension_brackets:
                for item in bracket.witnesses:
                    child = exact.get(item.leg_number)
                    if (
                        child is None
                        or child.node_id != item.child_node_id
                        or child.pattern_type != "IMPULSE"
                        or child.stage != "COMPLETE"
                        or len(child.points) != 6
                        or len(node.points) <= item.leg_number
                        or (child.points[0], child.points[-1])
                        != tuple(node.points[item.leg_number - 1 : item.leg_number + 1])
                        or not child.rules
                        or any(r.status != "PASS" for r in child.rules)
                        or any(
                            p.pivot.state != "CONFIRMED"
                            or p.pivot.confirmed_at is None
                            or p.pivot.confirmed_at > item.known_at
                            for p in child.points
                        )
                        or any(
                            r.known_at is not None and r.known_at > item.known_at
                            for r in child.rules
                        )
                    ):
                        raise ValueError(
                            "extension detail requires the exact direct impulse witness"
                        )
        if (excursion := impulse_fourth_excursion(root)) is not None and not any(
            leg.leg_number == 4
            and leg.child_node_id == excursion
            and leg.status == "VERIFIED"
            and leg.relative_degree is not None
            and excursion in nodes
            for leg in root.child_links
        ):
            raise ValueError("orthodox endpoint detail requires the exact fourth-wave child")
        clocks = (
            impulse_detail_clock(self.structure),
            *(t.known_at for t in self.golden_sections),
            *(m.known_at for m in self.ratio_multiples),
        )
        if self.known_at != max(clocks) or any(
            t.golden_section is None for t in self.golden_sections
        ):
            raise ValueError("impulse detail mixes proof clocks or unrelated targets")
        verify_scenario_golden_sections(
            self.structure,
            ClassicalGuidance(version="classical_guidance_v2", targets=self.golden_sections),
        )
        verify_wave_multiples(root, self.ratio_multiples, self.scenario_id)
        return self


COMPOUND_STAGE_DETAIL_LIMIT = 8
COMPOUND_STAGE_NODE_LIMIT = 200


def compound_prefix_key(points: Sequence[StructurePoint]) -> tuple:
    """Same counted raw pivots, independent of the witnessing scale."""
    return tuple((p.bar_id, p.pivot.kind, p.pivot.price) for p in points)


class CompoundStageDetail(Contract):
    """A qualified reading retained for inspection, outside the decision cards."""

    scenario_id: str
    qualified_rank: int = Field(ge=1)
    structure: WaveStructure

    @property
    def root(self) -> StructureNode:
        return self.structure.nodes[0]

    @model_validator(mode="after")
    def check_phase(self):
        tree = self.structure
        if not tree.nodes or tree.version != "classical_structure_v1" or tree.status == "REJECTED":
            raise ValueError("compound stage requires a classical non-rejected reading")
        root = self.root
        counts = {
            ("WXY", "COMPLETE"): 4,
            ("WXYXZ", "X2_DEVELOPING"): 4,
            ("WXYXZ", "Z_DEVELOPING"): 5,
            ("WXYXZ", "COMPLETE"): 6,
        }
        count = counts.get((root.pattern_type, root.stage))
        fixed = root.stage == "COMPLETE"
        if (
            root.node_id != tree.root_id
            or count is None
            or len(root.points) != count + int(not fixed)
            or tuple(p.pivot.index for p in root.points)
            != tuple(sorted({p.pivot.index for p in root.points}))
            or any(p.pivot.state != "CONFIRMED" for p in root.points[:count])
            or (not fixed and root.points[-1].pivot.state == "CONFIRMED")
            or root.compound_endpoints
            != compound_endpoint_evidence(root.pattern_type, root.direction, root.points[:count])
            or (
                not fixed
                and (
                    tree.status == "VERIFIED"
                    or any(r.rule_id == COMPOUND_PROOF and r.status == "PASS" for r in root.rules)
                )
            )
        ):
            raise ValueError("compound stage does not match its counted raw endpoints")
        return self


ViewPurpose = Literal["FAST_MARKET_DETAIL", "DAILY_SWINGS", "LONG_WINDOW_COMPRESSION"]


def observation_purpose(timeframe: Timeframe) -> ViewPurpose:
    if timeframe.endswith("m"):
        return "FAST_MARKET_DETAIL"
    return "LONG_WINDOW_COMPRESSION" if timeframe == "1w" else "DAILY_SWINGS"


class WaveObservationScope(Contract):
    """Completed input available to a view, distinct from the count's start point."""

    timeframe: Timeframe
    purpose: ViewPurpose
    start_at: AwareDatetime
    end_at: AwareDatetime
    last_session: date
    bar_count: int = Field(gt=0)
    first_raw_bar_id: str = Field(min_length=1)
    last_raw_bar_id: str = Field(min_length=1)

    @model_validator(mode="after")
    def valid_completed_range(self):
        if (
            self.purpose != observation_purpose(self.timeframe)
            or self.end_at <= self.start_at
            or (self.first_raw_bar_id == self.last_raw_bar_id) != (self.bar_count == 1)
        ):
            raise ValueError("observation purpose and ordered completed input must match the view")
        return self

    def matches(self, timeframe: Timeframe, session: date, as_of: datetime) -> bool:
        return self.timeframe == timeframe and self.last_session == session and self.end_at <= as_of


class AnalysisResult(Contract):
    schema_version: Literal["1.0", "1.1"] = "1.0"
    run_id: str
    result_digest: str
    engine_version: str
    config_hash: str
    input_snapshot_id: str
    instrument: Instrument
    as_of: AwareDatetime
    evidence_as_of: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    market_asof: date
    last_bar_end_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    analyzed_at: AwareDatetime
    timeframe: Timeframe = "1d"
    mode: str
    status: Literal["OK", "UNCLEAR", "INSUFFICIENT_DATA", "STALE_DATA", "SEARCH_LIMITED"]
    ambiguity: Literal["LOW", "MEDIUM", "HIGH"]
    latest_price: float = Field(gt=0)
    latest_raw_close: float = Field(gt=0)
    price_coordinate_id: str
    feed: str
    adjustment: str
    observation_scope: WaveObservationScope | None = Field(
        None, exclude_if=lambda value: value is None
    )
    scenarios: tuple[WaveScenario, ...]
    impulse_details: tuple[ImpulseDetail, ...] = Field(
        (), max_length=IMPULSE_DETAIL_LIMIT, exclude_if=lambda value: not value
    )
    impulse_details_eligible: int = Field(0, ge=0, exclude_if=lambda value: not value)
    compound_stage_details: tuple[CompoundStageDetail, ...] = Field(
        (), max_length=COMPOUND_STAGE_DETAIL_LIMIT, exclude_if=lambda value: not value
    )
    compound_stages_eligible: int = Field(0, ge=0, exclude_if=lambda value: not value)
    omitted_weight: float = Field(0, ge=0, le=1)
    diagnostics: SearchDiagnostics
    warnings: tuple[str, ...] = ()

    @model_validator(mode="after")
    def ambiguity_within_cutoff(self):
        if self.observation_scope is not None and not self.observation_scope.matches(
            self.timeframe, self.market_asof, self.as_of
        ):
            raise ValueError("observation scope is outside its analysis window")
        rows = self.diagnostics.zigzag_ambiguities
        positions = tuple(row.bar_index for row in rows)
        if positions != tuple(sorted(set(positions))):
            raise ValueError("intrabar evidence must appear once per bar in market order")
        if any(
            row.bar_end_at > self.as_of or row.known_at > (self.evidence_as_of or self.as_of)
            for row in rows
        ):
            raise ValueError("intrabar evidence exceeds the analysis cutoff")
        cutoff = self.evidence_as_of or self.as_of
        if scoped_proof_clock(self.engine_version):
            live = self.mode == "LIVE"
            if any(
                row.structure is not None
                and not row.structure.proof_clock_within(self.as_of, cutoff, live=live)
                for row in (*self.scenarios, *self.impulse_details, *self.compound_stage_details)
            ) or any(
                not pivot_within(row.developing_tip, self.as_of, cutoff)
                or any(
                    not pivot_within(wave.pivot, self.as_of, cutoff) for wave in row.completed_waves
                )
                or any(rule.known_at is not None and rule.known_at > cutoff for rule in row.rules)
                for row in self.scenarios
            ):
                raise ValueError("wave proof is outside the analysis market or receipt cutoff")
        phases = self.compound_stage_details
        phase_ids = {row.scenario_id for row in phases}
        phase_keys = {
            (row.root.pattern_type, row.root.stage, compound_prefix_key(row.root.points))
            for row in phases
        }
        continuations = {
            compound_prefix_key(row.root.points[:4])
            for row in phases
            if row.root.stage == "X2_DEVELOPING"
        }
        if (
            (self.compound_stages_eligible and not self.engine_version.endswith("/classical_v1"))
            or not len(phases)
            == len(phase_ids)
            == len(phase_keys)
            <= self.compound_stages_eligible
            <= self.diagnostics.candidates_qualified
            or sum(1 for row in phases for _ in row.structure.all_proof_nodes())
            > COMPOUND_STAGE_NODE_LIMIT
            or any(
                row.qualified_rank > self.diagnostics.candidates_qualified
                or (
                    row.root.pattern_type == "WXY"
                    and compound_prefix_key(row.root.points) not in continuations
                )
                or any(
                    node.timeframe != self.timeframe
                    or any(r.known_at is not None and r.known_at > cutoff for r in node.rules)
                    or any(
                        p.price_coordinate_id != self.price_coordinate_id
                        or p.pivot.extreme_at > self.as_of
                        or any(
                            t is not None and t > cutoff
                            for t in (
                                p.pivot.confirmed_at,
                                *(
                                    (p.extreme_observed_at, p.confirmation_observed_at)
                                    if self.mode == "LIVE"
                                    else ()
                                ),
                            )
                        )
                        for p in node.points
                    )
                    for node in row.structure.all_proof_nodes()
                )
                for row in phases
            )
        ):
            raise ValueError("compound stage evidence exceeds the analysis cutoff or scope")
        detail_ids = {row.scenario_id for row in self.impulse_details}
        ranks = tuple(row.qualified_rank for row in self.impulse_details)
        if (
            (self.impulse_details_eligible and not self.engine_version.endswith("/classical_v1"))
            or sum(1 for row in self.impulse_details for _ in row.structure.all_proof_nodes())
            > IMPULSE_DETAIL_NODE_LIMIT
            or not len(self.impulse_details)
            <= self.impulse_details_eligible
            <= max(0, self.diagnostics.candidates_qualified - len(self.scenarios))
            or detail_ids & {row.scenario_id for row in self.scenarios}
            or len(detail_ids) != len(self.impulse_details)
            or ranks != tuple(sorted(set(ranks)))
            or any(
                not len(self.scenarios) < rank <= self.diagnostics.candidates_qualified
                for rank in ranks
            )
            or any(
                row.known_at > cutoff
                or any(
                    n.timeframe != self.timeframe
                    or any(
                        p.price_coordinate_id != self.price_coordinate_id
                        or p.pivot.extreme_at > self.as_of
                        for p in n.points
                    )
                    for n in row.structure.all_proof_nodes()
                )
                for row in self.impulse_details
            )
        ):
            raise ValueError(
                "impulse detail is outside its ranking, price scope or evidence cutoff"
            )
        for row in self.scenarios:
            if row.structure is not None and not row.structure.leading_wave2_within(
                self.price_coordinate_id,
                self.timeframe,
                self.as_of,
                cutoff,
                live=self.mode == "LIVE",
            ):
                raise ValueError(
                    "leading wave-2 evidence exceeds the analysis cutoff or price scope"
                )
            if row.structure is not None and not row.structure.nested_alternatives_within(
                self.price_coordinate_id, self.as_of, self.evidence_as_of or self.as_of
            ):
                raise ValueError("nested triangle proof exceeds the analysis cutoff or price scope")
            if (guide := row.classical_guidance) is not None and not guide.observations_within(
                self.price_coordinate_id,
                self.evidence_as_of or self.as_of,
                self.feed,
                market_at=self.as_of,
            ):
                raise ValueError("guidance exceeds the analysis cutoff, price scope or feed")
            if guide is not None and guide.multiples:
                tree = row.structure
                root = (
                    next((n for n in tree.nodes if n.node_id == tree.root_id), None)
                    if tree
                    else None
                )
                if not wave_multiple_scope(
                    root,
                    guide.multiples,
                    timeframe=self.timeframe,
                    coordinate=self.price_coordinate_id,
                    market_at=self.as_of,
                    cutoff=cutoff,
                ):
                    raise ValueError("wave multiple is outside the analysis cutoff or price scope")
            if (
                (guidance := row.classical_guidance) is not None
                and ((thrust := guidance.triangle_thrust) is not None)
                and not thrust.within(
                    self.price_coordinate_id, self.as_of, self.evidence_as_of or self.as_of
                )
            ):
                raise ValueError("triangle thrust exceeds the analysis cutoff or price scope")
        return self
