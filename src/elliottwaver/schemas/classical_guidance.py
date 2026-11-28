"""Versioned, non-binding observations under the selected wave interpretation."""

from datetime import date, datetime, timedelta
from fractions import Fraction
from math import isclose, log
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.market import Contract

GuidelineId = Literal[
    "G01",
    "G02",
    "G03",
    "G04",
    "G05",
    "G06",
    "G07",
    "G08",
    "G09",
    "G10",
    "G11",
    "G12",
    "G13",
    "G14",
    "G15",
    "G16",
    "G17",
]

TRIANGLE_B_RATIO_BANDS = {"ORDINARY": (0.38, 0.50), "RUNNING": (0.10, 0.40)}


def ratio_price(
    anchor: float, start: float, end: float, ratio: float, direction: int, *, pct=False
) -> float:
    """Apply a signed point length or the reference leg's own percentage length."""
    a, start_q, end_q, r = (Fraction(str(item)) for item in (anchor, start, end, ratio))
    length = abs(end_q - start_q)
    offset = r * length * (a / start_q if pct else 1)
    return float(a + direction * offset)


class GuidelineObservation(Contract):
    clause: GuidelineId
    method: str
    group: str
    status: Literal["OBSERVED", "PROVISIONAL", "UNAVAILABLE", "MANUAL"]
    unit: Literal["POINTS", "RATIO", "BARS", "VOLUME", "PERCENTAGE_POINTS", "NONE"]
    value: float | None = None
    numerator: float | None = None
    denominator: float | None = None
    expected_band: tuple[float, float] | None = None
    known_at: AwareDatetime | None = None
    bar_ids: tuple[str, ...] = ()
    detail: str


class GuidelineAnchor(Contract):
    bar_id: str
    bar_index: int = Field(ge=0)
    price: float = Field(gt=0)
    known_at: AwareDatetime


RetracementRole = Literal["PREVIOUS_WAVE4", "WAVE4_OF_WAVE3", "EXTENDED_FIFTH_WAVE2"]


class GuidelineRetracement(Contract):
    """An observed earlier leg, never a trigger or an invalidation."""

    role: RetracementRole
    node_path: tuple[str, ...] = Field(min_length=2, max_length=3)
    coordinate_id: str
    left: GuidelineAnchor
    right: GuidelineAnchor
    low: GuidelineAnchor
    high: GuidelineAnchor
    known_at: AwareDatetime

    @model_validator(mode="after")
    def range_matches_its_window(self):
        if (
            self.left.bar_index >= self.right.bar_index
            or len(self.node_path) != (2 if self.role == "PREVIOUS_WAVE4" else 3)
            or len(set(self.node_path)) != len(self.node_path)
            or not all(
                self.left.bar_index <= anchor.bar_index <= self.right.bar_index
                for anchor in (self.low, self.high)
            )
            or not self.low.price <= min(self.left.price, self.right.price)
            or not self.high.price >= max(self.left.price, self.right.price)
            or self.known_at
            < max(anchor.known_at for anchor in (self.left, self.right, self.low, self.high))
        ):
            raise ValueError("retracement range must match its observed leg window")
        return self


LegCharacterPattern = Literal[
    "IMPULSE", "DIAGONAL", "ZIGZAG_ABC", "FLAT", "TRIANGLE", "WXY", "WXYXZ"
]
LegCharacterLabel = Literal[
    "1", "2", "3", "4", "5", "A", "B", "C", "D", "E", "W", "X", "Y", "X1", "X2", "Z"
]
LEG_CHARACTER_LABELS = {
    "IMPULSE": tuple("012345"),
    "DIAGONAL": tuple("012345"),
    "ZIGZAG_ABC": tuple("0ABC"),
    "FLAT": tuple("0ABC"),
    "TRIANGLE": tuple("0ABCDE"),
    "WXY": ("0", "W", "X", "Y"),
    "WXYXZ": ("0", "W", "X1", "Y", "X2", "Z"),
}
NATIVE_VOLUME_WINDOWS = {
    "NATIVE_VOLUME_3_VS_1": (("0", "1", "2", "3"), ("CENTRE", "CENTRE")),
    "NATIVE_VOLUME_5_VS_3": (("2", "3", "4", "5"), ("END", "END")),
}
UNKNOWN_VOLUME_UNITS = frozenset({"", "unknown", "unavailable", "n/a"})


def character_window_start(left: int, right: int, placement: str) -> int:
    return (
        left + 1
        if placement == "START"
        else right - 2
        if placement == "END"
        else (left + right - 3) // 2 + 1
    )


