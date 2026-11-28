"""Same-degree appearance is an observation, not a structural rule."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from math import sqrt

from elliottwaver.data.periods import bar_available
from elliottwaver.engine.wave_timing import TimingClock
from elliottwaver.schemas.classical_guidance import GuidelineAnchor
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import PivotPoint, WaveScenario

WAVE_APPEARANCE_ID = "wave-appearance-v1"
_ROLE_PAIRS = {
    **dict.fromkeys(
        ("IMPULSE", "DIAGONAL"),
        (("0", "1", "2", "3"), ("0", "1", "4", "5"), ("1", "2", "3", "4")),
    ),
    **dict.fromkeys(("ZIGZAG_ABC", "FLAT"), (("0", "A", "B", "C"),)),
    "TRIANGLE": (("0", "A", "B", "C"), ("A", "B", "C", "D"), ("B", "C", "D", "E")),
    "WXY": (("0", "W", "X", "Y"),),
    "WXYXZ": (("0", "W", "X1", "Y"), ("X1", "Y", "X2", "Z")),
}


@dataclass(frozen=True, slots=True)
class ShapePair:
    first: str
    second: str
    anchors: tuple[GuidelineAnchor, GuidelineAnchor, GuidelineAnchor, GuidelineAnchor]
    amplitudes: tuple[float, float]
    durations: tuple[int, int] | None


def measure_shape_pairs(
    pattern: str,
    anchors: Mapping[str, GuidelineAnchor | None],
    continuous: Callable[[int, int], bool],
) -> tuple[ShapePair, ...]:
    result = []
    for a, b, c, d in _ROLE_PAIRS.get(pattern, ()):
        start, end, later, last = (anchors.get(label) for label in (a, b, c, d))
        if start is None or end is None or later is None or last is None:
            continue
        x0, x1, x2, x3 = (point.bar_index for point in (start, end, later, last))
        if not x0 < x1 <= x2 < x3:
            continue
        w0, w1, w2, w3 = (Fraction(str(point.price)) for point in (start, end, later, last))
        if (w1 - w0) * (w3 - w2) <= 0:
            continue
        result.append(
            ShapePair(
                b,
                d,
                (start, end, later, last),
                (float(abs(w1 - w0)), float(abs(w3 - w2))),
                (x1 - x0, x3 - x2) if continuous(x0, x3) else None,
            )
        )
    return tuple(result)


def appearance_bonus(pairs: Sequence[ShapePair], weight: float) -> float:
    """Optional soft ranking bonus. Missing spans neither help nor harm the base score."""
    fit = []
    for pair in pairs:
        if pair.durations is None:
            continue
        price, time = pair.amplitudes, pair.durations
        fit.append(sqrt((min(price) / max(price)) * (min(time) / max(time))))
    return weight * sum(fit) / len(fit) if fit else 0.0


def apply_appearance_rank(
    candidates: Sequence[WaveScenario],
    bundle: MarketDataBundle,
    *,
    weight: float,
    as_of: datetime,
    market_at: datetime,
    live: bool,
) -> list[WaveScenario]:
    """Adjust display order only after independent quality and rule eligibility."""
    bars, raw_bars = bundle.bars, bundle.raw_bars
    clock = TimingClock(
        bundle, len(bars) - 1, as_of=as_of, market_at=market_at, live=live, gaps=None
    )
    source_ids = tuple(bar.bar_id for bar in raw_bars)
    analysis_ids = tuple(bar.bar_id for bar in bars)
    by_id = {key: i for i, key in enumerate(analysis_ids)}
    stamp = []
    for bar, raw in zip(bars, raw_bars, strict=True):
        visible = bar_available(bar, raw, live)
        stamp.append(max(visible, stamp[-1]) if stamp else visible)
    cache: dict[str, GuidelineAnchor | None] = {}

    def anchor(point: PivotPoint) -> GuidelineAnchor | None:
        if point.pivot_id not in cache:
            j = by_id.get(point.confirmed_bar_id)
            cache[point.pivot_id] = (
                GuidelineAnchor(
                    price=point.price,
                    bar_id=source_ids[point.index],
                    bar_index=point.index,
                    known_at=max(point.confirmed_at, stamp[j]),
                )
                if j is not None
                and point.state == "CONFIRMED"
                and point.confirmed_at is not None
                and stamp[j] <= as_of
                and point.confirmed_at <= as_of
                and 0 <= point.index <= j
                and point.extreme_bar_id == analysis_ids[point.index]
                else None
            )
        return cache[point.pivot_id]

    result = []
    for candidate in candidates:
        refs = {wave.label: anchor(wave.pivot) for wave in candidate.completed_waves}
        bonus = appearance_bonus(
            measure_shape_pairs(candidate.pattern_type, refs, clock.continuous), weight
        )
        score = candidate.score
        if score.appearance_rank_bonus != bonus:
            candidate = candidate.model_copy(
                update={"score": score.model_copy(update={"appearance_rank_bonus": bonus})}
            )
        result.append(candidate)
    return result
