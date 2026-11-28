"""Extension evidence retained by the ordinary analysis and archive paths."""

from datetime import timedelta
from fractions import Fraction
from statistics import median

import pytest
from pydantic import ValidationError
from test_classical_motive_boundaries import _source

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_result
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.report_formatter import publish_report

_FIVE = (0.29, 0.12, 0.75, 0.49, 1.0)
_OUTER = (100.0, 130.0, 115.0, 168.0, 145.0, 185.0)


def _fixture(direction, expansions=(), *, outer=_OUTER):
    prices, anchors, inner = [outer[0]], [0], {}

    def write(path, end):
        start = prices[-1]
        first = len(prices) - 1
        if path not in expansions:
            prices.append(end)
            return
        indices = [first]
        for number, part in enumerate(_FIVE, 1):
            write((*path, number), round(start + (end - start) * part, 2))
            indices.append(len(prices) - 1)
        inner[path] = tuple(indices)

    for number, endpoint in enumerate(outer[1:], 1):
        write((number,), endpoint)
        anchors.append(len(prices) - 1)
    prices.append(prices[-1] - 8)
    if direction < 0:
        prices = [round(400 - p, 2) for p in prices]
    snapshot, request, settings, idx = _source(prices, direction)
    analysis = settings.analysis.model_copy(
        update={"scales": (0.04, 0.45, 1.6), "min_anchor_bars": 6}
    )
    settings = settings.model_copy(update={"analysis": analysis})
    return (
        snapshot,
        request,
        settings,
        tuple(idx[i] for i in anchors),
        {path: tuple(idx[i] for i in indices) for path, indices in inner.items()},
    )


def _issue_input(snapshot, request, base, depth, output, *, bridge=5):
    search = base.search.model_copy(
        update={"max_subwave_depth": depth, "max_expansions": 50000, "max_bridge_intervals": bridge}
    )
    settings = base.model_copy(update={"search": search})
    prepared = prepare_bundle(request, snapshot)
    context = AnalysisService(settings).analyze_with_context(request, prepared)
    assert not context.result.diagnostics.search_truncated
    folder = publish_report(context.result, prepared, output, formats=("md",))
    readback = AnalysisResult.model_validate_json((folder / "analysis.json").read_text())
    assert readback.result_digest == context.result.result_digest
    assert readback.scenarios == context.result.scenarios
    assert readback.impulse_details == context.result.impulse_details
    return prepared, readback, folder


def _issued(fixture, depth, output, *, bridge=5):
    snapshot, request, base, wanted, _ = fixture
    prepared, report, folder = _issue_input(snapshot, request, base, depth, output, bridge=bridge)
    (issued,) = (
        scenario
        for scenario in report.scenarios
        if scenario.pattern_type == "IMPULSE"
        and scenario.stage == "COMPLETE"
        and tuple(p.pivot.index for p in scenario.completed_waves) == wanted
    )
    return prepared, issued, folder


def _readable_impulses(report):
    trees = [
        scenario.structure
        for scenario in report.scenarios
        if scenario.pattern_type == "IMPULSE" and scenario.stage == "COMPLETE"
    ]
    trees.extend(detail.structure for detail in report.impulse_details)
    return {tuple(p.pivot.index for p in tree.nodes[0].points): tree for tree in trees}


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("extended", (1, 3, 5))
def test_issued_extension_witness_survives_a_deeper_optional_request(direction, extended, tmp_path):
    inputs = _fixture(direction, ((extended,),))
    ends, interior = inputs[-2:]
    expected_inner = interior[extended,]
    proofs = []
    for depth, optional_status in ((1, "VERIFIED"), (2, "PENDING")):
        source, issue, folder = _issued(inputs, depth, tmp_path / str(depth))
        root = issue.structure.nodes[0]
        assert root.status == "PENDING"  # Other legs still don't have their own subdivisions.
        (bracket,) = root.extension_brackets
        (witness,) = bracket.witnesses
        assert witness.leg_number == extended
        leg = root.child_links[extended - 1]
        assert leg.status == "VERIFIED" and leg.child_node_id == witness.child_node_id
        child = next(p for p in issue.structure.nodes if p.node_id == witness.child_node_id)
        assert child.status == optional_status and tuple(p.pivot.index for p in child.points) == (
            expected_inner
        )
        assert [p.bar_id for p in child.points] == [
            source.raw_bars[i].bar_id for i in expected_inner
        ]
        assert witness.known_at == source.bars[expected_inner[-1] + 1].usable_at
        peer_lengths = [
            abs(source.bars[ends[j]].close - source.bars[ends[j - 1]].close)
            for j in (1, 3, 5)
            if j != extended
        ]
        inner_lengths = [
            abs(source.bars[expected_inner[j]].close - source.bars[expected_inner[j - 1]].close)
            for j in (1, 3, 5)
        ]
        assert witness.price_ratio == pytest.approx(median(inner_lengths) / median(peer_lengths))
        assert witness.bar_ratio == 1  # Both unexpanded peers and the inner legs span one bar.
        text = (folder / "report.md").read_text()
        assert f"延长分组备选 · 较常见的单腿 {extended}" in text
        assert f"浪 {extended} 的内部五浪已证" in text
        # Tree IDs carry the deeper child slots. Compare the witnessed count,
        # ratios and clock, while checking the issued link in each tree above.
        proofs.append(
            (witness.leg_number, witness.price_ratio, witness.bar_ratio, witness.known_at)
        )
    assert proofs[0] == proofs[1]


