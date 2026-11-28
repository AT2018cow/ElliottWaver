"""Expected cycle boundaries are set when generating OHLC, never supplied as counts."""

import pytest
from conftest import make_bar

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.component_bounds import REQUIRED_LAYER_REASON
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import WaveStructure
from elliottwaver.visualization.brief_formatter import (
    publish_brief,
    read_brief_report,
    structure_evidence,
)

_FIVE = (0.27, 0.15, 0.72, 0.50, 1)
_THREE = (0.61, 0.34, 1)


def _cycle(direction, broken=False):
    prices = [96.0, 108.0, 100.0]
    motive = [2]
    correction = []
    leaves = []
    for leg, end in enumerate((130.0, 115.0, 167.0, 143.0, 184.0, 159.0, 172.0, 146.0)):
        start = prices[-1]
        fractions = (
            (0.42, 0.20, 0.34, 0.16, 1)
            if broken and leg == 0
            else _THREE
            if leg in {1, 3, 6}
            else _FIVE
        )
        left = len(prices) - 1
        prices.extend(round(start + (end - start) * fraction, 2) for fraction in fractions)
        leaves.append(tuple(range(left, len(prices))))
        if leg < 5:
            motive.append(len(prices) - 1)
        else:
            correction.append(len(prices) - 1)
    # The first up bar confirms C, then a distinct simple impulse starts at C.
    prices.extend((157.0, 152.0, 173.0, 163.0, 182.0, 171.0))
    rows = tuple(make_bar(i, p if direction > 0 else 500 - p) for i, p in enumerate(prices))
    return rows, (tuple(motive), (motive[-1], *correction)), tuple(leaves)


def _match(rows, pattern, left, right, *, required=2, depth=2, cutoff=None, budget=None):
    as_of = cutoff or rows[-1].usable_at
    zigzag = extract(rows, (1.0,) * len(rows), 0.1, prefix_availability=True)
    # Both interval boundaries are actual pivots from the chart. The search
    # still sees only observations available by the requested cutoff.
    confirmed = {point.index: point for point in zigzag.confirmed}
    return match_interval(
        confirmed[left],
        confirmed[right],
        (pattern,),
        rows,
        (zigzag,),
        as_of=as_of,
        depth=depth,
        budget=budget or SearchBudget(2000),
        classical=True,
        required_layers=required,
    )


@pytest.mark.parametrize("direction", (1, -1))
def test_two_layer_cycle_has_21_and_13_swings_with_the_same_orthodox_join(direction):
    rows, (motive, correction), expected_leaves = _cycle(direction)
    roots = []
    for pattern, endpoints, expected, swings in (
        ("IMPULSE", motive, expected_leaves[:5], 21),
        ("ZIGZAG_ABC", correction, expected_leaves[5:], 13),
    ):
        work = SearchBudget(2000)
        match = _match(rows, pattern, endpoints[0], endpoints[-1], budget=work)
        assert match.status == "VERIFIED" and match.verified_layers == 2 and not work.truncated
        assert tuple(point.index for point in match.points) == endpoints
        tree = match.structure
        root = tree.nodes[0]
        roots.append(root)
        nodes = {node.node_id: node for node in tree.nodes}
        legs = tuple(nodes[leg.child_node_id] for leg in root.child_links)
        assert tuple(tuple(point.pivot.index for point in node.points) for node in legs) == expected
        assert sum(len(node.points) - 1 for node in legs) == swings
        for i, (leg, node) in enumerate(zip(root.child_links, legs, strict=True)):
            assert leg.status == node.status == "VERIFIED"
            assert (leg.left_id, leg.right_id) == (
                node.points[0].point_id,
                node.points[-1].point_id,
            )
            assert (node.points[0].bar_id, node.points[-1].bar_id) == (
                rows[endpoints[i]].bar_id,
                rows[endpoints[i + 1]].bar_id,
            )
            assert leg.relative_degree.known_at == rows[expected[i][-1] + 1].usable_at
            assert leg.wave_function == ("REACTIONARY" if i % 2 else "ACTIONARY")
            assert leg.child_mode == ("CORRECTIVE" if i % 2 else "MOTIVE")
        rendered = structure_evidence(tree)
        assert any("作用浪 / 驱动结构" in line for line in rendered)
        assert any("反作用浪 / 调整结构" in line for line in rendered)
    assert roots[0].points[-1] == roots[1].points[0]
    assert roots[0].points[-1].bar_id == rows[motive[-1]].bar_id
    onwards = _match(rows, "IMPULSE", correction[-1], correction[-1] + 5, required=1, depth=1)
    assert onwards.status == "VERIFIED"
    assert onwards.points[0] == roots[1].points[-1].pivot
    before_confirmation = _match(
        rows,
        "ZIGZAG_ABC",
        correction[0],
        correction[-1],
        cutoff=rows[correction[-1]].usable_at,
    )
    assert (
        before_confirmation.status == "PENDING"
        and before_confirmation.reason_code == "UNCONFIRMED_BOUNDARY"
    )


