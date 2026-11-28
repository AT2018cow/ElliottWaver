"""Independent geometry on matched, original quote intervals."""

from datetime import timedelta
from fractions import Fraction

import pytest
from test_classical_b13_archive import b13_tape, run_b13_brief
from test_classical_motive_boundaries import _source

from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.matcher import SearchBudget, candidate_rules
from elliottwaver.engine.templates import DIAGONAL, ParentSlot
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.wave import WaveStructure
from elliottwaver.service import prepare_bundle
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.brief_text import (
    diagonal_fifth_ending_line,
    diagonal_geometry_line,
    diagonal_overlap_line,
)

_FIVE = (0.29, 0.12, 0.75, 0.49, 1)
_ZIGZAG = (
    *(0.55 * p for p in _FIVE),
    *(0.55 - 0.20 * p for p in (0.55, 0.31, 1)),
    *(0.35 + 0.65 * p for p in _FIVE),
)
_BOUNDARIES = (
    ("contract-L4", (100, 150, 128, 166, 144, 168), (1, 2, 1, 1, 1), 4, 1, "DIAGONAL_LENGTH_4_2"),
    ("expand-L4", (100, 130, 112, 154, 136, 184), (1, 1, 1, 2, 1), 4, -1, "DIAGONAL_LENGTH_4_2"),
    ("contract-L5", (100, 150, 128, 166, 145, 183), (1, 1, 1, 1, 1), 5, -1, "DIAGONAL_LENGTH_5_3"),
    ("expand-L5", (100, 130, 112, 154, 119, 161), (1, 1, 1, 1, 1), 5, 1, "DIAGONAL_LENGTH_5_3"),
    ("rail-zero", (100, 150, 128, 160, 156, 166), (1, 1, 1, 1, 1), 4, -1, "DIAGONAL_SHAPE"),
)


