"""Check the service and interval engine on the same physical count and cost boundary."""

import pytest
import yaml
from test_classical_motive_boundaries import _source
from typer.testing import CliRunner

from elliottwaver.cli.console_render import render_result
from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.matcher import SearchBudget, candidate_rules
from elliottwaver.engine.rules import SHORT_FIFTH_PROOF
from elliottwaver.engine.templates import IMPULSE, ParentSlot, allowed_child_templates_classical
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.brief_text import fifth_ending_line, price_text
from elliottwaver.visualization.report_formatter import publish_report


def _native_short_fifth(direction: int, *, final=149, wick=False, subdivided=True, before=False):
    prefix = (110 + 0.04 * (i % 3) for i in range(112))
    # Five outer swings, with 21 actual lower-degree swings in the final leg.
    prices = (
        *prefix,
        108,
        100,
        125,
        113,
        152,
        135,
        136.2,
        135.6,
        138,
        137.2,
        139,
        137.8,
        138.4,
        137,
        139.5,
        138.2,
        143.2,
        141.6,
        145,
        143,
        144,
        142,
        144.2,
        143,
        147.8,
        146,
        final,
        139,
    )

    def quote(price):
        return round(price if direction > 0 else 350 - price, 2)

    expected = (113, 114, 115, 116, 117, 138)
    if not subdivided:
        prices = list(prices)
        start, stop = expected[-2:]
        for i in range(start + 1, stop):
            prices[i] = prices[start] + (final - prices[start]) * (i - start) / (stop - start)
    base = demo_bundle("SPX")
    rows = []
    for i, (bar, p) in enumerate(zip(base.bars[: len(prices)], prices, strict=True)):
        p = quote(p)
        fields = dict(open=p, high=p, low=p, close=p, observed_at=bar.end_at)
        if wick and i == expected[-1] - 6:
            fields["high" if direction > 0 else "low"] = quote(152.01)
        rows.append(bar.model_copy(update=fields))
    rows = tuple(rows)
    source = base.model_copy(
        update=dict(
            bars=rows,
            raw_bars=rows,
            as_of=rows[-1].usable_at,
            provenance=base.provenance.model_copy(update={"basis_date": rows[-1].session_date}),
        )
    )
    request = AnalysisRequest(
        symbol="SPX",
        mode="FROZEN_DATA_REPLAY",
        as_of=rows[expected[-1] if before else -1].usable_at,
        anchor=rows[expected[0]].session_date,
    )
    settings = Settings(
        analysis=dict(engine_profile="classical_v1", scales=(0.04, 3.0), top_k=20),
        scoring=dict(min_coverage=0, min_quality=0),
        search=dict(max_subwave_depth=1, max_expansions=16000, max_bridge_intervals=21),
    )
    return prepare_bundle(request, source), request, settings, expected


