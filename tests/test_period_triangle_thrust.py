"""Native weekly discovery of a proved daily triangle outside the root cards."""

from datetime import timedelta

import pytest
from pydantic import ValidationError

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_brief
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.classical_guidance import (
    attach_period_triangle_thrust,
    attach_period_wave_multiples,
)
from elliottwaver.engine.projector import project_completed_triangle
from elliottwaver.schemas.market import AnalysisRequest, Bar
from elliottwaver.schemas.wave import WaveRelation
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report


def period_triangle_tape(
    triangle_prices=(130, 147, 135, 144, 138),
    *,
    mirror=False,
    session_shift=0,
    tail=None,
    triangle_leg_builder=None,
):
    base = demo_bundle("SPX")
    early = base.bars[0].session_date
    calendar = load_calendar(
        base.instrument, early - timedelta(days=470), early - timedelta(days=1)
    )
    warmup = tuple(
        Bar(
            start_at=s.open_at,
            end_at=s.close_at,
            observed_at=s.close_at,
            session_date=s.date,
            open=87,
            high=87,
            low=87,
            close=87,
            volume=100,
        )
        for s in calendar.sessions
        if s.date < early
    )
    prices = [87.0] * (87 + session_shift) + [86, 83, 80]
    five = (0.29, 0.12, 0.75, 0.49, 1)
    three = (
        *(0.55 * p for p in five),
        *(0.55 - 0.2 * p for p in (0.55, 0.31, 1)),
        *(0.35 + 0.65 * p for p in five),
    )
    ends = [len(warmup) + len(prices) - 1]
    for price, fractions, stretch in (
        (112, five, 4),
        (95, three, 2),
        (160, five, 4),
        *((p, three, 1) for p in triangle_prices if triangle_leg_builder is None),
    ):
        origin = prices[-1]
        for f in fractions:
            end = round(origin + (price - origin) * f, 2)
            start = prices[-1]
            prices.extend(
                round(start + (end - start) * k / stretch, 4) for k in range(1, stretch + 1)
            )
        ends.append(len(warmup) + len(prices) - 1)
    if triangle_leg_builder is not None:
        for number, price in enumerate(triangle_prices, 1):
            triangle_leg_builder(prices, price, number)
            ends.append(len(warmup) + len(prices) - 1)
    prices.extend(
        (
            140,
            143,
            145,
            149,
            156,
            161,
            166,
            170,
            171,
            172,
            174,
            175,
            176,
            177,
            178,
            176,
            175,
            174,
            172,
            171,
            170,
            171,
            173,
            175,
            177,
            179,
        )
        if tail is None
        else tail
    )
    templates, sessions = base.bars, base.sessions
    if len(prices) > len(templates):
        last = templates[-1].session_date
        extra = tuple(
            session
            for session in load_calendar(
                base.instrument,
                last + timedelta(days=1),
                last + timedelta(days=3 * (len(prices) - len(templates) + 15)),
            ).sessions
            if session.date > last
        )
        templates += tuple(
            templates[-1].model_copy(
                update={
                    "session_date": session.date,
                    "start_at": session.open_at,
                    "end_at": session.close_at,
                    "available_at": session.close_at,
                }
            )
            for session in extra
        )
        sessions = (*sessions[: len(base.bars)], *(session.date for session in extra))
    bars = warmup + tuple(
        bar.model_copy(update=dict(open=p, high=p, low=p, close=p, observed_at=bar.end_at))
        for bar, p in zip(templates[: len(prices)], prices, strict=True)
    )
    if mirror:
        bars = tuple(
            bar.model_copy(
                update={
                    name: round(350 - bar.close, 4) for name in ("open", "high", "low", "close")
                }
            )
            for bar in bars
        )
    source = base.model_copy(
        update={
            "bars": bars,
            "raw_bars": bars,
            "as_of": bars[-1].end_at,
            "sessions": (
                *[bar.session_date for bar in bars],
                *[date for date in sessions if date > bars[-1].session_date],
            ),
            "provenance": base.provenance.model_copy(
                update={
                    "basis_date": bars[-1].session_date,
                    "requested_end": bars[-1].session_date,
                }
            ),
        }
    )
    return source, tuple(ends)


