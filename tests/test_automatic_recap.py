from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from elliottwaver.cli import recap
from elliottwaver.data.router import route_symbol
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import Bar


@pytest.mark.parametrize(
    "symbol,local,tail,count",
    [
        ("000688.SH", "2024-06-05 12:45", "2024-06-05 11:30", 8),
        ("000688.SH", "2024-06-05 15:01", "2024-06-05 15:00", 16),
        ("000688.SH", "2024-10-01 12:45", "2024-09-30 15:00", 16),
        ("SPX", "2024-11-29 10:04", "2024-11-27 16:00", 26),
        ("SPX", "2024-11-29 13:19", "2024-11-29 12:45", 13),
        ("SPX", "2024-11-29 13:20", "2024-11-29 13:00", 14),
        ("SPX", "2024-12-01 15:00", "2024-11-29 13:00", 14),
        ("SPX", "2024-03-11 09:59", "2024-03-08 16:00", 26),
    ],
)
def test_recap_tail(symbol, local, tail, count):
    inst = route_symbol(symbol)
    zone = ZoneInfo(inst.timezone)
    day, slots = recap.due_slots(inst, datetime.fromisoformat(local).replace(tzinfo=zone), 20)
    assert day == date.fromisoformat(tail[:10])
    assert len(slots) == count
    assert slots[-1][1] == datetime.fromisoformat(tail).replace(tzinfo=zone)


def test_temporary_range_requires_complete_pairs(monkeypatch):
    inst = route_symbol("000688.SH")
    cutoff = datetime(2024, 6, 5, 12, tzinfo=ZoneInfo(inst.timezone))
    day, slots = recap.due_slots(inst, cutoff, 20)
    bars = [
        Bar(
            start_at=a,
            end_at=b,
            session_date=day,
            open=10,
            high=11 + i,
            low=9 - i,
            close=10 + i,
            volume=1,
            observed_at=b,
        )
        for i, (a, b) in enumerate(slots)
    ]
    b = SimpleNamespace(
        mode="LIVE",
        timeframe="15m",
        market_asof=day,
        last_bar_end_at=slots[-1][1],
        as_of=cutoff,
        feed="fixture",
        evidence_as_of=cutoff,
        adjustment="none",
    )
    src = SimpleNamespace(bars=bars, raw_bars=list(bars), instrument=inst)
    run = SimpleNamespace(brief=b, prepared=src, background_prepared=None)
    monkeypatch.setattr(recap, "intraday_update", lambda b, **kwargs: ())
    monkeypatch.setattr(recap, "market_time_text", lambda at, b: str(at))
    assert "开 10 高 18 低 2 末 17" in recap.recap_lines(run, cutoff, 20, None)[-1]
    assert len(recap.recap_lines(run, cutoff, 20, day)) == 1
    for change in [
        {"range_source": "CLOSE_ONLY"},
        {"observed_at": cutoff + timedelta(seconds=1)},
        {"end_at": slots[1][1] - timedelta(minutes=1)},
    ]:
        src.raw_bars[1] = bars[1].model_copy(update=change)
        assert "未汇总" in recap.recap_lines(run, cutoff, 20, None)[-1]
    b.last_bar_end_at = slots[-2][1]
    with pytest.raises(DataError, match="应见末栏"):
        recap.recap_lines(run, cutoff, 20, None)