@pytest.mark.parametrize("direction", (1, -1))
def test_native_short_fifth_rule_and_original_witness_parity(direction):
    prepared, request, settings, expected = _native_short_fifth(direction)
    root_context = AnalysisService(settings).analyze_with_context(request, prepared)
    assert (
        root_context.result.status == "OK" and not root_context.result.diagnostics.search_truncated
    )
    (scenario,) = tuple(
        item
        for item in root_context.qualified
        if item.pattern_type == "IMPULSE"
        and item.stage == "COMPLETE"
        and tuple(wave.pivot.index for wave in item.completed_waves) == expected
    )
    assert scenario.variant == "TRUNCATED_FIFTH"
    assert scenario.structure.verified_depth == 0  # The other outer legs have no optional children.
    root = scenario.structure.nodes[0]

    def prove(limit, *, required=0):
        return match_interval(
            root.points[0].pivot,
            root.points[-1].pivot,
            ("IMPULSE",),
            prepared.bars,
            root_context.zigzags,
            as_of=request.as_of,
            depth=2,
            budget=SearchBudget(limit),
            classical=True,
            coordinate_id=prepared.provenance.price_coordinate_id,
            raw_bars=prepared.raw_bars,
            required_layers=required,
        )

    match = prove(16000)
    assert match.status == "VERIFIED" and match.variant == scenario.variant
    assert match.structure.nodes[0].points == root.points
    assert match.rules == root.rules == scenario.rules
    witness = next(rule for rule in match.rules if rule.rule_id == SHORT_FIFTH_PROOF)
    assert witness.status == "PASS" and witness.known_at == prepared.bars[-1].usable_at
    child = next(
        node for node in match.structure.nodes if node.node_id == witness.explanation_node_id
    )
    assert child.verified_depth == 1 and child.points[0] == root.points[-2]
    not_yet = match_interval(
        root.points[0].pivot,
        root.points[-1].pivot,
        ("IMPULSE",),
        prepared.bars,
        root_context.zigzags,
        as_of=prepared.bars[expected[-1]].usable_at,
        depth=2,
        budget=SearchBudget(16000),
        classical=True,
        raw_bars=prepared.raw_bars,
    )
    assert (not_yet.status, not_yet.reason_code) == ("PENDING", "UNCONFIRMED_BOUNDARY")

    # Every classical motive slot supplies its own allowed template set. The
    # old narrow truncation-variant placement must not override that grammar.
    for parent in (ParentSlot("IMPULSE", 1), ParentSlot("IMPULSE", 3), ParentSlot("FLAT", 3)):
        allowed = allowed_child_templates_classical(parent)
        assert "IMPULSE" in allowed
        nested = match_interval(
            root.points[0].pivot,
            root.points[-1].pivot,
            allowed,
            prepared.bars,
            root_context.zigzags,
            as_of=request.as_of,
            depth=2,
            budget=SearchBudget(16000),
            classical=True,
            coordinate_id=prepared.provenance.price_coordinate_id,
            raw_bars=prepared.raw_bars,
            parent_path=(parent,),
        )
        assert nested.status == "VERIFIED" and nested.variant == scenario.variant
        assert nested.structure.nodes[0].points == root.points
        assert tuple(r.model_dump(exclude={"explanation_node_id"}) for r in nested.rules) == tuple(
            r.model_dump(exclude={"explanation_node_id"}) for r in root.rules
        )
    assert "IMPULSE" not in allowed_child_templates_classical(ParentSlot("IMPULSE", 2))

    no_extra = settings.model_copy(
        update={"search": settings.search.model_copy(update={"max_subwave_depth": 0})}
    )
    mandatory_only = AnalysisService(no_extra).analyze_prepared(request, prepared)
    (same,) = _active_count(mandatory_only, expected)
    assert same.variant == "TRUNCATED_FIFTH" and same.structure.requested_depth == 0
    assert "末腿驱动细分已验证" in fifth_ending_line(same.structure.nodes[0])

    needs_more = prove(16000, required=2)
    assert needs_more.status == "PENDING" and needs_more.verified_layers == 0
    assert needs_more.reason_code in {
        "MANDATORY_SUBDIVISION_EVIDENCE_NOT_READY",
        "ORTHODOX_ENDPOINT_UNEXPLAINED",
    }
    stopped = prove(1)
    assert stopped.status == "SEARCH_LIMITED" and stopped.reason_code == "BUDGET_EXHAUSTED"
    small = settings.model_copy(
        update={"search": settings.search.model_copy(update={"max_expansions": 1})}
    )
    small_result = AnalysisService(small).analyze_prepared(request, prepared)
    assert small_result.status == "SEARCH_LIMITED"
    assert small_result.diagnostics.root_frontier_stop.reason == "EXPANSION_LIMIT"
    assert not any(item.variant == "TRUNCATED_FIFTH" for item in small_result.scenarios)


def _active_count(result, expected):
    return tuple(
        item
        for item in result.scenarios
        if item.pattern_type == "IMPULSE"
        and item.stage == "COMPLETE"
        and tuple(w.pivot.index for w in item.completed_waves) == expected
    )


