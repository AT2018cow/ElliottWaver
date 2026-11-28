"""The same native price proof has different permitted production parent slots."""

import pytest
from test_classical_b13_archive import b13_tape

from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.templates import ParentSlot
from elliottwaver.engine.zigzag import extract


@pytest.mark.parametrize("direction", (1, -1))
def test_same_native_wedge_is_proved_in_one_and_five_but_rejected_in_three(direction):
    source, indices = b13_tape()
    bars = source.bars
    if direction < 0:
        bars = tuple(
            b.model_copy(
                update=dict(
                    open=400 - b.open, high=400 - b.low, low=400 - b.high, close=400 - b.close
                )
            )
            for b in bars
        )
    atr = calculate(bars).atr
    scales = (0.04, 0.8, 3.5)
    zigzags = tuple(extract(bars, atr, scale, prefix_availability=True) for scale in scales)
    observed = {}
    for result in zigzags:
        for p in result.confirmed:
            observed.setdefault(p.index, p)
    assert all(i in observed for i in indices)
    left, right = (observed[index] for index in (indices[0], indices[-1]))

    def prove(pattern, number, *, ancestors=()):
        budget = SearchBudget(50000)
        case = match_interval(
            left,
            right,
            ("DIAGONAL",),
            bars,
            zigzags,
            as_of=source.as_of,
            depth=1,
            budget=budget,
            classical=True,
            raw_bars=bars,
            tick_size=0.01,
            parent_path=() if pattern is None else (*ancestors, ParentSlot(pattern, number)),
        )
        assert not budget.truncated
        return case

    for pattern, number, expected in (
        ("IMPULSE", 1, "LEADING"),
        ("ZIGZAG_ABC", 1, "LEADING"),
        ("IMPULSE", 5, "ENDING"),
        ("ZIGZAG_ABC", 3, "ENDING"),
        ("FLAT", 3, "ENDING"),
    ):
        case = prove(pattern, number)
        assert case.status == "VERIFIED"
        top, *descendants = case.structure.nodes
        assert top.diagonal_role == expected and top.diagonal_subdivision == "33333"
        assert tuple(p.pivot.index for p in top.points) == indices
        assert tuple(p.bar_id for p in top.points) == tuple(bars[i].bar_id for i in indices)
        nodes = {node.node_id: node for node in descendants}
        children = tuple(nodes[leg.child_node_id] for leg in top.child_links)
        assert len(children) == 5 and all(
            c.pattern_type == "ZIGZAG_ABC" and c.status == "VERIFIED" for c in children
        )
    for pattern, number in (
        ("IMPULSE", 2),
        ("IMPULSE", 3),
        ("IMPULSE", 4),
        ("ZIGZAG_ABC", 2),
        ("FLAT", 1),
        ("FLAT", 2),
        ("TRIANGLE", 3),
    ):
        rejected = prove(pattern, number)
        assert rejected.status == "REJECTED"
        assert "DIAGONAL_PARENT_ROLE" in (rejected.reason_code, *rejected.failed_rule_ids)
    unknown = prove(None, None)
    assert unknown.status == "PENDING" and unknown.reason_code == "DIAGONAL_PARENT_UNVERIFIED"

    # A valid direct C placement never overrides an earlier or developing
    # combination component. Check the actual interval search, not only the role lookup.
    for ancestor, c_parent, accepted in (
        (ParentSlot("WXY", 3, "DOUBLE_ZIGZAG"), "ZIGZAG_ABC", True),
        (ParentSlot("WXY", 3, "DOUBLE_THREE"), "FLAT", True),
        (ParentSlot("WXYXZ", 5, "TRIPLE_ZIGZAG"), "ZIGZAG_ABC", True),
        (ParentSlot("WXYXZ", 5, "TRIPLE_THREE"), "FLAT", True),
        (ParentSlot("WXY", 1, "DOUBLE_ZIGZAG"), "ZIGZAG_ABC", False),
        (ParentSlot("WXY", 3, "DOUBLE_THREE", "Y_DEVELOPING"), "FLAT", False),
        (ParentSlot("WXYXZ", 1, "TRIPLE_ZIGZAG"), "ZIGZAG_ABC", False),
        (ParentSlot("WXYXZ", 3, "TRIPLE_THREE"), "FLAT", False),
        (ParentSlot("WXYXZ", 5, "TRIPLE_ZIGZAG", "Z_DEVELOPING"), "ZIGZAG_ABC", False),
    ):
        case = prove(c_parent, 3, ancestors=(ancestor,))
        if accepted:
            assert case.status == "VERIFIED"
            assert case.structure.nodes[0].diagonal_role == "ENDING"
            assert tuple(p.index for p in case.points) == indices
        else:
            assert case.status == "REJECTED"
            assert "DIAGONAL_PARENT_ROLE" in (case.reason_code, *case.failed_rule_ids)
