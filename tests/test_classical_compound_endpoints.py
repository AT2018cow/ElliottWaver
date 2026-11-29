"""Live-shaped price prefixes for compound staging and non-binding comparisons."""

import hashlib
import json
from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_classical_motive_boundaries import _source
from test_classical_triangle_boundaries import _path
from test_compound_capacity import _component
from test_period_triangle_thrust import period_triangle_tape

from elliottwaver.brief import build_brief
from elliottwaver.compound_grammar import COMPOUND_PROOF
from elliottwaver.config import Settings
from elliottwaver.engine.hierarchical import build_structure
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules
from elliottwaver.engine.projector import project_with_gates
from elliottwaver.engine.templates import WXY, WXYXZ, ZIGZAG
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import AnalysisResult, WaveStructure
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.brief_formatter import (
    brief_html,
    publish_brief,
    read_brief_report,
    structure_evidence,
)
from elliottwaver.visualization.brief_text import candidate_title
from elliottwaver.visualization.report_formatter import publish_report


def _compound(prices, direction):
    points, ticks = [prices[0]], [0]
    for price in prices[1:]:
        _component(points, price, "Z")
        ticks.append(len(points) - 1)
    points.append(points[-1] - 8)
    if direction < 0:
        points = [round(350 - p, 2) for p in points]
    source, req, cfg, native = _source(points, direction)
    return source, req, cfg, tuple(native[i] for i in ticks)


def _build(source, req, ends, direction, template, stage="COMPLETE"):
    bundle, req, waves, pivots = _path(source, req, ends, stage)
    variant = "DOUBLE_ZIGZAG" if template is WXY else "TRIPLE_ZIGZAG"
    rules = dict(
        candidate_rules(
            template,
            pivots,
            bundle.bars,
            direction,
            stage,
            bundle.instrument.tick_size,
            True,
            classical=True,
            evidence_bars=bundle.raw_bars,
        )
    )[variant]
    cand = Candidate(
        template,
        pivots if stage == "COMPLETE" else pivots[:-1],
        pivots[-1],
        direction,
        stage,
        rules,
        (0.035,),
        variant,
    )
    work = SearchBudget(3200)
    tree = build_structure(
        cand,
        bundle.bars,
        waves,
        as_of=req.as_of,
        coordinate_id=bundle.provenance.price_coordinate_id,
        depth=1,
        budget=work,
        classical=True,
        raw_bars=bundle.raw_bars,
        variant=variant,
    )
    assert not work.truncated
    return bundle, req, cand, WaveStructure.model_validate_json(tree.model_dump_json())


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(
    ("x", "y", "ratio", "relation", "advance"),
    [
        (132, 139, 0.2, "INSIDE", -1),
        (100, 140, 1.0, "TOUCH", 0),
        (99.99, 141, 1.00025, "PAST", 1),
    ],
)
def test_endpoint_guide_does_not_restore_old_group_rules(direction, x, y, ratio, relation, advance):
    source, req, _, ends = _compound((100, 140, x, y), direction)
    bundle, req, cand, tree = _build(source, req, ends, direction, WXY)
    assert tree.status == "VERIFIED"
    root = tree.nodes[0]
    x_fact, y_fact = root.compound_endpoints
    assert (x_fact.label, x_fact.value, x_fact.origin_relation) == ("X", ratio, relation)
    assert (y_fact.label, y_fact.value, y_fact.origin_relation) == ("Y", advance, None)
    assert x_fact.bar_ids == tuple(bundle.raw_bars[i].bar_id for i in ends[:3])
    assert y_fact.bar_ids == tuple(bundle.raw_bars[ends[i]].bar_id for i in (1, 3))
    assert x_fact.known_at == cand.points[2].confirmed_at
    assert y_fact.known_at == cand.points[3].confirmed_at
    assert not {"X_RETRACE", "X_ORIGIN", "Y_BEYOND_W"} & {r.rule_id for r in root.rules}
    projection = project_with_gates(
        cand,
        bundle.bars,
        1,
        bundle.provenance.price_coordinate_id,
        req.as_of,
        bundle.instrument.tick_size,
        variant=cand.variant,
        exact_percentages=True,
    )
    assert not any(c.role == "INVALIDATION" for c in projection.conditions)
    display = "\n".join(structure_evidence(tree))
    assert f"X 回撤 {ratio:.2%}" in display and "不作淘汰" in display
    if advance < 0:
        assert "Y 未越前一作用段终点" in display
    forged = tree.model_dump(mode="json")
    forged["nodes"][0]["compound_endpoints"][0]["value"] = ratio + 0.1
    with pytest.raises(ValidationError, match="match their confirmed endpoints"):
        WaveStructure.model_validate(forged)


