from datetime import date, timedelta
from math import sqrt

import pytest
from conftest import make_bar, make_pivots
from pydantic import ValidationError

from elliottwaver.brief import _card, build_brief
from elliottwaver.cli.console_render import render_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import bar_available
from elliottwaver.engine.classical_guidance import (
    build_classical_guidance,
    channel_price,
    golden_end,
    nth_session_after,
    observe_channel,
    ratio_price,
)
from elliottwaver.engine.projector import project_completed_triangle
from elliottwaver.outlook import _case
from elliottwaver.schemas.classical_guidance import (
    ClassicalGuidance,
    GuidelineAnchor,
    GuidelineChannel,
)
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import ScoreBreakdown, WaveLabel, WaveParentOption, WaveScenario
from elliottwaver.visualization.brief_formatter import (
    brief_html,
    brief_markdown,
    publish_brief,
    read_brief_report,
)
from elliottwaver.visualization.chart_builder import guideline_traces, render_html
from elliottwaver.visualization.report_formatter import markdown_report


def _bundle(rows, sessions=None):
    bars = tuple(rows)
    return demo_bundle("SPX").model_copy(
        update={
            "bars": bars,
            "raw_bars": bars,
            "as_of": bars[-1].end_at,
            "sessions": sessions or tuple(bar.session_date for bar in bars),
        }
    )


def _rail(left, right, parallel, axis="LINEAR"):
    rows = [make_bar(i, p) for i, p in (left, right, parallel)]
    anchors = [
        GuidelineAnchor(bar_id=bar.bar_id, bar_index=index, price=price, known_at=bar.end_at)
        for (index, price), bar in zip((left, right, parallel), rows, strict=True)
    ]
    return GuidelineChannel(
        channel_id=axis,
        clause="G08",
        role="REDRAW_UPPER",
        axis=axis,
        coordinate_id="scale",
        left=anchors[0],
        right=anchors[1],
        parallel=anchors[2],
        known_at=max(item.known_at for item in anchors),
    )


def test_independent_point_percentage_golden_segment_and_channel_arithmetic():
    assert ratio_price(150, 100, 120, 1, 1) == 170
    assert ratio_price(150, 100, 120, 1, 1, pct=True) == 180
    assert ratio_price(150, 120, 100, 1, -1, pct=True) == 125
    assert golden_end(100, 130, 0.25) == 140
    refs = ((1, 110), (3, 130), (2, 105))
    assert channel_price(_rail(*refs), 4, parallel=True) == 125
    assert channel_price(_rail(*refs, axis="LOG"), 4, parallel=True) == pytest.approx(
        105 * 130 / 110
    )
    # Labor Day is absent. Two sessions are not two calendar days.
    friday, tuesday, wednesday = (date(2026, 9, day) for day in (4, 8, 9))
    assert nth_session_after((friday, tuesday, wednesday), friday, 2) == wednesday


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("axis", ("LINEAR", "LOG"))
def test_channel_events_require_separate_closes_and_do_not_infer_wick_order(direction, axis):
    wick = {"high": 103} if direction == 1 else {"low": 97}
    rows = [make_bar(i, 100) for i in range(4)] + [
        make_bar(4, 100 - direction * 0.005),
        make_bar(5, 100 - direction, **wick),
        make_bar(6, 100 + 2 * direction),
        make_bar(7, 100 - direction),
        make_bar(8, 100 - 2 * direction),
    ]
    bundle = _bundle(rows)
    rail = _rail((1, 100), (3, 100), (2, 100), axis=axis)
    full = observe_channel(rail, bundle, direction=direction, as_of=bundle.as_of, after_index=3)
    assert [item.kind for item in full] == [
        "APPROACH",
        "INTRABAR_AMBIGUOUS",
        "CLOSE_OUTSIDE",
        "REENTRY_CLOSE",
        "REENTRY_CONFIRMED",
    ]
    assert [event.bar_id for event in full] == [bar.bar_id for bar in rows[4:]]
    assert [event.known_at for event in full] == [bar.end_at for bar in rows[4:]]
    assert all(event.rail_price == pytest.approx(100) for event in full)
    assert full[0].approach_band == bundle.instrument.tick_size
    assert [event.prior_bar_id for event in full] == [
        None,
        rows[4].bar_id,
        rows[4].bar_id,
        rows[6].bar_id,
        rows[7].bar_id,
    ]
    for cutoff in range(3, 9):
        prefix = observe_channel(
            rail, bundle, direction=direction, as_of=rows[cutoff].end_at, after_index=3
        )
        assert prefix == full[: cutoff - 3]


