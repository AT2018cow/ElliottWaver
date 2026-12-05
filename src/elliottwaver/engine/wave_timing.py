"""Timing hints on explicit bar, trading session, or calendar-day axes."""

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from math import exp, isfinite, log, ulp
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import continuous_session_open, session_date_at, week_key
from elliottwaver.data.periods import bar_available
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.schemas.classical_guidance import (
    GuidelineAnchor,
    GuidelineCalendarTime,
    GuidelineChannel,
    GuidelineDurationRatio,
    GuidelineSessionTime,
    GuidelineTime,
    GuidelineTimedLeg,
    GuidelineTriangleApex,
)
from elliottwaver.schemas.market import MarketDataBundle

WAVE_TIMING_ID = "wave-timing-v1"
_OFFSETS = (5, 8, 13, 21)
_PAIRS = {
    **dict.fromkeys(
        ("IMPULSE", "DIAGONAL"),
        (("0", "1", "2", "3"), ("0", "1", "4", "5"), ("1", "2", "3", "4")),
    ),
    **dict.fromkeys(("ZIGZAG_ABC", "FLAT"), (("0", "A", "B", "C"),)),
    "TRIANGLE": (("0", "A", "B", "C"), ("A", "B", "C", "D"), ("B", "C", "D", "E")),
    "WXY": (("0", "W", "X", "Y"),),
    "WXYXZ": (("0", "W", "X1", "Y"), ("X1", "Y", "X2", "Z")),
}


def nth_session_after(sessions: Sequence[date], anchor: date, offset: int) -> date | None:
    if offset < 1:
        raise ValueError("session offset must be positive")
    ordered = tuple(sorted(set(sessions)))
    position = bisect_left(ordered, anchor)
    if position >= len(ordered) or ordered[position] != anchor:
        return None
    return ordered[position + offset] if position + offset < len(ordered) else None


