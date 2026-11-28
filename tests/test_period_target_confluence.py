"""Real pivot search and archival evidence for independent conditional W5 prices."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_period_triangle_thrust import _native_period_brief, period_triangle_tape

from elliottwaver.engine.target_confluence import attach_period_target_confluence
from elliottwaver.schemas.wave import WaveRelation
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report


@pytest.mark.parametrize("mirror", (False, True), ids=("up", "down"))
def test_independent_target_references_join_only_on_the_exact_issued_parent(mirror, tmp_path):
    source, ends = period_triangle_tape(
        (130, 150, 134, 150, 138),
        mirror=mirror,
        tail=(140, 143, 145, 149, 151, 152, 153, 154, 154.5),
    )
    run = _native_period_brief(source, ends)
    (relation,) = (
        row
        for row in run.brief.wave_relations
        if row.target_confluence
        and tuple(p.pivot.index for p in row.structure.nodes[0].points) == ends[3:]
    )
    proof = relation.target_confluence
    assert relation.weekly_scenario_id not in {s.scenario_id for s in run.weekly_result.scenarios}
    assert proof.parent_relation_key == relation.guidance_owner
    assert proof.parent_axis == "POINTS" and proof.parent_ratio == 0.618
    expected = (192, 192.224) if mirror else (157.776, 158)
    assert proof.band == expected
    assert proof.max_distance == pytest.approx(0.5 * run.brief.decision_atr)
    assert proof.known_at == run.prepared.bars[-1].end_at
    assert tuple(row.source_bar_id for row in proof.parent_origins) == tuple(
        source.raw_bars[i].bar_id for i in (ends[0], ends[1], ends[-1])
    )
    assert not any(card.scenario_id == relation.weekly_scenario_id for card in run.brief.cards)

    report = publish_brief(run, tmp_path, formats=("md", "html"))
    saved, _ = read_brief_report(report)
    assert next(row for row in saved.wave_relations if row == relation).target_confluence == proof
    for name in ("report.md", "index.html"):
        text = (report / name).read_text()
        assert "同一父链双来源参考" in text and "三角形推力 · 非交易条件" in text

    original = relation.model_dump(mode="json")
    changed = relation.model_dump(mode="json")
    changed["weekly_scenario_id"] = "incompatible-reading"
    with pytest.raises(ValidationError, match="wave-4 proof"):
        WaveRelation.model_validate(changed)
    changed = relation.model_dump(mode="json")
    changed["target_confluence"]["parent_origins"][0]["source_bar_id"] = (
        relation.structure.nodes[0].points[1].bar_id
    )
    with pytest.raises(ValidationError, match="independent raw origins"):
        WaveRelation.model_validate(changed)
    changed = relation.model_dump(mode="json")
    changed["target_confluence"]["parent_price"] = proof.child_price
    with pytest.raises(ValidationError, match="independent raw origins"):
        WaveRelation.model_validate(changed)
    assert WaveRelation.model_validate(original) == relation

    def recheck(lower, *, cutoff=source.as_of, live=False):
        return attach_period_target_confluence(
            (relation,),
            lower,
            run.weekly_prepared,
            atr=run.brief.decision_atr,
            market_at=source.as_of,
            cutoff=cutoff,
            live=live,
        )[0].target_confluence

    assert recheck(run.prepared) == proof
    assert recheck(run.prepared, cutoff=proof.known_at - timedelta(seconds=1)) is None
    received = source.as_of + timedelta(seconds=5)
    raw = run.prepared.raw_bars
    delayed = run.prepared.model_copy(
        update={"raw_bars": (*raw[:-1], raw[-1].model_copy(update={"observed_at": received}))}
    )
    assert recheck(delayed, live=True) is None
    assert recheck(delayed, live=True, cutoff=received).known_at == received
    # A high/low through either reference is not hidden by a close back inside.
    bars = list(run.prepared.bars)
    wick, price = ("low", expected[0] - 1) if mirror else ("high", expected[-1] + 1)
    bars[-2] = bars[-2].model_copy(update={wick: price})
    assert (
        recheck(run.prepared.model_copy(update={"bars": tuple(bars), "raw_bars": tuple(bars)}))
        is None
    )