def test_channel_return_cannot_bridge_a_gap_or_use_a_late_close_early():
    rows = [make_bar(i, price) for i, price in enumerate((100, 100, 100, 100, 102, 99, 98))]
    rows = [bar.model_copy(update={"observed_at": bar.end_at}) for bar in rows]
    rail = _rail((1, 100), (3, 100), (2, 100))
    received_late = rows[6].end_at + timedelta(seconds=25)
    late = rows[5].model_copy(update={"observed_at": received_late})
    bundle = _bundle([*rows[:5], late, rows[6]])
    available = tuple(
        bar_available(bar, raw, True) for bar, raw in zip(bundle.bars, bundle.raw_bars, strict=True)
    )
    scope = dict(direction=1, after_index=3, received_at=available, trigger_through=4)
    before = observe_channel(rail, bundle, as_of=rows[6].end_at, **scope)
    assert [event.kind for event in before] == ["CLOSE_OUTSIDE"]
    now = observe_channel(rail, bundle, as_of=received_late, **scope)
    assert [event.known_at for event in now] == [rows[4].end_at, received_late, received_late]
    assert [event.bar_end_at for event in now] == [bar.end_at for bar in rows[4:]]
    assert [event.prior_bar_id for event in now] == [None, rows[4].bar_id, rows[5].bar_id]
    absent = _bundle([*rows[:5], rows[6]], sessions=tuple(row.session_date for row in rows))
    assert [
        event.kind
        for event in observe_channel(
            rail, absent, direction=1, as_of=received_late, after_index=3, trigger_through=4
        )
    ] == ["CLOSE_OUTSIDE"]


def test_unverified_wick_and_later_new_wave_cannot_start_a_channel_breakout():
    rows = [make_bar(i, 100) for i in range(4)] + [
        make_bar(4, 98, high=103),
        make_bar(5, 103),
        make_bar(6, 98),
    ]
    bundle = _bundle(rows)
    raw = (
        *bundle.raw_bars[:4],
        make_bar(4, 98).model_copy(update={"range_source": "CLOSE_ONLY"}),
        *bundle.raw_bars[5:],
    )
    bundle = bundle.model_copy(update={"raw_bars": raw})
    rail = _rail((1, 100), (3, 100), (2, 100))
    assert not observe_channel(
        rail, bundle, direction=1, as_of=bundle.as_of, after_index=3, trigger_through=4
    )


def test_rail_touch_interrupts_the_two_close_return_without_starting_a_new_break():
    rows = [make_bar(i, p) for i, p in enumerate((100, 100, 100, 100, 102, 99, 100, 99, 98))]
    bundle = _bundle(rows)
    rail = _rail((1, 100), (3, 100), (2, 100))
    events = observe_channel(
        rail, bundle, direction=1, as_of=bundle.as_of, after_index=3, trigger_through=4
    )
    assert [(event.kind, event.bar_id) for event in events] == [
        ("CLOSE_OUTSIDE", rows[4].bar_id),
        ("REENTRY_CLOSE", rows[5].bar_id),
        ("REENTRY_CLOSE", rows[7].bar_id),
        ("REENTRY_CONFIRMED", rows[8].bar_id),
    ]
    assert events[-1].prior_bar_id == rows[7].bar_id


def test_archived_channel_does_not_draw_into_the_prefix_before_it_was_known():
    bundle, scenario = _triangle(False)
    line = _rail((1, 110), (3, 130), (2, 105))
    card = scenario.model_copy(update={"classical_guidance": ClassicalGuidance(channels=(line,))})
    assert not list(guideline_traces(card, bundle.bars[:3]))
    upper, parallel = list(guideline_traces(card, bundle.bars[:5]))
    assert upper[1] == parallel[1] == (3, 4)
    assert parallel[2] == (115, 125)


