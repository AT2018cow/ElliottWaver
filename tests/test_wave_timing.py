"""Independent calendar, receipt, and geometry checks for G11."""

from datetime import date, timedelta

import pytest
from conftest import make_pivots
from pydantic import ValidationError

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import as_weekly, intraday_windows
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.engine.wave_timing import TimingClock, nth_session_after
from elliottwaver.schemas.classical_guidance import ClassicalGuidance, GuidelineAnchor
from elliottwaver.schemas.market import AnalysisRequest, Bar
from elliottwaver.schemas.wave import AnalysisResult, ScoreBreakdown, WaveLabel, WaveScenario
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.chart_builder import guideline_apices
from elliottwaver.visualization.report_formatter import publish_report


def _clock(bundle, *, last=None, at=None, market=None, live=False):
    if last is None:
        last = len(bundle.bars) - 1
    return TimingClock(
        bundle,
        last,
        as_of=at or bundle.as_of,
        market_at=market or bundle.as_of,
        live=live,
        gaps=None,
    )


def _calendar_tape(symbol, start, end, values=None, *, period="1d"):
    base = demo_bundle(symbol)
    exchange = load_calendar(base.instrument, start, end)
    sessions = tuple(s for s in exchange.sessions if start <= s.date <= end)
    rows = []
    for session in sessions:
        if period == "15m":
            windows = tuple(intraday_windows(session, 15))
        else:
            windows = (bar_window(session, base.instrument.market, 0)[:2],)
        for start_at, end_at in windows:
            price = values.get(session.date, 120) if values else 120
            rows.append(
                Bar(
                    session_date=session.date,
                    start_at=start_at,
                    end_at=end_at,
                    observed_at=end_at,
                    open=price,
                    close=price,
                    high=price,
                    low=price,
                    volume=10,
                )
            )
    bars = tuple(rows)
    return base.model_copy(
        update=dict(
            bars=bars,
            raw_bars=bars,
            as_of=bars[-1].end_at,
            sessions=exchange.dates,
            timeframe=period,
            expected_bar_starts=tuple(b.start_at for b in bars) if period == "15m" else (),
            provenance=base.provenance.model_copy(
                update=dict(
                    calendar_version=exchange.version,
                    basis_date=bars[-1].session_date,
                    requested_start=sessions[0].date,
                    requested_end=sessions[-1].date,
                )
            ),
        )
    )


def _anchor(bundle, index, known=None):
    row = bundle.raw_bars[index]
    return GuidelineAnchor(
        bar_id=row.bar_id,
        bar_index=index,
        price=bundle.bars[index].close,
        known_at=known or row.end_at,
    )


@pytest.mark.parametrize(
    ("symbol", "origin", "after_two", "after_five"),
    [
        ("SPX", date(2024, 8, 30), date(2024, 9, 4), date(2024, 9, 9)),
        ("000688.SH", date(2024, 9, 30), date(2024, 10, 9), date(2024, 10, 14)),
    ],
)
def test_real_two_market_holidays_do_not_collapse_session_and_calendar_axes(
    symbol, origin, after_two, after_five
):
    bundle = _calendar_tape(symbol, origin, after_two)
    assert nth_session_after(bundle.sessions, origin, 2) == after_two
    assert nth_session_after(bundle.sessions, origin, 2) != origin + timedelta(days=2)
    assert nth_session_after(bundle.sessions, origin, 5) == after_five
    assert nth_session_after(bundle.sessions, origin + timedelta(days=1), 2) is None
    point = _anchor(bundle, 0, bundle.bars[-1].end_at)
    bars, sessions, dates = _clock(bundle).windows(point, "LOW")
    assert [record.remaining_bars for record in bars] == [3, 6, 11, 19]
    assert sessions[0].target_session == after_five
    assert sessions[0].known_at == point.known_at
    assert sessions[0].calendar_version == bundle.provenance.calendar_version
    assert dates[0].target_day == origin + timedelta(days=8 if symbol == "SPX" else 13)
    assert all(record.target_day > after_two for record in dates)
    assert all(record.anchor_source_bar_id == point.bar_id for record in (*sessions, *dates))


