from datetime import timedelta

import pytest
from conftest import make_bar, make_pivots

from elliottwaver.engine import matcher
from elliottwaver.engine.matcher import candidate_rules
from elliottwaver.engine.rules import ClassicalPathFacts, RootRuleRecords, check_pattern
from elliottwaver.engine.search_facts import PrefixExtents
from elliottwaver.engine.templates import (
    CLASSICAL_TEMPLATES,
    DIAGONAL,
    IMPULSE,
    ZIGZAG,
    ParentSlot,
)


def _mirror(value, direction):
    return value if direction == 1 else 300 - value


def _pivots(quotes, direction):
    bars, points = make_pivots([_mirror(value, direction) for value in quotes])
    return bars, tuple(
        point
        if direction == 1
        else point.model_copy(update={"kind": "HIGH" if point.kind == "LOW" else "LOW"})
        for point in points
    )


@pytest.mark.parametrize("direction", (1, -1))
def test_every_classical_stage_keeps_the_order_of_all_rules_or_the_first_hard_failure(direction):
    for quotes in (
        (100, 125, 113, 152, 135, 169),
        (100, 125, 113, 152, 124, 149),
        (100, 140, 96, 138, 107, 130),
        (100, 130, 80, 150, 78, 183),
        (100, 130, 100, 131, 112, 152),
        (100, 125, 131, 131, 110, 156),
        (100, 125, 113, 113 + 0.000000002, 99, 140),
    ):
        bars, points = _pivots(quotes, direction)
        pooled = RootRuleRecords()
        for template in CLASSICAL_TEMPLATES:
            stages = (*template.developing_stages.items(), (template.complete_points, "COMPLETE"))
            for size, stage in stages:
                count = size if stage == "COMPLETE" else size + 1
                args = (template, points[:count], bars, direction, stage, 0.01, True)
                regular = dict(candidate_rules(*args, classical=True))
                fast = dict(candidate_rules(*args, classical=True, reject_fast=True))
                compact = dict(candidate_rules(*args, classical=True, compact_rejections=True))
                rejected = []
                facts = ClassicalPathFacts(
                    args[1], bars, direction, stage != "COMPLETE", PrefixExtents(bars)
                )
                root = dict(
                    candidate_rules(
                        *args,
                        classical=True,
                        reject_fast=True,
                        path_facts=facts,
                        root_records=pooled,
                        on_fast_rejection=lambda seen=rejected: seen.append(True),
                    )
                )
                assert list(fast) == list(compact) == list(regular)
                discard_count = 0
                for variant, rules in regular.items():
                    failed = tuple(rule for rule in rules if rule.status == "FAIL")
                    assert fast[variant] == (failed[:1] or rules)
                    assert compact[variant] == (failed or rules)
                    if failed:
                        discard_count += 1
                        assert variant not in root
                    else:
                        assert root[variant] == rules
                assert len(rejected) == discard_count


def _separated_motive(fourth, direction):
    quotes = (100, 125, 110, 150, fourth, 160)
    _, original = _pivots(quotes, direction)
    bars = []
    for index, quote in enumerate(quotes):
        price = _mirror(quote, direction)
        bars.append(make_bar(2 * index, price))
        if index < len(quotes) - 1:
            middle = (quote + quotes[index + 1]) / 2
            value = _mirror(middle, direction)
            wick = _mirror(155, direction) if index == 2 else value
            bars.append(make_bar(2 * index + 1, value, high=max(value, wick), low=min(value, wick)))
    bars = tuple(bar.model_copy(update={"observed_at": bar.end_at}) for bar in bars)
    points = tuple(
        point.model_copy(
            update={
                "index": index,
                "extreme_bar_id": bars[index].bar_id,
                "extreme_at": bars[index].start_at,
                "confirmed_at": bars[index].end_at,
            }
        )
        for point, index in zip(original, range(0, len(bars), 2), strict=True)
    )
    return bars, points


@pytest.mark.parametrize("direction", (1, -1))
def test_admitted_path_retains_exact_pending_envelope_order_source_and_receipt(direction):
    bars, points = _separated_motive(135, direction)
    received = bars[-1].end_at + timedelta(hours=1)
    raw = tuple(
        bar.model_copy(update={"observed_at": received, "volume": 151}) if i == 5 else bar
        for i, bar in enumerate(bars)
    )
    args = (IMPULSE, points, bars, direction, "COMPLETE", 0.01, True)
    facts = PrefixExtents(bars, receipt_bars=raw)
    scope = dict(
        classical=True, evidence_bars=raw, price_extents=facts, canonical_bar_id=lambda b: b.bar_id
    )
    ((_, full),) = candidate_rules(*args, **scope)
    ((_, fast),) = candidate_rules(*args, reject_fast=True, **scope)
    ((_, compact),) = candidate_rules(*args, compact_rejections=True, **scope)
    pooled = RootRuleRecords()
    ((_, root),) = candidate_rules(
        *args,
        reject_fast=True,
        path_facts=ClassicalPathFacts(points, bars, direction, False, facts),
        root_records=pooled,
        **scope,
    )
    ((_, repeat),) = candidate_rules(
        *args,
        reject_fast=True,
        path_facts=ClassicalPathFacts(points, bars, direction, False, facts),
        root_records=pooled,
        **scope,
    )
    assert full == fast == compact == root == repeat
    assert root[0] is repeat[0]
    assert root[6] is not repeat[6]
    evidence = fast[6]
    assert evidence.rule_id == "SEGMENT_EXTREMA_3" and evidence.status == "PENDING"
    assert evidence.evidence_bar_ids == (raw[5].bar_id,)
    assert evidence.known_at == received
    assert evidence.observed == _mirror(155, direction)
    assert evidence.boundary == _mirror(150, direction)