def _triangle(mirror):
    prices = (160, 130, 147, 135, 144, 138, 141)
    if mirror:
        prices = tuple(300 - value for value in prices)
    bars, pivots = make_pivots(prices)
    pivots = tuple(
        pivot.model_copy(update={"confirmed_bar_id": bar.bar_id})
        for pivot, bar in zip(pivots, bars, strict=True)
    )
    bundle = _bundle(bars)
    direction = "DOWN" if mirror else "UP"
    witness = WaveParentOption(
        parent_key="motive",
        parent_pattern="IMPULSE",
        wave_label="4",
        leg_number=4,
        relation="EXACT_LEG",
        status="VERIFIED",
        relative_levels=1,
        parent_node_id="motive-node",
        child_node_id="triangle-node",
        parent_direction=direction,
        parent_witness_at=bars[6].end_at,
        evidence_bar_ids=(bars[0].bar_id, bars[5].bar_id),
    )
    scenario = WaveScenario(
        scenario_id="triangle",
        name="fixture",
        pattern_type="TRIANGLE",
        pattern_direction="UP" if mirror else "DOWN",
        next_leg_bias="UNKNOWN",
        stage="COMPLETE",
        parent_options=(witness,),
        completed_waves=tuple(
            WaveLabel(label=label, pivot=pivot)
            for label, pivot in zip("0ABCDE", pivots[:6], strict=True)
        ),
        developing_tip=pivots[6],
        rules=(),
        score=ScoreBreakdown(quality_score=0, fit_score=0, coverage=0, evidence=()),
    )
    return bundle, scenario


@pytest.mark.parametrize("direction", (1, -1))
def test_ending_diagonal_channel_waits_for_a_compatible_parent_but_keeps_earlier_bars(direction):
    prices = (90, 130, 110, 138, 124, 145.995, 151, 140, 135)
    rows, pivots = make_pivots(prices if direction == 1 else tuple(300 - p for p in prices))
    bundle = _bundle(rows)
    known = bundle.as_of + timedelta(seconds=25)
    witness = WaveParentOption(
        parent_key="abc",
        parent_pattern="ZIGZAG_ABC",
        wave_label="C",
        leg_number=3,
        relation="EXACT_LEG",
        status="VERIFIED",
        relative_levels=1,
        evidence_bar_ids=(rows[0].bar_id, rows[6].bar_id),
        parent_node_id="parent-abc",
        child_node_id="ending-wedge",
        diagonal_role="ENDING",
        parent_witness_at=known,
    )
    _, template = _triangle(False)
    scenario = template.model_copy(
        update={
            "pattern_type": "DIAGONAL",
            "pattern_direction": "UP" if direction == 1 else "DOWN",
            "parent_options": (witness,),
            "completed_waves": tuple(
                WaveLabel(label=str(i), pivot=pivots[index])
                for i, index in enumerate((0, 1, 2, 3, 4, 6))
            ),
        }
    )
    assert not build_classical_guidance(scenario, bundle, as_of=bundle.as_of).channel_events
    guidance = build_classical_guidance(scenario, bundle, as_of=known)
    line = next(item for item in guidance.channels if item.axis == "LINEAR")
    assert line.phase_start.bar_id == rows[4].bar_id
    assert line.parent_node_id == "parent-abc"
    assert (line.left.bar_id, line.right.bar_id) == (rows[1].bar_id, rows[3].bar_id)
    linear = [item for item in guidance.channel_events if item.channel_id == line.channel_id]
    assert [item.kind for item in linear] == [
        "APPROACH",
        "CLOSE_OUTSIDE",
        "REENTRY_CLOSE",
        "REENTRY_CONFIRMED",
    ]
    assert [item.rail_price for item in linear] == [
        value if direction == 1 else 300 - value for value in (146, 150, 154, 158)
    ]
    assert [item.bar_id for item in linear] == [row.bar_id for row in rows[5:]]
    assert [item.known_at for item in linear] == [known] * 4
    assert ClassicalGuidance.model_validate(guidance.model_dump(mode="json")) == guidance
    forged = guidance.model_dump(mode="json")
    forged["channel_events"][3]["prior_bar_id"] = rows[6].bar_id
    with pytest.raises(ValidationError, match="prior observation"):
        ClassicalGuidance.model_validate(forged)
    downgraded = guidance.model_dump(mode="json")
    downgraded["version"] = "classical_guidance_v1"
    with pytest.raises(ValidationError, match="guidance version 2"):
        ClassicalGuidance.model_validate(downgraded)
    conflict = witness.model_copy(
        update={
            "diagonal_role": "LEADING",
            "parent_key": "other",
            "wave_label": "A",
            "leg_number": 1,
        }
    )
    for roles in ((), (conflict,), (witness, conflict)):
        undecided = scenario.model_copy(update={"parent_options": roles})
        assert not build_classical_guidance(undecided, bundle, as_of=known).channel_events
    assert not build_classical_guidance(
        scenario, bundle, as_of=known, disabled=("G09",)
    ).channel_events