def test_intraday_lunch_is_not_a_bar_and_same_session_durations_do_not_become_days():
    day = date(2024, 9, 3)
    bundle = _calendar_tape("000688.SH", day, day, period="15m")
    before, after = bundle.bars[7:9]
    assert before.end_at.hour == 3 and before.end_at.minute == 30
    assert after.start_at.hour == 5 and after.start_at.minute == 0
    timing = _clock(bundle, last=10)
    windows, _, _ = timing.windows(_anchor(bundle, 7), "LOW")
    assert windows[0].remaining_bars == 2
    original = [_anchor(bundle, index) for index in (4, 7, 8, 10)]
    priced = [
        item.model_copy(update={"price": p})
        for item, p in zip(original, (100, 110, 105, 117), strict=True)
    ]
    ratios = timing.ratios(
        "IMPULSE", dict(zip("0123", priced, strict=True)), dict.fromkeys("0123", "LOW")
    )
    assert len(ratios) == 1
    assert ratios[0].axis == "TRADING_BARS"
    assert ratios[0].ratio == 2 / 3
    assert (ratios[0].reference.price_span, ratios[0].compared.price_span) == (10, 12)
    missing = bundle.model_copy(
        update={
            "bars": (*bundle.bars[:8], *bundle.bars[9:]),
            "raw_bars": (*bundle.raw_bars[:8], *bundle.raw_bars[9:]),
        }
    )
    assert _clock(missing).windows(_anchor(missing, 7), "LOW")[0] == ()


def test_weekly_date_requires_a_unique_unchanged_daily_extreme():
    start, middle, final = date(2024, 9, 3), date(2024, 9, 4), date(2024, 9, 13)
    daily = _calendar_tape("SPX", start, final, {middle: 140})
    weekly = as_weekly(daily)
    first = weekly.bars[0]
    peak = _anchor(weekly, 0).model_copy(update={"price": first.high})
    _, sessions, dates = _clock(weekly).windows(peak, "HIGH")
    assert sessions and dates
    assert sessions[0].anchor_session == dates[0].anchor_day == middle
    assert sessions[0].anchor_source_bar_id == daily.raw_bars[1].bar_id
    no_constituents = weekly.model_copy(update={"daily_context": (), "raw_daily_context": ()})
    keep_bars, sessions, dates = _clock(no_constituents).windows(peak, "HIGH")
    assert keep_bars and not sessions and not dates
    tied = as_weekly(
        _calendar_tape("SPX", start, final, {middle: 140, middle + timedelta(days=1): 140})
    )
    assert _clock(tied).windows(peak, "HIGH")[1:] == ((), ())


def test_missing_week_does_not_shift_trading_bar_targets_earlier():
    daily = _calendar_tape("SPX", date(2024, 9, 3), date(2024, 9, 20))
    weekly = as_weekly(daily)
    point = _anchor(weekly, 0)
    assert len(weekly.bars) == 3 and _clock(weekly).windows(point, "HIGH")[0]
    unavailable = weekly.model_copy(
        update={"bars": weekly.bars[::2], "raw_bars": weekly.raw_bars[::2]}
    )
    assert not _clock(unavailable).windows(point, "HIGH")[0]


def test_duration_dates_cross_the_holiday_without_extending_old_bar_targets():
    bundle = _calendar_tape("SPX", date(2024, 8, 26), date(2024, 9, 4))
    position = {row.session_date: i for i, row in enumerate(bundle.bars)}
    labels = "0123"
    times = (date(2024, 8, 26), date(2024, 8, 28), date(2024, 8, 30), date(2024, 9, 4))
    anchors = {
        label: _anchor(bundle, position[when]).model_copy(update={"price": price})
        for label, when, price in zip(labels, times, (100, 118, 108, 137), strict=True)
    }
    clock = _clock(bundle)
    output = {
        row.axis: row for row in clock.ratios("IMPULSE", anchors, dict.fromkeys(labels, "HIGH"))
    }
    assert {key: value.ratio for key, value in output.items()} == {
        "TRADING_BARS": 1,
        "TRADING_SESSIONS": 1,
        "CALENDAR_DAYS": 2.5,
    }
    assert output["CALENDAR_DAYS"].compared.count == 5
    assert output["TRADING_SESSIONS"].compared.count == 2
    assert clock.windows(anchors["3"], "HIGH")[0]
    late = bundle.as_of + timedelta(days=4)
    assert not _clock(bundle, at=late).windows(anchors["3"], "HIGH")[0]


