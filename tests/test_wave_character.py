"""Independent calculation and issuance checks for the non-binding wave observations."""

from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import intraday_windows
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.schemas.classical_guidance import ClassicalGuidance
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import PivotPoint, ScoreBreakdown, WaveLabel, WaveScenario
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.brief_text import wave_character_lines


def _replace_tape(source, bars, *, raw=None, **kwargs):
    return source.model_copy(
        update={
            "bars": tuple(bars),
            "raw_bars": tuple(bars if raw is None else raw),
            "as_of": bars[-1].end_at,
            "provenance": source.provenance.model_copy(
                update={"basis_date": bars[-1].session_date, **kwargs}
            ),
        }
    )


def _prices(mirror=False):
    rows = [100] * 31
    rows += [101, 103, 105, 110, 108, 106, 105, 104]
    rows += [108, 114, 126, 140, 150, 156, 151, 146, 141, 139]
    rows += [142, 145, 147, 155, 157, 160, 154, 151]
    return [300 - p for p in rows] if mirror else rows


def _source(mirror=False, mode="NATIVE"):
    base = demo_bundle("SPX")
    prices = _prices(mirror)
    volumes = [50] * 31 + [100] * 8 + [300] * 10 + [150] * 8
    rows = tuple(
        bar.model_copy(
            update={
                "open": p,
                "high": p,
                "low": p,
                "close": p,
                "observed_at": bar.end_at,
                "volume": 0.0 if mode == "MISSING" else v,
            }
        )
        for bar, p, v in zip(base.bars[: len(prices)], prices, volumes, strict=True)
    )
    return _replace_tape(base, rows, volume_comparable=mode != "UNVERIFIED", volume_unit="shares")


def _scenario(source, pattern="IMPULSE", mirror=False, degree="UNKNOWN", endpoints=None):
    bars = source.bars
    if pattern == "TRIANGLE":
        labels, points = "0ABCDE", (30, 34, 38, 44, 48, 54)
    elif pattern in {"ZIGZAG_ABC", "FLAT"}:
        labels, points = "0ABC", (30, 34, 38, 44)
    elif pattern == "WXY":
        labels, points = "0WXY", (30, 34, 38, 44)
    elif pattern == "WXYXZ":
        labels, points = ("0", "W", "X1", "Y", "X2", "Z"), (30, 34, 38, 44, 48, 54)
    else:
        labels, points = "012345", (30, 34, 38, 44, 48, 54)
    if endpoints is not None:
        points = endpoints
    completed = tuple(
        WaveLabel(
            label=label,
            pivot=PivotPoint(
                pivot_id=f"pivot-{index}",
                index=index,
                extreme_bar_id=bars[index].bar_id,
                extreme_at=bars[index].start_at,
                confirmed_at=bars[index + 1].end_at,
                confirmed_bar_id=bars[index + 1].bar_id,
                price=bars[index].close,
                kind="LOW" if (i % 2 == 0) != mirror else "HIGH",
                state="CONFIRMED",
                scale=1.4,
                threshold_at_extreme=1,
            ),
        )
        for i, (label, index) in enumerate(zip(labels, points, strict=True))
    )
    return WaveScenario(
        scenario_id="count",
        name="测试证据",
        pattern_type=pattern,
        pattern_direction="DOWN" if mirror else "UP",
        next_leg_bias="UNKNOWN",
        stage="COMPLETE",
        degree=degree,
        completed_waves=completed,
        developing_tip=completed[-1].pivot,
        rules=(),
        score=ScoreBreakdown(quality_score=100, fit_score=1, coverage=1, evidence=()),
    )


def _build(source, scenario=None, **kwargs):
    return build_classical_guidance(
        scenario or _scenario(source), source, as_of=kwargs.pop("as_of", source.as_of), **kwargs
    )


def _dif_pct(rows, index):
    # Derive the standard exponential weights independently of the engine's loop.
    def expanded(n):
        alpha = 2 / (n + 1)
        return (1 - alpha) ** index * rows[0].close + sum(
            alpha * (1 - alpha) ** (index - j) * rows[j].close for j in range(1, index + 1)
        )

    return 100 * (expanded(12) - expanded(26)) / rows[index].close