def test_role_and_return_fields_do_not_change_the_legacy_guidance_payload():
    line = _rail((1, 100), (3, 100), (2, 100))
    payload = ClassicalGuidance(
        channels=(line,),
        channel_events=(
            dict(
                channel_id=line.channel_id,
                kind="REENTRY_CONFIRMED",
                bar_id="old-return",
                prior_bar_id="old-break",
                known_at=line.known_at,
                rail_price=100,
                bar_close=99,
            ),
        ),
    ).model_dump(mode="json")
    assert payload["version"] == "classical_guidance_v1"
    assert "bar_end_at" not in payload["channel_events"][0]
    assert "phase_start" not in payload["channels"][0]
    assert ClassicalGuidance.model_validate(payload).model_dump(mode="json") == payload


def test_real_impulse_channel_sequence_is_emitted_and_read_in_all_reports(tmp_path, capsys):
    base = demo_bundle("SPX")
    offset = 96
    prices = [108 + (-1) ** i * 0.2 for i in range(offset - 1)] + [111]
    prices += [100, 120, 110, 139, 125, 135, 161.495, 171, 158, 153, 151]
    bars = tuple(
        bar.model_copy(update=dict(open=p, high=p, low=p, close=p, observed_at=bar.end_at))
        for bar, p in zip(base.bars[: len(prices)], prices, strict=True)
    )
    source = base.model_copy(
        update={
            "bars": bars,
            "raw_bars": bars,
            "as_of": bars[-1].end_at,
            "provenance": base.provenance.model_copy(
                update={"basis_date": bars[-1].session_date, "requested_end": bars[-1].session_date}
            ),
        }
    )
    settings = Settings(
        analysis={"engine_profile": "classical_v1", "scales": (0.1,), "top_k": 8},
        search={"max_expansions": 3000},
        scoring={"min_quality": 0, "min_coverage": 0, "unclear_below": 0},
    )
    request = AnalysisRequest(
        symbol="SPX",
        mode="FROZEN_DATA_REPLAY",
        as_of=source.as_of,
        anchor=bars[offset].session_date,
    )
    run = build_brief(request, source, settings, include_weekly=False, check_windows=False)
    scenario = next(
        row
        for row in run.result.scenarios
        if row.pattern_type == "IMPULSE"
        and row.stage == "COMPLETE"
        and tuple(wave.pivot.price for wave in row.completed_waves)
        == (100, 120, 110, 139, 125, 171)
    )
    card = next(row for row in run.brief.cards if row.scenario_id == scenario.scenario_id)
    assert card.classical_guidance == scenario.classical_guidance
    channel_rows = {(c.role, c.axis): c for c in card.classical_guidance.channels}
    assert set(channel_rows) == {
        (role, axis)
        for role in ("INITIAL", "REDRAW_UPPER", "REDRAW_LOWER")
        for axis in ("LINEAR", "LOG")
    }
    assert {row.clause for row in channel_rows.values()} == {"G07"}
    initial = channel_rows["INITIAL", "LINEAR"]
    redrawn_upper = channel_rows["REDRAW_UPPER", "LINEAR"]
    redrawn_lower = channel_rows["REDRAW_LOWER", "LINEAR"]
    one, two, three, four = (w.pivot for w in scenario.completed_waves[1:5])
    for line, refs in (
        (initial, (one, three, two)),
        (redrawn_upper, (two, four, three)),
        (redrawn_lower, (two, four, one)),
    ):
        assert tuple(a.bar_id for a in (line.left, line.right, line.parallel)) == tuple(
            bars[p.index].bar_id for p in refs
        )
        assert line.known_at == max(p.confirmed_at for p in refs)
    assert channel_price(initial, offset + 4, parallel=True) == 129
    assert channel_price(redrawn_upper, offset + 5, parallel=True) == 154
    assert channel_price(redrawn_lower, offset + 5, parallel=True) == 150
    assert channel_price(channel_rows["INITIAL", "LOG"], offset + 2) == pytest.approx(
        sqrt(120 * 139)
    )
    pre_third = build_classical_guidance(
        scenario, run.prepared, as_of=three.confirmed_at - timedelta(microseconds=1)
    )
    assert not pre_third.channels
    # An actual as-issued prefix has W3 known and W4 unconfirmed. Later
    # redraws must not amend that archived initial line.
    early = build_brief(
        request.model_copy(update={"as_of": three.confirmed_at}),
        source,
        settings,
        include_weekly=False,
        check_windows=False,
    )
    early_folder = publish_brief(early, tmp_path, formats=("md",))
    early_digest = (early_folder / "manifest.json").read_bytes()
    _, prefix = read_brief_report(early_folder)
    archived_initial = {
        line
        for row in prefix.scenarios
        if row.classical_guidance
        for line in row.classical_guidance.channels
        if line.role == "INITIAL" and line.axis == "LINEAR"
    }
    assert initial in archived_initial
    assert all(
        line.role not in {"REDRAW_UPPER", "REDRAW_LOWER"}
        for row in prefix.scenarios
        if row.classical_guidance
        for line in row.classical_guidance.channels
    )
    no_motive = build_classical_guidance(
        scenario, run.prepared, as_of=source.as_of, disabled=("G07",)
    )
    assert not no_motive.channels and not no_motive.channel_events
    no_log = build_classical_guidance(scenario, run.prepared, as_of=source.as_of, disabled=("G08",))
    assert no_log.channels == tuple(
        c for c in card.classical_guidance.channels if c.axis == "LINEAR"
    )
    assert no_motive.targets == no_log.targets == card.classical_guidance.targets
    used_ids = {
        chan.channel_id
        for chan in card.classical_guidance.channels
        if chan.role == "REDRAW_UPPER" and chan.axis == "LINEAR"
    }
    events = [row for row in card.classical_guidance.channel_events if row.channel_id in used_ids]
    assert no_log.channel_events == tuple(events)
    assert [row.kind for row in events] == [
        "APPROACH",
        "CLOSE_OUTSIDE",
        "REENTRY_CLOSE",
        "REENTRY_CONFIRMED",
    ]
    assert [row.rail_price for row in events] == [161.5, 169, 176.5, 184]
    assert [row.bar_id for row in events] == [bar.bar_id for bar in bars[offset + 6 : offset + 10]]
    delayed_at = bars[-1].end_at + timedelta(seconds=25)
    confirmation = scenario.completed_waves[4].pivot.confirmed_bar_id
    assert confirmation == bars[offset + 5].bar_id
    late_source = run.prepared.model_copy(
        update={
            "raw_bars": tuple(
                row.model_copy(update={"observed_at": delayed_at})
                if row.bar_id == confirmation
                else row
                for row in run.prepared.raw_bars
            )
        }
    )
    not_yet = build_classical_guidance(scenario, late_source, live=True, as_of=source.as_of)
    assert not not_yet.channel_events
    late = build_classical_guidance(scenario, late_source, live=True, as_of=delayed_at)
    rail = next(line for line in late.channels if line.channel_id in used_ids)
    assert rail.confirmed_through_at == bars[offset + 5].end_at
    assert rail.known_at == delayed_at
    assert [
        (row.kind, row.bar_id, row.known_at)
        for row in late.channel_events
        if row.channel_id in used_ids
    ] == [(row.kind, row.bar_id, delayed_at) for row in events]
    published = publish_brief(run, tmp_path, formats=("md", "html"))
    brief, result = read_brief_report(published)
    assert (early_folder / "manifest.json").read_bytes() == early_digest
    assert (
        brief.brief_digest == run.brief.brief_digest
        and result.result_digest == run.result.result_digest
    )
    render_brief(brief, result)
    for output in (
        capsys.readouterr().out,
        (published / "report.md").read_text(),
        (published / "index.html").read_text(),
        markdown_report(result),
        render_html(result, run.prepared, renderer="svg"),
    ):
        for text in ("收盘越轨", "收盘收回，待确认", "后续收盘确认回归"):
            assert text in output


