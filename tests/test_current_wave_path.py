from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from elliottwaver.engine.wave_path import WavePath
from elliottwaver.schemas.market import Bar
from elliottwaver.schemas.wave import LevelCondition

NOW = datetime(2025, 1, 1, tzinfo=UTC)


def bar(day, close=100):
    time = NOW + timedelta(days=day)
    return Bar(
        start_at=time,
        end_at=time + timedelta(hours=1),
        observed_at=time + timedelta(hours=1),
        session_date=time.date(),
        open=close,
        high=close + 2,
        low=close - 2,
        close=close,
        volume=None,
    )


def level(side="HIGH", op=">=", price=102):
    return LevelCondition(
        kind="STAGE_EXIT",
        side=side,
        op=op,
        price=price,
        active_from=NOW,
        coordinate_id="a",
        reason="boundary",
    )


def path(bars, gaps=None, invalid=None, atr=None, received=None):
    n = len(bars)
    return WavePath(
        bars,
        received or [b.end_at for b in bars],
        [True] * n,
        [i not in (invalid or set()) for i in range(n)],
        gaps or set(),
        atr or [1] * n,
    )


@given(
    st.lists(
        st.tuples(st.integers(90, 110), st.booleans(), st.integers(1, 6)), min_size=2, max_size=28
    ),
    st.integers(89, 111),
)
@settings(max_examples=45)
def test_indexed_crossing_matches_linear_scan_for_both_sides(rows, price):
    bars = [bar(i, p) for i, (p, _, _) in enumerate(rows)]
    invalid = {i for i, (_, bad, _) in enumerate(rows) if bad}
    receipts = [b.end_at + timedelta(days=rows[i][2]) for i, b in enumerate(bars)]
    tape = path(bars, invalid=invalid, received=receipts)
    for op in ("<", "<=", ">", ">="):
        for field in ("HIGH", "LOW", "CLOSE"):
            c = level(field, op, price)
            for anchor in range(len(rows)):
                first = tape.first(anchor, c)
                for i in range(anchor + 1, len(rows)):
                    if field != "CLOSE" and i in invalid:
                        continue
                    val = getattr(bars[i], field.lower())
                    if {"<": val < price, "<=": val <= price, ">": val > price, ">=": val >= price}[
                        op
                    ]:
                        assert first is not None and first.index == i
                        assert first.observable == max(receipts[anchor : i + 1])
                        assert first.after_gap == (
                            field != "CLOSE" and any(k in invalid for k in range(anchor + 1, i + 1))
                        )
                        break
                else:
                    assert first is None


def test_indexed_path_separates_missing_slot_and_incomplete_wick():
    tape = path([bar(0), bar(1), bar(2, 105), bar(3, 110)], gaps={2}, invalid={1})
    assert tape.first(0, level("CLOSE", ">=", 100)).index == 1
    assert not tape.first(0, level("CLOSE", ">=", 100)).after_gap
    assert tape.first(0, level()).after_gap
    assert tape.first(1, level()).after_gap
    assert not tape.first(2, level()).after_gap
    assert tape.age(0) == 2
    assert tape.first(0, level(price=112), end=2) is None
    with pytest.raises(ValueError):
        tape.first(-1, level())


def test_empirical_reach_matured_window_limit_quantile_and_mirror():
    rows = [bar(i) for i in range(80)]
    tape = path(rows)
    for side, op, sign in [("HIGH", ">=", 1), ("LOW", "<=", -1)]:
        near = tape.reach(20, level(side, op, 100 + 2 * sign))
        assert (near.samples, near.typical_atr, near.tier, near.percent) == (60, 2, 0, 2 * sign)
        assert tape.reach(20, level(side, op, 100 + 3 * sign)).tier == 1
    assert path(rows[:24]).reach(5, level()).tier == 2
    assert path(rows[:25]).reach(5, level()).tier == 0
    assert path(rows, atr=[1] * 79 + [float("nan")]).reach(5, level()).tier == 2
    assert path(rows, invalid={77}).reach(5, level()).samples == 57
    assert path(rows, gaps={77}).reach(5, level()).samples == 57
    assert path(rows, invalid={79}).reach(20, level()).tier == 2
    # For H=1, 15 large moves are strictly above the nearest-rank 75th percentile.
    for count, expected in ((15, 2), (16, 12)):
        series = [bar(i) for i in range(61)]
        for i in range(1, 2 * count, 2):
            series[i] = bar(i, 110)
        assert path(series).reach(1, level()).typical_atr == expected


def test_age_alone_does_not_expire_a_path_and_breaks_before_confirmation_count():
    from types import SimpleNamespace as NS

    from elliottwaver.wave_review import assess_level

    bars = [bar(i) for i in range(300)]
    tape = path(bars)
    assert tape.age(0) == 299 and tape.first(0, level(op=">")) is None
    point = NS(
        pivot=NS(index=0, confirmed_at=bars[3].end_at), confirmation_bar_end_at=bars[3].end_at
    )
    item = NS(condition=level(), role="STAGE_EXIT")
    hit = assess_level(item, NS(scenario_id="x"), None, point, tape, NS(raw_bars=bars), (5, 20)).hit
    assert hit.phase == "BY_CONFIRMATION" and hit.observable_at == bars[3].end_at
    assert hit.raw_id == bars[1].bar_id
