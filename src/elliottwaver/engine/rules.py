"""Hard constraints over both pivot endpoints and every intervening wick."""

from bisect import bisect_left
from collections.abc import Callable, Sequence
from datetime import datetime
from fractions import Fraction
from functools import cached_property
from itertools import pairwise
from math import isclose

from elliottwaver.compound_grammar import COMPOUND_PROOF as COMPOUND_PROOF
from elliottwaver.engine.search_facts import PrefixExtents
from elliottwaver.schemas.market import WICK_UNVERIFIED, Bar
from elliottwaver.schemas.wave import DiagonalRole, PivotPoint, RuleResult

SHORT_FIFTH_PROOF = "TRUNCATED_FIFTH_SUBDIVISION"
MOTIVE_LENGTH_ID = "motive-pct-boundary-v1"
TRIANGLE_PREFIX_RULE_ID = "triangle-prefix-boundaries-v1"
TRIANGLE_EXPANSION_RULE_ID = "triangle-expansion-evidence-v1"
TRIANGLE_TYPICAL_EXPANSION = (Fraction(21, 20), Fraction(5, 4))
SHORT_C_PROOF = "ZIGZAG_SHORT_C_SUBDIVISION"
RUNNING_FLAT_PROOF = "RUNNING_FLAT_SUBDIVISION"
_GAPPED_RANGE_REASON = "浪段内缺少应有行情栏，无法核定完整区间高低价"
_WICK_RULES = {
    "W2_OR_B_ORIGIN": (2, False),
    "ZIGZAG_B_ORIGIN": (2, False),
    "W4_NO_FULL_RETRACE": (4, False),
    "W4_NO_OVERLAP": (4, False),
    "W5_LENGTH_CAP": (5, True),
    "TRUNCATION_RANGE": (5, True),
    "TRIANGLE_C_INSIDE": (3, True),
    "TRIANGLE_D_INSIDE": (4, False),
    "TRIANGLE_E_INSIDE": (5, True),
}


class RejectedPath(ValueError):
    """Fast rejection of a candidate that will never need a report."""

    def __init__(self, fact: dict, annotate: Callable[[dict], dict] | None = None):
        super().__init__(fact["rule_id"])
        self._fact = fact
        self._annotate = annotate

    @cached_property
    def rule(self) -> RuleResult:
        return RuleResult(**(self._annotate(self._fact) if self._annotate else self._fact))


class RootRuleRecords:
    """Share only plain, immutable rows with no price or source evidence."""

    def __init__(self) -> None:
        self._static: dict[tuple[str, str, str], RuleResult] = {}

    def record(self, fact: dict) -> RuleResult:
        if len(fact) == 5 and fact["observed"] is None and fact["boundary"] is None:
            key = fact["rule_id"], fact["status"], fact["reason"]
            known = self._static.get(key)
            if known is not None:
                return known
            result = RuleResult(**fact)
            if len(self._static) < 256:
                self._static[key] = result
            return result
        return RuleResult(**fact)


def _wave_return(start: float, end: float, direction: int) -> float:
    return direction * (end - start) / start


def wave5_length_cap(
    prices: Sequence[float], direction: int, *, exact_percentages: bool = False
) -> float | None:
    """Return the price at which wave 5 has the same percentage length as wave 3."""
    p0, p1, p2, p3, p4 = prices[:5]
    first = _wave_return(p0, p1, direction)
    third = _wave_return(p2, p3, direction)
    if isclose(third, first, rel_tol=1e-12):
        if not exact_percentages:
            return None
        # The float comparison only detects when to consult the original quote
        # ratios. A real difference between ratios is not a permissible tie.
        a, b, c, d = (Fraction(str(p)) for p in (p0, p1, p2, p3))
        if direction * (d - c) * a >= direction * (b - a) * c:
            return None
        return float(Fraction(str(p4)) * d / c)
    if third >= first:
        return None
    # The observed quote and the calculated cap must round only once to
    # binary float, so an exact decimal touch does not turn into a breach.
    return float(Fraction(str(p4)) * Fraction(str(p3)) / Fraction(str(p2)))


def _price_epsilon(prices: Sequence[float]) -> float:
    return max(1e-10, max(abs(price) for price in prices) * 1e-10)


def _ordered_alternating(points: Sequence[PivotPoint]) -> bool:
    return all(a.index < b.index and a.kind != b.kind for a, b in pairwise(points))


def _valid_direction(q: Sequence[float], position: int, epsilon: float) -> bool:
    if position % 2:
        return q[position] > q[position - 1] + epsilon
    return q[position] < q[position - 1] - epsilon