@pytest.mark.parametrize(("mirror", "price"), [(False, 155), (True, 145)])
def test_triangle_short_thrust_uses_the_proved_parent_direction_and_orthodox_range(mirror, price):
    bundle, scenario = _triangle(mirror)
    evidence = build_classical_guidance(scenario, bundle, as_of=bundle.as_of)
    (target,) = evidence.targets
    assert target.price == price
    assert len(target.reference_bar_ids) == 5
    assert target.known_at == bundle.as_of
    assert target.expires_after_bar == 26
    projection = project_completed_triangle(
        evidence, bundle.bars, bundle.provenance.price_coordinate_id, bundle.as_of, 0.01, "1d"
    )
    assert projection.advance_direction == ("DOWN" if mirror else "UP")
    assert projection.advance_pending
    assert projection.zones[0].low == projection.zones[0].high == price
    advance, stop = projection.conditions
    assert advance.role == "ADVANCE" and advance.condition.side == "CLOSE"
    assert stop.role == "STAGE_EXIT" and stop.condition.price == bundle.bars[5].close

    for unseen in (
        scenario.model_copy(update={"parent_options": ()}),
        scenario.model_copy(
            update={
                "parent_options": (
                    scenario.parent_options[0].model_copy(
                        update={"parent_witness_at": bundle.as_of + timedelta(hours=1)}
                    ),
                )
            }
        ),
    ):
        incomplete = build_classical_guidance(unseen, bundle, as_of=bundle.as_of)
        assert not incomplete.targets
        unspecified = project_completed_triangle(
            incomplete, bundle.bars, bundle.provenance.price_coordinate_id, bundle.as_of, 0.01, "1d"
        )
        assert unspecified.advance_direction == "UNKNOWN"
        assert unspecified.zones == unspecified.path == unspecified.conditions == ()
    off = build_classical_guidance(scenario, bundle, as_of=bundle.as_of, disabled=("G10", "G11"))
    assert not off.targets and not off.time_windows and not off.channels