def _triangle(direction):
    prices = (100, 120, 105, 118, 107, 116, 113, 113.5, 112.5, 112, 111)
    if direction < 0:
        prices = tuple(300 - p for p in prices)
    rows, pivots = make_pivots(prices)
    rows = tuple(bar.model_copy(update={"observed_at": bar.end_at}) for bar in rows)
    signs = ("LOW", "HIGH") if direction == 1 else ("HIGH", "LOW")
    pivots = tuple(
        p.model_copy(update={"kind": signs[i % 2], "confirmed_bar_id": rows[i].bar_id})
        for i, p in enumerate(pivots)
    )
    base = demo_bundle("SPX")
    bundle = base.model_copy(
        update={
            "bars": rows,
            "raw_bars": rows,
            "as_of": rows[-1].end_at,
            "sessions": tuple(r.session_date for r in rows),
        }
    )
    scenario = WaveScenario(
        scenario_id="triangle",
        name="fixture",
        pattern_type="TRIANGLE",
        variant="CONTRACTING_TRIANGLE",
        pattern_direction="UP" if direction == 1 else "DOWN",
        next_leg_bias="UNKNOWN",
        stage="COMPLETE",
        developing_tip=pivots[6],
        completed_waves=tuple(
            WaveLabel(label=label, pivot=p) for label, p in zip("0ABCDE", pivots[:6], strict=True)
        ),
        score=ScoreBreakdown(quality_score=0, fit_score=0, coverage=0, evidence=()),
        rules=(),
    )
    return bundle, scenario


@pytest.mark.parametrize("direction", (1, -1))
def test_triangle_apex_is_a_future_conditional_geometry_not_a_trigger(direction):
    bundle, scenario = _triangle(direction)
    rows = bundle.bars
    earlier = build_classical_guidance(scenario, bundle, as_of=rows[3].end_at)
    assert not earlier.triangle_apices
    cut = rows[6].end_at
    guide = build_classical_guidance(scenario, bundle, as_of=cut)
    linear, semilog = guide.triangle_apices
    # A–C = 121−x and B–D = 103+x. They meet at (9,112).
    assert (linear.bar_index, linear.price) == (9, 112 if direction == 1 else 188)
    assert semilog.bar_index != linear.bar_index
    assert semilog.price_axis == "LOG" and linear.price_axis == "LINEAR"
    assert linear.known_at == semilog.known_at == rows[4].end_at
    assert not guide.targets and not guide.triangle_thrust
    enriched = scenario.model_copy(update={"classical_guidance": guide})
    assert tuple(guideline_apices(enriched, last=6, future=12, cutoff=cut)) == guide.triangle_apices
    assert not tuple(guideline_apices(enriched, last=6, future=12, cutoff=rows[3].end_at))
    assert not build_classical_guidance(scenario, bundle, as_of=bundle.as_of).triangle_apices
    disabled = build_classical_guidance(scenario, bundle, as_of=cut, disabled=("G11",))
    assert (
        not disabled.triangle_apices
        and not disabled.duration_ratios
        and not disabled.calendar_windows
    )
    changed = guide.model_dump(mode="json")
    changed["triangle_apices"][0]["rail_ids"] = changed["triangle_apices"][1]["rail_ids"]
    with pytest.raises(ValidationError, match="same-axis rail"):
        ClassicalGuidance.model_validate(changed)
    changed = guide.model_dump(mode="json")
    changed["triangle_apices"][0]["price"] += 1
    with pytest.raises(ValidationError, match="not on both source rails"):
        ClassicalGuidance.model_validate(changed)


def test_delayed_d_proof_appears_only_at_its_receipt_and_does_not_move_market_scope():
    bundle, scenario = _triangle(1)
    rows = bundle.bars
    market_at = rows[6].end_at
    late = rows[7].end_at + timedelta(seconds=25)
    raw = tuple(
        bar.model_copy(update={"observed_at": late}) if index == 4 else bar
        for index, bar in enumerate(bundle.raw_bars)
    )
    source = bundle.model_copy(update={"raw_bars": raw})
    before = build_classical_guidance(
        scenario, source, as_of=market_at, market_at=market_at, live=True
    )
    assert not before.triangle_apices
    after = build_classical_guidance(scenario, source, as_of=late, market_at=market_at, live=True)
    assert after.triangle_apices
    assert all(
        (apex.known_at, apex.observed_through_bar) == (late, 6) for apex in after.triangle_apices
    )
    assert all(
        ratio.known_at >= late
        for ratio in after.duration_ratios
        if "D" in (*ratio.reference.labels, *ratio.compared.labels)
    )


