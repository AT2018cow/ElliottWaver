"""An expanding outline in a horizontal action is not a certified wave."""

from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_compound_capacity import _component
from test_period_compound_triangles import _TAIL
from test_period_triangle_thrust import _native_period_brief, period_triangle_tape

from elliottwaver.compound_grammar import COMPOUND_PROOF
from elliottwaver.engine.hierarchical import EXPANDING_ACTION_UNPROVED, match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.templates import ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import WaveRelation
from elliottwaver.service import prepare_bundle
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

_SCALES = (0.035, 0.85, 2)
_EXPANDING = (20, -10, 28, -16, 32)


def _expanding_action_tape(*, mirror=False, b=-10):
    outer = (131, 143, 115)

    def leg(prices, target, number):
        if number != 3:
            _component(prices, target, "Z")
            return
        start, move = prices[-1], target - prices[-1]
        levels = (*_EXPANDING[:1], b, *_EXPANDING[2:])
        for part in levels:
            _component(prices, start + move * part / 32, "Z")

    return period_triangle_tape(
        outer,
        triangle_leg_builder=leg,
        session_shift=1,
        mirror=mirror,
        tail=tuple(outer[-1] + n for n in _TAIL),
    )


@pytest.mark.parametrize("mirror", (False, True), ids=("down", "up"))
def test_the_same_raw_expansion_is_a_valid_final_connector_but_only_an_action_clue(mirror):
    source, marks = _expanding_action_tape(mirror=mirror)
    req = AnalysisRequest(symbol="SPX", mode="FROZEN_DATA_REPLAY", as_of=source.as_of)
    bundle = prepare_bundle(req, source)
    atr = calculate(bundle.bars).atr
    zz = tuple(extract(bundle.bars, atr, s, prefix_availability=True) for s in _SCALES)
    pivots = {p.index: p for z in reversed(zz) for p in z.confirmed}
    a, b = (pivots[i] for i in marks[-2:])

    def match(leg, *, hint=False, cutoff=req.as_of, limit=800):
        return match_interval(
            a,
            b,
            ("TRIANGLE",),
            bundle.bars,
            zz,
            as_of=cutoff,
            depth=2,
            budget=SearchBudget(limit),
            classical=True,
            raw_bars=bundle.raw_bars,
            parent_path=(ParentSlot("WXY", leg, "DOUBLE_THREE"),),
            expanding_action_hint=hint,
        )

    connector = match(2)
    assert connector.status == "VERIFIED" and connector.variant == "EXPANDING_TRIANGLE"
    unsupported = match(3)
    assert unsupported.status != "VERIFIED" and unsupported.expanding_action_clue is None
    hint = match(3, hint=True)
    assert hint.status == "PENDING" and hint.reason_code == EXPANDING_ACTION_UNPROVED
    assert not hint.structure and hint.verified_layers == 0
    assert tuple(p.pivot for p in hint.expanding_action_clue.points) == connector.points
    assert (
        match(3, hint=True, cutoff=b.confirmed_at - timedelta(seconds=1)).expanding_action_clue
        is None
    )
    assert match(3, hint=True, limit=0).search_limited
    with pytest.raises(ValueError, match="exact horizontal final action role"):
        match(2, hint=True)


def test_hard_ratio_failure_is_not_an_expanding_action_clue():
    source, marks = _expanding_action_tape(b=-12)
    req = AnalysisRequest(symbol="SPX", mode="FROZEN_DATA_REPLAY", as_of=source.as_of)
    bundle = prepare_bundle(req, source)
    atr = calculate(bundle.bars).atr
    zz = tuple(extract(bundle.bars, atr, s, prefix_availability=True) for s in _SCALES)
    pivots = {p.index: p for z in reversed(zz) for p in z.confirmed}
    a, b = (pivots[i] for i in marks[-2:])
    hint = match_interval(
        a,
        b,
        ("TRIANGLE",),
        bundle.bars,
        zz,
        as_of=req.as_of,
        depth=2,
        budget=SearchBudget(800),
        classical=True,
        raw_bars=bundle.raw_bars,
        parent_path=(ParentSlot("WXY", 3, "DOUBLE_THREE"),),
        expanding_action_hint=True,
    )
    assert hint.expanding_action_clue is None and hint.status != "VERIFIED"


def test_normal_day_week_brief_archives_only_the_unconfirmed_expanding_action_clue(tmp_path):
    source, marks = _expanding_action_tape()
    run = _native_period_brief(source, marks, scales=_SCALES)
    expected = tuple(source.raw_bars[i].bar_id for i in range(marks[-2], marks[-1] + 1, 13))

    def evidence(brief):
        return tuple(
            r
            for r in brief.wave_relations
            if r.structure
            and r.structure.expanding_action_clue()
            and tuple(p.pivot.index for p in r.structure.nodes[0].points) == marks[3:]
        )

    found = evidence(run.brief)
    assert found
    for row in found:
        root = row.structure.nodes[0]
        assert row.status == "PROVISIONAL" and row.parent_evidence is not None
        assert row.relative_degree is None and row.daily_scenario_id is None
        assert row.classical_guidance is None and not row.ratio_multiples
        assert root.variant == "DOUBLE_THREE" and root.status == "PENDING"
        assert tuple(p.pivot.price for p in root.points) == (160, 131, 143, 115)
        assert not any(r.rule_id == COMPOUND_PROOF and r.status == "PASS" for r in root.rules)
        assert tuple(x.status for x in root.child_links) == ("VERIFIED", "VERIFIED", "PENDING")
        leaf = root.child_links[-1]
        assert leaf.child_node_id is None
        hint = leaf.expanding_action_clue
        assert tuple(p.bar_id for p in hint.points) == expected
        assert hint.known_at <= run.brief.as_of
        assert any(
            other.status == "VERIFIED"
            and other.weekly_scenario_id == row.weekly_scenario_id
            and other.structure is not None
            and other.structure.nodes[0].variant == "DOUBLE_ZIGZAG"
            and tuple(p.pivot.index for p in other.structure.nodes[0].points)
            == (506, 519, 584, 597)
            for other in run.brief.wave_relations
        )
    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    saved, _ = read_brief_report(archive)
    assert evidence(saved) == found
    for name in ("report.md", "index.html"):
        text = (archive / name).read_text()
        assert "Y 浪扩散几何（未证实）" in text and "不作确认或交易条件" in text

    data = found[0].model_dump(mode="json")
    with pytest.raises(ValidationError, match="outside certified period relations"):
        WaveRelation.model_validate(dict(data, status="VERIFIED"))
    leaf_data = data["structure"]["nodes"][0]["child_links"][-1]
    price = leaf_data["expanding_action_clue"]["points"][1]["pivot"]["price"]
    leaf_data["expanding_action_clue"]["points"][3]["pivot"]["price"] = price
    with pytest.raises(ValidationError, match="contradicts its observed geometry"):
        WaveRelation.model_validate(data)

    forged = saved.model_dump(mode="json")
    relation = forged["wave_relations"][saved.wave_relations.index(found[0])]
    relation["structure"]["nodes"][0]["child_links"][-1]["expanding_action_clue"]["points"][2][
        "pivot"
    ]["confirmed_at"] = (saved.as_of + timedelta(seconds=1)).isoformat()
    with pytest.raises(
        ValidationError, match="wave proof is outside the issuing market or receipt cutoff"
    ):
        Brief.model_validate(forged)
