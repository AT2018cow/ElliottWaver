"""B13 from generated quotes to independently archived leading and ending roles."""

from datetime import timedelta

import pytest
from pydantic import ValidationError

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_brief
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.classical_guidance import (
    attach_period_diagonal_retracement,
    attach_period_ending_guidance,
    build_classical_guidance,
)
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.rules import SHORT_FIFTH_PROOF
from elliottwaver.engine.templates import ParentSlot
from elliottwaver.engine.timeframe_link import _bind_exact_proofs
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest, Bar
from elliottwaver.schemas.wave import (
    ScoreBreakdown,
    WaveLabel,
    WaveParentOption,
    WaveRelation,
    WaveScenario,
)
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report


def b13_tape(
    levels=(100, 150, 128, 158, 145, 166.01),
    *,
    stretches=(1, 1, 1, 1, 1),
    subdivisions="33333",
    prelude=None,
    tail=(161.808, 157, 155, 150, 147, 141, 136, 134, 133, 131, 130, 129, 128),
):
    base = demo_bundle("SPX")
    early = base.bars[0].session_date
    calendar = load_calendar(
        base.instrument, early - timedelta(days=470), early - timedelta(days=1)
    )
    history = tuple(
        Bar(
            start_at=s.open_at,
            end_at=s.close_at,
            observed_at=s.close_at,
            session_date=s.date,
            open=90,
            high=90,
            low=90,
            close=90,
            volume=100,
        )
        for s in calendar.sessions
        if s.date < early
    )
    # Three older stock-price swings supply a separate possible ABC ending.
    past = (86, 85, 84, 83, 80, 81, 87, 96, 110, 122, 121, 119, 115, 112, 105)
    # Independently calculate each three-wave leg from a five, a three and a
    # five. The outer prices bound a contracting overlapping 3-3-3-3-3 wedge.
    motive = (0, 0.29, 0.12, 0.75, 0.49, 1)
    zigzag = (
        *(0.55 * n for n in motive[1:]),
        *(0.55 - 0.2 * n for n in (0.55, 0.31, 1)),
        *(0.35 + 0.65 * n for n in motive[1:]),
    )
    # Keep the same native span as a zigzag without adding any new turns.
    five = tuple(
        left + (right - left) * i / width
        for left, right, width in zip(motive[:-1], motive[1:], (3, 2, 3, 2, 3), strict=True)
        for i in range(1, width + 1)
    )
    # At the fifth endpoint the ordinal 1–3 line projects exactly 166,
    # while the unchanged fifth close is 166.01. The next two close back inside.
    prices = [*((*past, 105) if prelude is None else prelude), levels[0]]
    endpoints = [len(history) + len(prices) - 1]
    for left, right, stretch, subdivision in zip(
        levels[:-1], levels[1:], stretches, subdivisions, strict=True
    ):
        for step in {"3": zigzag, "5": five}[subdivision]:
            previous = prices[-1]
            end = left + (right - left) * step
            prices.extend(
                round(previous + (end - previous) * i / stretch, 2) for i in range(1, stretch + 1)
            )
        endpoints.append(len(history) + len(prices) - 1)
    # Enough later closing data to confirm the same endpoint at both degrees
    # without completing the B leg of the independently developing count.
    prices.extend(tail)
    bars = history + tuple(
        bar.model_copy(update=dict(open=p, high=p, low=p, close=p, observed_at=bar.end_at))
        for bar, p in zip(base.bars[: len(prices)], prices, strict=True)
    )
    source = base.model_copy(
        update=dict(
            bars=bars,
            raw_bars=bars,
            sessions=(
                *[b.session_date for b in bars],
                *[day for day in base.sessions if day > bars[-1].session_date],
            ),
            as_of=bars[-1].usable_at,
            provenance=base.provenance.model_copy(
                update=dict(
                    basis_date=bars[-1].session_date,
                    requested_start=bars[0].session_date,
                    requested_end=bars[-1].session_date,
                )
            ),
        )
    )
    return source, tuple(endpoints)