class ClassicalPathFacts:
    """Share pure facts only within one physical path and terminal mode."""

    def __init__(
        self,
        points: Sequence[PivotPoint],
        bars: Sequence[Bar],
        direction: int,
        developing: bool,
        extents: PrefixExtents,
    ):
        self.points = points
        self.bars = bars
        self.direction = direction
        self.developing = developing
        self.extents = extents
        self.prices = tuple(point.price for point in points)
        self.q = tuple(price * direction for price in self.prices)
        self.eps = _price_epsilon(self.prices)
        self.ordered = _ordered_alternating(points)
        self.directions = tuple(
            _valid_direction(self.q, j, self.eps) for j in range(1, len(points))
        )
        self._extrema: dict[int, tuple[float, float]] = {}

    def matches(
        self,
        points: Sequence[PivotPoint],
        bars: Sequence[Bar],
        direction: int,
        developing: bool,
        extents: PrefixExtents | None,
    ) -> bool:
        return (
            self.points is points
            and self.bars is bars
            and self.direction == direction
            and self.developing == developing
            and (extents is None or self.extents is extents)
        )

    @cached_property
    def flat_b_retracement(self) -> Fraction:
        return _flat_b_retracement(self.points)

    @cached_property
    def rail_end(self) -> int:
        return len(self.bars) - 1 if self.developing else self.points[-1].index

    @cached_property
    def rail_widths(self) -> tuple[float, float]:
        return _rail_widths(self.points, self.q, self.rail_end)

    @cached_property
    def fifth_length_cap(self) -> float | None:
        return wave5_length_cap(self.prices, self.direction, exact_percentages=True)

    def segment_end(self, position: int) -> int:
        if self.developing and position == len(self.points) - 1:
            return len(self.bars) - 1
        return self.points[position].index

    def first_unverified(self) -> int | None:
        if not self.points:
            return None
        return self.extents.first_unverified(self.points[0].index, self.rail_end)

    def extremes(self, position: int) -> tuple[float, float]:
        if bounds := self._extrema.get(position):
            return bounds
        start = self.points[position - 1].index + 1
        end = self.segment_end(position)
        extent = self.extents.range(start, end)
        if extent is not None:
            bounds = (
                (extent.low, extent.high) if self.direction == 1 else (-extent.high, -extent.low)
            )
        else:
            bounds = _scan_signed_range(self.bars, self.direction, start, end, self.q[position])
        self._extrema[position] = bounds
        return bounds


def _scan_signed_range(
    bars: Sequence[Bar], direction: int, start: int, end: int, fallback: float
) -> tuple[float, float]:
    values = [direction * value for bar in bars[start : end + 1] for value in (bar.low, bar.high)]
    return (min(values), max(values)) if values else (fallback, fallback)


def compound_outline_is_geometric(
    points: Sequence[PivotPoint], direction: int, *, facts: ClassicalPathFacts | None = None
) -> bool:
    """Test every hard outer predicate of a *classical* compound outline.

    Any excursion beyond a component's orthodox endpoints is still a proof
    request, not an outer veto. Use only for counting already-deferred outlines.
    """
    if facts is not None:
        return facts.ordered and all(facts.directions)
    q = tuple(direction * point.price for point in points)
    eps = _price_epsilon(q)
    return _ordered_alternating(points) and all(
        _valid_direction(q, j, eps) for j in range(1, len(points))
    )


def classify_variant(
    pattern: str,
    points: Sequence[PivotPoint],
    bars: Sequence[Bar],
    direction: int,
    tick: float,
    *,
    classical: bool = False,
    facts: ClassicalPathFacts | None = None,
) -> str | None:
    """Classify the endpoint-level subtype that is decidable without a parent."""
    if len(points) < 4:
        return None
    q = facts.q if facts is not None else [direction * point.price for point in points]
    if pattern == "FLAT" and len(q) >= 4:
        eps = facts.eps if facts is not None else _price_epsilon(q)
        a = abs(q[1] - q[0])
        if a <= eps:
            return None
        if classical:
            retrace = facts.flat_b_retracement if facts is not None else _flat_b_retracement(points)
            if retrace > Fraction(105, 100) and q[3] > q[1]:
                return "EXPANDED_FLAT"
            if _running_flat(retrace, q):
                return "RUNNING_FLAT"
            if Fraction(9, 10) <= retrace <= Fraction(105, 100) and _flat_c_near_a(points):
                return "REGULAR_FLAT"
            return None
        crossed_origin = q[2] < q[0] - eps
        if q[3] > q[1] + eps:
            return "EXPANDED_FLAT" if crossed_origin else "REGULAR_FLAT"
        if crossed_origin and q[3] < q[1] - eps:
            overshoot = q[0] - q[2]
            if overshoot >= max(tick, 0.10 * a) - eps:
                return "RUNNING_FLAT"
    if pattern == "TRIANGLE" and len(q) >= 6:
        if classical:
            return _triangle_geometry(points, q, points[-1].index, tick, facts=facts)
        eps = _price_epsilon(q)
        if q[3] < q[1] - eps and abs(q[4] - q[2]) <= tick + eps:
            return "BARRIER_TRIANGLE"
    if pattern == "DIAGONAL" and len(q) >= 6:
        if classical:
            return _diagonal_geometry(points, q, points[-1].index, facts=facts)
        first = abs(q[1] - q[0])
        third = abs(q[3] - q[2])
        fifth = abs(q[5] - q[4])
        if third < first and fifth < third:
            return "CONTRACTING_DIAGONAL"
        if third > first and fifth > third:
            return "EXPANDING_DIAGONAL"
    return None