@pytest.mark.parametrize("mirror", (False, True))
def test_triangle_thrust_keeps_breakout_reference_extension_and_exit_distinct(mirror):
    original, scenario = _triangle(mirror)

    def quote(index, price, low, high):
        if mirror:
            return make_bar(index, 300 - price, low=300 - high, high=300 - low)
        return make_bar(index, price, low=low, high=high)

    rows = (
        *original.bars,
        quote(7, 145, 140, 157),  # the wick could have preceded the confirming close
        quote(8, 143, 139, 143),  # B–D now equals E, but this cannot erase a prior breakout
        quote(9, 144, 139, 155),  # strict E exit has not occurred
        quote(10, 156, 151, 158),
        quote(11, 149, 139, 150),  # fade after the reference; do not rearm a new target
        quote(12, 141, 137, 143),
        quote(13, 160, 159, 162),  # an already stopped branch does not restart
    )
    expected = [
        "WAITING_BREAKOUT",
        "ACTIVE",
        "ACTIVE",
        "REFERENCE_TOUCHED",
        "EXTENSION_POSSIBLE",
        "EXTENSION_POSSIBLE",
        "STAGE_EXIT",
        "STAGE_EXIT",
    ]
    fixed = []
    full = _bundle(rows)
    for index, state in enumerate(expected, 6):
        prefix = _bundle(rows[: index + 1])
        guide = build_classical_guidance(scenario, full, as_of=rows[index].end_at)
        actual = guide.triangle_thrust
        assert (
            actual == build_classical_guidance(scenario, prefix, as_of=prefix.as_of).triangle_thrust
        )
        assert actual.state == state
        assert actual.reference_price == (145 if mirror else 155)
        projection = project_completed_triangle(
            guide,
            rows,
            full.provenance.price_coordinate_id,
            rows[index].end_at,
            full.instrument.tick_size,
            full.timeframe,
        )
        assert projection.advance_pending == (index == 6)
        assert any(rule.role == "ADVANCE" for rule in projection.conditions) == (index == 6)
        assert bool(projection.zones) == (index <= 8)
        assert projection.stop_hit == (index >= 12)
        if index in {7, 8}:
            (first,) = actual.events
            assert first.kind == "BREAKOUT" and first.bar_id == rows[7].bar_id
            assert first.threshold == (160.5 if mirror else 139.5)
        fixed.append(actual)
    events = fixed[-1].events
    assert [e.kind for e in events] == ["BREAKOUT", "REFERENCE_TOUCH", "EXTENSION_CLOSE", "E_EXIT"]
    assert [e.bar_id for e in events] == [rows[i].bar_id for i in (7, 9, 10, 12)]
    assert [e.price_field for e in events] == [
        "CLOSE",
        "LOW" if mirror else "HIGH",
        "CLOSE",
        "HIGH" if mirror else "LOW",
    ]
    assert [e.known_at for e in events] == [rows[i].end_at for i in (7, 9, 10, 12)]
    restored = ClassicalGuidance.model_validate(guide.model_dump(mode="json"))
    assert guide == restored
    forged = guide.model_dump(mode="json")
    forged["triangle_thrust"]["events"][1]["threshold"] += 1
    with pytest.raises(ValidationError, match="triangle thrust event evidence"):
        ClassicalGuidance.model_validate(forged)