@pytest.mark.parametrize("mirror", (False, True))
def test_source_windows_keep_exact_prices_volume_clocks_and_dif(mirror):
    tape = _source(mirror)
    # Analysis-coordinate volume can differ. The comparisons must use the raw bars.
    transformed = tuple(row.model_copy(update={"volume": 1}) for row in tape.bars)
    tape = _replace_tape(tape, transformed, raw=tape.raw_bars)
    scenario = _scenario(tape, mirror=mirror, degree="PRIMARY" if mirror else "MINOR")
    guidance = _build(tape, scenario)
    assert tuple(row.label for row in guidance.leg_character) == tuple("12345")
    (v31, v53, speed) = guidance.character_comparisons
    assert (v31.ratio, v53.ratio) == (3, 0.5)
    assert v53.degree_band == ("PRIMARY_OR_HIGHER" if mirror else "BELOW_PRIMARY")
    assert v31.unit == "shares" and v31.feed == "synthetic"
    rows = tape.raw_bars
    assert v31.reference.bar_ids == tuple(r.bar_id for r in rows[31:34])
    assert v31.compared.bar_ids == tuple(r.bar_id for r in rows[40:43])
    assert v53.compared.bar_ids == tuple(r.bar_id for r in rows[52:55])
    assert v31.reference.trading_minutes == v31.compared.trading_minutes == 3 * 390
    assert v31.known_at == rows[45].end_at and v53.known_at == rows[55].end_at
    if mirror:
        assert speed.reference.value == pytest.approx(50 * 4 / 199)
        assert speed.compared.value == pytest.approx(50 * 26 / 186)
    else:
        assert speed.reference.value == pytest.approx(50 * 4 / 101)
        assert speed.compared.value == pytest.approx(50 * 26 / 114)
    assert speed.difference > 0
    observation = guidance.momentum_divergence
    assert observation.price_progress
    for row, index in ((observation.reference, 44), (observation.compared, 54)):
        assert row.dif_pct == pytest.approx(_dif_pct(rows, index))
        assert row.momentum_bar_id == rows[index].bar_id
    expected_weaker = (-1 if mirror else 1) * (_dif_pct(rows, 54) - _dif_pct(rows, 44)) < 0
    assert observation.momentum_weakened == expected_weaker
    assert any("浪 3 中段更快" in row for row in wave_character_lines(guidance, "SPX"))
    forged = guidance.model_dump(mode="json")
    forged["character_comparisons"][0]["ratio"] = 2
    with pytest.raises(ValidationError, match="equivalent trading windows"):
        ClassicalGuidance.model_validate(forged)


@pytest.mark.parametrize(
    ("mode", "status"),
    (("MISSING", "NO_VOLUME"), ("UNVERIFIED", "NONCOMPARABLE"), ("UNKNOWN_UNIT", "NONCOMPARABLE")),
)
def test_unverified_volume_never_becomes_zero_or_changes_price_metrics(mode, status):
    native, substituted = _source(), _source(mode=mode)
    if mode == "UNKNOWN_UNIT":
        substituted = _replace_tape(substituted, substituted.bars, volume_unit="unknown")
        assert all(row.volume > 0 for row in substituted.raw_bars)
    first, second = _build(native), _build(substituted)
    assert [r.status for r in second.character_comparisons[:2]] == [status, status]
    assert all(r.ratio is None and r.reference is None for r in second.character_comparisons[:2])
    assert all(
        leg.native_volume.status == status and leg.native_volume.sample is None
        for leg in second.leg_character
    )
    assert first.character_comparisons[-1].difference == second.character_comparisons[-1].difference
    assert [r.return_pct for r in first.leg_character] == [
        r.return_pct for r in second.leg_character
    ]


def test_changing_a_raw_receipt_never_backdates_leg_volume_or_advances_market_window():
    tape = _source()
    scenario = _scenario(tape)
    raws = tape.raw_bars
    late = raws[-1].end_at + timedelta(seconds=30)
    raw = (*raws[:40], raws[40].model_copy(update={"observed_at": late}), *raws[41:])
    tape = _replace_tape(tape, tape.bars, raw=raw)
    market = raws[46].end_at
    before = _build(tape, scenario, as_of=market, market_at=market, live=True)
    assert [row.label for row in before.leg_character] == ["1", "2"]
    assert not before.character_comparisons
    after = _build(tape, scenario, as_of=late, market_at=market, live=True)
    assert [row.label for row in after.leg_character] == ["1", "2", "3"]
    third = after.leg_character[2].native_volume
    assert third.known_at == late and third.sample.end_at == raws[42].end_at
    assert third.sample.bar_indices == (40, 41, 42)
    assert [r.known_at for r in after.character_comparisons] == [late, late]
    assert not after.momentum_divergence
    scope = (tape.provenance.price_coordinate_id, late, tape.provenance.feed)
    assert after.observations_within(*scope, market_at=market)
    assert not after.observations_within(*scope, market_at=raws[41].end_at)