@pytest.mark.parametrize("direction", (1, -1))
def test_twenty_one_real_swings_cannot_replace_the_required_internal_proof(direction):
    rows, (motive, _), leaves = _cycle(direction, broken=True)
    assert motive[-1] - motive[0] == 21
    invalid_first = leaves[0]
    assert direction * (rows[invalid_first[3]].close - rows[invalid_first[1]].close) < 0
    work = SearchBudget(2000)
    match = _match(rows, "IMPULSE", motive[0], motive[-1], budget=work)
    assert not work.truncated
    assert (match.status, match.reason_code) == ("PENDING", REQUIRED_LAYER_REASON)
    assert match.verified_layers == 0
    assert match.structure and match.points and match.structure.status == "PENDING"
    shallow = _match(rows, "IMPULSE", motive[0], motive[-1], required=1, depth=1)
    assert shallow.status == "VERIFIED" and shallow.verified_layers == 1
    limited = _match(rows, "IMPULSE", motive[0], motive[-1], budget=SearchBudget(1))
    assert limited.status == "SEARCH_LIMITED" and limited.verified_layers == 0


@pytest.mark.parametrize("fault", ("raw-bar", "parent-direction", "mode"))
def test_serialized_verified_leg_cannot_borrow_a_different_endpoint_or_role(fault):
    rows, (motive, _), _ = _cycle(1)
    proof = _match(rows, "IMPULSE", motive[0], motive[-1]).structure
    assert WaveStructure.model_validate_json(proof.model_dump_json()) == proof
    damaged = proof.model_dump(mode="json")
    leg = damaged["nodes"][0]["child_links"][0]
    child = next(node for node in damaged["nodes"] if node["node_id"] == leg["child_node_id"])
    if fault == "raw-bar":
        child["points"][-1]["bar_id"] = rows[motive[1] - 1].bar_id
        reason = "does not share both parent endpoints"
    elif fault == "parent-direction":
        leg["wave_function"] = "REACTIONARY"
        reason = "wave function contradicts"
    else:
        leg["child_mode"] = "CORRECTIVE"
        reason = "child mode contradicts"
    with pytest.raises(ValueError, match=reason):
        WaveStructure.model_validate(damaged)


@pytest.mark.parametrize("direction", (1, -1))
def test_actual_brief_search_and_archives_publish_both_parts_of_the_cycle(direction, tmp_path):
    rows, expected, expected_leaves = _cycle(direction)
    warmup = [110.0 + 0.04 * (i % 3) for i in range(112)]
    base = demo_bundle("SPX")
    prices = (*warmup, *(row.close for row in rows))
    bars = tuple(
        bar.model_copy(
            update=dict(
                open=p, high=p, low=p, close=p, amount=bar.volume * p, observed_at=bar.end_at
            )
        )
        for bar, p in zip(base.bars[: len(prices)], prices, strict=True)
    )
    source = base.model_copy(update=dict(bars=bars, raw_bars=bars, as_of=bars[-1].end_at))
    settings = Settings(
        analysis=dict(engine_profile="classical_v1", scales=(0.12, 3.0), top_k=20),
        search=dict(
            max_subwave_depth=1, beam_width=128, max_expansions=35000, max_bridge_intervals=5
        ),
        scoring=dict(min_quality=0, min_coverage=0),
    )
    archived = []
    for number, (pattern, points, expected_swing_count) in enumerate(
        zip(
            ("IMPULSE", "ZIGZAG_ABC"),
            expected,
            (21, 13),
            strict=True,
        )
    ):
        positions = tuple(len(warmup) + index for index in points)
        decision = bars[positions[-1] + 1]
        request = AnalysisRequest(
            symbol="SPX",
            as_of=decision.usable_at,
            anchor=bars[positions[0]].session_date,
            mode="FROZEN_DATA_REPLAY",
        )
        run = build_brief(request, source, settings, include_weekly=False, check_windows=False)
        assert run.result.status == "OK" and not run.result.diagnostics.search_truncated
        path = publish_brief(run, tmp_path, formats=("md", "html"), renderer="svg")
        restored, analysis = read_brief_report(path)
        assert (
            restored.brief_digest == run.brief.brief_digest
            and restored.last_bar_id == decision.bar_id
        )
        assert analysis.result_digest == run.result.result_digest
        sc = next(
            s
            for s in analysis.scenarios
            if s.pattern_type == pattern
            and s.stage == "COMPLETE"
            and tuple(wave.pivot.index for wave in s.completed_waves) == positions
        )
        (card,) = [card for card in restored.cards if card.scenario_id == sc.scenario_id]
        assert card.structure == sc.structure and card.structure.status == "VERIFIED"
        assert card.structure.verified_depth == 1
        root, *children = card.structure.nodes
        archived.append(root)
        observed = {child.node_id: child for child in children}
        witness = [observed[leg.child_node_id] for leg in root.child_links]
        expected_indices = expected_leaves[:5] if number == 0 else expected_leaves[5:]
        assert (
            tuple(tuple(p.pivot.index - len(warmup) for p in n.points) for n in witness)
            == expected_indices
        )
        assert sum(len(child.points) - 1 for child in witness) == expected_swing_count
        assert all(leg.relative_degree.known_at <= decision.usable_at for leg in root.child_links)
        for filename in ("report.md", "index.html"):
            report = (path / filename).read_text(encoding="utf-8")
            assert "作用浪 / 驱动结构" in report and "反作用浪 / 调整结构" in report
    assert archived[0].points[-1] == archived[1].points[0]
