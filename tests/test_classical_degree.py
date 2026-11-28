from datetime import timedelta

import pytest
from pydantic import ValidationError
from test_classical_intraday_history import _B8, _price_path

from elliottwaver.brief import build_brief
from elliottwaver.cli.console_render import render_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.resample import weekly_bars
from elliottwaver.engine.degree import CLASSICAL_DEGREES, DegreeEstimator, session_span_label
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import PivotPoint, RelativeDegree, StructureLeg, WaveRelation
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report


def _pivot(bundle, index, kind, *, developing=False):
    bar = bundle.bars[index]
    revision = bundle.bars[index + 1]
    return PivotPoint(
        pivot_id=f"{index}-{kind}",
        index=index,
        extreme_bar_id=bar.bar_id,
        extreme_at=bar.start_at,
        confirmed_at=None if developing else revision.usable_at,
        confirmed_bar_id=None if developing else revision.bar_id,
        price=getattr(bar, kind.lower()),
        kind=kind,
        state="DEVELOPING" if developing else "CONFIRMED",
        scale=1.4,
        threshold_at_extreme=0.01,
    )


def test_all_nine_names_are_display_bands_and_use_inclusive_limits():
    assert (
        session_span_label(1, trading_minutes=60),
        session_span_label(1, trading_minutes=60.01),
        *(session_span_label(n) for n in (5, 60, 250, 1250, 2500, 12500, 12501)),
    ) == CLASSICAL_DEGREES
    assert tuple(session_span_label(n) for n in (6, 61, 251, 1251, 2501)) == CLASSICAL_DEGREES[3:8]


def test_intraday_hint_excludes_lunch_and_never_uses_a_future_confirmation():
    bundle = demo_bundle("000001.SH", timeframe="15m")
    start, end = _pivot(bundle, 6, "LOW"), _pivot(bundle, 9, "HIGH")
    assert end.extreme_at - start.extreme_at == timedelta(minutes=135)
    estimator = DegreeEstimator(bundle, live=False)
    hint = estimator.estimate(start, end, end.confirmed_at)
    assert (hint.label, hint.session_count, hint.bar_steps, hint.trading_minutes) == (
        "SUBMINUETTE",
        1,
        3,
        45,
    )
    assert hint.endpoint_bar_ids == (bundle.raw_bars[6].bar_id, bundle.raw_bars[9].bar_id)
    assert hint.calendar_version == bundle.provenance.calendar_version
    assert hint.price_coordinate_id == bundle.provenance.price_coordinate_id
    assert hint.known_at == end.confirmed_at
    assert estimator.estimate(start, end, end.confirmed_at - timedelta(seconds=1)) is None
    developing = _pivot(bundle, 9, "HIGH", developing=True)
    past = bundle.bars[9].end_at
    note = estimator.estimate(start, developing, past)
    assert note.anchor_status == "DEVELOPING" and note.known_at == past


def test_duration_requires_complete_declared_coverage_and_keeps_raw_coordinate_identity():
    bundle = demo_bundle("SPX", timeframe="15m")
    adjusted = tuple(
        bar.model_copy(
            update={side: getattr(bar, side) * 2 for side in ("open", "high", "low", "close")}
        )
        for bar in bundle.bars
    )
    bundle = bundle.model_copy(update={"bars": adjusted})
    start, end = _pivot(bundle, 2, "LOW"), _pivot(bundle, 9, "HIGH")
    now = end.confirmed_at
    hint = DegreeEstimator(bundle, live=False).estimate(start, end, now)
    assert (hint.trading_minutes, hint.label) == (105, "MINUETTE")
    assert hint.endpoint_bar_ids[0] == bundle.raw_bars[2].bar_id != start.extreme_bar_id
    # The demo's archived receipt clocks are after these synthetic trading dates.
    assert DegreeEstimator(bundle, live=True).estimate(start, end, now) is None
    broken = bundle.model_copy(
        update={
            "bars": adjusted[:4] + adjusted[5:],
            "raw_bars": bundle.raw_bars[:4] + bundle.raw_bars[5:],
        }
    )
    assert (
        DegreeEstimator(broken, live=False).estimate(start, _pivot(broken, 8, "HIGH"), now) is None
    )
    bare = bundle.model_copy(update={"expected_bar_starts": ()})
    assert DegreeEstimator(bare, live=False).estimate(start, end, now) is None