@pytest.fixture(scope="module")
def b13():
    source, points = b13_tape()
    return run_b13_brief(source, points), points


def run_b13_brief(source, points):
    request = AnalysisRequest(
        symbol="SPX",
        as_of=source.as_of,
        mode="FROZEN_DATA_REPLAY",
        anchor=source.bars[points[0]].session_date,
    )
    settings = Settings(
        analysis=dict(
            engine_profile="classical_v1",
            scales=(0.04, 0.8, 3.5),
            max_anchors=8,
            min_anchor_bars=6,
            top_k=20,
        ),
        search=dict(max_subwave_depth=1, max_bridge_intervals=5, max_expansions=50000),
        scoring=dict(min_coverage=0, min_quality=0),
    )
    return build_brief(request, source, settings, include_weekly=True, check_windows=False)


def parent_stem(values, width):
    """Form each higher-degree leg over several complete market weeks."""
    return (
        values[0],
        *(
            round(a + (b - a) * i / width, 2)
            for a, b in zip(values[:-1], values[1:], strict=True)
            for i in range(1, width + 1)
        ),
    )[:-1]


def _proved_abc(run, positions):
    assert run.weekly_result.status == "OK" and not run.weekly_result.diagnostics.search_truncated
    roles = [
        row
        for row in run.brief.wave_relations
        if row.status == "VERIFIED"
        and row.parent_wave_label in {"A", "C"}
        and row.structure is not None
        and row.structure.nodes[0].pattern_type == "DIAGONAL"
        and tuple(p.pivot.index for p in row.structure.nodes[0].points) == positions
    ]
    assert len(roles) == 2 and len({row.weekly_scenario_id for row in roles}) == 2
    return {row.parent_wave_label: row for row in roles}


