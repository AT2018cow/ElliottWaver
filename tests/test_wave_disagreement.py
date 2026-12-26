from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from hypothesis import given
from hypothesis import strategies as st

from elliottwaver.engine.branch_events import ConditionIndex, first_event, implies, static_contrasts
from elliottwaver.engine.ranking import audit_score, score_reason
from elliottwaver.schemas.wave import LevelCondition, ScoreBreakdown, ScoreEvidence

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def side(key, quality, fit, bonus=0, missing=None):
    terms = tuple(
        ScoreEvidence(
            feature=k,
            group="test",
            weight=w,
            fit=f,
            status=missing if k == "b" and missing else "AVAILABLE",
            explanation="test",
        )
        for k, w, f in zip("ab", [60, 40], fit, strict=True)
    )
    coverage = 0.6 if missing == "UNAVAILABLE" else 1
    score = ScoreBreakdown(
        quality_score=quality,
        coverage=coverage,
        fit_score=quality / coverage,
        appearance_rank_bonus=bonus,
        evidence=terms,
    )
    total, values, ok = audit_score(score)
    return NS(scenario_id=key, score=score, denominator=total, contributions=values, reconciled=ok)


def test_unrounded_contributions_and_appearance_reversal():
    a = side("a", 78, (0.9, 0.6), 3)
    b = side("b", 80, (0.8, 0.8))
    result = score_reason(a, b, True)
    assert result["appearance_reversal"]
    assert result["strongest"] == ("a", 6)
    assert result["counter"] == ("b", -8)
    assert not score_reason(side("a", 78, (0.9, 0.6)), b, True)["appearance_reversal"]
    assert score_reason(a, b, False)["strongest"] is None
    assert score_reason(b, side("c", 80, (0.8, 0.8)), True)["order_by"] == "ID"
    assert (
        score_reason(b, side("c", 80.00000001, (0.8, 0.80000000025)), True)["order_by"] == "SCORE"
    )
    assert score_reason(b, side("c", 71, (0.8, 0.8)), True)["order_by"] == "UNVERIFIED"


def test_unavailable_is_not_failed_and_different_denominator_is_not_compared():
    a = side("a", 60, (0.6, 0.6))
    b = side("b", 60, (1, 0), missing="UNAVAILABLE")
    result = score_reason(a, b, True)
    assert result["order_by"] == "COVERAGE" and result["different_basis"] == ("b",)
    assert (
        score_reason(a, side("c", 90, (0.9, 0), missing="NOT_APPLICABLE"), True)["comparable"] == ()
    )


def level(key, op, price, role="STAGE_EXIT", side="LOW", when=NOW):
    return NS(
        level_id=key,
        condition=LevelCondition(
            kind="CONFIRMATION" if role == "ADVANCE" else role,
            side=side,
            op=op,
            price=price,
            active_from=when,
            reason="test",
            coordinate_id="raw",
        ),
        role=role,
        witness=True,
        distances=[NS(sessions=5, tier=0, percent=100 - price)],
    )


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["<", "<=", ">", ">="]),
            st.integers(1, 6),
            st.sampled_from(["HIGH", "LOW", "CLOSE"]),
        ),
        min_size=1,
        max_size=16,
    )
)
def test_strength_index_matches_truth_table_in_both_orders(items):
    levels = [level(str(i), op, p, side=s) for i, (op, p, s) in enumerate(items)]

    def cases(c):
        return {
            x / 2
            for x in range(15)
            if {
                "<": x / 2 < c.price,
                "<=": x / 2 <= c.price,
                ">": x / 2 > c.price,
                ">=": x / 2 >= c.price,
            }[c.op]
        }

    for source in (levels, levels[::-1]):
        index = ConditionIndex(source)
        for a in levels:
            expected = {
                b.level_id
                for b in source
                if a.condition.side == b.condition.side and cases(a.condition) <= cases(b.condition)
            }
            assert {b.level_id for b in index.implied(a.condition)} == expected
            assert {b.level_id for b in source if implies(a.condition, b.condition)} == expected


def row(rank, *levels, tier="OBSERVABLE"):
    return NS(
        scenario_id=str(rank),
        structure_key=str(rank),
        rank=rank,
        tier=tier,
        advance="UNKNOWN",
        remaining_bars=None,
        near=rank < 4,
        endpoint=NS(extreme="x", confirmation="y"),
        levels=levels,
    )


def choose(*rows):
    return first_event(
        rows,
        NS(sessions=5, representatives=("1",)),
        [NS(start_at=NOW, end_at=NOW + timedelta(days=i + 1)) for i in range(5)],
    )


def test_single_event_with_independent_witnesses_and_shorter_deadline():
    a = row(1, level("a", "<=", 100))
    b = row(161, level("b", "<", 100, "ADVANCE"))
    b.remaining_bars = 2
    event = choose(a, b)
    assert event == choose(b, a)
    assert event.anchor == "b" and event.kind == "OPPOSITE" and not event.direct
    assert event.ends == NOW + timedelta(days=2)
    assert [(x.relation, x.levels) for x in event.effects] == [
        ("IMPLIED", ("a",)),
        ("EXACT", ("b",)),
    ]
    assert not static_contrasts([a, b])
    assert choose(a, row(2, level("c", "<", 100.00001, "ADVANCE"))).direct is False
    assert choose(a, row(2, level("c", "<=", 100))).kind == "COMMON"
    assert choose(a, row(2, level("c", "<=", 100, "ADVANCE", "CLOSE"))).kind == "ONE_SIDED"
    assert choose(a, row(2, level("c", "<=", 100, when=NOW + timedelta(seconds=1)))) is None


@pytest.mark.parametrize("tier", ["PENDING", "ENDED"])
def test_static_contrast_cannot_activate_unproved_or_exited_stage(tier):
    a = row(1, level("a", "<", 100), tier=tier)
    b = row(161, level("b", "<", 100, "ADVANCE"))
    assert choose(a, b) is None
    assert [x.enabled for x in static_contrasts([b, a])] == ([False] if tier == "PENDING" else [])
