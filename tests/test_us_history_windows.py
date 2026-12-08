from datetime import UTC, date, datetime, timedelta

import pytest

from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.router import route_symbol
from elliottwaver.evaluation import us_history_windows as windows
from elliottwaver.evaluation.us_history_windows import FrozenIntradaySide, _coverage, _price_basis
from elliottwaver.schemas.market import Bar, MarketDataBundle, Provenance


def _source(extended: bool, day: date, cutoff: datetime) -> MarketDataBundle:
    instrument = route_symbol("SPY")
    if extended:
        instrument = instrument.model_copy(update={"us_equity_calendar": "nyse-arca-23h-v1"})
    calendar = load_calendar(instrument, day, day)
    tail = calendar.session(day).close_at
    bar = Bar(
        session_date=day,
        start_at=tail - timedelta(minutes=15),
        end_at=tail,
        available_at=tail + timedelta(minutes=20),
        observed_at=tail + timedelta(minutes=20),
        open=100,
        high=102,
        low=99,
        close=101,
        volume=1,
    )
    return MarketDataBundle.model_construct(
        instrument=instrument,
        provenance=Provenance.model_construct(
            provider="alpaca",
            feed="sip",
            adjustment="provider_all",
            price_coordinate_id="fixture",
            calendar_version=calendar.version,
            nominal_session_delay_minutes=20,
        ),
        timeframe="15m",
        bars=(bar,),
        raw_bars=(bar,),
        as_of=cutoff,
        expected_bar_starts=(bar.start_at,),
    )


@pytest.mark.parametrize(("extended", "hours", "minutes"), [(False, 6, 30), (True, 23, 0)])
def test_date_windows_count_independent_wall_clock_slots(extended, hours, minutes):
    first, last = date(2027, 4, 5), date(2027, 5, 5)
    days = tuple(
        first + timedelta(days=i)
        for i in range((last - first).days + 1)
        if (first + timedelta(days=i)).weekday() < 5
    )
    cutoff = datetime(2027, 5, 6, 0, 30, tzinfo=UTC)
    source = _source(extended, last, cutoff)
    rows, size, complete = _coverage(source, days, cutoff, None, cutoff, 20)

    expected_per_day = (hours * 60 + minutes) // 15
    assert (len(days), size, complete) == (23, 23 * expected_per_day, 0)
    assert all(row["scheduled_slots"] == expected_per_day for row in rows)
    assert rows[-1]["counts"]["PRICED"] == 1
    assert rows[-1]["counts"]["OUTSIDE_ARCHIVED_INPUT"] == expected_per_day - 1


def test_early_close_holiday_and_preopen_are_different_conditions():
    early, holiday = date(2026, 12, 24), date(2026, 12, 25)
    cutoff = datetime(2026, 12, 24, 14, tzinfo=UTC)
    extended, regular = (_source(flag, early, cutoff) for flag in (True, False))
    extended_days, extended_slots, _ = _coverage(
        extended, (early, holiday), cutoff, None, cutoff, 20
    )
    regular_days, regular_slots, _ = _coverage(regular, (early, holiday), cutoff, None, cutoff, 20)
    assert (regular_slots, extended_slots) == (14, 80)  # 09:30–13:00 and 21:00–17:00 ET
    assert regular_days[0]["phase_of_day"] == "NOT_OPEN"
    assert regular_days[0]["counts"] == {"NOT_DUE": 14}
    assert extended_days[0]["phase_of_day"] == "IN_PROGRESS"
    assert extended_days[0]["counts"]["OUTSIDE_ARCHIVED_INPUT"] == 46
    assert extended_days[1]["scheduled_slots"] == 0


def test_price_basis_uses_shared_raw_ranges_and_factors_not_feed_names_only():
    cutoff = datetime(2026, 12, 8, 1, tzinfo=UTC)
    original = _source(False, date(2026, 12, 7), cutoff)
    earlier = _source(False, date(2026, 12, 4), cutoff)
    shifted = original.bars[0].model_copy(update={"close": 100.5})
    changed_basis = original.model_copy(update={"bars": (shifted,)})
    assert _price_basis(original, original) == {
        "status": "SHARED_OHLC_VERIFIED",
        "shared_range_bars": 1,
    }
    assert _price_basis(original, earlier)["status"] == "PRICE_BASIS_UNVERIFIED"
    assert _price_basis(original, changed_basis)["status"] == "PRICE_BASIS_MISMATCH"


def test_comparison_requires_due_open_session_prefix(monkeypatch):
    previous, current = date(2026, 12, 7), date(2026, 12, 8)
    cutoff = datetime(2026, 12, 8, 11, 50, tzinfo=UTC)
    now = cutoff - timedelta(minutes=20)

    def make(extended, include_current):
        seed = _source(extended, previous, cutoff)
        calendar = load_calendar(seed.instrument, previous, current)
        prices = tuple(
            seed.bars[0].model_copy(
                update={
                    "start_at": opened,
                    "end_at": closed,
                    "session_date": session.date,
                    "available_at": closed + timedelta(minutes=20),
                    "observed_at": closed + timedelta(minutes=20),
                }
            )
            for session in calendar.sessions
            if session.date == previous or include_current
            for opened, closed in intraday_windows(session, 15)
            if closed <= now
        )
        return seed.model_copy(
            update={
                "bars": prices,
                "raw_bars": prices,
                "sessions": calendar.dates,
                "expected_bar_starts": tuple(b.start_at for b in prices),
                "provenance": seed.provenance.model_copy(
                    update={"session_profile": "nyse-arca-23h-v1" if extended else "regular"}
                ),
            }
        )

    monkeypatch.setattr(windows, "prepare_bundle", lambda request, source, **kw: source)
    monkeypatch.setattr(
        windows,
        "_row",
        lambda *args: dict(
            window_start=None,
            window_end=None,
            window_prices=None,
            signal_raw_bar_id=None,
            price_bars_trimmed_by_cap=0,
            decision={"ranked": []},
            policy="test",
        ),
    )
    left = FrozenIntradaySide(make(False, False), now)
    missing = FrozenIntradaySide(make(True, False), now)
    complete = FrozenIntradaySide(make(True, True), now)
    args = {"cutoff": cutoff, "count": 2}
    result = windows.compare_intraday_windows(left, missing, Settings(), **args)
    assert result["common_complete_dates"] == 1
    assert result["pair_state"] == "NOT_COMPARABLE"
    assert "DUE_SLOT_EVIDENCE_INCOMPLETE" in result["reasons"]
    assert result["sides"][1]["coverage"][-1]["counts"]["OUTSIDE_ARCHIVED_INPUT"] == 38
    good = windows.compare_intraday_windows(left, complete, Settings(), **args)
    assert good["sides"][1]["coverage"][-1]["counts"]["NOT_DUE"] == 54
    assert good["pair_state"] == "COMPARABLE"