def test_b13_alternative_native_parent_paths_survive_the_report_display_cut(b13, tmp_path, capsys):
    run, positions = b13
    roles = _proved_abc(run, positions)
    a, c = roles["A"], roles["C"]
    saved_weekly = {item.scenario_id: item for item in run.weekly_result.scenarios}
    assert a.weekly_scenario_id not in saved_weekly
    assert (
        a.parent_evidence.pattern_type == "ZIGZAG_ABC" and a.parent_evidence.stage == "B_DEVELOPING"
    )
    assert saved_weekly[c.weekly_scenario_id].pattern_type == "ZIGZAG_ABC"
    assert a.weekly_point_ids == c.weekly_point_ids
    assert a.structure.nodes[0].diagonal_role == "LEADING"
    assert c.structure.nodes[0].diagonal_role == "ENDING"
    assert a.structure.nodes[0].node_id != c.structure.nodes[0].node_id
    for relation in roles.values():
        root = relation.structure.nodes[0]
        assert root.diagonal_subdivision == "33333" and root.status == "VERIFIED"
        assert [p.bar_id for p in root.points] == [
            run.prepared.raw_bars[i].bar_id for i in positions
        ]
        assert relation.relative_degree.known_at <= run.brief.as_of
    leading = a.classical_guidance
    assert leading is not None and not leading.channels
    ending = c.classical_guidance
    assert ending is not None
    (deep,), (origin,) = leading.targets, ending.targets
    assert (deep.ratio, deep.price, deep.direction) == (0.786, 114.12614, "DOWN")
    assert (origin.ratio, origin.price, origin.direction) == (1.0, 100, "DOWN")
    assert all(bar.low > deep.price for bar in run.prepared.raw_bars[positions[-1] + 1 :])
    assert (
        deep.reference_bar_ids
        == origin.reference_bar_ids
        == tuple(run.prepared.raw_bars[i].bar_id for i in (positions[0], positions[-1]))
    )
    for relation, reference in ((a, deep), (c, origin)):
        assert reference.child_node_id == relation.structure.root_id
        assert reference.parent_relation_key == relation.guidance_owner
        assert reference.known_at >= relation.relative_degree.known_at
        inside = relation.classical_guidance.observations
        assert [row.expected_band for row in inside] == [(0.66, 0.81)] * 2
        for row, (numerator, denominator), i in zip(
            inside, ((22, 50), (13, 30)), (0, 2), strict=True
        ):
            assert (row.numerator, row.denominator, row.value) == (
                numerator,
                denominator,
                numerator / denominator,
            )
            assert row.bar_ids == tuple(
                run.prepared.raw_bars[j].bar_id for j in positions[i : i + 3]
            )
            assert row.known_at >= reference.known_at
        assert all(r.status == "PASS" for r in relation.structure.nodes[0].rules)
    assert {r.group for r in leading.observations}.isdisjoint(r.group for r in ending.observations)
    (rail,) = (line for line in ending.channels if line.axis == "LINEAR")
    assert rail.child_node_id == c.structure.root_id
    assert rail.parent_relation_key == c.ending_guidance_owner
    assert rail.parent_node_id is None
    assert rail.phase_start.bar_id == run.prepared.raw_bars[positions[4]].bar_id
    assert (rail.left.bar_index, rail.right.bar_index) == (positions[1], positions[3])
    assert rail.known_at >= c.relative_degree.known_at
    linear = [e for e in ending.channel_events if e.channel_id == rail.channel_id]
    assert [e.kind for e in linear] == ["CLOSE_OUTSIDE", "REENTRY_CLOSE", "REENTRY_CONFIRMED"]
    assert [e.rail_price for e in linear] == pytest.approx([166, 166 + 8 / 26, 166 + 16 / 26])
    assert [e.bar_id for e in linear] == [
        bar.bar_id for bar in run.prepared.raw_bars[positions[-1] : positions[-1] + 3]
    ]
    assert all(e.known_at == max(rail.known_at, e.bar_end_at) for e in linear)

    archive = publish_brief(run, tmp_path, formats=("md", "html"), renderer="plotly")
    brief, result = read_brief_report(archive)
    assert result.result_digest == run.result.result_digest
    assert a in brief.wave_relations and c in brief.wave_relations
    for file in ("report.md", "index.html"):
        text = (archive / file).read_text()
        assert "引导楔形（33333）" in text and "终结楔形（33333）" in text
        assert "其他候选（锯齿调整，B 浪进行中）" in text or "B 浪进行中） · 浪 A" in text
        assert "终结楔形 1–3 轨 · 线性 · 收盘越轨" in text
        assert "后续收盘确认回归" in text
        assert "引导楔形后的 78.6% 深回撤参考" in text and "点数口径 114.12614" in text
        assert "终结楔形后观察回到其起点" in text and "点数口径 100" in text
        assert "楔形浪 2 相对前一作用腿 · 实际回撤 44.00% · 常见带 66%–81%" in text
    render_brief(brief, result)
    terminal = capsys.readouterr().out
    assert "跨周期越轨观察" in terminal
    assert "终结楔形 1–3 轨" in terminal and "后续收盘确认回归" in terminal
    assert "引导楔形后的 78.6% 深回撤参考" in terminal
    assert "终结楔形后观察回到其起点" in terminal
    forged = a.model_dump(mode="json")
    forged["parent_wave_label"] = "X"
    with pytest.raises(ValidationError, match="does not contain the referenced leg"):
        WaveRelation.model_validate(forged)
    transplanted = a.model_dump(mode="json")
    transplanted["classical_guidance"] = ending.model_dump(mode="json")
    with pytest.raises(ValidationError, match="verified cross-period diagonal proof"):
        WaveRelation.model_validate(transplanted)
    transplant_target = a.model_dump(mode="json")
    transplant_target["classical_guidance"]["targets"] = ending.model_dump(mode="json")["targets"]
    with pytest.raises(ValidationError, match="different parent or child witness"):
        WaveRelation.model_validate(transplant_target)
    reassigned = c.model_dump(mode="json")
    reassigned["weekly_scenario_id"] = "other-ending-context"
    with pytest.raises(ValidationError, match="different parent or child witness"):
        WaveRelation.model_validate(reassigned)
    mismatched = a.model_dump(mode="json")
    target = mismatched["classical_guidance"]["targets"][0]
    target["reference_bar_ids"][0] = target["reference_anchors"][0]["bar_id"] = "wrong-source"
    with pytest.raises(ValidationError, match="different parent or child witness"):
        WaveRelation.model_validate(mismatched)
    edited_ratio = a.model_dump(mode="json")
    edited_ratio["classical_guidance"]["observations"][0]["expected_band"] = [0.40, 0.50]
    with pytest.raises(ValidationError, match="diagonal ratios are bound"):
        WaveRelation.model_validate(edited_ratio)


