"""C05 fixtures with real ATR reversals, not injected subdivided wave matches."""

from datetime import timedelta

import pytest
from conftest import make_bar

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.degree import wave_degree
from elliottwaver.engine.hierarchical import assemble_structure, build_structure, match_interval
from elliottwaver.engine.matcher import Candidate, SearchBudget, candidate_rules
from elliottwaver.engine.parents import certify_parent_options, parent_contexts
from elliottwaver.engine.rules import RUNNING_FLAT_PROOF
from elliottwaver.engine.templates import FLAT, IMPULSE, ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import AnalysisService
from elliottwaver.visualization.brief_formatter import (
    brief_html,
    brief_markdown,
    structure_evidence,
)
from elliottwaver.visualization.report_formatter import markdown_report

_FIVE = (0.29, 0.12, 0.75, 0.49, 1.0)
_ZIGZAG = (
    *(0.54 * fraction for fraction in _FIVE),
    *(0.54 - 0.22 * fraction for fraction in (0.55, 0.31, 1.0)),
    *(0.32 + 0.68 * fraction for fraction in _FIVE),
)


def _append(prices, end, fractions):
    initial = prices[-1]
    prices.extend(round(initial + (end - initial) * f, 2) for f in fractions)
    return len(prices) - 1


def _running_flat(prices, b=98.0, c=127.0, b_motive=False):
    origin = len(prices) - 1
    a = _append(prices, 140.0, _ZIGZAG)
    b = _append(prices, b, _FIVE if b_motive else _ZIGZAG)
    c = _append(prices, c, _FIVE)
    return origin, a, b, c


def _chart(prices, direction=1):
    reflected = prices if direction == 1 else [round(310.0 - p, 2) for p in prices]
    bars = tuple(make_bar(i, p) for i, p in enumerate(reflected))
    zz = extract(bars, [1.0] * len(bars), 0.1, prefix_availability=True)
    return bars, zz, {point.index: point for point in zz.confirmed}


def _candidate(template, points, bars, direction):
    ((variant, rules),) = candidate_rules(
        template, points, bars, direction, "COMPLETE", 0.01, True, classical=True
    )
    assert not any(rule.status == "FAIL" for rule in rules)
    return Candidate(template, points, points[-1], direction, "COMPLETE", rules, (0.1,), variant)


def _prove(candidate, bars, zz, *, depth=0, parent_path=(), cutoff=None, budget=4000):
    return build_structure(
        candidate,
        bars,
        (zz,),
        as_of=cutoff or bars[-1].end_at,
        coordinate_id="C05",
        depth=depth,
        budget=SearchBudget(budget),
        classical=True,
        variant=candidate.variant,
        parent_path=parent_path,
    )


@pytest.mark.parametrize("direction", [-1, 1])
@pytest.mark.parametrize(("b", "c"), [(98.0, 127.0), (99.99, 140.0)])
def test_running_flat_has_necessary_layers_even_when_optional_depth_is_off(direction, b, c):
    prices = [111.0, 100.0]
    ends = _running_flat(prices, b, c)
    prices.append(c - 9.0)
    bars, zz, pivots = _chart(prices, direction)
    candidate = _candidate(FLAT, tuple(pivots[i] for i in ends), bars, direction)
    assert candidate.variant == "RUNNING_FLAT"
    assert next(r for r in candidate.rules if r.rule_id == RUNNING_FLAT_PROOF).status == "PENDING"
    proof = _prove(candidate, bars, zz)
    root = proof.nodes[0]
    assert proof.status == "VERIFIED" and proof.verified_depth == 1 and proof.requested_depth == 0
    assert (root.child_links[0].wave_function, root.child_links[0].child_mode) == (
        "ACTIONARY",
        "CORRECTIVE",
    )
    assert (root.child_links[-1].wave_function, root.child_links[-1].child_mode) == (
        "ACTIONARY",
        "MOTIVE",
    )
    assert "作用浪 / 调整结构" in next(
        line for line in structure_evidence(proof) if line.startswith("浪 A ·")
    )
    rule = next(r for r in root.rules if r.rule_id == RUNNING_FLAT_PROOF)
    assert rule.status == "PASS" and rule.known_at == bars[-1].end_at
    assert rule.evidence_bar_ids == tuple(bars[i].bar_id for i in ends)
    children = {node.node_id: node for node in proof.nodes[1:]}
    assert [children[leg.child_node_id].pattern_type for leg in root.child_links] == [
        "ZIGZAG_ABC",
        "ZIGZAG_ABC",
        "IMPULSE",
    ]
    assert [
        sum(row.status == "VERIFIED" for row in children[leg.child_node_id].child_links)
        for leg in root.child_links
    ] == [3, 3, 0]
    motive = children[root.child_links[-1].child_node_id]
    assert len(motive.child_links) == 5
    assert all(
        leg.reason_code == "DEPTH_DISABLED" and leg.child_node_id is leg.child_mode is None
        for leg in motive.child_links
    )
    assert rule.explanation_node_id == root.child_links[-1].child_node_id


