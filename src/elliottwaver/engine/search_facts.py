"""Immutable-prefix facts and complete directional paths for classical searches."""

from bisect import bisect_left, bisect_right
from collections import OrderedDict, deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import accumulate
from typing import TypeVar

from elliottwaver.data.periods import bar_available
from elliottwaver.engine.zigzag import is_confirmed
from elliottwaver.schemas.market import Bar
from elliottwaver.schemas.wave import PivotPoint, StructureLeg, StructurePoint
from elliottwaver.util import digest

_T = TypeVar("_T")
_BarId = Callable[[Bar], str]
_BarPosition = Callable[[Sequence[Bar], str], int | None]


@dataclass(frozen=True, slots=True)
class PriceExtent:
    low: float
    high: float
    low_index: int
    high_index: int
    available_at: datetime


class PrefixExtents:
    """Compute the exact inclusive range once, with a bounded per-source cache."""

    def __init__(
        self,
        bars: Sequence[Bar],
        limit: int = 8192,
        *,
        receipt_bars: Sequence[Bar] | None = None,
        evidence_bars: Sequence[Bar] | None = None,
    ):
        # A caller can reuse a budget after editing a list fixture. Never cache a
        # mutable sequence across such requests.
        self.bars = bars
        self.receipt_bars = receipt_bars
        self.evidence_bars = evidence_bars if evidence_bars is not None else receipt_bars
        immutable = (
            isinstance(bars, tuple)
            and (receipt_bars is None or isinstance(receipt_bars, tuple))
            and (self.evidence_bars is None or isinstance(self.evidence_bars, tuple))
        )
        self.limit = limit if immutable else 0
        self.availability = (
            tuple(self._ready_at(index) for index in range(len(bars))) if immutable else None
        )
        self._cache: OrderedDict[tuple[int, int], PriceExtent] = OrderedDict()
        self._unverified = (
            tuple(i for i in range(len(bars)) if self._unverified_at(i)) if immutable else None
        )

    def _unverified_at(self, index: int) -> bool:
        return self.bars[index].range_source != "OHLC" or (
            self.evidence_bars is not None and self.evidence_bars[index].range_source != "OHLC"
        )

    def first_unverified(self, start: int, end: int) -> int | None:
        if not 0 <= start <= end < len(self.bars):
            return None
        if self._unverified is None:
            return next((i for i in range(start, end + 1) if self._unverified_at(i)), None)
        index = bisect_left(self._unverified, start)
        if index < len(self._unverified) and self._unverified[index] <= end:
            return self._unverified[index]
        return None

    def _ready_at(self, index: int) -> datetime:
        bar = self.bars[index]
        if self.receipt_bars is None:
            return (
                max(bar.usable_at, self.evidence_bars[index].usable_at)
                if self.evidence_bars is not None
                else bar.usable_at
            )
        return bar_available(bar, self.receipt_bars[index], True)

    def ready_at(self, index: int) -> datetime:
        return self.availability[index] if self.availability is not None else self._ready_at(index)

    def range(self, start: int, end: int) -> PriceExtent | None:
        if not 0 <= start <= end < len(self.bars):
            return None
        key = start, end
        if (found := self._cache.get(key)) is not None:
            self._cache.move_to_end(key)
            return found
        first = self.bars[start]
        low, high = first.low, first.high
        low_index = high_index = start
        availability = self.availability
        ready = self.ready_at(start)
        for index in range(start + 1, end + 1):
            bar = self.bars[index]
            if bar.low < low:
                low, low_index = bar.low, index
            if bar.high > high:
                high, high_index = bar.high, index
            ready = max(
                ready, availability[index] if availability is not None else self._ready_at(index)
            )
        result = PriceExtent(low, high, low_index, high_index, ready)
        if self.limit:
            self._cache[key] = result
            if len(self._cache) > self.limit:
                self._cache.popitem(last=False)
        return result


