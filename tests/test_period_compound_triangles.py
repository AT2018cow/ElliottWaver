"""Publish whole compounds with a triangle in a specific, legal component."""

from datetime import timedelta

import pytest
from test_compound_capacity import _FIVE, _component
from test_period_triangle_thrust import _native_period_brief, period_triangle_tape

from elliottwaver.compound_grammar import COMPOUND_PROOF
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.templates import ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

_CASES = {
    "last-x": ("ZTZ", (135, 150, 120), "WXY", "DOUBLE_ZIGZAG", "X"),
    "last-y": ("ZZT", (135, 148, 124), "WXY", "DOUBLE_THREE", "Y"),
    "last-x2": ("ZFZTZ", (133, 147, 126, 140, 119), "WXYXZ", "TRIPLE_ZIGZAG", "X2"),
}
_TAIL = (
    4,
    8,
    12,
    17,
    22,
    28,
    32,
    39,
    48,
    56,
    54,
    53,
    51,
    47,
    46,
    43,
    42,
    44,
    45,
    46,
    48,
    50,
    51,
    53,
    54,
    56,
)


def _compound_triangle_tape(case: str):
    shapes, prices, *_ = _CASES[case]

    def leg(seq, target, number):
        _component(seq, target, shapes[number - 1])

    return period_triangle_tape(
        prices,
        triangle_leg_builder=leg,
        session_shift=1,
        tail=tuple(prices[-1] + x for x in _TAIL),
    )


def _compounds_with_triangle(brief, boundaries, pattern, variant, label):
    found = []
    for row in brief.wave_relations:
        if row.status != "VERIFIED" or row.structure is None:
            continue
        root = row.structure.nodes[0]
        if (
            root.pattern_type != pattern
            or root.variant != variant
            or tuple(p.pivot.index for p in root.points) != boundaries
        ):
            continue
        (leg,) = (leg for leg in root.child_links if leg.wave_label == label)
        child = next((n for n in row.structure.nodes if n.node_id == leg.child_node_id), None)
        if child is not None and child.pattern_type == "TRIANGLE":
            found.append((row, child))
    return tuple(found)


@pytest.mark.parametrize("case", _CASES)
def test_normal_brief_issues_a_whole_compound_with_its_legal_triangle(case, tmp_path):
    source, marks = _compound_triangle_tape(case)
    shapes, prices, pattern, variant, label = _CASES[case]
    run = _native_period_brief(source, marks, scales=(0.035, 0.85, 2))
    boundaries = marks[3:]
    found = _compounds_with_triangle(run.brief, boundaries, pattern, variant, label)
    assert found, "the complete scoped partition is missing from the normal day/week brief"
    assert any(
        other.weekly_scenario_id == row.weekly_scenario_id
        and other.weekly_point_ids == row.weekly_point_ids
        and other.status == "VERIFIED"
        and other.structure is not None
        and other.structure.root_id != row.structure.root_id
        for row, _ in found
        for other in run.brief.wave_relations
    )
    if case == "last-x2":
        # Preserve the previously proved ordinary triple, not just any ABC
        # or shorter compound on this parent. X2 ends after its first zigzag
        # here instead of at the full triangle endpoint.
        ordinary = (*boundaries[:4], boundaries[3] + 13, boundaries[-1])
        for row, _ in found:
            assert any(
                other.weekly_scenario_id == row.weekly_scenario_id
                and other.weekly_point_ids == row.weekly_point_ids
                and other.status == "VERIFIED"
                and other.structure is not None
                and other.structure.nodes[0].variant == variant
                and tuple(p.pivot.index for p in other.structure.nodes[0].points) == ordinary
                for other in run.brief.wave_relations
            )
    number = shapes.index("T")
    registered = tuple(range(boundaries[number], boundaries[number + 1] + 1, 13))
    titles = {"Z": "ZIGZAG_ABC", "F": "FLAT", "T": "TRIANGLE"}
    for row, triangle in found:
        root = row.structure.nodes[0]
        nodes = {n.node_id: n for n in row.structure.nodes}
        assert tuple(p.pivot.price for p in root.points) == (160, *prices)
        assert tuple(nodes[leg.child_node_id].pattern_type for leg in root.child_links) == tuple(
            titles[s] for s in shapes
        )
        assert all(leg.status == "VERIFIED" for leg in root.child_links)
        assert any(rule.rule_id == COMPOUND_PROOF and rule.status == "PASS" for rule in root.rules)
        assert tuple(p.bar_id for p in triangle.points) == tuple(
            source.raw_bars[i].bar_id for i in registered
        )
        assert (triangle.points[0], triangle.points[-1]) == root.points[number : number + 2]
        assert row.relative_degree.known_at >= max(p.pivot.confirmed_at for p in triangle.points)
        assert row.classical_guidance is None
    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    saved, _ = read_brief_report(archive)
    assert _compounds_with_triangle(saved, boundaries, pattern, variant, label) == found
    for name in ("report.md", "index.html"):
        assert f"浪 {label} 为三角形" in (archive / name).read_text()


