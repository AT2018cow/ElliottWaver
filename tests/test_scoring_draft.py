"""Check deferred score contracts against the fully validated calculation."""

import numpy as np
import pytest
from conftest import make_pivots
from pydantic import ValidationError

from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import Candidate
from elliottwaver.engine.scorer import ScoringRanges, score, score_draft
from elliottwaver.engine.templates import IMPULSE
from elliottwaver.util import canonical_json


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("profile", ["ew_score_v1", "ew_score_v2"])
def test_draft_keeps_exact_fits_spans_and_qualification_inputs(direction, profile):
    prices = [100, 120, 108, 145, 132, 156, 141, 160]
    if direction < 0:
        prices = [300 - price for price in prices]
    original, pivots = make_pivots(prices)
    bars = tuple(
        bar.model_copy(update={"volume": value})
        for bar, value in zip(original, (80, 100, 85, 144, 122.4, 240, 189, 140), strict=True)
    )
    indicators = calculate(bars, period=3)
    ranges = ScoringRanges(bars, indicators, limit=2)
    for length in (3, 4, 5, 6, 6):
        stage = "COMPLETE" if length == 6 else f"W{length - 1}_DEVELOPING"
        ends = pivots[: length if stage == "COMPLETE" else length - 1]
        tip = pivots[-1] if stage == "COMPLETE" else pivots[length - 1]
        candidate = Candidate(IMPULSE, ends, tip, direction, stage, (), (1.0,))
        for comparable in (True, False):
            for subwave in (None, 0.0, 2 / 3):
                inputs = dict(volume_comparable=comparable, profile=profile, subwave_fit=subwave)
                expected = score(candidate, bars, indicators, **inputs)
                quick = score_draft(candidate, ranges, **inputs)
                assert (quick.quality_score, quick.fit_score, quick.coverage) == (
                    expected.quality_score,
                    expected.fit_score,
                    expected.coverage,
                )
                assert canonical_json(quick.materialize()) == canonical_json(expected)


def test_range_cache_keeps_float_order_sign_and_prefix_boundaries():
    original, _ = make_pivots([100, 110, 100, 112, 90, 121, 114])
    bars = tuple(
        bar.model_copy(update={"volume": number})
        for bar, number in zip(original, (2e16, 1.0, 80.0, 76.5, 2e15, 7.0, 1.0), strict=True)
    )
    indicators = calculate(bars)
    ranges = ScoringRanges(bars, indicators, limit=1)
    for low, high in ((0, 7), (3, 6), (0, 7), (1, 5), (0, 0)):
        span = slice(low, high)
        direct = float(np.mean([bar.volume for bar in bars[span]])) if high > low else 0.0
        assert ranges.mean_volume(span) == direct
        if high > low:
            for direction in (1, -1, 1):
                assert ranges.peak(span, direction) == max(direction * indicators.dif[span])
    assert len(ranges._volume) == len(ranges._peaks) == 1
    assert ScoringRanges(bars[:3], calculate(bars[:3])).mean_volume(slice(0, 7)) != (
        ranges.mean_volume(slice(0, 7))
    )


def test_classical_volume_gates_do_not_change_the_legacy_zero_volume_score():
    original, pivots = make_pivots([100, 120, 108, 145, 132, 156])
    bars = tuple(
        row.model_copy(update={"volume": volume})
        for row, volume in zip(original, (100, 100, 0, 100, 0, 100), strict=True)
    )
    indicators = calculate(bars, period=3)
    candidate = Candidate(IMPULSE, pivots, pivots[-1], 1, "COMPLETE", (), (1.0,))
    inputs = {"volume_comparable": True, "subwave_fit": None, "profile": "ew_score_v2"}
    legacy = score(candidate, bars, indicators, **inputs)
    classical = score_draft(candidate, ScoringRanges(bars, indicators), **inputs)
    (old,) = (e for e in legacy.evidence if e.feature == "correction_volume")
    (new,) = (e for e in classical.evidence if e.feature == "correction_volume")
    assert old.status == "AVAILABLE" and old.value == 0
    assert new.status == "UNAVAILABLE" and new.value is None


@pytest.mark.parametrize(("fourth_volume", "expected"), [(None, None), (50, 0.5)])
def test_legacy_score_skips_only_corrections_with_missing_volume(fourth_volume, expected):
    original, pivots = make_pivots([100, 120, 108, 145, 132, 156])
    bars = tuple(
        row.model_copy(update={"volume": volume})
        for row, volume in zip(original, (100, 100, None, 100, fourth_volume, 100), strict=True)
    )
    candidate = Candidate(IMPULSE, pivots, pivots[-1], 1, "COMPLETE", (), (1.0,))
    result = score(candidate, bars, calculate(bars, period=3), volume_comparable=True)
    (volume,) = (row for row in result.evidence if row.feature == "correction_volume")
    assert volume.value == expected
    assert volume.status == ("UNAVAILABLE" if expected is None else "AVAILABLE")


def test_nonfinite_evidence_fails_before_unqualified_rows_can_be_elided():
    rows, pivots = make_pivots([100, 120, 110, 148, 140, 161])
    bars = tuple(rows)
    indicators = calculate(bars, period=3)
    indicators.dif[3] = np.nan
    candidate = Candidate(IMPULSE, pivots, pivots[-1], 1, "COMPLETE", (), (1.0,))
    with pytest.raises(ValidationError):
        score(candidate, bars, indicators, volume_comparable=True)
    with pytest.raises(ValidationError):
        score_draft(
            candidate,
            ScoringRanges(bars, indicators),
            volume_comparable=True,
            profile="ew_score_v2",
            subwave_fit=None,
        )
