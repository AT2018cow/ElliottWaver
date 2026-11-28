"""The same orthodox count discovered from independent daily and 15-minute OHLC."""

from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from elliottwaver import brief as brief_module
from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.rules import check_pattern
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import (
    AnalysisResult,
    RuleResult,
    WaveStructure,
    orthodox_excursion_witness,
)
from elliottwaver.visualization.brief_formatter import (
    publish_brief,
    read_brief_report,
    read_issuance,
)
from elliottwaver.visualization.report_formatter import publish_report

_SEGMENT = (
    108,
    100,
    120,
    110,
    150,
    144,
    147,
    140,
    147,
    144,
    152,
    148,
    150,
    142,
    145,
    137,
    163,
    142,
)
_OUTER = (106, 107, 108, 109, 120, 121)
_FLAT = (109, 112, 115, 120)


def _quote(value, direction):
    return value if direction > 0 else 300 - value


def _tape(timeframe, direction):
    base = demo_bundle("SPX", timeframe=timeframe)
    prices = (*[107 + 0.25 * (i % 3 - 1) for i in range(105)], *_SEGMENT, 120, 161)
    values = [_quote(p, direction) for p in prices]
    rows = tuple(
        b.model_copy(update=dict(open=p, close=p, high=p, low=p, observed_at=b.end_at))
        for b, p in zip(base.raw_bars[: len(prices)], values, strict=True)
    )
    settings = Settings(
        analysis=dict(engine_profile="classical_v1", scales=(0.2, 2), top_k=20, min_anchor_bars=6),
        search=dict(max_subwave_depth=1, beam_width=128, max_expansions=24000),
        scoring=dict(min_quality=0, min_coverage=0),
        index_guidance=dict(enabled=False),
    )

    def run(index, tape=rows, *, raw=None, evidence_at=None, allow_gaps=False, limit=None):
        source = base.model_copy(
            update=dict(
                bars=tape,
                raw_bars=raw if raw is not None else tape,
                as_of=tape[-1].usable_at,
                expected_bar_starts=tuple(b.start_at for b in tape) if timeframe == "15m" else (),
                provenance=base.provenance.model_copy(update={"basis_date": tape[-1].session_date}),
            )
        )
        anchor = (
            {"anchor_at": rows[106].start_at}
            if timeframe == "15m"
            else {"anchor": rows[106].session_date}
        )
        req = AnalysisRequest(
            symbol="SPX",
            timeframe=timeframe,
            as_of=rows[index].usable_at,
            mode="LIVE" if evidence_at is not None else "FROZEN_DATA_REPLAY",
            evidence_as_of=evidence_at,
            allow_gaps=allow_gaps,
            **anchor,
        )
        cfg = (
            settings
            if limit is None
            else settings.model_copy(
                update={"search": settings.search.model_copy(update={"max_expansions": limit})}
            )
        )
        return build_brief(req, source, cfg, include_weekly=False, check_windows=False)

    return rows, run


def _proof_candidates(result):
    trees = [row.structure for row in (*result.scenarios, *result.impulse_details) if row.structure]
    found = {}
    for tree in trees:
        root = tree.nodes[0]
        if root.pattern_type == "IMPULSE" and tuple(p.pivot.index for p in root.points) == _OUTER:
            found[root.node_id] = tree
    return tuple(found.values())