@pytest.mark.parametrize("direction", (1, -1))
def test_two_connectors_have_separate_prefix_evidence_and_z_is_not_backfilled(direction):
    source, req, _, ends = _compound((100, 148, 138.4, 160, 150, 168), direction)
    for stage, count, labels in (
        ("X2_DEVELOPING", 5, ("X1", "Y")),
        ("Z_DEVELOPING", 6, ("X1", "Y", "X2")),
        ("COMPLETE", 6, ("X1", "Y", "X2", "Z")),
    ):
        _, cutoff, _, tree = _build(source, req, ends[:count], direction, WXYXZ, stage)
        root = tree.nodes[0]
        assert root.stage == stage
        assert tuple(v.label for v in root.compound_endpoints) == labels
        assert all(row.known_at <= cutoff.as_of for row in root.compound_endpoints)
        assert (tree.status == "VERIFIED") == (stage == "COMPLETE")
        if "X2" in labels:
            assert root.compound_endpoints[0].bar_ids != root.compound_endpoints[2].bar_ids


@pytest.mark.parametrize("retention", ("first_seen", "stratified_v1"))
def test_regular_search_keeps_a_closed_double_and_a_developing_triple_on_the_same_prefix(retention):
    source, req, cfg, ends = _compound((100, 148, 138.4, 160, 150, 168), 1)
    cfg = cfg.model_copy(
        update={
            "analysis": cfg.analysis.model_copy(
                update={"scales": (0.035, 0.8, 3.5), "min_anchor_bars": 6}
            ),
            "search": cfg.search.model_copy(
                update={
                    "max_bridge_intervals": 21,
                    "max_expansions": 6200,
                    "classical_retention_policy": retention,
                }
            ),
        }
    )
    early = req.model_copy(update={"as_of": source.bars[ends[3] + 1].usable_at})
    context = AnalysisService(cfg).analyze_with_context(early, prepare_bundle(early, source))
    rows = tuple(
        row
        for row in context.qualified
        if tuple(p.pivot.index for p in row.completed_waves) == ends[:4]
    )
    matched = {(row.pattern_type, row.stage) for row in rows}
    assert matched >= {("WXY", "COMPLETE"), ("WXYXZ", "X2_DEVELOPING")}
    titles = {candidate_title(s) for s in rows}
    assert "上涨双重复合调整 WXY（组件待证） · 轮廓已闭合" in titles
    assert "上涨三重复合调整 WXYXZ（组件待证） · X2 浪进行中" in titles
    assert all("双锯齿" not in t for t in titles if "组件待证" in t)
    assert not any(
        row.pattern_type == "WXYXZ"
        and row.stage == "COMPLETE"
        and tuple(p.pivot.index for p in row.completed_waves) == ends
        for row in context.qualified
    )


