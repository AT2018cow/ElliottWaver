"""Bar-ordered evidence shared by every interpretation of one frozen price path."""

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from math import ceil, isfinite

from elliottwaver.schemas.market import Bar
from elliottwaver.schemas.wave import LevelCondition


@dataclass(frozen=True, slots=True)
class Touch:
    index: int
    after_gap: bool
    observable: datetime


class _Extrema:
    """Range maximum and first crossing. Negated prices also give minimum queries."""

    def __init__(self, values: Sequence):
        self.size = 1 << (len(values) - 1).bit_length()
        self.tree = [None] * (2 * self.size)
        self.tree[self.size : self.size + len(values)] = values
        for node in range(self.size - 1, 0, -1):
            left, right = self.tree[2 * node : 2 * node + 2]
            self.tree[node] = right if left is None else left if right is None else max(left, right)

    def blocks(self, start: int, stop: int):
        left, right = start + self.size, stop + self.size
        pending = []
        while left < right:
            if left % 2:
                yield left
                left += 1
            if right % 2:
                right -= 1
                pending.append(right)
            left //= 2
            right //= 2
        yield from reversed(pending)

    def maximum(self, start: int, stop: int):
        return max(
            (self.tree[i] for i in self.blocks(start, stop) if self.tree[i] is not None),
            default=None,
        )

    def first(self, start: int, stop: int, threshold: float, inclusive: bool) -> int | None:
        def matches(node):
            x = self.tree[node]
            return x is not None and (x >= threshold if inclusive else x > threshold)

        for node in self.blocks(start, stop):
            if matches(node):
                while node < self.size:
                    node *= 2
                    if not matches(node):
                        node += 1
                return node - self.size
        return None


@dataclass(frozen=True, slots=True)
class Reach:
    samples: int
    typical_atr: float | None
    distance_atr: float | None
    percent: float

    @property
    def tier(self) -> int:
        if self.typical_atr is None or self.distance_atr is None:
            return 2
        return int(self.distance_atr > self.typical_atr)


class WavePath:
    """The input validator supplies separate close, range and missing-slot masks.

    A missing slot between i-1 and i affects a search starting at i-1. It does
    not taint a later search anchored at i. Slots are never filled with a price.
    """

    def __init__(
        self,
        bars: Sequence[Bar],
        available: Sequence[datetime],
        close_ok: Sequence[bool],
        range_ok: Sequence[bool],
        gap_before: set[int],
        atr: Sequence[float],
    ):
        n = len(bars)
        if not n or not all(len(v) == n for v in (available, close_ok, range_ok, atr)):
            raise ValueError("path components must align")
        if any(r and not c for c, r in zip(close_ok, range_ok, strict=True)):
            raise ValueError("range requires a verified close")
        self.bars = bars
        self.atr = atr
        self.n = n
        self._available = _Extrema(
            [a if ok else None for a, ok in zip(available, close_ok, strict=True)]
        )
        self._trees = {}
        self._gaps = {}
        self._bands = {}
        self._valid = [i for i, ok in enumerate(range_ok) if ok]
        for side in ("HIGH", "LOW", "CLOSE"):
            mask = close_ok if side == "CLOSE" else range_ok
            self._gaps[side] = sorted(gap_before | {i for i, ok in enumerate(mask) if not ok})
            for sign in (-1, 1):
                self._trees[side, sign] = _Extrema(
                    [
                        sign * getattr(b, side.lower()) if mask[i] else None
                        for i, b in enumerate(bars)
                    ]
                )

    def gap(self, start: int, end: int, side: str = "HIGH") -> bool:
        """True if the interval (start, end] contains an unverified slot."""
        missing = self._gaps[side]
        return bisect_right(missing, start) != bisect_right(missing, end)

    def age(self, index: int) -> int:
        return len(self._valid) - bisect_right(self._valid, index)

    def first(self, anchor: int, level: LevelCondition, *, end: int | None = None) -> Touch | None:
        sign = 1 if level.op.startswith(">") else -1
        stop = self.n if end is None else end + 1
        if not 0 <= anchor < stop <= self.n:
            raise ValueError("invalid wave interval")
        i = self._trees[level.side, sign].first(
            anchor + 1, stop, sign * level.price, "=" in level.op
        )
        if i is None:
            return None
        return Touch(i, self.gap(anchor, i, level.side), self._available.maximum(anchor, i + 1))

    def _band(self, horizon: int, side: str, sign: int) -> tuple[int, float | None]:
        tree = self._trees[side, sign]
        samples = []
        # Register exactly the last 60 matured origins before excluding bad windows.
        for start in range(max(0, self.n - horizon - 60), self.n - horizon):
            end = start + horizon
            atr = self.atr[start]
            if not isfinite(atr) or atr <= 0 or self.gap(start, end) or not self._has_range(start):
                continue
            extreme = tree.maximum(start + 1, end + 1)
            samples.append(max(0.0, extreme - sign * self.bars[start].close) / atr)
        n = len(samples)
        return n, float(sorted(samples)[ceil(0.75 * n) - 1]) if n >= 20 else None

    def _has_range(self, index: int) -> bool:
        i = bisect_left(self._valid, index)
        return i < len(self._valid) and self._valid[i] == index

    def reach(self, horizon: int, level: LevelCondition) -> Reach:
        if horizon <= 0:
            raise ValueError("positive horizon required")
        sign = 1 if level.op.startswith(">") else -1
        key = horizon, level.side, sign
        if key not in self._bands:
            self._bands[key] = self._band(*key)
        samples, typical = self._bands[key]
        atr = self.atr[-1]
        close = self.bars[-1].close
        delta = level.price - close
        distance = (
            float(abs(delta) / atr)
            if isfinite(atr) and atr > 0 and self._has_range(self.n - 1)
            else None
        )
        return Reach(samples, typical, distance, 100 * delta / close)
