"""Actual OHLC, proved relative positions, and conditional pullback references."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_classical_motive_boundaries import _source

from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.report_formatter import publish_report


def _study(parts, tail, stage, tmp_path, *, direction=1):
    values = [100.0]
    positions = [0]
    for part in parts:
        values.extend(part)
        positions.append(len(values) - 1)
    values.extend(tail)
    prices = values if direction > 0 else [400 - p for p in values]
    source, req, cfg, native = _source(prices, direction)
    indices = tuple(native[i] for i in positions)
    cfg = cfg.model_copy(
        update={
            "analysis": cfg.analysis.model_copy(
                update={"scales": (0.04, 1.6), "min_anchor_bars": 6}
            ),
            "search": cfg.search.model_copy(
                update={
                    "max_subwave_depth": 2,
                    "max_bridge_intervals": 7,
                    "max_expansions": 17000,
                    "beam_width": 12,
                }
            ),
        }
    )
    prepared = prepare_bundle(req, source)
    run = AnalysisService(cfg).analyze_with_context(req, prepared).result
    assert run.status == "OK" and not run.diagnostics.search_truncated
    folder = publish_report(run, prepared, tmp_path, formats=("md",))
    saved = AnalysisResult.model_validate_json((folder / "analysis.json").read_bytes())
    (scenario,) = (
        r
        for r in saved.scenarios
        if r.pattern_type == "IMPULSE"
        and r.stage == stage
        and tuple(w.pivot.index for w in r.completed_waves) == indices
    )
    return prepared, req, scenario, saved, (folder / "report.md").read_text()


def _published_source(bundle, scenario, role, quotes):
    (row,) = scenario.classical_guidance.retracements
    assert row.role == role and (row.low.price, row.high.price, row.right.price) == quotes
    lookup = {node.node_id: node for node in scenario.structure.nodes}
    node = lookup[row.node_path[-1]]
    assert row.node_path[0] == scenario.structure.root_id
    assert (row.left.bar_id, row.right.bar_id) == (node.points[0].bar_id, node.points[-1].bar_id)
    assert (row.low.bar_id, row.high.bar_id) == tuple(
        bundle.raw_bars[i].bar_id for i in (row.low.bar_index, row.high.bar_index)
    )
    return row


@pytest.mark.parametrize("direction", (1, -1))
def test_completed_move_uses_its_own_lesser_fourth_even_if_retracement_leaves_range(
    direction, tmp_path
):
    bundle, req, scenario, saved, detail = _study(
        ((130,), (115,), (168,), (151, 158, 145), (185,)),
        (141,),
        "COMPLETE",
        tmp_path,
        direction=direction,
    )
    quotes = (145, 168, 145) if direction > 0 else (232, 255, 255)
    row = _published_source(bundle, scenario, "PREVIOUS_WAVE4", quotes)
    assert not row.low.price <= saved.latest_price <= row.high.price
    assert "越出不自动失效" in detail
    assert row.known_at == req.as_of  # only the final bar confirmed wave 5
    before = build_classical_guidance(
        scenario, bundle, as_of=row.known_at - timedelta(microseconds=1)
    )
    assert not before.retracements
    assert not build_classical_guidance(
        scenario, bundle, as_of=req.as_of, disabled=("G05",)
    ).retracements
    assert not build_classical_guidance(
        scenario.model_copy(update={"structure": None}), bundle, as_of=req.as_of
    ).retracements
    # Having the same coordinates is not permission to use another node.
    payload = saved.model_dump(mode="json")
    target = next(
        item for item in payload["scenarios"] if item["scenario_id"] == scenario.scenario_id
    )
    target["classical_guidance"]["retracements"][0]["node_path"][1] = "foreign-wave-four"
    with pytest.raises(ValidationError, match="does not belong to its proved leg"):
        AnalysisResult.model_validate(payload)


def test_forming_four_uses_inner_four_of_the_confirmed_third(tmp_path):
    bundle, req, scenario, _, detail = _study(
        ((130,), (115,), (130.37, 121.36, 154.75, 147, 150, 140.97, 168)),
        (157, 155),
        "W4_DEVELOPING",
        tmp_path,
    )
    row = _published_source(bundle, scenario, "WAVE4_OF_WAVE3", (140.97, 154.75, 140.97))
    assert "浪 3 内的较小浪 4 · 参考区 140.97–154.75" in detail
    assert row.node_path[1] == scenario.structure.nodes[0].child_links[2].child_node_id
    # A changed receipt for an interior quote must not lend the old subtree
    # to a new range, even when the visible prices happen to be the same.
    raw = list(bundle.raw_bars)
    i = row.left.bar_index + 1
    raw[i] = raw[i].model_copy(update={"volume": raw[i].volume + 1})
    changed = bundle.model_copy(update={"raw_bars": tuple(raw)})
    assert not build_classical_guidance(scenario, changed, as_of=req.as_of).retracements


def test_extended_fifth_uses_only_its_own_inner_two_low(tmp_path):
    bundle, req, scenario, _, detail = _study(
        ((130,), (115,), (168,), (145,), (153.7, 150.1, 151.5, 148.6, 167.5, 159.7, 175)),
        (165,),
        "COMPLETE",
        tmp_path,
    )
    row = _published_source(bundle, scenario, "EXTENDED_FIFTH_WAVE2", (148.6, 153.7, 148.6))
    root, *descendants = scenario.structure.nodes
    assert any(
        w.leg_number == 5 and w.child_node_id == row.node_path[1]
        for bracket in root.extension_brackets
        for w in bracket.witnesses
    )
    assert "延长第五浪内部浪 2 低位 148.6" in detail
    assert "仅结束 A，不能认定整段调整结束" in detail
    no_extension = scenario.structure.model_copy(
        update={
            "nodes": (root.model_copy(update={"extension_brackets": ()}), *descendants),
        }
    )
    assert not build_classical_guidance(
        scenario.model_copy(update={"structure": no_extension}), bundle, as_of=req.as_of
    ).retracements
    assert not build_classical_guidance(
        scenario, bundle, as_of=req.as_of, disabled=("G06",)
    ).retracements
    assert not any(t.clause == "G06" for t in scenario.classical_guidance.targets)