def test_diagonal_retracement_cannot_select_one_role_when_proofs_conflict(b13):
    run, positions = b13
    roles = _proved_abc(run, positions)
    leading = roles["A"]
    root = leading.structure.nodes[0]
    a, b = root.points[0], root.points[-1]
    parents = tuple(
        WaveParentOption(
            parent_key=rel.weekly_scenario_id,
            parent_pattern="ZIGZAG_ABC",
            wave_label=label,
            leg_number=1 if label == "A" else 3,
            relation="EXACT_LEG",
            status="VERIFIED",
            relative_levels=1,
            evidence_bar_ids=(a.pivot.extreme_bar_id, b.pivot.extreme_bar_id),
            parent_node_id=f"tested-parent-{label}",
            child_node_id=rel.structure.root_id,
            diagonal_role=rel.structure.nodes[0].diagonal_role,
            parent_witness_at=rel.relative_degree.known_at,
        )
        for label, rel in roles.items()
    )
    scenario = WaveScenario(
        scenario_id="actual-interval-unresolved-parent",
        name="diagonal",
        pattern_type="DIAGONAL",
        pattern_direction=root.direction,
        next_leg_bias="UNKNOWN",
        stage="COMPLETE",
        completed_waves=tuple(
            WaveLabel(label=str(i), pivot=p.pivot) for i, p in enumerate(root.points)
        ),
        developing_tip=b.pivot,
        rules=root.rules,
        structure=leading.structure,
        parent_options=parents,
        score=ScoreBreakdown(quality_score=0, fit_score=0, coverage=0, evidence=()),
    )
    bundle = run.prepared
    for choices in (parents, ()):
        candidate = scenario.model_copy(update={"parent_options": choices})
        assert not any(
            t.clause == "G06"
            for t in build_classical_guidance(candidate, bundle, as_of=bundle.as_of).targets
        )
    only_a = scenario.model_copy(
        update={"parent_options": tuple(p for p in parents if p.wave_label == "A")}
    )
    evidenced = build_classical_guidance(only_a, bundle, as_of=bundle.as_of)
    (target,) = evidenced.targets
    assert target.price == leading.classical_guidance.targets[0].price
    assert target.parent_node_id == "tested-parent-A" and target.parent_relation_key is None
    assert not build_classical_guidance(
        only_a, bundle, as_of=bundle.as_of, disabled=("G06",)
    ).targets
    payload = only_a.model_copy(update={"classical_guidance": evidenced}).model_dump_json()
    assert WaveScenario.model_validate_json(payload).classical_guidance == evidenced
    for relation in roles.values():
        cut = relation.relative_degree.known_at - timedelta(seconds=1)
        clean = relation.model_copy(update={"classical_guidance": None})
        (premature,) = attach_period_diagonal_retracement(
            (clean,), bundle, as_of=cut, live=False, include_internal=True
        )
        assert premature.classical_guidance is None
        (internal_only,) = attach_period_diagonal_retracement(
            (clean,),
            bundle,
            as_of=bundle.as_of,
            live=False,
            include_target=False,
            include_internal=True,
        )
        guidance = WaveRelation.model_validate_json(
            internal_only.model_dump_json()
        ).classical_guidance
        assert len(guidance.observations) == 2 and not guidance.targets