@dataclass(frozen=True, slots=True)
class IntervalEndpointKey:
    """A cached hash of the full immutable pivot witness, not just its price or position."""

    witness: PivotPoint
    _fingerprint: int = field(init=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_fingerprint", hash(self.witness))

    def __hash__(self) -> int:
        return self._fingerprint


class PrefixWitnesses:
    """Exact witness facts shared by candidate trees over one market prefix."""

    def __init__(
        self,
        bars: Sequence[Bar],
        raw: Sequence[Bar],
        coordinate_id: str,
        as_of: datetime,
        gaps: tuple[datetime, ...],
        limit: int = 4096,
        *,
        live_evidence: bool = False,
    ):
        self.bars = bars
        self.raw = raw
        self.coordinate_id = coordinate_id
        self.as_of = as_of
        self.gaps = gaps
        self.required_prefix_at = (
            tuple(
                accumulate(
                    (bar_available(bar, row, True) for bar, row in zip(bars, raw, strict=True)), max
                )
            )
            if live_evidence
            else ()
        )
        self.limit = limit if isinstance(bars, tuple) and isinstance(raw, tuple) else 0
        self._observability: OrderedDict[int, tuple[PivotPoint, bool]] = OrderedDict()
        self._records: OrderedDict[int, tuple[PivotPoint, StructurePoint]] = OrderedDict()
        self._legs: OrderedDict[tuple, StructureLeg] = OrderedDict()
        self._endpoint_keys: OrderedDict[int, IntervalEndpointKey] = OrderedDict()

    def interval_endpoint(self, point: PivotPoint) -> IntervalEndpointKey:
        identity = id(point)
        if (known := self._endpoint_keys.get(identity)) is not None:
            self._endpoint_keys.move_to_end(identity)
            return known
        key = IntervalEndpointKey(point)
        if self.limit:
            # The key owns the point. Even after eviction, a new key with
            # equal full evidence can match an existing interval dictionary.
            self._endpoint_keys[identity] = key
            if len(self._endpoint_keys) > self.limit:
                self._endpoint_keys.popitem(last=False)
        return key

    def _remember(
        self, cache: OrderedDict[int, tuple[PivotPoint, _T]], key: int, point: PivotPoint, value: _T
    ) -> None:
        if self.limit:
            # Holding the object as well as its identity prevents reuse of its address.
            cache[key] = point, value
            if len(cache) > self.limit:
                cache.popitem(last=False)

    def observable(self, point: PivotPoint, bar_id: _BarId, position: _BarPosition) -> bool:
        key = id(point)
        if (cached := self._observability.get(key)) is not None:
            self._observability.move_to_end(key)
            return cached[1]
        result = self._check_observed(point, bar_id, position)
        self._remember(self._observability, key, point, result)
        return result

    def _check_observed(self, point: PivotPoint, bar_id: _BarId, position: _BarPosition) -> bool:
        confirmed = point.confirmed_at
        if (
            confirmed is None
            or point.confirmed_bar_id is None
            or not is_confirmed(point, self.as_of)
            or not 0 <= point.index < len(self.bars)
        ):
            return False
        bar = self.bars[point.index]
        if (
            confirmed < bar.usable_at
            or point.extreme_bar_id != bar_id(bar)
            or point.price != getattr(bar, point.kind.lower())
        ):
            return False
        index = position(self.bars, point.confirmed_bar_id)
        if index is None or index <= point.index:
            return False
        confirmation = self.bars[index]
        required_at = (
            self.required_prefix_at[index] if self.required_prefix_at else confirmation.usable_at
        )
        if required_at > confirmed:
            return False
        reversal = (
            confirmation.close <= point.price - point.threshold_at_extreme
            if point.kind == "HIGH"
            else confirmation.close >= point.price + point.threshold_at_extreme
        )
        next_gap = bisect_left(self.gaps, bar.start_at)
        return reversal and (
            next_gap == len(self.gaps) or self.gaps[next_gap] >= confirmation.end_at
        )

    def record(self, point: PivotPoint, bar_id: _BarId, position: _BarPosition) -> StructurePoint:
        key = id(point)
        if (cached := self._records.get(key)) is not None:
            self._records.move_to_end(key)
            return cached[1]
        raw = self.raw[point.index]
        confirmation = None
        if point.confirmed_bar_id is not None:
            index = position(self.bars, point.confirmed_bar_id)
            if index is not None:
                confirmation = self.raw[index]
        record = StructurePoint(
            point_id=structure_point_id(point),
            pivot=point,
            bar_id=bar_id(raw),
            price_coordinate_id=self.coordinate_id,
            extreme_observed_at=raw.observed_at,
            raw_confirmation_bar_id=bar_id(confirmation) if confirmation else None,
            confirmation_observed_at=confirmation.observed_at if confirmation else None,
            extreme_bar_end_at=raw.end_at,
            confirmation_bar_end_at=confirmation.end_at if confirmation else None,
        )
        self._remember(self._records, key, point, record)
        return record

    def leg(self, **fields) -> StructureLeg:
        """Intern identical validated legs only inside this receipt/price scope."""
        if not self.limit:
            return StructureLeg(**fields)
        key = tuple(fields.items())
        if (cached := self._legs.get(key)) is not None:
            self._legs.move_to_end(key)
            return cached
        record = StructureLeg(**fields)
        self._legs[key] = record
        if len(self._legs) > min(self.limit, 2048):
            self._legs.popitem(last=False)
        return record


def structure_point_id(point: PivotPoint) -> str:
    return digest([point.pivot_id, point.extreme_bar_id, point.kind, point.price, point.index])[:24]


def anchor_distance_bounds(
    first_predecessors: Sequence[int], on_anchor: Sequence[bool], maximum: int
) -> tuple[int, ...]:
    """Minimum edge count on a superset of the anchored pivot graph.

    The predecessors of vertex i in this relaxed graph are [first[i], i).
    The monotonically moving bridge window gives a linear shortest-path pass.
    Actual alternation, price and witness rules still apply in the root walk.
    """
    possible: deque[tuple[int, int]] = deque()
    distances: list[int] = []
    unreachable = maximum + 1
    for index, (first, root) in enumerate(zip(first_predecessors, on_anchor, strict=True)):
        while possible and possible[0][0] < first:
            possible.popleft()
        distance = 0 if root else 1 + possible[0][1] if possible else unreachable
        if distance <= maximum:
            while possible and possible[-1][1] >= distance:
                possible.pop()
            possible.append((index, distance))
        distances.append(distance)
    return tuple(distances)


def _span_ranks(times: tuple[int, ...], span_positions: Sequence[int]) -> tuple[int, ...]:
    lo = bisect_right(span_positions, times[0])
    hi = bisect_left(span_positions, times[-1])
    available = tuple(sorted(set(span_positions[lo:hi]).union(times)))
    return tuple(bisect_left(available, index) for index in times)


def directional_paths(
    left: PivotPoint,
    inner: Sequence[PivotPoint],
    right: PivotPoint,
    needed: int,
    direction: int,
    *,
    min_spans: tuple[int, ...] | None = None,
    span_positions: Sequence[int] = (),
) -> Iterator[tuple[PivotPoint, ...]]:
    """Yield every strict directional subsequence in original lexicographic order.

    Suffix reachability only prunes sequences that cannot reach the right
    boundary in the requested number of legs. Actual price/grammar adjudication
    is still done by the shared wave checker.
    """
    if needed < 1 or len(inner) < needed:
        return
    rows = (left, *inner, right)
    times = tuple(point.index for point in rows)
    if min_spans is None:
        min_spans = (1,) * (needed + 1)
        after = {1: tuple(bisect_right(times, index) for index in times)}
    else:
        if len(min_spans) != needed + 1 or min(min_spans) < 1:
            raise ValueError("each directional leg needs a positive span")
        # The optional capacity coordinate is the relaxed union of distinct
        # observable bars, not the pivots of only this scale. Boundary points
        # may be supplied separately by the parent query.
        ranks = _span_ranks(times, span_positions)
        after = {
            span: tuple(bisect_left(ranks, rank + span) for rank in ranks)
            for span in set(min_spans)
        }
    signed = tuple(direction * point.price for point in rows)
    kinds = tuple(point.kind == "HIGH" for point in rows)
    n = len(rows)
    reaches_end: list[tuple[int, ...]] = [()] * (needed + 1)
    reachable = {n - 1}
    for slot in range(needed, 0, -1):
        # For the edge from point slot to slot + 1, a change of sign turns
        # either comparison into a maximum over a suffix.
        sign = 1 if slot % 2 == 0 else -1
        suffix = [(float("-inf"), float("-inf"))] * (n + 1)
        highest = [float("-inf"), float("-inf")]
        for index in range(n - 1, 0, -1):
            if index in reachable:
                k = kinds[index]
                highest[k] = max(highest[k], sign * signed[index])
            suffix[index] = (highest[0], highest[1])
        reaches_end[slot] = tuple(
            index
            for index in range(1, n - 1)
            if sign * signed[index] < suffix[after[min_spans[slot]][index]][not kinds[index]]
        )
        if not reaches_end[slot]:
            return
        reachable = set(reaches_end[slot])

    def extend(index: int, slot: int, prefix: tuple[PivotPoint, ...]):
        allowed = after[min_spans[slot - 1]][index]
        for current in reaches_end[slot][bisect_left(reaches_end[slot], allowed) :]:
            if kinds[current] == kinds[index]:
                continue
            if slot % 2 and signed[current] <= signed[index]:
                continue
            if not slot % 2 and signed[current] >= signed[index]:
                continue
            path = (*prefix, rows[current])
            if slot == needed:
                yield path
            else:
                yield from extend(current, slot + 1, path)

    yield from extend(0, 1, ())


def has_short_directional_partition(
    left: PivotPoint,
    inner: Sequence[PivotPoint],
    right: PivotPoint,
    direction: int,
    *,
    min_spans: tuple[int, ...],
    span_positions: Sequence[int],
) -> bool:
    """Recognize an omitted directional partition without enumerating it.

    A negative search can claim all checked geometries failed only if it did
    not skip a plausible partition for lack of capacity. Keep two reachability
    states per point: any suffix, and a suffix with at least one short leg.
    """
    needed = len(min_spans) - 1
    if needed < 1 or len(inner) < needed or max(min_spans) <= 1:
        return False
    rows = (left, *inner, right)
    ranks = _span_ranks(tuple(p.index for p in rows), span_positions)
    after = tuple(bisect_right(ranks, rank) for rank in ranks)
    kinds = tuple(point.kind == "HIGH" for point in rows)
    n = len(rows)
    reachable = [False] * n
    reachable[-1] = True
    short = [False] * n
    negative = float("-inf")
    for leg in range(needed, -1, -1):
        sign = direction if leg % 2 == 0 else -direction
        signed = tuple(sign * point.price for point in rows)
        any_suffix = [(negative, negative)] * (n + 1)
        short_suffix = [(negative, negative)] * (n + 1)
        max_any = [negative, negative]
        max_short = [negative, negative]
        for index in range(n - 1, 0, -1):
            kind = kinds[index]
            if reachable[index]:
                max_any[kind] = max(max_any[kind], signed[index])
            if short[index]:
                max_short[kind] = max(max_short[kind], signed[index])
            any_suffix[index] = (max_any[0], max_any[1])
            short_suffix[index] = (max_short[0], max_short[1])
        next_reachable = [False] * n
        next_short = [False] * n
        for index in range(1, n - 1) if leg else (0,):
            start = after[index]
            opposing = not kinds[index]
            value = signed[index]
            if value >= any_suffix[start][opposing]:
                continue
            next_reachable[index] = True
            if value < short_suffix[start][opposing]:
                next_short[index] = True
                continue
            end = bisect_left(ranks, ranks[index] + min_spans[leg])
            next_short[index] = any(
                reachable[j] and kinds[j] == opposing and value < signed[j]
                for j in range(start, end)
            )
        reachable, short = next_reachable, next_short
    return short[0]