def _flat_b_retracement(points: Sequence[PivotPoint]) -> Fraction:
    start, end_a, end_b = (Fraction(str(point.price)) for point in points[:3])
    return abs(end_b - end_a) / abs(end_a - start) if end_a != start else Fraction()


def _flat_c_near_a(points: Sequence[PivotPoint]) -> bool:
    start, a, c = (Fraction(str(points[i].price)) for i in (0, 1, 3))
    return 4 * abs(c - a) <= abs(a - start)


def _running_flat(b_retracement: Fraction, signed_prices: Sequence[float]) -> bool:
    return b_retracement > 1 and signed_prices[3] <= signed_prices[1]


def triangle_expansion_ratio(prices: Sequence[float], position: int) -> Fraction:
    first, before, end = (Fraction(str(p)) for p in prices[position - 2 : position + 1])
    base = abs(before - first)
    return abs(end - before) / base if base else Fraction()


def _rail_widths(
    points: Sequence[PivotPoint], q: Sequence[float], end_index: int
) -> tuple[float, float]:
    """Width between the 1–3 and 2–4 endpoint lines at the same bar indices."""
    x1, x2, x3, x4 = (point.index for point in points[1:5])
    upper = (q[3] - q[1]) / (x3 - x1)
    lower = (q[4] - q[2]) / (x4 - x2)
    width_at_second = q[1] + upper * (x2 - x1) - q[2]
    return width_at_second, width_at_second + (upper - lower) * (end_index - x2)


def _diagonal_geometry(
    points: Sequence[PivotPoint],
    q: Sequence[float],
    end: int,
    *,
    facts: ClassicalPathFacts | None = None,
) -> str | None:
    if not (facts is not None and facts.ordered) and not all(
        left.index < right.index for left, right in pairwise(points)
    ):
        return None
    initial, final = facts.rail_widths if facts is not None else _rail_widths(points, q, end)
    eps = facts.eps if facts is not None else _price_epsilon(q)
    if min(initial, final) <= eps:
        return None
    if final < initial - eps:
        return "CONTRACTING_DIAGONAL"
    if final > initial + eps:
        return "EXPANDING_DIAGONAL"
    return None


def _triangle_geometry(
    points: Sequence[PivotPoint],
    q: Sequence[float],
    end: int,
    tick: float,
    *,
    facts: ClassicalPathFacts | None = None,
) -> str | None:
    if len(q) < 5 or (
        not (facts is not None and facts.ordered)
        and not all(left.index < right.index for left, right in pairwise(points))
    ):
        return None
    initial, final = facts.rail_widths if facts is not None else _rail_widths(points, q, end)
    eps = facts.eps if facts is not None else _price_epsilon(q)
    if min(initial, final) <= eps:
        return None
    if final < initial - eps:
        if q[3] < q[1] and abs(q[4] - q[2]) <= tick + eps:
            return "BARRIER_TRIANGLE"
        if q[3] <= q[1] and q[4] >= q[2]:
            return "CONTRACTING_TRIANGLE"
    if final > initial + eps and q[3] > q[1] and q[4] < q[2]:
        return "EXPANDING_TRIANGLE"
    return None


def _wick_respects_floor(
    observed: float, boundary: float, eps: float, *, allow_touch: bool = False
) -> bool:
    return observed >= boundary if allow_touch else observed > boundary + eps


def _third_progress(q: Sequence[float], eps: float, developing: bool) -> bool | None:
    boundary = q[1] + eps
    if developing and len(q) == 4 and q[3] <= boundary:
        return None
    return q[3] > boundary


def _triangle_shape_status(geometry: str | None, count: int, developing: bool) -> bool | None:
    return None if count < 5 or (developing and count == 5) else geometry is not None