def _native_period_brief(source, ends, *, scales=(0.12, 0.85, 2.0), anchor_index=None):
    config = Settings(
        analysis=dict(
            engine_profile="classical_v1",
            scales=scales,
            top_k=20,
            max_anchors=6,
            min_anchor_bars=6,
        ),
        search=dict(max_expansions=50_000, max_subwave_depth=1, max_bridge_intervals=5),
        scoring=dict(min_quality=0, min_coverage=0, unclear_below=0),
    )
    request = AnalysisRequest(
        symbol="SPX",
        mode="FROZEN_DATA_REPLAY",
        as_of=source.as_of,
        anchor=source.bars[ends[3] if anchor_index is None else anchor_index].session_date,
    )
    return build_brief(request, source, config, include_weekly=True, check_windows=False)


@pytest.fixture(scope="module")
def automatic():
    source, ends = period_triangle_tape()
    return _native_period_brief(source, ends), ends


def _proved(brief, ends):
    (row,) = (
        row
        for row in brief.wave_relations
        if row.classical_guidance is not None
        and row.classical_guidance.triangle_thrust is not None
        and tuple(p.pivot.index for p in row.structure.nodes[0].points) == ends[3:]
    )
    return row


@pytest.mark.parametrize("mirrored", (False, True))
def test_barrier_geometry_is_discovered_at_its_legal_weekly_parent_and_issued(mirrored, tmp_path):
    source, ends = period_triangle_tape((130, 150, 134, 150, 138), mirror=mirrored)
    run = _native_period_brief(source, ends)

    def barrier(brief):
        return tuple(
            row
            for row in brief.wave_relations
            if row.status == "VERIFIED"
            and row.parent_wave_label == "4"
            and row.structure is not None
            and row.structure.nodes[0].variant == "BARRIER_TRIANGLE"
            and tuple(point.pivot.index for point in row.structure.nodes[0].points) == ends[3:]
        )

    relations = barrier(run.brief)
    assert relations and len({row.guidance_owner for row in relations}) == len(relations)
    for relation in relations:
        assert relation.parent_evidence.pattern_type == "IMPULSE"
        root = relation.structure.nodes[0]
        assert root.triangle_course.form == "ORDINARY"
        assert root.triangle_course.b_bar_id == run.prepared.raw_bars[ends[-4]].bar_id
        assert root.direction == ("UP" if mirrored else "DOWN")
        net = next(rule for rule in root.rules if rule.rule_id == "TRIANGLE_NET_RETRACEMENT")
        assert net.status == "PASS"
        assert net.evidence_bar_ids == tuple(run.prepared.raw_bars[ends[i]].bar_id for i in (3, -1))
        assert [r.ratio for r in relation.ratio_multiples] == [16 / 30, 16 / 20, 12 / 16]
        assert all(r.references == (0.618,) for r in relation.ratio_multiples)
    archive = publish_brief(run, tmp_path, formats=("html", "md"))
    saved, result = read_brief_report(archive)
    assert barrier(saved) == relations and result.result_digest == run.result.result_digest
    for artifact in ("report.md", "index.html"):
        assert "阻挡三角形" in (archive / artifact).read_text()
        assert "三角形 C / A · 点数实测 0.533" in (archive / artifact).read_text()