def test_mirrored_diagonal_retracements_stay_on_their_own_parent_when_issued(tmp_path):
    source, points = b13_tape()
    bars = tuple(
        bar.model_copy(
            update={
                "open": round(400 - bar.open, 4),
                "close": round(400 - bar.close, 4),
                "low": round(400 - bar.high, 4),
                "high": round(400 - bar.low, 4),
            }
        )
        for bar in source.bars
    )
    run = run_b13_brief(source.model_copy(update={"bars": bars, "raw_bars": bars}), points)
    archive = publish_brief(run, tmp_path, formats=("md",), renderer="svg")
    saved, _ = read_brief_report(archive)
    for parent, expected in (("A", 285.87386), ("C", 300)):
        witnesses = tuple(
            row
            for row in saved.wave_relations
            if row.parent_wave_label == parent
            and row.status == "VERIFIED"
            and row.structure is not None
            and row.structure.nodes[0].pattern_type == "DIAGONAL"
            and tuple(p.pivot.index for p in row.structure.nodes[0].points) == points
        )
        assert witnesses
        for row in witnesses:
            (target,) = row.classical_guidance.targets
            assert (target.price, target.direction, target.anchor.price) == (expected, "UP", 233.99)
            assert target.parent_relation_key == row.guidance_owner
            assert [r.value for r in row.classical_guidance.observations] == [22 / 50, 13 / 30]
            assert all(bar.high < expected for bar in run.prepared.raw_bars[points[-1] + 1 :])


def test_five_three_leading_profile_is_found_and_issued_but_not_reused_for_ending(tmp_path):
    source, points = b13_tape(subdivisions="53535")
    run = run_b13_brief(source, points)
    assert run.weekly_result.status == "OK" and not run.weekly_result.diagnostics.search_truncated
    diagonal_relations = tuple(
        row
        for row in run.brief.wave_relations
        if row.status == "VERIFIED"
        and row.structure is not None
        and row.structure.nodes[0].pattern_type == "DIAGONAL"
        and tuple(p.pivot.index for p in row.structure.nodes[0].points) == points
    )
    assert any(row.parent_wave_label == "A" for row in diagonal_relations)
    for leading in diagonal_relations:
        root, *descendants = leading.structure.nodes
        assert leading.parent_wave_label in {"1", "A"} and root.diagonal_role == "LEADING"
        assert root.diagonal_subdivision == "53535"
        nodes = {node.node_id: node for node in descendants}
        assert [nodes[leg.child_node_id].pattern_type for leg in root.child_links] == [
            "IMPULSE",
            "ZIGZAG_ABC",
            "IMPULSE",
            "ZIGZAG_ABC",
            "IMPULSE",
        ]
    archive = publish_brief(run, tmp_path, formats=("md", "html"), renderer="plotly")
    brief, result = read_brief_report(archive)
    assert all(row in brief.wave_relations for row in diagonal_relations)
    assert result.result_digest == run.result.result_digest
    for name in ("report.md", "index.html"):
        rendered = (archive / name).read_text()
        assert "引导楔形（53535）" in rendered and "终结楔形（53535）" not in rendered


