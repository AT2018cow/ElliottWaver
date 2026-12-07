"""Price gaps with exact exchange phase, raw witness and evidence clocks."""

from datetime import datetime, timedelta
from math import isclose

from elliottwaver.data.calendar import load_calendar, session_date_at
from elliottwaver.data.periods import (
    available_pairs,
    bar_available,
    covers_daily_session,
    intraday_windows,
)
from elliottwaver.data.us_market_evidence import select_official_close
from elliottwaver.errors import DataError
from elliottwaver.schemas.index_context import SessionGap
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.timeframes import minutes


def describe_session_gaps(
    bundle: MarketDataBundle,
    daily: MarketDataBundle | None,
    market_at: datetime,
    observed_by: datetime | None,
    *,
    buffer_minutes: int,
) -> tuple[SessionGap, ...]:
    duration = minutes(bundle.timeframe)
    if not bundle.instrument.us_equity_calendar or duration is None:
        return ()
    day = session_date_at(bundle.instrument, market_at)
    try:
        calendar = load_calendar(bundle.instrument, day, day)
        current = calendar.session(day)
    except DataError:
        return ()
    previous = next((s for s in reversed(calendar.sessions) if s.date < day), None)
    pairs = available_pairs(bundle.bars, bundle.raw_bars, market_at, observed_by=observed_by)
    by_slot = {(raw.start_at, raw.end_at): (bar, raw) for bar, raw in pairs}
    empty = {
        (row.start_at, row.end_at): row
        for row in bundle.no_trade_intervals
        if row.available_at <= market_at and row.usable_at <= (observed_by or market_at)
    }
    baseline = None
    p = bundle.provenance
    if (
        daily is not None
        and previous is not None
        and (
            daily.timeframe == "1d"
            and daily.instrument.instrument_id == bundle.instrument.instrument_id
            and daily.instrument.us_equity_calendar == bundle.instrument.us_equity_calendar
            and daily.provenance.feed == p.feed
            and daily.provenance.adjustment == p.adjustment
            and daily.provenance.provider_adjustment_generation == p.provider_adjustment_generation
        )
    ):
        baseline = next(
            (
                (bar, raw)
                for bar, raw in reversed(
                    available_pairs(
                        daily.bars,
                        daily.raw_bars,
                        market_at,
                        through=previous.date,
                        observed_by=observed_by,
                    )
                )
                if covers_daily_session(
                    bar, raw, daily, previous.date, previous.open_at, previous.close_at
                )
                and bar.range_source == raw.range_source == "OHLC"
            ),
            None,
        )
    official = None
    if previous:
        rows = {row.evidence_id: row for row in bundle.us_official_closes}
        if daily is not None and baseline:
            for row in daily.us_official_closes:
                prior = rows.get(row.evidence_id)
                if prior is None or row.observed_at < prior.observed_at:
                    rows[row.evidence_id] = row
        core_end = next((p.close_at for p in previous.phases if p.phase == "REGULAR"), None)
        _, official = select_official_close(
            (row for row in rows.values() if row.core_close_at == core_end),
            previous.date,
            market_at,
            observed_by=observed_by or market_at,
        )
    delay = timedelta(minutes=buffer_minutes)
    results = []
    for phase_name, kind in (
        ("OVERNIGHT", "NIGHT_FROM_FULL_CLOSE"),
        ("OVERNIGHT", "NIGHT_FROM_OFFICIAL_CLOSE"),
        ("REGULAR", "REGULAR_FROM_OFFICIAL_CLOSE"),
    ):
        phase = next((p for p in current.phases if p.phase == phase_name), None)
        if phase is None:
            continue
        common = {"kind": kind, "session": day, "phase_opens_at": phase.open_at}
        opening = None
        prefix_at = phase.open_at
        due = False
        for slot in intraday_windows(current, duration):
            if not phase.open_at <= slot[0] < phase.close_at:
                continue
            if slot[1] + delay > market_at:
                break
            due = True
            if opening := by_slot.get(slot):
                break
            proof = empty.get(slot)
            if proof is None:
                break
            prefix_at = max(prefix_at, proof.usable_at)
        if opening is None:
            results.append(SessionGap(status="MISSING_OPEN" if due else "NOT_DUE", **common))
            continue
        if baseline is None or (kind.endswith("OFFICIAL_CLOSE") and official is None):
            results.append(SessionGap(status="MISSING_BASELINE", **common))
            continue
        bar, raw = opening
        close, raw_close = baseline
        if bar.range_source != "OHLC" or raw.range_source != "OHLC":
            results.append(SessionGap(status="PRICE_BASIS_UNVERIFIED", **common))
            continue
        value = close.close
        base_id = raw_close.bar_id
        base_known = bar_available(close, raw_close, observed_by is not None)
        if kind.endswith("OFFICIAL_CLOSE"):
            ratio = close.close / raw_close.close
            if (p.adjustment == "provider_all" and not p.provider_adjustment_generation) or not all(
                isclose(getattr(close, col), ratio * getattr(raw_close, col), rel_tol=1e-7)
                for col in ("open", "high", "low", "close")
            ):
                results.append(SessionGap(status="PRICE_BASIS_UNVERIFIED", **common))
                continue
            value = official.price * ratio
            base_id, base_known = official.evidence_id, max(base_known, official.observed_at)
        results.append(
            SessionGap(
                status="AVAILABLE",
                **common,
                first_priced_at=raw.start_at,
                opening_bar_id=raw.bar_id,
                base_evidence_id=base_id,
                known_at=max(
                    prefix_at, base_known, bar_available(bar, raw, observed_by is not None)
                ),
                comparable_open=bar.open,
                comparable_close=value,
                gap_pct=100 * (bar.open / value - 1),
            )
        )
    return tuple(results)
