"""Normal daily/weekly issuance of the exact final-component C ending diagonal."""

from datetime import timedelta

import pytest
from test_classical_diagonal_boundaries import _FIVE, _ZIGZAG
from test_compound_capacity import _THREE, _component, _segment
from test_period_compound_triangles import _TAIL
from test_period_triangle_thrust import _native_period_brief, period_triangle_tape

from elliottwaver.compound_grammar import COMPOUND_PROOF
from elliottwaver.engine.component_bounds import terminal_diagonal_spans
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.templates import ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

_CASES = {
    "double": ((135, 148, 117), "ZFE", "WXY", "DOUBLE_ZIGZAG", "Y"),
    "triple": ((133, 147, 126, 143, 112), "ZFZFE", "WXYXZ", "TRIPLE_ZIGZAG", "Z"),
    "last-flat": ((135, 148, 117), "ZFP", "WXY", "DOUBLE_THREE", "Y"),
}
_SCALES = (0.025, 0.85, 2)


def _ending_tape(case, *, mirror=False):
    prices, shapes, *_ = _CASES[case]
    turns = []

    def leg(seq, target, number):
        shape = shapes[number - 1]
        if shape not in {"E", "P"}:
            _component(seq, target, shape)
            return
        origin = len(seq) - 1
        start, change = seq[-1], target - seq[-1]
        a, b = (0.55, 0.35) if shape == "E" else (0.60, 0.03)
        _segment(seq, start + change * a, _FIVE if shape == "E" else _THREE)
        turns.append(len(seq) - 1 - origin)
        _segment(seq, start + change * b, _THREE)
        turns.append(len(seq) - 1 - origin)
        start = seq[-1]
        for j in (50, 28, 66, 45, 68):
            _segment(seq, start + (target - start) * j / 68, _ZIGZAG)
            turns.append(len(seq) - 1 - origin)

    source, bounds = period_triangle_tape(
        prices,
        triangle_leg_builder=leg,
        session_shift=1,
        mirror=mirror,
        tail=tuple(prices[-1] + x for x in _TAIL),
    )
    return source, bounds, tuple(bounds[-2] + offset for offset in turns)


def _exact_relations(brief, bounds, pattern, variant):
    for row in brief.wave_relations:
        if row.status != "VERIFIED" or row.structure is None:
            continue
        root = row.structure.nodes[0]
        if (
            root.pattern_type == pattern
            and root.variant == variant
            and tuple(p.pivot.index for p in root.points) == bounds
        ):
            yield row, root


@pytest.mark.parametrize("case", _CASES)
def test_normal_brief_archives_a_complete_compound_ending_in_a_c_diagonal(case, tmp_path):
    source, boundaries, turns = _ending_tape(case)
    levels, _, pattern, variant, label = _CASES[case]
    run = _native_period_brief(source, boundaries, scales=_SCALES)
    bounds = boundaries[3:]
    source_ids = tuple(source.raw_bars[i].bar_id for i in turns[1:])
    component_type = "FLAT" if case == "last-flat" else "ZIGZAG_ABC"

    def proof(brief):
        found = []
        for row, root in _exact_relations(brief, bounds, pattern, variant):
            nodes = {node.node_id: node for node in row.structure.nodes}
            final = root.child_links[-1]
            component = nodes[final.child_node_id]
            last = component.child_links[-1]
            ending = nodes[last.child_node_id]
            if not (
                ending.pattern_type == "DIAGONAL"
                and tuple(p.pivot.index for p in ending.points) == turns[1:]
            ):
                continue
            assert final.wave_label == label and last.wave_label == "C"
            assert component.pattern_type == component_type
            assert tuple(p.pivot.index for p in component.points) == (
                bounds[-2],
                *turns[:2],
                bounds[-1],
            )
            assert ending.diagonal_role == "ENDING" and ending.diagonal_subdivision == "33333"
            assert tuple(p.bar_id for p in ending.points) == source_ids
            assert (ending.points[0], ending.points[-1]) == component.points[-2:]
            assert tuple(p.pivot.price for p in root.points) == (160, *levels)
            assert all(
                nodes[leg.child_node_id].pattern_type == "ZIGZAG_ABC" for leg in ending.child_links
            )
            assert any(r.rule_id == COMPOUND_PROOF and r.status == "PASS" for r in root.rules)
            assert row.parent_evidence is not None
            assert last.relative_degree.known_at <= row.relative_degree.known_at <= brief.as_of
            found.append(row)
        return tuple(found)

    found = proof(run.brief)
    assert found, (
        "the normal day/week report must witness the exact component C, not just its outline"
    )
    if case == "triple":
        # The same endpoint set already has an ordinary (non-diagonal C)
        # partition under this parent. The new proof may not replace it.
        ordinary = {
            (row.weekly_scenario_id, row.weekly_point_ids)
            for row, _ in _exact_relations(run.brief, bounds, pattern, variant)
            if row.structure.terminal_compound_diagonal() is None
        }
        assert all((row.weekly_scenario_id, row.weekly_point_ids) in ordinary for row in found)
    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    saved, _ = read_brief_report(archive)
    assert proof(saved) == found
    for name in ("report.md", "index.html"):
        assert f"浪 {label}.C · 已证终结楔形（33333）" in (archive / name).read_text()


