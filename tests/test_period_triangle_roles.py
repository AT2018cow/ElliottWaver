"""Normal day/week issuance of a fully observed B-leg triangle."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_classical_motive_boundaries import _source
from test_compound_capacity import _FIVE, _component

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.engine.classical_guidance import attach_period_b_triangle_ratios
from elliottwaver.schemas.market import Bar
from elliottwaver.schemas.wave import WaveRelation
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

_TAPES = {
    "zigzag": ((112, 137, 117, 133, 123), 159, "ZIGZAG_ABC", "ORDINARY"),
    "running": ((110, 143, 114, 135, 126), 159, "ZIGZAG_ABC", "RUNNING"),
    "flat": ((100.6, 135, 101.7, 127, 103.2), 160, "FLAT", "ORDINARY"),
}


def _b_triangle_tape(case):
    levels, end, pattern, form = _TAPES[case]
    prices = [100, 100.06]

    def move(target, corrective=False):
        path = [prices[-1]]
        if corrective:
            _component(path, target, "Z")
        else:
            width = target - path[0]
            path.extend(round(path[0] + width * step, 2) for step in _FIVE)
        for previous, value in zip(path, path[1:], strict=False):
            prices.extend(round(previous + (value - previous) * n / 3, 4) for n in (1, 2, 3))

    move(140, corrective=pattern == "FLAT")
    marks = [len(prices) - 1]
    for target in levels:
        _component(prices, target, "Z")
        marks.append(len(prices) - 1)
    move(end)
    prices.extend(end - offset for offset in (2, 4, 6, 9, 11, 8, 6, 7, 9, 11, 12))
    source, req, _, indices = _source(prices, 1, exact_calendar=True)
    start = source.bars[0].session_date
    sessions = load_calendar(
        source.instrument, start - timedelta(days=270), start - timedelta(days=1)
    ).sessions
    warm = tuple(
        Bar(
            start_at=s.open_at,
            end_at=s.close_at,
            session_date=s.date,
            observed_at=s.close_at,
            open=105,
            high=105,
            low=105,
            close=105,
            volume=100,
        )
        for s in sessions
        if s.date < start
    )
    bars = (*warm, *source.bars)
    source = source.model_copy(
        update={
            "bars": bars,
            "raw_bars": bars,
            "sessions": (*(r.session_date for r in warm), *source.sessions),
        }
    )
    ends = tuple(len(warm) + indices[n] for n in marks)
    req = req.model_copy(update={"anchor": bars[ends[0]].session_date})
    settings = Settings(
        analysis=dict(
            engine_profile="classical_v1",
            scales=(0.045, 0.85, 2),
            top_k=20,
            max_anchors=6,
            min_anchor_bars=6,
        ),
        search=dict(max_expansions=36_000, max_subwave_depth=1, max_bridge_intervals=5),
        scoring=dict(min_quality=0, min_coverage=0, unclear_below=0),
    )
    return source, req, settings, ends, pattern, form


@pytest.mark.parametrize("case", _TAPES)
def test_day_week_brief_keeps_exact_triangle_inside_b_even_if_weekly_parent_is_not_ranked(
    case, tmp_path
):
    source, req, settings, ends, pattern, form = _b_triangle_tape(case)
    run = build_brief(req, source, settings, include_weekly=True, check_windows=False)

    def included(brief):
        return tuple(
            r
            for r in brief.wave_relations
            if (root := r.owned_triangle_root()) is not None
            and tuple(p.pivot.index for p in root.points) == ends
            and r.parent_evidence.pattern_type == pattern
        )

    rows = included(run.brief)
    assert rows, "the proved B-leg triangle was not retained in the normal brief"
    assert all(
        r.weekly_scenario_id not in {s.scenario_id for s in run.weekly_result.scenarios}
        for r in rows
    )
    for r in rows:
        root = r.owned_triangle_root()
        assert r.parent_wave_label == "B" and r.classical_guidance is None
        assert r.relative_degree.known_at <= req.as_of
        assert (root.variant, root.triangle_course.form) == ("CONTRACTING_TRIANGLE", form)
        assert all(leg.status == "VERIFIED" for leg in root.child_links)
        assert tuple(p.bar_id for p in root.points) == tuple(
            source.raw_bars[i].bar_id for i in ends
        )
        assert any(
            other.weekly_scenario_id == r.weekly_scenario_id
            and other.weekly_point_ids == r.weekly_point_ids
            and other.status == "VERIFIED"
            and other.structure is not None
            and other.structure.nodes[0].pattern_type != "TRIANGLE"
            for other in run.brief.wave_relations
        )
        if pattern == "FLAT":
            assert r.triangle_b_retracement is None
        else:
            reference = r.triangle_b_retracement
            expected_move, band = (17, (0.38, 0.50)) if case == "zigzag" else (14, (0.10, 0.40))
            # The weekly search found its own preceding 96 origin rather than
            # 100 from a different daily interpretation. Don't mix the counts.
            assert tuple(w.pivot.price for w in r.parent_evidence.waves[:2]) == (96, 140)
            assert (reference.numerator, reference.denominator, reference.value) == (
                expected_move,
                44,
                expected_move / 44,
            )
            assert reference.form == form and reference.expected_band == band
            assert reference.parent_bar_ids == tuple(
                w.pivot.extreme_bar_id for w in r.parent_evidence.waves[:3]
            )
            assert reference.triangle_bar_ids == tuple(source.raw_bars[i].bar_id for i in ends)
            assert reference.known_at >= max(
                r.relative_degree.known_at, root.triangle_course.classified_at
            )
            (early,) = attach_period_b_triangle_ratios(
                (r,), as_of=reference.known_at - timedelta(seconds=1)
            )
            assert early.triangle_b_retracement is None
            assert attach_period_b_triangle_ratios((early,), as_of=reference.known_at) == (r,)
            different_basis = early.model_copy(
                update={
                    "parent_evidence": early.parent_evidence.model_copy(
                        update={"price_coordinate_id": "different"}
                    )
                }
            )
            assert attach_period_b_triangle_ratios((different_basis,), as_of=req.as_of) == (
                different_basis,
            )
            changed = r.model_dump(mode="json")
            changed["triangle_b_retracement"]["value"] = 0.99
            with pytest.raises(ValidationError, match="own verified triangle and parent endpoints"):
                WaveRelation.model_validate(changed)
    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    saved, _ = read_brief_report(archive)
    assert included(saved) == rows
    heading = "顺势收敛三角形" if form == "RUNNING" else "收敛三角形"
    for name in ("report.md", "index.html"):
        text = (archive / name).read_text()
        assert heading in text
        if case == "zigzag":
            assert "锯齿 B 为已证普通三角形 · 实际回撤 38.64% · 常见带 38%–50%" in text
        elif case == "running":
            assert "锯齿 B 为已证顺势三角形 · 实际回撤 31.82% · 常见带 10%–40%" in text

    forged = rows[0].model_dump(mode="json")
    forged["parent_evidence"].update(pattern_type="IMPULSE", variant=None)
    for number, wave in enumerate(forged["parent_evidence"]["waves"]):
        wave["label"] = str(number)
    forged["parent_wave_label"] = "2"
    with pytest.raises(ValidationError, match="exact legal parent role"):
        WaveRelation.model_validate(forged)