def _diagonal_source(
    ends, stretches, direction, *, fourth_wick=False, undivided_fifth=False, fifth_wick=None
):
    prices = [ends[0]]
    anchors = [0]
    wick = None
    for leg, (a, b, stretch) in enumerate(zip(ends[:-1], ends[1:], stretches, strict=True), 1):
        if leg == 5 and undivided_fifth:
            size = 13 * stretch
            prices.extend(round(a + (b - a) * i / size, 2) for i in range(1, size + 1))
            anchors.append(len(prices) - 1)
            continue
        if leg == 4 and fourth_wick:
            assert (a, b, stretch) == (166, 151, 1)
            # Native short C within wave four. Its earlier A makes the
            # extreme, while the orthodox end of C still finishes at 151.
            prices.extend(round(a + (150.2 - a) * p, 2) for p in _FIVE)
            wick = len(prices) - 1
            prices.extend(round(150.2 + (157 - 150.2) * p, 2) for p in (0.55, 0.31, 1))
            prices.extend(round(157 + (b - 157) * p, 2) for p in _FIVE)
            anchors.append(len(prices) - 1)
            continue
        for percent in _ZIGZAG:
            prev, end = prices[-1], a + (b - a) * percent
            prices.extend(
                round(prev + (end - prev) * k / stretch, 2) for k in range(1, stretch + 1)
            )
        anchors.append(len(prices) - 1)
    if fifth_wick is not None:
        assert wick is None and not undivided_fifth
        wick = anchors[-2] + 5 * stretches[-1]
    prices.append(ends[-1] - 6)
    if direction < 0:
        prices = [round(400 - p, 2) for p in prices]
    bundle, request, _, indices = _source(prices, direction)
    if wick is not None:
        bars = list(bundle.raw_bars)
        i = indices[wick]
        if fifth_wick is not None:
            edit = {"high": fifth_wick} if direction > 0 else {"low": round(400 - fifth_wick, 2)}
        else:
            edit = {"low": 149.99} if direction > 0 else {"high": 250.01}
        bars[i] = bars[i].model_copy(update=edit)
        bundle = bundle.model_copy(update={"bars": tuple(bars), "raw_bars": tuple(bars)})
    bundle = prepare_bundle(request, bundle)
    actual = tuple(indices[i] for i in anchors)
    atr = calculate(bundle.bars).atr
    zigzags = tuple(
        extract(bundle.bars, atr, s, prefix_availability=True) for s in (0.035, 0.8, 3.5)
    )
    observed = {}
    for z in zigzags:
        for pivot in z.confirmed:
            observed.setdefault(pivot.index, pivot)
    assert all(i in observed for i in actual)
    return (
        bundle,
        request,
        zigzags,
        tuple(observed[i] for i in actual),
        indices[wick] if wick is not None else None,
    )


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("side", (-1, 0, 1))
@pytest.mark.parametrize(
    ("name", "template", "stretches", "changed", "inside", "criterion"),
    _BOUNDARIES,
    ids=[row[0] for row in _BOUNDARIES],
)
def test_diagonal_rail_and_leg_crossings_have_independent_exact_quote_bounds(
    direction,
    side,
    name,
    template,
    stretches,
    changed,
    inside,
    criterion,
):
    ends = list(template)
    if name == "contract-L5" and direction < 0:
        ends[0] = 118  # Isolate L5/L3 from the percentage shortest-wave rule.
    ends[changed] = round(ends[changed] + inside * side * 0.01, 2)
    bundle, req, zigzags, points, _ = _diagonal_source(ends, stretches, direction)
    bars = bundle.bars
    parent = (ParentSlot("IMPULSE", 5),)
    ((variant, rules),) = candidate_rules(
        DIAGONAL,
        points,
        bars,
        direction,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        parent_path=parent,
    )
    _, q1, q2, q3, q4, q5 = (Fraction(str(p)) for p in ends)
    _, x1, x2, x3, x4, x5 = (p.index for p in points)

    def width(at):
        upper = q1 + (q3 - q1) * Fraction(at - x1, x3 - x1)
        lower = q2 + (q4 - q2) * Fraction(at - x2, x4 - x2)
        return upper - lower

    first, last = width(x2), width(x5)
    found = {r.rule_id: r for r in rules}
    shape = found["DIAGONAL_SHAPE"]
    assert (shape.observed, shape.boundary) == pytest.approx((float(last), float(first)), abs=1e-10)
    assert found[criterion].status == ("PASS" if side > 0 else "FAIL")
    assert {r.rule_id for r in rules if r.status == "FAIL"} == (set() if side > 0 else {criterion})
    if criterion == "DIAGONAL_LENGTH_4_2":
        assert found[criterion].observed == pytest.approx(float(q3 - q4))
        assert found[criterion].boundary == pytest.approx(float(q1 - q2))
    if criterion == "DIAGONAL_LENGTH_5_3":
        assert found[criterion].observed == pytest.approx(float(q5 - q4))
        assert found[criterion].boundary == pytest.approx(float(q3 - q2))
    if name == "rail-zero":
        assert last == side * Fraction(3, 200)
    else:
        note = "CONTRACTING_DIAGONAL" if name.startswith("contract") else "EXPANDING_DIAGONAL"
        assert variant == note and first > 0 and last > 0
    if side > 0:
        work = SearchBudget(25000)
        proof = match_interval(
            points[0],
            points[-1],
            ("DIAGONAL",),
            bars,
            zigzags,
            as_of=req.as_of,
            depth=1,
            budget=work,
            classical=True,
            raw_bars=bundle.raw_bars,
            parent_path=parent,
        )
        assert proof.status == "VERIFIED" and not work.truncated
        assert tuple(p.index for p in proof.points) == tuple(p.index for p in points)
        node = proof.structure.nodes[0]
        assert node.variant == variant and node.diagonal_role == "ENDING"
        assert node.diagonal_subdivision == "33333"
        assert tuple(p.bar_id for p in node.points) == tuple(bars[p.index].bar_id for p in points)
        if name == "contract-L5" and direction < 0:
            assert "浪3/浪1 38/32" in diagonal_geometry_line(node)
            assert "不符合常见长短，不是硬规则" in diagonal_geometry_line(node)