@pytest.mark.parametrize("timeframe", ("1d", "15m"))
@pytest.mark.parametrize("direction", (1, -1))
def test_normal_archives_keep_orthodox_endpoints_separate_from_actual_extrema(
    timeframe, direction, tmp_path
):
    rows, run = _tape(timeframe, direction)
    raw_prefix = rows[:123]
    atr = calculate(raw_prefix).atr
    fine, slow = (extract(raw_prefix, atr, s, prefix_availability=True) for s in (0.2, 2.0))
    assert {109, 115} <= {p.index for p in fine.confirmed}
    assert 115 in {p.index for p in slow.confirmed} and 109 not in {p.index for p in slow.confirmed}
    before = run(109, rows[:110])
    after = run(110, rows[:111])
    assert not any(
        w.pivot.index == 109 and w.pivot.state == "CONFIRMED"
        for s in before.qualified
        for w in s.completed_waves
    )
    assert any(
        w.pivot.index == 109 and w.pivot.confirmed_bar_id == rows[110].bar_id
        for s in after.qualified
        for w in s.completed_waves
    )
    ready = run(122, raw_prefix)
    future = run(122)
    assert future.result.result_digest == ready.result.result_digest
    assert len(_proof_candidates(ready.result)) == 1
    normal = publish_brief(ready, tmp_path / "orthodox", formats=("md", "html"))
    _, result = read_brief_report(normal)
    (tree,) = _proof_candidates(result)
    root = tree.nodes[0]
    parent = tuple(p.pivot for p in root.points)
    assert tuple(p.bar_id for p in root.points) == tuple(rows[i].bar_id for i in _OUTER)
    rule = next(r for r in root.rules if r.rule_id == "SEGMENT_EXTREMA_4")
    (leg,) = [row for row in root.child_links if row.wave_label == "4"]
    child = next(node for node in tree.nodes if node.node_id == leg.child_node_id)
    assert leg.status == "VERIFIED" and child.variant == "EXPANDED_FLAT"
    assert tuple(p.bar_id for p in child.points) == tuple(rows[i].bar_id for i in _FLAT)
    assert rule.explanation_node_id == child.node_id and rule.known_at == rows[121].usable_at
    assert (rule.status, rule.observed, rule.boundary) == (
        "PASS",
        _quote(152, direction),
        _quote(150, direction),
    )
    assert rule.evidence_bar_ids == (rows[115].bar_id,)
    (quote,) = rule.excursion_quotes
    assert (quote.bar_index, quote.bar_id, quote.price) == (
        115,
        rows[115].bar_id,
        _quote(152, direction),
    )
    assert quote.side == ("HIGH" if direction > 0 else "LOW")
    for name in ("report.md", "index.html"):
        text = (normal / name).read_text()
        assert f"包络外实测 {_quote(152, direction)} · 已由本腿内部子浪解释" in text
        assert rows[115].bar_id in text

    # A verified child cannot be detached or used as proof for a different original quote.
    for changes in (
        {"evidence_bar_ids": [rows[117].bar_id]},
        {"explanation_node_id": root.node_id},
        {"known_at": (rule.known_at - timedelta(seconds=1)).isoformat()},
        {"observed": _quote(152.01, direction)},
    ):
        forged = tree.model_dump(mode="json")
        item = next(row for row in forged["nodes"][0]["rules"] if row["rule_id"] == rule.rule_id)
        item.update(changes)
        with pytest.raises(ValidationError, match="orthodox excursion"):
            WaveStructure.model_validate(forged)

    # Change only one intervening native wick, not the original close or outer endpoint bars.
    wick = rows[117].model_copy(update={"low" if direction > 0 else "high": _quote(119, direction)})
    crossed = (*rows[:117], wick, *rows[118:123])
    assert wick.close == rows[117].close and wick.bar_id != rows[117].bar_id
    bad = run(122, crossed)
    rejected = publish_brief(bad, tmp_path / "crossed", formats=("md",))
    _, readback = read_brief_report(rejected)
    assert not _proof_candidates(readback)
    assert not any(
        s.pattern_type == "IMPULSE" and tuple(w.pivot.index for w in s.completed_waves) == _OUTER
        for s in bad.qualified
    )
    observed = next(
        row
        for row in check_pattern(
            "IMPULSE",
            parent,
            crossed,
            direction,
            developing=False,
            classical=True,
            evidence_bars=crossed,
        )
        if row.rule_id == "W4_NO_OVERLAP"
    )
    assert (observed.status, observed.observed, observed.boundary) == (
        "FAIL",
        direction * _quote(119, direction),
        direction * _quote(120, direction),
    )
    assert observed.evidence_bar_ids == (wick.bar_id,)