@pytest.mark.parametrize("direction", (1, -1))
def test_an_exact_1618_length_ratio_is_not_an_extension_without_inner_waves(direction, tmp_path):
    # Third leg 48.54 and first leg 30 are exactly 1.618 in either mirror.
    outer = (100, 130, 116, 164.54, 142, 184)
    source, issue, _ = _issued(_fixture(direction, outer=outer), 2, tmp_path)
    root = issue.structure.nodes[0]
    quotes = [Fraction(str(source.raw_bars[p.pivot.index].close)) for p in root.points]
    assert abs((quotes[3] - quotes[2]) / (quotes[1] - quotes[0])) == Fraction(809, 500)
    assert not root.extension_brackets


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(
    ("expansions", "nested_path", "legs", "pairs", "swings"),
    (
        (((1,), (1, 3)), (1, 3), (1,), (), 13),
        (((3,), (3, 5), (5,)), (3, 5), (3, 5), ((3, 5),), 17),
        (((1,), (3,), (5,)), (), (1, 3, 5), ((1, 3), (1, 5), (3, 5)), 17),
    ),
    ids=("nested-13", "two-legs-and-nested-17", "three-local-witnesses-no-triple"),
)
def test_normal_archive_retains_nested_extensions_and_legal_same_degree_groups(
    direction, expansions, nested_path, legs, pairs, swings, tmp_path
):
    inputs = _fixture(direction, expansions)
    expected, inner_points = inputs[-2:]
    assert expected[-1] - expected[0] == swings
    source, req, settings, _, _ = inputs
    source, report, folder = _issue_input(source, req, settings, 2, tmp_path, bridge=17)
    root, *rest = _readable_impulses(report)[expected].nodes
    nodes = {node.node_id: node for node in rest}
    groups = {
        tuple(witness.leg_number for witness in group.witnesses)
        for group in root.extension_brackets
    }
    assert groups == {(leg,) for leg in legs} | set(pairs)
    root_children = {
        witness.leg_number: nodes[witness.child_node_id]
        for group in root.extension_brackets
        for witness in group.witnesses
    }
    for leg, child in root_children.items():
        assert [point.bar_id for point in child.points] == [
            source.raw_bars[i].bar_id for i in inner_points[leg,]
        ]
    if nested_path:
        owner, number = nested_path
        (inner_group,) = root_children[owner].extension_brackets
        (inner,) = inner_group.witnesses
        grandchild = nodes[inner.child_node_id]
        assert inner.leg_number == number
        assert grandchild.node_id != root_children[owner].node_id
        assert [point.bar_id for point in grandchild.points] == [
            source.raw_bars[i].bar_id for i in inner_points[nested_path]
        ]
        outer_at = next(
            witness.known_at
            for group in root.extension_brackets
            for witness in group.witnesses
            if witness.leg_number == owner
        )
        assert inner.known_at == source.bars[inner_points[nested_path][-1] + 1].usable_at
        assert inner.known_at <= outer_at <= source.as_of
        if number != 5:
            assert inner.known_at < outer_at
    report = (folder / "report.md").read_text()
    assert f"较常见的单腿 {'、'.join(map(str, legs))}" in report
    if pairs:
        assert "可行的双腿 " + "、".join("+".join(map(str, pair)) for pair in pairs) in report
        assert "较少见，不是违规" in report
    assert "可行的双腿 1+3+5" not in report


