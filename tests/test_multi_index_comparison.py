from datetime import UTC, date, datetime, timedelta

from elliottwaver.cli.watchlists import Group, Selection
from elliottwaver.multi_compare import panel
from elliottwaver.schemas.multi_index import Close, Event, IndexRow, PeriodResult


def test_comparison_alignment_and_ties():
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(21)]
    now = datetime(2025, 1, 22, tzinfo=UTC)
    rows = []
    for symbol, value in [("a", 102), ("b", 99), ("c", 101), ("d", 101)]:
        bars = [
            Close(day=d, end=now, known=now, value=value if d == days[-1] else 100, fingerprint="x")
            for d in days
        ]
        p = PeriodResult(
            timeframe="1d",
            state="PUBLISHED",
            adjustment="none",
            scope="regular",
            as_of=now,
            evidence=now,
            quality="CHECKED",
            session=days[-1],
            closes=bars,
        )
        rows.append(
            IndexRow(symbol=symbol, name=symbol, market="US", origins=[symbol], periods={"1d": p})
        )
    rows[0].periods["1d"].events = [Event(day=days[-3], kind="UP", known=now, visible_day=days[-1])]
    rows[1].periods["1d"].events = [
        Event(day=days[-2], kind="UP", known=now - timedelta(days=1), visible_day=days[-2])
    ]
    selection = Selection(
        identity="default",
        title="x",
        inputs=[],
        origins={},
        errors={},
        groups={
            "1": Group(members=["a", "b", "d"], style="A"),
            "2": Group(members=["c", "d"], style="B"),
        },
    )
    r = panel("US", rows, days, selection)
    assert r["events"]["UP"] == {"a": 1, "b": 0}
    lines = " ".join(r["lines"])
    assert "2. c" in lines and "2. d" in lines and "4. b" in lines
    assert "等权 +0.500%" in lines and "剔除共有项 d" in lines
    assert "收益有正负分化" in lines
    rows[0].periods["1d"].closes.pop(-11)
    r = panel("US", rows[::-1], days, selection)
    assert "a" in r["returns"]["5"] and "a" not in r["returns"]["20"]


def test_wave_scope_does_not_count_breached_or_incomplete_proof():
    from elliottwaver.schemas.multi_index import WaveReading

    day = date(2026, 5, 7)
    selection = Selection(
        identity="default", title="x", inputs=[], origins={}, errors={}, groups={}
    )
    w = WaveReading(
        scenario="a",
        key="a",
        rank=1,
        weight=0.01,
        pattern="IMPULSE",
        direction="UP",
        stage="COMPLETE",
        bias="DOWN",
        title="上涨推动浪",
        proof="已证",
        points=[],
        targets=[],
        degree="UNKNOWN",
        differences="",
    )
    rows = []
    for symbol in ("a", "b", "c", "d"):
        p = PeriodResult(
            timeframe="1d",
            state="PUBLISHED",
            adjustment="none",
            scope="regular",
            quality="CHECKED",
            session=day,
            waves=[w],
            applicability="仅观察 · 未见该条件越界",
            search="NOT_TRUNCATED",
        )
        rows.append(
            IndexRow(symbol=symbol, name=symbol, market="CN", origins=[symbol], periods={"1d": p})
        )
    rows[2].periods["1d"].breach = day
    rows[3].periods["1d"].search = "TRUNCATED"
    report = panel("CN", rows, [day], selection)
    assert report["excluded"]["当前下一段"] == ["c", "d"]
    text = " ".join(report["lines"])
    assert "偏下 2" in text and "a、b · 上涨推动浪" in text
    assert "级别未作同一认定" in text and "搜索受限" in text