def test_weekly_hint_uses_actual_sessions_and_rejects_an_unobserved_week():
    bundle = demo_bundle("SPX", timeframe="1w")
    start, end = _pivot(bundle, 0, "LOW"), _pivot(bundle, 3, "HIGH")
    source_sessions = [
        d
        for d in bundle.sessions
        if bundle.bars[0].session_date <= d <= bundle.bars[3].session_date
    ]
    hint = DegreeEstimator(bundle, live=False).estimate(start, end, end.confirmed_at)
    assert hint.session_count == len(source_sessions) == 16
    assert hint.bar_steps == 3 and hint.label == "MINOR" and hint.trading_minutes is None
    missing = bundle.model_copy(
        update={
            "expected_bar_starts": (),
            "bars": bundle.bars[:1] + bundle.bars[2:],
            "raw_bars": bundle.raw_bars[:1] + bundle.raw_bars[2:],
        }
    )
    assert (
        DegreeEstimator(missing, live=False).estimate(
            start, _pivot(missing, 2, "HIGH"), end.confirmed_at
        )
        is None
    )


def test_relative_degree_cannot_be_attached_to_provisional_or_unmatched_endpoints():
    witness = RelativeDegree(known_at=demo_bundle().as_of)
    with pytest.raises(ValidationError, match="verified child node"):
        StructureLeg(
            wave_label="2", left_id="a", right_id="b", status="PENDING", relative_degree=witness
        )
    with pytest.raises(ValidationError, match="verified matching endpoints"):
        WaveRelation(relation="CONTAINED", status="PROVISIONAL", relative_degree=witness)


def test_completed_week_only_uses_final_unique_daily_quotes():
    daily = demo_bundle("SPX")
    rows = tuple(b for b in daily.bars if b.session_date.isocalendar()[:2] == (2024, 2))
    assert len(rows) == 5 and rows[0].session_date.weekday() == 0
    (week,) = weekly_bars(rows, daily.sessions)
    assert week.start_at == rows[0].start_at and week.end_at == rows[-1].end_at
    assert not weekly_bars(rows[:3], daily.sessions)
    assert not weekly_bars(
        (*rows[:-1], rows[-1].model_copy(update={"is_final": False})), daily.sessions
    )
    assert not weekly_bars((*rows, rows[-1]), daily.sessions)


@pytest.mark.parametrize("timeframe", ("15m", "1w"))
def test_short_and_long_views_archive_scope_separately_from_degree_hint(
    timeframe, tmp_path, capsys
):
    if timeframe == "15m":
        _, make_run = _price_path([154, 156, 160, 164])
        run = make_run(_B8)
        expected_purpose, expected_text = "FAST_MARKET_DETAIL", "快市细看"
    else:
        source = demo_bundle("SPX", timeframe="1w")
        settings = Settings(
            analysis={"engine_profile": "classical_v1", "top_k": 3},
            search={"max_expansions": 1600, "beam_width": 32},
            scoring={"min_quality": 0, "min_coverage": 0, "unclear_below": 0},
        )
        req = AnalysisRequest(
            symbol="SPX", timeframe="1w", as_of=source.as_of, mode="FROZEN_DATA_REPLAY"
        )
        run = build_brief(req, source, settings, include_weekly=False, check_windows=False)
        expected_purpose, expected_text = "LONG_WINDOW_COMPRESSION", "长窗压缩"
        assert (source.bars[-1].end_at - source.bars[0].start_at).days > 1000
    report = publish_brief(run, tmp_path, formats=("md", "html"))
    brief, analysis = read_brief_report(report)
    view = brief.observation_scope
    assert analysis.observation_scope == view and view.purpose == expected_purpose
    first, last = run.prepared.raw_bars[0], run.prepared.raw_bars[-1]
    assert (view.start_at, view.end_at, view.bar_count) == (
        first.start_at,
        last.end_at,
        len(run.prepared.bars),
    )
    assert (view.first_raw_bar_id, view.last_raw_bar_id) == (first.bar_id, last.bar_id)
    assert brief.cards and all(card.degree == "UNKNOWN" for card in brief.cards)
    assert any(card.degree_estimate is not None for card in brief.cards)
    render_brief(brief, analysis)
    for text in (
        capsys.readouterr().out,
        *((report / name).read_text() for name in ("report.md", "index.html")),
    ):
        assert expected_text in text and "绝对浪级未证" in text and "跨度提示" in text
    archive = brief.model_dump(mode="json")
    archive["observation_scope"]["end_at"] = (brief.as_of + timedelta(seconds=30)).isoformat()
    with pytest.raises(ValidationError, match="outside its issuing window"):
        Brief.model_validate(archive)