class TimingClock:
    """Only compare observations on one continuous and visible timing axis."""

    def __init__(
        self,
        bundle: MarketDataBundle,
        last: int,
        *,
        as_of: datetime,
        market_at: datetime,
        live: bool,
        gaps: tuple[datetime, ...] | None,
    ) -> None:
        self.bundle = bundle
        self.last = last
        self.as_of = as_of
        self.market_at = market_at
        self.live = live
        zone = ZoneInfo(bundle.instrument.timezone)
        self.day = max(
            bundle.bars[last].session_date,
            session_date_at(bundle.instrument, market_at),
            session_date_at(bundle.instrument, as_of),
        )
        last_day = bundle.bars[last].session_date
        # The snapshot can legitimately precede the request. If a complete
        # later session/period is already known to exist, its absent tail is
        # not a forecastable ordinal grid.
        if bundle.timeframe == "1w":
            self.current_grid = not any(
                self.week(last_day) < self.week(day) < self.week(self.day)
                for day in bundle.sessions
            )
        else:
            i = bisect_right(bundle.sessions, last_day)
            self.current_grid = i >= len(bundle.sessions) or bundle.sessions[i] >= self.day
        gaps = proof_gap_times(bundle) if gaps is None else gaps
        if bundle.timeframe == "1w":
            seen = {self.week(bar.session_date) for bar in bundle.bars[: last + 1]}
            first_week, last_week = (
                self.week(bundle.bars[0].session_date),
                self.week(bundle.bars[last].session_date),
            )
            absent = tuple(
                continuous_session_open(bundle.instrument, day)
                if bundle.instrument.continuous_calendar
                else datetime.combine(day, time.min, zone)
                for day in bundle.sessions
                if first_week <= (key := self.week(day)) <= last_week and key not in seen
            )
            gaps = tuple(sorted({*gaps, *absent}))
        self.gaps = gaps
        self._anchors: dict[tuple[int, str], tuple[date, str, datetime] | None] = {}

    def week(self, day: date) -> tuple[int, int]:
        return week_key(day, self.bundle.instrument.week_start)

    def continuous(self, first: int, last: int) -> bool:
        bars = self.bundle.bars
        gap = bisect_right(self.gaps, bars[first].start_at)
        return gap >= len(self.gaps) or self.gaps[gap] >= bars[last].end_at

    def date_anchor(self, anchor: GuidelineAnchor, kind: str) -> tuple[date, str, datetime] | None:
        bundle = self.bundle
        bar, raw = bundle.bars[anchor.bar_index], bundle.raw_bars[anchor.bar_index]
        if bundle.timeframe != "1w":
            return bar.session_date, raw.bar_id, anchor.known_at
        key = (anchor.bar_index, kind)
        if key not in self._anchors:
            self._anchors[key] = self._weekly_date(anchor, kind)
        return self._anchors[key]

    def _weekly_date(self, anchor: GuidelineAnchor, kind: str) -> tuple[date, str, datetime] | None:
        bundle = self.bundle
        bar, raw = bundle.bars[anchor.bar_index], bundle.raw_bars[anchor.bar_index]
        key = self.week(bar.session_date)
        expected = tuple(day for day in bundle.sessions if self.week(day) == key)
        rows = tuple(
            (daily, original)
            for daily, original in zip(bundle.daily_context, bundle.raw_daily_context, strict=True)
            if self.week(daily.session_date) == key
        )
        if (
            not rows
            or tuple(item.session_date for item, _ in rows) != expected
            or any(
                not a.is_final
                or not b.is_final
                or a.range_source != "OHLC"
                or b.range_source != "OHLC"
                or bar_available(a, b, False) > self.market_at
                or bar_available(a, b, self.live) > self.as_of
                for a, b in rows
            )
        ):
            return None
        for index, weekly in enumerate((bar, raw)):
            series = tuple(pair[index] for pair in rows)
            if (
                weekly.start_at != series[0].start_at
                or weekly.end_at != series[-1].end_at
                or (weekly.open, weekly.high, weekly.low, weekly.close)
                != (
                    series[0].open,
                    max(item.high for item in series),
                    min(item.low for item in series),
                    series[-1].close,
                )
            ):
                return None
        field = kind.lower()
        matching = tuple(
            (a, b)
            for a, b in rows
            if getattr(a, field) == anchor.price and getattr(b, field) == getattr(raw, field)
        )
        if len(matching) != 1:
            return None
        a, b = matching[0]
        known = max(anchor.known_at, *(bar_available(x, y, self.live) for x, y in rows))
        return a.session_date, b.bar_id, known

    def windows(self, anchor: GuidelineAnchor, kind: str):
        bar_windows, sessions, dates = [], [], []
        day = self.date_anchor(anchor, kind)
        continuous = self.current_grid and self.continuous(anchor.bar_index, self.last)
        for offset in _OFFSETS:
            remaining = anchor.bar_index + offset - self.last
            if continuous and remaining > 0:
                bar_windows.append(
                    GuidelineTime(
                        anchor_bar_id=anchor.bar_id,
                        anchor_bar_index=anchor.bar_index,
                        elapsed_bars=offset,
                        remaining_bars=remaining,
                        known_at=anchor.known_at,
                    )
                )
            if day is None:
                continue
            origin, bar_id, known_at = day
            next_session = nth_session_after(self.bundle.sessions, origin, offset)
            if next_session is not None and next_session > self.day:
                sessions.append(
                    GuidelineSessionTime(
                        anchor_bar_id=anchor.bar_id,
                        anchor_source_bar_id=bar_id,
                        anchor_session=origin,
                        target_session=next_session,
                        elapsed_sessions=offset,
                        known_at=known_at,
                        calendar_version=self.bundle.provenance.calendar_version,
                    )
                )
            target_day = origin + timedelta(days=offset)
            if target_day > self.day:
                dates.append(
                    GuidelineCalendarTime(
                        anchor_bar_id=anchor.bar_id,
                        anchor_source_bar_id=bar_id,
                        anchor_day=origin,
                        target_day=target_day,
                        elapsed_days=offset,
                        known_at=known_at,
                    )
                )
        return tuple(bar_windows), tuple(sessions), tuple(dates)

    def ratios(
        self,
        pattern: str,
        anchors: dict[str, GuidelineAnchor | None],
        kinds: dict[str, str],
    ) -> tuple[GuidelineDurationRatio, ...]:
        comparisons = []
        sessions = self.bundle.sessions
        for pair in _PAIRS.get(pattern, ()):
            if not all(anchors.get(label) for label in pair):
                continue
            a, b, c, d = (anchors[label] for label in pair)
            if not (a.bar_index < b.bar_index <= c.bar_index < d.bar_index):
                continue
            if a.price == b.price or c.price == d.price:
                continue
            legs = (
                (pair[:2], a, b),
                (pair[2:], c, d),
            )
            if self.continuous(a.bar_index, d.bar_index):
                timed = tuple(
                    GuidelineTimedLeg(
                        labels=labels,
                        left=p,
                        right=q,
                        count=q.bar_index - p.bar_index,
                        price_span=abs(q.price - p.price),
                    )
                    for labels, p, q in legs
                )
                comparisons.append(
                    GuidelineDurationRatio(
                        axis="TRADING_BARS",
                        reference=timed[0],
                        compared=timed[1],
                        ratio=timed[1].count / timed[0].count,
                        known_at=max(p.known_at for p in (a, b, c, d)),
                    )
                )
            dates = tuple(self.date_anchor(anchors[label], kinds[label]) for label in pair)
            if any(item is None for item in dates):
                continue
            for axis in ("TRADING_SESSIONS", "CALENDAR_DAYS"):
                timed = []
                for (labels, p, q), left, right in zip(legs, dates[::2], dates[1::2], strict=True):
                    start, end = left[0], right[0]
                    i, j = bisect_left(sessions, start), bisect_left(sessions, end)
                    if axis == "TRADING_SESSIONS" and not (
                        i < j < len(sessions) and sessions[i] == start and sessions[j] == end
                    ):
                        break
                    count = j - i if axis == "TRADING_SESSIONS" else (end - start).days
                    if count <= 0:
                        break
                    timed.append(
                        GuidelineTimedLeg(
                            labels=labels,
                            left=p,
                            right=q,
                            count=count,
                            price_span=abs(q.price - p.price),
                            sessions=(start, end),
                            session_bar_ids=(left[1], right[1]),
                        )
                    )
                if len(timed) == 2:
                    comparisons.append(
                        GuidelineDurationRatio(
                            axis=axis,
                            reference=timed[0],
                            compared=timed[1],
                            ratio=timed[1].count / timed[0].count,
                            known_at=max(item[2] for item in dates),
                            calendar_version=self.bundle.provenance.calendar_version
                            if axis == "TRADING_SESSIONS"
                            else None,
                        )
                    )
        return tuple(comparisons)