class GuidelineLegVolume(Contract):
    """Native volume in three actual bars near the centre of one leg. Not a ratio."""

    feed: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    status: Literal["OBSERVED", "SHORT_WINDOW", "GAP", "NONCOMPARABLE", "NO_VOLUME"]
    sample: "GuidelineCharacterWindow | None" = Field(None, exclude_if=lambda value: value is None)
    known_at: AwareDatetime

    @model_validator(mode="after")
    def native_sample_only_when_comparable(self):
        if (self.status == "OBSERVED") != (self.sample is not None) or (
            (row := self.sample) is not None
            and (
                row.value <= 0
                or row.trading_minutes is None
                or row.bar_indices is None
                or self.unit.strip().lower() in UNKNOWN_VOLUME_UNITS
                or self.known_at != row.known_at
            )
        ):
            raise ValueError("leg volume needs an observable native window, or no numeric result")
        return self


class GuidelineLegCharacter(Contract):
    label: LegCharacterLabel
    pattern: LegCharacterPattern | None = Field(None, exclude_if=lambda value: value is None)
    left: GuidelineAnchor
    right: GuidelineAnchor
    bars: int = Field(gt=0)
    return_pct: float
    dif_pct: float | None = None
    momentum_bar_id: str | None = None
    native_volume: GuidelineLegVolume | None = Field(None, exclude_if=lambda value: value is None)
    known_at: AwareDatetime

    @model_validator(mode="after")
    def linked_price_and_clock(self):
        if (
            self.right.bar_index - self.left.bar_index != self.bars
            or not isclose(self.return_pct, 100 * (self.right.price / self.left.price - 1))
            or self.known_at < max(self.left.known_at, self.right.known_at)
            or (self.dif_pct is None) != (self.momentum_bar_id is None)
            or (self.momentum_bar_id is not None and self.momentum_bar_id != self.right.bar_id)
            or (
                self.pattern is not None
                and self.label not in LEG_CHARACTER_LABELS[self.pattern][1:]
            )
        ):
            raise ValueError("leg character mismatches its price or momentum evidence")
        if (volume := self.native_volume) is not None:
            start = character_window_start(self.left.bar_index, self.right.bar_index, "CENTRE")
            if volume.known_at < self.known_at or (
                (sample := volume.sample) is not None
                and (
                    self.bars < 3
                    or sample.label != self.label
                    or sample.bar_indices != (start, start + 1, start + 2)
                )
            ):
                raise ValueError("leg volume must use its own completed centre window")
        return self


class GuidelineCharacterWindow(Contract):
    label: LegCharacterLabel
    bar_ids: tuple[str, str, str]
    bar_indices: tuple[int, int, int] | None = Field(None, exclude_if=lambda value: value is None)
    end_at: AwareDatetime
    known_at: AwareDatetime
    trading_minutes: int | None = Field(default=None, gt=0)
    value: float

    @model_validator(mode="after")
    def valid_window_clock(self):
        if self.known_at < self.end_at or len(set(self.bar_ids)) != 3:
            raise ValueError("character window needs three unique observable source bars")
        if (indices := self.bar_indices) is not None and (
            indices[0] < 0 or indices != tuple(range(indices[0], indices[0] + 3))
        ):
            raise ValueError("character window must use consecutive original bar positions")
        return self


class GuidelineCharacterComparison(Contract):
    clause: Literal["G13", "G15"]
    method: Literal["NATIVE_VOLUME_3_VS_1", "NATIVE_VOLUME_5_VS_3", "CENTRE_3_VS_START_1"]
    feed: str
    unit: str
    degree_band: Literal["UNKNOWN", "BELOW_PRIMARY", "PRIMARY_OR_HIGHER"]
    status: Literal["OBSERVED", "SHORT_WINDOW", "GAP", "NONCOMPARABLE", "NO_VOLUME"]
    reference: GuidelineCharacterWindow | None = None
    compared: GuidelineCharacterWindow | None = None
    difference: float | None = None
    ratio: float | None = None
    known_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def linked_comparison(self):
        definition = {
            "NATIVE_VOLUME_3_VS_1": ("G13", "1", "3"),
            "NATIVE_VOLUME_5_VS_3": ("G13", "3", "5"),
            "CENTRE_3_VS_START_1": ("G15", "1", "3"),
        }
        clause, first, second = definition[self.method]
        if (
            self.clause != clause
            or not self.feed
            or not self.unit
            or (self.clause == "G15" and self.unit != "PCT_PER_BAR")
            or (self.clause == "G15" and self.status == "NO_VOLUME")
        ):
            raise ValueError("wave character method does not match its metric")
        a, b = self.reference, self.compared
        if self.status != "OBSERVED":
            if any(item is not None for item in (a, b, self.difference, self.ratio)):
                raise ValueError("unavailable windows must not imply a numeric result")
            return self
        if (
            a is None
            or b is None
            or (a.label, b.label) != (first, second)
            or a.end_at >= b.end_at
            or set(a.bar_ids) & set(b.bar_ids)
            or a.trading_minutes != b.trading_minutes
            or self.known_at != max(a.known_at, b.known_at)
            or (a.bar_indices is None) != (b.bar_indices is None)
            or (a.bar_indices is not None and a.bar_indices[-1] >= b.bar_indices[0])
        ):
            raise ValueError("comparison needs two ordered observable windows")
        if self.clause == "G13":
            if (
                a.trading_minutes is None
                or (a.bar_indices is not None and self.unit.strip().lower() in UNKNOWN_VOLUME_UNITS)
                or a.value <= 0
                or b.value <= 0
                or self.ratio is None
                or not isclose(self.ratio, b.value / a.value)
                or self.difference is not None
            ):
                raise ValueError("volume comparison requires equivalent trading windows")
        elif (
            self.difference is None
            or not isclose(self.difference, b.value - a.value, abs_tol=1e-12)
            or self.ratio is not None
        ):
            raise ValueError("speed comparison must preserve the two speeds")
        return self