@pytest.mark.parametrize(
    ("pattern", "labels", "reading"),
    (
        ("TRIANGLE", tuple("ABCDE"), "D 浪（反摆）"),
        ("ZIGZAG_ABC", tuple("ABC"), "B 浪（逆向回抽）"),
        ("FLAT", tuple("ABC"), "B 浪（回探起点区域）"),
        ("WXY", tuple("WXY"), "X 浪（连接）"),
        ("WXYXZ", ("W", "X1", "Y", "X2", "Z"), "X2 浪（第二连接）"),
        ("DIAGONAL", tuple("12345"), "3 浪（楔形推进）"),
    ),
)
def test_each_shape_gets_its_own_leg_metrics_and_no_impulse_diagnosis(pattern, labels, reading):
    source = _source()
    scenario = _scenario(source, pattern)
    guidance = _build(source, scenario)
    assert tuple(row.label for row in guidance.leg_character) == labels
    row = guidance.leg_character[2]
    sample = row.native_volume.sample
    assert row.pattern == pattern and sample.label == labels[2]
    assert (row.left.bar_index, row.right.bar_index) == (38, 44)
    assert sample.bar_indices == (40, 41, 42) and sample.value == 300
    assert sample.bar_ids == tuple(p.bar_id for p in source.raw_bars[40:43])
    assert sample.trading_minutes == 1170 and sample.known_at == source.bars[45].end_at
    assert row.return_pct == pytest.approx(100 * (156 - 104) / 104)
    assert row.dif_pct == pytest.approx(_dif_pct(source.bars, 44))
    assert not guidance.momentum_divergence
    assert [r.clause for r in guidance.character_comparisons] == (
        ["G13", "G13"] if pattern == "DIAGONAL" else []
    )
    assert any(reading in line for line in wave_character_lines(guidance, "SPX"))


def test_archived_windows_cannot_be_reassigned_to_another_slice_of_a_leg():
    tape = _source()
    scenario = _scenario(tape)
    guidance = _build(tape, scenario)
    old = scenario.model_copy(update={"classical_guidance": guidance}).model_dump(mode="json")
    restored = WaveScenario.model_validate(old)
    assert restored == scenario.model_copy(update={"classical_guidance": guidance})
    assert {r.degree_band for r in guidance.character_comparisons if r.clause == "G13"} == {
        "UNKNOWN"
    }
    assert any("绝对浪级未证" in line for line in wave_character_lines(guidance, "SPX"))
    # Still within wave 3, but not its prescribed three-bar centre.
    window = old["classical_guidance"]["character_comparisons"][0]["compared"]
    window["bar_indices"] = [41, 42, 43]
    window["bar_ids"] = [bar.bar_id for bar in tape.raw_bars[41:44]]
    window["end_at"] = tape.raw_bars[43].end_at
    with pytest.raises(ValidationError, match="own fixed windows"):
        WaveScenario.model_validate(old)