def test_an_earlier_tied_raw_extreme_need_not_be_the_confirmed_child_pivot():
    rows, run = _tape("1d", 1)
    (tree,) = _proof_candidates(run(122).result)
    root = tree.nodes[0]
    left, right = (p.pivot for p in root.points[3:5])
    first_print = rows[114].model_copy(update={"high": 152})
    assert first_print.high == rows[115].high
    witness = next(r for r in root.rules if r.rule_id == "SEGMENT_EXTREMA_4")
    child = next(n for n in tree.nodes if n.node_id == witness.explanation_node_id)
    raw_range = RuleResult.model_validate(
        witness.model_dump()
        | {
            "evidence_bar_ids": (first_print.bar_id,),
            "excursion_quotes": (
                dict(side="HIGH", bar_index=114, bar_id=first_print.bar_id, price=152),
            ),
        }
    )
    assert all(p.bar_id != first_print.bar_id for p in child.points)
    assert orthodox_excursion_witness(raw_range, left, right, (child,))


@pytest.mark.parametrize("timeframe", ("1d", "15m"))
def test_late_raw_prefix_has_a_distinct_immutable_live_receipt(timeframe, tmp_path, monkeypatch):
    rows, run = _tape(timeframe, 1)
    cutoff = rows[122].usable_at
    late = cutoff + timedelta(seconds=4)
    raw = (*rows[:114], rows[114].model_copy(update={"observed_at": late}), *rows[115:])
    clock_at = cutoff + timedelta(seconds=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock_at.astimezone(tz)

    monkeypatch.setattr(brief_module, "datetime", Clock)
    before = run(122, raw=raw, evidence_at=cutoff, allow_gaps=True)
    previous = publish_brief(
        before, tmp_path, formats=("md", "html"), clock=lambda: cutoff + timedelta(seconds=2)
    )
    prev_brief, prev_result = read_brief_report(previous)
    saved = {item.name: item.read_bytes() for item in previous.iterdir()}
    assert read_issuance(previous, prev_brief) == cutoff + timedelta(seconds=2)
    assert all(r.bar_id != raw[114].bar_id for r in before.prepared.raw_bars)
    assert not _proof_candidates(prev_result)
    clock_at = late
    after = run(122, raw=raw, evidence_at=late)
    later = publish_brief(
        after, tmp_path, formats=("md", "html"), clock=lambda: late + timedelta(seconds=1)
    )
    brief, result = read_brief_report(later)
    assert previous != later and brief.as_of == prev_brief.as_of == cutoff
    assert brief.evidence_as_of == late and prev_brief.evidence_as_of == cutoff
    assert brief.last_bar_id == prev_brief.last_bar_id == rows[122].bar_id
    assert all(r.bar_id != raw[123].bar_id for r in after.prepared.raw_bars)
    assert read_issuance(later, brief) == late + timedelta(seconds=1)
    assert {item.name: item.read_bytes() for item in previous.iterdir()} == saved
    (tree,) = _proof_candidates(result)
    points = [p for node in tree.nodes for p in node.points if p.pivot.index == 115]
    assert points
    for point in points:
        assert point.extreme_bar_end_at == rows[115].end_at
        assert point.raw_confirmation_bar_id == raw[116].bar_id
        assert point.confirmation_bar_end_at == rows[116].end_at
        assert point.confirmation_observed_at == raw[116].observed_at < late
        assert point.pivot.confirmed_at == late
    assert next(r for r in tree.nodes[0].rules if r.rule_id == "SEGMENT_EXTREMA_4").known_at == late

    counterfeit = result.model_dump(mode="json")
    counterfeit["evidence_as_of"] = cutoff.isoformat()
    with pytest.raises(ValidationError, match="analysis market or receipt cutoff"):
        AnalysisResult.model_validate(counterfeit)

    counterfeit = result.model_dump(mode="json")
    count = 0
    for detail in counterfeit["impulse_details"]:
        for node in detail["structure"]["nodes"]:
            for point in node["points"]:
                if point["pivot"]["index"] == 115 and point.get("confirmation_bar_end_at"):
                    point["confirmation_bar_end_at"] = (cutoff + timedelta(seconds=1)).isoformat()
                    count += 1
    assert count
    with pytest.raises(ValidationError, match="analysis market or receipt cutoff"):
        AnalysisResult.model_validate(counterfeit)

    # A nested/card clock cannot claim an original receipt from the future,
    # even if the cutoff and the rest of the report are unchanged.
    changed = brief.model_dump(mode="json")
    target = next(
        n
        for card in changed["cards"]
        if card.get("structure")
        for n in card["structure"]["nodes"]
        if n["points"]
    )
    target["points"][0]["extreme_observed_at"] = (late + timedelta(seconds=1)).isoformat()
    with pytest.raises(ValidationError, match="issuing market or receipt cutoff"):
        Brief.model_validate(changed)


@pytest.mark.parametrize("state", ("forming", "missing-input", "unproved-child", "budget"))
def test_issued_wave_states_do_not_conflate_stage_quotes_depth_or_budget(state, tmp_path):
    rows, run = _tape("1d", 1)
    if state == "forming":
        issued = run(109)
    elif state == "missing-input":
        issued = run(122, (*rows[:114], *rows[115:]))
    elif state == "budget":
        issued = run(122, limit=1)
    else:
        tape = list(rows)
        for first, last in zip(_FLAT, _FLAT[1:], strict=False):
            for i in range(first + 1, last):
                p = round(
                    rows[first].close
                    + (rows[last].close - rows[first].close) * (i - first) / (last - first),
                    2,
                )
                tape[i] = rows[i].model_copy(update=dict(open=p, high=p, low=p, close=p))
        issued = run(122, tuple(tape))

    archive = publish_brief(issued, tmp_path / "briefs", formats=("md", "html"))
    brief, result = read_brief_report(archive)
    analysis = publish_report(result, issued.prepared, tmp_path / "analysis", formats=("md",))
    text = (analysis / "report.md").read_text()
    codes = {i.code for i in brief.issues}
    if state == "forming":
        (forming,) = [
            s
            for s in result.scenarios
            if s.pattern_type == "IMPULSE" and s.stage == "W3_DEVELOPING"
        ]
        root = forming.structure.nodes[0]
        assert root.child_links[2].reason_code == "DEVELOPING_LEG"
        assert forming.developing_tip.price == 150 and forming.developing_tip.state == "DEVELOPING"
        assert [w.label for w in forming.completed_waves] == ["0", "1", "2"]
        assert "当前末端 150 尚未确认" in text and "这一浪仍在形成" in text
    elif state == "missing-input":
        assert result.status == "INSUFFICIENT_DATA" and "UNKNOWN_SESSION_GAPS" in codes
        assert not _proof_candidates(result) and not result.diagnostics.search_truncated
        assert "未知行情缺口" in (archive / "report.md").read_text()
    elif state == "budget":
        assert (
            result.status == "SEARCH_LIMITED"
            and result.diagnostics.truncation_reason == "EXPANSION_LIMIT"
        )
        assert "UNKNOWN_SESSION_GAPS" not in codes and not _proof_candidates(result)
        assert "搜索达到上限" in (archive / "report.md").read_text()
    else:
        (tree,) = _proof_candidates(result)
        root = tree.nodes[0]
        assert root.stage == "COMPLETE" and root.status == "PENDING"
        assert all(point.pivot.state == "CONFIRMED" for point in root.points)
        leg = root.child_links[3]
        assert (
            leg.status == "PENDING"
            and leg.reason_code == "MANDATORY_SUBDIVISION_EVIDENCE_NOT_READY"
        )
        assert leg.child_node_id is None and leg.relative_degree is None
        rule = next(row for row in root.rules if row.rule_id == "SEGMENT_EXTREMA_4")
        assert rule.status == "PENDING" and rule.observed == 152
        assert "端点已见，但必要细分未证实" in text
        assert "UNKNOWN_SESSION_GAPS" not in codes and not result.diagnostics.search_truncated