def test_triangle_thrust_preserves_same_bar_ambiguity_but_never_uses_fake_wicks():
    original, scenario = _triangle(False)
    good = make_bar(7, 145)
    crossing = make_bar(8, 149, low=136, high=156)
    real = _bundle((*original.bars, good, crossing))
    guide = build_classical_guidance(scenario, real, as_of=real.as_of)
    assert guide.triangle_thrust.state == "AMBIGUOUS"
    assert [row.kind for row in guide.triangle_thrust.events] == [
        "BREAKOUT",
        "REFERENCE_TOUCH",
        "E_EXIT",
    ]
    assert {row.bar_id for row in guide.triangle_thrust.events[1:]} == {crossing.bar_id}
    raw = (*real.raw_bars[:-1], crossing.model_copy(update={"range_source": "COMPONENT_EXTREMA"}))
    unverified = real.model_copy(update={"raw_bars": raw})
    uncertain = build_classical_guidance(
        scenario, unverified, as_of=unverified.as_of
    ).triangle_thrust
    assert uncertain.state == "INCOMPLETE"
    assert [event.kind for event in uncertain.events] == ["BREAKOUT"]
    assert uncertain.missing_from == crossing.start_at
    earlier_stop = _bundle((*original.bars, make_bar(7, 156, low=137)))
    stop = build_classical_guidance(
        scenario, earlier_stop, as_of=earlier_stop.as_of
    ).triangle_thrust
    assert stop.state == "STAGE_EXIT" and [event.kind for event in stop.events] == ["E_EXIT"]


def test_triangle_thrust_preserves_known_evidence_through_late_arrivals_and_expiration():
    original, scenario = _triangle(False)
    rows = (
        *original.bars,
        *(make_bar(i, 145 if i == 7 else 156 if i == 9 else 143) for i in range(7, 31)),
    )
    rows = tuple(bar.model_copy(update={"observed_at": bar.end_at}) for bar in rows)
    full = _bundle(rows)
    late_at = rows[9].end_at + timedelta(minutes=1)
    raw = tuple(
        bar.model_copy(update={"observed_at": late_at}) if i == 8 else bar
        for i, bar in enumerate(rows)
    )
    delayed = full.model_copy(update={"raw_bars": raw})
    before = build_classical_guidance(scenario, delayed, as_of=rows[9].end_at, live=True)
    assert before.triangle_thrust.state == "INCOMPLETE"
    assert before.triangle_thrust.missing_from == rows[8].start_at
    (prior,) = before.triangle_thrust.events
    assert (prior.kind, prior.known_at) == ("BREAKOUT", rows[7].end_at)
    after = build_classical_guidance(scenario, delayed, as_of=late_at, live=True).triangle_thrust
    assert after.state == "EXTENSION_POSSIBLE"
    assert after.events[0] == prior
    assert [(e.bar_id, e.known_at) for e in after.events[1:]] == [(rows[9].bar_id, late_at)] * 2
    gap = _bundle((*rows[:8], *rows[9:]), sessions=tuple(bar.session_date for bar in rows))
    no_bridge = build_classical_guidance(scenario, gap, as_of=gap.as_of).triangle_thrust
    assert no_bridge.state == "INCOMPLETE"
    assert no_bridge.events == (prior,)
    expired = build_classical_guidance(scenario, full, as_of=full.as_of).triangle_thrust
    assert expired.state == "EXPIRED"
    assert expired.observed_through_bar == expired.expires_after_bar - 1
    assert [(e.kind, e.bar_id) for e in expired.events] == [
        (e.kind, e.bar_id) for e in after.events
    ]