@pytest.mark.parametrize(
    "phase,stage,labels",
    (
        (3, "X2_DEVELOPING", ("X1", "Y")),
        (4, "Z_DEVELOPING", ("X1", "Y", "X2")),
        (5, "COMPLETE", ("X1", "Y", "X2", "Z")),
    ),
)
@pytest.mark.parametrize("retention", ("first_seen", "stratified_v1"))
def test_regular_archives_keep_compound_stage_evidence_outside_ranked_cards(
    phase, stage, labels, tmp_path, retention
):
    source, request, cfg, ends = _compound((100, 148, 138.4, 160, 150, 168), 1)
    cfg = cfg.model_copy(
        update={
            "analysis": cfg.analysis.model_copy(
                update={"scales": (0.035, 0.8, 3.5), "min_anchor_bars": 6}
            ),
            "search": cfg.search.model_copy(
                update={
                    "max_bridge_intervals": 21,
                    "max_expansions": 6200,
                    "classical_retention_policy": retention,
                }
            ),
        }
    )
    close = source.bars[ends[phase] + 1]
    early = request.model_copy(update={"as_of": close.usable_at, "top_k": 3})
    run = build_brief(early, source, cfg, include_weekly=False, check_windows=False)
    result = run.result

    def exact(rows):
        found = {}
        for detail in rows:
            root = detail.root
            fixed = root.points if root.stage == "COMPLETE" else root.points[:-1]
            if tuple(p.pivot.index for p in fixed) == ends[: phase + 1]:
                found[root.pattern_type, root.stage] = detail
        return found

    details = exact(result.compound_stage_details)
    reading = details["WXYXZ", stage]
    assert reading.scenario_id not in {row.scenario_id for row in result.scenarios}
    assert tuple(row.label for row in reading.root.compound_endpoints) == labels
    assert reading.root.compound_endpoints[0].bar_ids == tuple(
        source.raw_bars[i].bar_id for i in ends[:3]
    )
    if "X2" in labels:
        x2 = reading.root.compound_endpoints[2]
        assert x2.bar_ids == tuple(source.raw_bars[i].bar_id for i in ends[2:5])
    if stage != "COMPLETE":
        assert reading.root.points[-1].pivot.state != "CONFIRMED"
        assert reading.structure.status != "VERIFIED"
        assert not any(
            row.root.pattern_type == "WXYXZ"
            and row.root.stage == "COMPLETE"
            and tuple(p.pivot.index for p in row.root.points[:4]) == ends[:4]
            for row in result.compound_stage_details
        )
    if phase == 3:
        closed = details["WXY", "COMPLETE"]
        assert closed.root.points == reading.root.points[:4]
        if retention == "first_seen":
            assert closed.structure.status == "SEARCH_LIMITED"
        else:
            # The fixture contains three disjoint 5-3-5 zigzags. The new
            # policy has time to check them even though geometry is capped.
            assert closed.structure.status == "VERIFIED"
            assert (
                result.status == "SEARCH_LIMITED"
                and result.diagnostics.root_retention.proof_reserve > 0
            )
            nodes = {node.node_id: node for node in closed.structure.nodes}
            expected_ends = (
                (100, 126.4, 116.8, 148),
                (148, 142.72, 144.64, 138.4),
                (138.4, 150.28, 145.96, 160),
            )
            for i, (link, expected) in enumerate(
                zip(closed.root.child_links, expected_ends, strict=True)
            ):
                zigzag = nodes[link.child_node_id]
                assert link.status == zigzag.status == "VERIFIED"
                assert zigzag.points[0] == closed.root.points[i]
                assert zigzag.points[-1] == closed.root.points[i + 1]
                assert tuple(point.pivot.price for point in zigzag.points) == expected
                for subdivision, expected_size in zip(zigzag.child_links, (6, 4, 6), strict=True):
                    leaf = nodes[subdivision.child_node_id]
                    assert subdivision.status == leaf.status == "VERIFIED"
                    assert len(leaf.points) == expected_size
                    assert all(
                        point.pivot.confirmed_at <= early.as_of
                        and point.bar_id == source.raw_bars[point.pivot.index].bar_id
                        for point in leaf.points
                    )
    prefix = source.model_copy(
        update={
            "bars": source.bars[: ends[phase] + 2],
            "raw_bars": source.raw_bars[: ends[phase] + 2],
            "as_of": close.usable_at,
        }
    )
    physically_cut = AnalysisService(cfg).analyze_with_context(early, prepare_bundle(early, prefix))
    assert exact(physically_cut.result.compound_stage_details) == details

    analysis = publish_report(
        result, run.prepared, tmp_path, formats=("md", "html"), renderer="svg"
    )
    brief = publish_brief(run, tmp_path, formats=("md", "html"), renderer="svg")
    manifest = json.loads((analysis / "manifest.json").read_text())
    assert (
        manifest["files"]["analysis.json"]
        == hashlib.sha256((analysis / "analysis.json").read_bytes()).hexdigest()
    )
    saved = AnalysisResult.model_validate_json((analysis / "analysis.json").read_text())
    _, saved_brief = read_brief_report(brief)
    assert (
        exact(saved.compound_stage_details) == exact(saved_brief.compound_stage_details) == details
    )
    text = {3: "同一正统前缀另有闭合 WXY", 4: "Z 浪进行中", 5: "轮廓已闭合"}[phase]
    for file in (
        analysis / "report.md",
        analysis / "chart.html",
        brief / "report.md",
        brief / "index.html",
    ):
        assert "复合调整阶段" in file.read_text() and text in file.read_text()
    if phase < 5:
        forged = saved.model_dump(mode="json")
        row = next(
            row
            for row in forged["compound_stage_details"]
            if row["scenario_id"] == reading.scenario_id
        )
        row["structure"]["nodes"][0]["stage"] = "COMPLETE"
        with pytest.raises(ValidationError, match="compound stage"):
            AnalysisResult.model_validate(forged)
    if phase == 3:
        archive_data = saved.model_dump(mode="json")
        item = next(
            row
            for row in archive_data["compound_stage_details"]
            if row["scenario_id"] == reading.scenario_id
        )
        nodes = item["structure"]["nodes"]
        delayed_id = nodes[0]["points"][0]["bar_id"]
        for node in nodes:
            for point in node["points"]:
                if point["bar_id"] == delayed_id:
                    point["extreme_observed_at"] = (saved.as_of + timedelta(days=1)).isoformat()
        # Historical downloads can carry later receipt dates. A LIVE reading
        # cannot use that same receipt until it was actually observed.
        AnalysisResult.model_validate(archive_data)
        archive_data["mode"] = "LIVE"
        with pytest.raises(ValidationError, match="wave proof is outside .* receipt cutoff"):
            AnalysisResult.model_validate(archive_data)


