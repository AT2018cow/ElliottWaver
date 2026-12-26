"""Hand-worked H4 event order, paired scoring and maturity probes."""

from datetime import UTC, datetime
from types import SimpleNamespace as NS

import pytest

from scripts._wave_freeze import ARMS
from scripts._wave_labels import branch, classify, first_condition, price_labels
from scripts._wave_metrics import block_interval, event_rate, validate_rows

A = dict(id="a", role="ADVANCE", side="HIGH", op=">", price=102)
B = dict(id="b", role="INVALIDATION", side="LOW", op="<=", price=96)
TARGET = dict(direction="UP", low=106, high=107, mode="AFTER_ADVANCE")


def bar(hi=101, lo=99, c=100):
    return NS(
        high=hi,
        low=lo,
        close=c,
        bar_id=str((hi, lo, c)),
        range_source="OHLC",
        usable_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    "tape,expected",
    [
        ([bar(102, 96), bar(104)], "INVALIDATION"),
        ([bar(103), bar(104, 96)], "ADVANCE"),
        ([bar(104, 96)], "AMBIGUOUS"),
        ([bar(102, 97)], "EXPIRED"),
        ([None, bar(103)], "INCOMPLETE"),
        ([], "CENSORED"),
    ],
)
def test_first_step(tape, expected):
    assert first_condition([A, B], tape)["status"] == expected


def test_wick_is_not_a_close_and_ambiguous_advance_is_not_target():
    close = dict(A, side="CLOSE")
    assert first_condition([close, B], [bar(105, 96, 103)])["status"] == "INVALIDATION"
    assert first_condition([close, B], [bar(108), bar(103, 99, 103)], TARGET)["status"] == "EXPIRED"
    assert first_condition([A, B], [bar(104, 96)], TARGET)["status"] == "INVALIDATION"
    ambiguous = first_condition([A, B], [bar(106)], TARGET)
    assert ambiguous["status"] == "AMBIGUOUS" and ambiguous["possible"]
    win = first_condition([A, B], [bar(103), bar(106)], TARGET)
    assert win["status"] == "TARGET" and win["offset"] == 2
    samples = [
        {"events": {"wave4_target_first": x}}
        for x in [
            win,
            ambiguous,
            dict(status="AMBIGUOUS", possible=False),
            dict(status="EXPIRED"),
            dict(status="UNDEFINED"),
        ]
    ]
    assert event_rate(samples, "wave4_target_first")["bounds"] == [0.25, 0.5]


def test_common_event_or_only_one_side_changes():
    participants = [dict(terms=[A, B]), dict(terms=[dict(A, id="other", role="STAGE_EXIT")])]
    assert branch(participants, [bar(), bar(103)])["status"] == "RECOUNT"
    assert branch(participants, [bar(101, 96), bar(103)])["status"] == "EXCLUDED"
    assert branch([participants[0]] * 2, [bar(103)])["status"] == "COMMON"
    assert branch(participants, [bar(103, 95)])["status"] == "AMBIGUOUS"


def test_close_boundaries_strict_and_abstention_not_a_failure():
    first, band = price_labels([bar(102, 98, 102)], 100, 2)
    assert first["status"] == "AMBIGUOUS" and band["status"] == "RANGE"
    assert classify("UP", "RANGE") == 0 and classify("UNKNOWN", "UP") is None
    assert classify("UP", "AMBIGUOUS") is None and classify("UP", "INCOMPLETE") is None


def test_paired_month_blocks_keep_tail_and_minimum_denominator():
    months = list("abcde")
    pairs = {k: [1] for k in months}
    pairs["e"] = [-1] * 6
    out = block_interval(months, pairs, 20)
    assert out["blocks"] == 3 and out["interval"][0] < 0
    assert block_interval(months[:-1], pairs, 20)["interval"] is None
    assert block_interval(months, pairs, 20) == out


def test_duplicate_or_missing_registered_grid_is_rejected():
    slots = [dict(symbol="SPX", day="2025-11-04")]
    with pytest.raises(ValueError):
        validate_rows([], slots)
    events = {
        k: {"status": "UP"}
        for k in [
            "advance_first",
            "wave4_target_first",
            "disagreement",
            "close_plus_minus_atr",
            "close_band",
        ]
    }
    rows = [
        dict(
            **slots[0],
            horizon=h,
            arm=arm,
            events=events,
            price_hit=None,
            close_hit=None,
            direction="UNKNOWN",
        )
        for arm in ARMS
        for h in (5, 20)
    ]
    validate_rows(rows, slots)
    with pytest.raises(ValueError):
        validate_rows(rows + [rows[0]], slots)
    with pytest.raises(ValueError):
        validate_rows(rows[:-1], slots)
    rows[0]["price_hit"] = 0
    with pytest.raises(ValueError):
        validate_rows(rows, slots)


def test_event_lookup_shows_undefined_and_ambiguous_denominators():
    from scripts._wave_score import describe_events

    outcomes = [
        {"events": {"advance_first": {"status": status, "possible": True}}}
        for status in ("ADVANCE", "AMBIGUOUS", "UNDEFINED", "INVALIDATION")
    ]
    stats = event_rate(outcomes, "advance_first")
    table = describe_events(
        {"R2": {"labels": {"advance_first": stats["states"]}, "rates": {"advance_first": stats}}},
        "advance_first",
    )
    detail = " ".join(table)
    assert "UNDEFINED 1" in detail and "AMBIGUOUS 1" in detail and "1/2" in detail
    assert "33.3% 至 66.7%" in detail and "wave4_target" not in detail


def test_final_ledger_does_not_certify_a_missing_test_even_with_complete_summary(
    tmp_path, monkeypatch
):
    import json

    from scripts import _wave_deliver

    monkeypatch.setattr(_wave_deliver, "_identity", lambda: {"version": "test"})
    (tmp_path / "suite.json").write_text(json.dumps({"version": "test", "nodes": ["a", "b"]}))
    (tmp_path / "summary.json").write_text(
        json.dumps({"version": "test", "total": 2, "passed": 2, "complete": True})
    )
    step = tmp_path / "attempt-0001"
    step.mkdir()
    (step / "batch.json").write_text('["a","b"]')
    events = step / "events.jsonl"
    events.write_text('["a","PASSED"]\n')
    with pytest.raises(ValueError, match="coverage"):
        _wave_deliver.check_suite(tmp_path)
    events.write_text(events.read_text() + '["b","PASSED"]\n')
    assert _wave_deliver.check_suite(tmp_path)["count"] == 2
