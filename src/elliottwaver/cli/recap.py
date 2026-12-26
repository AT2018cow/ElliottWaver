"""Read-only market context outside the operational intraday window."""

from datetime import date, datetime

from elliottwaver.brief import BriefRun
from elliottwaver.data.calendar import intraday_delay, load_calendar, session_date_at
from elliottwaver.data.periods import (
    bar_available,
    coherent_bar_prices,
    intraday_windows,
    target_session,
)
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import Instrument
from elliottwaver.visualization.brief_text import market_time_text
from elliottwaver.visualization.decision_text import intraday_update
from elliottwaver.visualization.wave_text import leg_lines


def due_slots(
    instrument: Instrument, cutoff: datetime, delay: int
) -> tuple[date, list[tuple[datetime, datetime]]]:
    day = session_date_at(instrument, cutoff)
    calendar = load_calendar(instrument, day, day)
    session = target_session(calendar, instrument, cutoff, "15m", day, delay)
    if any(session <= d <= day for d in calendar.unverified_sessions):
        raise DataError("复盘交易时段待核")
    return session, [
        (start, end)
        for start, end in intraday_windows(calendar.session(session), 15)
        if end + intraday_delay(instrument, delay) <= cutoff
    ]


def recap_lines(run: BriefRun, cutoff: datetime, delay: int, daily: date | None) -> tuple[str, ...]:
    b, source = run.brief, run.prepared
    day, slots = due_slots(source.instrument, cutoff, delay)
    if (
        source.instrument.scoped_us_calendar is not None
        or b.mode != "LIVE"
        or b.timeframe != "15m"
        or b.market_asof != day
        or b.last_bar_end_at != slots[-1][1]
        or b.as_of != cutoff
    ):
        raise DataError(f"复盘行情未核至应见末栏 {market_time_text(slots[-1][1], b)}")
    lines = [
        f"只读复盘 · {day} · {b.feed} · 不发行、不触发预案",
        *intraday_update(b, recap=True),
    ]
    if run.background_prepared and run.background_prepared.bars:
        lines.append(
            "60 分钟末栏 · " + market_time_text(run.background_prepared.bars[-1].end_at, b)
        )
    if daily is None or day > daily:
        lines.append(f"{day} 正式日线待核 · 分时仅供观察")
        pairs = [
            (a, r)
            for a, r in zip(source.bars, source.raw_bars, strict=True)
            if a.session_date == day
        ]
        if len(pairs) == len(slots) and all(
            a.session_date == r.session_date
            and (a.start_at, a.end_at) == (r.start_at, r.end_at) == window
            and a.is_final
            and r.is_final
            and a.range_source == r.range_source == "OHLC"
            and max(a.usable_at, r.usable_at) <= cutoff
            and bar_available(a, r, True) <= (b.evidence_as_of or cutoff)
            and coherent_bar_prices(a, r, b.adjustment)
            for (a, r), window in zip(pairs, slots, strict=True)
        ):
            bars = [a for a, _ in pairs]
            lines.append(
                f"分时临时汇总 · {len(bars)} 栏 · 开 {bars[0].open:g} 高 {max(a.high for a in bars):g} 低 {min(a.low for a in bars):g} 末 {bars[-1].close:g}"
            )
        else:
            lines.append("分时覆盖待核，未汇总")
    return (*lines, *leg_lines(getattr(run, "recap_legs", None), b, True))