@pytest.mark.parametrize("mirror", (False, True), ids=("down", "up"))
def test_terminal_c_requires_complete_final_ancestors_and_available_endpoints(mirror):
    source, bounds, turns = _ending_tape("triple", mirror=mirror)
    request = AnalysisRequest(symbol="SPX", mode="FROZEN_DATA_REPLAY", as_of=source.as_of)
    bundle = prepare_bundle(request, source)
    atr = calculate(bundle.bars).atr
    scales = tuple(extract(bundle.bars, atr, scale, prefix_availability=True) for scale in _SCALES)
    points = {p.index: p for layer in reversed(scales) for p in layer.confirmed}
    left, right = (points[i] for i in (bounds[-2], bounds[-1]))

    def check(path, *, cutoff=request.as_of, limit=250):
        return match_interval(
            left,
            right,
            ("ZIGZAG_ABC",),
            bundle.bars,
            scales,
            as_of=cutoff,
            depth=2,
            budget=SearchBudget(limit),
            classical=True,
            raw_bars=bundle.raw_bars,
            parent_path=path,
            terminal_diagonal=True,
        )

    final = ParentSlot("WXYXZ", 5, "TRIPLE_ZIGZAG")
    assert check((final,)).status == "VERIFIED"
    assert tuple(p.index for p in check((final,)).points) == (bounds[-2], *turns[:2], bounds[-1])
    for path in (
        (ParentSlot("WXY", 1, "DOUBLE_ZIGZAG"),),
        (ParentSlot("WXYXZ", 3, "TRIPLE_ZIGZAG"),),
        (ParentSlot("WXYXZ", 5, "TRIPLE_ZIGZAG", "Z_DEVELOPING"),),
        (ParentSlot("WXYXZ", 1, "TRIPLE_ZIGZAG"), ParentSlot("WXY", 3, "DOUBLE_ZIGZAG")),
    ):
        result = check(path)
        assert result.status == "REJECTED" and result.failed_rule_ids == ("DIAGONAL_PARENT_ROLE",)
    assert (
        check((final,), cutoff=right.confirmed_at - timedelta(seconds=1)).reason_code
        == "UNCONFIRMED_BOUNDARY"
    )
    assert check((final,), limit=0).search_limited


def test_ending_c_span_keeps_earlier_components_and_five_real_zigzags():
    assert terminal_diagonal_spans("ZIGZAG_ABC") == (5, 3, 5 * 13)
    assert terminal_diagonal_spans("FLAT") == (3, 3, 5 * 13)
    assert terminal_diagonal_spans("WXY") == (11, 11, 71)
    assert terminal_diagonal_spans("WXYXZ") == (11, 11, 11, 11, 71)
