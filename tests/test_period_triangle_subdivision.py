"""Classical triangle partitions discovered and issued through unmodified services."""

import pytest
from test_compound_capacity import _component
from test_period_triangle_thrust import _native_period_brief, period_triangle_tape

from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

_NESTED_OUTER = {
    3: (200, 125, 167, 143, 158),
    4: (180, 115, 175, 135, 151),
    5: (185, 115, 179, 120, 145),
}


def _multiple_c(prices, target, number):
    if number == 3:
        start = prices[-1]
        for ratio in (0.5, -0.08, 1):
            _component(prices, start + (target - start) * ratio, "Z")
    else:
        _component(prices, target, "Z")


def _proved_wave4_rows(brief, ends):
    return tuple(
        row
        for row in brief.wave_relations
        if row.parent_wave_label == "4"
        and row.status == "VERIFIED"
        and row.relative_degree is not None
        and row.wave4_triangle_root() is not None
        and tuple(point.pivot.index for point in row.structure.nodes[0].points) == ends[3:]
    )


def _nested_tape(leg_number, session_shift, mirror=False):
    def leg(prices, target, number):
        _component(prices, target, "T" if number == leg_number else "Z")

    ordered = tuple(round(160 - 0.42 * (price - 100), 2) for price in _NESTED_OUTER[leg_number])
    tail = tuple(
        ordered[-1] + move
        for move in (
            2,
            5,
            7,
            11,
            18,
            23,
            28,
            32,
            33,
            34,
            36,
            37,
            38,
            39,
            40,
            38,
            37,
            36,
            34,
            33,
            32,
            33,
            35,
            37,
            39,
            41,
        )
    )
    return period_triangle_tape(
        ordered, triangle_leg_builder=leg, session_shift=session_shift, mirror=mirror, tail=tail
    )


@pytest.mark.parametrize("mirror", (False, True), ids=("up-parent", "down-parent"))
def test_standard_brief_issues_a_triangle_with_exactly_one_double_zigzag(mirror, tmp_path):
    source, ends = period_triangle_tape(
        (120, 152.5, 122.5, 142.5, 134.5),
        triangle_leg_builder=_multiple_c,
        session_shift=1,
        mirror=mirror,
    )
    run = _native_period_brief(source, ends, scales=(0.05, 0.85, 2.0))
    rows = _proved_wave4_rows(run.brief, ends)
    assert rows, "the original OHLC did not produce the validated parent/child partition"
    expected = (152.5, 137.5, 154.9, 122.5)
    if mirror:
        expected = tuple(350 - price for price in expected)
    for row in rows:
        root = row.wave4_triangle_root()
        assert root.variant == "CONTRACTING_TRIANGLE"
        assert row.parent_evidence.direction == ("DOWN" if mirror else "UP")
        children = {node.node_id: node for node in row.structure.nodes}
        nodes = tuple(children[leg.child_node_id] for leg in root.child_links)
        assert all(leg.relative_degree is not None for leg in root.child_links)
        assert all(node.status == "VERIFIED" for node in nodes)
        assert tuple(node.pattern_type for node in nodes) == (
            "ZIGZAG_ABC",
            "ZIGZAG_ABC",
            "WXY",
            "ZIGZAG_ABC",
            "ZIGZAG_ABC",
        )
        branch = nodes[2]
        assert branch.variant == "DOUBLE_ZIGZAG"
        assert tuple(point.pivot.price for point in branch.points) == pytest.approx(expected)
        assert tuple(point.bar_id for point in branch.points) == tuple(
            source.raw_bars[index].bar_id
            for index in (ends[5], ends[5] + 13, ends[5] + 26, ends[6])
        )
    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    saved, _ = read_brief_report(archive)
    assert _proved_wave4_rows(saved, ends) == rows
    assert all(
        "三角形已证五腿 · 四条单锯齿，浪 C 为双锯齿 WXY" in (archive / name).read_text()
        for name in ("report.md", "index.html")
    )


@pytest.mark.parametrize("leg_number", (3, 4, 5), ids=("nested-c", "nested-d", "nested-e"))
def test_standard_brief_keeps_a_nine_part_nested_interpretation(leg_number, tmp_path):
    source, ends = _nested_tape(leg_number, 1)
    run = _native_period_brief(source, ends, scales=(0.05, 0.85, 2.0))
    label = "ABCDE"[leg_number - 1]

    ordinary_parents = set()
    if leg_number != 5:
        early_end = ends[5] + 39 if leg_number == 3 else ends[6]
        ordinary = (*ends[3:6], early_end, early_end + 13, ends[-1])
        ordinary_parents = {
            (row.weekly_scenario_id, row.weekly_point_ids)
            for row in run.brief.wave_relations
            if row.wave4_triangle_root() is not None
            and tuple(point.pivot.index for point in row.wave4_triangle_root().points) == ordinary
        }
        assert ordinary_parents, "the earlier ordinary interpretation must still be present"

    def proof(brief):
        for row in _proved_wave4_rows(brief, ends):
            root = row.wave4_triangle_root()
            for evidence in root.nested_triangle_alternatives:
                if evidence.leg_number == leg_number:
                    return row, evidence.tree.nodes[0], evidence.known_at
            identified = root.child_links[leg_number - 1].child_node_id
            for sub in row.structure.nodes:
                if sub.node_id == identified and sub.pattern_type == "TRIANGLE":
                    return row, sub, max(link.relative_degree.known_at for link in root.child_links)
        pytest.fail(f"missing the exact, verified {label} nesting in the normal brief")

    row, sub, own_known = proof(run.brief)
    if leg_number != 5:
        assert (row.weekly_scenario_id, row.weekly_point_ids) in ordinary_parents
    root = row.wave4_triangle_root()
    left, right = root.points[leg_number - 1 : leg_number + 1]
    ordered = tuple(range(left.pivot.index, right.pivot.index + 1, 13))
    assert (sub.points[0], sub.points[-1]) == (left, right)
    assert tuple(point.bar_id for point in sub.points) == tuple(
        source.raw_bars[index].bar_id for index in ordered
    )
    assert own_known < row.relative_degree.known_at <= run.brief.as_of
    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    saved, _ = read_brief_report(archive)
    assert proof(saved) == (row, sub, own_known)
    first_known = max(own_known, row.relative_degree.known_at)
    for name in ("report.md", "index.html"):
        lines = (archive / name).read_text().splitlines()
        assert any(
            f"浪 {label} 嵌套三角形" in line
            and "展开为 9 段" in line
            and first_known.isoformat() in line
            for line in lines
        )