def test_scoped_triple_cannot_prove_x1_or_borrow_a_later_final_component():
    source, marks = _compound_triangle_tape("last-x2")
    request = AnalysisRequest(
        symbol="SPX",
        mode="FROZEN_DATA_REPLAY",
        as_of=source.as_of,
        anchor=source.bars[marks[3]].session_date,
    )
    bundle = prepare_bundle(request, source)
    atr = calculate(bundle.bars).atr
    scales = tuple(
        extract(bundle.bars, atr, size, prefix_availability=True) for size in (0.035, 0.85, 2)
    )
    actual = {p.index: p for layer in reversed(scales) for p in layer.confirmed}
    left, right = (actual[i] for i in (marks[3], marks[-1]))

    def check(num, limit, as_of):
        return match_interval(
            left,
            right,
            ("WXYXZ",),
            bundle.bars,
            scales,
            as_of=as_of,
            depth=2,
            budget=SearchBudget(limit),
            classical=True,
            raw_bars=bundle.raw_bars,
            parent_path=(ParentSlot("IMPULSE", 4),),
            compound_triangle_role=("TRIPLE_ZIGZAG", num),
        )

    assert check(2, 1000, request.as_of).failed_rule_ids == ("TRIANGLE_PARENT_POSITION",)
    assert (
        check(4, 1000, right.confirmed_at - timedelta(seconds=1)).reason_code
        == "UNCONFIRMED_BOUNDARY"
    )
    not_searched = check(4, 0, request.as_of)
    assert not_searched.search_limited and not_searched.structure is None
    assert check(4, 1000, request.as_of).status == "VERIFIED"


def _wave2_triangle_tape():
    # Use complete sessions from the independent native period fixture. The
    # price path below builds W2 and the confirmed higher-degree continuation.
    template, parent_marks = period_triangle_tape(session_shift=4, tail=(180,) * 95)
    start = parent_marks[1]
    prices = [112.0]
    boundaries = [start]
    for target, shape in ((94, "Z"), (106, "Z"), (91, "T")):
        _component(prices, target, shape)
        boundaries.append(start + len(prices) - 1)
    for target, shape in ((164, "I"), (134, "Z"), (182, "I")):
        raw_segment = [prices[-1]]
        if shape == "Z":
            _component(raw_segment, target, "Z")
        else:
            origin = raw_segment[0]
            raw_segment.extend(round(origin + (target - origin) * t, 2) for t in _FIVE)
        for a, b in zip(raw_segment, raw_segment[1:], strict=False):
            prices.extend(round(a + (b - a) * n / 4, 4) for n in (1, 2, 3, 4))
    prices.extend((180, 178, 173, 174, 172, 171, 170, 169, 166, 165, 167, 169, 171))
    bars = template.bars[:start] + tuple(
        b.model_copy(update=dict(open=p, high=p, low=p, close=p))
        for b, p in zip(template.bars[start : start + len(prices)], prices, strict=True)
    )
    source = template.model_copy(
        update=dict(
            bars=bars,
            raw_bars=bars,
            as_of=bars[-1].end_at,
            provenance=template.provenance.model_copy(
                update=dict(
                    basis_date=bars[-1].session_date,
                    requested_end=bars[-1].session_date,
                )
            ),
        )
    )
    return source, tuple(boundaries)


def test_normal_wave2_uses_a_whole_horizontal_correction_not_a_standalone_triangle(tmp_path):
    source, boundaries = _wave2_triangle_tape()
    run = _native_period_brief(
        source, boundaries, scales=(0.035, 0.85, 2), anchor_index=boundaries[0]
    )

    def proof(brief):
        return tuple(
            (row, node)
            for row, node in _compounds_with_triangle(brief, boundaries, "WXY", "DOUBLE_THREE", "Y")
            if row.parent_wave_label == "2" and row.parent_evidence.pattern_type == "IMPULSE"
        )

    found = proof(run.brief)
    assert found, "the normal brief must retain the validated W2 -> WXY -> Y chain"
    for row, child in found:
        assert tuple(w.pivot.price for w in row.parent_evidence.waves[:3]) == (80, 112, 91)
        assert child.points[-1].bar_id == source.raw_bars[boundaries[-1]].bar_id
        assert all(leg.status == "VERIFIED" for leg in child.child_links)
    assert not any(
        other.status == "VERIFIED"
        and other.structure is not None
        and other.parent_wave_label == "2"
        and other.structure.nodes[0].pattern_type == "TRIANGLE"
        for other in run.brief.wave_relations
    )
    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    saved, _ = read_brief_report(archive)
    assert proof(saved) == found
    assert "浪 Y 为三角形" in (archive / "report.md").read_text()