def test_expanding_leading_diagonal_is_automatically_found_inside_wave_one(tmp_path):
    tail = tuple(171 - k for k in (5, 8, 10, 13, 16, 20, 24, 27, 29, 30, 31, 33, 34))
    source, points = b13_tape((100, 130, 112, 154, 119, 171), tail=tail)
    run = run_b13_brief(source, points)
    assert run.weekly_result.status == "OK" and not run.weekly_result.diagnostics.search_truncated
    wave_ones = tuple(
        row
        for row in run.brief.wave_relations
        if row.status == "VERIFIED"
        and row.parent_wave_label == "1"
        and row.structure is not None
        and row.structure.nodes[0].pattern_type == "DIAGONAL"
        and tuple(p.pivot.index for p in row.structure.nodes[0].points) == points
    )
    assert wave_ones
    weekly = {scenario.scenario_id: scenario for scenario in run.weekly_result.scenarios}
    for wave_one in wave_ones:
        child = wave_one.structure.nodes[0]
        parent = wave_one.parent_evidence or weekly[wave_one.weekly_scenario_id]
        assert parent.pattern_type == "IMPULSE"
        assert child.diagonal_role == "LEADING" and child.diagonal_geometry == "EXPANDING"
        assert child.diagonal_subdivision == "33333"
    archive = publish_brief(run, tmp_path, formats=("md", "html"), renderer="plotly")
    brief, _ = read_brief_report(archive)
    assert all(row in brief.wave_relations for row in wave_ones)
    for name in ("report.md", "index.html"):
        assert "引导楔形（33333）" in (archive / name).read_text()


@pytest.mark.parametrize(
    ("leading_prices", "prices", "parent_type", "label"),
    (
        ((), (61, 91, 74, 131, 100, 166.01), "IMPULSE", "5"),
        ((80, 145), (110, 136, 100, 166.01), "FLAT", "C"),
    ),
    ids=("wave-five", "flat-c"),
)
def test_ending_diagonal_is_issued_for_each_exact_parent_not_only_abc(
    leading_prices, prices, parent_type, label, tmp_path
):
    tail = tuple(prices[-1] - k for k in (5, 8, 10, 13, 16, 20, 24, 27, 29, 30, 31, 33, 34))
    source, points = b13_tape(prelude=parent_stem((*leading_prices, *prices[:-1]), 10), tail=tail)
    run = run_b13_brief(source, points)
    assert run.weekly_result.status == "OK" and not run.weekly_result.diagnostics.search_truncated
    weekly = {item.scenario_id: item for item in run.weekly_result.scenarios}
    proved = []
    for row in run.brief.wave_relations:
        if row.status != "VERIFIED" or row.structure is None:
            continue
        root = row.structure.nodes[0]
        if root.pattern_type != "DIAGONAL" or tuple(p.pivot.index for p in root.points) != points:
            continue
        parent = row.parent_evidence or weekly[row.weekly_scenario_id]
        parent_waves = parent.waves if row.parent_evidence else parent.completed_waves
        proved.append((row, parent.pattern_type, tuple(w.pivot.price for w in parent_waves), root))
    (ending,) = (
        row
        for row, pattern, stem, _ in proved
        if (pattern, row.parent_wave_label, stem) == (parent_type, label, prices)
    )
    if parent_type == "IMPULSE":
        assert any(
            (pattern, row.parent_wave_label, root.diagonal_role) == ("ZIGZAG_ABC", "C", "ENDING")
            for row, pattern, _, root in proved
        )
    node = ending.structure.nodes[0]
    assert (node.diagonal_role, node.diagonal_subdivision) == ("ENDING", "33333")
    assert [p.bar_id for p in node.points] == [run.prepared.raw_bars[i].bar_id for i in points]
    archive = publish_brief(run, tmp_path, formats=("md", "html"), renderer="plotly")
    brief, result = read_brief_report(archive)
    assert ending in brief.wave_relations and result.result_digest == run.result.result_digest
    for name in ("report.md", "index.html"):
        assert (
            f"浪 {label} · 日线历史区间 · 已验证 · 终结楔形（33333）"
            in (archive / name).read_text()
        )