def _native_compound_period(shapes, levels=(135, 147, 127, 140, 120)):
    base, marks = period_triangle_tape()
    origin = marks[3]
    prices = [160.0]
    for price, shape in zip(levels, shapes, strict=True):
        _component(prices, price, shape)
    prices.extend(
        (
            124,
            128,
            132,
            137,
            142,
            148,
            152,
            159,
            168,
            176,
            174,
            173,
            171,
            167,
            166,
            163,
            162,
            164,
            165,
            166,
            168,
        )
    )
    bars = base.bars[:origin] + tuple(
        old.model_copy(update=dict(open=p, high=p, low=p, close=p))
        for old, p in zip(base.bars[origin : origin + len(prices)], prices, strict=True)
    )
    source = base.model_copy(
        update=dict(
            bars=bars,
            raw_bars=bars,
            as_of=bars[-1].end_at,
            provenance=base.provenance.model_copy(
                update=dict(basis_date=bars[-1].session_date, requested_end=bars[-1].session_date)
            ),
        )
    )
    req = AnalysisRequest(
        symbol="SPX",
        mode="FROZEN_DATA_REPLAY",
        as_of=source.as_of,
        anchor=bars[origin].session_date,
    )
    settings = Settings(
        analysis=dict(
            engine_profile="classical_v1",
            scales=(0.035, 0.85, 1.7, 2.8),
            top_k=20,
            max_anchors=6,
            min_anchor_bars=6,
        ),
        search=dict(
            max_expansions=12000, max_subwave_depth=1, beam_width=16, max_bridge_intervals=5
        ),
        scoring=dict(min_quality=0, min_coverage=0, unclear_below=0),
    )
    return source, req, settings, origin