def test_five_wave_b_and_unavailable_c_never_certify_the_running_outline():
    prices = [111.0, 100.0]
    ends = _running_flat(prices, b_motive=True)
    prices.append(118.0)
    bars, zz, pivots = _chart(prices)
    candidate = _candidate(FLAT, tuple(pivots[i] for i in ends), bars, 1)
    assert candidate.variant == "RUNNING_FLAT"
    proof = _prove(candidate, bars, zz)
    assert proof.status != "VERIFIED"
    assert proof.nodes[0].child_links[1].status != "VERIFIED"
    assert "3-3-5 待证" in structure_evidence(proof)[0]

    prices = [111.0, 100.0]
    ends = _running_flat(prices)
    prices.append(118.0)
    bars, zz, pivots = _chart(prices)
    candidate = _candidate(FLAT, tuple(pivots[i] for i in ends), bars, 1)
    early = _prove(candidate, bars, zz, cutoff=bars[-2].end_at)
    assert early.status != "VERIFIED"
    assert (
        next(r for r in early.nodes[0].rules if r.rule_id == RUNNING_FLAT_PROOF).status == "PENDING"
    )


def test_running_flat_position_follows_correction_grammar_without_typicality_filter():
    prices = [111.0, 100.0]
    ends = _running_flat(prices)
    prices.append(118.0)
    bars, zz, pivots = _chart(prices)
    candidate = _candidate(FLAT, tuple(pivots[i] for i in ends), bars, 1)
    for wave in (2, 4):
        valid = _prove(candidate, bars, zz, parent_path=(ParentSlot("IMPULSE", wave),))
        assert valid.status == "VERIFIED"
    invalid = _prove(candidate, bars, zz, parent_path=(ParentSlot("IMPULSE", 3),))
    assert invalid.status == "REJECTED"
    assert invalid.reasons == ("RUNNING_FLAT_PARENT_POSITION",)
    match = match_interval(
        candidate.points[0],
        candidate.points[-1],
        ("FLAT",),
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        depth=1,
        budget=SearchBudget(4000),
        classical=True,
        parent_path=(ParentSlot("IMPULSE", 4),),
    )
    assert match.status == "VERIFIED" and match.variant == "RUNNING_FLAT"


def test_exact_parent_link_needs_a_tree_proving_the_running_flat_in_wave_four():
    prices = [201.0, 208.0]
    outer = [1]
    outer.append(_append(prices, 168.0, _FIVE))
    outer.append(_append(prices, 192.0, _ZIGZAG))
    outer.append(_append(prices, 100.0, _FIVE))
    flat_ends = _running_flat(prices)
    outer.append(flat_ends[-1])
    outer.append(_append(prices, 81.0, _FIVE))
    prices.append(92.0)
    bars, zz, pivots = _chart(prices)
    parent = _candidate(IMPULSE, tuple(pivots[i] for i in outer), bars, -1)
    flat = _candidate(FLAT, tuple(pivots[i] for i in flat_ends), bars, 1)
    options = parent_contexts((parent, flat), "1d", classical=True)[flat.key]
    assert len(options) == 1 and options[0].relation == "EXACT_LEG"
    assert certify_parent_options(flat, options, {})[0].status == "PROVISIONAL"
    proof = _prove(parent, bars, zz, depth=1, budget=12000)
    assert proof.status == "VERIFIED"
    (witness,) = certify_parent_options(flat, options, {parent.key: proof})
    assert witness.status == "VERIFIED" and witness.wave_label == "4"
    assert witness.parent_witness_at == bars[-1].end_at
    internal = assemble_structure(
        parent,
        bars,
        (zz,),
        as_of=bars[-1].end_at,
        coordinate_id="C05",
        depth=1,
        budget=SearchBudget(12000),
        classical=True,
        variant=parent.variant,
    )
    assert certify_parent_options(flat, options, {parent.key: internal}) == (witness,)
    assert internal.materialize() == proof
    assert wave_degree(flat.points, "1d") == wave_degree(parent.points, "1d") == "MINOR"
    assert witness.parent_degree is None and witness.option().relative_levels == 1
    step = next(leg.relative_degree for leg in proof.nodes[0].child_links if leg.wave_label == "4")
    assert step.levels == 1 and step.known_at == flat.points[-1].confirmed_at