@pytest.mark.parametrize("mirrored", (False, True))
@pytest.mark.parametrize(
    ("prices", "variant", "form", "title"),
    (
        ((130, 160.01, 133, 152, 138), "CONTRACTING_TRIANGLE", "RUNNING", "顺势收敛三角形"),
        ((140, 161, 135, 162, 130), "EXPANDING_TRIANGLE", "UNDETERMINED", "扩散三角形"),
    ),
    ids=("running", "expanding"),
)
def test_orthodox_wave4_triangles_are_issued_even_if_their_parent_or_child_is_not_ranked(
    mirrored, prices, variant, form, title, tmp_path
):
    source, ends = period_triangle_tape(prices, mirror=mirrored)
    run = _native_period_brief(source, ends)

    def exact_rows(brief):
        return tuple(
            row
            for row in brief.wave_relations
            if row.status == "VERIFIED"
            and row.structure is not None
            and row.parent_wave_label == "4"
            and row.structure.nodes[0].variant == variant
            and tuple(point.pivot.index for point in row.structure.nodes[0].points) == ends[3:]
        )

    related = exact_rows(run.brief)
    assert related, "a valid aligned wave-4 proof is missing from the issued brief"
    visible = {s.scenario_id for s in run.weekly_result.scenarios}
    if variant == "EXPANDING_TRIANGLE":
        assert all(r.weekly_scenario_id not in visible for r in related)
    for row in related:
        root = row.structure.nodes[0]
        course = root.triangle_course
        assert row.parent_evidence.pattern_type == "IMPULSE"
        assert row.parent_evidence.waves[4].label == "4"
        assert course.b_beyond_origin and course.form == form
        assert course.b_bar_id == run.prepared.raw_bars[ends[5]].bar_id
        ratios = row.ratio_multiples
        assert [r.method for r in ratios] == [
            "triangle_c_vs_a",
            "triangle_d_vs_b",
            "triangle_e_vs_c",
        ]
        q0, a, b, c, d, e = (160, *prices)
        assert [r.ratio for r in ratios] == pytest.approx(
            [(b - c) / (q0 - a), (d - c) / (b - a), (d - e) / (b - c)]
        )
        assert all(
            r.references == ((1.618,) if variant == "EXPANDING_TRIANGLE" else (0.618,))
            for r in ratios
        )
        if variant == "EXPANDING_TRIANGLE":
            assert course.classified_at is None
            # The stock-index wave-4 thrust is a conditional reference even
            # here; not being a running triangle must not suppress it.
            thrust = row.classical_guidance.triangle_thrust
            width = max(prices) - min(prices)
            expected = 350 - (prices[-1] + width) if mirrored else prices[-1] + width
            assert (
                thrust.reference_price == expected
                and thrust.parent_relation_key == row.guidance_owner
            )
        else:
            assert course.classified_at is not None

    archive = publish_brief(run, tmp_path, formats=("html", "md"))
    saved, result = read_brief_report(archive)
    assert exact_rows(saved) == related and result.result_digest == run.result.result_digest
    for artifact in ("report.md", "index.html"):
        text = (archive / artifact).read_text()
        assert title in text and "同栏轨宽" in text
        assert "三角形 E / C" in text
        if variant == "EXPANDING_TRIANGLE":
            assert "扩散腿对前腿" in text and "仅供参考，不作淘汰" in text
    row = related[0]
    (too_early,) = attach_period_wave_multiples(
        (row,),
        run.prepared,
        as_of=row.relative_degree.known_at - timedelta(microseconds=1),
        live=False,
    )
    assert not too_early.ratio_multiples
    invalid = row.model_dump(mode="json")
    invalid["ratio_multiples"][0]["references"] = [0.5]
    with pytest.raises(ValidationError, match="registered ratios"):
        WaveRelation.model_validate(invalid)


