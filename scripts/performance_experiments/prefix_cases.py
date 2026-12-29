"""Checks for the isolated ZigZag prefix trial."""

from datetime import timedelta

import pytest
from elliottwaver.experimental_prefix import geometry

from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.zigzag import extract


@pytest.mark.parametrize("scale", [0.5, 1.4, 2.0, 5.0])
def test_step_and_rebind(scale):
    rows = demo_bundle("SPX").bars
    old = None
    changed = 0
    for n in range(14, 161):

        def run(previous, n=n):
            bars = rows[:n]
            receipts = tuple(
                b.model_copy(update={"observed_at": bars[-1].usable_at + timedelta(seconds=n)})
                for b in bars
            )
            return extract(
                bars,
                calculate(bars).atr,
                scale,
                prefix_availability=True,
                record_conflicts=True,
                receipt_bars=receipts,
                previous=previous,
            )

        result = run(old)
        assert run(None) == result
        if old and old[1].tip and old[1].tip != result.tip:
            changed += 1
        old = (n, result)
        assert run(old) == result
    assert changed or scale == 5.0


def test_same_close_different_range_is_not_append():
    b = demo_bundle("SPX")
    n = 100
    for key in ["raw_bars", "bars"]:
        bars = getattr(b, key)
        bad = bars[99].model_copy(update={"high": bars[99].high + 0.01})
        revised = b.model_copy(update={key: (*bars[:99], bad, *bars[100:])})
        assert geometry(b, n) != geometry(revised, n)
        assert geometry(b, n - 1) == geometry(revised, n - 1)