def test_daily_weekly_brief_discloses_a_native_horizontal_double(tmp_path):
    source, req, settings, origin = _native_compound_period("FZFZF")
    run = build_brief(req, source, settings, include_weekly=True, check_windows=False)
    archive = publish_brief(run, tmp_path, formats=("md",), renderer="svg")
    brief, result = read_brief_report(archive)
    found = tuple(
        row
        for row in brief.wave_relations
        if row.structure
        and row.structure.nodes[0].variant == "DOUBLE_THREE"
        and row.status == "VERIFIED"
        and tuple(p.pivot.index for p in row.structure.nodes[0].points)
        == (origin - 36, origin, origin + 11, origin + 24)
    )
    assert found
    for row in found:
        root = row.structure.nodes[0]
        children = {node.node_id: node.pattern_type for node in row.structure.nodes[1:]}
        audit = tuple((link.wave_label, children[link.child_node_id]) for link in root.child_links)
        assert row.parent_wave_label == "B"
        assert audit == (("W", "FLAT"), ("X", "FLAT"), ("Y", "ZIGZAG_ABC"))
        assert any(rule.rule_id == COMPOUND_PROOF and rule.status == "PASS" for rule in root.rules)
        assert all(source.raw_bars[p.pivot.index].bar_id == p.bar_id for p in root.points)
        (comparison,) = row.ratio_multiples
        assert comparison.method == "three_y_vs_w" and comparison.references == (0.618, 1)
        assert comparison.ratio == pytest.approx(12 / 57.35)
    for rendered in ((archive / "report.md").read_text(), brief_html(brief, result)):
        assert "双重三浪 WXY · W 扩展平台形 / X 平台形 / Y 锯齿形 ABC" in rendered
        assert "历史父腿的 双重三浪 WXY 分段已验证" in rendered
        assert "横向组合 Y / W · 点数实测 0.209" in rendered