def test_normal_analysis_discovers_and_archives_an_e_developing_apex(tmp_path):
    base = demo_bundle("SPX")
    closes = [110] * 86 + [108, 106, 104, 102, 100, 120, 104, 119.5, 105, 108, 111, 114]
    bars = tuple(
        row.model_copy(update=dict(open=p, high=p, low=p, close=p, observed_at=row.end_at))
        for row, p in zip(base.bars[: len(closes)], closes, strict=True)
    )
    source = base.model_copy(
        update=dict(
            as_of=bars[-1].end_at,
            bars=bars,
            raw_bars=bars,
            provenance=base.provenance.model_copy(
                update=dict(basis_date=bars[-1].session_date, requested_end=bars[-1].session_date)
            ),
        )
    )
    request = AnalysisRequest(
        symbol="SPX", mode="FROZEN_DATA_REPLAY", as_of=source.as_of, anchor=bars[90].session_date
    )
    settings = Settings(
        analysis=dict(
            engine_profile="classical_v1",
            scales=(0.75,),
            top_k=20,
            min_anchor_bars=6,
            max_anchors=3,
        ),
        search=dict(max_expansions=5_000, max_subwave_depth=1, max_bridge_intervals=3),
        scoring=dict(min_quality=0, min_coverage=0, unclear_below=0),
    )
    result = AnalysisService(settings).analyze_with_context(request, source).result
    assert result.status == "OK"
    (match,) = (
        s for s in result.scenarios if s.pattern_type == "TRIANGLE" and s.stage == "E_DEVELOPING"
    )
    assert [w.pivot.index for w in match.completed_waves] == list(range(90, 95))
    linear, semilog = match.classical_guidance.triangle_apices
    # A–C loses a quarter point per bar; B–D gains half a point.
    # At x=93 their spread is 15 points, closing over the next 20 bars.
    assert (linear.bar_index, linear.price) == (113, 114.5)
    assert semilog.bar_index == pytest.approx(112.518731135)
    assert semilog.price == pytest.approx(114.728376993)
    assert linear.known_at == semilog.known_at == bars[96].end_at
    directory = publish_report(result, prepare_bundle(request, source), tmp_path, formats=("md",))
    restored = AnalysisResult.model_validate_json((directory / "analysis.json").read_text())
    (archived,) = (s for s in restored.scenarios if s.scenario_id == match.scenario_id)
    assert archived.classical_guidance.triangle_apices == (linear, semilog)
    legs = archived.classical_guidance.leg_character
    assert [(leg.pattern, leg.label, leg.native_volume.status) for leg in legs] == [
        ("TRIANGLE", label, "SHORT_WINDOW") for label in "ABCD"
    ]
    assert all(leg.native_volume.sample is None for leg in legs)
    detail = (directory / "report.md").read_text()
    assert "三角形轨交点" in detail and "D 浪（反摆）" in detail

    # The normal short brief need not promote this outline into a main card
    # to carry the observation in its detailed and machine-readable result.
    run = build_brief(request, source, settings, include_weekly=False, check_windows=False)
    assert match.scenario_id not in {card.scenario_id for card in run.brief.cards}
    archive = publish_brief(run, tmp_path, formats=("md", "html"))
    _, detailed = read_brief_report(archive)
    source_count = next(s for s in detailed.scenarios if s.scenario_id == match.scenario_id)
    assert source_count.classical_guidance.triangle_apices == (linear, semilog)
    for name in ("report.md", "index.html"):
        text = (archive / name).read_text()
        assert "其他候选的三角形时间观察" in text
        assert "三角形轨交点 · 线性" in text and "几何参考价 114.5" in text
    off = settings.model_copy(
        update={
            "classical_guidance": settings.classical_guidance.model_copy(
                update={"disabled": ("G11",)}
            )
        }
    )
    alternate = build_brief(request, source, off, include_weekly=False, check_windows=False)
    assert [(c.scenario_id, c.conditions) for c in alternate.brief.cards] == [
        (c.scenario_id, c.conditions) for c in run.brief.cards
    ]
    assert not any(s.classical_guidance.triangle_apices for s in alternate.result.scenarios)