@pytest.mark.parametrize(
    ("final", "subdivisions", "expected"),
    (
        (165.99, "33333", "TRUNCATED"),
        (166.00, "33333", "TRUNCATED"),
        (166.01, "33333", "PROGRESS"),
        (165.99, "33335", None),
    ),
    ids=("short-one-tick", "exact-touch", "progress-one-tick", "missing-final-zigzag"),
)
def test_short_fifth_is_proved_and_explained_in_a_normal_diagonal_brief(
    final, subdivisions, expected, tmp_path, capsys
):
    tail = tuple(final - k for k in (5, 8, 10, 13, 16, 20, 24, 27, 29, 30, 31, 33, 34))
    source, points = b13_tape(
        (100, 150, 128, 166, 145, final),
        prelude=parent_stem((61, 91, 74, 131, 100), 10),
        tail=tail,
        subdivisions=subdivisions,
    )
    run = run_b13_brief(source, points)
    assert run.weekly_result.status == "OK" and not run.weekly_result.diagnostics.search_truncated
    weekly = {item.scenario_id: item for item in run.weekly_result.scenarios}
    verified = []
    for row in run.brief.wave_relations:
        if row.status != "VERIFIED" or row.structure is None:
            continue
        node = row.structure.nodes[0]
        if node.pattern_type == "DIAGONAL" and tuple(p.pivot.index for p in node.points) == points:
            parent = row.parent_evidence or weekly[row.weekly_scenario_id]
            verified.append((row, parent.pattern_type, node))

    text = (
        f"收缩终结楔形第五浪截短 · 浪5终点 {final:g} 未越过浪3终点 166"
        if final <= 166
        else "楔形第五浪正常推进 · 浪5终点 166.01 越过浪3终点 166"
    )
    archive = publish_brief(run, tmp_path, formats=("md", "html"), renderer="plotly")
    brief, result = read_brief_report(archive)
    assert result.result_digest == run.result.result_digest
    for name in ("report.md", "index.html"):
        assert (text in (archive / name).read_text()) == (expected is not None)

    if expected is None:
        assert not verified
        # Separately check that broad search's truncation does not explain this negative.
        bundle = run.prepared
        atr = calculate(bundle.bars).atr
        zigzags = tuple(
            extract(bundle.bars, atr, scale, prefix_availability=True) for scale in (0.04, 0.8, 3.5)
        )
        native = {p.index: p for zz in reversed(zigzags) for p in zz.confirmed}
        budget = SearchBudget(25000)
        match = match_interval(
            native[points[0]],
            native[points[-1]],
            ("DIAGONAL",),
            bundle.bars,
            zigzags,
            as_of=bundle.as_of,
            depth=1,
            budget=budget,
            classical=True,
            raw_bars=bundle.raw_bars,
            parent_path=(ParentSlot("IMPULSE", 5),),
        )
        assert not budget.truncated and match.status == "PENDING"
        return

    if expected == "TRUNCATED":
        assert {(pattern, row.parent_wave_label) for row, pattern, _ in verified} == {
            ("IMPULSE", "5"),
            ("ZIGZAG_ABC", "C"),
        }
    else:
        assert {node.diagonal_role for _, _, node in verified} == {"LEADING", "ENDING"}
    for row, _, node in verified:
        assert row in brief.wave_relations
        assert node.fifth_ending == expected and node.diagonal_subdivision == "33333"
        assert [p.bar_id for p in node.points] == [source.raw_bars[i].bar_id for i in points]
        by_id = {rule.rule_id: rule for rule in node.rules}
        progress = by_id["W5_PROGRESS"]
        assert (progress.observed, progress.boundary) == (final, 166)
        if expected == "TRUNCATED":
            proof, wick = by_id[SHORT_FIFTH_PROOF], by_id["TRUNCATION_RANGE"]
            fifth = next(leg for leg in node.child_links if leg.wave_label == "5")
            child = next(p for p in row.structure.nodes if p.node_id == proof.explanation_node_id)
            assert proof.status == wick.status == "PASS" and fifth.child_node_id == child.node_id
            assert child.pattern_type == "ZIGZAG_ABC" and child.status == "VERIFIED"
            assert wick.observed == final and wick.evidence_bar_ids == (
                source.bars[points[-1]].bar_id,
            )
            assert max(proof.known_at, wick.known_at) <= row.relative_degree.known_at <= brief.as_of
        else:
            assert not {SHORT_FIFTH_PROOF, "TRUNCATION_RANGE"} & by_id.keys()
    if expected == "TRUNCATED":
        no_guides = brief.model_copy(
            update={
                "wave_relations": tuple(
                    row.model_copy(update={"classical_guidance": None})
                    for row in brief.wave_relations
                )
            }
        )
        render_brief(no_guides, result)
        terminal = capsys.readouterr().out
        assert "跨周期形态核对" in terminal and "收缩终结楔形第五浪截短" in terminal