@pytest.mark.parametrize(
    "shapes,variant,offsets,levels,expected,title",
    (
        (
            "FFFFF",
            "TRIPLE_THREE",
            (0, 11, 22, 33, 44, 55),
            (135, 147, 127, 140, 120),
            ("FLAT",) * 5,
            "三重三浪 WXYXZ · W 平台形 / X1 平台形 / Y 平台形 / X2 平台形 / Z 平台形",
        ),
        (
            "ZFZFZ",
            "TRIPLE_ZIGZAG",
            (0, 13, 24, 37, 48, 61),
            (135, 140, 137, 140, 120),
            ("ZIGZAG_ABC", "FLAT", "ZIGZAG_ABC", "FLAT", "ZIGZAG_ABC"),
            "三重锯齿 WXYXZ · W 锯齿形 ABC / X1 平台形 / Y 锯齿形 ABC / X2 平台形 / Z 锯齿形 ABC",
        ),
    ),
)
def test_daily_weekly_brief_issues_both_native_triple_types(
    tmp_path, shapes, variant, offsets, levels, expected, title
):
    source, req, settings, origin = _native_compound_period(shapes, levels)
    bars = source.raw_bars
    indices = tuple(origin + i for i in offsets)
    run = build_brief(req, source, settings, include_weekly=True, check_windows=False)
    folder = publish_brief(run, tmp_path, formats=("md",), renderer="svg")
    brief, result = read_brief_report(folder)
    target = [
        r
        for r in brief.wave_relations
        if r.status == "VERIFIED"
        and r.structure
        and r.structure.nodes[0].pattern_type == "WXYXZ"
        and tuple(p.pivot.index for p in r.structure.nodes[0].points) == indices
    ]
    assert target and any(row.parent_wave_label == "4" for row in target)
    assert not any(row.parent_wave_label == "C" for row in target)
    for row in target:
        root, *nodes = row.structure.nodes
        assert root.stage == "COMPLETE" and root.variant == variant
        assert tuple(p.pivot.price for p in root.points) == (160, *levels)
        assert row.daily_point_ids == tuple(bars[index].bar_id for index in indices)
        assert row.relative_degree.known_at <= brief.as_of
        legs = root.child_links
        assert tuple(k.wave_label for k in legs) == ("W", "X1", "Y", "X2", "Z")
        by_id = {node.node_id: node for node in nodes}
        assert tuple(by_id[k.child_node_id].pattern_type for k in legs) == expected
        assert any(r.rule_id == COMPOUND_PROOF and r.status == "PASS" for r in root.rules)
        assert not {"X_RETRACE", "X_ORIGIN", "Y_BEYOND_W"} & {r.rule_id for r in root.rules}
        ratios = row.ratio_multiples
        directional = variant == "TRIPLE_ZIGZAG"
        assert [x.method for x in ratios] == (
            ["zigzag_y_vs_w", "zigzag_z_vs_y"] if directional else ["three_y_vs_w", "three_z_vs_y"]
        )
        assert [x.ratio for x in ratios] == ([3 / 25, 20 / 3] if directional else [20 / 25, 1])
        assert all(
            x.references == ((0.618, 1, 1.618) if directional else (0.618, 1)) for x in ratios
        )
        assert [tuple(a.bar_id for a in (*x.base, *x.compared)) for x in ratios] == [
            tuple(bars[indices[k]].bar_id for k in pair) for pair in ((0, 1, 2, 3), (2, 3, 4, 5))
        ]
        assert all(x.known_at >= row.relative_degree.known_at for x in ratios)
        if variant == "TRIPLE_ZIGZAG":
            facts = root.compound_endpoints
            # Independent comparisons, in the native descending price axis.
            assert [(f.label, f.value, f.origin_relation) for f in facts] == [
                ("X1", 5 / 25, "INSIDE"),
                ("Y", 135 - 137, None),
                ("X2", 3 / 3, "TOUCH"),
                ("Z", 137 - 120, None),
            ]
            assert [f.bar_ids for f in facts] == [
                tuple(bars[indices[i]].bar_id for i in positions)
                for positions in ((0, 1, 2), (1, 3), (2, 3, 4), (3, 5))
            ]
    reports = (folder / "report.md").read_text(), brief_html(brief, result)
    for rendered in reports:
        assert title in rendered
        assert f"历史父腿的 {title.split(' · ')[0]} 分段已验证" in rendered
        assert ("多重锯齿 Z / Y" if variant == "TRIPLE_ZIGZAG" else "横向组合 Z / Y") in rendered
    if variant == "TRIPLE_ZIGZAG":
        for rendered in reports:
            assert "X1 回撤 20.00% · 未触前一作用段起点" in rendered
            assert "X2 回撤 100.00% · 恰触前一作用段起点" in rendered
            assert "Y 未越前一作用段终点 · 相差 2 点 · 仅为端点对照，不作淘汰" in rendered
        # The three-component ABC is also retained, on the exact same
        # confirmed weekly parent, not mistaken for the five-component proof.
        owners = {(r.weekly_scenario_id, r.parent_wave_label, r.weekly_point_ids) for r in target}
        assert any(
            (r.weekly_scenario_id, r.parent_wave_label, r.weekly_point_ids) in owners
            and r.status == "VERIFIED"
            and r.structure
            and r.structure.nodes[0].pattern_type == "ZIGZAG_ABC"
            and r.daily_point_ids[0] == bars[indices[0]].bar_id
            and r.daily_point_ids[-1] == bars[indices[-1]].bar_id
            for r in brief.wave_relations
        )


def test_legal_compound_connection_does_not_relax_the_outer_zigzag_b_boundary():
    prices, marks = [140.0], [0]
    for price in (100.0, 138.0, 120.0, 141.0, 95.0):
        _component(prices, price, "Z")
        marks.append(len(prices) - 1)
    prices.append(104.0)
    source, req, _, native = _source(prices, -1)
    ends = tuple(native[p] for p in marks)
    _, _, _, compound = _build(source, req, ends[1:5], 1, WXY)
    assert compound.status == "VERIFIED"
    bundle, _, _, pivots = _path(source, req, (ends[0], ends[1], ends[4], ends[5]))
    ((_, rules),) = candidate_rules(
        ZIGZAG,
        pivots,
        bundle.bars,
        -1,
        "COMPLETE",
        bundle.instrument.tick_size,
        True,
        classical=True,
        evidence_bars=bundle.raw_bars,
    )
    origin = next(r for r in rules if r.rule_id == "ZIGZAG_B_ORIGIN")
    assert (origin.status, origin.observed, origin.boundary) == ("FAIL", -141, -140)
    assert origin.evidence_bar_ids == (bundle.raw_bars[ends[4]].bar_id,)