def test_wave4_triangle_is_native_alternative_on_a_weekly_parent_not_a_new_index_plan(
    automatic, tmp_path, capsys
):
    run, ends = automatic
    assert run.weekly_result.status == "OK"
    assert run.result.status == "SEARCH_LIMITED"
    row = _proved(run.brief, ends)
    assert row.status == "VERIFIED" and row.daily_scenario_id is None
    assert row.parent_evidence.direction == "UP"
    assert any(
        item.weekly_scenario_id == row.weekly_scenario_id
        and item.weekly_point_ids == row.weekly_point_ids
        and item.status == "VERIFIED"
        and item.structure.nodes[0].pattern_type == "ZIGZAG_ABC"
        and item.classical_guidance is None
        for item in run.brief.wave_relations
        if item.structure is not None
    )
    thrust = row.classical_guidance.triangle_thrust
    assert thrust.reference_price == 155 and thrust.anchor.price == 138
    assert thrust.state == "EXPIRED"
    assert thrust.parent_relation_key == row.guidance_owner
    assert thrust.child_node_id == row.structure.root_id
    first, touch, extension = thrust.events
    assert [e.kind for e in thrust.events] == ["BREAKOUT", "REFERENCE_TOUCH", "EXTENSION_CLOSE"]
    assert first.threshold == pytest.approx(
        147 + (144 - 147) * (ends[-1] + 2 - ends[5]) / (ends[7] - ends[5])
    )
    assert [e.bar_id for e in thrust.events] == [
        run.prepared.raw_bars[i].bar_id for i in (ends[-1] + 2, ends[-1] + 5, ends[-1] + 5)
    ]
    assert first.observed_price == 143 and touch.observed_price == extension.observed_price == 156
    assert first.bar_end_at < row.relative_degree.known_at
    assert all(event.known_at >= row.relative_degree.known_at for event in thrust.events)
    assert not project_completed_triangle(
        row.classical_guidance,
        run.prepared.bars,
        thrust.coordinate_id,
        run.brief.as_of,
        run.prepared.instrument.tick_size,
        run.brief.timeframe,
    ).conditions

    archive = publish_brief(run, tmp_path, formats=("html", "md"))
    saved, result = read_brief_report(archive)
    assert _proved(saved, ends) == row
    assert [card.conditions for card in saved.cards] == [
        card.conditions for card in run.brief.cards
    ]
    render_brief(saved, result)
    for text in (
        capsys.readouterr().out,
        (archive / "report.md").read_text(),
        (archive / "index.html").read_text(),
    ):
        assert "浪4三角形短推" in text and "收盘越过短推参考" in text


def test_cross_period_thrust_cannot_be_moved_forward_or_transplanted(automatic):
    run, ends = automatic
    selected = _proved(run.brief, ends)
    raw = selected.model_dump(mode="json")
    raw["weekly_scenario_id"] = "different-parent"
    with pytest.raises(ValidationError, match="certified cross-period wave-4 proof"):
        WaveRelation.model_validate(raw)
    early = selected.relative_degree.known_at - timedelta(seconds=1)
    (not_yet,) = attach_period_triangle_thrust((selected,), run.prepared, as_of=early, live=False)
    assert not_yet.classical_guidance is None
    known = selected.relative_degree.known_at
    (first_visible,) = attach_period_triangle_thrust(
        (selected,), run.prepared, as_of=known, live=False
    )
    observed = first_visible.classical_guidance.triangle_thrust
    assert observed.state == "EXTENSION_POSSIBLE"
    assert observed.events == selected.classical_guidance.triangle_thrust.events
    (linear_only,) = attach_period_triangle_thrust(
        (selected,), run.prepared, as_of=known, live=False, include_log=False
    )
    assert tuple(row.axis for row in linear_only.classical_guidance.channels) == ("LINEAR",)
    assert linear_only.classical_guidance.triangle_thrust == observed
    assert linear_only.classical_guidance.targets == first_visible.classical_guidance.targets
    assert WaveRelation.model_validate_json(linear_only.model_dump_json()) == linear_only
    assert not project_completed_triangle(
        first_visible.classical_guidance,
        run.prepared.bars,
        observed.coordinate_id,
        known,
        run.prepared.instrument.tick_size,
        run.brief.timeframe,
    ).conditions
    changed = list(run.prepared.raw_bars)
    changed[ends[5]] = changed[ends[5]].model_copy(update={"volume": changed[ends[5]].volume + 1})
    revised = run.prepared.model_copy(update={"raw_bars": tuple(changed)})
    (rejected,) = attach_period_triangle_thrust(
        (selected,), revised, as_of=run.brief.as_of, live=False
    )
    assert rejected.classical_guidance is None
