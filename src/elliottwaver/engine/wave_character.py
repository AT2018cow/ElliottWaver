"""Non-binding leg observations with explicit windows and data quality."""

from bisect import bisect_left, bisect_right
from collections.abc import Mapping
from datetime import datetime, time
from functools import cached_property
from math import isfinite
from statistics import median
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import continuous_session_open, load_calendar, week_key
from elliottwaver.data.periods import bar_available
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.engine.degree import DEGREE_RANK
from elliottwaver.engine.indicators import Indicators, calculate
from elliottwaver.errors import DataError
from elliottwaver.schemas.classical_guidance import (
    LEG_CHARACTER_LABELS,
    NATIVE_VOLUME_WINDOWS,
    UNKNOWN_VOLUME_UNITS,
    GuidelineAnchor,
    GuidelineCharacterComparison,
    GuidelineCharacterWindow,
    GuidelineLegCharacter,
    GuidelineLegVolume,
    GuidelineMomentumDivergence,
    character_window_start,
)
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import WaveScenario

WAVE_CHARACTER_ID = "wave-character-v2"


class WaveCharacterTape:
    def __init__(self, bundle: MarketDataBundle, indicators: Indicators | None = None) -> None:
        self.bundle = bundle
        self._indicators = indicators

    @cached_property
    def indicators(self) -> Indicators:
        return self._indicators if self._indicators is not None else calculate(self.bundle.bars)

    @cached_property
    def gaps(self) -> tuple[datetime, ...]:
        bundle = self.bundle
        gaps = proof_gap_times(bundle)
        if bundle.timeframe == "1w":

            def week(day):
                return week_key(day, bundle.instrument.week_start)

            seen = {week(bar.session_date) for bar in bundle.bars}
            first, last = bundle.bars[0].session_date, bundle.bars[-1].session_date
            zone = ZoneInfo(bundle.instrument.timezone)
            gaps = tuple(
                sorted(
                    {
                        *gaps,
                        *(
                            continuous_session_open(bundle.instrument, day)
                            if bundle.instrument.continuous_calendar
                            else datetime.combine(day, time.min, zone)
                            for day in bundle.sessions
                            if first <= day <= last and week(day) not in seen
                        ),
                    }
                )
            )
        return gaps

    @cached_property
    def active_minutes(self) -> tuple[int | None, ...]:
        bundle = self.bundle
        bars = bundle.bars
        if bundle.timeframe.endswith("m"):
            return tuple(int((bar.end_at - bar.start_at).total_seconds() // 60) for bar in bars)
        if bundle.provenance.calendar_version == "synthetic-fixture-v1":
            full = 240 if bundle.instrument.market == "CN" else 390
            if bundle.timeframe == "1d":
                return (full,) * len(bars)
            return (None,) * len(bars)
        try:
            calendar = load_calendar(bundle.instrument, bars[0].session_date, bars[-1].session_date)
        except DataError:
            return (None,) * len(bars)
        per_day = {}
        for session in calendar.sessions:
            per_day[session.date] = int(
                sum((end - start).total_seconds() for start, end in session.trading_segments) // 60
            )
        if bundle.timeframe == "1d":
            return tuple(per_day.get(bar.session_date) for bar in bars)
        result = []
        zone = ZoneInfo(bundle.instrument.timezone)
        for bar in bars:
            first = bar.start_at.astimezone(zone).date()
            left = bisect_left(bundle.sessions, first)
            right = bisect_right(bundle.sessions, bar.session_date)
            minutes = tuple(per_day.get(day) for day in bundle.sessions[left:right])
            result.append(sum(minutes) if minutes and all(m is not None for m in minutes) else None)
        return tuple(result)

    def continuous(self, start: int, end: int) -> bool:
        bars = self.bundle.bars
        pos = bisect_right(self.gaps, bars[start].start_at)
        return pos == len(self.gaps) or self.gaps[pos] >= bars[end].end_at

    def _window(self, label, start, known, *, live, volume, direction=1):
        bundle = self.bundle
        rows = bundle.bars[start : start + 3]
        raw = bundle.raw_bars[start : start + 3]
        if (
            len(rows) != 3
            or len(raw) != 3
            or any(
                not p.is_final or not r.is_final or (p.start_at, p.end_at) != (r.start_at, r.end_at)
                for p, r in zip(rows, raw, strict=True)
            )
        ):
            return "NONCOMPARABLE", None
        provenance = bundle.provenance
        if volume and (
            not provenance.volume_comparable
            or provenance.volume_unit.strip().lower() in UNKNOWN_VOLUME_UNITS
        ):
            return "NONCOMPARABLE", None
        span_minutes = None
        if volume or bundle.timeframe.endswith("m"):
            minute_rows = self.active_minutes[start : start + 3]
            if not all(m is not None and m > 0 for m in minute_rows):
                return "NONCOMPARABLE", None
            span_minutes = sum(minute_rows)
        if volume and any(r.volume is None or r.volume <= 0 for r in raw):
            return "NO_VOLUME", None
        value = (
            median(r.volume for r in raw)
            if volume
            else direction * 100 * (rows[-1].close / rows[0].close - 1) / 2
        )
        return "OBSERVED", GuidelineCharacterWindow(
            label=label,
            bar_ids=tuple(r.bar_id for r in raw),
            bar_indices=(start, start + 1, start + 2),
            end_at=raw[-1].end_at,
            known_at=max(
                known, *(bar_available(p, r, live) for p, r in zip(rows, raw, strict=True))
            ),
            trading_minutes=span_minutes,
            value=value,
        )

    def profile(self, pattern: str, anchors: Mapping[str, GuidelineAnchor | None], *, live, volume):
        legs = []
        labels = LEG_CHARACTER_LABELS[pattern]
        for left_label, label in zip(labels, labels[1:], strict=False):
            left, right = anchors.get(left_label), anchors.get(label)
            if (
                left is None
                or right is None
                or not (
                    left.bar_index < right.bar_index
                    and self.continuous(left.bar_index, right.bar_index)
                )
            ):
                continue
            at = right.bar_index
            # Do not interpret a partial warmup or a gap-interrupted EMA as momentum evidence.
            dif = None
            if at >= 25 and self.continuous(0, at):
                candidate = float(self.indicators.dif[at]) / self.bundle.bars[at].close * 100
                if isfinite(candidate):
                    dif = candidate
            known = max(left.known_at, right.known_at)
            native = None
            if volume:
                provenance = self.bundle.provenance
                status, sample = (
                    self._window(
                        label,
                        character_window_start(left.bar_index, at, "CENTRE"),
                        known,
                        live=live,
                        volume=True,
                    )
                    if at - left.bar_index >= 3
                    else ("SHORT_WINDOW", None)
                )
                native = GuidelineLegVolume(
                    feed=provenance.feed,
                    unit=provenance.volume_unit.strip() or "unknown",
                    status=status,
                    sample=sample,
                    known_at=sample.known_at if sample else known,
                )
            legs.append(
                GuidelineLegCharacter(
                    label=label,
                    pattern=pattern,
                    left=left,
                    right=right,
                    bars=at - left.bar_index,
                    return_pct=100 * (right.price / left.price - 1),
                    dif_pct=dif,
                    momentum_bar_id=right.bar_id if dif is not None else None,
                    native_volume=native,
                    known_at=known,
                )
            )
        return tuple(legs)

    def comparisons(
        self,
        scenario: WaveScenario,
        anchors: Mapping[str, GuidelineAnchor | None],
        *,
        direction: int,
        live: bool,
        volume: bool,
        speed: bool,
    ) -> tuple[GuidelineCharacterComparison, ...]:
        if scenario.pattern_type not in {"IMPULSE", "DIAGONAL"}:
            return ()
        bundle = self.bundle
        degree = (
            "UNKNOWN"
            if scenario.degree == "UNKNOWN"
            else "PRIMARY_OR_HIGHER"
            if DEGREE_RANK[scenario.degree] >= DEGREE_RANK["PRIMARY"]
            else "BELOW_PRIMARY"
        )
        pairs = []
        if volume:
            pairs.extend(
                ("G13", name, labels, placements)
                for name, (labels, placements) in NATIVE_VOLUME_WINDOWS.items()
            )
        if speed and scenario.pattern_type == "IMPULSE":
            pairs.append(("G15", "CENTRE_3_VS_START_1", ("0", "1", "2", "3"), ("START", "CENTRE")))
        output = []
        for clause, method, labels, placements in pairs:
            refs = tuple(anchors.get(label) for label in labels)
            if any(r is None for r in refs):
                continue
            a, b, c, d = refs
            known = max(r.known_at for r in refs)
            is_volume = clause == "G13"
            common = dict(
                clause=clause,
                method=method,
                feed=bundle.provenance.feed,
                degree_band=degree,
                unit=(bundle.provenance.volume_unit.strip() or "unknown")
                if is_volume
                else "PCT_PER_BAR",
            )
            status = "OBSERVED"
            if min(b.bar_index - a.bar_index, d.bar_index - c.bar_index) < 3:
                status = "SHORT_WINDOW"
            elif not self.continuous(a.bar_index, d.bar_index):
                status = "GAP"
            windows = []
            if status == "OBSERVED":
                for (left, right, label), where in zip(
                    ((a, b, labels[1]), (c, d, labels[3])), placements, strict=True
                ):
                    i, j = left.bar_index, right.bar_index
                    start = character_window_start(i, j, where)
                    status, sample = self._window(
                        label, start, known, live=live, volume=is_volume, direction=direction
                    )
                    if sample is None:
                        break
                    windows.append(sample)
            if status == "OBSERVED":
                reference, compared = windows
                if reference.trading_minutes != compared.trading_minutes:
                    status = "NONCOMPARABLE"
                else:
                    output.append(
                        GuidelineCharacterComparison(
                            **common,
                            status=status,
                            reference=reference,
                            compared=compared,
                            known_at=max(reference.known_at, compared.known_at),
                            difference=None if is_volume else compared.value - reference.value,
                            ratio=compared.value / reference.value if is_volume else None,
                        )
                    )
            if status != "OBSERVED":
                output.append(GuidelineCharacterComparison(**common, status=status, known_at=known))
        return tuple(output)


def wave_character(
    scenario: WaveScenario,
    anchors: Mapping[str, GuidelineAnchor | None],
    tape: WaveCharacterTape,
    *,
    live: bool,
    personality: bool,
    volume: bool,
    speed: bool,
):
    pattern = scenario.pattern_type
    if pattern not in LEG_CHARACTER_LABELS:
        return (), (), None
    direction = 1 if scenario.pattern_direction == "UP" else -1
    legs = tape.profile(pattern, anchors, live=live, volume=volume) if personality else ()
    comparisons = tape.comparisons(
        scenario, anchors, direction=direction, live=live, volume=volume, speed=speed
    )
    divergence = None
    if pattern == "IMPULSE":
        by_label = {leg.label: leg for leg in legs}
        three, five = by_label.get("3"), by_label.get("5")
        if three and five and three.dif_pct is not None and five.dif_pct is not None:
            divergence = GuidelineMomentumDivergence(
                reference=three,
                compared=five,
                direction=scenario.pattern_direction,
                price_progress=direction * (five.right.price - three.right.price) > 0,
                momentum_weakened=direction * (five.dif_pct - three.dif_pct) < 0,
                known_at=max(three.known_at, five.known_at),
            )
    return legs, comparisons, divergence