class GuidelineMomentumDivergence(Contract):
    reference: GuidelineLegCharacter
    compared: GuidelineLegCharacter
    direction: Literal["UP", "DOWN"]
    price_progress: bool
    momentum_weakened: bool
    known_at: AwareDatetime

    @model_validator(mode="after")
    def validate_comparison(self):
        a, b = self.reference, self.compared
        sign = 1 if self.direction == "UP" else -1
        if (
            (a.label, b.label) != ("3", "5")
            or a.right.bar_index >= b.left.bar_index
            or a.dif_pct is None
            or b.dif_pct is None
            or self.price_progress != (sign * (b.right.price - a.right.price) > 0)
            or self.momentum_weakened != (sign * (b.dif_pct - a.dif_pct) < 0)
            or self.known_at != max(a.known_at, b.known_at)
        ):
            raise ValueError("momentum observation must compare the signed third and fifth legs")
        return self


class GuidelineChannel(Contract):
    channel_id: str
    clause: Literal["G07", "G08", "G09", "G10", "G11"]
    role: Literal[
        "INITIAL",
        "REDRAW_UPPER",
        "REDRAW_LOWER",
        "CORRECTION",
        "BREAKOUT",
        "ENDING_DIAGONAL",
        "TRIANGLE_AC",
        "TRIANGLE_BD",
    ]
    axis: Literal["LINEAR", "LOG"]
    coordinate_id: str
    left: GuidelineAnchor
    right: GuidelineAnchor
    parallel: GuidelineAnchor | None = None
    known_at: AwareDatetime
    confirmed_through_at: AwareDatetime | None = Field(None, exclude_if=lambda v: v is None)
    phase_start: GuidelineAnchor | None = Field(None, exclude_if=lambda v: v is None)
    parent_node_id: str | None = Field(None, exclude_if=lambda v: v is None)
    parent_relation_key: str | None = Field(None, exclude_if=lambda v: v is None)
    child_node_id: str | None = Field(None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def ending_role_is_witnessed(self):
        if self.confirmed_through_at is not None and self.confirmed_through_at > self.known_at:
            raise ValueError("a channel cannot precede its anchor confirmations")
        if self.role == "ENDING_DIAGONAL" and (
            self.clause != "G09"
            or bool(self.parent_node_id) == bool(self.parent_relation_key)
            or self.parallel is not None
            or self.phase_start is None
            or self.phase_start.bar_index <= self.right.bar_index
            or self.known_at < self.phase_start.known_at
        ):
            raise ValueError("an ending-diagonal rail requires its phase and parent evidence")
        if (self.parent_relation_key is not None or self.child_node_id is not None) and (
            self.role != "ENDING_DIAGONAL" or not self.child_node_id
        ):
            raise ValueError("a proof-bound rail requires an ending-diagonal child identity")
        return self


class GuidelineChannelEvent(Contract):
    clause: Literal["G09"] = "G09"
    channel_id: str
    kind: Literal[
        "APPROACH", "INTRABAR_AMBIGUOUS", "CLOSE_OUTSIDE", "REENTRY_CLOSE", "REENTRY_CONFIRMED"
    ]
    bar_id: str
    prior_bar_id: str | None = None
    known_at: AwareDatetime
    rail_price: float = Field(gt=0)
    bar_close: float = Field(gt=0)
    bar_end_at: AwareDatetime | None = Field(None, exclude_if=lambda v: v is None)
    approach_band: float | None = Field(None, gt=0, exclude_if=lambda v: v is None)


class GuidelineTime(Contract):
    clause: Literal["G11"] = "G11"
    axis: Literal["TRADING_BARS"] = "TRADING_BARS"
    anchor_bar_id: str
    anchor_bar_index: int = Field(ge=0)
    elapsed_bars: int = Field(gt=0)
    remaining_bars: int = Field(gt=0)
    known_at: AwareDatetime

    @model_validator(mode="after")
    def remaining_within_span(self):
        if self.remaining_bars > self.elapsed_bars:
            raise ValueError("remaining bars exceed the anchored timing span")
        return self


class GuidelineSessionTime(Contract):
    clause: Literal["G11"] = "G11"
    axis: Literal["TRADING_SESSIONS"] = "TRADING_SESSIONS"
    anchor_bar_id: str
    anchor_session: date
    target_session: date
    elapsed_sessions: int = Field(gt=0)
    known_at: AwareDatetime
    calendar_version: str
    anchor_source_bar_id: str | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def after_anchor_session(self):
        if self.target_session <= self.anchor_session:
            raise ValueError("target session must follow its source session")
        return self


class GuidelineCalendarTime(Contract):
    clause: Literal["G11"] = "G11"
    axis: Literal["CALENDAR_DAYS"] = "CALENDAR_DAYS"
    anchor_bar_id: str
    anchor_source_bar_id: str
    anchor_day: date
    target_day: date
    elapsed_days: int = Field(gt=0)
    known_at: AwareDatetime

    @model_validator(mode="after")
    def on_calendar_axis(self):
        if self.anchor_day + timedelta(days=self.elapsed_days) != self.target_day:
            raise ValueError("calendar day target does not match its anchor and offset")
        return self


class GuidelineTimedLeg(Contract):
    labels: tuple[str, str]
    left: GuidelineAnchor
    right: GuidelineAnchor
    count: int = Field(gt=0)
    price_span: float = Field(gt=0)
    sessions: tuple[date, date] | None = Field(None, exclude_if=lambda value: value is None)
    session_bar_ids: tuple[str, str] | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def anchors_bound_leg(self):
        if self.right.bar_index <= self.left.bar_index or self.price_span != abs(
            self.right.price - self.left.price
        ):
            raise ValueError("timed leg price and endpoints disagree")
        return self


class GuidelineDurationRatio(Contract):
    clause: Literal["G11"] = "G11"
    axis: Literal["TRADING_BARS", "TRADING_SESSIONS", "CALENDAR_DAYS"]
    reference: GuidelineTimedLeg
    compared: GuidelineTimedLeg
    ratio: float = Field(gt=0)
    known_at: AwareDatetime
    calendar_version: str | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def same_axis(self):
        legs = (self.reference, self.compared)
        if (
            self.reference.right.bar_index > self.compared.left.bar_index
            or self.ratio != self.compared.count / self.reference.count
            or self.known_at
            < max(anchor.known_at for leg in legs for anchor in (leg.left, leg.right))
        ):
            raise ValueError("duration ratio does not match its units or witness")
        for leg in legs:
            if self.axis == "TRADING_BARS":
                if (
                    leg.sessions is not None
                    or leg.session_bar_ids is not None
                    or (leg.count != leg.right.bar_index - leg.left.bar_index)
                ):
                    raise ValueError("bar duration cannot be measured in dates")
            elif (
                leg.sessions is None
                or leg.session_bar_ids is None
                or leg.sessions[0] >= leg.sessions[1]
            ):
                raise ValueError("a date duration needs both ordered source dates")
            elif (
                self.axis == "CALENDAR_DAYS"
                and leg.count != (leg.sessions[1] - leg.sessions[0]).days
            ):
                raise ValueError("calendar duration cannot be measured in trading sessions")
        if (self.axis == "TRADING_SESSIONS") != (self.calendar_version is not None):
            raise ValueError("only trading session durations use the trading calendar")
        return self


class GuidelineTriangleApex(Contract):
    clause: Literal["G11"] = "G11"
    axis: Literal["TRADING_BARS"] = "TRADING_BARS"
    price_axis: Literal["LINEAR", "LOG"]
    coordinate_id: str
    rail_ids: tuple[str, str]
    bar_index: float = Field(gt=0)
    observed_through_bar: int = Field(ge=0)
    price: float = Field(gt=0)
    known_at: AwareDatetime

    @model_validator(mode="after")
    def future_reference(self):
        if self.bar_index <= self.observed_through_bar or len(set(self.rail_ids)) != 2:
            raise ValueError("two distinct rails must meet after the observed prefix")
        return self


class WaveMultiple(Contract):
    method: str
    axis: Literal["POINTS", "PERCENTAGE"]
    base: tuple[GuidelineAnchor, GuidelineAnchor]
    compared: tuple[GuidelineAnchor, GuidelineAnchor]
    references: tuple[float, ...]
    source_group: str
    known_at: AwareDatetime

    @staticmethod
    def _length(leg: tuple[GuidelineAnchor, GuidelineAnchor], pct: bool) -> Fraction:
        origin, end = (Fraction(str(item.price)) for item in leg)
        delta = end - origin
        return delta / origin if pct else delta

    @property
    def ratio(self) -> float:
        pct = self.axis == "PERCENTAGE"
        return float(abs(self._length(self.compared, pct) / self._length(self.base, pct)))

    @model_validator(mode="after")
    def observed_spans(self):
        a, b, c, d = (*self.base, *self.compared)
        if (
            not a.bar_index < b.bar_index <= c.bar_index < d.bar_index
            or (b.price - a.price)
            * (d.price - c.price)
            * (-1 if self.method == "flat_b_vs_a" else 1)
            <= 0
            or self.known_at < max(a.known_at, b.known_at, c.known_at, d.known_at)
            or tuple(sorted(set(self.references))) != self.references
            or any(r <= 0 for r in self.references)
        ):
            raise ValueError("wave multiple requires ordered same-direction confirmed spans")
        return self


class GoldenSection(Contract):
    basis: Literal["ORDINARY_FIFTH", "EXTENDED_FIFTH", "EXTENDED_FIRST"]
    divider_role: Literal["WAVE2_END", "WAVE4_START", "WAVE4_END", "WAVE4_EXTREME"]
    observed_end: GuidelineAnchor | None = None
    extension_node_id: str | None = None
    extension_known_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def extension_and_divider_agree(self):
        if (
            (self.divider_role == "WAVE2_END") != (self.basis == "EXTENDED_FIRST")
            or (self.extension_node_id is not None) != (self.basis != "ORDINARY_FIFTH")
            or (self.extension_known_at is not None) != (self.extension_node_id is not None)
            or (self.basis == "EXTENDED_FIFTH" and self.observed_end is None)
        ):
            raise ValueError("golden section requires its own extension and dividing point")
        return self


class GuidelineTarget(Contract):
    clause: GuidelineId
    group: str
    method: str
    axis: Literal["POINTS", "PERCENTAGE"]
    direction: Literal["UP", "DOWN"]
    price: float = Field(gt=0)
    ratio: float = Field(gt=0)
    anchor: GuidelineAnchor
    reference_bar_ids: tuple[str, ...]
    reference_anchors: tuple[GuidelineAnchor, ...] = Field((), exclude_if=lambda value: not value)
    parent_node_id: str | None = None
    parent_relation_key: str | None = Field(None, exclude_if=lambda value: value is None)
    child_node_id: str | None = Field(None, exclude_if=lambda value: value is None)
    golden_section: GoldenSection | None = Field(None, exclude_if=lambda value: value is None)
    known_at: AwareDatetime
    expires_after_bar: int = Field(ge=1)
    condition: str
    invalidation: str

    @model_validator(mode="after")
    def reference_matches_its_clock(self):
        if (self.method == "golden_impulse_section") != (self.golden_section is not None):
            raise ValueError("golden section requires typed evidence")
        if self.reference_anchors and (
            self.reference_bar_ids != tuple(ref.bar_id for ref in self.reference_anchors)
            or self.known_at
            < max(self.anchor.known_at, *(ref.known_at for ref in self.reference_anchors))
        ):
            raise ValueError("target references must match their original bars and be observable")
        if (golden := self.golden_section) is not None:
            if (
                self.clause != "G17"
                or self.method != "golden_impulse_section"
                or self.axis != "POINTS"
                or len(self.reference_anchors) != 2
                or self.anchor != self.reference_anchors[1]
                or self.reference_anchors[0].bar_index >= self.anchor.bar_index
                or (
                    golden.extension_known_at is not None
                    and golden.extension_known_at > self.known_at
                )
                or (
                    golden.observed_end is not None
                    and (
                        golden.observed_end.known_at > self.known_at
                        or golden.observed_end.bar_index <= self.anchor.bar_index
                    )
                )
            ):
                raise ValueError("golden section requires ordered, observable impulse anchors")
            allowed = {
                "ORDINARY_FIFTH": (0.382,),
                "EXTENDED_FIFTH": (0.618,),
                "EXTENDED_FIRST": (0.382, 0.618),
            }
            origin, divider = (Fraction(str(a.price)) for a in self.reference_anchors)
            ratio = Fraction(str(self.ratio))
            if (
                self.ratio not in allowed[golden.basis]
                or (divider > origin) != (self.direction == "UP")
                or self.price != float((divider - ratio * origin) / (1 - ratio))
            ):
                raise ValueError("golden section price does not match its evidence")
        return self


class PeriodAnchorOrigin(Contract):
    aggregate_bar_id: str
    source_bar_id: str
    source_end_at: AwareDatetime
    known_at: AwareDatetime

    @model_validator(mode="after")
    def visible_source(self):
        if self.source_end_at > self.known_at:
            raise ValueError("an extreme origin is not known before its source bar closes")
        return self


class PeriodBRetracement(Contract):
    """Zigzag B/A under one verified cross-period triangle interpretation."""

    parent_relation_key: str
    child_node_id: str
    coordinate_id: str
    form: Literal["ORDINARY", "RUNNING"]
    parent_bar_ids: tuple[str, str, str]
    triangle_bar_ids: tuple[str, ...] = Field(min_length=6, max_length=6)
    numerator: float = Field(gt=0)
    denominator: float = Field(gt=0)
    value: float = Field(gt=0)
    expected_band: tuple[float, float]
    known_at: AwareDatetime


class PeriodTargetConfluence(Contract):
    """One pair of conditional W5 references, not a new target or trading condition."""

    method: Literal["WAVE1_AND_TRIANGLE_THRUST"] = "WAVE1_AND_TRIANGLE_THRUST"
    parent_relation_key: str
    child_node_id: str
    coordinate_id: str
    parent_axis: Literal["POINTS", "PERCENTAGE"]
    parent_ratio: Literal[0.618, 1.0]
    parent_price: float = Field(gt=0)
    child_price: float = Field(gt=0)
    # W0 and W1 measure the parent leg. W4 is the shared projection origin,
    # not a second measurement of the child's triangle.
    parent_origins: tuple[PeriodAnchorOrigin, PeriodAnchorOrigin, PeriodAnchorOrigin]
    evaluated_parent_index: int = Field(ge=0)
    evaluation_known_at: AwareDatetime
    max_distance: float = Field(gt=0)
    known_at: AwareDatetime

    @property
    def band(self) -> tuple[float, float]:
        return (min(self.parent_price, self.child_price), max(self.parent_price, self.child_price))

    @model_validator(mode="after")
    def close_and_observable(self):
        low, high = (Fraction(str(p)) for p in self.band)
        times = tuple(origin.source_end_at for origin in self.parent_origins)
        if (
            high - low > Fraction(str(self.max_distance))
            or self.evaluation_known_at > self.known_at
            or any(item.known_at > self.known_at for item in self.parent_origins)
            or times != tuple(sorted(set(times)))
            or len({item.source_bar_id for item in self.parent_origins}) != 3
        ):
            raise ValueError("confluence needs two close, observable, separately anchored prices")
        return self


class TriangleThrustEvent(Contract):
    kind: Literal["BREAKOUT", "REFERENCE_TOUCH", "EXTENSION_CLOSE", "E_EXIT"]
    bar_id: str
    bar_index: int = Field(ge=0)
    bar_end_at: AwareDatetime
    known_at: AwareDatetime
    threshold: float = Field(gt=0)
    observed_price: float = Field(gt=0)
    price_field: Literal["CLOSE", "HIGH", "LOW"]


class TriangleThrust(Contract):
    """A versioned observation of one proved wave-4 triangle, not an order."""

    version: Literal["triangle-thrust-v1"] = "triangle-thrust-v1"
    parent_node_id: str | None = Field(None, exclude_if=lambda value: value is None)
    parent_relation_key: str | None = Field(None, exclude_if=lambda value: value is None)
    child_node_id: str | None = Field(None, exclude_if=lambda value: value is None)
    rail_id: str
    reference_group: str
    coordinate_id: str
    direction: Literal["UP", "DOWN"]
    state: Literal[
        "WAITING_BREAKOUT",
        "RAIL_UNAVAILABLE",
        "ACTIVE",
        "REFERENCE_TOUCHED",
        "EXTENSION_POSSIBLE",
        "STAGE_EXIT",
        "AMBIGUOUS",
        "INCOMPLETE",
        "EXPIRED",
    ]
    anchor: GuidelineAnchor
    reference_price: float = Field(gt=0)
    known_at: AwareDatetime
    expires_after_bar: int = Field(ge=1)
    observed_through_bar: int = Field(ge=0)
    current_rail_price: float | None = Field(None, gt=0)
    missing_from: AwareDatetime | None = None
    events: tuple[TriangleThrustEvent, ...] = ()

    def within(self, coordinate_id: str, market_at: datetime, evidence_at: datetime) -> bool:
        return (
            self.coordinate_id == coordinate_id
            and self.known_at <= evidence_at
            and (self.missing_from is None or self.missing_from <= market_at)
            and all(
                event.bar_end_at <= market_at and event.known_at <= evidence_at
                for event in self.events
            )
        )

    @model_validator(mode="after")
    def coherent_observation(self):
        sign = 1 if self.direction == "UP" else -1
        by_kind = {event.kind: event for event in self.events}
        if (
            bool(self.parent_node_id) == bool(self.parent_relation_key)
            or bool(self.parent_relation_key) != bool(self.child_node_id)
            or self.known_at < self.anchor.known_at
            or sign * (self.reference_price - self.anchor.price) <= 0
            or not self.anchor.bar_index <= self.observed_through_bar < self.expires_after_bar
            or len(by_kind) != len(self.events)
            or (self.missing_from is not None) != (self.state == "INCOMPLETE")
            or (self.state == "WAITING_BREAKOUT" and self.current_rail_price is None)
        ):
            raise ValueError("invalid triangle thrust scope or state")
        for event in self.events:
            signed = sign * (event.observed_price - event.threshold)
            if (
                not self.anchor.bar_index < event.bar_index <= self.observed_through_bar
                or event.known_at < max(self.known_at, event.bar_end_at)
                or (event.kind == "BREAKOUT" and (event.price_field != "CLOSE" or signed <= 0))
                or (
                    event.kind in {"REFERENCE_TOUCH", "EXTENSION_CLOSE"}
                    and event.threshold != self.reference_price
                )
                or (event.kind == "REFERENCE_TOUCH" and signed < 0)
                or (
                    event.kind == "EXTENSION_CLOSE"
                    and (event.price_field != "CLOSE" or signed <= 0)
                )
                or (
                    event.kind == "E_EXIT" and (event.threshold != self.anchor.price or signed >= 0)
                )
            ):
                raise ValueError("invalid triangle thrust event evidence")
        if any(
            previous.bar_index > following.bar_index or previous.known_at > following.known_at
            for previous, following in zip(self.events, self.events[1:], strict=False)
        ):
            raise ValueError("triangle thrust event clocks must not go backwards")
        breakout, touch, extension, exit_ = (
            by_kind.get(kind)
            for kind in ("BREAKOUT", "REFERENCE_TOUCH", "EXTENSION_CLOSE", "E_EXIT")
        )
        if (
            (touch is not None and (breakout is None or touch.bar_index < breakout.bar_index))
            or (extension is not None and (touch is None or extension.bar_index < touch.bar_index))
            or (exit_ is not None and self.events[-1] != exit_)
            or (self.state == "ACTIVE" and (breakout is None or touch is not None or exit_))
            or (self.state == "REFERENCE_TOUCHED" and (touch is None or extension or exit_))
            or (self.state == "EXTENSION_POSSIBLE" and (extension is None or exit_))
            or (self.state == "STAGE_EXIT" and exit_ is None)
            or (
                self.state == "AMBIGUOUS"
                and (touch is None or exit_ is None or touch.bar_index != exit_.bar_index)
            )
            or (self.state in {"WAITING_BREAKOUT", "RAIL_UNAVAILABLE"} and self.events)
        ):
            raise ValueError("triangle thrust sequence contradicts its state")
        return self


class ClassicalGuidance(Contract):
    version: Literal["classical_guidance_v1", "classical_guidance_v2"] = "classical_guidance_v1"
    observations: tuple[GuidelineObservation, ...] = ()
    channels: tuple[GuidelineChannel, ...] = ()
    channel_events: tuple[GuidelineChannelEvent, ...] = ()
    time_windows: tuple[GuidelineTime, ...] = ()
    session_windows: tuple[GuidelineSessionTime, ...] = ()
    targets: tuple[GuidelineTarget, ...] = ()
    multiples: tuple[WaveMultiple, ...] = Field((), exclude_if=lambda value: not value)
    retracements: tuple[GuidelineRetracement, ...] = Field((), exclude_if=lambda value: not value)
    triangle_thrust: TriangleThrust | None = Field(None, exclude_if=lambda value: value is None)
    calendar_windows: tuple[GuidelineCalendarTime, ...] = Field(
        (), exclude_if=lambda value: not value
    )
    duration_ratios: tuple[GuidelineDurationRatio, ...] = Field(
        (), exclude_if=lambda value: not value
    )
    triangle_apices: tuple[GuidelineTriangleApex, ...] = Field(
        (), exclude_if=lambda value: not value
    )
    leg_character: tuple[GuidelineLegCharacter, ...] = Field((), exclude_if=lambda value: not value)
    character_comparisons: tuple[GuidelineCharacterComparison, ...] = Field(
        (), exclude_if=lambda value: not value
    )
    momentum_divergence: GuidelineMomentumDivergence | None = Field(
        None, exclude_if=lambda value: value is None
    )

    def observations_within(
        self, coordinate_id: str, cutoff: datetime, feed: str, *, market_at: datetime
    ) -> bool:
        return (
            all(
                item.known_at is None or item.known_at <= cutoff
                for item in (
                    *self.observations,
                    *self.targets,
                    *self.multiples,
                    *self.retracements,
                    *self.time_windows,
                    *self.session_windows,
                    *self.calendar_windows,
                    *self.duration_ratios,
                    *self.triangle_apices,
                    *self.leg_character,
                    *self.character_comparisons,
                    *((self.momentum_divergence,) if self.momentum_divergence else ()),
                )
            )
            and all(apex.coordinate_id == coordinate_id for apex in self.triangle_apices)
            and all(row.coordinate_id == coordinate_id for row in self.retracements)
            and all(
                row.feed == feed
                and all(
                    sample is None or sample.end_at <= market_at
                    for sample in (row.reference, row.compared)
                )
                for row in self.character_comparisons
            )
            and all(
                (volume := leg.native_volume) is None
                or (
                    volume.feed == feed
                    and volume.known_at <= cutoff
                    and (volume.sample is None or volume.sample.end_at <= market_at)
                )
                for leg in self.leg_character
            )
        )

    @model_validator(mode="after")
    def channel_sequence_keeps_its_evidence(self):
        if self.version != "classical_guidance_v2":
            if (
                any(
                    row.confirmed_through_at is not None
                    or row.phase_start is not None
                    or row.parent_node_id is not None
                    or row.parent_relation_key is not None
                    or row.child_node_id is not None
                    for row in self.channels
                )
                or any(
                    row.kind in {"APPROACH", "REENTRY_CLOSE"}
                    or row.bar_end_at is not None
                    or row.approach_band is not None
                    for row in self.channel_events
                )
                or self.triangle_thrust is not None
                or self.retracements
                or self.calendar_windows
                or self.duration_ratios
                or self.triangle_apices
                or self.leg_character
                or self.character_comparisons
                or self.momentum_divergence is not None
                or self.multiples
            ):
                raise ValueError("staged channel observations require guidance version 2")
            return self
        if len({row.role for row in self.retracements}) != len(self.retracements):
            raise ValueError("duplicate retracement role in one count")
        if len({row.label for row in self.leg_character}) != len(self.leg_character) or len(
            {row.method for row in self.character_comparisons}
        ) != len(self.character_comparisons):
            raise ValueError("duplicate wave character evidence")
        counts = tuple(
            row
            for row in self.observations
            if row.clause == "G04" and row.method == "independent_target_groups"
        )
        if counts and (
            len(counts) != 1
            or counts[0].value
            != len({target.group for target in self.targets if target.clause != "G10"})
        ):
            raise ValueError("the target source count must match the archived groups")
        if (divergence := self.momentum_divergence) is not None and (
            divergence.reference not in self.leg_character
            or divergence.compared not in self.leg_character
        ):
            raise ValueError("momentum comparison must use the same issued legs")
        channels = {item.channel_id: item for item in self.channels}
        for apex in self.triangle_apices:
            ac, bd = (channels.get(key) for key in apex.rail_ids)
            if (
                ac is None
                or bd is None
                or (ac.role, bd.role) != ("TRIANGLE_AC", "TRIANGLE_BD")
                or not ac.left.bar_index
                < bd.left.bar_index
                < ac.right.bar_index
                < bd.right.bar_index
                or any(
                    rail.axis != apex.price_axis
                    or rail.clause != "G11"
                    or rail.coordinate_id != apex.coordinate_id
                    or rail.parallel is not None
                    or rail.known_at > apex.known_at
                    or rail.right.bar_index > apex.observed_through_bar
                    for rail in (ac, bd)
                )
            ):
                raise ValueError("triangle apex needs its same-axis rail evidence")
            transform = log if apex.price_axis == "LOG" else float
            slopes = []
            for rail in (ac, bd):
                y = transform(rail.left.price)
                slope = (transform(rail.right.price) - y) / (
                    rail.right.bar_index - rail.left.bar_index
                )
                expected = y + slope * (apex.bar_index - rail.left.bar_index)
                if not isclose(transform(apex.price), expected, rel_tol=1e-11, abs_tol=1e-11):
                    raise ValueError("triangle apex is not on both source rails")
                slopes.append(slope)
            if slopes[0] == slopes[1]:
                raise ValueError("parallel price rails do not define a distinct triangle apex")
        history = {}
        latest = {}
        for item in self.channel_events:
            channel = channels.get(item.channel_id)
            last = latest.get(item.channel_id)
            if (
                channel is None
                or channel.role not in {"REDRAW_UPPER", "ENDING_DIAGONAL"}
                or channel.confirmed_through_at is None
                or item.bar_end_at is None
                or item.bar_end_at <= channel.confirmed_through_at
                or item.known_at < max(channel.known_at, item.bar_end_at)
                or (item.kind == "APPROACH") != (item.approach_band is not None)
                or (last and (item.bar_end_at <= last.bar_end_at or item.known_at < last.known_at))
            ):
                raise ValueError("invalid channel event clock or evidence")
            prior_kind = {
                "REENTRY_CLOSE": "CLOSE_OUTSIDE",
                "REENTRY_CONFIRMED": "REENTRY_CLOSE",
            }.get(item.kind)
            previous = history.get((item.channel_id, item.prior_bar_id))
            if (item.prior_bar_id is not None and previous is None) or (
                prior_kind and (previous is None or previous.kind != prior_kind)
            ):
                raise ValueError("channel event misses its prior observation")
            history[item.channel_id, item.bar_id] = latest[item.channel_id] = item
        if (thrust := self.triangle_thrust) is not None:
            rail = channels.get(thrust.rail_id)
            if (
                rail is None
                or rail.role != "BREAKOUT"
                or rail.axis != "LINEAR"
                or rail.coordinate_id != thrust.coordinate_id
                or thrust.known_at < rail.known_at
                or not any(
                    target.clause == "G10"
                    and target.method == "triangle_wave4_thrust"
                    and (
                        target.parent_node_id,
                        target.group,
                        target.direction,
                        target.price,
                        target.anchor,
                        target.known_at,
                        target.expires_after_bar,
                    )
                    == (
                        thrust.parent_node_id,
                        thrust.reference_group,
                        thrust.direction,
                        thrust.reference_price,
                        thrust.anchor,
                        thrust.known_at,
                        thrust.expires_after_bar,
                    )
                    for target in self.targets
                )
            ):
                raise ValueError("triangle thrust is not bound to its reference and rail")
        return self
