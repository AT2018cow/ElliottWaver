"""Known label sequences for extending a count, independent of template search."""

from types import SimpleNamespace as NS

import pytest

from elliottwaver.engine.current_wave import Extensions, representatives


def count(name, pattern, stage, labels, *, start=0, scale=1.4, parent=None, status="PENDING"):
    points = []
    for i in range(len(labels) + 1):
        pos = start + i
        developing = i == len(labels) and stage != "COMPLETE"
        points.append(
            NS(
                bar_id=f"bar{pos}",
                raw_confirmation_bar_id=None if developing else f"confirm{pos}",
                pivot=NS(
                    state="DEVELOPING" if developing else "CONFIRMED",
                    kind="LOW" if pos % 2 == 0 else "HIGH",
                    price=100 + pos,
                    index=pos,
                    scale=scale,
                ),
            )
        )
    node = NS(
        node_id=name,
        points=points,
        child_links=[NS(wave_label=x, status="VERIFIED", child_node_id=None) for x in labels],
        pattern_type=pattern,
        stage=stage,
        status=status,
        variant=None,
        direction="UP",
        diagonal_geometry=None,
        diagonal_role=None,
        diagonal_subdivision=None,
        fifth_ending=None,
    )
    opts = (
        ()
        if not parent
        else (
            NS(
                status="VERIFIED",
                relation="EXACT_LEG",
                parent_key=parent[0],
                parent_pattern="IMPULSE",
                leg_number=parent[1],
                parent_direction="UP",
                diagonal_role=None,
            ),
        )
    )
    return NS(
        scenario_id=name,
        stage=stage,
        pattern_type=pattern,
        pattern_direction="UP",
        discovered_scales=(scale,),
        parent_options=opts,
        structure=NS(version="classical_structure_v1", root_id=name, nodes=(node,)),
    )


@pytest.mark.parametrize(
    "pattern,stage,labels,following,following_labels",
    [
        ("IMPULSE", "W3_DEVELOPING", "123", "W4_DEVELOPING", "1234"),
        ("IMPULSE", "W5_DEVELOPING", "12345", "COMPLETE", "12345"),
        ("ZIGZAG_ABC", "C_DEVELOPING", "ABC", "COMPLETE", "ABC"),
        ("FLAT", "C_DEVELOPING", "ABC", "COMPLETE", "ABC"),
        ("WXY", "X_DEVELOPING", "WX", "Y_DEVELOPING", "WXY"),
        (
            "WXYXZ",
            "X2_DEVELOPING",
            ("W", "X1", "Y", "X2"),
            "Z_DEVELOPING",
            ("W", "X1", "Y", "X2", "Z"),
        ),
    ],
)
def test_extensions_require_the_right_closed_leg_and_every_shared_witness(
    pattern, stage, labels, following, following_labels
):
    original = count("original", pattern, stage, labels)

    def after(key, **kw):
        return count(key, pattern, following, following_labels, **kw)

    changed = after("witness")
    changed.structure.nodes[0].points[1].raw_confirmation_bar_id = "other"
    pending = after("pending")
    pending.structure.nodes[0].child_links[len(labels) - 1].status = "PENDING"
    wrong = after("wrong")
    wrong.structure.nodes[0].child_links[0].wave_label = "other"
    candidates = [
        after("yes"),
        after("another"),
        changed,
        pending,
        wrong,
        after("degree", scale=3.8),
        after("parent", parent=("key", 2)),
    ]
    assert Extensions(candidates, lambda pt: True).successors(original) == ("yes", "another")
    assert Extensions(candidates, lambda pt: False).successors(original) == ()


def test_completed_abc_requires_an_adjacent_verified_leg_in_the_same_parent():
    original = count("old", "ZIGZAG_ABC", "COMPLETE", "ABC", parent=("tree", 2))
    candidates = [
        count(str(i), "IMPULSE", "COMPLETE", "12345", start=3, status="VERIFIED", parent=p)
        for i, p in enumerate([None, ("tree", 2), ("tree", 3), ("tree", 4), ("other", 3)])
    ]
    assert Extensions(candidates, lambda pt: True).successors(original) == ("2",)


def test_unavailable_or_far_alternative_cannot_replace_exited_primary():
    rows = [NS(tier="ENDED", near=True), NS(tier="OBSERVABLE", near=False)]
    for group in ([], rows):
        for n in (5, 20):
            h = representatives(group, n, False)
            assert h.direction == "UNKNOWN" and h.representatives == ()


def test_same_parent_label_does_not_allow_different_parent_or_unverified_prefix():
    first = count("first", "ZIGZAG_ABC", "C_DEVELOPING", "ABC", parent=("x", 2))
    candidates = [
        count(key, "ZIGZAG_ABC", "COMPLETE", "ABC", parent=(key, 2)) for key in ("x", "y")
    ]
    assert Extensions(candidates, lambda p: True).successors(first) == ("x",)
    assert not Extensions(candidates, lambda p: p.bar_id != "bar1").successors(first)


def test_successor_does_not_skip_confirmed_swing():
    old = count("a", "WXY", "X_DEVELOPING", "WX")
    new = count("b", "WXY", "Y_DEVELOPING", "WXY")
    points = new.structure.nodes[0].points
    tape = NS(confirmed=[p.pivot for p in points[:3]])
    before = Extensions([new], lambda p: True, [tape])
    assert before.through(old, before.successors(old)) == 2
    points[2].pivot.index = 4
    assert not before.successors(old)


def test_complete_triangle_reprojected_independently_of_display(monkeypatch):
    from elliottwaver import wave_review

    row = NS(scenario_id="t", pattern_type="TRIANGLE", stage="COMPLETE")
    monkeypatch.setattr(wave_review, "WaveCharacterTape", lambda *_: True)
    monkeypatch.setattr(wave_review, "build_classical_guidance", lambda *a, **kw: kw["as_of"])
    monkeypatch.setattr(wave_review, "project_completed_triangle", lambda guidance, *a: guidance)
    for original in ({}, {"t": "display-only"}):
        context = NS(ranked_before_display=(row,), projections=original.copy())
        projections = wave_review.projections_for_pool(
            context,
            NS(bars=[], instrument=NS(tick_size=0.01), provenance=NS(price_coordinate_id="x")),
            NS(knowledge_cutoff=7, as_of=6, mode="FROZEN_DATA_REPLAY", timeframe="1d"),
            NS(classical_guidance=NS(disabled=())),
            None,
        )
        assert projections == {"t": 7}
        assert context.projections == original