def classical_root_gate_rejects(pattern: str, facts: ClassicalPathFacts, tick_size: float) -> bool:
    """Reject only hard violations of a single classical root interpretation.

    This path only counts rejections. The full evaluator supplies all admitted
    records, represents unavailable wicks, and annotates rejected evidence when
    a caller needs it. Gate predicates are shared with that evaluator.
    """
    q, eps, developing = facts.q, facts.eps, facts.developing
    if (
        facts.direction not in (-1, 1)
        or pattern not in {"IMPULSE", "DIAGONAL", "ZIGZAG_ABC", "TRIANGLE"}
        or facts.first_unverified() is not None
    ):
        return False
    if not facts.ordered or not all(facts.directions):
        return True
    if pattern == "TRIANGLE":
        if len(q) < 5 or (developing and len(q) == 5):
            return False
        geometry = _triangle_geometry(facts.points, q, facts.rail_end, tick_size, facts=facts)
        return _triangle_shape_status(geometry, len(q), developing) is False
    if len(q) >= 3:
        low, _ = facts.extremes(2)
        if not _wick_respects_floor(low, q[0], eps, allow_touch=pattern == "ZIGZAG_ABC"):
            return True
    if pattern == "ZIGZAG_ABC":
        return False
    if len(q) >= 4 and _third_progress(q, eps, developing) is False:
        return True
    if len(q) >= 5:
        low, _ = facts.extremes(4)
        return not _wick_respects_floor(low, q[2] if pattern == "DIAGONAL" else q[1], eps)
    return False


