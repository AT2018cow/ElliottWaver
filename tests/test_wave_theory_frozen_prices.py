"""Bind the sealed, independently calculated price cases to production rules."""

import json
from fractions import Fraction
from pathlib import Path

import pytest
from conftest import make_pivots

from elliottwaver.engine.rules import check_pattern

_FIXTURE = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/protocols/elliott-wave-boundaries-v1.json"
    ).read_text()
)
_RULE_IDS = {
    "M01.wave2": "W2_OR_B_ORIGIN",
    "M01.wave3": "W3_PROGRESS",
    "M01.wave4": "W4_NO_FULL_RETRACE",
    "M01.cash_overlap": "W4_NO_OVERLAP",
    "M02.cap": "W5_LENGTH_CAP",
    "C02.b_floor": "ZIGZAG_B_ORIGIN",
    "C03.b_floor": "B_DEEP",
    "C08.leg_e": "TRIANGLE_E_INSIDE",
    "C15.b_ratio": "TRIANGLE_B_EXPANSION_RATIO",
    "C15.c_ratio": "TRIANGLE_C_EXPANSION_RATIO",
    "C15.d_ratio": "TRIANGLE_D_EXPANSION_RATIO",
}


@pytest.mark.parametrize("case", _FIXTURE["cases"], ids=lambda row: row["case"])
def test_frozen_price_boundary_matches_production_observed_value_and_status(case):
    direction = case["direction"]
    clause = case["clause"]
    developing = clause == "M02.cap"  # Both the developing wick and the closing endpoint have caps.
    bars, points = make_pivots(case["points"], developing=developing)
    if direction == -1:
        points = tuple(
            point.model_copy(update={"kind": "LOW" if point.kind == "HIGH" else "HIGH"})
            for point in points
        )
    if "low" in case:
        index, shadow = case["low"]
        bars[index] = bars[index].model_copy(update={"low": shadow})

    def results(developing):
        return {
            rule.rule_id: rule
            for rule in check_pattern(
                case["pattern"],
                points,
                bars,
                direction,
                developing=developing,
                classical=True,
                tick_size=float(_FIXTURE["tick_size"]),
            )
        }

    rule = results(developing)[_RULE_IDS[clause]]
    observed, boundary = float(Fraction(case["observed"])), float(Fraction(case["boundary"]))
    if clause == "C03.b_floor":
        # The evidence displays end-to-end points, while the sealed values are
        # retracement fractions. Use the input's full A leg to change units.
        unit = abs(Fraction(str(case["points"][1])) - Fraction(str(case["points"][0])))
        observed *= float(unit)
        boundary *= float(unit)
    assert rule.status == case["expected"]
    assert rule.observed == pytest.approx(observed, rel=0, abs=1e-11)
    assert rule.boundary == pytest.approx(boundary, rel=0, abs=1e-11)
    if developing:
        assert results(False)["W3_NOT_SHORTEST"].status == case["expected"]