def test_fixed_outlook_horizon_cannot_extend_past_the_last_short_thrust_bar():
    original, scenario = _triangle(False)
    rows = (*original.bars, *(make_bar(i, 145) for i in range(7, 24)))
    bundle = _bundle(rows)
    evidence = build_classical_guidance(scenario, bundle, as_of=bundle.as_of)
    projection = project_completed_triangle(
        evidence,
        rows,
        bundle.provenance.price_coordinate_id,
        bundle.as_of,
        bundle.instrument.tick_size,
        bundle.timeframe,
    )
    assert projection.path[0].max_bars == projection.max_event_bars == 2
    card = _card(
        scenario.model_copy(
            update={
                "classical_guidance": evidence,
                "conditions": tuple(row.condition for row in projection.conditions),
            }
        ),
        rank=1,
        role="PRIMARY",
        difference="fixture",
        structure_key="fixed-count",
    )
    short = _case(card, "PRIMARY", projection, rows[-1].close, "SESSIONS", event_horizon=2)
    assert [event.state for event in short.events] == ["UNDEFINED", "DEFINED"]
    longer = _case(card, "PRIMARY", projection, rows[-1].close, "SESSIONS", event_horizon=5)
    assert longer.target == short.target is not None
    assert [e.reason for e in longer.events] == ["THRUST_WINDOW_SHORTER_THAN_HORIZON"] * 2


@pytest.mark.parametrize("recent_anchor", [False, True])
def test_service_and_brief_preserve_guidance_without_changing_hard_rules(recent_anchor):
    bundle = demo_bundle("SPX")
    analysis = {"engine_profile": "classical_v1", "top_k": 2}
    options = {}
    if recent_anchor:
        analysis["scales"] = (0.1,)
        prices = [108.0 + (-1) ** i * 0.2 for i in range(95)] + [
            111,
            100,
            125,
            113,
            152,
            135,
            171,
            155,
        ]
        bars = tuple(
            bar.model_copy(update=dict(open=p, high=p, low=p, close=p, amount=bar.volume * p))
            for bar, p in zip(bundle.bars[: len(prices)], prices, strict=True)
        )
        bundle = bundle.model_copy(update=dict(bars=bars, raw_bars=bars, as_of=bars[-1].end_at))
        options["anchor"] = bars[96].session_date
    settings = Settings(
        analysis=analysis,
        search={"max_expansions": 400, "beam_width": 32},
        scoring={"min_quality": 0, "min_coverage": 0, "unclear_below": 0},
    )
    request = AnalysisRequest(
        symbol="SPX", as_of=bundle.as_of, mode="FROZEN_DATA_REPLAY", **options
    )
    run = build_brief(request, bundle, settings, include_weekly=False, check_windows=False)
    assert run.brief.cards and run.result.scenarios
    has_window = False
    for card in run.brief.cards:
        actual = next(s for s in run.result.scenarios if s.scenario_id == card.scenario_id)
        assert card.classical_guidance == actual.classical_guidance
        assert card.classical_guidance is not None
        newest_confirmed = max(
            wave.pivot.index for wave in actual.completed_waves if wave.pivot.state == "CONFIRMED"
        )
        elapsed = len(bundle.bars) - 1 - newest_confirmed
        assert tuple(
            window.remaining_bars for window in card.classical_guidance.time_windows
        ) == tuple(horizon - elapsed for horizon in (5, 8, 13, 21) if horizon > elapsed)
        has_window |= bool(card.classical_guidance.time_windows)
    assert has_window is recent_anchor
    assert ("时间观察" in brief_markdown(run.brief, run.result)) is recent_anchor
    assert ("时间观察" in brief_html(run.brief, run.result)) is recent_anchor
    disabled = settings.model_copy(
        update={
            "classical_guidance": settings.classical_guidance.model_copy(
                update={"disabled": ("G11",)}
            )
        }
    )
    changed = build_brief(request, bundle, disabled, include_weekly=False, check_windows=False)
    assert [(s.scenario_id, s.rules) for s in run.result.scenarios] == [
        (s.scenario_id, s.rules) for s in changed.result.scenarios
    ]
    assert all(not card.classical_guidance.time_windows for card in changed.brief.cards)