def _offline_cli(source, request, settings, root):
    cache = root / "snapshots"
    snapshot = SnapshotStore(cache).save(source)
    config = root / "config.yaml"
    data = settings.model_dump(mode="json", include={"analysis", "search", "scoring"})
    data["cache"] = {"directory": str(cache)}
    config.write_text(yaml.safe_dump(data))
    output = root / "reports"
    result = CliRunner().invoke(
        app,
        [
            "analyze",
            "SPX",
            "--snapshot",
            snapshot,
            "--offline",
            "--anchor",
            str(request.anchor),
            "--config",
            str(config),
            "--format",
            "md",
            "--output-dir",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    (file,) = output.glob("SPX/archive/analysis/*/analysis.json")
    readback = AnalysisResult.model_validate_json(file.read_text())
    assert readback.mode == "FROZEN_DATA_REPLAY" and readback.input_snapshot_id == snapshot
    return readback, result.output, (file.parent / "report.md").read_text()


def test_offline_cli_explains_a_proved_truncation_with_other_subwaves_still_pending(tmp_path):
    source, req, settings, expected = _native_short_fifth(1, final=151.99)
    report, terminal, markdown = _offline_cli(source, req, settings, tmp_path)
    (count,) = _active_count(report, expected)
    assert count.structure.status == "PENDING" and count.variant == "TRUNCATED_FIFTH"
    assert "普通推动第五浪截短" in terminal
    assert "普通推动第五浪截短 · 浪5终点 151.99 未越过浪3终点 152" in markdown


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("retention", ("first_seen", "stratified_v1"))
def test_offline_cli_archives_diagonal_geometry_without_inventing_a_parent_role(
    direction, tmp_path, retention
):
    prices = (100, 150, 128, 166, 145, 168, 161)
    if direction < 0:
        prices = tuple(400 - p for p in prices)
    snapshot, request, settings, expected = _source(prices, direction, exact_calendar=True)
    settings = settings.model_copy(
        update={
            "search": settings.search.model_copy(
                update={"classical_retention_policy": retention},
            )
        }
    )
    source = prepare_bundle(request, snapshot)
    report, terminal, markdown = _offline_cli(source, request, settings, tmp_path)
    (diagonal,) = (
        item
        for item in report.scenarios
        if item.pattern_type == "DIAGONAL"
        and item.stage == "COMPLETE"
        and tuple(w.pivot.index for w in item.completed_waves) == expected[:6]
    )
    root = diagonal.structure.nodes[0]
    assert root.diagonal_geometry == "CONTRACTING"
    assert root.diagonal_role is None and root.status == "PENDING"
    assert "DIAGONAL_PARENT_UNVERIFIED" in root.reasons
    assert "收缩楔形几何" in terminal and "收缩楔形几何" in markdown
    assert "楔形父位未证" in terminal and "楔形父位未证" in markdown


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(
    ("final", "wick", "subdivided", "before", "kind"),
    (
        (151.99, False, True, False, "TRUNCATED"),
        (152, False, True, False, "TRUNCATED"),
        (152.01, False, True, False, "PROGRESS"),
        (149, True, True, False, "WICK_BREACH"),
        (149, False, False, False, "NO_SUBWAVES"),
        (149, False, True, True, "NO_CONFIRMATION"),
    ),
    ids=("short-tick", "equal", "advance-tick", "inside-wick", "unsplit", "unconfirmed"),
)
def test_ordinary_fifth_uses_raw_bounds_and_local_proof_in_the_archive(
    direction, final, wick, subdivided, before, kind, tmp_path, capsys
):
    prepared, request, settings, expected = _native_short_fifth(
        direction, final=final, wick=wick, subdivided=subdivided, before=before
    )
    ctx = AnalysisService(settings).analyze_with_context(request, prepared)
    assert not ctx.result.diagnostics.search_truncated
    path = publish_report(ctx.result, prepared, tmp_path, formats=("md",))
    report = AnalysisResult.model_validate_json((path / "analysis.json").read_text())
    assert report.scenarios == ctx.result.scenarios
    variants = _active_count(report, expected)
    ref, end = (prepared.raw_bars[i].close for i in (expected[3], expected[5]))
    line = f"普通推动第五浪截短 · 浪5终点 {price_text(end)} 未越过浪3终点 {price_text(ref)}"
    assert (line in (path / "report.md").read_text()) == (kind == "TRUNCATED")

    if before:
        assert not variants
        # The fixed request's physical prefix stops on the possible endpoint.
        assert len(prepared.bars) == expected[-1] + 1
        assert not any(p.index == expected[-1] for zz in ctx.zigzags for p in zz.confirmed)
        return

    pivots = {p.index: p for zz in reversed(ctx.zigzags) for p in zz.confirmed}
    points = tuple(pivots[i] for i in expected)
    budget = SearchBudget(16000)
    same_span = match_interval(
        points[0],
        points[-1],
        ("IMPULSE",),
        prepared.bars,
        ctx.zigzags,
        as_of=request.as_of,
        depth=2,
        budget=budget,
        classical=True,
        raw_bars=prepared.raw_bars,
        coordinate_id=prepared.provenance.price_coordinate_id,
    )
    assert not budget.truncated
    if kind in {"TRUNCATED", "PROGRESS"}:
        (actual,) = variants
        node = actual.structure.nodes[0]
        assert node.fifth_ending == kind
        assert same_span.status == "VERIFIED" and same_span.variant == actual.variant
        assert tuple(p.index for p in same_span.points) == expected
        if kind == "PROGRESS":
            assert not {SHORT_FIFTH_PROOF, "TRUNCATION_RANGE"} & {r.rule_id for r in node.rules}
        else:
            items = {r.rule_id: r for r in same_span.rules}
            guard, proof = items["TRUNCATION_RANGE"], items[SHORT_FIFTH_PROOF]
            child = next(
                n for n in same_span.structure.nodes if n.node_id == proof.explanation_node_id
            )
            assert guard.status == proof.status == "PASS" and child.pattern_type == "IMPULSE"
            assert (guard.observed, guard.boundary) == (end, ref)
            assert guard.evidence_bar_ids == (prepared.raw_bars[expected[-1]].bar_id,)
            render_result(report)
            assert "普通推动第五浪截短" in capsys.readouterr().out
    else:
        assert not variants and same_span.status == "PENDING"
        assert same_span.reason_code == "TRUNCATED_FIFTH_UNVERIFIED"
        ((variant, rules),) = candidate_rules(
            IMPULSE,
            points,
            prepared.bars,
            direction,
            "COMPLETE",
            0.01,
            True,
            classical=True,
            evidence_bars=prepared.raw_bars,
        )
        assert variant == "TRUNCATED_FIFTH"
        guard = next(r for r in rules if r.rule_id == "TRUNCATION_RANGE")
        assert guard.status == ("FAIL" if wick else "PASS")
        if wick:
            raw = prepared.raw_bars[expected[-1] - 6]
            assert guard.evidence_bar_ids == (raw.bar_id,)
            assert guard.observed == (raw.high if direction > 0 else raw.low)
            assert guard.boundary == ref