def triangle_apex(
    ac: GuidelineChannel, bd: GuidelineChannel, last: int, direction: int
) -> GuidelineTriangleApex | None:
    """Intersect A–C and B–D in the declared price axis on an ordinal bar grid."""
    if (
        ac.axis != bd.axis
        or ac.coordinate_id != bd.coordinate_id
        or not (
            ac.left.bar_index < bd.left.bar_index < ac.right.bar_index < bd.right.bar_index <= last
        )
    ):
        return None
    transform = log if ac.axis == "LOG" else lambda value: Fraction(str(value))
    a, b, c, d = (transform(item.price) for item in (ac.left, bd.left, ac.right, bd.right))
    # Only the contracting/barrier orientation. Do not call expanding rails an apex.
    if direction * (c - a) > 0 or direction * (d - b) < 0:
        return None
    slope_ac = (c - a) / (ac.right.bar_index - ac.left.bar_index)
    slope_bd = (d - b) / (bd.right.bar_index - bd.left.bar_index)
    at_ac = c + slope_ac * (last - ac.right.bar_index)
    at_bd = d + slope_bd * (last - bd.right.bar_index)
    difference = slope_ac - slope_bd
    gap = at_ac - at_bd
    if direction * difference >= 0 or direction * gap <= 0:
        return None
    if ac.axis == "LOG" and abs(gap) <= 8 * max(ulp(at_ac), ulp(at_bd)):
        return None
    try:
        offset = -gap / difference
        index = float(last + offset)
        price = at_ac + offset * slope_ac
        price = exp(price) if ac.axis == "LOG" else float(price)
    except OverflowError:
        return None
    if not (isfinite(index) and index > last and isfinite(price) and price > 0):
        return None
    return GuidelineTriangleApex(
        price_axis=ac.axis,
        rail_ids=(ac.channel_id, bd.channel_id),
        coordinate_id=ac.coordinate_id,
        bar_index=index,
        observed_through_bar=last,
        price=price,
        known_at=max(ac.known_at, bd.known_at),
    )