@pytest.mark.parametrize(
    ("geometry", "ends", "stretches", "inside", "word", "inequality"),
    [
        (
            "CONTRACTING_DIAGONAL",
            (100, 150, 128, 166, 144, 168),
            (1, 2, 1, 1, 1),
            144.01,
            "收缩楔形",
            "浪4 21.99 < 浪2 22",
        ),
        (
            "EXPANDING_DIAGONAL",
            (100, 130, 112, 154, 136, 184),
            (1, 1, 1, 2, 1),
            135.99,
            "扩散楔形",
            "浪4 18.01 > 浪2 18",
        ),
    ],
)
def test_real_daily_weekly_brief_distinguishes_one_tick_from_equal_leg(
    geometry,
    ends,
    stretches,
    inside,
    word,
    inequality,
    tmp_path,
):
    tail = tuple(ends[-1] - k for k in (5, 8, 10, 13, 16, 20, 24, 27, 29, 30, 31, 33, 34))
    for positive, value in ((True, inside), (False, ends[4])):
        tape, points = b13_tape((*ends[:4], value, ends[-1]), stretches=stretches, tail=tail)
        run = run_b13_brief(tape, points)
        # The complete weekly parent search and the exact child witness are
        # independent of the day's general candidate quota.
        assert (
            run.weekly_result.status == "OK" and not run.weekly_result.diagnostics.search_truncated
        )
        root = tmp_path / ("inside" if positive else "equal")
        archive = publish_brief(run, root, formats=("md", "html"), renderer="plotly")
        brief, result = read_brief_report(archive)
        related = [
            rel
            for rel in brief.wave_relations
            if rel.status == "VERIFIED"
            and rel.structure
            and rel.structure.nodes[0].pattern_type == "DIAGONAL"
            and tuple(p.pivot.index for p in rel.structure.nodes[0].points) == points
        ]
        assert result.result_digest == run.result.result_digest
        if not positive:
            # The fixed-interval test supplies the hard refusal evidence for
            # this boundary. A missing broad-search candidate alone cannot.
            assert not related
            continue
        assert {"ENDING", "LEADING"} <= {rel.structure.nodes[0].diagonal_role for rel in related}
        for rel in related:
            node = rel.structure.nodes[0]
            assert node.variant == geometry and node.diagonal_subdivision == "33333"
            assert tuple(p.bar_id for p in node.points) == tuple(
                tape.raw_bars[i].bar_id for i in points
            )
        report = (archive / "report.md").read_text()
        html = (archive / "index.html").read_text()
        assert f"{word}几何" in report and inequality in report
        from html import unescape

        assert f"{word}几何" in html and inequality in unescape(html)
        assert "楔形重叠观察" in report and "楔形重叠观察" in html


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize(
    ("case", "fourth", "words"),
    [
        ("end", 145, "终点触及或进入浪1"),
        ("none", 151, "终点与区间极值均未重叠"),
        ("wick", 151, "仅区间极值触及或进入浪1，终点未进入"),
    ],
)
def test_ending_diagonal_replays_original_wick_overlap_separately_from_orthodox_endpoint(
    direction,
    case,
    fourth,
    words,
):
    bundle, req, zigzags, points, wick = _diagonal_source(
        (100, 150, 128, 166, fourth, 171),
        (1, 1, 1, 1, 1),
        direction,
        fourth_wick=case == "wick",
    )
    work = SearchBudget(25000)
    proof = match_interval(
        points[0],
        points[-1],
        ("DIAGONAL",),
        bundle.bars,
        zigzags,
        depth=1,
        as_of=req.as_of,
        budget=work,
        classical=True,
        raw_bars=bundle.raw_bars,
        parent_path=(ParentSlot("IMPULSE", 5),),
    )
    assert proof.status == "VERIFIED" and not work.truncated
    assert tuple(p.index for p in proof.points) == tuple(p.index for p in points)
    restored = WaveStructure.model_validate_json(proof.structure.model_dump_json())
    node = restored.nodes[0]
    assert node.variant == "CONTRACTING_DIAGONAL" and node.diagonal_role == "ENDING"

    def price(value):
        return value if direction > 0 else 400 - value

    witness = bundle.raw_bars[wick if wick is not None else points[4].index]
    line = diagonal_overlap_line(node)
    assert words in line and "不作硬性淘汰" in line
    assert f"浪4终点 {price(fourth):g}" in line and witness.bar_id in line
    if wick is not None:
        assert direction * (witness.close - price(150)) > 0
        extreme = witness.low if direction > 0 else witness.high
        assert extreme == price(149.99) and f"{extreme:g}" in line
    rule = next(r for r in node.rules if r.rule_id == "W4_NO_FULL_RETRACE")
    assert (
        rule.evidence_bar_ids == (witness.bar_id,) and witness.end_at <= rule.known_at <= req.as_of
    )


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("offset", (-0.01, 0, 0.01))
def test_contracting_diagonal_short_completion_does_not_borrow_an_ending_role(
    direction,
    offset,
):
    levels = (100, 150, 128, 166, 145, round(166 + offset, 2))
    stretches = (1, 1, 1, 1, 1)
    bundle, req, zigzags, points, _ = _diagonal_source(levels, stretches, direction)

    def check(leg):
        ((variant, rules),) = candidate_rules(
            DIAGONAL,
            points,
            bundle.bars,
            direction,
            "COMPLETE",
            0.01,
            True,
            classical=True,
            parent_path=(ParentSlot("IMPULSE", leg),),
        )
        assert variant == "CONTRACTING_DIAGONAL"
        return {r.rule_id: r.status for r in rules}

    assert check(1)["W5_PROGRESS"] == ("PASS" if offset > 0 else "FAIL")
    assert check(5)["W5_PROGRESS"] == "PASS"

    def ending(source, request, pivots, scales):
        budget = SearchBudget(25000)
        result = match_interval(
            pivots[0],
            pivots[-1],
            ("DIAGONAL",),
            source.bars,
            scales,
            as_of=request.as_of,
            depth=1,
            budget=budget,
            classical=True,
            raw_bars=source.raw_bars,
            parent_path=(ParentSlot("IMPULSE", 5),),
        )
        assert not budget.truncated
        return result

    proof = ending(bundle, req, points, zigzags)
    assert proof.status == "VERIFIED" and tuple(p.index for p in proof.points) == tuple(
        p.index for p in points
    )
    node = proof.structure.nodes[0]
    assert node.diagonal_role == "ENDING"
    assert node.fifth_ending == ("PROGRESS" if offset > 0 else "TRUNCATED")
    wording = diagonal_fifth_ending_line(node)
    assert wording is not None
    assert ("第五浪正常推进" if offset > 0 else "第五浪截短") in wording
    if offset <= 0:
        extreme = "最高" if direction > 0 else "最低"
        assert f"区间{extreme} {points[-1].price:g}" in wording
        assert diagonal_fifth_ending_line(node.model_copy(update={"status": "PENDING"})) is None
        legacy_fields = tuple(rule for rule in node.rules if rule.rule_id != "TRUNCATION_RANGE")
        assert diagonal_fifth_ending_line(node.model_copy(update={"rules": legacy_fields})) is None
        earlier = req.model_copy(
            update={"as_of": points[-1].confirmed_at - timedelta(microseconds=1)}
        )
        not_yet = ending(bundle, earlier, points, zigzags)
        assert (not_yet.status, not_yet.reason_code) == ("PENDING", "UNCONFIRMED_BOUNDARY")
        source, request, scales, pivots, _ = _diagonal_source(
            levels, stretches, direction, undivided_fifth=True
        )
        lacking = ending(source, request, pivots, scales)
        if lacking.status == "VERIFIED":
            assert tuple(p.index for p in lacking.points) != tuple(p.index for p in pivots)