def test_fast_rejected_path_reads_only_extrema_needed_by_hard_rules():
    bars, points = _separated_motive(119, 1)

    class TracedRanges(PrefixExtents):
        def range(self, start, end):
            calls.append((start, end))
            return super().range(start, end)

    calls = []
    ((_, rules),) = candidate_rules(
        IMPULSE,
        points,
        bars,
        1,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        reject_fast=True,
        price_extents=TracedRanges(bars),
    )
    assert calls == [(3, 4), (7, 8)]
    assert [(r.rule_id, r.observed, r.boundary) for r in rules] == [("W4_NO_OVERLAP", 119, 125)]
    assert rules[0].evidence_bar_ids == (bars[8].bar_id,)


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("wick", (100, 99.75))
def test_count_only_gate_distinguishes_zigzag_touch_from_motive_wick_breach(
    monkeypatch, direction, wick
):
    bars, points = _separated_motive(135, direction)
    field = "low" if direction == 1 else "high"
    bars = tuple(
        bar.model_copy(update={field: _mirror(wick, direction)}) if i == 3 else bar
        for i, bar in enumerate(bars)
    )
    checked = []
    original = matcher.check_pattern

    def trace(pattern, *args, **kwargs):
        checked.append(pattern)
        return original(pattern, *args, **kwargs)

    monkeypatch.setattr(matcher, "check_pattern", trace)
    for template, admitted in ((IMPULSE, False), (DIAGONAL, False), (ZIGZAG, wick == 100)):
        path = points[: template.complete_points]
        facts = ClassicalPathFacts(path, bars, direction, False, PrefixExtents(bars))
        args = (template, path, bars, direction, "COMPLETE", 0.01, True)
        reference = list(candidate_rules(*args, classical=True, reject_fast=True))
        if not admitted:
            ((_, (rule,)),) = reference
            assert rule.rule_id == ("ZIGZAG_B_ORIGIN" if template == ZIGZAG else "W2_OR_B_ORIGIN")
            assert rule.observed == direction * _mirror(wick, direction)
            assert rule.evidence_bar_ids == (bars[3].bar_id,)
        checked.clear()
        rejected = []
        result = list(
            candidate_rules(
                *args,
                classical=True,
                reject_fast=True,
                path_facts=facts,
                on_fast_rejection=lambda seen=rejected: seen.append(True),
            )
        )
        assert (result, checked, rejected) == (
            (reference, [template.name], []) if admitted else ([], [], [True])
        )


def test_count_only_gate_cannot_replace_unverified_raw_wicks_with_hard_rejection():
    bars, points = _pivots((100, 125, 99, 155, 135, 160), 1)
    raw = tuple(
        bar.model_copy(update={"range_source": "CLOSE_ONLY"}) if i == 2 else bar
        for i, bar in enumerate(bars)
    )
    extents = PrefixExtents(bars, evidence_bars=raw)
    path = ClassicalPathFacts(points, bars, 1, False, extents)
    rejected = []
    ((_, (pending,)),) = candidate_rules(
        IMPULSE,
        points,
        bars,
        1,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        reject_fast=True,
        evidence_bars=raw,
        path_facts=path,
        on_fast_rejection=lambda: rejected.append(True),
    )
    assert pending.rule_id == "UNVERIFIED_OHLC_RANGE"
    assert pending.status == "PENDING" and pending.evidence_bar_ids == (raw[2].bar_id,)
    assert not rejected


def test_explicitly_disallowed_diagonal_parent_remains_a_hard_rejection():
    bars, points = _pivots((100, 131, 110, 147, 129, 156), 1)
    scope = dict(classical=True, parent_path=(ParentSlot("IMPULSE", 3),))
    args = (DIAGONAL, points, bars, 1, "COMPLETE", 0.01, True)
    ((_, full),) = candidate_rules(*args, **scope)
    ((_, fast),) = candidate_rules(*args, reject_fast=True, **scope)
    assert fast == tuple(rule for rule in full if rule.status == "FAIL")[:1]
    assert fast[0].rule_id == "DIAGONAL_PARENT_ROLE"


def test_shared_path_facts_cannot_import_a_developing_tail_or_another_receipt_extent():
    bars, points = _separated_motive(135, 1)
    facts = ClassicalPathFacts(points, bars, 1, True, PrefixExtents(bars))
    with pytest.raises(ValueError, match="path facts do not match"):
        check_pattern(
            "IMPULSE", points, bars, 1, developing=False, classical=True, path_facts=facts
        )
    other = PrefixExtents(bars, receipt_bars=tuple(bars))
    with pytest.raises(ValueError, match="path facts do not match"):
        check_pattern(
            "IMPULSE",
            points,
            bars,
            1,
            developing=True,
            classical=True,
            path_facts=facts,
            price_extents=other,
        )