@pytest.mark.parametrize("crowded_search,live", [(False, False), (True, False), (False, True)])
def test_running_flat_reaches_analysis_and_brief_from_daily_ohlc(crowded_search, live):
    base = demo_bundle("SPX")
    prices = [108.0 + (-1) ** i * 0.2 for i in range(95)] + [111.0, 100.0]
    ends = _running_flat(prices)
    prices.extend((118.0, 120.0, 117.0))
    rows = tuple(
        bar.model_copy(
            update=dict(
                open=p, high=p, low=p, close=p, amount=bar.volume * p, observed_at=bar.end_at
            )
        )
        for bar, p in zip(base.bars[: len(prices)], prices, strict=True)
    )
    # The final two rows must not be used to validate a brief at the C confirmation.
    prefix = rows[:-2]
    nominal = prefix[-1].end_at
    received = nominal + timedelta(seconds=40) if live else nominal
    late_index = ends[1] + 1
    raw = (
        (
            *rows[:late_index],
            rows[late_index].model_copy(update={"observed_at": received}),
            *rows[late_index + 1 :],
        )
        if live
        else rows
    )
    source = base.model_copy(update=dict(bars=rows, raw_bars=raw, as_of=rows[-1].end_at))
    observed = base.model_copy(update=dict(bars=prefix, raw_bars=raw[:-2], as_of=nominal))
    scales = (0.1, 0.5, 1.0, 1.6) if crowded_search else (0.1,)
    settings = Settings(
        analysis=dict(engine_profile="classical_v1", scales=scales, top_k=20),
        search=dict(
            max_subwave_depth=0,
            beam_width=512 if crowded_search else 128,
            max_expansions=16000,
            max_bridge_intervals=21 if crowded_search else 13,
        ),
        scoring=dict(min_quality=0, min_coverage=0),
    )
    request = AnalysisRequest(
        symbol="SPX",
        mode="LIVE" if live else "FROZEN_DATA_REPLAY",
        as_of=nominal,
        evidence_as_of=received if live else None,
        anchor=prefix[ends[0]].session_date,
    )
    run = build_brief(request, source, settings, include_weekly=False, check_windows=False)
    assert (
        run.result.result_digest
        == AnalysisService(settings).analyze_bundle(request, observed).result_digest
    )
    (flat,) = (
        item
        for item in run.qualified
        if item.pattern_type == "FLAT"
        and item.stage == "COMPLETE"
        and tuple(w.pivot.extreme_bar_id for w in item.completed_waves)
        == tuple(rows[i].bar_id for i in ends)
    )
    assert flat.variant == "RUNNING_FLAT" and flat.structure.status == "VERIFIED", (
        run.result.diagnostics,
        flat.structure.reasons,
    )
    assert next(r for r in flat.rules if r.rule_id == RUNNING_FLAT_PROOF).known_at == received
    measurement = flat.structure.nodes[0].flat_endpoints
    assert measurement is not None and measurement.known_at == received
    assert (measurement.b_retracement, measurement.c_distance_ratio) == (1.05, 0.325)
    assert measurement.bar_ids == tuple(rows[i].bar_id for i in ends)
    if live:
        assert run.brief.as_of == nominal < run.brief.evidence_as_of == received
        assert run.result.evidence_as_of == received
        assert flat.completed_waves[-1].pivot.confirmed_bar_id == prefix[-1].bar_id
        assert flat.completed_waves[-1].pivot.confirmed_at == received
    diagnostics = run.result.diagnostics
    assert all(c.degree == "UNKNOWN" for c in run.brief.cards)
    assert any(c.degree_estimate is not None for c in run.brief.cards)
    assert diagnostics.geometry_expansions + diagnostics.proof_expansions == diagnostics.expansions
    if crowded_search:
        assert diagnostics.frontier_proofs_reused > 0
        assert diagnostics.frontier_proof_expansions > 0
        assert run.result.status == "SEARCH_LIMITED"
    else:
        for rendered in (
            brief_markdown(run.brief, run.result),
            brief_html(run.brief, run.result),
            markdown_report(run.result),
        ):
            assert "绝对浪级未证" in rendered
            assert "跨度提示" in rendered