@pytest.mark.parametrize("direction", (1, -1))
def test_short_diagonal_cannot_be_proved_if_an_earlier_fifth_leg_wick_passed_wave_three(direction):
    levels = (100, 150, 128, 166, 145, 165.99)
    source, request, zigzags, points, wick_index = _diagonal_source(
        levels, (1, 1, 1, 1, 1), direction, fifth_wick=166.01
    )
    assert points[-2].index < wick_index < points[-1].index
    ((geometry, rules),) = candidate_rules(
        DIAGONAL,
        points,
        source.bars,
        direction,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        parent_path=(ParentSlot("IMPULSE", 5),),
        evidence_bars=source.raw_bars,
    )
    assert geometry == "CONTRACTING_DIAGONAL"
    guard = next(rule for rule in rules if rule.rule_id == "TRUNCATION_RANGE")
    observed = 166.01 if direction > 0 else 233.99
    assert (guard.status, guard.observed, guard.boundary) == ("FAIL", observed, points[3].price)
    assert guard.evidence_bar_ids == (source.raw_bars[wick_index].bar_id,)
    assert guard.known_at <= request.as_of
    budget = SearchBudget(25000)
    found = match_interval(
        points[0],
        points[-1],
        ("DIAGONAL",),
        source.bars,
        zigzags,
        as_of=request.as_of,
        depth=1,
        budget=budget,
        classical=True,
        raw_bars=source.raw_bars,
        parent_path=(ParentSlot("IMPULSE", 5),),
    )
    assert not budget.truncated
    assert found.status != "VERIFIED" or found.points != points


@pytest.mark.parametrize("direction", (1, -1))
@pytest.mark.parametrize("offset", (-0.01, 0, 0.01))
def test_expanding_ending_needs_fifth_progress_even_with_a_valid_geometry(direction, offset):
    bundle, _, _, points, _ = _diagonal_source(
        (100, 130, 112, 154, 119, round(154 + offset, 2)),
        (1, 1, 1, 1, 1),
        direction,
    )
    ((kind, rules),) = candidate_rules(
        DIAGONAL,
        points,
        bundle.bars,
        direction,
        "COMPLETE",
        0.01,
        True,
        classical=True,
        parent_path=(ParentSlot("IMPULSE", 5),),
    )
    checked = {row.rule_id: row.status for row in rules}
    assert kind == "EXPANDING_DIAGONAL" and checked["DIAGONAL_SHAPE"] == "PASS"
    assert checked["W5_PROGRESS"] == ("PASS" if offset > 0 else "FAIL")
    # Here the expanding fifth is also too short against the third. Isolate
    # the progression check so the second violation cannot mask this one.
    assert checked["DIAGONAL_LENGTH_5_3"] == "FAIL"