@pytest.mark.parametrize("direction", (1, -1))
def test_same_nine_real_swings_issue_distinct_first_and_third_extensions(
    direction, tmp_path, capsys
):
    prices = (100, 118, 112, 133, 127, 143, 138, 152, 146, 157, 150)
    if direction < 0:
        prices = tuple(300 - p for p in prices)
    snapshot, req, options, native = _source(prices, direction)
    base = options.model_copy(
        update={
            "analysis": options.analysis.model_copy(
                update={"scales": (0.04, 0.45, 1.6), "min_anchor_bars": 6}
            )
        }
    )
    _, archive, _ = _issue_input(snapshot, req, base, 2, tmp_path, bridge=9)
    candidates = _readable_impulses(archive)
    expected = ((0, 5, 6, 7, 8, 9), (0, 1, 2, 7, 8, 9))
    ids = []
    for cut, number in zip(expected, (1, 3), strict=True):
        rendered = candidates[tuple(native[i] for i in cut)]
        (bracket,) = rendered.nodes[0].extension_brackets
        assert tuple(w.leg_number for w in bracket.witnesses) == (number,)
        ids.append(rendered.root_id)
    assert len(set(ids)) == 2
    detail = next(row for row in archive.impulse_details if row.structure.root_id == ids[0])
    assert detail.qualified_rank > len(archive.scenarios)
    assert detail.scenario_id not in {row.scenario_id for row in archive.scenarios}
    render_result(archive)
    screen = capsys.readouterr().out
    assert "较常见的单腿 1" in screen and "较常见的单腿 3" in screen


def test_impulse_detail_is_preserved_in_the_real_brief_without_promoting_it(tmp_path):
    values = (100, 118, 112, 133, 127, 143, 138, 152, 146, 157, 150)
    source, request, cfg, native = _source(values, 1)
    settings = cfg.model_copy(
        update={
            "analysis": cfg.analysis.model_copy(
                update={"scales": (0.04, 0.45, 1.6), "min_anchor_bars": 6}
            ),
            "search": cfg.search.model_copy(
                update={"max_subwave_depth": 2, "max_expansions": 50000, "max_bridge_intervals": 9}
            ),
        }
    )
    context = AnalysisService(settings).analyze_with_context(request, source)
    run = build_brief(request, source, settings, include_weekly=False, check_windows=False)
    archive = publish_brief(run, tmp_path, formats=("md", "html"), renderer="plotly")
    brief, report = read_brief_report(archive)
    assert report.impulse_details == context.result.impulse_details
    assert tuple(s.scenario_id for s in report.scenarios) == tuple(
        s.scenario_id for s in context.qualified[:20]
    )
    assert report.omitted_weight == max(0, 1 - sum(s.relative_weight for s in report.scenarios))
    want = tuple(native[i] for i in (0, 5, 6, 7, 8, 9))
    (details,) = (
        row
        for row in report.impulse_details
        if tuple(p.pivot.index for p in row.structure.nodes[0].points) == want
    )
    assert details.scenario_id == context.qualified[details.qualified_rank - 1].scenario_id
    assert details.scenario_id not in {card.scenario_id for card in brief.cards}
    assert details.scenario_id not in {case.scenario_id for case in brief.outlook.cases}
    for filename in ("report.md", "index.html", "daily.html"):
        rendered = (archive / filename).read_text()
        assert f"原合格序位 {details.qualified_rank}" in rendered
        assert "较常见的单腿 1" in rendered and "不改变主备、权重或交易条件" in rendered
    bad = report.model_dump(mode="json")
    bad["impulse_details"][0]["qualified_rank"] = 1
    with pytest.raises(ValidationError, match="outside its ranking"):
        AnalysisResult.model_validate(bad)
    bad["impulse_details"][0]["qualified_rank"] = details.qualified_rank
    bad["impulse_details"][0]["structure"]["nodes"][0]["extension_brackets"][0]["witnesses"][0][
        "child_node_id"
    ] = "other-tree"
    with pytest.raises(ValidationError, match="exact direct impulse witness"):
        AnalysisResult.model_validate(bad)
    with pytest.raises(ValidationError, match="wave proof is outside .* receipt cutoff"):
        AnalysisResult.model_validate(
            report.model_dump() | {"evidence_as_of": details.known_at - timedelta(microseconds=1)}
        )