def check_pattern(
    pattern: str,
    points: Sequence[PivotPoint],
    bars: Sequence[Bar],
    direction: int,
    *,
    developing: bool,
    variant: str | None = None,
    tick_size: float = 0.01,
    classical: bool = False,
    evidence_bars: Sequence[Bar] | None = None,
    diagonal_role: DiagonalRole | None = None,
    has_parent_slot: bool = False,
    reject_fast: bool = False,
    compact_rejections: bool = False,
    price_extents: PrefixExtents | None = None,
    canonical_bar_id: Callable[[Bar], str] | None = None,
    path_facts: ClassicalPathFacts | None = None,
    root_records: RootRuleRecords | None = None,
    gaps: tuple[datetime, ...] = (),
) -> tuple[RuleResult, ...]:
    if pattern not in {
        "IMPULSE",
        "ZIGZAG_ABC",
        "TRIANGLE",
        "FLAT",
        "DIAGONAL",
        "WXY",
        "WXYXZ",
    } or direction not in {-1, 1}:
        raise ValueError("unsupported rule profile")
    if path_facts is not None:
        if not classical or not path_facts.matches(
            points, bars, direction, developing, price_extents
        ):
            raise ValueError("path facts do not match the current rule input")
        price_extents = path_facts.extents
        prices, q, eps = path_facts.prices, path_facts.q, path_facts.eps
    else:
        prices = [point.price for point in points]
        q = [direction * price for price in prices]
        eps = _price_epsilon(q)
    results: list[dict] = []
    # Classical envelopes cannot fail. Root checks stop at the first hard
    # violation; interval checks report every hard violation but don't need
    # passing or pending envelope records for an already rejected path.
    defer_envelopes = classical and (reject_fast or compact_rejections)
    if classical:
        if price_extents is None:
            price_extents = PrefixExtents(bars, evidence_bars=evidence_bars)
        bar_index = None
        if points:
            bar_index = (
                path_facts.first_unverified()
                if path_facts is not None
                else price_extents.first_unverified(
                    points[0].index, len(bars) - 1 if developing else points[-1].index
                )
            )
        if bar_index is not None:
            source = evidence_bars if evidence_bars is not None else bars
            return (
                RuleResult(
                    rule_id=WICK_UNVERIFIED,
                    status="PENDING",
                    reason="来源未提供真实区间高低价，不核定影线边界",
                    evidence_bar_ids=(source[bar_index].bar_id,),
                ),
            )

    def missing_range(segment: int) -> bool:
        if not classical or not gaps:
            return False
        start = bars[points[segment - 1].index].end_at
        end = bars[segment_end(segment)].end_at
        # The first omitted bar can start exactly at the preceding close.
        i = bisect_left(gaps, start)
        return i < len(gaps) and gaps[i] < end

    def rule(
        name: str,
        valid: bool | None,
        reason: str,
        observed=None,
        boundary=None,
        *,
        endpoint_indices: tuple[int, ...] = (),
    ):
        if valid is True and (spec := _WICK_RULES.get(name)) and missing_range(spec[0]):
            valid, reason, observed = None, f"{reason}（{_GAPPED_RANGE_REASON}）", None
        fact = dict(
            rule_id=name,
            status="PENDING" if valid is None else "PASS" if valid else "FAIL",
            reason=reason,
            observed=observed,
            boundary=boundary,
        )
        if endpoint_indices:
            selected = tuple(points[i] for i in endpoint_indices)
            times = tuple(p.confirmed_at for p in selected)
            if all(at is not None for at in times):
                source = evidence_bars if evidence_bars is not None else bars
                identify = canonical_bar_id or (lambda bar: bar.bar_id)
                fact.update(
                    evidence_bar_ids=tuple(identify(source[p.index]) for p in selected),
                    known_at=max(at for at in times if at is not None),
                )
        if reject_fast and valid is not None and not valid:
            raise RejectedPath(fact, with_wick_evidence if name in _WICK_RULES else None)
        results.append(fact)

    def with_wick_evidence(record):
        if not classical or (spec := _WICK_RULES.get(record["rule_id"])) is None:
            return record
        segment, signed_high = spec
        if record["status"] == "PENDING" and missing_range(segment):
            return record
        extent = segment_ranges.get(segment)
        if extent is None:
            extent = price_extents.range(points[segment - 1].index + 1, segment_end(segment))
        if extent is None:
            return record
        index = extent.high_index if signed_high == (direction > 0) else extent.low_index
        source = evidence_bars if evidence_bars is not None else bars
        known_at = max(
            extent.available_at,
            *(p.confirmed_at or price_extents.ready_at(p.index) for p in points[: segment + 1]),
        )
        return dict(
            record,
            evidence_bar_ids=(
                canonical_bar_id(source[index]) if canonical_bar_id else source[index].bar_id,
            ),
            known_at=known_at,
        )

    def materialize() -> tuple[RuleResult, ...]:
        if compact_rejections:
            failures = tuple(
                RuleResult(**with_wick_evidence(record))
                for record in results
                if record["status"] == "FAIL"
            )
            if failures:
                return failures
        if defer_envelopes:
            hard_rules = results[1:]
            del results[1:]
            for j in range(1, len(points)):
                rule(f"DIRECTION_{j}", True, "浪段方向与模板一致")
                envelope(j)
            results.extend(hard_rules)
        if root_records is not None:
            return tuple(root_records.record(with_wick_evidence(record)) for record in results)
        return tuple(RuleResult(**with_wick_evidence(record)) for record in results)

    def segment_end(segment: int) -> int:
        return len(bars) - 1 if developing and segment == len(points) - 1 else points[segment].index

    signed_extrema: dict[int, tuple[float, float]] = {}
    segment_ranges = {}

    def extremes(segment: int) -> tuple[float, float]:
        # The departure bar has unknown intrabar order; do not claim its other wick is later.
        if (known := signed_extrema.get(segment)) is not None:
            return known
        if price_extents is not None:
            extent = price_extents.range(points[segment - 1].index + 1, segment_end(segment))
            if extent is not None:
                segment_ranges[segment] = extent
                bounds = (
                    (extent.low, extent.high) if direction == 1 else (-extent.high, -extent.low)
                )
                signed_extrema[segment] = bounds
                return bounds
        bounds = _scan_signed_range(
            bars, direction, points[segment - 1].index + 1, segment_end(segment), q[segment]
        )
        signed_extrema[segment] = bounds
        return bounds

    extent_bounds = path_facts.extremes if path_facts is not None else extremes

    def envelope(j: int) -> None:
        low, high = extent_bounds(j)
        extrema_valid = (
            high <= q[j] + eps and low >= q[j - 1] - eps
            if j % 2
            else low >= q[j] - eps and high <= q[j - 1] + eps
        )
        name = f"SEGMENT_EXTREMA_{j}"
        if classical and not extrema_valid:
            start, end = points[j - 1].index + 1, segment_end(j)
            envelope_low, envelope_high = sorted(prices[j - 1 : j + 1])
            extent = price_extents.range(start, end)
            if extent is None:
                raise ValueError("orthodox evidence requires a nonempty available interval")
            lo, hi = extent.low, extent.high
            below, above = envelope_low - lo, hi - envelope_high
            source = bars if evidence_bars is None else evidence_bars
            quotes = tuple(
                dict(
                    side=side,
                    bar_index=i,
                    bar_id=canonical_bar_id(source[i]) if canonical_bar_id else source[i].bar_id,
                    price=price,
                )
                for side, i, price, breach in (
                    ("LOW", extent.low_index, lo, below),
                    ("HIGH", extent.high_index, hi, above),
                )
                if breach > eps
            )
            results.append(
                dict(
                    rule_id=name,
                    status="PENDING",
                    reason="区间超过正统端点包络，待完整的子浪结构解释",
                    observed=lo if below > above else hi,
                    boundary=envelope_low if below > above else envelope_high,
                    evidence_bar_ids=tuple(dict.fromkeys(quote["bar_id"] for quote in quotes)),
                    excursion_quotes=quotes,
                    known_at=max(
                        extent.available_at,
                        points[j - 1].confirmed_at or price_extents.ready_at(start - 1),
                        points[j].confirmed_at or price_extents.ready_at(points[j].index),
                    ),
                )
            )
        elif missing_range(j):
            rule(name, None, _GAPPED_RANGE_REASON)
        else:
            rule(name, extrema_valid, "合并未隐藏更极端的内部影线")

    ordered = path_facts.ordered if path_facts is not None else _ordered_alternating(points)
    rule("ORDER", ordered, "端点时间递增且高低交替")
    if not ordered:
        return materialize()
    for j in range(1, len(points)):
        valid = (
            path_facts.directions[j - 1] if path_facts is not None else _valid_direction(q, j, eps)
        )
        if not defer_envelopes or not valid:
            rule(f"DIRECTION_{j}", valid, "浪段方向与模板一致")
        if not defer_envelopes:
            envelope(j)
    if classical and pattern in {"WXY", "WXYXZ"}:
        rule(COMPOUND_PROOF, None, "复合调整须有整组相容的作用与连接段证明")
        return materialize()
    if len(points) >= 3 and pattern == "WXY" and variant != "DOUBLE_THREE":
        low, _ = extent_bounds(2)
        rule("X_ORIGIN", low > q[0] + eps, "双锯齿X不可触及W起点", low, q[0])
    elif len(points) >= 3 and classical and pattern == "ZIGZAG_ABC":
        low, _ = extent_bounds(2)
        rule(
            "ZIGZAG_B_ORIGIN",
            _wick_respects_floor(low, q[0], eps, allow_touch=True),
            "锯齿B可触及但不得越过A起点",
            low,
            q[0],
        )
    elif len(points) >= 3 and pattern not in {"FLAT", "TRIANGLE", "WXY"}:
        low, _ = extent_bounds(2)
        rule(
            "W2_OR_B_ORIGIN",
            _wick_respects_floor(low, q[0], eps),
            "浪2或锯齿B不可触及起点",
            low,
            q[0],
        )
    if pattern == "ZIGZAG_ABC":
        if len(points) == 4:
            short_c = classical and not developing and q[3] <= q[1]
            rule(
                "C_PROGRESS",
                None if short_c or (developing and q[3] <= q[1] + eps) else q[3] > q[1] + eps,
                "C通常越过A，证实短C需要完整5-3-5" if classical else "完整非截短C须越过A终点",
                q[3],
                q[1],
            )
            if short_c:
                rule(SHORT_C_PROOF, None, "短C须证明完整的5-3-5")
        return materialize()
    if pattern == "FLAT":
        if len(points) >= 3:
            a = abs(q[1] - q[0])
            b = abs(q[1] - q[2])
            retrace = (
                (
                    path_facts.flat_b_retracement
                    if path_facts is not None
                    else _flat_b_retracement(points)
                )
                if classical
                else None
            )
            deep = retrace >= Fraction(9, 10) if retrace is not None else b >= 0.9 * a - eps
            rule(
                "B_DEEP",
                None if developing and len(points) == 3 and not deep else deep,
                "平台B至少回撤A的90%",
                b,
                0.9 * a,
            )
            if (
                len(points) == 4
                and not developing
                and retrace is not None
                and _running_flat(retrace, q)
            ):
                rule(RUNNING_FLAT_PROOF, None, "顺势平台须用已确认的3-3-5验证A、B、C三腿")
        if len(points) == 4 and not classical:
            near = q[3] >= q[1] - 0.25 * a - eps
            if variant == "RUNNING_FLAT":
                rule(
                    "C_NEAR_A",
                    True,
                    "顺势平台允许C落在A终点之前",
                    q[3],
                    q[1] - 0.25 * a,
                )
            else:
                rule(
                    "C_NEAR_A",
                    None if developing and not near else near,
                    "平台C回到A终点附近或以上",
                    q[3],
                    q[1] - 0.25 * a,
                )
        return materialize()
    if pattern == "WXY":
        if variant == "DOUBLE_THREE":
            return materialize()
        if len(points) >= 3:
            a = abs(q[1] - q[0])
            x = abs(q[1] - q[2])
            deep = x >= 0.5 * a - eps
            rule(
                "X_RETRACE",
                None if developing and len(points) == 3 and not deep else deep,
                "双锯齿X至少回撤W的50%",
                x,
                0.5 * a,
            )
        if len(points) == 4:
            beyond = q[3] > q[1] + eps
            rule(
                "Y_BEYOND_W",
                None if developing and not beyond else beyond,
                "WXY的Y超过W终点",
                q[3],
                q[1],
            )
        return materialize()
    if pattern == "TRIANGLE":
        if classical:
            end_index = len(bars) - 1 if developing else points[-1].index
            geometry = _triangle_geometry(points, q, end_index, tick_size, facts=path_facts)
            initial, final = (
                (
                    path_facts.rail_widths
                    if path_facts is not None
                    else _rail_widths(points, q, end_index)
                )
                if len(q) >= 5
                else (None, None)
            )
            rule(
                "TRIANGLE_SHAPE",
                _triangle_shape_status(geometry, len(q), developing),
                "三角形须在未交叉的轨道中收敛、阻挡或扩散",
                final,
                initial,
            )
            if (geometry == "EXPANDING_TRIANGLE" and len(q) == 6) or (
                developing and len(q) == 5 and q[3] > q[1]
            ):
                # C has already selected expansion rather than contraction.
                # In a D prefix, only the finished B and C ratios are judged.
                finished = "BCD" if len(q) == 6 else "BC"
                for j, label in enumerate(finished, 2):
                    measured = triangle_expansion_ratio(prices, j)
                    rule(
                        f"TRIANGLE_{label}_EXPANSION_RATIO",
                        1 <= measured <= Fraction(3, 2),
                        f"扩散三角形{label}与前腿的长度比例必须在[1,1.5]",
                        float(measured),
                        1.5,
                        # C's confirmation makes the expansion guard applicable
                        # to B. Do not date a B failure before this witness.
                        endpoint_indices=(0, 1, 2, 3) if j == 2 else (j - 2, j - 1, j),
                    )
                rule(
                    "TRIANGLE_C_EXPANDS",
                    q[3] > q[1],
                    "扩散三角形C须越过同向的A端点",
                    q[3],
                    q[1],
                    endpoint_indices=(1, 3),
                )
                if len(q) == 6:
                    rule(
                        "TRIANGLE_D_EXPANDS",
                        q[4] < q[2],
                        "扩散三角形D须越过同向的B端点",
                        q[4],
                        q[2],
                        endpoint_indices=(2, 4),
                    )
                    rule(
                        "TRIANGLE_E_EXPANDS",
                        None if developing else q[5] > q[3],
                        "扩散三角形E须越过同向的C端点",
                        q[5],
                        q[3],
                        endpoint_indices=() if developing else (3, 5),
                    )
            elif (geometry and len(q) == 6) or (developing and len(q) == 5 and q[3] <= q[1]):
                # During D the confirmed C can rule out an expanding reading.
                # Its surviving family still permits the one-tick barrier
                # alternative if A–C slopes inward. A developing C alone
                # cannot eliminate the expanding alternative.
                barrier_possible = geometry == "BARRIER_TRIANGLE" or (len(q) == 5 and q[3] < q[1])
                for j, label in enumerate("CDE"[: len(q) - 3], 3):
                    low, high = extent_bounds(j)
                    tolerance = tick_size + eps if j == 4 and barrier_possible else 0
                    actual, bound = (high, q[j - 2]) if j % 2 else (low, q[j - 2] - tolerance)
                    rule(
                        f"TRIANGLE_{label}_INSIDE",
                        actual <= bound if j % 2 else actual >= bound,
                        f"收敛三角形{label}不得在真实影线上越过前一个同向端点",
                        actual,
                        bound,
                    )
            terminal = q[5] if len(q) == 6 else None
            net = terminal is not None and terminal > q[0]
            rule(
                "TRIANGLE_NET_RETRACEMENT",
                None if developing else net,
                "三角形E须形成相对于起点的净回撤",
                terminal,
                q[0],
                endpoint_indices=(0, 5) if terminal is not None and not developing else (),
            )
            return materialize()
        shape = "A-C 与 B-D 须在观察区间内形成未交叉的收敛或扩散边界"
        if len(points) < 5:
            rule("TRIANGLE_SHAPE", None, shape)
        else:
            end_index = len(bars) - 1 if developing else points[-1].index
            initial, final = _rail_widths(points, q, end_index)
            contracting = q[3] < q[1] - eps and q[4] > q[2] + eps
            expanding = q[3] > q[1] + eps and q[4] < q[2] - eps
            if variant == "BARRIER_TRIANGLE":
                contracting = q[3] < q[1] - eps and abs(q[4] - q[2]) <= tick_size + eps
                expanding = False
                shape = "阻挡三角形B-D近似水平且两条边界收敛"
            valid_rails = min(initial, final) > eps and (
                (contracting and final < initial - eps) or (expanding and final > initial + eps)
            )
            # A provisional D can still move down, while A and C are already fixed.
            if len(points) == 5 and developing:
                possible = q[3] > q[1] + eps or contracting
                valid = None if possible else False
            elif valid_rails and len(points) == 6:
                if contracting:
                    valid = q[5] < q[3] - eps
                else:
                    beyond = q[5] > q[3] + eps
                    valid = None if developing and not beyond else beyond
            else:
                valid = False
            rule("TRIANGLE_SHAPE", valid, shape, final, initial)
        end = q[5] if len(points) == 6 else None
        retraces = end is not None and end > q[0] + eps
        rule(
            "TRIANGLE_NET_RETRACEMENT",
            None if developing and not retraces else retraces,
            "三角形结束时E须越过A起点，形成对前一浪的净回撤",
            end,
            q[0],
        )
        return materialize()
    diagonal = pattern == "DIAGONAL"
    diagonal_geometry = None
    if classical and diagonal:
        rule(
            "DIAGONAL_PARENT_ROLE",
            diagonal_role is not None if has_parent_slot else None,
            "引导楔形只在推动1或锯齿A，终结楔形只在推动5或合格的C腿",
        )
    if len(points) >= 4:
        rule(
            "W3_PROGRESS",
            _third_progress(q, eps, developing),
            "完成浪3须越过浪1终点",
            q[3],
            q[1],
        )
    if len(points) >= 5:
        low, _ = extent_bounds(4)
        if diagonal:
            overlap = low <= q[1] + eps
            if not classical:
                rule(
                    "W4_OVERLAP",
                    None if len(points) == 5 and developing and not overlap else overlap,
                    "楔形浪4与浪1重叠",
                    low,
                    q[1],
                )
            rule(
                "W4_NO_FULL_RETRACE",
                _wick_respects_floor(low, q[2], eps),
                "楔形浪4不可完全回撤浪3",
                low,
                q[2],
            )
        else:
            rule(
                "W4_NO_OVERLAP",
                _wick_respects_floor(low, q[1], eps),
                "普通推动浪4不进入浪1价格区",
                low,
                q[1],
            )
    if diagonal:
        shape = "楔形的1-3与2-4轨道应收敛且不得在观察区间内相交"
        if len(points) >= 6:
            end_index = len(bars) - 1 if developing else points[-1].index
            initial, final = (
                path_facts.rail_widths
                if path_facts is not None
                else _rail_widths(points, q, end_index)
            )
            if classical:
                geometry = diagonal_geometry = _diagonal_geometry(
                    points, q, end_index, facts=path_facts
                )
                rule(
                    "DIAGONAL_SHAPE",
                    geometry is not None,
                    "楔形的1-3与2-4轨道须收缩或扩散且不得交叉",
                    final,
                    initial,
                )
                if geometry:
                    expanding = geometry == "EXPANDING_DIAGONAL"
                    for current, prior in ((4, 2), (5, 3)):
                        length = abs(q[current] - q[current - 1])
                        reference = abs(q[prior] - q[prior - 1])
                        valid = length > reference + eps if expanding else length < reference - eps
                        if current == 5 and developing:
                            # As wave 5 develops it can lengthen. A violated contraction
                            # or an already established expansion is observable now.
                            valid = valid if valid == expanding else None
                        rule(
                            f"DIAGONAL_LENGTH_{current}_{prior}",
                            valid,
                            "扩散楔形的后腿必须更长" if expanding else "收缩楔形的后腿必须更短",
                            length,
                            reference,
                        )
            else:
                rule(
                    "DIAGONAL_SHAPE",
                    q[4] > q[2] + eps and eps < final < initial - eps,
                    shape,
                    final,
                    initial,
                )
        else:
            rule("DIAGONAL_SHAPE", None, shape)
    if len(points) >= 6:
        r1 = _wave_return(prices[0], prices[1], direction)
        r3 = _wave_return(prices[2], prices[3], direction)
        r5 = _wave_return(prices[4], prices[5], direction)
        price_cap = (
            path_facts.fifth_length_cap
            if path_facts is not None
            else wave5_length_cap(prices, direction, exact_percentages=classical)
        )
        cap = None if price_cap is None else direction * price_cap
        pending = developing and q[5] <= q[3] + eps
        short_endpoint = q[4] + eps < q[5] <= q[3] + eps
        diagonal_short = (
            classical
            and diagonal
            and not developing
            and short_endpoint
            and diagonal_geometry == "CONTRACTING_DIAGONAL"
            and diagonal_role != "LEADING"
        )
        truncated = (variant == "TRUNCATED_FIFTH" and short_endpoint) or diagonal_short
        rule(
            "W5_PROGRESS",
            (
                None
                if diagonal_short and diagonal_role is None
                else True
                if truncated
                else (None if pending else q[5] > q[3] + eps)
            ),
            "截短第五浪允许浪5未越过浪3终点" if truncated else "完整非截短浪5须越过浪3终点",
            q[5],
            q[3],
        )
        if classical and truncated:
            _, actual_peak = extent_bounds(5)
            rule(
                "TRUNCATION_RANGE",
                actual_peak <= q[3] + eps,
                "截短第五浪的真实影线亦不得越过浪3终点",
                direction * actual_peak,
                prices[3],
            )
            rule(
                SHORT_FIFTH_PROOF,
                None,
                "收缩终结楔形的截短第五浪须有完整锯齿"
                if diagonal_short
                else "截短第五浪须证明末段自身细分",
            )
        rule(
            "W3_NOT_SHORTEST",
            cap is None or q[5] <= cap,
            "浪3不能短于浪1和浪5，浪长按各自起点的百分比（%）计算",
            100 * r3,
            100 * min(r1, r5),
        )
        if developing and cap is not None:
            _, high = extent_bounds(5)
            rule(
                "W5_LENGTH_CAP",
                high <= cap,
                "浪3百分比短于浪1时，浪5百分比不得超过浪3",
                high,
                cap,
            )
    else:
        rule("W3_NOT_SHORTEST", None, "浪5未形成，不能按其未来长度否定当前计数")
    return materialize()