def test_short_early_close_windows_are_not_mistaken_for_equal_trading_time():
    source = _source()
    regular = source.bars
    exchange = load_calendar(source.instrument, date(2024, 11, 15), date(2024, 12, 10))
    short_day = exchange.session(date(2024, 11, 29))
    normal_day = exchange.session(date(2024, 11, 27))
    slots = tuple(intraday_windows(short_day, 60))
    assert [int((b - a).total_seconds() // 60) for a, b in slots] == [60, 60, 60, 30]
    assert len(tuple(intraday_windows(normal_day, 60))) == 7
    all_slots = [(a, b, s.date) for s in exchange.sessions for a, b in intraday_windows(s, 60)]
    offset = all_slots.index((*slots[-1], short_day.date)) - 32
    rows = tuple(
        row.model_copy(
            update={
                "start_at": a,
                "end_at": b,
                "observed_at": b,
                "available_at": b,
                "session_date": day,
            }
        )
        for row, (a, b, day) in zip(regular, all_slots[offset : offset + len(regular)], strict=True)
    )
    tape = _replace_tape(source, rows).model_copy(
        update={
            "timeframe": "60m",
            "expected_bar_starts": tuple(r.start_at for r in rows),
            "sessions": exchange.dates,
        }
    )
    g = _build(tape)
    assert sum((r.end_at - r.start_at).seconds // 60 for r in rows[31:34]) == 150
    assert sum((r.end_at - r.start_at).seconds // 60 for r in rows[40:43]) == 180
    assert g.character_comparisons[0].status == "NONCOMPARABLE"
    assert g.character_comparisons[-1].status == "NONCOMPARABLE"


def test_fast_first_wave_and_fifth_momentum_divergence_are_separate_observations():
    base = demo_bundle("SPX")
    prices = _prices()[:45] + [140, 127] + [115] * 23 + [116, 117, 118, 160, 150]
    prices[40:43] = [128, 129, 130]
    rows = tuple(
        b.model_copy(update={"open": p, "high": p, "low": p, "close": p, "observed_at": b.end_at})
        for b, p in zip(base.bars[: len(prices)], prices, strict=True)
    )
    tape = _replace_tape(base, rows)
    guide = _build(tape, _scenario(tape, endpoints=(30, 34, 38, 44, 69, 73)))
    speed = guide.character_comparisons[-1]
    assert speed.reference.value == pytest.approx(50 * 4 / 101)
    assert speed.compared.value == pytest.approx(50 * 2 / 128)
    assert speed.difference < 0
    divergence = guide.momentum_divergence
    assert divergence.price_progress and divergence.momentum_weakened
    assert _dif_pct(rows, 73) < _dif_pct(rows, 44)
    report = wave_character_lines(guide, "SPX")
    assert any("浪 1 启动更快" in t for t in report)
    assert any("价格续创、同向动量减弱" in t and "不作反转确认" in t for t in report)


def test_short_first_wave_cannot_borrow_its_endpoint_from_the_next_leg():
    tape = _source()
    guide = _build(tape, _scenario(tape, endpoints=(32, 34, 38, 44, 48, 54)))
    speeds = [row for row in guide.character_comparisons if row.clause == "G15"]
    (row,) = speeds
    assert row.status == "SHORT_WINDOW" and row.difference is None
    assert row.reference is None and row.compared is None


def test_real_service_missing_volume_still_issues_price_analysis(tmp_path):
    base = demo_bundle("SPX")
    rows = tuple(row.model_copy(update={"volume": 0.0, "amount": None}) for row in base.bars)
    source = _replace_tape(base, rows, volume_comparable=True)
    settings = Settings(
        analysis={"engine_profile": "classical_v1", "top_k": 2},
        search={"max_expansions": 400, "beam_width": 32},
        scoring={"min_quality": 0, "min_coverage": 0, "unclear_below": 0},
    )
    req = AnalysisRequest(symbol="SPX", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
    run = build_brief(req, source, settings, include_weekly=False, check_windows=False)
    assert run.brief.cards
    report = publish_brief(run, tmp_path, formats=("md", "html"))
    brief, result = read_brief_report(report)
    assert len(brief.cards) == len(run.brief.cards)
    assert any(card.classical_guidance.leg_character for card in brief.cards)
    assert all(
        score.status != "AVAILABLE"
        for s in result.scenarios
        for score in s.score.evidence
        if score.feature == "correction_volume"
    )
    assert all(
        "浪位观察" in (report / filename).read_text() for filename in ("report.md", "index.html")
    )
    disabled = settings.model_copy(
        update={
            "classical_guidance": settings.classical_guidance.model_copy(
                update={"disabled": ("G12", "G13", "G15")}
            )
        }
    )
    off = build_brief(req, source, disabled, include_weekly=False, check_windows=False)
    assert all(
        not (g.leg_character or g.character_comparisons or g.momentum_divergence)
        for card in off.brief.cards
        if (g := card.classical_guidance)
    )
    assert [(s.scenario_id, s.rules, s.conditions, s.score) for s in result.scenarios] == [
        (s.scenario_id, s.rules, s.conditions, s.score) for s in off.result.scenarios
    ]