def test_b13_relation_guidance_requires_visible_exact_child_bars(b13):
    run, positions = b13
    original = _proved_abc(run, positions)["C"]
    row = original.model_copy(update={"classical_guidance": None})
    known = row.relative_degree.known_at
    bundle = run.prepared
    (linear_only,) = attach_period_ending_guidance(
        (row,), bundle, as_of=bundle.as_of, live=False, include_log=False
    )
    assert tuple(rail.axis for rail in linear_only.classical_guidance.channels) == ("LINEAR",)
    assert WaveRelation.model_validate_json(linear_only.model_dump_json()) == linear_only
    (early,) = attach_period_ending_guidance(
        (row,), bundle, as_of=known - timedelta(seconds=1), live=False
    )
    assert early.classical_guidance is None
    source = list(bundle.raw_bars)
    first = source[positions[1]]
    source[positions[1]] = first.model_copy(update={"volume": first.volume + 1})
    different = bundle.model_copy(update={"raw_bars": tuple(source)})
    (rejected,) = attach_period_ending_guidance(
        (original,), different, as_of=bundle.as_of, live=False
    )
    assert rejected.classical_guidance is None
    late_at = bundle.as_of + timedelta(seconds=23)
    source = tuple(
        bar.model_copy(update={"observed_at": late_at}) if index == positions[-1] + 1 else bar
        for index, bar in enumerate(bundle.raw_bars)
    )
    delayed = bundle.model_copy(update={"raw_bars": source})
    (before,) = attach_period_ending_guidance((row,), delayed, as_of=bundle.as_of, live=True)
    assert not before.classical_guidance or not any(
        e.kind == "REENTRY_CONFIRMED" for e in before.classical_guidance.channel_events
    )
    (after,) = attach_period_ending_guidance((row,), delayed, as_of=late_at, live=True)
    assert after.classical_guidance is not None
    returns = tuple(
        e for e in after.classical_guidance.channel_events if e.kind == "REENTRY_CONFIRMED"
    )
    assert returns and all(e.known_at == late_at for e in returns)


def test_exact_proof_replaces_only_its_own_displayed_partition(b13):
    run, positions = b13
    proof = _proved_abc(run, positions)["C"].model_copy(update={"daily_scenario_id": None})
    root = proof.structure.nodes[0]
    waves = tuple(WaveLabel(label=str(i), pivot=point.pivot) for i, point in enumerate(root.points))
    faithful = WaveScenario.model_construct(
        scenario_id="same",
        stage="COMPLETE",
        pattern_type="DIAGONAL",
        variant=root.variant,
        completed_waves=waves,
    )
    shifted = waves[2].pivot.model_copy(update={"price": waves[2].pivot.price - 0.01})
    alternate = faithful.model_copy(
        update={
            "scenario_id": "different",
            "completed_waves": (
                *waves[:2],
                waves[2].model_copy(update={"pivot": shifted}),
                *waves[3:],
            ),
        }
    )
    pending = [
        WaveRelation(
            weekly_scenario_id=proof.weekly_scenario_id,
            parent_wave_label="C",
            weekly_point_ids=proof.weekly_point_ids,
            daily_scenario_id=item.scenario_id,
            daily_point_ids=proof.daily_point_ids,
            relation="EXACT_LEG",
            status="PROVISIONAL",
        )
        for item in (faithful, alternate)
    ]
    bound = _bind_exact_proofs([*pending, proof], (faithful, alternate))
    assert {(row.daily_scenario_id, row.status) for row in bound} == {
        ("same", "VERIFIED"),
        ("different", "PROVISIONAL"),
    }
